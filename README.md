# Dashboard Operacional de Suporte — Zoho Desk + Grafana

> **English summary** — An operational dashboard for a customer support team that uses **Zoho Desk**.
> A small **Python** service syncs tickets through the Zoho Desk REST API (OAuth) into **PostgreSQL**, and
> **Grafana** shows backlog, overdue tickets by *business days* (holidays included), resolution time, FCR,
> CSAT and the customers that open the most tickets. Ticket priority is derived automatically from the
> linked **ClickUp** task and written back to Zoho Desk, and **email alerts** warn about overdue tickets,
> customers waiting for a reply and sync failures. Everything runs with **Docker Compose**, and a
> **demo mode with fictitious data** lets anyone try it without a Zoho account.
>
> *All data shown in this repository is fictitious.*

<p align="center">
  <img src="docs/img/dashboard-visao-completa.png" alt="Visão completa do dashboard (dados fictícios)" width="720">
  <br><sub>Visão completa do dashboard — <b>dados fictícios</b></sub>
</p>

## Por que existe

O time de suporte precisava responder rapidamente perguntas do dia a dia que o Zoho Desk não mostra
de forma direta:

- Quantos tickets estão em aberto e **quantos já passaram do prazo** de 5 dias úteis?
- O time está **dando conta da demanda** ou a fila está crescendo?
- Quanto tempo levamos para resolver, e os **casos demorados** estão piorando?
- Quais **clientes** mais abrem tickets, e algum deles **disparou** de repente?
- Os tickets realmente urgentes estão com a **prioridade certa**?

O Grafana não tem conector oficial para o Zoho Desk, e a API devolve no máximo 100 tickets por chamada.
Por isso o projeto usa um banco no meio: o dashboard fica rápido e as regras de negócio ficam sob controle.

## Arquitetura

```mermaid
flowchart LR
    Z[Zoho Desk API] -->|tickets, comentários,<br/>conversas, avaliações| S[Sync em Python<br/>a cada 10 min]
    C[ClickUp API] -->|prioridade das tarefas| S
    S -->|grava| P[(PostgreSQL)]
    S -->|prioridade calculada| Z
    P --> G[Grafana]
    G -->|dashboard| U[Time de suporte]
    G -->|alertas por e-mail| E[Caixa de entrada]
```

Três containers Docker: **PostgreSQL**, o **sync** (Python) e o **Grafana**. O Grafana é configurado
inteiramente por arquivos (conexão com o banco, dashboard, alertas e modelo de e-mail), então tudo sobe
pronto com um comando.

## Funcionalidades

**Dashboard**
- Visão geral: tickets no ano, em aberto, **vencidos (> 5 dias úteis)** e clientes ativos.
- Resolução: % resolvido no prazo, **mediana** do tempo de resolução, **FCR** (resolvido com uma única
  resposta do agente) e tickets sem responsável.
- Tempo de resolução por mês (tempo típico × casos demorados — percentil 90).
- Entrada × saída por **semana ou mês**, com o tamanho da fila no fim de cada período.
- **CSAT**: avaliações recebidas por mês e % de positivas.
- Aging dos tickets abertos, abertos por status, volume e tempo por **prioridade**, carga por **responsável**.
- Ranking de clientes e **clientes em alta** (volume dos últimos 30 dias contra a média do próprio cliente).
- Lista de tickets vencidos com link direto para o Zoho Desk e para a tarefa no ClickUp.
- Filtros por cliente, prioridade, responsável, status e mês.

**Regras de negócio**
- **Dias úteis** calculados no PostgreSQL, descontando fins de semana e feriados (nacionais, estaduais e
  municipais configuráveis).
- **Prioridade automática**: o sync lê os comentários dos tickets, encontra links de tarefas do ClickUp e
  usa a prioridade da tarefa (urgent/high → Alta, normal/low → Média, sem tarefa → Baixa). O resultado é
  gravado de volta no Zoho Desk, com **histórico de alterações** e **travas de segurança** (só grava com
  dados completos e bloqueia alterações em massa acima de um limite).
- **FCR** e alerta de cliente sem resposta a partir da conversa (threads) de cada ticket.

**Alertas por e-mail** (modelo HTML próprio, em português)
- Ticket vencido.
- Cliente com 3 ou mais mensagens seguidas sem resposta da equipe.
- Sync parado.

![Visão geral e resolução](docs/img/01-visao-geral-e-resolucao.png)

| CSAT e fila | Prioridade e equipe |
|---|---|
| ![CSAT e fila](docs/img/02-csat-e-fila.png) | ![Prioridade e equipe](docs/img/03-prioridade-e-equipe.png) |

