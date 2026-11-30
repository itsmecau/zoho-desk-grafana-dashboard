"""
Popula o banco com dados FICTÍCIOS para demonstrar o dashboard sem conectar no Zoho Desk.
Clientes, agentes, tickets, tarefas e avaliações são inventados e gerados de forma aleatória
(com semente fixa, então o resultado é sempre o mesmo). As datas são relativas a hoje.

Uso: docker compose -f docker-compose.demo.yml -p zdemo up -d --build
"""
import datetime as dt
import os
import random
import time
from pathlib import Path

import holidays
import psycopg
from psycopg import sql

random.seed(42)
DATABASE_URL = os.environ["DATABASE_URL"]
SENHA_RO = os.getenv("GRAFANA_DB_PASSWORD", "grafana_ro")
TZ = dt.timezone(dt.timedelta(hours=-3))
AGORA = dt.datetime.now(TZ)

CLIENTES = ["Aurora Bank", "Boreal Pay", "Cobalto Digital", "Delta Conta", "Equinócio Pay", "Fênix Bank",
            "Gaia Pagamentos", "Halo Fintech", "Íris Bank", "Jade Pay", "Kappa Conta", "Lumen Bank",
            "Meridiano Pay", "Nimbus Bank", "Órbita Pagamentos", "Prisma Pay", "Quasar Bank", "Rubi Conta"]
PESOS_CLIENTE = [14, 12, 10, 9, 8, 7, 6, 6, 5, 5, 4, 4, 3, 3, 2, 2, 1, 1]
AGENTES = ["Ana Lima", "Bruno Costa", "Carla Souza", "Diego Alves", "Elisa Rocha"]
ASSUNTOS = ["Falha em transação PIX", "Acesso bloqueado ao app", "Alteração de dados cadastrais",
            "Divergência no extrato", "Erro na emissão de boleto", "Conta recusada no onboarding",
            "Solicitação de aumento de limite", "Erro de integração na API", "Dúvida sobre tarifas",
            "Redefinição de senha", "Comprovante não gerado", "Encerramento de conta"]
STATUS_ABERTOS = [("Em Análise", "Open"), ("Respondido", "On Hold"), ("Aguardando terceiro", "On Hold"),
                  ("Aguardando cliente", "On Hold")]
FERIADOS = set()


def eh_util(d):
    return d.weekday() < 5 and d not in FERIADOS


def soma_dias_uteis(inicio, n):
    """Data/hora depois de n dias úteis a partir de inicio (horário de expediente aleatório)."""
    d = inicio
    while n > 0:
        d += dt.timedelta(days=1)
        if eh_util(d.date()):
            n -= 1
    return d.replace(hour=random.randint(9, 17), minute=random.randint(0, 59))


def dias_resolucao():
    # maioria resolve rápido; uma cauda de casos demorados
    r = random.random()
    if r < 0.30:
        return random.randint(0, 2)
    if r < 0.65:
        return random.randint(3, 5)
    if r < 0.90:
        return random.randint(6, 12)
    return random.randint(13, 35)


