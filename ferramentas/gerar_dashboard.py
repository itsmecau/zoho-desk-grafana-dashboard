"""
Gera grafana/dashboards/zohodesk-operacional.json.
Uso (na pasta do projeto):  python ferramentas/gerar_dashboard.py
Depois:                     docker compose restart grafana
"""
import json
from pathlib import Path

SAIDA = Path(__file__).resolve().parent.parent / "grafana" / "dashboards" / "zohodesk-operacional.json"
DS = {"type": "grafana-postgresql-datasource", "uid": "zohodesk-pg"}
TZ = "'America/Sao_Paulo'"
INICIO_ANO = f"date_trunc('year', now() AT TIME ZONE {TZ}) AT TIME ZONE {TZ}"
# Filtros do topo do dashboard, aplicados a todas as consultas
F = ("cliente IN ($cliente) AND prioridade_padrao IN ($prioridade) "
     "AND responsavel IN ($responsavel) AND situacao IN ($situacao)")
PRAZO = "5 dias úteis"


MES_QUERY = (f"SELECT __text, __value FROM ("
             f"SELECT 'Mês atual' AS __text, 'atual' AS __value, 0 AS o "
             f"UNION ALL SELECT 'Período selecionado', 'periodo', 1 "
             f"UNION ALL SELECT to_char(m, 'MM/YYYY'), to_char(m, 'YYYY-MM'), 2 "
             f"FROM generate_series(date_trunc('month', now() AT TIME ZONE {TZ}) - interval '11 months', "
             f"date_trunc('month', now() AT TIME ZONE {TZ}), interval '1 month') AS m"
             f") x ORDER BY o, __value DESC")


def filtro_mes(coluna):
    """Filtro do seletor "Mês" do topo: mês atual, período do seletor de tempo ou um mês específico."""
    return (f"(CASE '$mes' WHEN 'periodo' THEN $__timeFilter({coluna}) "
            f"WHEN 'atual' THEN date_trunc('month', {coluna} AT TIME ZONE {TZ}) = date_trunc('month', now() AT TIME ZONE {TZ}) "
            f"ELSE to_char({coluna} AT TIME ZONE {TZ}, 'YYYY-MM') = '$mes' END)")

_id = 0


def panel(type_, title, grid, sql, desc="", fmt="table", **extra):
    global _id
    _id += 1
    p = {"id": _id, "type": type_, "title": title, "description": desc, "datasource": DS,
         "gridPos": dict(zip("xywh", grid)),
         "targets": [{"refId": "A", "datasource": DS, "editorMode": "code", "format": fmt,
                      "rawQuery": True, "rawSql": sql.strip()}]}
    p.update(extra)
    return p


def row(title, y):
    global _id
    _id += 1
    return {"id": _id, "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def steps(*pares):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in pares]}


def stat(title, grid, sql, desc, color="blue", th=None, unit="none", decimals=None):
    defaults = {"unit": unit, "color": {"mode": "thresholds"},
                "thresholds": th or steps((color, None)), "noValue": "—"}
    if decimals is not None:
        defaults["decimals"] = decimals
    return panel("stat", title, grid, sql, desc,
                 fieldConfig={"defaults": defaults, "overrides": []},
                 options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                          "colorMode": "background", "graphMode": "none", "textMode": "value",
                          "justifyMode": "center", "orientation": "auto"})


def table(title, grid, sql, desc, overrides, sort=None, vazio="Nenhum registro"):
    opts = {"showHeader": True, "cellHeight": "sm", "footer": {"show": False, "reducer": ["sum"]}}
    if sort:
        opts["sortBy"] = sort
    return panel("table", title, grid, sql, desc, options=opts,
                 fieldConfig={"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}},
                                           "noValue": vazio},
                              "overrides": overrides})


def ov(name, *props):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k, "value": v} for k, v in props]}


GAUGE_CELL = ("custom.cellOptions", {"type": "gauge", "mode": "basic"})
VERMELHO_SE_MAIOR_QUE_ZERO = [("custom.cellOptions", {"type": "color-text"}),
                              ("thresholds", steps(("text", None), ("red", 1)))]
