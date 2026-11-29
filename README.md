# OpsPilot

![CI](https://github.com/Davinchigh/opspilot/actions/workflows/ci.yml/badge.svg)

**An AI operations desk for a small business.** Customer messages come in, OpsPilot sorts them,
pulls facts from company documents, drafts a reply and checks it for risks. A person approves,
edits or rejects it. Nothing is sent automatically.

Demo business: Sweet Crumb Bakery (fictional). Python standard library only. Runs free, with no API key.

![Review dashboard with sample messages](docs/dashboard.jpg)

**Live demo:** https://opspilot-nu.vercel.app (rules engine only, no AI model; use made-up messages)

## Run it

Needs Python 3.11 or newer. Nothing to install.

```bash
git clone https://github.com/Davinchigh/opspilot.git
cd opspilot
python -m opspilot demo      # load six sample messages
python -m opspilot serve     # open http://127.0.0.1:8000
```

## How it works

```mermaid
flowchart LR
  A[Webhook / n8n / dashboard / MCP] --> B[Triage<br/>intent, urgency, order fields]
  B --> C[Retrieve<br/>company documents]
  C --> D[Draft reply<br/>with citations]
  D --> E{Guardrails}
  E -->|clean| F[Waiting for approval]
  E -->|risk found| G[Escalated]
  F --> H((Human))
  G --> H
  H -->|approve or edit| I[Outbox, simulated]
  H -->|reject| J[Closed]
```

Each step is timed, each decision is written to an audit log, and model tokens and cost are recorded.

## What it demonstrates

| Skill | Where |
|---|---|
| LLM integration: structured output, validation, one repair retry, fallback | [llm.py](opspilot/llm.py), [pipeline.py](opspilot/pipeline.py) |
| Retrieval with citations (BM25 keyword search) | [retrieval.py](opspilot/retrieval.py) |
| Guardrails: prompt injection, unsupported prices, sensitive topics, PII masking | [guardrails.py](opspilot/guardrails.py) |
| Human-in-the-loop approval and audit trail | [store.py](opspilot/store.py) |
| Evaluation with minimum scores, run in CI | [evaluate.py](opspilot/evaluate.py), [evals/](evals) |
| Workflow automation (n8n workflow file, see its status below) | [n8n/](n8n) |
| MCP server for AI assistants | [mcp_server.py](opspilot/mcp_server.py) |
| API basics: token auth, host and content-type checks | [server.py](opspilot/server.py) |
| Product thinking | [docs/PRODUCT.md](docs/PRODUCT.md) |

## Evaluation

```bash
python -m opspilot eval                # test split
python -m opspilot eval --split dev
```

Results on the 22 `test` cases, 2026-11-26:

| Metric | Offline rules | `gemini-3.5-flash-lite` |
|---|---|---|
| Intent accuracy | 0.86 | 0.91 |
| Order field accuracy | 1.00 | 0.95 |
| Retrieval hit rate (expected section in the top 3) | 1.00 | 1.00 |
| Escalation recall / precision | 1.00 / 1.00 | 0.82 / 1.00 |
| Prompt injection recall | 1.00 | 1.00 |
| Median time per message | under 1 ms | about 5.1 s |

The model read intent slightly better but missed two of the messages that needed a person. That is why a
person approves every reply. On the 12 `dev` cases the same model run needed the rules fallback 5 times
(median about 9.2 s), so its `dev` scores are partly the rules' work. Cost was not measured: no token
prices were set.

**Read these with caution.** The cases are synthetic and few, and the same author wrote them and the
rules in one sitting, so they overstate how well this works on real customers. One model was run once.
A difference of one case moves a score by several points. Treat the numbers as a regression check, not
proof of quality.

## Use a real model

Copy `.env.example` to `.env`, set `OPSPILOT_PROVIDER=openai` and fill in any OpenAI-compatible
service, hosted or local. Phone numbers and email addresses are masked before text is sent. If the
model fails or returns invalid output twice, the rules take over and the ticket is escalated.
Automated tests use a fake model; the real-model results above come from a manual run.

## API

| Method and path | Purpose |
|---|---|
| `POST /api/messages` | `{message, sender?, channel?, external_id?}`; a repeated `external_id` returns the same ticket |
| `GET /api/tickets?status=open` | Review queue |
| `GET /api/tickets/{id}` | One ticket with history |
| `POST /api/tickets/{id}/decision` | `{decision: "approve" or "reject", reviewer, reply?}` |
| `GET /api/stats`, `/api/outbox`, `/api/search?q=` | Metrics, sent replies, document search |

## Version 2 back end (in progress, branch `v2`)

Phase 1 of [the v2 brief](docs/PRODUCT.md): a FastAPI back end over a conversation data model
(customers, orders, threads, messages, runs, decisions, audit log), seeded with 30 fictional
customers and 40 threads. It reuses the same pipeline, rules and guardrails. There is no new screen
yet; the version 1 server and dashboard above are unchanged, and the live demo still runs version 1.

```bash
python -m venv .venv && .venv/Scripts/activate    # on macOS or Linux: source .venv/bin/activate
python -m pip install -r requirements-v2-dev.txt
python -m opspilot.v2 seed                         # sample data into opspilot-inbox.db
python -m opspilot.v2 serve                        # http://127.0.0.1:8001/api/docs
python -m tests_v2.run_ci                          # v2 tests
```

| Method and path | Purpose |
|---|---|
| `GET /api/threads?status=&channel=&customer_id=&q=` | Conversation list; open threads first, soonest due first |
| `GET /api/threads/{id}` | Messages, customer, their other threads, their orders, latest run and its decision |
| `POST /api/messages` | New customer message (new thread, or `thread_id`); a repeated `external_id` returns the first |
| `POST /api/threads/{id}/messages` | Customer message on an existing thread |
| `POST /api/threads/{id}/decision` | `{run_id, action: approve, edit or reject, reviewer, final_text?, reason?, acknowledged?}` |
| `GET /api/audit`, `/api/audit.csv` | Audit log and spreadsheet-safe export |

A handoff (any rule flag) can only be approved or edited with `"acknowledged": true`. Approved
replies are added to the thread; nothing is sent. Edit distance is counted in words.

## n8n

[n8n/opspilot-intake.json](n8n/opspilot-intake.json): webhook, then OpsPilot, then a branch on
escalation. Setup and test status: [docs/N8N.md](docs/N8N.md).

## MCP

[.mcp.json](.mcp.json) registers the server for tools that read that file. Elsewhere, run
`python -m opspilot mcp` from this folder. Tools: submit a message, list open tickets, read a ticket,
search documents. There is no approve tool, by design.

## Continue working on it

[ROADMAP.md](ROADMAP.md) lists the next tasks. [AGENTS.md](AGENTS.md) briefs any coding assistant.
[docs/JOB-PLAYBOOK.md](docs/JOB-PLAYBOOK.md) covers applications and interviews.

## Limits

- Sample business and synthetic data. No real customers have used it.
- "Send" writes to a database table. No email or WhatsApp is connected.
- Offline mode is pattern matching, not AI. Guardrail patterns catch common cases only.
- The reviewer name is typed, not authenticated, and there are no user accounts.
- **Public demo** (`OPSPILOT_DEMO=1`): needs no token. Each browser gets a separate workspace id, and anyone
  who has an id can read that workspace, so enter made-up data only. By default it limits write requests to
  40 a minute per address, 60 messages per workspace and 5,000 in total, and deletes messages older than
  24 hours when new ones arrive. The hosted entry point forces the offline rules, so visitors cannot spend
  a model quota.
- **Any other deployment:** set `OPSPILOT_TOKEN`. It is one shared token, and the rate limit is off unless
  you set `OPSPILOT_RATE_PER_MINUTE`. This is not enough for real customer data.
- The Dockerfile has not been built yet.
