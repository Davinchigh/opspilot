# Evaluation log

## 2026-11-26: quantity read from an article
- Problem (dev case `dev-03`): "How much is an 8 inch celebration cake?" extracted quantity 1.
- Change: outside orders, "a" or "an" is no longer read as a quantity.
- Dev field accuracy: 0.929 before, 1.000 after. Test scores unchanged.

## 2026-11-26: drafts quoted whole document sections
- Problem: an order reply listed unrelated text and no price.
- Change: replies quote only the matching sentences; orders also look up price and delivery fee.
- Scores unchanged. Covered by a new test. Reply quality itself is not scored yet (roadmap).

## 2026-11-26: first run with a real model
- Model: `gemini-3.5-flash-lite` through its OpenAI-compatible API, `--pace 8`. Written up on 2026-11-28
  from the saved result files in `evals/published/2026-11-26/`.
- Test (22 cases), rules then model: intent 0.864 and 0.909, fields 1.000 and 0.952, escalation recall
  1.000 and 0.818, escalation precision, retrieval and injection recall 1.000 for both. Model median
  5.1 s, no fallbacks.
- Model failures on test: `test-16` quantity not read; `test-27` and `test-31` wrong intent; `test-33`
  and `test-34` not escalated.
- Dev (12 cases), model: all 1.000 except escalation precision 0.833, with 5 rules fallbacks (median 9.2 s).
- Cost not measured (token prices not set).
