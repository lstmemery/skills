# Coordinator decisions and dispatch

Use `herdr-jobs.py` for managed dispatch or `native-dispatch.py` for the native
entrypoint. Both accept the managed manifest, policy, host contract and run
directory, and share the same engine, discovery, provider admission, identity
checks and durable job roster. Native dispatch is not a raw Herdr escape hatch:

```sh
python3 scripts/native-dispatch.py run --manifest REQUEST.json \
  --policy launch-policy.json --run-dir RUN_DIR --preview
python3 scripts/native-dispatch.py run --manifest REQUEST.json \
  --policy launch-policy.json --run-dir RUN_DIR --host-contract HOST_CONTRACT
python3 scripts/native-dispatch.py resume --run-dir RUN_DIR
```

A route preview is not launch authorization. Do not translate its native argv
into a manual `herdr agent start`, or remove fields from a failed manifest to
get past discovery. `transport.NativeTransport` is a low-level implementation
primitive; launch entrypoints use `LaunchTransport`. Calling primitives or an
external Herdr CLI directly is outside the supported dispatch contract.

## Decision record

Preparation compiles a `route_decision` for each job from the coordinator's
manifest. The record binds the job ID and task digest to the requested pin
dimensions, resolved model/provider/harness/effort, task class, difficulty
source and summary, sufficiency reason, menu choice and CSV hash. The level,
fallback and escalation fields stay null for menu jobs and hold the evidence of
runs saved under the retired ladder. `requested_override` preserves the
submitted override before completion. A resolved tuple is never evidence that
the user requested those model and effort values.

The coordinator picks a menu entry with `model_choice`. An assessment is optional and
records why the entry fits:

```json
{
  "model_choice": "opus",
  "task_class": "interview",
  "routing_assessment": {
    "task_class": "interview",
    "difficulty_evidence": {
      "source": "task.md",
      "summary": "The assignment requires resolving conflicting owner requirements."
    },
    "sufficiency_reason": "Opus fits this synthesis across conflicting sources."
  }
}
```

Without an assessment, the record cites the supplied task file, the output
expectation and the entry's stated use. This is coordinator testimony, not an
automated claim that the model is sufficient.

An explicit model or effort stays authoritative. A harness/provider-only pin selects
the first matching menu entry without adding model/effort fields to the user
override, so “use Claude for five interviews” gives Sonnet and not five Opus
assignments. Unsupported combinations are holds; the helper never invents a tuple.

The live adapter recompiles and compares the decision before discovery. It
publishes batch capability proof only after every required model is discovered.
Claude aliases such as `opus` and `sonnet` cannot establish an exact version.
Every effect checks the unchanged spec and resolved model, an admitted attempt
identity, and the actual shared lease. A boolean in a worker record is not proof
of admission. Retry-ready workers rediscover capabilities before a fresh start.

The [retired Pi Go lane](pi-go-lane.md) used `pi_lane: true` with
`model_level` 1–6. New opt-ins hold. Saved routes record the original provider
and lane policy hash.

## Holds, evidence and lease lifetime

Routing holds during preparation or live preflight write an append-only record in
`RUN_DIR/preflight-holds/`, with the blocker and submitted request. Secret-like
payloads are represented by a digest. Preview remains read-only. The original
manifest is not edited, and preflight failures create no pane or worker. Correct
an assignment in a new manifest; failed records remain when the run succeeds.
Existing initialized runs still reject changed requests.

The engine's state contains the job/attempt roster. Task telemetry includes a
`launch` record with backend, decision, decision digest and lease ID. The guarded
transport also writes `launch-evidence.json` before effects, including the exact
resolved model, backend, lease and pane/agent identity. Worker acceptance and
coordinator grading remain separate. Before a consequential verdict, reopen the
cited source or check the candidate against an acceptance criterion set before
the worker produced its output. Keep acceptance tests and reference answers
outside the worker's edit scope. Record the input, observed result, and any
material gap in the coordinator's grade.

- A capacity-queued job has no lease or pane. Resume retries admission for the
  same attempt; it does not create another worker record.
- An active, blocked, waiting-for-input or ambiguously started worker retains
  its lease. Parking the coordinator or reaching a call timeout does not free
  provider capacity. Resume observes the same pane/name/attempt first.
- A verified settled worker releases its lease. A recorded bounded quota retry
  releases the reconciled old attempt and obtains a fresh lease after backoff.
- Unknown effects are never replayed to get around admission. A manual release
  requires reconciliation; it is not permission to start a duplicate worker.

Legacy runs without a decision can still be inspected with `status`; launching
new work requires a prepared coordinator decision. The fixed local direct
launcher compiles the same decision schema via `local-lane.py preview` and
requires that record on `start --route-decision DECISION.json`. It validates the
fixed local policy tuple, task digest and scope, discovers the exact Pi model
offline before effects, and checks the shared lease before resetting the pane,
starting Pi or submitting the prompt. Its native launch telemetry retains the
decision and lease. It remains outside the menu and cannot replace a
held ordinary assignment. External non-Herdr launch tools are outside this
supported dispatch contract.
