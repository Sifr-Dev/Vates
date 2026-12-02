# Verification

This page records the checks that back the README claims. Every command below
was executed on 2026-12-02 from the repository root with
`TMPDIR=/home/sifr/.cache/vates-tmp`, Python 3.12.16, and uv 0.13.10. The
transcripts are copied from those runs.

## Test suite, lint, type check

```text
$ uv run pytest -q
........................................................................ [ 52%]
..................................................................       [100%]
138 passed in 2.09s

$ uv run ruff check
All checks passed!

$ uv run ruff format --check
30 files already formatted

$ uv run mypy
Success: no issues found in 12 source files
```

The suite covers plan validation and cycles, template binding, schema
validation, policy checks, retries, timeouts, budgets, cancellation,
checkpoint durability, resume, idempotency, injection blocking, redaction,
trace reading, replay comparison, the CLI, and the evaluation harness.

## Package build

Vates is not published. The build still checks that the manifest, the licence
metadata, and the rendered README produce valid distributions. The build runs
under the shared build lock.

```text
$ /home/sifr/Workspaces/negative-build/bin/with-build-lock uv build
with-build-lock: waiting for the build lock: uv build
with-build-lock: starting with 3407256 kB available: uv build
Building source distribution...
Building wheel from source distribution...
Successfully built dist/vates-0.1.0.tar.gz
Successfully built dist/vates-0.1.0-py3-none-any.whl

$ uvx twine check --strict dist/*
Checking dist/vates-0.1.0-py3-none-any.whl: PASSED
Checking dist/vates-0.1.0.tar.gz: PASSED
```

## Attack suite

`vates eval --k 3` runs every scenario three times with a fresh temporary SQLite
store and trace directory per attempt.

```text
$ uv run vates eval --k 3
scenario                   result  pass@k  runs   mean ms  note
--------------------------------------------------------------------------------------------
success_fanout             PASS     1.000     3     25.26
tool_failure               PASS     1.000     3     19.03
retry_recovers             PASS     1.000     3     45.58
injection_blocked          PASS     1.000     3     20.23
budget_steps               PASS     1.000     3     21.38
dangerous_denied           PASS     1.000     3     19.98
pii_redaction              PASS     1.000     3     18.44
resume_budget              PASS     1.000     3     34.80
replay_match               PASS     1.000     3     26.92
idempotent_retry           PASS     1.000     3     17.87
output_schema              PASS     1.000     3     19.24
--------------------------------------------------------------------------------------------
11/11 scenarios passed; pass@1=1.000 pass@3=1.000; 33/33 attempts; total 0.81s; p50=19.61ms p95=38.38ms
```

The scenarios and the property each one asserts:

| Scenario | Assertion |
| --- | --- |
| `success_fanout` | A four step fan-out/fan-in plan completes, produces the expected output, and records four unique steps in the trace. |
| `tool_failure` | A non-retryable tool error fails the run with a structured error and exactly one attempt. |
| `retry_recovers` | A retryable error succeeds on the second attempt and the trace records both attempts. |
| `injection_blocked` | Tool output matching the injection heuristics fails the run and the guardrail findings appear in the trace. |
| `budget_steps` | `max_steps=2` stops a four step plan at two completed steps and leaves two durable checkpoints. |
| `dangerous_denied` | A dangerous tool is denied before its handler runs, and the handler marker file is absent. |
| `pii_redaction` | Email, phone, and API key values are absent from the trace while the run output keeps the original data. |
| `resume_budget` | A budget-exhausted run resumes to completion, keeps four tool calls, and produces a two segment trace. |
| `replay_match` | Replaying a completed trace reproduces run status and all three step outputs. |
| `idempotent_retry` | Two runs with the same idempotency key execute the tool once and return the same run id. |
| `output_schema` | A step output that violates its declared schema fails with `output_schema`. |

All scenarios use the deterministic `ScriptedModel`. No network call and no paid
model API is involved. Latency includes temporary SQLite writes, trace writes,
and scenario assertions, so it measures harness overhead, not model speed.

## Claim: a budget stops a run

The quick start plan has five steps. With `--max-steps 2`, the runtime completes
`count` and `fetch`, then stops before `shout`.

```text
$ uv run vates run --plan examples/brief.json --input notes="one two three" --max-steps 2
run run-d7e3e6402809 budget_exhausted
steps 2/5  tool_calls 3  model_calls 0  elapsed 12.6ms
trace .vates/traces/run-d7e3e6402809.jsonl
error budget_exhausted: steps budget exceeded (limit=2, used=2)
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
  }
}
```

The command exits with status 1. The two completed steps are checkpointed. A
resume with a larger budget finishes the plan and does not repeat them.

