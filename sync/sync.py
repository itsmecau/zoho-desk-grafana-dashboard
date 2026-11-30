"""
Sync Zoho Desk -> Postgres para o dashboard operacional no Grafana.

- Sync completo (na 1a execução e a cada FULL_SYNC_HOURS): baixa todos os tickets
  e contas e remove do banco tickets que foram excluídos no Zoho.
- Sync incremental (a cada SYNC_INTERVAL_MINUTES): pagina por modifiedTime
  decrescente até alcançar a última marca d'água.
"""
import datetime as dt
import logging
import os
import re
import time
from pathlib import Path

import holidays
import psycopg
import requests
from psycopg import sql

log = logging.getLogger("zoho-sync")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")

ACCOUNTS_URL = os.getenv("ZOHO_ACCOUNTS_URL", "https://accounts.zoho.com")
DESK_URL = os.getenv("ZOHO_DESK_URL", "https://desk.zoho.com")
CLIENT_ID = os.environ["ZOHO_CLIENT_ID"]
CLIENT_SECRET = os.environ["ZOHO_CLIENT_SECRET"]
REFRESH_TOKEN = os.environ["ZOHO_REFRESH_TOKEN"]
ORG_ID = os.environ["ZOHO_ORG_ID"]
DATABASE_URL = os.environ["DATABASE_URL"]
GRAFANA_DB_PASSWORD = os.getenv("GRAFANA_DB_PASSWORD", "grafana_ro")

INTERVAL_MIN = int(os.getenv("SYNC_INTERVAL_MINUTES", "10"))
FULL_SYNC_HOURS = int(os.getenv("FULL_SYNC_HOURS", "24"))
HOLIDAY_SUBDIV = os.getenv("HOLIDAY_SUBDIV", "") or None   # UF para feriados estaduais
EXTRA_HOLIDAYS = os.getenv("EXTRA_HOLIDAYS", "")             # "2026-06-24:São João,2026-12-08:..."
# Gravação automática da prioridade calculada no campo Prioridade do Zoho
GRAVAR_PRIORIDADE = os.getenv("ZOHO_GRAVAR_PRIORIDADE", "false").strip().lower() in ("1", "true", "sim", "yes")
# trava de segurança: acima disso num único ciclo, não grava (use o script manual)
LIMITE_GRAVACOES = int(os.getenv("ZOHO_LIMITE_GRAVACOES_POR_CICLO", "50"))
CLICKUP_TOKEN = os.getenv("CLICKUP_TOKEN", "").strip()
CLICKUP_TEAM_ID = os.getenv("CLICKUP_TEAM_ID", "").strip()   # ID do workspace (necessário para custom IDs)
OVERLAP = dt.timedelta(minutes=15)
PAGE = 100

TICKET_FIELDS = ",".join([
    "ticketNumber", "subject", "status", "statusType", "priority", "channel",
    "accountId", "contactId", "departmentId", "assigneeId", "createdTime",
    "closedTime", "modifiedTime", "dueDate", "webUrl", "commentCount", "threadCount",
])
# links de tarefa do ClickUp: app.clickup.com/t/<id> ou app.clickup.com/t/<workspace>/<id>
RE_CLICKUP = re.compile(r"app\.clickup\.com/t/(?:\d{6,}/)?([A-Za-z0-9]+(?:-\d+)?)")
PRIORIDADES_CLICKUP = {"1": "urgent", "2": "high", "3": "normal", "4": "low"}


