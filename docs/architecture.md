# Architecture

Vates is a small runtime with four moving parts: a plan, a tool registry, a
checkpoint store, and a tracer. The execution loop sits between them and does
one thing at a time. This document describes how those parts fit together and
which guarantees each one provides.

## Plan model

A plan is a JSON object with a name, a version, and a list of steps. Every step
is either a `tool` step or a `model` step. A step declares:

| Field | Meaning |
| --- | --- |
| `id` | Unique step identifier. Used by templates and checkpoints. |
| `kind` | `tool` (default) or `model`. |
| `tool` | Registered tool name. Required for `tool`, forbidden for `model`. |
| `args` | Argument object. Values may contain templates. |
| `depends_on` | Step ids that must complete first. |
| `output_schema` | Optional JSON-schema subset applied to the step output. |
| `max_attempts` | Optional retry override for a tool step. |

`Plan.__post_init__` validates the graph before any work starts. It rejects
empty ids, duplicate ids, unknown fields, missing dependencies, self
dependencies, duplicate dependencies, malformed model steps, and cycles. A
cycle error names one concrete path, for example `a -> b -> a`.

Execution order is Kahn's algorithm with a min-heap on step id. Independent
steps therefore run in a stable order across processes. Fan-out and fan-in
describe the shape of the graph, not concurrency: steps execute serially.

### Templates

Arguments bind to earlier outputs and run inputs in two forms:

```text
{{ inputs.notes }}
{{ steps.count.output.words }}
{{ steps.fetch.output.items.0.name }}
```

A template that occupies the whole string resolves to the original value, so an
integer stays an integer. A template embedded in a larger string is replaced
textually and the result is a string. Unknown inputs, unknown fields, and
references to steps without output raise `TemplateError`, which fails the run
with a structured error.

## Execution loop

The runtime walks the plan in topological order and skips steps that already
have a completed checkpoint. For each remaining step it does the following:

1. Check cancellation, the step budget, and the wall-clock budget.
2. Resolve arguments from inputs and completed outputs.
3. Run the step. A tool step checks policy and schemas, then invokes the
   handler. A model step calls the configured adapter.
4. Scan tool output for injection heuristics. The default action is `fail`.
5. Validate the step output schema.
6. Commit one checkpoint transaction.
7. Emit trace events.

Budgets are explicit and optional:

| Budget | Checked | Counter |
| --- | --- | --- |
| `max_steps` | Before each step | Completed steps |
| `max_wall_seconds` | Before each step and each tool attempt | Accumulated step time |
| `max_tool_calls` | Before each tool attempt | Attempts that reached a handler |

The wall-clock check uses the elapsed time recorded in checkpoints plus the time
spent inside the current step. A single tool that ignores its own timeout can
overrun the remaining wall budget before the next check.

Cancellation is cooperative. `Runtime.cancel(run_id)` sets a flag in SQLite.
The flag is read before each step and each tool attempt. A cancelled run stops
at the next boundary, persists the checkpoint it already has, and reports
`cancelled`.

## Checkpoints

The store is SQLite with two tables:

```text
runs(run_id, status, plan_json, plan_hash, budgets_json, inputs_json,
     trace_path, idempotency_key, model_name, policy_json, on_injection,
     created_at, updated_at, steps_done, tool_calls, model_calls, elapsed_s,
     cancel_requested, error_json, result_json, resumed_count, dry_run)

steps(run_id, step_id, status, attempt, output_json, error_json,
      guardrail_json, duration_s, updated_at)
```

`Store.save_step` inserts or updates the step row and updates the run counters
in one `BEGIN IMMEDIATE` transaction. A reader never sees a step without the
counters that belong to it. The connection uses WAL, `synchronous=FULL`,
foreign keys, and a five second busy timeout.

A run moves through `pending`, `running`, and one terminal status:
`completed`, `failed`, `cancelled`, or `budget_exhausted`. `finish_run` writes
the terminal status, the structured error, and the serialized `RunResult`.

### Resume

`Runtime.resume(run_id)` loads the plan, budgets, policy, inputs, and
`on_injection` action from the run row. It reads the step rows, treats every
`completed` step as done, and continues from the first pending step. A resume
appends a new segment to the same trace file and increments `resumed_count`.

The guarantee is at-least-once at step granularity:

