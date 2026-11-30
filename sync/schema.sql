-- Schema do espelho Zoho Desk -> Postgres (idempotente)

CREATE TABLE IF NOT EXISTS contas (
    id            TEXT PRIMARY KEY,
    nome          TEXT,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tickets (
    id             TEXT PRIMARY KEY,
    numero         TEXT,
    assunto        TEXT,
    status         TEXT,
    status_tipo    TEXT,          -- Open | On Hold | Closed
    prioridade     TEXT,
    canal          TEXT,
    conta_id       TEXT,
    contato_id     TEXT,
    departamento_id TEXT,
    responsavel_id TEXT,
    criado_em      TIMESTAMPTZ NOT NULL,
    fechado_em     TIMESTAMPTZ,
    modificado_em  TIMESTAMPTZ,
    vence_em       TIMESTAMPTZ,
    web_url        TEXT,
    sincronizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_tickets_criado ON tickets (criado_em);
CREATE INDEX IF NOT EXISTS ix_tickets_status ON tickets (status_tipo);
CREATE INDEX IF NOT EXISTS ix_tickets_conta  ON tickets (conta_id);
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS num_comentarios   INT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS comentarios_lidos INT;   -- quantos comentários já foram lidos
-- conversa (threads) dos tickets abertos: mensagens seguidas do cliente sem resposta da equipe
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS num_threads INT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS threads_lidos INT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS msgs_cliente_seguidas INT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS msgs_cliente_desde TIMESTAMPTZ;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS respostas_agente INT;   -- respostas da equipe ao cliente (para o FCR)

-- Configurações editáveis (UPDATE config SET valor=... WHERE chave=...)
CREATE TABLE IF NOT EXISTS config (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
INSERT INTO config VALUES
    -- a partir desta data a prioridade vem da regra do ClickUp; antes dela, do campo do Zoho
    ('prioridade_regra_desde', '2026-01-01'),
    -- alerta "cliente insistindo": a partir de quantas mensagens seguidas do cliente sem resposta
    ('alerta_msgs_cliente_seguidas', '3')
ON CONFLICT (chave) DO NOTHING;

-- Tarefas do ClickUp citadas nos comentários dos tickets
CREATE TABLE IF NOT EXISTS ticket_clickup (
    ticket_id TEXT NOT NULL,
    task_id   TEXT NOT NULL,          -- id da URL (pode ser id curto ou custom id, ex.: HB-1273)
    PRIMARY KEY (ticket_id, task_id)
);
-- Avaliações de satisfação (CSAT) que os clientes deram nos tickets
CREATE TABLE IF NOT EXISTS avaliacoes (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT,
    conta_id    TEXT,
    agente_id   TEXT,
    nota        TEXT,          -- GOOD | OKAY | BAD
    comentario  TEXT,
    avaliado_em TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_avaliacoes_data ON avaliacoes (avaliado_em);

-- Registro de toda prioridade que o sync gravou no Zoho (auditoria e para desfazer)
CREATE TABLE IF NOT EXISTS historico_prioridade (
    id         BIGSERIAL PRIMARY KEY,
    ticket_id  TEXT NOT NULL,
    numero     TEXT,
    de         TEXT,
    para       TEXT,
    motivo     TEXT,
    gravado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS clickup_tarefas (
    task_id       TEXT PRIMARY KEY,
    prioridade    TEXT,               -- urgent | high | normal | low | NULL (sem prioridade)
    nome          TEXT,
    tipo          TEXT,
    status        TEXT,
    url           TEXT,
    encontrada    BOOLEAN NOT NULL DEFAULT true,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS feriados (
    data DATE PRIMARY KEY,
    nome TEXT
);

CREATE TABLE IF NOT EXISTS sync_estado (
    chave TEXT PRIMARY KEY,
    valor TEXT,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Dias úteis decorridos: conta os dias úteis D com data(inicio) < D <= data(fim),
-- no fuso de São Paulo, excluindo sábados, domingos e a tabela de feriados.
-- Ex.: aberto na segunda; na segunda seguinte = 5 dias úteis; na terça = 6 (vencido).
CREATE OR REPLACE FUNCTION dias_uteis(inicio TIMESTAMPTZ, fim TIMESTAMPTZ)
RETURNS INTEGER LANGUAGE sql STABLE AS $$
    SELECT COUNT(*)::int
    FROM generate_series(
             (inicio AT TIME ZONE 'America/Sao_Paulo')::date + 1,
             (fim    AT TIME ZONE 'America/Sao_Paulo')::date,
             interval '1 day') AS d
    WHERE EXTRACT(ISODOW FROM d) < 6
      AND NOT EXISTS (SELECT 1 FROM feriados f WHERE f.data = d::date);
$$;

CREATE TABLE IF NOT EXISTS agentes (
    id            TEXT PRIMARY KEY,
    nome          TEXT,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Tradução das prioridades do campo do Zoho para a escala do dashboard.
-- Vale só para tickets criados ANTES de config.prioridade_regra_desde.
-- Para mudar: altere direto no banco (UPDATE prioridade_mapa ...).
-- Valores que não estiverem aqui aparecem no dashboard com o nome original.
CREATE TABLE IF NOT EXISTS prioridade_mapa (
    original    TEXT PRIMARY KEY,
    padronizada TEXT NOT NULL,
    ordem       INT  NOT NULL      -- 1 = mais urgente
);
-- versão 2 da escala (3 níveis). Aplicada uma única vez, para não apagar ajustes manuais depois.
DO $$
BEGIN
    IF COALESCE((SELECT valor FROM config WHERE chave = 'prioridade_mapa_versao'), '1') <> '2' THEN
        DELETE FROM prioridade_mapa;
        INSERT INTO prioridade_mapa (original, padronizada, ordem) VALUES
            ('Crítica', '1 - Alta',  1), ('P1', '1 - Alta',  1),
            ('Alta',    '1 - Alta',  1), ('P2', '1 - Alta',  1),
            ('Média',   '2 - Média', 2), ('P3', '2 - Média', 2),
            ('Baixa',   '3 - Baixa', 3), ('P4', '3 - Baixa', 3),
            ('Baixa: Operação segue funcionando', '3 - Baixa', 3);
        INSERT INTO config VALUES ('prioridade_mapa_versao', '2')
            ON CONFLICT (chave) DO UPDATE SET valor = '2';
    END IF;
END $$;

-- View usada pelo Grafana (recriada a cada ciclo do sync, dentro de uma transação)
DROP VIEW IF EXISTS v_tickets;
CREATE VIEW v_tickets AS
SELECT t.*,
       COALESCE(c.nome, '(sem conta)')                                   AS cliente,
       COALESCE(ag.nome, CASE WHEN t.responsavel_id IS NULL
                              THEN '(sem responsável)' ELSE '(agente ' || t.responsavel_id || ')' END)
                                                                         AS responsavel,
       p.prioridade_padrao,
       p.prioridade_ordem,
       p.prioridade_motivo,
       cu.n_tarefas                                                      AS tarefas_clickup,
       cu.urls                                                           AS tarefas_clickup_urls,
       COALESCE(t.status, '(sem status)')                                AS situacao,
       a.aberto,
       CASE WHEN a.aberto THEN dias_uteis(t.criado_em, now()) END       AS dias_uteis_aberto,
       (a.aberto AND dias_uteis(t.criado_em, now()) > 5)                AS vencido,
       r.dias_uteis_resolucao,
       (r.dias_uteis_resolucao <= 5)                                     AS resolvido_no_prazo
FROM tickets t
LEFT JOIN contas c           ON c.id = t.conta_id
LEFT JOIN agentes ag         ON ag.id = t.responsavel_id
LEFT JOIN prioridade_mapa pm ON pm.original = t.prioridade
-- tarefas do ClickUp ligadas ao ticket
CROSS JOIN LATERAL (
    SELECT count(*)                                                AS n_tarefas,
           bool_or(ct.prioridade IN ('urgent', 'high'))            AS tem_alta,
           string_agg(DISTINCT COALESCE(ct.prioridade, 'sem prioridade'), ', ') AS prioridades,
           string_agg(DISTINCT COALESCE(ct.url, 'https://app.clickup.com/t/' || tc.task_id), ' ') AS urls
    FROM ticket_clickup tc
    LEFT JOIN clickup_tarefas ct ON ct.task_id = tc.task_id
    WHERE tc.ticket_id = t.id
) cu
-- Regra de prioridade:
--   tickets a partir de config.prioridade_regra_desde:
--     tem tarefa no ClickUp com prioridade urgent/high  -> Alta
--     tem tarefa no ClickUp (normal, low ou sem prioridade) -> Média
--     não tem tarefa no ClickUp (solicitação, dúvida, sugestão) -> Baixa
--   tickets anteriores: campo Prioridade do Zoho, traduzido por prioridade_mapa
CROSS JOIN LATERAL (
    SELECT CASE
             WHEN t.criado_em < (SELECT valor::date FROM config WHERE chave = 'prioridade_regra_desde')
                  THEN COALESCE(pm.padronizada, t.prioridade, '4 - Sem prioridade')
             WHEN cu.tem_alta     THEN '1 - Alta'
             WHEN cu.n_tarefas > 0 THEN '2 - Média'
             ELSE '3 - Baixa'
           END AS prioridade_padrao,
           CASE
             WHEN t.criado_em < (SELECT valor::date FROM config WHERE chave = 'prioridade_regra_desde')
                  THEN COALESCE(pm.ordem, CASE WHEN t.prioridade IS NULL THEN 4 ELSE 5 END)
             WHEN cu.tem_alta     THEN 1
             WHEN cu.n_tarefas > 0 THEN 2
             ELSE 3
           END AS prioridade_ordem,
           CASE
             WHEN t.criado_em < (SELECT valor::date FROM config WHERE chave = 'prioridade_regra_desde')
                  THEN 'Campo do Zoho (ticket antigo)'
             WHEN cu.n_tarefas > 0 THEN 'Tarefa no ClickUp (' || cu.prioridades || ')'
             ELSE 'Sem tarefa no ClickUp'
           END AS prioridade_motivo
) p
CROSS JOIN LATERAL (SELECT COALESCE(t.status_tipo, '') <> 'Closed' AS aberto) a
CROSS JOIN LATERAL (SELECT CASE WHEN NOT a.aberto AND t.fechado_em IS NOT NULL
                                THEN dias_uteis(t.criado_em, t.fechado_em) END AS dias_uteis_resolucao) r;

-- Usuário somente-leitura para o Grafana
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'grafana_ro') THEN
        CREATE ROLE grafana_ro LOGIN PASSWORD 'grafana_ro';
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_ro;