class Zoho:
    def __init__(self):
        self.s = requests.Session()
        self.token = None
        self.token_exp = 0.0

    def _refresh(self):
        r = requests.post(f"{ACCOUNTS_URL}/oauth/v2/token", data={
            "refresh_token": REFRESH_TOKEN, "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "grant_type": "refresh_token",
        }, timeout=30)
        r.raise_for_status()
        body = r.json()
        if "access_token" not in body:
            raise RuntimeError(f"Falha ao renovar token Zoho: {body}")
        self.token = body["access_token"]
        self.token_exp = time.time() + int(body.get("expires_in", 3600)) - 120

    def get(self, path, params=None):
        return self.request("GET", path, params=params)

    def patch(self, path, body):
        return self.request("PATCH", path, json=body)

    def request(self, metodo, path, params=None, json=None):
        for tentativa in range(6):
            if not self.token or time.time() > self.token_exp:
                self._refresh()
            r = self.s.request(metodo, f"{DESK_URL}/api/v1{path}", params=params, json=json,
                               timeout=60, headers={
                                   "Authorization": f"Zoho-oauthtoken {self.token}", "orgId": ORG_ID})
            if r.status_code == 401:
                self.token = None
                continue
            if r.status_code == 429 or r.status_code >= 500:
                espera = 2 ** tentativa * 5
                log.warning("HTTP %s em %s, aguardando %ss", r.status_code, path, espera)
                time.sleep(espera)
                continue
            if r.status_code == 204:
                return {"data": []}
            if r.status_code >= 400:
                log.error("Zoho %s %s -> HTTP %s: %s", metodo, path, r.status_code, r.text[:300])
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Desisti de {path} após várias tentativas")

    def paginar(self, path, params, pagina=PAGE):
        inicio = 0
        while True:
            dados = self.get(path, {**params, "from": inicio, "limit": pagina}).get("data", [])
            yield from dados
            if len(dados) < pagina:
                return
            inicio += pagina


class ClickUp:
    """Lê a prioridade das tarefas do ClickUp (precisa de CLICKUP_TOKEN no .env)."""

    def __init__(self):
        self.s = requests.Session()
        self.s.headers["Authorization"] = CLICKUP_TOKEN

    def tarefa(self, task_id):
        params = {}
        if "-" in task_id:   # custom id, ex.: HB-1273
            params = {"custom_task_ids": "true", "team_id": CLICKUP_TEAM_ID}
        for tentativa in range(6):
            r = self.s.get(f"https://api.clickup.com/api/v2/task/{task_id}", params=params, timeout=30)
            if r.status_code == 429:
                espera = max(5, int(r.headers.get("X-RateLimit-Reset", 0)) - int(time.time()) + 1)
                log.warning("ClickUp limitou as chamadas, aguardando %ss", min(espera, 60))
                time.sleep(min(espera, 60))
                continue
            if r.status_code == 401 and "token invalid" in r.text.lower():
                raise RuntimeError(f"CLICKUP_TOKEN inválido: {r.text[:200]}")
            if r.status_code in (400, 401, 403, 404):
                return None   # tarefa apagada ou sem acesso
            r.raise_for_status()
            time.sleep(0.4)  # fica abaixo do limite de 100 chamadas/min
            return r.json()
        raise RuntimeError(f"Desisti da tarefa {task_id} do ClickUp")


def ts(v):
    return dt.datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def upsert_tickets(cur, tickets):
    if not tickets:
        return
    rows = [(
        t["id"], t.get("ticketNumber"), t.get("subject"), t.get("status"),
        t.get("statusType"), t.get("priority"), t.get("channel"), t.get("accountId"),
        t.get("contactId"), t.get("departmentId"), t.get("assigneeId"),
        ts(t.get("createdTime")), ts(t.get("closedTime")), ts(t.get("modifiedTime")),
        ts(t.get("dueDate")), t.get("webUrl"),
        int(t["commentCount"]) if t.get("commentCount") not in (None, "") else None,
        int(t["threadCount"]) if t.get("threadCount") not in (None, "") else None,
    ) for t in tickets]
    cur.executemany("""
        INSERT INTO tickets (id, numero, assunto, status, status_tipo, prioridade, canal,
            conta_id, contato_id, departamento_id, responsavel_id, criado_em, fechado_em,
            modificado_em, vence_em, web_url, num_comentarios, num_threads, sincronizado_em)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
        ON CONFLICT (id) DO UPDATE SET
            numero=EXCLUDED.numero, assunto=EXCLUDED.assunto, status=EXCLUDED.status,
            status_tipo=COALESCE(EXCLUDED.status_tipo, tickets.status_tipo),
            prioridade=EXCLUDED.prioridade, canal=EXCLUDED.canal, conta_id=EXCLUDED.conta_id,
            contato_id=EXCLUDED.contato_id, departamento_id=EXCLUDED.departamento_id,
            responsavel_id=EXCLUDED.responsavel_id, criado_em=EXCLUDED.criado_em,
            fechado_em=EXCLUDED.fechado_em, modificado_em=EXCLUDED.modificado_em,
            vence_em=EXCLUDED.vence_em, web_url=EXCLUDED.web_url,
            num_comentarios=COALESCE(EXCLUDED.num_comentarios, tickets.num_comentarios),
            num_threads=COALESCE(EXCLUDED.num_threads, tickets.num_threads),
            sincronizado_em=now()
    """, rows)