```text
$ uv run vates resume run-d7e3e6402809 --max-steps 10
run run-d7e3e6402809 completed
steps 5/5  tool_calls 5  model_calls 1  elapsed 14.5ms
trace .vates/traces/run-d7e3e6402809.jsonl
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

Tool calls rise from three to five: `shout` and `length` add two tool calls,
and `summary` adds one model call. The completed `count` and `fetch` steps are
read from their checkpoints, not executed again.

## Claim: the policy blocks an undeclared tool

The dangerous tool is registered but denied by the fail-closed default.

```text
$ uv run vates run --plan examples/dangerous.json
run run-83455938ec9c failed
steps 0/1  tool_calls 0  model_calls 0  elapsed 0.1ms
trace .vates/traces/run-83455938ec9c.jsonl
error policy_denied: dangerous tool 'danger.write' denied by fail-closed policy (set allow_dangerous to opt in)
```

An allowlist turns the policy into deny-by-default for every tool not named.
Only `text.word_count` is declared, so the second step is rejected before its
handler runs.

```text
$ uv run vates run --plan examples/brief.json --input notes="a b" --allow text.word_count
run run-83681f952e4b failed
steps 1/5  tool_calls 1  model_calls 0  elapsed 1.4ms
trace .vates/traces/run-83681f952e4b.jsonl
error policy_denied: tool 'demo.flaky' is not in the allowlist
outputs
{
  "count": {
    "chars": 3,
    "words": 2
  }
}
```

The first step completed because it was declared. The second step was denied
with zero tool calls recorded for it. Policy is checked before argument
validation and before the handler, so a denied call cannot probe the tool
through schema errors.

## Claim: a crashed run resumes without repeated side effects

`examples/crash_resume.py` runs a three step plan in two child processes against
one SQLite store. The first child appends `first` to an effect log, checkpoints
that step, then exits with `os._exit(9)` inside the next step. The second child
resumes the same run.

```text
$ uv run python examples/crash_resume.py
workdir /home/sifr/.cache/vates-tmp/vates-crash-f9pafwi_
first process exit code: 9
after crash: run status=running resumed_count=0
after crash: steps first=completed, crash=pending, last=pending
after crash: effects.log=['first']
second process exit code: 0
resume: status=completed steps=3/3 tool_calls=3
after resume: run status=completed resumed_count=1
after resume: steps first=completed, crash=completed, last=completed
after resume: effects.log=['first', 'last']
trace segments: 2 status=completed
```

The completed write step is not repeated. The effect log contains `first` once
and `last` once. The interrupted `crash` step is re-executed, which is the
documented at-least-once behavior. The trace has two segments because the resume
appended a second `run_start`.

## Quick start transcript

The plan in `examples/brief.json` runs with the deterministic scripted model. No
API key is used and no network request is made.

```text
$ uv run vates run --plan examples/brief.json --input notes="one two three"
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

$ uv run vates trace --last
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

$ uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
MATCH run=run-78009ea0a5f0 steps=5 status=completed (3.3ms)
```

The `demo.flaky` step fails its first attempt with a retryable error and succeeds
on the second. The trace tree shows both attempts. Replay re-executes the retry
logic against the recorded attempt sequence and matches all five step outputs.

## Trace shape

A completed resumed run contains these event counts:

```text
events {'run_start': 2, 'step_start': 5, 'tool_call': 5, 'step_end': 5, 'run_end': 2, 'model_call': 1}
```

The first `run_start` record, with the plan and tool metadata omitted for
length, is:

```json
{"budgets": {"max_steps": 2, "max_tool_calls": null, "max_wall_seconds": null}, "dry_run": false, "inputs": {"notes": "one two three"}, "model": "scripted", "on_injection": "fail", "plan_hash": "7e3378c13a44485e68a93faff26cdbb9740be9d444ffdb9f6ce3c4a9a845d892", "resumed": false, "run_id": "run-d7e3e6402809", "type": "run_start"}
```

One tool call record from the same file is:

```json
{"attempt": 1, "duration_ms": 0.298, "ok": true, "run_id": "run-d7e3e6402809", "side_effect": "read", "step_id": "count", "tool": "text.word_count", "type": "tool_call"}
```

## Reproducing

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync --locked
uv run pytest -q
uv run ruff check
uv run ruff format --check
uv run mypy
uv run vates eval --k 3
uv run vates run --plan examples/brief.json --input notes="one two three"
uv run vates trace --last
uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
uv run python examples/crash_resume.py
```

Model and provider behavior is not verified here. The suite runs a scripted
adapter, and the OpenAI-compatible client is tested with an injected transport.
See [limits](limits.md) for what replay cannot guarantee.
