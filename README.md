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

Results on the 22 `test` cases, 2026-11-26, with the original 10 knowledge sections:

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

**Update, 2026-11-30:** the documents grew from 10 to 47 sections. With the offline rules, `test`
retrieval hit rate fell from 1.000 to 0.889 (8 of 9, gate 0.7); the other offline scores did not change,
and every `dev` score is still 1.000. The model was not run again, so its column describes the old
documents. One reply got worse without failing a score: "price of cupcakes pls" got a cake-decoration
sentence in a draft of the new documents. A wording change fixed that cause after the same fault showed
up in the sample data. Because of this, `test` is no longer a clean held-out set for these documents.
See [the evaluation log](docs/EVAL-LOG.md).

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
yet. The version 1 server and dashboard code is unchanged but reads the same, now larger, documents.
Nothing from this branch has been deployed.

Phase 2 adds knowledge and search: 47 document sections, a version label on every run, abstention and a
knowledge-gap list (below).

```bash
python -m venv .venv && .venv/Scripts/activate    # on macOS or Linux: source .venv/bin/activate
python -m pip install -r requirements-v2-dev.txt
python -m opspilot.v2 seed                         # sample data into opspilot-inbox.db
python -m opspilot.v2 serve                        # http://127.0.0.1:8001/api/docs
python -m opspilot.v2 retrieval                    # search and abstention scores, writes a result file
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
| `GET /api/knowledge` | Knowledge version label, documents and their sections |
| `GET /api/knowledge-gaps?reason=&limit=&offset=` | Questions this workspace's flow abstained on, newest first |

A handoff (any rule flag) can only be approved or edited with `"acknowledged": true`. Approved
replies are added to the thread; nothing is sent. Edit distance is counted in words.

### Knowledge version

`k-` plus a hash of every section's id and text. The same documents give the same label on any machine;
any edit gives a new one. Each run stores its label and the passages it retrieved. Old versions of whole
documents are not stored (Git has them), and there is no publishing screen.

### When the flow abstains

The draft becomes a fixed holding reply, the thread is handed to a person, the run stores a reason code
and a knowledge-gap row is written (SQLite; the SQL is written for Postgres too but not run on it).

| Reason code | When |
|---|---|
| `no_relevant_source`, `low_retrieval_score` | The best section shares no word with the message, or matches too weakly |
| `no_citation`, `invalid_citation` | A question is answered with no citation, or a citation was not retrieved |
| `unsupported_price`, `unsupported_fee`, `unsupported_date` | An amount, free offer, date, time or period is not in the cited sections |
| `unsupported_allergen_claim` | An allergen sentence is not a whole sentence of a cited section |
| `unsafe_input` | Prompt injection. No gap row: it is not a missing document |

The match check applies to questions, unclassified messages other than thanks, and orders for items the
rules do not know. Complaints and cancellations keep their own replies, so an off-topic message that the
rules read as one is not caught by it. The claim checks apply to every draft. These are pattern checks:
they do not catch a right number attached to the wrong item ("Tema costs GHS 25"), and they refuse correct
allergen paraphrases and any date repeated from the customer that the sources lack.

In Phase 1, `abstained` meant "the draft cites nothing". Rows from then have no `abstain_reason`.

### Search and abstention scores

[evals/retrieval.jsonl](evals/retrieval.jsonl) has 60 `dev` and 60 `heldout` questions: in each, 40 with
one expected section and 20 the documents do not answer. Results on 2026-11-30, knowledge
`k-39d600bc5e3d`, offline rules ([full result](evals/published/2026-11-30/retrieval.json)):

| Measure | Dev | Held-out |
|---|---|---|
| Search top-1 | 27/40 (0.675) | 28/40 (0.700) |
| Search top-3 | 36/40 (0.900) | 34/40 (0.850) |
| Out-of-scope cases that abstained | 20/20 | **19/20** |
| Answerable cases that abstained anyway | 7/40 | 9/40 |
| Answerable cases answered, citing the expected section | 24/40 | 22/40 |
| Answerable cases not abstained but without the expected section | 9/40 | 9/40 |

- **The target of every out-of-scope case abstaining is not met.** "Can I buy your cake recipe?" got the
  shelf-life section. It has not been tuned away.
- **Wrong answers are the bigger risk.** In the last row, 6 dev and 5 held-out cases are questions that
  got a different section with no flag. Of the rest, the rules read 2 dev and 1 held-out questions as
  orders and answered "we have noted your order", also with no flag. The others (1 dev, 3 held-out) got
  the flagged complaint apology; two of them were plain questions containing the word "late". A reviewer
  must read the customer's message and the cited passage, not only the draft.
- **How the threshold was chosen.** A case passes if its best BM25 score is at least 5.133 or that section
  holds at least 0.437 of the message's word weight (IDF). `python -m opspilot.v2 retrieval --tune`
  compares score only, coverage only, both and either on dev rows: first the most out-of-scope cases
  declined, then the most answers citing the expected section, then the fewest without it. Cutoffs sit
  half way between neighbouring dev values. Dev scores are therefore optimistic, and the margins are thin.
- **Held-out.** Its rows were committed before the threshold code existed, and no code, threshold or
  document changed after it was first scored. CI checks floors on dev only.
- **Limits.** One author wrote the documents, rules and both splits, after seeing the version 1 test
  failures described above. The search itself is the unchanged BM25: no synonyms, little stemming
  ("freeze" does not find "Freezing"). Real customers will word things differently.

## n8n

[n8n/opspilot-intake.json](n8n/opspilot-intake.json): webhook, then OpsPilot, then a branch on
escalation. Setup and test status: [docs/N8N.md](docs/N8N.md).

## MCP

Run `python -m opspilot mcp` from this folder to start the MCP server. Tools: submit a message, list open tickets, read a ticket,
search documents. There is no approve tool, by design.

## Continue working on it

[ROADMAP.md](ROADMAP.md) lists the next tasks.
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
- The v2 tables have only run on SQLite. Postgres has not been tried.
- The Dockerfile has not been built yet.

---

Built by [Benedict Frimpong Boateng](https://benedict-frimpong-boateng.vercel.app), with AI coding assistants (Claude Code) helping with parts of the implementation and review. Design decisions, testing and verification are mine.
