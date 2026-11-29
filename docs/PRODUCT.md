# Product brief: OpsPilot v2

Status: approved plan, not yet built. The code in this repo today is version 1.

## Promise
Staff at Sweet Crumb Bakery (a fictional business in Accra) answer each customer message quickly, with a
draft that shows its sources. Anything risky goes to a person with a stated reason. "Under a minute" is a
goal to measure, not a result.

## Users
Primary: the owner or shop manager who answers messages. Secondary: the customer.

## Three moments that must be excellent
1. Open a conversation: history, orders and a cited draft are there. Pointing at a citation highlights its passage.
2. A risky message arrives: a banner names the rule that fired, approving needs a confirmation, and it is logged.
3. After a change: one command reruns the tests, and the results page shows failures against the baseline.

## Scope
Must: conversations, customer history and sample orders; model triage and cited drafts that decline when the
documents do not answer; rule-based handoff; approve, edit or reject with an audit log; versioned knowledge;
50 to 60 evaluation cases with a results page; a job queue with retries, duplicate protection and a failed list;
Telegram and email delivery; an n8n workflow that has run, with a 50-message reconciliation test; a capped demo.

Should: version comparison, edits turned into test cases, a knowledge-gap queue, keyboard triage and a command
menu, an urgency timer, a smaller Make version, a short video.

Not now: visual workflow builder, service levels, assignment rules, ratings, broadcasts, automatic sending, a real
WhatsApp connection, user accounts.

## Decisions
| Decision | Reason | Cost |
|---|---|---|
| A person approves every reply | A wrong price or allergy answer is worse than a slow one | Less time saved |
| Rules decide handoff; a model may add a reason, never remove one | Safety must not depend on model self-confidence | Some extra review |
| FastAPI and Pydantic; plain JavaScript with no build step | Recognised framework; runs on a modest laptop and network | Packages to install |
| Keyword search by default; embeddings only as a measured comparison | The document set is small | Weaker on unusual wording until measured |
| Rules fallback when the model fails or a cap is reached, and the screen says so | The demo keeps working and stays honest | Plainer replies in fallback |
| Public demo model stays off until launch, then runs with caps on a demo-only key | Cost and quota protection | No public AI before launch |

## Safety limits for the public demo
150 model runs a day in total, 10 per visitor workspace, 600 characters per message, 8-second timeout, an
off switch, and made-up data only.

## Measures (to be measured, not yet known)
Time from message to reply, drafts approved without edits, missed hard handoffs (target zero), latency and
cost per 100 messages.