PCT_PRAZO = [("unit", "percent"), ("decimals", 0),
             ("custom.cellOptions", {"type": "color-text"}),
             ("thresholds", steps(("red", None), ("orange", 75), ("green", 90)))]

# métricas de resolução reaproveitadas em várias consultas (tickets fechados)
MEDIANA = "percentile_cont(0.5) WITHIN GROUP (ORDER BY dias_uteis_resolucao)"
P90 = "percentile_cont(0.9) WITHIN GROUP (ORDER BY dias_uteis_resolucao)"
PCT_NO_PRAZO = "100.0 * avg(resolvido_no_prazo::int)"

panels = []
y = 0

# ───────────────────────── Visão geral ─────────────────────────
panels.append(row("Visão geral (agora)", y)); y += 1
panels += [
    stat("Tickets no ano", (0, y, 6, 4),
         f"SELECT count(*) FROM v_tickets WHERE {F} AND criado_em >= {INICIO_ANO}",
         "Tickets criados desde 1º de janeiro do ano corrente. Não depende do seletor de período."),
    stat("Em aberto agora", (6, y, 6, 4),
         f"SELECT count(*) FROM v_tickets WHERE {F} AND aberto",
         "Tickets que não estão fechados (status do tipo Open ou On Hold).", color="orange"),
    stat(f"Vencidos (> {PRAZO})", (12, y, 6, 4),
         f"SELECT count(*) FROM v_tickets WHERE {F} AND vencido",
         f"Em aberto há mais de {PRAZO} desde a criação. Não contam sábados, domingos e feriados.",
         th=steps(("green", None), ("red", 1))),
    stat("Clientes ativos (30 dias)", (18, y, 6, 4),
         f"SELECT count(DISTINCT conta_id) FROM v_tickets WHERE {F} AND conta_id IS NOT NULL "
         "AND criado_em >= now() - interval '30 days'",
         "Clientes (contas) diferentes que abriram pelo menos um ticket nos últimos 30 dias.", color="purple"),
]
y += 4

# ───────────────────────── Resolução ─────────────────────────
panels.append(row("Resolução (tickets fechados no período selecionado)", y)); y += 1
panels += [
    stat(f"Resolvidos em até {PRAZO}", (0, y, 6, 4),
         f"SELECT {PCT_NO_PRAZO} FROM v_tickets WHERE {F} AND dias_uteis_resolucao IS NOT NULL "
         "AND $__timeFilter(fechado_em)",
         f"Dos tickets fechados no período, quantos % foram resolvidos em até {PRAZO} após a abertura.",
         th=steps(("red", None), ("orange", 75), ("green", 90)), unit="percent", decimals=0),
    stat("Tempo de resolução — mediana (período selecionado)", (6, y, 6, 4),
         f"SELECT {MEDIANA} FROM v_tickets WHERE {F} AND dias_uteis_resolucao IS NOT NULL "
         "AND $__timeFilter(fechado_em)",
         "Dos tickets fechados no período escolhido no canto superior direito (ex.: Last 7 days, This month, "
         "This year), metade foi resolvida em até este número de dias úteis. Os filtros do topo também valem.",
         color="blue", unit="suffix: dias úteis", decimals=1),
    stat("FCR — uma só resposta (${mes:text})", (12, y, 6, 4),
         f"""SELECT 100.0 * count(*) FILTER (WHERE respostas_agente = 1)
       / NULLIF(count(*) FILTER (WHERE respostas_agente >= 1), 0)
FROM v_tickets
WHERE {F} AND NOT aberto AND {filtro_mes("fechado_em")}""",
         "FCR (First Contact Resolution): dos tickets fechados no mês escolhido em \"Mês\" (no topo) que "
         "receberam resposta da equipe, quantos % foram resolvidos com UMA única resposta do agente. Tickets "
         "fechados sem nenhuma resposta não entram na conta. Verde: 70% ou mais. Laranja: 50% a 69%. "
         "Vermelho: abaixo de 50%.",
         th=steps(("red", None), ("orange", 50), ("green", 70)), unit="percent", decimals=0),
    stat("Abertos sem responsável", (18, y, 6, 4),
         f"SELECT count(*) FROM v_tickets WHERE {F} AND aberto AND responsavel_id IS NULL",
         "Tickets em aberto que ninguém pegou ainda.", th=steps(("green", None), ("orange", 1))),
]
y += 4

