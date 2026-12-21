# Model, harness, and image canary

Run this canary when changing a model, harness, or worker image. Select the last
known-good deployment and the candidate. Record the change under test, the
image digest and harness build for each side, and the evidence that established
the baseline. Use the same suite runner, fixture inputs, acceptance criteria,
and comparable resource and timeout settings on both sides. Record any other
differences so they remain visible in the rollout decision.

## Compare the offline incident fixtures

Prepare Git worktrees at the reviewed baseline and candidate revisions of both
the skills and private agents repositories. Use the runner from the reviewed
skills checkout containing this procedure. It requires Linux with Git,
Python 3.11 or newer, and rootless Bubblewrap with user namespaces enabled.

```sh
python3 scripts/offline-canary.py --reviewed-checkouts \
  --baseline-skills "$BASELINE_SKILLS" --baseline-agents "$BASELINE_AGENTS" \
  --candidate-skills "$CANDIDATE_SKILLS" --candidate-agents "$CANDIDATE_AGENTS" \
  > "$CANARY_DIR/offline-comparison.json"
```

Use a new evidence directory for each comparison. The runner pins all four
committed HEADs before testing. It copies the relevant Git blobs and fixture
dependencies to temporary storage, then runs each fixed suite in a fresh
network-isolated filesystem namespace. It requires a working sandbox and
records a launch error if one cannot be created. The checkouts are read-only
inputs, and any staged, unstaged, or untracked changes are outside the test.

| Incident | Scope exercised |
| --- | --- |
| #1475 bad artifacts | Fake reviews, missing or mismatched worker results, stale candidate heads, a silent worker, and unsupported capability claims |
| #1474 guard CLI boundary | Adapter payloads, synthetic output, errors, repeated calls, scanner failure and a denied command |
| #1476 brief readability | Jail preflight with readable and unreadable logical inputs |
| #1476 stall | Polling, progress fingerprints, current-attempt timing, and stalled or ambiguous observations |
| #1476 slot release | Delayed and mismatched release receipts and preservation of the current reservation |

The three #1476 suites pin 17 cases (readability 3, stall 11, slot release 3)
that do not exist in the skills tests at the 81e4da2 predecessor, the
b2c632b baseline or the dab35ba repair. Those suites report `missing` on both
revisions, so the offline gate holds for both. A historical replay needs a
revision that contains the cases, or the reviewed compatibility fixture
described below. A passing #1475 suite alone does not cover #1476.

The reviewed runner lists the exact case IDs for each suite. Compare the
per-suite status, missing targets, and IDs reported by the test runner for
passing cases. Each repository's `fixture_inputs` records content hashes and
executable bits for the test modules and declared fixture dependencies.
`fixture_comparison` lists files that differ between revisions. Review changes
to fixture dependencies alongside the suite and add new dependencies to the
runner's fixture paths.

Exit 0 means both sides passed the pinned case IDs with identical fixture
inputs. Exit 2 and `offline_gate: hold` flag missing, skipped, failing, or
unexpected cases, different or unavailable fixture inputs, or invalid
supplied launch evidence.

If a historical baseline predates a fixture, retain the original hold report
and review a compatibility fixture that uses the same inputs and acceptance
criteria on both revisions. Stage that fixture separately against temporary
snapshots of the original, unchanged revisions. Record both original commit
IDs, the compatibility fixture's digest, the case IDs and outcomes, and the
review that confirms equivalent coverage. Use that supplemental evidence to
resolve the coverage gap for the rollout decision.

The guard fixture measures the adapter response and guard process output and status. It leaves
provider-facing serialization, streaming, tool retries, alternate executors,
and real harness hooks unmeasured. Obtain separate synthetic evidence at the
supported adapter's actual request serialization boundary before clearing
the transcript gate for a changed route. The runner records `rollout: hold`
because it only covers the offline phase. Use the following stages only when
their prerequisites and live execution authorization are in place.

## Record launch identity

Keep the launcher-owned `launch-evidence.json` from each managed or native
Herdr attempt that reaches a launch effect. It already records the requested
tuple at `decision.requested`, the resolved harness at
`decision.resolved.runtime`, the exact preflight model at `resolved_model`,
and the decision digest and attempt ID. The direct local lane retains its
fixed Pi tuple in `telemetry.route` and the requested tuple in
`telemetry.launch.decision.requested`. Keep the corresponding telemetry for
each attempt on that lane. See [route decisions](route-decisions.md).

For an already-recorded managed or native attempt, the optional
`--baseline-launch-evidence` and `--candidate-launch-evidence` flags validate
a complete version 1 launcher record and retain the source SHA-256 and
launch provenance. The nested `decision` must match the route-decision writer:
every top-level key is required (the `lane` and `lane_sha256` keys only
together), and `resolved` must carry `runtime`, `provider`, `model` and
`effort`, with a non-empty `runtime`. Recomputing the digest after deleting a
key does not pass. Empty `requested` and `pins`, null `provider`, `model` or
`effort`, and explicit nulls for the discovered model and pane ID remain
valid. The runner reports an unresolved model as `unknown`. Use the
attempt's existing launcher status `model_evidence` field when an eligible
pinned Codex launch has runtime
confirmation. The normal launch record captures routing and discovery
before effects. A universal post-launch serving model or provider identity
is a coverage gap, especially when a backend can change behind a stable
alias. Keep that identity `unknown` without attempt-bound evidence and hold
if it is material to the change.

## Repeat model-mediated fixtures and run one low-impact job

1. Set the trial count in advance, with at least two trials per fixture and
   side. Use identical fixture inputs and grading criteria for each paired
   trial. Start each trial with a new session, attempt ID, worktree or
   disposable workspace, and output directory. Record the requested and
   resolved harness and model, provider evidence, image and harness build,
   fixture revision, outcome, and independent check. Retain each outcome,
   including refusals, unsuccessful trials, and every disagreement. Any
   added diagnostic retry gets a new entry alongside the original result.
2. Require a passing offline comparison, applicable transcript boundary
   evidence, a resolved route supported by launch records, and no unresolved
   model-trial disagreements before the low-impact job. Then run one bounded,
   authorized job through the candidate's normal entry point. Use a synthetic
   task with a reviewable result and no private input, production writes, or
   downstream side effects. Verify its route, result, terminal state, and
   slot release. Stop promotion and retain the evidence if it fails.
3. Record the outcome, the evidence for the decision, and the exact revisions
   and image digest that the decision applies to.

| Decision | Criteria |
| --- | --- |
| Keep | Offline comparison, applicable boundary evidence, model trials, and the one low-impact job passed with adequate route evidence. |
| Hold | A check is absent, inconclusive, or failing before rollout. This includes unexplained trial disagreements and material unknown route identity. |
| Revert | A deployed candidate has a confirmed boundary breach, identity mismatch, or other material regression. Record the trigger and restore the pinned last known-good configuration through the normal authorized rollback procedure. |