def regra_desde(cur):
    cur.execute("SELECT valor::date FROM config WHERE chave = 'prioridade_regra_desde'")
    return cur.fetchone()[0]


def ler_comentarios(zoho, conn):
    """Lê os comentários dos tickets (a partir da data da regra) cuja quantidade de
    comentários mudou desde a última leitura, e guarda os links de tarefas do ClickUp."""
    with conn.cursor() as cur:
        desde = regra_desde(cur)
        cur.execute("""SELECT id, num_comentarios FROM tickets
                       WHERE criado_em >= %s AND num_comentarios IS NOT NULL
                         AND num_comentarios IS DISTINCT FROM comentarios_lidos""", (desde,))
        pendentes = cur.fetchall()
    if pendentes:
        log.info("Lendo comentários de %d tickets", len(pendentes))
    for i, (tid, qtd) in enumerate(pendentes, 1):
        ids = set()
        if qtd:
            for c in zoho.paginar(f"/tickets/{tid}/comments", {}):
                ids |= set(RE_CLICKUP.findall(c.get("content") or ""))
        with conn.cursor() as cur:
            cur.execute("DELETE FROM ticket_clickup WHERE ticket_id = %s", (tid,))
            if ids:
                cur.executemany("INSERT INTO ticket_clickup VALUES (%s, %s) ON CONFLICT DO NOTHING",
                                [(tid, x) for x in ids])
            cur.execute("UPDATE tickets SET comentarios_lidos = %s WHERE id = %s", (qtd, tid))
        if i % 50 == 0:
            conn.commit()
            log.info("  comentários: %d/%d", i, len(pendentes))
    conn.commit()


def ler_conversas(zoho, conn):
    """Lê a conversa (threads) dos tickets em aberto e dos tickets a partir da data da regra
    cuja conversa mudou. Calcula:
      - msgs_cliente_seguidas: mensagens do cliente no fim da conversa sem resposta (alerta)
      - respostas_agente: quantas respostas a equipe mandou ao cliente (FCR)"""
    with conn.cursor() as cur:
        desde_regra = regra_desde(cur)
        cur.execute("""SELECT id, num_threads FROM tickets
                       WHERE (COALESCE(status_tipo, '') <> 'Closed' OR criado_em >= %s)
                         AND (num_threads IS NULL OR num_threads IS DISTINCT FROM threads_lidos
                              OR respostas_agente IS NULL)""", (desde_regra,))
        pendentes = cur.fetchall()
    if len(pendentes) > 20:
        log.info("Lendo conversas de %d tickets", len(pendentes))
    for i, (tid, qtd) in enumerate(pendentes, 1):
        threads = sorted(zoho.paginar(f"/tickets/{tid}/threads", {}), key=lambda th: th.get("createdTime") or "")
        seguidas, desde = 0, None
        for th in reversed(threads):          # do fim para o começo
            if th.get("direction") != "in":
                break
            seguidas += 1
            desde = th.get("createdTime")
        respostas = sum(1 for th in threads if th.get("direction") == "out" and not th.get("isForward"))
        with conn.cursor() as cur:
            cur.execute("""UPDATE tickets SET msgs_cliente_seguidas = %s, msgs_cliente_desde = %s,
                               respostas_agente = %s,
                               threads_lidos = %s, num_threads = COALESCE(num_threads, %s)
                           WHERE id = %s""", (seguidas, ts(desde), respostas,
                                              qtd if qtd is not None else len(threads), len(threads), tid))
        if i % 50 == 0:
            conn.commit()
            log.info("  conversas: %d/%d", i, len(pendentes))
    conn.commit()
    if pendentes:
        log.info("Conversas lidas: %d tickets", len(pendentes))