MES_FECHAMENTO = f"date_trunc('month', fechado_em AT TIME ZONE {TZ})"
BARRAS_MES = {"xField": "Mês", "orientation": "vertical", "showValue": "always",
              "groupWidth": 0.7, "barWidth": 0.9, "stacking": "none", "xTickLabelRotation": 0,
              "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
              "tooltip": {"mode": "multi", "sort": "none"}}
panels += [
    panel("barchart", "Quanto tempo levamos para resolver (por mês de fechamento)", (0, y, 12, 9),
          f"""SELECT to_char({MES_FECHAMENTO}, 'MM/YYYY') AS "Mês",
       {MEDIANA} AS "Tempo típico (metade dos tickets)",
       {P90} AS "Casos demorados (90% dos tickets)"
FROM v_tickets
WHERE {F} AND dias_uteis_resolucao IS NOT NULL AND $__timeFilter(fechado_em)
GROUP BY {MES_FECHAMENTO} ORDER BY {MES_FECHAMENTO}""",
          "Em dias úteis, para os tickets fechados em cada mês. Barra azul: metade dos tickets foi "
          "resolvida em até esse número de dias (o tempo típico). Barra roxa: 9 em cada 10 tickets foram "
          "resolvidos em até esse número de dias (mostra os casos que se arrastam). Barras menores = melhor. "
          "O primeiro mês pode estar incompleto, conforme o período selecionado.",
          options=BARRAS_MES,
          fieldConfig={"defaults": {"decimals": 0, "unit": "suffix: d", "min": 0,
                                    "color": {"mode": "palette-classic"}},
                       "overrides": [
                           ov("Tempo típico (metade dos tickets)",
                              ("color", {"mode": "fixed", "fixedColor": "blue"})),
                           ov("Casos demorados (90% dos tickets)",
                              ("color", {"mode": "fixed", "fixedColor": "purple"}))]}),
    panel("barchart", f"% resolvido em até {PRAZO} (por mês de fechamento)", (12, y, 12, 9),
          f"""SELECT to_char({MES_FECHAMENTO}, 'MM/YYYY') AS "Mês",
       {PCT_NO_PRAZO} AS "% no prazo"
FROM v_tickets
WHERE {F} AND dias_uteis_resolucao IS NOT NULL AND $__timeFilter(fechado_em)
GROUP BY {MES_FECHAMENTO} ORDER BY {MES_FECHAMENTO}""",
          f"Dos tickets fechados em cada mês, quantos % foram resolvidos em até {PRAZO}. "
          "Verde: 90% ou mais. Laranja: de 75% a 89%. Vermelho: abaixo de 75%. Barras maiores = melhor.",
          options={**BARRAS_MES, "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"}},
          fieldConfig={"defaults": {"unit": "percent", "decimals": 0, "min": 0, "max": 100,
                                    "color": {"mode": "thresholds"},
                                    "thresholds": steps(("red", None), ("orange", 75), ("green", 90))},
                       "overrides": []}),
]
y += 9

