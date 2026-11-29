# Vates

<img src="assets/negative-mark.svg" alt="Negative" width="64" height="64">

**English** | [العربية](README.ar.md)

A replayable, guarded, evaluable LLM agent runtime — plan DAGs, SQLite checkpoints, tool policy, budgets, and an attack-scenario evaluation suite.

![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
[![CI](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml/badge.svg)](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml)
![License](https://img.shields.io/badge/license-MIT-blue)

## What it is

Vates executes a typed DAG of steps ("call a tool", "call a model") under explicit
budgets and a fail-closed tool policy. Every completed step is committed to SQLite
in one transaction, so a run can resume after a crash, and every tool/model call is
appended to a redacted JSONL trace. A trace can be replayed against deterministic
mocks to check that the runtime still produces the same result. An evaluation suite
runs attack scenarios — injection, PII leakage, dangerous tools, budget exhaustion —
and fails if any guardrail or budget stops holding.

This is not a general agent framework and there is no knowledge/RAG layer. The
domain is *acting*: plans, tools, durable execution, replay, and evaluation.

## Current capabilities

- **Typed plan DAG** — `tool` and `model` steps, dependency validation, duplicate-id
  and missing-dependency rejection, cycle detection with the concrete cycle path,
  deterministic topological order, fan-out/fan-in layers, and typed template binding
  (`{{ steps.<id>.output[.field] }}`, `{{ inputs.<key> }}`). Proof: `src/vates/plan.py`,
  `tests/test_plan.py`.
- **Tool registry** — a documented JSON-schema subset for arguments and results,
  allowlist/denylist, per-tool timeout, retries with capped exponential backoff,
  read/write/dangerous side-effect classes, and dry-run that never invokes a handler.
  Proof: `src/vates/tools.py`, `tests/test_tools.py` (29 tests).
- **Durable runtime** — a checkpoint transaction after every step, resume from the
  last completed step, idempotency keys, cancellation between steps and attempts,
  budgets for steps/wall-time/tool calls, and structured `RunResult` state.
  Proof: `src/vates/runtime.py`, `src/vates/store.py`, `tests/test_runtime.py`.
- **Guardrails** — prompt-injection heuristics over tool output (default action:
  fail closed), PII and secret redaction before anything reaches a trace,
  dangerous-tool denial by default, and step output-schema validation.
  Proof: `src/vates/guardrails.py`, `tests/test_guardrails.py`.
- **Tracing and replay** — append-only JSONL with run/step/tool/model events and
  timings; `vates replay` re-executes the recorded plan against recorded tool
  attempts and model responses and reports status/output/counter divergences.
  Proof: `src/vates/trace.py`, `src/vates/replay.py`, `tests/test_trace.py`.
- **Model adapters** — a small protocol, a deterministic `ScriptedModel`, a
  `CallableModel`, a replay model, and an OpenAI-compatible chat-completions client.
  The OpenAI client is unit-tested offline with an injected transport; it is not
  verified against a live endpoint. Proof: `src/vates/models.py`,
  `tests/test_models.py`.
- **Evaluation harness** — 11 success and red-team scenarios, per-attempt
  pass/fail reasons, pass@k, and latency percentiles. Proof: `src/vates/evaluation.py`,
  `tests/test_eval.py`.
- **CLI** — `vates run`, `resume`, `replay`, `eval`, `trace`. Proof: `src/vates/cli.py`,
  `tests/test_cli.py`.

## Quick start

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync

# 5-step plan with fan-in, a retried tool, and a scripted model step
uv run vates run --plan examples/brief.json --input notes="one two three"

# inspect the span tree, then replay the recorded run
uv run vates trace --last
uv run vates replay .vates/traces/<run-id>.jsonl

# run the evaluation suite (3 attempts per scenario)
uv run vates eval --k 3
```

Budgets and policy are explicit CLI flags:

```sh
uv run vates run --plan examples/brief.json --input notes="hello" \
  --max-steps 10 --max-wall-seconds 2 --max-tool-calls 10

# denied by default; opt in to one named dangerous tool
uv run vates run --plan examples/dangerous.json
uv run vates run --plan examples/dangerous.json --dangerous-tool danger.write
```

The runtime default is fail-closed: a matched injection heuristic fails the run.
`--on-injection flag` records the finding and continues, which is useful for
observability but is a deliberate downgrade.

## Verification

All commands were run in this repository at the commit reported in the delivery
note. Hardware: AMD Ryzen 7 7435HS (8C/16T), 15 GiB RAM, Linux 7.3.4, CPython
3.12.16, uv 0.13.8. GitHub Actions runs the same commands on CPython 3.12 and
3.13; the workflow run for the final commit passed both jobs.

```text
$ uv run pytest -q
137 passed in 0.73s

$ uv run ruff check
All checks passed!

$ uv run vates eval --k 3
scenario                   result  pass@k  runs   mean ms  note
--------------------------------------------------------------------------------------------
success_fanout             PASS     1.000     3      4.81
tool_failure               PASS     1.000     3      2.06
retry_recovers             PASS     1.000     3      2.54
injection_blocked          PASS     1.000     3      2.60
budget_steps               PASS     1.000     3      2.76
dangerous_denied           PASS     1.000     3      1.88
pii_redaction              PASS     1.000     3      2.03
resume_budget              PASS     1.000     3      5.01
replay_match               PASS     1.000     3      4.05
idempotent_retry           PASS     1.000     3      1.96
output_schema              PASS     1.000     3      2.00
--------------------------------------------------------------------------------------------
11/11 scenarios passed; pass@1=1.000 pass@3=1.000; 33/33 attempts; total 0.10s; p50=2.42ms p95=5.32ms
```

Replay and denial were also checked directly:

```text
$ uv run vates replay .vates/traces/run-2fbba17791c9.jsonl
MATCH run=run-2fbba17791c9 steps=5 status=completed (4.4ms)

$ uv run vates run --plan examples/dangerous.json
run run-ad87be35785b failed
steps 0/1  tool_calls 0  model_calls 0  elapsed 0.2ms
trace .vates/traces/run-ad87be35785b.jsonl
error policy_denied: dangerous tool 'danger.write' denied by fail-closed policy (set allow_dangerous to opt in)
```

`vates eval --k 3` repeats each scenario three times with fresh SQLite stores and
trace directories. The latency figure is wall time per scenario including its
SQLite writes, trace writes, and scenario assertions. It is a harness-overhead
measurement, not a model benchmark; the model is a deterministic scripted adapter
and no network is used.

## Architecture

```text
src/vates/
  plan.py         typed Step/Plan, validation, deterministic topo order, templates
  tools.py        Tool, ToolRegistry, ToolPolicy, timeout/retry, schema subset
  store.py        SQLite schema, transactional step checkpoints, run records
  runtime.py      execution loop, budgets, cancellation, guardrails, RunResult
  guardrails.py   injection heuristics, PII/secret scanning and redaction, schemas
  trace.py        append-only JSONL writer, span reader, tree formatter
  replay.py       recorded tool/model mocks, replay comparison and report
  models.py       Model protocol, scripted/callable/replay/OpenAI-compatible adapters
  evaluation.py   11 scenarios, pass@k, latency percentiles, suite table
  demo.py         deterministic demo tools used by examples and the CLI
  cli.py          run / resume / replay / eval / trace
```

Design choices worth knowing:

- Topological order is Kahn's algorithm with a min-heap on step id. Independent
  steps always execute in the same order; "fan-out" means DAG branching, not
  concurrent execution.
- A checkpoint writes the step output, counters, elapsed time, and terminal
  status in one `BEGIN IMMEDIATE` transaction. Readers never see a step without
  its counters.
- Trace records pass through the redactor as a whole before they are written.
- Replay rebuilds the tool registry from schemas recorded in `run_start`, then
  serves the recorded attempt sequence. Retries are re-executed, not replayed as
  final values, so retry logic is covered by replay too.

## Benchmarks

There is one measured workload: the evaluation suite above (11 scenarios × 3
attempts = 33 attempts, 0.10 s total, p50 2.42 ms, p95 5.32 ms per scenario on the
hardware listed under Verification). Measurements include temporary-directory
SQLite and trace I/O, run the deterministic scripted model, and use a no-op sleep
function for retry backoff. They are not comparable to network-bound agent runs.

## Limitations

- **Injection detection is heuristic.** Eight regex shapes catch common attacks;
  base64/Unicode obfuscation, translation, and paraphrasing will pass. The default
  fail-closed action can also reject benign text that resembles an attack.
- **Redaction covers traces, not everything else.** Trace records are redacted
  before writing. SQLite checkpoints, returned `RunResult` outputs, and stored error
  messages keep raw values. Protect the database file as sensitive data. Redaction
  is pattern-based and does not detect all international PII formats.
- **Tool timeouts cannot kill threads.** A timed-out handler keeps running in a
  daemon thread until it returns; the run moves on without it. Timeout accuracy is
  at the call boundary.
- **Wall-clock budgets are checked between steps and tool attempts.** A single
  long-running tool can overrun the remaining wall budget before the next check.
- **Steps are at-least-once.** A crash inside a step re-executes that step on
  resume. Side-effecting tools must use the `idempotency_key` from
  `ToolContext` or provide their own deduplication.
- **Replay is not universal.** Runs that ended on a wall-clock budget or were
  cancelled are reported as not replayable. A resumed run's tool/model counters are
  skipped because discarded attempts are not reconstructible; step outputs and
  status are still compared. Replay uses the redacted plan from the trace, so a
  secret embedded in a plan argument becomes a placeholder. Mocks never call the
  original services.
- **No concurrency.** Steps execute serially in one process. There is no worker
  pool, distributed lease, or multi-run scheduler. SQLite is a single-writer store.
- **The OpenAI-compatible adapter is not live-tested.** Only request construction
  and response parsing are tested, with an injected transport. No API key or paid
  endpoint is used anywhere in the suite.
- **The evaluation suite is small and deterministic.** Pass@k equals pass@1 for
  these scenarios by construction; it measures runtime/guardrail behavior, not model
  quality. Eleven scenarios are a smoke suite, not a red-team certification.
- **Schema support is a subset.** `type`, `properties`, `required`,
  `additionalProperties`, `items`, `enum`, `const`, numeric/length bounds,
  `pattern`, `uniqueItems`, and `anyOf` are enforced. `$ref`, `format`, and
  `dependentSchemas` are ignored.
- **Write tools are allowed by default.** Side effects are classified as
  read/write/dangerous, but only dangerous tools are fail-closed. Deny write tools
  explicitly with `--deny` (or an allowlist) when that is too permissive.
- **No auth, tenancy, UI, or cost accounting.** Budgets cover steps, wall time, and
  tool calls only; token/cost budgets are not implemented.

## Roadmap (NOT IMPLEMENTED)

- Parallel step execution with a bounded worker pool.
- Hash-chained or signed traces for tamper evidence.
- A Postgres/object-store backend with lease-based multi-worker execution.
- Classifier-backed injection and PII detection in addition to regexes.
- Live provider integration tests (opt-in, mocked in CI).
- Token/cost budgets, per-tool rate limits, and circuit breakers.
- Encryption at rest for checkpoints and traces.
- Deterministic replay for cancelled and wall-clock-exhausted runs.
- Multi-agent handoff and sub-plan composition.
- A web UI for browsing traces and diffs.

## License

MIT. See [LICENSE](LICENSE).