def main():
    for _ in range(30):
        try:
            conn = psycopg.connect(DATABASE_URL)
            break
        except psycopg.OperationalError:
            time.sleep(2)
    else:
        raise SystemExit("Banco não respondeu")

    anos = range(AGORA.year - 2, AGORA.year + 2)
    FERIADOS.update(holidays.Brazil(years=anos).keys())

    with conn, conn.cursor() as cur:
        cur.execute(Path("/app/schema.sql").read_text(encoding="utf-8"))
        cur.execute(sql.SQL("ALTER ROLE grafana_ro PASSWORD {}").format(sql.Literal(SENHA_RO)))
        cur.execute("TRUNCATE tickets, contas, agentes, ticket_clickup, clickup_tarefas, avaliacoes, "
                    "historico_prioridade, feriados")
        cur.executemany("INSERT INTO feriados VALUES (%s, %s)",
                        [(d, n) for d, n in holidays.Brazil(years=anos).items()])

        cur.executemany("INSERT INTO contas (id, nome) VALUES (%s, %s)",
                        [(f"C{i}", n) for i, n in enumerate(CLIENTES)])
        cur.executemany("INSERT INTO agentes (id, nome) VALUES (%s, %s)",
                        [(f"A{i}", n) for i, n in enumerate(AGENTES)])

        tickets, links, tarefas, avaliacoes = [], [], [], []
        inicio = AGORA - dt.timedelta(days=330)
        numero = 1000
        dia = inicio
        while dia < AGORA:
            if eh_util(dia.date()):
                for _ in range(random.choice([3, 4, 5, 6, 7])):
                    numero += 1
                    criado = dia.replace(hour=random.randint(8, 18), minute=random.randint(0, 59))
                    if criado > AGORA:
                        continue
                    tid = f"T{numero}"
                    conta = random.choices(range(len(CLIENTES)), PESOS_CLIENTE)[0]
                    agente = None if random.random() < 0.03 else f"A{random.randrange(len(AGENTES))}"
                    dias = dias_resolucao()
                    fechado = soma_dias_uteis(criado, dias)
                    respostas = random.choices([0, 1, 2, 3, 4, 5, 6], [2, 30, 33, 17, 9, 6, 3])[0]
                    tem_tarefa = random.random() < 0.22
                    if fechado > AGORA:            # ainda em aberto
                        status, tipo = random.choice(STATUS_ABERTOS)
                        fechado_ts = None
                        seguidas = random.choices([0, 1, 2, 3], [5, 4, 2, 1])[0]
                    else:
                        status, tipo = ("Fechado", "Closed") if random.random() > 0.12 else ("Inatividade", "Closed")
                        fechado_ts = fechado
                        seguidas = 0
                    threads = respostas * 2 + 1
                    tickets.append((tid, str(numero), random.choice(ASSUNTOS), status, tipo,
                                    None, random.choice(["Web", "Web", "Web", "Email"]), f"C{conta}", None,
                                    "D1", agente, criado, fechado_ts, fechado_ts or criado, None,
                                    f"https://desk.zoho.com/support/exemplo/ShowHomePage.do#Cases/dv/{tid}",
                                    1 if tem_tarefa else 0, 1 if tem_tarefa else 0, threads, threads,
                                    seguidas, criado if seguidas else None, respostas))
                    if tem_tarefa:
                        task = f"demo{numero}"
                        links.append((tid, task))
                        prio = random.choices(["urgent", "high", "normal", "low", None], [6, 34, 20, 25, 15])[0]
                        tarefas.append((task, prio, f"Tarefa do ticket #{numero}",
                                        f"https://app.clickup.com/t/{task}"))
                    if fechado_ts and random.random() < 0.18:
                        nota = random.choices(["GOOD", "OKAY", "BAD"], [88, 8, 4])[0]
                        avaliacoes.append((f"R{numero}", tid, f"C{conta}", agente, nota,
                                           "Atendimento rápido" if nota == "GOOD" else "Poderia ser mais ágil",
                                           fechado_ts + dt.timedelta(hours=random.randint(1, 48))))
            dia += dt.timedelta(days=1)

        cur.executemany("""
            INSERT INTO tickets (id, numero, assunto, status, status_tipo, prioridade, canal, conta_id,
                contato_id, departamento_id, responsavel_id, criado_em, fechado_em, modificado_em, vence_em,
                web_url, num_comentarios, comentarios_lidos, num_threads, threads_lidos,
                msgs_cliente_seguidas, msgs_cliente_desde, respostas_agente)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", tickets)
        cur.executemany("INSERT INTO ticket_clickup VALUES (%s, %s)", links)
        cur.executemany("""INSERT INTO clickup_tarefas (task_id, prioridade, nome, url)
                           VALUES (%s, %s, %s, %s)""", tarefas)
        cur.executemany("""INSERT INTO avaliacoes (id, ticket_id, conta_id, agente_id, nota, comentario, avaliado_em)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""", avaliacoes)
        # a regra de prioridade vale para todo o período da demonstração
        cur.execute("UPDATE config SET valor = %s WHERE chave = 'prioridade_regra_desde'",
                    ((AGORA - dt.timedelta(days=400)).date().isoformat(),))
        agora_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        for chave in ("ultimo_sync", "ultimo_sync_completo", "marca_dagua"):
            cur.execute("""INSERT INTO sync_estado (chave, valor) VALUES (%s, %s)
                           ON CONFLICT (chave) DO UPDATE SET valor = EXCLUDED.valor""", (chave, agora_iso))
    print(f"Demo pronta: {len(tickets)} tickets, {len(tarefas)} tarefas, {len(avaliacoes)} avaliações (fictícios)")


if __name__ == "__main__":
    main()