![Clientes e vencidos](docs/img/04-clientes-e-vencidos.png)

## Experimentar sem Zoho (modo demonstração)

Precisa só do Docker:

```bash
docker compose -f docker-compose.demo.yml -p zdemo up -d --build
```

Abra **http://localhost:3001** (acesso sem login, somente visualização). O script
[`demo/gerar_dados_demo.py`](demo/gerar_dados_demo.py) cria clientes, agentes, tickets, tarefas e
avaliações **fictícios**, com datas relativas a hoje. Para remover:

```bash
docker compose -f docker-compose.demo.yml -p zdemo down -v
```

## Usar com um Zoho Desk de verdade

1. Crie um **Self Client** em [api-console.zoho.com](https://api-console.zoho.com) e gere um código com o escopo
   `Desk.tickets.READ,Desk.tickets.UPDATE,Desk.contacts.READ,Desk.basic.READ,Desk.settings.READ,Desk.search.READ`.
2. Copie `.env.example` para `.env` e preencha Client ID, Client Secret e o ID da organização.
3. Troque o código pelo refresh token e coloque em `ZOHO_REFRESH_TOKEN` no `.env`:
   - Windows: `powershell -ExecutionPolicy Bypass -File .\gerar-token.ps1` (pede o código e já grava no `.env`).
   - Linux/macOS:

     ```bash
     curl -s -X POST https://accounts.zoho.com/oauth/v2/token \
       -d grant_type=authorization_code -d client_id=SEU_CLIENT_ID \
       -d client_secret=SEU_CLIENT_SECRET -d code=CODIGO_GERADO
     ```

     e copie o valor de `refresh_token` da resposta.
4. (Opcional) Token do ClickUp e dados de SMTP para os alertas, no `.env`.
5. Suba tudo:

   ```bash
   docker compose up -d --build
   ```

6. Acesse **http://localhost:3000** (usuário `admin`, senha do `GRAFANA_ADMIN_PASSWORD`).

A gravação de prioridade no Zoho vem **desligada** (`ZOHO_GRAVAR_PRIORIDADE=false`). Antes de ligar,
simule o que mudaria:

```bash
docker compose run --rm sync python aplicar_prioridade_zoho.py
```

## Estrutura

```
docker-compose.yml           Postgres + sync + Grafana
docker-compose.demo.yml      modo demonstração com dados fictícios
sync/sync.py                 sync com a API do Zoho Desk e do ClickUp (OAuth, paginação, retry, incremental)
sync/schema.sql              tabelas, função de dias úteis, regra de prioridade e a view usada pelo Grafana
sync/aplicar_prioridade_zoho.py  grava a prioridade no Zoho (simulação, backup e desfazer)
ferramentas/gerar_dashboard.py   gera o JSON do dashboard (painéis, SQL, cores e filtros) a partir de Python
grafana/provisioning/        datasource, dashboard e regras de alerta
grafana/emails/              modelo HTML dos e-mails de alerta
demo/gerar_dados_demo.py     gerador de dados fictícios
gerar-token.ps1              troca o código OAuth do Zoho pelo refresh token
```

## Decisões de projeto

- **Banco intermediário em vez de plugin REST no Grafana**: a API do Zoho é paginada (100 por vez) e não
  calcula dias úteis nem cruza dados com o ClickUp; com o PostgreSQL as consultas ficam rápidas e as regras
  ficam versionadas em SQL.
- **Sync incremental**: a cada ciclo busca só os tickets alterados (ordenados por data de modificação) e
  relê comentários/conversas apenas quando a contagem muda; uma vez por dia faz uma carga completa, que
  também remove tickets excluídos.
- **Mediana e percentil 90 em vez de média**: poucos tickets muito atrasados distorcem a média; a mediana
  mostra o caso típico e o percentil 90 mostra o tamanho dos atrasos.
- **Dashboard como código**: o JSON do Grafana é gerado por um script Python, o que evita editar à mão um
  arquivo enorme e deixa as mudanças revisáveis.
- **Segurança**: usuário somente leitura para o Grafana no banco, segredos apenas no `.env` (fora do Git) e
  travas antes de qualquer escrita no Zoho.

## Tecnologias

Python · PostgreSQL · Grafana (OSS) · Docker / Docker Compose · Zoho Desk REST API (OAuth 2.0) ·
ClickUp API · SMTP · PowerShell

## Sobre

Projeto desenvolvido para o time de suporte de uma fintech, com apoio de IA generativa (Claude) na
implementação. Todos os nomes, números e prints deste repositório são **fictícios**.

Autor: **Cauã dos Santos de Jesus** — [LinkedIn](https://www.linkedin.com/in/cauasantos/)

Licença: [MIT](LICENSE)
