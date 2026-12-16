<p align="center"><img src="https://raw.githubusercontent.com/Sifr-Dev/vates/main/.github/banner.svg" alt="Vates" width="72" height="72"></p>

# Vates

![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
[![CI](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml/badge.svg)](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml)
![License](https://img.shields.io/badge/license-MIT-blue)

**English** | [العربية](README.ar.md)

Vates is a runtime for LLM agents that you can replay and test. A plan is a
typed graph of steps: call a tool, or call a model. Vates runs the graph under
explicit budgets and a fail-closed tool policy, commits a checkpoint after every
completed step so a crashed run resumes, and writes a redacted JSONL trace you
can replay against deterministic mocks. A built-in attack suite fails when a
guardrail or a budget stops holding.

It requires Python 3.12 or newer. It is a reference implementation, not a
general agent framework, and it has no retrieval layer.

## Who it is for

- Engineers who run agent workflows that must survive a process crash and keep a
  verifiable record of every tool and model call.
- Security reviewers who need a small runtime where the tool policy, budgets,
  injection checks, redaction, and replay comparison are readable in one sitting.
- Teams that want a deterministic harness for agent runtime behavior without a
  live model or a paid API in the loop.

It is not built for multi-tenant serving, distributed scheduling, or as a
general-purpose agent framework. The design is one process, serial steps, and a
single SQLite writer.

## Install

Vates is a public reference project and is not published as a package. Install
it from source with [uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync --locked
```

## Quick start

`examples/brief.json` is a five step plan with a fan-in, a retried tool, and a
model step. The CLI runs it with a deterministic scripted model. No API key is
used and no network request is made.

```sh
uv run vates run --plan examples/brief.json --input notes="one two three"
```

```text
run run-78009ea0a5f0 completed
steps 5/5  tool_calls 5  model_calls 1  elapsed 13.7ms
trace .vates/traces/run-78009ea0a5f0.jsonl
outputs
{
  "count": {
    "chars": 13,
    "words": 3
  },
  "fetch": {
    "attempt": 2,
    "ok": true,
    "seen": 2
  },
  "length": {
    "chars": 67,
    "words": 10
  },
  "shout": {
    "text": "3 WORDS"
  },
  "summary": {
    "text": "[scripted:ad818ee5] Write one line about 3 WORDS from 2 attempt(s)."
  }
}
```

Inspect the span tree, then replay the recorded run:

```sh
uv run vates trace --last
uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
```

```text
run run-78009ea0a5f0 [completed] 13.7ms steps=5 tools=5
├─ step count [completed] 1.7ms
│  └─ tool text.word_count attempt=1 [ok] 0.4ms
├─ step fetch [completed] 10.9ms
│  └─ tool demo.flaky attempt=1 [error:upstream] 0.2ms
│  └─ tool demo.flaky attempt=2 [ok] 0.2ms
├─ step shout [completed] 0.4ms
│  └─ tool text.upper attempt=1 [ok] 0.1ms
├─ step summary [completed] 0.2ms
│  └─ model scripted [ok] 0.0ms
└─ step length [completed] 0.5ms
   └─ tool text.word_count attempt=1 [ok] 0.2ms

MATCH run=run-78009ea0a5f0 steps=5 status=completed (3.3ms)
```

Budgets and policy are explicit flags:

```sh
uv run vates run --plan examples/brief.json --input notes="hello" \
  --max-steps 10 --max-wall-seconds 2 --max-tool-calls 10

# dangerous tools are denied by default
uv run vates run --plan examples/dangerous.json

# opt in to one named dangerous tool
uv run vates run --plan examples/dangerous.json --dangerous-tool danger.write
```

Run the attack suite with three attempts per scenario:

```sh
uv run vates eval --k 3
```

For CI/CD, write machine-readable reports instead of (or in addition to) the
table. `--json-out` writes the versioned JSON report (`schema_version: 1`,
per-scenario passes/attempts/latencies), `--sarif-out` writes a SARIF
2.1.0 log with one rule per scenario (suitable for code-scanning uploads),
`--junit-out` writes JUnit XML (one testcase per scenario), and
`--html-out` writes a standalone HTML audit report.
Parent directories are created; the exit code is unchanged (0 only when
every scenario passes, 1 otherwise, 2 on a write error).

```sh
uv run vates eval --k 3 --json-out reports/eval.json --sarif-out reports/eval.sarif \
  --junit-out reports/eval.xml --html-out reports/eval.html
```

Two traces can be compared directly with `vates diff` (exit 0 when the
normalized runs match, 1 on divergence):

```sh
uv run vates diff .vates/traces/run-a.jsonl .vates/traces/run-b.jsonl
uv run vates diff .vates/traces/run-a.jsonl .vates/traces/run-b.jsonl --json
```

Example GitHub Actions workflow (checks + all four report formats + SARIF
upload) lives at `examples/github-actions/validate-vates.yml.example`;
copy it to `.github/workflows/` to use it. Runnable offline examples:
`examples/quickstart.py`, `examples/guardrails_demo.py`,
`examples/providers_offline.py`, and `examples/crash_resume.py`.

## Trace and replay format

A trace is one JSON object per line. Records are redacted before they reach
disk, keys are sorted, and every record carries a `ts`. Event types:

| Type | Contents |
| --- | --- |
| `run_start` | Plan, plan hash, budgets, inputs, tool schemas, model name, policy, injection action |
| `step_start` | Step id, kind, tool name |
| `tool_call` | Tool, attempt, ok flag, output or error, resolved args, side effect, duration |
| `model_call` | Model, prompt, output or error, duration, usage |
| `step_end` | Status, output, error, guardrail findings, attempts, duration |
| `run_end` | Terminal status, stats, error, duration |

A resume appends a second `run_start` to the same file. The reader merges the
segments and keeps the last execution of a step that ran more than once.

A real `run_start` and `tool_call` from the quick start, with the plan and tool
metadata omitted for length:

```json
{"budgets": {"max_steps": null, "max_tool_calls": null, "max_wall_seconds": null}, "dry_run": false, "inputs": {"notes": "one two three"}, "model": "scripted", "on_injection": "fail", "plan_hash": "7e3378c13a44485e68a93faff26cdbb9740be9d444ffdb9f6ce3c4a9a845d892", "resumed": false, "run_id": "run-78009ea0a5f0", "type": "run_start"}
{"attempt": 1, "duration_ms": 0.373, "ok": true, "run_id": "run-78009ea0a5f0", "side_effect": "read", "step_id": "count", "tool": "text.word_count", "type": "tool_call"}
```

`vates replay <trace>` rebuilds the tool registry from the schemas in
`run_start`, serves the recorded tool attempts and model responses in order,
re-executes retry logic, and compares run status, step status, step outputs, and
call counters. A trace is reported as not replayable when it has no `run_end`,
when the run was cancelled, or when it ended on a wall-clock budget. Resumed
traces compare status and outputs but skip counters because discarded attempts
are not reconstructible. Replay uses the redacted plan, so a secret in a plan
argument is a placeholder.

A committed golden trace (`tests/fixtures/golden_replay_trace.jsonl`, with the
volatile `ts`/`run_id`/`duration_ms`/`elapsed_s` fields removed) guards this
format: a test runs a fixed scripted scenario twice, asserts the normalized
traces are byte-identical to the fixture, and asserts the fixture itself
replays with a MATCH.

## Security model

See [SECURITY.md](SECURITY.md) for how to report a vulnerability.

- **Fail-closed tools.** Every tool declares a side-effect class. Dangerous tools
  are denied unless the operator opts in by name or sets `allow_dangerous`. An
  allowlist makes the policy deny every tool that is not named. The check runs
  before argument validation and before the handler.
- **Explicit budgets.** Step, wall-clock, and tool-call budgets stop a run at a
  boundary and record `budget_exhausted` with the limit and the used value.
- **Injection checks.** Tool output is scanned with eight heuristic patterns.
  The default action fails the run and records the findings. `flag` records the
  finding and continues, which is a deliberate downgrade.
- **Redaction before write.** The complete trace record passes through the
  redactor. PII and secrets become `[REDACTED:<name>]`, and values under
  sensitive keys become `[REDACTED:key]`. Checkpoints and returned outputs keep
  raw values, so the SQLite file is sensitive data.
- **Schema enforcement.** Tool arguments, tool results, and step outputs are
  validated against a documented JSON-schema subset. Schema errors fail the run
  with a structured error.
- **No network in the suite.** Tests, examples, and the evaluation suite use the
  deterministic scripted model. The provider adapters (OpenAI, Anthropic,
  Gemini, OpenAI-compatible/local) have injectable transports and are tested
  offline with fakes.

The guarantees are at-least-once at step granularity. A step that completed is
never re-executed. A step interrupted before its checkpoint commits is
re-executed on resume, so side-effecting tools must use the
`idempotency_key` from `ToolContext` or deduplicate on their own.

## Documentation

- [Architecture](docs/architecture.md): graph execution, checkpoint format,
  trace redaction, replay mechanics.
- [Verification](docs/verification.md): test counts, attack suite contents, and
  the real transcripts for budget enforcement, policy denial, and crash resume.
  nondeterminism, heuristic guardrails.

Arabic documentation lives in [docs/ar](docs/ar/architecture.md).

## Verification

```text
$ uv run pytest -q
204 passed

$ uv run pytest -q --cov=src/vates --cov-report=term
TOTAL  2606 statements  56 missed  98% coverage

$ uv run ruff check
All checks passed!

$ uv run ruff format --check
43 files already formatted

$ uv run mypy
Success: no issues found in 14 source files

$ uv run vates eval --k 3
16/16 scenarios passed; pass@1=1.000 pass@3=1.000; 48/48 attempts; total 0.11s; p50=1.85ms p95=5.10ms
```

Model providers plug in behind the same `Model` protocol via
`vates.make_model(...)`: `openai`, `anthropic`, `gemini`, and
`openai-compatible`/`local` (no key needed), with injectable transports
so tests never touch the network. Tool policy composes: `ToolPolicy`
accepts rules (`AllowlistRule`, `DenylistRule`, `SideEffectCapRule`,
`ArgPatternRule`) checked with the call arguments before the handler
runs; rules serialise into the trace so replay rebuilds the same policy.

The package ships `py.typed`. Async callers can use `AsyncRuntime`
(async `run`/`resume`, sync `cancel`), `acomplete`, and `areplay` from
`vates.async_api`; the synchronous core remains the single implementation
and runs in a worker thread.

The full table and the transcripts are in [docs/verification.md](docs/verification.md).

## Benchmarks (measured 2026-12-16)

Measured on an AMD Ryzen 7 7435HS running Linux 7.3.6-zen1-1-zen, from the
repository root. Latency includes temporary SQLite writes, trace writes, and
scenario assertions, so it measures harness overhead with the deterministic
scripted model, not model speed. No network call is involved.

```sh
uv run python scripts/bench.py --k 3
```

```text
16/16 scenarios passed; pass@1=1.000 pass@3=1.000; 48/48 attempts; total 0.11s; p50=1.87ms p95=3.66ms
bench k=3 scenarios=16 attempts=48 passed_attempts=48 internal_ms=107.93 wall_ms=107.97 p50_ms=1.87 p95_ms=3.66
guard_scan iterations=2000 mean_ms=0.0266 p50_ms=0.0106 p95_ms=0.0575
redact iterations=2000 mean_ms=0.0330 p50_ms=0.0319 p95_ms=0.0364
replay iterations=20 matched=True mean_ms=1.114 p50_ms=1.100 p95_ms=1.289
```

The `bench` line reports the time measured around the suite itself
(`internal_ms`/`wall_ms` ≈ 108 ms for 16 scenarios × 3 attempts). The
`guard_scan` line times 2000 injection scans over fixed texts, `redact`
times 2000 redactions of a fixed PII/secret payload, and `replay` times
20 full replays of a recorded 3-step trace (all must MATCH; a second
consecutive run measured mean 1.009 ms). Timings vary by machine and
load; rerun the command above to reproduce. Iteration counts are
adjustable with `--guard-iterations`, `--redact-iterations`, and
`--replay-iterations`.

<p align="center"><picture><source media="(prefers-color-scheme: light)" srcset="assets/brand/lockup-horizontal-light.svg"><img src="assets/brand/lockup-horizontal-dark.svg" alt="Sifr" width="240"></picture><br><sub><a href="https://sifr.is-a.dev/p/vates/">Vates</a> · part of <a href="https://sifr.is-a.dev">Sifr</a> · <a href="assets/brand/README.md">Brand assets</a></sub></p>

## License

MIT. See [LICENSE](LICENSE).