# ───────────────────────── Fluxo ─────────────────────────
panels.append(panel(
    "barchart", "Entrada × saída por ${agrupamento:text}", (0, y, 24, 9),
    f"""WITH periodos AS (
  SELECT s AS ini_local, s AT TIME ZONE {TZ} AS ini,
         (s + ('1 ' || '$agrupamento')::interval) AT TIME ZONE {TZ} AS fim
  FROM generate_series(date_trunc('$agrupamento', $__timeFrom()::timestamptz AT TIME ZONE {TZ}),
                       date_trunc('$agrupamento', $__timeTo()::timestamptz AT TIME ZONE {TZ}),
                       ('1 ' || '$agrupamento')::interval) AS s
)
SELECT CASE WHEN '$agrupamento' = 'week' THEN 'Sem. ' || to_char(w.ini_local, 'DD/MM')
            ELSE to_char(w.ini_local, 'MM/YYYY') END AS "Período",
  (SELECT count(*) FROM v_tickets WHERE {F} AND criado_em >= w.ini AND criado_em < w.fim) AS "Criados",
  (SELECT count(*) FROM v_tickets WHERE {F} AND NOT aberto AND fechado_em >= w.ini AND fechado_em < w.fim) AS "Fechados",
  (SELECT count(*) FROM v_tickets WHERE {F} AND criado_em < w.fim
      AND (aberto OR fechado_em IS NULL OR fechado_em >= w.fim)) AS "Em aberto no fim do período"
FROM periodos w
WHERE w.ini >= $__timeFrom()::timestamptz   -- só períodos que começam dentro do intervalo escolhido
ORDER BY w.ini""",
    "Escolha semana ou mês em \"Agrupar por\", no topo. Azul: tickets criados no período. "
    "Verde: tickets fechados no período. Laranja: quantos ficaram em aberto no fim do período. "
    "Se o azul fica maior que o verde por vários períodos seguidos, a fila está crescendo. "
    "Mostra só semanas/meses que começam dentro do intervalo escolhido; o último pode estar em andamento.",
    options={"xField": "Período", "orientation": "vertical", "showValue": "always", "stacking": "none",
             "groupWidth": 0.75, "barWidth": 0.9, "xTickLabelRotation": 0, "xTickLabelSpacing": 0,
             "text": {"valueSize": 11},
             "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
             "tooltip": {"mode": "multi", "sort": "none"}},
    fieldConfig={"defaults": {"decimals": 0, "min": 0, "color": {"mode": "palette-classic"}},
                 "overrides": [
                     ov("Criados", ("color", {"mode": "fixed", "fixedColor": "blue"})),
                     ov("Fechados", ("color", {"mode": "fixed", "fixedColor": "green"})),
                     ov("Em aberto no fim do período", ("color", {"mode": "fixed", "fixedColor": "orange"}))]}))
y += 9

