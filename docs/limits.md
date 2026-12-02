# Limits

These limits are properties of the current implementation, not a roadmap. Each
one names the boundary so an operator can decide whether the runtime fits the
job.

## One process, one writer

Steps execute serially in a single process. There is no worker pool, no
distributed lease, no scheduler for multiple runs, and no parallel fan-out. The
SQLite store has one writer; a second process can read a checkpoint but cannot
safely execute the same run at the same time. Horizontal scaling and multi-tenant
serving are outside the design.

## At-least-once steps

Checkpoints commit after a step completes. A crash before that commit re-executes
the step on resume. A tool that sends an email, charges a card, or appends to a
remote queue can therefore run twice unless the handler uses the
`idempotency_key` from `ToolContext` and a deduplication store of its own. The
runtime does not provide an exactly-once guarantee.

Retries inside a step have the same property. Each attempt has a distinct
`idempotency_key` of the form `run_id:step_id:attempt`, so a retried write can be
deduplicated per attempt, but the handler must implement that deduplication.

## Replay is not universal

Replay reproduces the recorded tool outputs and model responses. It does not
reproduce the world around them:

- A run that ended on a wall-clock budget is reported as not replayable. Wall
  time depends on the machine and cannot be reconstructed from a trace.
- A cancelled run is reported as not replayable. Cancellation depends on when an
  external caller set the flag.
- A trace without `run_end` is reported as not replayable. The run did not reach
  a terminal status, so there is no expected result to compare.
- A resumed trace skips tool and model counters. Attempts discarded by the
  interrupted segment are not recorded as final values, so the counter total is
  not reconstructible. Step status and outputs are still compared.
- Redaction is applied before the trace is written. A secret embedded in plan
  arguments is a placeholder during replay, and the mock receives the
  placeholder rather than the original value.
- Replay does not call external services. If a recorded output depended on
  remote state that changed after the run, replay still serves the old value.
  That checks the runtime, not the remote system.

Replay answers one question: does the runtime still produce the recorded result
from the recorded inputs. It does not answer whether the original run was
correct, safe, or reproducible against a live environment.

## Model nondeterminism

The runtime does not make a model deterministic. `ScriptedModel` is deterministic
because its responses are fixed. A live provider is not. Temperature zero reduces
variation but does not guarantee an identical completion across model versions,
tokenizers, hardware, or provider-side changes.

Consequences:

- Replaying a live-model run uses the recorded completion. A new live call may
  return something else, and replay will not detect that difference.
- Step outputs and downstream templates depend on the recorded text, so replay is
  a runtime regression check, not a model regression check.
- The trace records `prompt_words` and `completion_words` for the scripted model.
  It does not report token counts or cost for live providers, because the runtime
  does not compute them.

## Guardrails are heuristics

Injection detection is eight regular expressions over tool output. It catches
common shapes such as "ignore previous instructions", role spoofing, prompt
disclosure requests, instruction replacement, user concealment, credential
exfiltration, and safety overrides. It does not catch base64 or Unicode
obfuscation, translation, paraphrasing, or payloads split across records. The
fail-closed default can also reject benign text that resembles an attack.

PII and secret detection is pattern based. It covers email addresses, US SSNs,
Luhn-valid card numbers, North American phone numbers, and several provider token
formats. It does not cover every national identifier, address format, or private
key encoding.

## Redaction covers traces, not storage

Trace records are redacted before writing. Checkpoints, returned outputs, and
stored error messages keep raw values. Treat the SQLite database as sensitive
data and protect it with filesystem permissions, disk encryption, or a secrets
management layer appropriate to the deployment.

## Timeouts do not kill threads

A tool handler runs in a daemon thread. When the timeout expires, the runtime
stops waiting and records a timeout, but Python cannot terminate the thread. The
handler keeps running until it returns. Timeout accuracy is at the call boundary,
and a handler with an irreversible side effect may complete after the run has
moved on.

## Budget granularity

Step, wall-clock, and tool-call budgets are checked between steps and between
tool attempts. A single long-running tool can exceed the remaining wall budget
before the next check. There are no token, cost, or per-tool rate budgets, and no
circuit breakers.

## Policy granularity

Dangerous tools are denied by default. Write tools are allowed by default because
the side-effect classes exist to inform the operator, not to sandbox the process.
Use `--deny` or an allowlist to make the policy stricter. The policy is checked
before argument validation and before the handler runs, so a denied tool cannot
be probed through error messages.

## Schema support is a subset

The validator enforces `type`, `properties`, `required`,
`additionalProperties`, `items`, `enum`, `const`, numeric and length bounds,
`pattern`, `uniqueItems`, and `anyOf`. It ignores `$ref`, `format`, and
`dependentSchemas`. A schema that relies on ignored keywords is not fully
enforced.

## Traces are not tamper evidence

Trace files are append-only by convention, not by cryptography. There is no hash
chain and no signature. An operator with write access can edit a trace. Replay
verifies the plan hash against the plan recorded in the trace, which detects an
inconsistent file, not a deliberate rewrite of both.

## The evaluation suite is a smoke suite

Eleven scenarios with three attempts each cover the central runtime and guardrail
paths. Pass@k equals pass@1 for these scenarios by construction, so the number
measures repeatability of the harness, not model quality. It is not a red-team
certification and does not replace an external security review.

## No auth, tenancy, or cost accounting

The CLI and runtime assume a trusted local operator. There is no authentication,
authorization, tenant isolation, web interface, or cost accounting. Budgets cover
steps, wall time, and tool calls only.

## SQLite backend only

The store is SQLite. There is no Postgres or object-store backend and no
lease-based worker protocol. A deployment that needs multiple concurrent writers
or cross-machine failover needs a different persistence layer.
