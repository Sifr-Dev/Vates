# Security policy

## Reporting a vulnerability

Do not post exploit details, proof-of-concept secrets, or raw run data in a
public issue.

1. Open a GitHub issue titled `security report request` containing only a
   one-line summary and no technical detail.
2. The maintainer will reply and agree a private channel for the full report.

If that issue route is not suitable, contact the repository owner through
their GitHub profile. Reports are acknowledged by a maintainer reply on the
tracking issue; timelines depend on severity and maintainer availability.

## Supported versions

Vates is pre-1.0 (`0.1.0`). Only the `main` branch receives security fixes.
There are no supported release lines to backport to yet.

## Scope and threat model

In scope:

- The fail-closed tool policy (dangerous-tool denial, allowlists).
- Budget enforcement (step, wall-clock, tool-call budgets).
- Injection scanning of tool output and trace redaction.
- The checkpoint store and trace writer/reader.
- Replay comparison and the evaluation harness.

Worth knowing before you report:

- **SQLite checkpoints are sensitive data.** Traces are redacted before they
  reach disk, but checkpoints and returned outputs keep raw values. Never
  attach a raw `.vates/runs.db` to a report; share a redacted trace instead.
- **Synthetic canaries are intentional.** `demo.leak` in `src/vates/demo.py`
  and the `pii_redaction` scenario in `src/vates/evaluation.py` return a fake
  email, phone number, and API key on purpose so redaction can be tested end
  to end. Those values are not real secrets, and their presence in run output
  (as opposed to the trace) is the documented behavior. Please do not file a
  "leaked secret" report for them; a report *is* in scope if such a value ever
  appears unredacted in a trace file.
- The test suite, examples, and evaluation suite use the deterministic
  scripted model and make no network calls. The OpenAI-compatible adapter is
  exercised only with an injected transport in tests.
- Redaction is pattern based (email, US SSN, card-shaped, phone, and common
  provider token shapes, plus sensitive-key redaction). A regional format it
  does not cover is a legitimate report.