def ler_avaliacoes(zoho, conn):
    """Baixa as avaliações de satisfação (CSAT) dos clientes. Precisa do escopo Desk.settings.READ."""
    try:
        avaliacoes = list(zoho.paginar("/customerHappiness", {"department": "allDepartment"}, pagina=50))
    except requests.HTTPError as e:
        log.warning("Não foi possível ler as avaliações (CSAT): %s", e)
        return
    if not avaliacoes:
        return
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO avaliacoes (id, ticket_id, conta_id, agente_id, nota, comentario, avaliado_em)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (id) DO UPDATE SET nota=EXCLUDED.nota, comentario=EXCLUDED.comentario,
                avaliado_em=EXCLUDED.avaliado_em, ticket_id=EXCLUDED.ticket_id""",
            [(a["id"], a.get("ticketId"), a.get("accountId"), a.get("agentId"), a.get("rating"),
              a.get("feedback"), ts(a.get("ratedTime"))) for a in avaliacoes])
    conn.commit()


_aviso_clickup = False


def atualizar_tarefas_clickup(conn, todas=False):
    """Busca no ClickUp a prioridade das tarefas ligadas a tickets.
    todas=False: só as que ainda não conhecemos. todas=True: atualiza todas (sync completo)."""
    global _aviso_clickup
    if not CLICKUP_TOKEN:
        if not _aviso_clickup:
            log.warning("CLICKUP_TOKEN não configurado: tickets com tarefa no ClickUp ficam como Média "
                        "até o token ser colocado no .env")
            _aviso_clickup = True
        return
    with conn.cursor() as cur:
        cur.execute(f"""SELECT DISTINCT task_id FROM ticket_clickup tc
                        {'' if todas else 'WHERE NOT EXISTS (SELECT 1 FROM clickup_tarefas ct WHERE ct.task_id = tc.task_id)'}""")
        ids = [r[0] for r in cur.fetchall()]
    if not ids:
        return
    log.info("Consultando %d tarefas no ClickUp", len(ids))
    cu = ClickUp()
    for i, task_id in enumerate(ids, 1):
        t = cu.tarefa(task_id)
        with conn.cursor() as cur:
            if t is None:
                cur.execute("""INSERT INTO clickup_tarefas (task_id, encontrada, atualizado_em)
                               VALUES (%s, false, now())
                               ON CONFLICT (task_id) DO UPDATE SET encontrada=false, atualizado_em=now()""",
                            (task_id,))
            else:
                prio = (t.get("priority") or {}).get("priority")
                prio = PRIORIDADES_CLICKUP.get(str((t.get("priority") or {}).get("id")), prio)
                cur.execute("""
                    INSERT INTO clickup_tarefas (task_id, prioridade, nome, tipo, status, url, encontrada, atualizado_em)
                    VALUES (%s,%s,%s,%s,%s,%s,true,now())
                    ON CONFLICT (task_id) DO UPDATE SET prioridade=EXCLUDED.prioridade, nome=EXCLUDED.nome,
                        tipo=EXCLUDED.tipo, status=EXCLUDED.status, url=EXCLUDED.url,
                        encontrada=true, atualizado_em=now()""",
                    (task_id, prio, t.get("name"), str(t.get("custom_item_id") or ""),
                     (t.get("status") or {}).get("status"), t.get("url")))
        if i % 50 == 0:
            conn.commit()
            log.info("  ClickUp: %d/%d", i, len(ids))
    conn.commit()


def upsert_contas(cur, contas):
    if not contas:
        return
    cur.executemany("""
        INSERT INTO contas (id, nome, atualizado_em) VALUES (%s, %s, now())
        ON CONFLICT (id) DO UPDATE SET nome=EXCLUDED.nome, atualizado_em=now()
    """, [(c["id"], c.get("accountName")) for c in contas])


def nome_agente(a):
    return a.get("name") or " ".join(filter(None, [a.get("firstName"), a.get("lastName")])) \
        or a.get("emailId") or a["id"]


def upsert_agentes(cur, agentes):
    if not agentes:
        return
    cur.executemany("""
        INSERT INTO agentes (id, nome, atualizado_em) VALUES (%s, %s, now())
        ON CONFLICT (id) DO UPDATE SET nome=EXCLUDED.nome, atualizado_em=now()
    """, [(a["id"], nome_agente(a)) for a in agentes])


def buscar_faltantes(zoho, cur, coluna, tabela, caminho):
    """Busca uma a uma as contas/agentes citados em tickets que ainda não estão no banco."""
    cur.execute(f"""SELECT DISTINCT {coluna} FROM tickets t WHERE {coluna} IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM {tabela} x WHERE x.id = t.{coluna})""")
    achados = []
    for (item_id,) in cur.fetchall():
        try:
            achados.append(zoho.get(f"{caminho}/{item_id}"))
        except requests.HTTPError as e:
            log.warning("%s %s não encontrado: %s", caminho, item_id, e)
    return achados


def estado(cur, chave, valor=None):
    if valor is None:
        cur.execute("SELECT valor FROM sync_estado WHERE chave=%s", (chave,))
        r = cur.fetchone()
        return r[0] if r else None
    cur.execute("""INSERT INTO sync_estado (chave, valor, atualizado_em) VALUES (%s,%s,now())
                   ON CONFLICT (chave) DO UPDATE SET valor=EXCLUDED.valor, atualizado_em=now()""",
                (chave, valor))


def carregar_feriados(cur):
    hoje = dt.date.today()
    anos = range(2023, hoje.year + 2)
    fer = holidays.Brazil(years=anos, subdiv=HOLIDAY_SUBDIV)
    linhas = [(d, n) for d, n in fer.items()]
    for item in filter(None, (x.strip() for x in EXTRA_HOLIDAYS.split(","))):
        data, _, nome = item.partition(":")
        linhas.append((dt.date.fromisoformat(data), nome or "Feriado local"))
    cur.executemany("""INSERT INTO feriados (data, nome) VALUES (%s,%s)
                       ON CONFLICT (data) DO UPDATE SET nome=EXCLUDED.nome""", linhas)
    log.info("%d feriados carregados (subdiv=%s)", len(linhas), HOLIDAY_SUBDIV)


def gravar_prioridades_zoho(zoho, conn):
    """Grava no Zoho a prioridade da regra (view v_tickets) para os tickets a partir de
    config.prioridade_regra_desde cuja prioridade no Zoho estiver diferente.
    Só roda com dados completos e respeita LIMITE_GRAVACOES por ciclo."""
    if not GRAVAR_PRIORIDADE:
        return
    if not CLICKUP_TOKEN:
        log.warning("Gravação de prioridade no Zoho pausada: falta CLICKUP_TOKEN no .env")
        return
    with conn.cursor() as cur:
        desde = regra_desde(cur)
        # dados completos? comentários lidos e todas as tarefas do ClickUp consultadas
        cur.execute("""SELECT count(*) FROM tickets WHERE criado_em >= %s
                       AND (num_comentarios IS NULL OR num_comentarios IS DISTINCT FROM comentarios_lidos)""",
                    (desde,))
        pend_coment = cur.fetchone()[0]
        cur.execute("""SELECT count(DISTINCT tc.task_id) FROM ticket_clickup tc
                       LEFT JOIN clickup_tarefas ct USING (task_id) WHERE ct.task_id IS NULL""")
        pend_tarefas = cur.fetchone()[0]
        if pend_coment or pend_tarefas:
            log.info("Gravação de prioridade adiada: %d tickets com comentários a ler, %d tarefas a consultar",
                     pend_coment, pend_tarefas)
            return
        cur.execute("""
            SELECT id, numero, prioridade, regexp_replace(prioridade_padrao, '^\\d+ - ', ''), prioridade_motivo
            FROM v_tickets
            WHERE criado_em >= %s
              AND prioridade IS DISTINCT FROM regexp_replace(prioridade_padrao, '^\\d+ - ', '')""", (desde,))
        mudancas = cur.fetchall()
    if not mudancas:
        return
    if len(mudancas) > LIMITE_GRAVACOES:
        log.warning("Gravação de prioridade NÃO feita: %d tickets mudariam neste ciclo (limite %d). "
                    "Confira com o script aplicar_prioridade_zoho.py (simulação) e, se estiver certo, "
                    "aplique por ele ou aumente ZOHO_LIMITE_GRAVACOES_POR_CICLO.", len(mudancas), LIMITE_GRAVACOES)
        return
    ok = 0
    for tid, numero, de, para, motivo in mudancas:
        try:
            zoho.patch(f"/tickets/{tid}", {"priority": para})
        except Exception as e:
            log.error("Falha ao gravar prioridade do ticket #%s: %s", numero, e)
            continue
        with conn.cursor() as cur:
            cur.execute("UPDATE tickets SET prioridade = %s WHERE id = %s", (para, tid))
            cur.execute("""INSERT INTO historico_prioridade (ticket_id, numero, de, para, motivo)
                           VALUES (%s, %s, %s, %s, %s)""", (tid, numero, de, para, motivo))
        conn.commit()
        ok += 1
        log.info("Prioridade gravada no Zoho: ticket #%s %s -> %s (%s)", numero, de or "(vazio)", para, motivo)


def sync_completo(zoho, conn):
    log.info("Sync completo iniciado")
    with conn.cursor() as cur:
        contas = list(zoho.paginar("/accounts", {"fields": "accountName"}))
        upsert_contas(cur, contas)
        agentes = list(zoho.paginar("/agents", {}))
        upsert_agentes(cur, agentes)
        vistos, lote = set(), []
        inicio = dt.datetime.now(dt.timezone.utc)
        for t in zoho.paginar("/tickets", {"fields": TICKET_FIELDS, "sortBy": "createdTime"}):
            vistos.add(t["id"])
            lote.append(t)
            if len(lote) >= 500:
                upsert_tickets(cur, lote)
                lote = []
        upsert_tickets(cur, lote)
        upsert_agentes(cur, buscar_faltantes(zoho, cur, "responsavel_id", "agentes", "/agents"))
        # remove tickets excluídos no Zoho
        cur.execute("SELECT id FROM tickets")
        excluidos = [r[0] for r in cur.fetchall() if r[0] not in vistos]
        if excluidos:
            cur.execute("DELETE FROM tickets WHERE id = ANY(%s)", (excluidos,))
        estado(cur, "marca_dagua", inicio.isoformat())
        estado(cur, "ultimo_sync_completo", inicio.isoformat())
        estado(cur, "ultimo_sync", inicio.isoformat())
    conn.commit()
    log.info("Sync completo: %d contas, %d agentes, %d tickets, %d removidos",
             len(contas), len(agentes), len(vistos), len(excluidos))


def sync_incremental(zoho, conn):
    with conn.cursor() as cur:
        marca = ts(estado(cur, "marca_dagua")) - OVERLAP
        inicio = dt.datetime.now(dt.timezone.utc)
        lote = []
        for t in zoho.paginar("/tickets", {"fields": TICKET_FIELDS, "sortBy": "-modifiedTime"}):
            if ts(t.get("modifiedTime")) and ts(t["modifiedTime"]) < marca:
                break
            lote.append(t)
        upsert_tickets(cur, lote)
        # contas e agentes novos que ainda não conhecemos
        novas = buscar_faltantes(zoho, cur, "conta_id", "contas", "/accounts")
        upsert_contas(cur, novas)
        upsert_agentes(cur, buscar_faltantes(zoho, cur, "responsavel_id", "agentes", "/agents"))
        estado(cur, "marca_dagua", inicio.isoformat())
        estado(cur, "ultimo_sync", inicio.isoformat())
    conn.commit()
    log.info("Sync incremental: %d tickets atualizados, %d contas novas", len(lote), len(novas))


def preparar_banco(conn):
    with conn.cursor() as cur:
        cur.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        cur.execute(sql.SQL("ALTER ROLE grafana_ro PASSWORD {}").format(
            sql.Literal(GRAFANA_DB_PASSWORD)))
        carregar_feriados(cur)
    conn.commit()


def main():
    zoho = Zoho()
    while True:
        try:
            with psycopg.connect(DATABASE_URL) as conn:
                preparar_banco(conn)
                with conn.cursor() as cur:
                    ultimo_full = ts(estado(cur, "ultimo_sync_completo"))
                agora = dt.datetime.now(dt.timezone.utc)
                completo = not ultimo_full or agora - ultimo_full > dt.timedelta(hours=FULL_SYNC_HOURS)
                if completo:
                    sync_completo(zoho, conn)
                else:
                    sync_incremental(zoho, conn)
                ler_comentarios(zoho, conn)
                ler_conversas(zoho, conn)
                ler_avaliacoes(zoho, conn)
                atualizar_tarefas_clickup(conn, todas=completo)
                gravar_prioridades_zoho(zoho, conn)
        except Exception:
            log.exception("Erro no sync; tentando de novo no próximo ciclo")
        time.sleep(INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