- A step that completed has its checkpoint committed and is not executed again.
- A step that was interrupted before its checkpoint commits is executed again
  on resume.
- A failed step is retried on resume because its error checkpoint is not a
  completed output.

A side-effecting tool must therefore use the `idempotency_key` from
`ToolContext`, or provide its own deduplication keyed by the run and step.
`examples/crash_resume.py` demonstrates the boundary: a completed write step is
not repeated after a hard process exit.

## Trace format

The tracer writes one JSON object per line. It adds a `ts` field, passes the
whole record through the redactor, serializes with sorted keys, and flushes
after every record. Event types:

| Type | Emitted when | Important fields |
| --- | --- | --- |
| `run_start` | Run begins or resumes | `plan`, `plan_hash`, `budgets`, `inputs`, `tools`, `model`, `policy`, `on_injection`, `dry_run`, `resumed` |
| `step_start` | A step begins | `step_id`, `kind`, `tool` |
| `tool_call` | A tool attempt ends | `tool`, `attempt`, `ok`, `output` or `error`, `args`, `side_effect`, `duration_ms` |
| `model_call` | A model call ends | `model`, `prompt`, `output` or `error`, `duration_ms`, `usage` |
| `step_end` | A step ends | `status`, `output`, `error`, `guardrail`, `attempts`, `duration_ms` |
| `run_end` | The run reaches a terminal status | `status`, `stats`, `error`, `duration_ms` |

A resumed run appends a second `run_start` to the same file. `read_trace`
merges the segments and keeps the last execution of a re-run step.

### Redaction

The redactor runs on the complete record before it reaches disk. It replaces
PII and secrets with `[REDACTED:<name>]`, and replaces values whose key looks
sensitive with `[REDACTED:key]`. The patterns cover email addresses, US SSNs,
Luhn-valid card numbers, North American phone numbers, and common provider
token shapes. Redaction is pattern based and does not cover every regional
format.

Redaction applies to traces. SQLite checkpoints, returned `RunResult` outputs,
and stored error messages keep raw values, so the database file is sensitive
data.

## Replay

`vates replay <trace>` rebuilds a tool registry from the schemas recorded in
`run_start`. Each rebuilt tool is a mock that serves the next recorded attempt
for its `(step_id, tool)` pair. A recorded error is raised with the same
retryable flag, so retry logic is exercised again instead of being flattened to
a final value. Model calls are served from the recorded `model_call` sequence.

The replayed run executes in an in-memory store with wall-clock budgets removed
and a no-op sleep. The report compares:

- Run status.
- Run error type when both runs failed.
- Step status for every step with a terminal record.
- Step output for every completed step.
- Tool and model call counters, except for resumed traces.

A trace is not replayable when it has no `run_end`, when the run was cancelled,
or when it ended on a `wall_time` budget. Those cases depend on timing or
external state that the trace does not contain. Resumed traces compare status
and outputs but skip counters because discarded attempts are not reconstructible.

Replay uses the redacted plan from the trace. A secret embedded in a plan
argument is already a placeholder, so the mock sees the placeholder. This is a
deliberate safety property, not an equivalence guarantee for the original
values.

## Model adapters

`Model` is a protocol with one method: `complete(prompt, step_id=...)` returning
a `ModelResponse`. The package ships four implementations:

- `ScriptedModel` returns queued responses, then a stable digest-based response.
  It is the default in the CLI and the evaluation suite.
- `CallableModel` wraps a Python function.
- `ReplayModel` serves a fixed list of responses.
- `OpenAICompatibleModel` posts to a chat-completions endpoint with an
  injectable transport.

The OpenAI-compatible adapter is tested offline by injecting a transport. No
test, example, or evaluation run calls a paid endpoint.

## Evaluation harness

`vates eval` runs the scenarios in `evaluation.py` against fresh temporary
SQLite stores and trace directories. Each attempt constructs its own registry
and runtime. A scenario passes when its assertions hold. The report carries
per-attempt reasons, pass@k, mean latency, and p50/p95 latency.

The suite covers success, tool failure, retry recovery, injection blocking, step
budgets, dangerous-tool denial, PII redaction, resume, replay, idempotency, and
output-schema enforcement. It is a runtime and guardrail test suite. It is not
a model-quality benchmark.