# ───────────────────────── Satisfação (CSAT) ─────────────────────────
panels.append(row("Satisfação do cliente (CSAT)", y)); y += 1
panels += [
    stat("Avaliações recebidas (${mes:text})", (0, y, 6, 4),
         f"SELECT count(*) FROM avaliacoes WHERE {filtro_mes('avaliado_em')}",
         "Quantas avaliações de satisfação os clientes deram no mês escolhido em \"Mês\" (no topo). "
         "Considera todas as avaliações do Zoho Desk; os filtros de cliente, prioridade, responsável e status "
         "não se aplicam aqui.", color="purple"),
    stat("Avaliações positivas (${mes:text})", (0, y + 4, 6, 4),
         f"SELECT 100.0 * count(*) FILTER (WHERE nota = 'GOOD') / NULLIF(count(*), 0) "
         f"FROM avaliacoes WHERE {filtro_mes('avaliado_em')}",
         "Das avaliações recebidas no mês escolhido, quantos % foram positivas (\"Bom\"). "
         "Verde: 90% ou mais. Laranja: 75% a 89%. Vermelho: abaixo de 75%.",
         th=steps(("red", None), ("orange", 75), ("green", 90)), unit="percent", decimals=0),
    panel("barchart", "Avaliações por mês (ano corrente)", (6, y, 18, 8),
          f"""SELECT to_char(m, 'MM/YYYY') AS "Mês",
       count(a.id) FILTER (WHERE a.nota = 'GOOD') AS "Positivas",
       count(a.id) FILTER (WHERE a.nota = 'OKAY') AS "Neutras",
       count(a.id) FILTER (WHERE a.nota = 'BAD')  AS "Negativas"
FROM generate_series(date_trunc('year', now() AT TIME ZONE {TZ}), date_trunc('month', now() AT TIME ZONE {TZ}),
                     interval '1 month') AS m
LEFT JOIN avaliacoes a ON date_trunc('month', a.avaliado_em AT TIME ZONE {TZ}) = m
GROUP BY m ORDER BY m""",
          "Quantas avaliações de satisfação chegaram em cada mês do ano, separadas em positivas (Bom), "
          "neutras (Ok) e negativas (Ruim). Mostra também os meses sem nenhuma avaliação.",
          options={"xField": "Mês", "orientation": "vertical", "showValue": "auto", "stacking": "normal",
                   "groupWidth": 0.6, "barWidth": 0.9, "xTickLabelRotation": 0,
                   "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                   "tooltip": {"mode": "multi", "sort": "none"}},
          fieldConfig={"defaults": {"decimals": 0, "min": 0, "color": {"mode": "palette-classic"}},
                       "overrides": [
                           ov("Positivas", ("color", {"mode": "fixed", "fixedColor": "green"})),
                           ov("Neutras", ("color", {"mode": "fixed", "fixedColor": "yellow"})),
                           ov("Negativas", ("color", {"mode": "fixed", "fixedColor": "red"}))]}),
]
y += 8

panels += [
    panel("barchart", "Tickets por mês (ano corrente)", (0, y, 12, 8),
          f"""SELECT to_char(date_trunc('month', criado_em AT TIME ZONE {TZ}), 'MM/YYYY') AS "Mês",
       count(*) AS "Criados",
       count(*) FILTER (WHERE NOT aberto) AS "Já fechados"
FROM v_tickets
WHERE {F} AND criado_em >= {INICIO_ANO}
GROUP BY date_trunc('month', criado_em AT TIME ZONE {TZ})
ORDER BY date_trunc('month', criado_em AT TIME ZONE {TZ})""",
          options={"xField": "Mês", "orientation": "vertical", "showValue": "auto",
                   "groupWidth": 0.7, "barWidth": 0.9, "stacking": "none",
                   "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                   "tooltip": {"mode": "multi", "sort": "none"}},
          fieldConfig={"defaults": {"color": {"mode": "palette-classic"}}, "overrides": []}),
    panel("barchart", "Aging dos tickets em aberto (dias úteis)", (12, y, 6, 8),
          f"""SELECT f.nome AS "Faixa", count(t.id) AS "Tickets", f.ordem
FROM (VALUES (1, '0–2 dias', 0, 2),
             (2, '3–5 dias',   3, 5),
             (3, '6–10 dias',  6, 10),
             (4, '> 10 dias',  11, 100000)) AS f(ordem, nome, de, ate)
LEFT JOIN v_tickets t ON t.aberto AND t.dias_uteis_aberto BETWEEN f.de AND f.ate
     AND t.cliente IN ($cliente) AND t.prioridade_padrao IN ($prioridade)
     AND t.responsavel IN ($responsavel) AND t.situacao IN ($situacao)
GROUP BY f.ordem, f.nome ORDER BY f.ordem""",
          "Os tickets abertos agora, separados por há quantos dias úteis estão abertos. "
          "Verde: recém-chegados. Amarelo: vencem nos próximos dias, merecem atenção. "
          "Laranja e vermelho: já passaram do prazo de 5 dias úteis.",
          options={"xField": "Faixa", "orientation": "vertical", "showValue": "always",
                   "colorByField": "ordem", "xTickLabelRotation": 0,
                   "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                   "tooltip": {"mode": "single", "sort": "none"}},
          fieldConfig={"defaults": {"decimals": 0, "min": 0, "color": {"mode": "fixed", "fixedColor": "blue"}},
                       "overrides": [ov("ordem",
                                        ("custom.hideFrom", {"viz": True, "legend": True, "tooltip": True}),
                                        ("color", {"mode": "thresholds"}),
                                        ("thresholds", steps(("green", None), ("yellow", 2),
                                                             ("orange", 3), ("red", 4))))]}),
    panel("piechart", "Em aberto por status", (18, y, 6, 8),
          f"""SELECT situacao AS "Status", count(*) AS "Tickets" FROM v_tickets WHERE {F} AND aberto
GROUP BY situacao ORDER BY 2 DESC""",
          options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": True},
                   "pieType": "donut", "displayLabels": ["value"],
                   "legend": {"displayMode": "table", "placement": "right", "showLegend": True,
                              "values": ["value"]},
                   "tooltip": {"mode": "single", "sort": "none"}},
          fieldConfig={"defaults": {"color": {"mode": "palette-classic"}}, "overrides": []}),
]
y += 8

# ───────────────────────── Prioridade e equipe ─────────────────────────
panels.append(row("Prioridade e equipe", y)); y += 1
REGRA_PRIORIDADE = ("Regra (tickets de 2026 em diante): tarefa no ClickUp com prioridade urgent/high = Alta; "
                    "tarefa no ClickUp normal/low/sem prioridade = Média; sem tarefa no ClickUp (solicitação, "
                    "dúvida, sugestão) = Baixa. Tickets anteriores usam o campo Prioridade do Zoho.")
NOME_PRIO = "regexp_replace(prioridade_padrao, '^\\d+ - ', '')"
CORES_PRIO = steps(("red", None), ("orange", 2), ("blue", 3), ("text", 4))


def barras_horizontais(titulo, grid, sql, desc, unit, th, decimais=0, maximo=None, vazio="Sem dados no período"):
    defaults = {"unit": unit, "decimals": decimais, "min": 0, "color": {"mode": "thresholds"},
                "thresholds": th, "noValue": vazio}
    if maximo is not None:
        defaults["max"] = maximo
    return panel("bargauge", titulo, grid, sql, desc,
                 options={"reduceOptions": {"values": True, "calcs": ["lastNotNull"], "fields": ""},
                          "orientation": "horizontal", "displayMode": "basic", "valueMode": "color", "text": {"titleSize": 14, "valueSize": 18},
                          "namePlacement": "left", "showUnfilled": True, "sizing": "auto",
                          "minVizHeight": 16, "maxVizHeight": 48, "legend": {"showLegend": False}},
                 fieldConfig={"defaults": defaults, "overrides": []})


def quadros_prioridade(titulo, grid, filtro, desc):
    """Um quadro colorido por prioridade (Alta, Média, Baixa) com a contagem de tickets."""
    return panel("stat", titulo, grid,
                 f"""SELECT count(*) FILTER (WHERE prioridade_ordem = 1 AND {filtro}) AS "Alta",
       count(*) FILTER (WHERE prioridade_ordem = 2 AND {filtro}) AS "Média",
       count(*) FILTER (WHERE prioridade_ordem = 3 AND {filtro}) AS "Baixa"
FROM v_tickets WHERE {F}""",
                 desc,
                 fieldConfig={"defaults": {"unit": "none", "decimals": 0, "color": {"mode": "fixed"}},
                              "overrides": [
                                  ov("Alta", ("color", {"mode": "fixed", "fixedColor": "red"})),
                                  ov("Média", ("color", {"mode": "fixed", "fixedColor": "orange"})),
                                  ov("Baixa", ("color", {"mode": "fixed", "fixedColor": "blue"}))]},
                 options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                          "colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                          "justifyMode": "center", "orientation": "vertical", "wideLayout": True,
                          "text": {"titleSize": 14, "valueSize": 30}})


panels += [
    quadros_prioridade("Tickets criados no período, por prioridade", (0, y, 12, 4),
                       "$__timeFilter(criado_em)",
                       "Quantos tickets de cada prioridade foram abertos no período escolhido no canto superior "
                       "direito (padrão: últimos 90 dias). " + REGRA_PRIORIDADE),
    quadros_prioridade("Em aberto agora, por prioridade", (0, y + 4, 12, 4),
                       "aberto",
                       "Quantos tickets de cada prioridade estão em aberto neste momento (não depende do período)."),
    barras_horizontais(
        "Tempo típico de resolução, por prioridade", (12, y, 12, 8),
        f"""SELECT {NOME_PRIO} AS "Prioridade", {MEDIANA} AS "Dias úteis"
FROM v_tickets
WHERE {F} AND dias_uteis_resolucao IS NOT NULL AND $__timeFilter(fechado_em)
GROUP BY prioridade_padrao, prioridade_ordem ORDER BY prioridade_ordem""",
        f"Metade dos tickets de cada prioridade fechados no período foi resolvida em até esse número de "
        f"dias úteis. Verde: dentro do prazo ({PRAZO}). Laranja: até 10. Vermelho: acima de 10.",
        "suffix: dias úteis", steps(("green", None), ("orange", 5.01), ("red", 10.01)), decimais=1),
]
y += 8
panels.append(table("Por responsável", (0, y, 24, 8),
          f"""SELECT responsavel AS "Responsável",
       count(*) FILTER (WHERE aberto) AS "Em aberto",
       count(*) FILTER (WHERE vencido) AS "Vencidos",
       count(*) FILTER (WHERE NOT aberto AND $__timeFilter(fechado_em)) AS "Fechados no período",
       percentile_cont(0.5) WITHIN GROUP (ORDER BY dias_uteis_resolucao)
           FILTER (WHERE $__timeFilter(fechado_em)) AS "Mediana (dias úteis)",
       100.0 * avg(resolvido_no_prazo::int) FILTER (WHERE $__timeFilter(fechado_em)) AS "% no prazo"
FROM v_tickets
WHERE {F}
GROUP BY responsavel
HAVING count(*) FILTER (WHERE aberto OR $__timeFilter(fechado_em)) > 0
ORDER BY "Em aberto" DESC, "Fechados no período" DESC""",
          "Em aberto e Vencidos mostram a situação atual; Fechados, mediana e % no prazo usam o período.",
          [ov("Vencidos", *VERMELHO_SE_MAIOR_QUE_ZERO),
           ov("Fechados no período", GAUGE_CELL, ("color", {"mode": "continuous-BlPu"})),
           ov("Mediana (dias úteis)", ("decimals", 1)),
           ov("% no prazo", *PCT_PRAZO)]))
y += 8

# ───────────────────────── Clientes ─────────────────────────
panels.append(row("Clientes", y)); y += 1
panels += [
    table("Clientes que mais abrem tickets (período selecionado)", (0, y, 12, 11),
          f"""SELECT cliente AS "Cliente",
       count(*) AS "Tickets",
       round(count(*)::numeric / GREATEST(EXTRACT(epoch FROM ($__timeTo()::timestamptz - $__timeFrom()::timestamptz)) / 2592000, 1), 1) AS "Média / 30 dias",
       count(*) FILTER (WHERE aberto) AS "Em aberto",
       count(*) FILTER (WHERE vencido) AS "Vencidos",
       max(criado_em) AS "Último ticket"
FROM v_tickets
WHERE {F} AND $__timeFilter(criado_em)
GROUP BY cliente
ORDER BY "Tickets" DESC
LIMIT 20""",
          "Ranking de clientes por tickets criados no período do seletor de tempo (padrão: 90 dias).",
          [ov("Tickets", GAUGE_CELL, ("color", {"mode": "continuous-BlPu"})),
           ov("Vencidos", *VERMELHO_SE_MAIOR_QUE_ZERO),
           ov("Último ticket", ("unit", "dateTimeFromNow"))]),
    table("Clientes em alta (últimos 30 dias × média dos 3 meses anteriores)", (12, y, 12, 11),
          f"""WITH base AS (
  SELECT cliente,
         count(*) FILTER (WHERE criado_em >= now() - interval '30 days') AS ultimos30,
         count(*) FILTER (WHERE criado_em <  now() - interval '30 days'
                            AND criado_em >= now() - interval '120 days') / 3.0 AS media30
  FROM v_tickets
  WHERE {F} AND criado_em >= now() - interval '120 days' AND conta_id IS NOT NULL
  GROUP BY cliente
)
SELECT cliente AS "Cliente",
       ultimos30 AS "Últimos 30 dias",
       round(media30, 1) AS "Média por 30 dias (antes)",
       CASE WHEN media30 = 0 THEN NULL ELSE round(100 * (ultimos30 - media30) / media30) END AS "Variação",
       CASE WHEN media30 = 0 THEN 'Novo' WHEN ultimos30 >= 2 * media30 THEN 'Disparou'
            ELSE 'Acima da média' END AS "Sinal"
FROM base
WHERE ultimos30 >= 3 AND ultimos30 > 1.5 * media30
ORDER BY (ultimos30 - media30) DESC
LIMIT 15""",
          "Clientes com pelo menos 3 tickets nos últimos 30 dias e 50% acima da própria média dos 3 meses "
          "anteriores. Costuma indicar incidente, mudança no produto ou problema de integração. "
          "Não depende do seletor de período.",
          [ov("Variação", ("unit", "percent"), ("decimals", 0), ("noValue", "novo"),
              ("custom.cellOptions", {"type": "color-text"}),
              ("thresholds", steps(("orange", None), ("red", 100)))),
           ov("Sinal", ("custom.cellOptions", {"type": "color-text"}),
              ("mappings", [{"type": "value", "options": {
                  "Disparou": {"color": "red", "index": 0},
                  "Novo": {"color": "purple", "index": 1},
                  "Acima da média": {"color": "orange", "index": 2}}}]))]),
]
y += 11

# ───────────────────────── Vencidos ─────────────────────────
panels.append(row("Tickets vencidos", y)); y += 1
panels.append(table(
    "Tickets vencidos (clique no número para abrir no Zoho)", (0, y, 24, 10),
    f"""SELECT numero AS "Nº", assunto AS "Assunto", cliente AS "Cliente", prioridade_padrao AS "Prioridade",
       responsavel AS "Responsável", situacao AS "Status",
       dias_uteis_aberto AS "Dias úteis", criado_em AS "Aberto em",
       CASE WHEN tarefas_clickup > 0 THEN 'abrir' END AS "ClickUp",
       split_part(tarefas_clickup_urls, ' ', 1) AS clickup_url, web_url
FROM v_tickets WHERE {F} AND vencido
ORDER BY prioridade_ordem, dias_uteis_aberto DESC""",
    "Ordenado por prioridade e depois pelos mais antigos.",
    [ov("web_url", ("custom.hidden", True)),
     ov("clickup_url", ("custom.hidden", True)),
     ov("Nº", ("links", [{"title": "Abrir no Zoho Desk", "url": "${__data.fields.web_url}",
                          "targetBlank": True}]), ("custom.width", 70)),
     ov("ClickUp", ("links", [{"title": "Abrir tarefa no ClickUp", "url": "${__data.fields.clickup_url}",
                              "targetBlank": True}]), ("custom.width", 80), ("noValue", "—")),
     ov("Dias úteis", ("custom.cellOptions", {"type": "color-background"}),
        ("thresholds", steps(("orange", None), ("red", 10))), ("custom.width", 90)),
     ov("Aberto em", ("unit", "time:DD/MM/YYYY HH:mm"))],
    vazio="Nenhum ticket vencido no momento"))
y += 10
panels.append(stat(
    "Última sincronização com o Zoho", (0, y, 6, 3),
    "SELECT extract(epoch FROM valor::timestamptz) * 1000 FROM sync_estado WHERE chave = 'ultimo_sync'",
    "Quando o sync buscou dados do Zoho Desk pela última vez. Deve ser no máximo ~10 minutos atrás.",
    color="text", unit="dateTimeFromNow"))


def variavel(nome, rotulo, coluna, ordem="1"):
    q = f"SELECT DISTINCT {coluna} FROM v_tickets ORDER BY {ordem}"
    return {"type": "query", "name": nome, "label": rotulo, "datasource": DS,
            "query": q, "definition": q, "multi": True, "includeAll": True,
            "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            "refresh": 2, "sort": 0, "options": []}


dash = {
    "uid": "zohodesk-operacional",
    "title": "Zoho Desk — Operacional",
    "tags": ["zohodesk", "suporte"],
    "timezone": "America/Sao_Paulo",
    "time": {"from": "now-90d", "to": "now"},
    "refresh": "5m",
    "schemaVersion": 39,
    "editable": True,
    "graphTooltip": 1,
    "templating": {"list": [
        variavel("cliente", "Cliente", "cliente"),
        variavel("prioridade", "Prioridade", "prioridade_padrao"),
        variavel("responsavel", "Responsável", "responsavel"),
        variavel("situacao", "Status", "situacao"),
        {"type": "query", "name": "mes", "label": "Mês (FCR e CSAT)", "datasource": DS,
         "query": MES_QUERY, "definition": MES_QUERY, "multi": False, "includeAll": False,
         "current": {"selected": True, "text": "Mês atual", "value": "atual"},
         "refresh": 2, "sort": 0, "options": []},
        {"type": "custom", "name": "agrupamento", "label": "Agrupar por",
         "query": "Semana : week, Mês : month", "multi": False, "includeAll": False,
         "current": {"selected": True, "text": "Semana", "value": "week"},
         "options": [{"selected": True, "text": "Semana", "value": "week"},
                     {"selected": False, "text": "Mês", "value": "month"}]},
    ]},
    "annotations": {"list": []},
    "panels": panels,
}

SAIDA.write_text(json.dumps(dash, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"ok: {sum(p['type'] != 'row' for p in panels)} painéis -> {SAIDA}")
