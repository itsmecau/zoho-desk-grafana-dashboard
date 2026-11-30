"""
Grava no Zoho Desk a prioridade calculada pela regra do dashboard (view v_tickets),
para os tickets criados a partir de config.prioridade_regra_desde.

Uso (na pasta do projeto):
  Simular (não altera nada):  docker compose run --rm sync python aplicar_prioridade_zoho.py
  Aplicar de verdade:         docker compose run --rm sync python aplicar_prioridade_zoho.py --aplicar
  Desfazer:                   docker compose run --rm sync python aplicar_prioridade_zoho.py --reverter backups/ARQUIVO.csv

Antes de aplicar, um backup com a prioridade antiga de cada ticket é salvo na pasta backups/.
O token do Zoho precisa do escopo Desk.tickets.UPDATE.
"""
import collections
import csv
import datetime as dt
import sys
import time
from pathlib import Path

import psycopg

import sync

BACKUPS = Path(__file__).with_name("backups")


def pendentes(cur):
    cur.execute("""
        SELECT id, numero, prioridade AS atual,
               regexp_replace(prioridade_padrao, '^\\d+ - ', '') AS nova,
               prioridade_motivo
        FROM v_tickets
        WHERE criado_em >= (SELECT valor::date FROM config WHERE chave = 'prioridade_regra_desde')
          AND prioridade IS DISTINCT FROM regexp_replace(prioridade_padrao, '^\\d+ - ', '')
        ORDER BY criado_em""")
    return cur.fetchall()


def gravar(zoho, conn, linhas, campo_valor):
    ok, erros = 0, []
    for i, linha in enumerate(linhas, 1):
        tid, valor = linha["id"], linha[campo_valor] or None
        try:
            zoho.patch(f"/tickets/{tid}", {"priority": valor})
            with conn.cursor() as cur:
                cur.execute("UPDATE tickets SET prioridade = %s WHERE id = %s", (valor, tid))
            ok += 1
        except Exception as e:  # segue com os demais e lista no fim
            erros.append((linha["numero"], str(e)[:150]))
        if i % 25 == 0:
            conn.commit()
            print(f"  {i}/{len(linhas)}", flush=True)
        time.sleep(0.3)
    conn.commit()
    print(f"\nAtualizados: {ok}   Erros: {len(erros)}")
    for numero, msg in erros[:20]:
        print(f"  ticket #{numero}: {msg}")


def main():
    args = sys.argv[1:]
    zoho = sync.Zoho()
    with psycopg.connect(sync.DATABASE_URL) as conn:
        if args[:1] == ["--reverter"]:
            arquivo = Path(args[1])
            if not arquivo.is_absolute():
                arquivo = Path(__file__).parent / arquivo
            linhas = list(csv.DictReader(arquivo.open(encoding="utf-8")))
            print(f"Revertendo {len(linhas)} tickets para a prioridade anterior...")
            gravar(zoho, conn, linhas, "prioridade_antes")
            return

        with conn.cursor() as cur:
            cur.execute("""SELECT count(*) FILTER (WHERE num_comentarios IS NOT NULL AND num_comentarios IS DISTINCT FROM comentarios_lidos),
                                  count(*) FILTER (WHERE num_comentarios IS NULL)
                           FROM tickets
                           WHERE criado_em >= (SELECT valor::date FROM config WHERE chave='prioridade_regra_desde')""")
            nao_lidos, sem_contagem = cur.fetchone()
            cur.execute("""SELECT count(DISTINCT tc.task_id) FROM ticket_clickup tc
                           LEFT JOIN clickup_tarefas ct USING (task_id) WHERE ct.task_id IS NULL""")
            tarefas_sem_dado = cur.fetchone()[0]
            linhas = pendentes(cur)

        if nao_lidos or sem_contagem:
            print(f"ATENÇÃO: o sync ainda não terminou de ler os comentários "
                  f"({nao_lidos + sem_contagem} tickets pendentes). Espere e rode de novo.")
            if "--aplicar" in args:
                sys.exit(1)
        if tarefas_sem_dado:
            print(f"ATENÇÃO: {tarefas_sem_dado} tarefas do ClickUp ainda sem prioridade consultada "
                  f"(CLICKUP_TOKEN configurado?). Esses tickets entram como Média.")
            if "--aplicar" in args:
                sys.exit(1)

        mudancas = collections.Counter((l[2] or "(vazio)", l[3]) for l in linhas)
        print(f"\nTickets que mudariam de prioridade no Zoho: {len(linhas)}")
        for (de, para), n in sorted(mudancas.items(), key=lambda x: -x[1]):
            print(f"  {n:5d}  {de:>10} -> {para}")

        if "--aplicar" not in args:
            print("\nSimulação: nada foi alterado. Para gravar no Zoho, rode de novo com --aplicar")
            return

        BACKUPS.mkdir(exist_ok=True)
        arquivo = BACKUPS / f"prioridade_antes_{dt.datetime.now():%Y%m%d_%H%M%S}.csv"
        with arquivo.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["id", "numero", "prioridade_antes", "prioridade_nova", "motivo"])
            w.writerows(linhas)
        print(f"\nBackup salvo em backups/{arquivo.name}")
        print("Gravando no Zoho...")
        gravar(zoho, conn, [dict(id=l[0], numero=l[1], nova=l[3]) for l in linhas], "nova")
        print(f"\nPara desfazer: docker compose run --rm sync python aplicar_prioridade_zoho.py "
              f"--reverter backups/{arquivo.name}")


if __name__ == "__main__":
    main()
