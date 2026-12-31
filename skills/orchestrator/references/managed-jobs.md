# Managed Herdr jobs

## Contract

Use `scripts/herdr-jobs.py` for Herdr worker fleets in an authorized host session. It validates launch policy and worktree bindings, enforces shared provider caps, journals effects, observes startup and settled panes, and collects artifacts. Use `run` for an initial manifest, `add` to launch exactly one more job into the same persistent run, `resume` to continue launch and observation, `status` for observation only, and `finish` after collection to validate worker results, record dispositions, release leases, and close owned workspaces. The coordinator supplies intent and judges the results. Current explicit instructions take precedence through an `override` record; its instruction must reflect real authorization.

Success has separate layers: a helper operation returned; a worker settled; its receipt and artifacts were collected; and the coordinator accepted its work. A `collected` batch still has `acceptance: pending`. Missing files, malformed receipts, and uncertain effects remain visible. Managed Codex jobs without an explicit model pin pass the prompt to a fresh `agent start` as one native argument; prompts containing line breaks use a run-adjacent UTF-8 file and a one-line pointer to avoid unsafe multiline argument encoding. The helper then verifies the owned identity and visible `Working` state before marking submission and observing it. A Herdr startup timeout is expected for this prompt-bearing launch, but is not delivery evidence by itself. The helper never answers approval dialogs or blindly repeats a timed-out prompt.

An explicit Codex model pin makes startup a separate verification turn. The
startup argument contains a short attempt-specific probe. The helper reads the
current model label and session ID from the owned pane, then checks the native
model ID in that session's rollout against the requested ID. The rollout must
record this attempt's completed probe and working directory. The helper rechecks
the current session and rollout immediately before sending the task. A missing,
truncated, mismatched, or stale observation holds the task. Resume can pick up
a verified probe without restarting it. A fresh quota retry requires its own
probe. This check requires the coordinator and worker to share the Codex session
directory and the pane to show the full configured status line.

The structured [launch policy](../launch-policy.json) owns executable routing/defaults. Existing CLI behavior is bound by a verified host-contract file. Read [host integration](host-integration.md) before first live use or when the installed CLI/server changes. Live control is unavailable in a jail. Offline preview and tests work there.

## Call

Paths to the entrypoint and policy are relative to this skill; use absolute paths in calls made from elsewhere. Keep the same run directory for the lifetime of a request.

```sh
python3 scripts/herdr-jobs.py run --manifest request.json --policy launch-policy.json --run-dir RUN_DIR --preview
python3 scripts/herdr-jobs.py run --manifest request.json --policy launch-policy.json --run-dir RUN_DIR --host-contract HOST_CONTRACT --wait-seconds 30
python3 scripts/herdr-jobs.py add --manifest one-job.json --policy launch-policy.json --run-dir RUN_DIR --host-contract HOST_CONTRACT --wait-seconds 30
python3 scripts/herdr-jobs.py resume --run-dir RUN_DIR --wait-seconds 30
python3 scripts/herdr-jobs.py status --run-dir RUN_DIR --wait-seconds 30
python3 scripts/herdr-jobs.py status --run-dir RUN_DIR --wait-seconds 0 --summary
python3 scripts/herdr-jobs.py finish --run-dir RUN_DIR --wait-seconds 30
python3 scripts/herdr-jobs.py cleanup-stale
python3 scripts/herdr-jobs.py cleanup-stale --apply
python3 scripts/herdr-jobs.py close-workspace WORKSPACE_ID
```

`status --summary` prints one fixed table row per job (`job`, `pane`, `state`,
`disposition`, `lease`); missing values are `-`. With `--wait-seconds 0`, it
reports local checkpoint state only. Plain `status` retains its JSON output.

For positive `--wait-seconds`, the helper uses a monotonic deadline for the
whole call, including time spent waiting for another call's run lock. Lock
contention is retried within that budget. Positive-budget `run`, `add`,
`resume`, `continue`, and `status` calls repeatedly observe unsettled jobs
through their recorded pane IDs until all jobs settle or the deadline expires,
even when an observation does not verify active work. They do not use the
focused workspace as a completion signal and checkpoint the latest observation
if the deadline expires. `status` remains observation-only and never launches
a job. A verified working pane whose visible output fingerprint does not change
for 300 seconds reports a progress timeout in the job issue; this is independent
of the result receipt and provider stream timeout. It is a prompt to inspect,
not proof that the worker stopped, and it does not release the admission slot.
A changed pane clears that warning. Zero-budget status does not observe progress.

`cleanup-stale` defaults to a read-only report. It maps held provider leases
for settled jobs to managed run state and, with `--apply`, delegates mapped
settled runs to `finish` so leases are released before owned workspaces close.
Unsettled managed jobs are retained. An orphan lease is released by ID with
reconciliation evidence only when its admission record names a launch pane and
Herdr confirms a finished agent at a shell prompt there; an orphan without a
pending launch effect, or without that confirmation, is retained and refused. The command never closes an unknown workspace. Inspect the report and
reconcile a refused lease through its owning run.
Do not use raw `herdr workspace close` for lease-bound panes; use this command
or `finish --run-dir RUN_DIR` so admission capacity is reconciled first. The
`close-workspace` guard refuses a workspace with a held managed lease and names
the run directory. Once every owner is settled, no effect is pending, and the
run holds no provider lease, `close-workspace` can close the workspace directly;
recorded panes must be terminal at a shell prompt. It records `workspace_closed`
under the run lock. `cleanup-stale` also discovers these settled workspaces after
lease release and proposes the same close action. Active and unverified workers
stay open. Ordinary workspaces retain Herdr's existing close behavior.

`finish` accepts a current verified `--host-contract` for cleanup after binding
changes, while preserving the original launch binding and recording the cleanup
binding digest. Session identity and model identity must still match. This path
only observes, collects, cancels verified inactive attempts, and closes resources;
`resume` and `add` still require the original launch binding. To cancel an inactive
stale attempt without a receipt, use `finish --coordinator-disposition-override
JOB_ID=cancelled --coordinator-override-reason "<user instruction/reason>"`.
Live or unverified workers and unresolved effects remain blocked, except an old
unproven prompt on a verified inactive worker (see `JOB_ID=cancelled` below).

If an owned worker workspace was closed externally, run `finish --run-dir
RUN_DIR` with a positive observation budget to reconcile it, then inspect its
per-job issues. The helper requires a move recorded for the current attempt and
pane, plus an authoritative Herdr workspace list confirming the saved workspace
is absent. A missing agent/pane response alone does not establish absence. It
collects any matching receipt and artifacts and checkpoints an
`external_workspace_closed` history record before releasing that attempt's
provider slot. The record includes the resource identity, receipt digest when
available, remaining pending effect, and the admission lease with its unknown
effect metadata when present. A lease naming a different run or effect owner is
retained for inspection. Later `resume` calls retain that
retirement and never relaunch the attempt or restore its stale reservation.
Positive-budget observation can still collect a late matching receipt for a
retired attempt without settling it or discarding its unresolved effects.

This retires resources, not the worker outcome: `workspace_closed` is true,
`settled` remains false, and `issue_code: external_workspace_closed` requests
coordinator review. `finish_complete` remains false; a matching receipt is still
subject to review. Missing or invalid receipts and unknown start/prompt/jail
effects remain visible as collection errors or unresolved effects. Neither a
`DONE` file nor workspace disappearance proves success. An ambiguous split,
move, or retry-setup effect cannot be retired this way, because the saved
workspace does not establish where all of its resources ended up. Missing
ownership evidence, an open workspace, or a failed workspace-list call also
retains the reservation for inspection.

Loading a checkpoint (including zero-budget `status`) reads actual admission
ownership without acquiring a slot. Positive-budget observation reconciles
retired resources before restoring reservations for workers that remain active
or ambiguous. Do not manually release a live or ambiguously owned worker's slot.

`finish` maps worker outcomes to coordinator dispositions using the worker
contract: `ready` → `completed`, `blocked` → `blocked`, `partial` → `failed`,
and `failed` → `failed`. It validates result records, confirms each receipt lists `result.json`
and every declared artifact file, records dispositions, releases provider leases,
and closes settled workspaces. A successful cleanup returns `next_action.kind`
`review`; it does not accept the work, and `acceptance` remains pending.

For a repository-writing job, `finish` compares the candidate's branch, head,
and base with the leased worktree. It normally releases the repository-worktree
lease only when that candidate is clean and its head is merged into the
repository's local `main` branch. A dirty, mismatched, or unmerged worktree
stays leased and the per-job finish result explains why. Use
`lease-worktree.py status` to inspect it. Release or retention and its reason
are checkpointed and validated on reload. After a retained candidate merges,
rerun `finish` to release it, even if its workspace was already closed.
For managed jobs, a coordinator disposition override to `failed` with its
required reason records abandonment and lets `finish` force-release that job's
unmerged or dirty worktree.
An explicit abandonment after an earlier normal finish can supersede the
completed, blocked, or failed disposition (including partial worker results and
startup failures); the prior disposition and its replacement are preserved
in job history. A startup failure has no worker candidate to verify, so normal
finish retains its lease even after a later merge; explicit abandonment permits
release. Detected active use always retains the worktree during `finish`,
including abandonment; rerun after that use ends.
Direct use of `lease-worktree.py release` requires `--who` and `--why`, and requires
`--force` to remove in-use, dirty, or unmerged worktrees.

For an opted-in `local_lane` job, `finish` also runs the declared independent
validator against the collected output directory. Record coordinator review
with `--coordinator-grade JOB_ID=accepted|rework|rejected`; acceptance is
refused until the validator passes. The final result records both the grade
and validator status. A failed validator keeps an accepted or rework job open;
the coordinator can reject it to close the attempt while preserving the failed
validation evidence.

The coordinator can explicitly change a worker disposition for a specific job
with the repeatable `--coordinator-disposition-override JOB_ID=DISPOSITION`
flag and a non-empty `--coordinator-override-reason`. The reason is recorded in
the run checkpoint and disposition evidence. A saved override remains in force
for later `finish` retries.

To abandon a job that has no collected receipt, use `JOB_ID=cancelled` with a
reason. This works for pending jobs that never launched and for interrupted
launched jobs whose exact owned worker is freshly verified idle, done, or exited.
It also accepts an already closed workspace with a saved
`external_workspace_closed` retirement record matching the job's exact attempt,
pane, and workspace. This records cancellation without querying the missing pane
again; unresolved external effects still prevent cancellation.
It requires no `worker_result` declaration. Active or unverified workers,
other unresolved external effects, ambiguous lease ownership, and jobs with a
collected receipt are refused.

An unproven `prompt` (`effect_delivery_unproven`) can be abandoned this way. Its
own pane must be open, the usual ownership checks must freshly verify the worker
as idle, done, or exited, and the prompt effect must have started at least 120
seconds ago. An idle worker may not have started a new prompt yet. A call ends
within 60 seconds, so this leaves at least 60 more for the worker to show
activity. This is wall-clock time, so after the machine slept or its clock changed,
wait two more minutes and look at the pane first. An earlier `finish` is refused
and names the start time; retry it later.
History records `effect_abandoned` with the reason, and the prompt is never
replayed. Pending split, move, retry-setup, start, jail, continue, and
workspace-close effects are still refused, and so is a pending prompt whose
workspace was closed externally.

A recognized Pi provider error, `Error: 429 {JSON}` or `Error: 429: {JSON}` with
a known marker, resolves the pending prompt without this override. `finish` then
still needs `JOB_ID=cancelled` to close the job, because there is no receipt.
This works while the one fresh attempt waits for its backoff, however long, and
after that attempt also hits the limit. The error is ignored when the job's own
assignment quotes one, or when the worker already has a valid receipt.

Cancellation does not stop a worker; reconcile or stop it through the authorized
runtime path first. Normal collected-result validation and
completed/blocked/failed overrides are unchanged.

```sh
python3 scripts/herdr-jobs.py finish --run-dir RUN_DIR \
  --coordinator-disposition-override job-pending=cancelled \
  --coordinator-override-reason "Superseded by a new assignment; abandon this attempt."
```

Cancellation records a terminal `cancelled` disposition and audit evidence,
without creating a worker result or receipt. Jobs declaring `worker_result` also
get a `disposition.json` for their assigned task/revision. The validation status
is `cancelled_without_receipt`; acceptance remains pending and the batch can
still report `partial` because no worker result was collected. Later resume
calls never relaunch a cancelled job. Finish retries retain the saved reason
and recheck worker inactivity before retrying an open workspace close.
Cancellation explicitly abandons a repository candidate, so it permits releasing
an unmerged or dirty worktree with the recorded reason. Detected active use or
unverified worktree lease identity still retains that lease; retry finish after
the use ends. A never-launched job has no workspace to close, and cancelling it
does not release another job's provider slot.

```sh
python3 scripts/herdr-jobs.py finish --run-dir RUN_DIR \
  --coordinator-disposition-override job-1=completed \
  --coordinator-override-reason "Reviewed the blocker and approved completion."
```

An added manifest must use the existing `request_id`, pinned policy, and run
concurrency, and contain one unique `job_id`. Its optional `retry_override`,
when supplied, must match the run's pinned value; omit it to inherit that value
for matching workers in the added jobs. Additions append to `state.json`;
they do not replace earlier attempts, receipts, or collections. Use the same
run directory for the lifetime of that fleet. `finish` does not launch work and
normally closes only jobs that are settled and have a valid collected receipt. A missing
workspace ID or failed worker-result validation leaves the job open with an
actionable issue.

Immediately before an ordinary Codex launch, the helper writes trust for the
canonical, exact `-C` cwd to `$CODEX_HOME/config.toml` (default
`~/.codex/config.toml`). The coordinator and Herdr worker must use the same
Codex home. A sibling `config.toml.orchestrator.lock` serializes managed writers.
The TOML-aware edit preserves unrelated bytes, makes a durable mode-0600
`config.toml.orchestrator-backup-*` copy first, and atomically replaces the config.
Already trusted entries require no rewrite or backup. Auth and MCP settings stay
in the existing home; the helper does not read auth files or create an overlay.
The former `-c projects.*.trust_level` override did not suppress the live trust
dialog and is not the prevention mechanism. Jail `exec` workers keep their
existing launcher and config; this pre-trust applies to ordinary host workers.

Immediately before an ordinary Claude start, the helper also pre-trusts only
the canonical worker cwd. Claude Code 2.1.318 stores this as
`projects[canonical_cwd].hasTrustDialogAccepted: true` in `~/.claude.json`, or
`$CLAUDE_CONFIG_DIR/.claude.json` when that absolute override is set. The
coordinator and Herdr worker must share that config location. The format and
path selector were verified from the installed package's `yy`, `Q7e`, `TDr`,
and `X_` functions; the public [settings documentation](https://code.claude.com/docs/en/settings)
also identifies `.claude.json` as the per-project trust store. Legacy
`.config.json` and custom OAuth config selection require a verified adapter
and are refused by this path.

A sibling `.claude.json.orchestrator.lock` serializes managed trust writers.
The helper preserves all unrelated JSON bytes, writes and fsyncs a mode-0600
`.claude.json.orchestrator-backup-*` copy and its directory before atomic
replacement, and makes no config write or backup when the exact cwd is already
trusted. It never adds ancestor, sibling, or repository-root trust. Malformed
JSON, duplicate keys, invalid project shapes, symlinks, and nonregular files
refuse start. A detected external edit aborts; as with Codex, an editor outside
the managed lock can race the final replace. No credentials file is read.
Persisted trust may still be ignored by the runtime or a different worker
environment; a remaining dialog fails closed with no input or prompt sent.

A Codex startup trust dialog is a failed launch with an actionable config/cwd
message. No dialog input or task replay is sent. The pending start is resolved
as failed, admission is released, and `finish` can close that owned workspace
without a worker receipt. Its disposition defaults to `failed`; a coordinator
may explicitly override it to `blocked` with a reason. `completed` is refused.
The validation status is `not_started`, and no worker result or receipt is
fabricated. Resume/session dialogs remain unresolved for coordinator inspection.

Pre-trust a new directory for a worker the managed launcher will not start
(hand-run or scheduled `claude`/`codex`, a lane script) with:

```sh
python3 scripts/herdr-jobs.py trust-cwd /home/deadhand/.local/share/orchestrator/runs/DATE/TASK
python3 scripts/herdr-jobs.py trust-cwd RUN_OR_WORKTREE_DIR --runtime claude --claude-config TEMP/.claude.json
```

The command trusts only that exact, existing directory in the Codex and/or
Claude config, using the same lock, backup, and atomic-replace protocol as a
managed start. It refuses relative or `..` paths, a missing path, the
orchestrator root itself, and anything that resolves outside
`/home/deadhand/.local/share/orchestrator/` (including symlinks out of it).
Already trusted directories need no rewrite or backup. Create the directory
first; it never adds ancestor, sibling, or repository-root trust. With
`--runtime all` the Codex config is written first and the Claude config second,
each under its own lock. If the second fails, the command exits non-zero after
the first was already updated; fix the reported cause and rerun, which is
idempotent.

Inspect stale scoped trust entries with:

```sh
python3 scripts/herdr-jobs.py prune-codex-trust
python3 scripts/herdr-jobs.py prune-codex-trust --config TEMP_CODEX_HOME/config.toml --dry-run
```

`prune-claude-trust` takes the same `--config`, `--dry-run`, `--apply`, and
`--runs-before` options for `~/.claude.json` project entries.
Only trust entries under `/home/deadhand/.local/share/orchestrator/` whose paths
no longer exist qualify; `--runs-before YYYY-MM-DD` also qualifies existing
`runs/<date>/` directories dated before that day (worktrees are never pruned
while they exist, so remove finished worktrees first). Other existing paths,
dangling symlinks, sibling roots, parent traversals, and unrelated project keys are preserved. The default dry-run
does not write a lock, config, or backup. `--apply` opts into removal under the
same lock/backup/atomic-replacement protocol. Review a dry-run report before
each `--apply`; applying to the live `~/.codex` or `~/.claude.json` is an
operator step, not part of a worker task. Cooperating managed writers share
the lock; other config editors do not. A detected external edit aborts rather
than overwriting it, but an editor racing the final replace cannot be excluded.

A matching receipt and collected artifacts also prove submission after manual
continuation in the same pane, even if the checkpoint still says `moved`,
`retry_ready`, or `ready` with no pending effect. Observation records this
reconciliation before `resume` can launch again. Settlement still requires a
verified owned pane in `idle`, `done`, or `exited`; unresolved resource effects
and invalid receipts do not authorize closure. A `DONE` file alone is insufficient.

Preview validates the request, policy, and prompts offline; it does not read the host contract and cannot report a missing or unverified binding. Before the first live call, confirm that `jail_export` is verified and bound to the child's output root, and that `jail_default` attests the exact research route: Pi with `gpt-6.3-astra` at xhigh by default, or Codex with the same model and effort under an explicit Codex jail policy. See [host integration](host-integration.md) for verification and binding details.

Execute the returned `next_action.argv` as an argument array. A next action of `inspect` requires reading the per-job issues before continuing; it is not permission to repeat an unresolved effect. `status` performs observations and local checkpoints but never launches or prompts. `resume` may launch queued work or continue a proven-safe startup step.

Each positive call budget is at most 60 seconds, including preflight and host commands. With zero budget, the command reports local state only. A new zero-budget run validates input and returns a continuation without creating a job checkpoint or contacting the host. Preview writes nothing and makes no host calls. Ordinary calls can create the run directory and its lock before discovering a missing capability.

## Request schema

See the runnable [example manifest](../examples/manifest.json). UTF-8 JSON rejects duplicate keys, non-finite numbers, unknown fields, and wrong types.

| Record | Required fields | Optional fields |
|---|---|---|
| Manifest | `schema_version: 1`, `request_id: string`, `jobs: array` | `concurrency: integer`, `retry_override` |
| Job | `job_id`, `name`, `task_kind`, `task_file`, `cwd`, `output_expectation`, `writes_repository: boolean` | `override`, `repository_worktree`, `repository_checkout`, `worker_result`, `task_class`, `model_choice`, `routing_assessment`, `worker_mode`, `protected_paths`, `editable_paths`, `acceptance_tests`, `required_context`, `tracker_writes`, `local_lane`, `independent_validator`, `local_lane_scope`, `review_of`, `review_kind`, `prior_head`, `candidate_branch`, `structured_brief`, `ticket_id` |
| Override | `instruction: string` | `runtime: string`, `model: string`, `provider: string`, `effort: string` |
| Worker result | `task_id`, `assignment_revision` | none |

### Schedule the independent review up front

Coding work requires an independent review; the author's self-review is optional.
Add this entry alongside the coding job, or supply it as the one job in an `add`
manifest for an existing run:

```json
{"job_id": "review-code", "review_of": "code"}
```

`review_of` must name a distinct coding job with `writes_repository: true` and
`worker_result`. Review jobs are ordinary, read-only jobs. The helper supplies
their name, cwd, output expectation, template and distinct worker task identity;
normal model routing and concurrency/admission limits apply. Optional routing
overrides select the reviewer independently. Do not supply `task_file`,
`repository_worktree`, or `worker_result` on a linked review job.

The reviewer waits without allocating a pane until the author settles with a
complete, unresolved-free collection and a valid, ready worker result. The
helper verifies the receipt-pinned candidate and current branch head, then
resolves the repository only from `candidate.repo`; the author's `cwd` or any
default checkout is never used. `candidate.repo` must be an absolute path to the
main checkout or a linked worktree of the author's leased repository (same Git
common directory). The candidate branch must be checked out in exactly one
worktree, that worktree must exist, and it must be the author's leased
`repository_worktree.path`, with its current Git common directory matching the
candidate repository. A relative, missing, foreign, or ambiguous location
leaves the reviewer unlaunched with a `cannot pin independent review` issue.
The generated brief prints the resolved repository, worktree, and Git common
directory for coordinator verification; the same values are retained in the
job's `review_binding`. The helper then renders the [review-worker template](review.md#copyable-review-worker-brief-full-or-delta)
with the coding task ID, author/reviewer identities and candidate base/head.
The originating author brief and required context are supplied as spec evidence.
The reviewer writes its explicit verdict in `done.json`, alongside the task,
capture ID and counts. Its launcher `result.json` uses the distinct reviewer
task ID; the sidecar and `done.json` use the coding task ID.

`review_kind` defaults to `full`. For a delta, also provide
`"review_kind": "delta", "prior_head": "FULL_PREVIOUSLY_REVIEWED_SHA"`.
The helper verifies that `prior_head` lies between the candidate base and head
and uses it as the capture base. Full bundles use `review/`; each separate delta
job uses `review-r1/` in its own output directory. Supply prior review/finding
records through `required_context` when needed. Preparation renumbers the
ordered review chain into one batch and checks coverage through the candidate.

`worker-records.py prepare-preflight` selects jobs linked to `--job-id` by default,
in managed request order. Put full and delta jobs in review order. Explicit
`--review-job` selection remains available. Preparation requires settled,
complete linked reviews and refuses a missing verdict in `done.json`; the
integration gate must still return `ready` before integration.

Request/job identifiers contain 1–64 letters, digits, underscores or hyphens and begin with a letter or digit. Job IDs are unique within the batch. `task_kind` is `ordinary` or `deep_research`; the coordinator supplies it explicitly. Managed Herdr Jobs refuse `shopping`; use the host pane-command workflow documented in [PREFERENCES.md](../PREFERENCES.md), not an unmanaged `herdr agent start` workaround. Claude Code maps to runtime `claude-code` and Herdr kind `claude`; managed launch is available only after the live host contract lists `claude` following the verification steps in [host integration](host-integration.md). Until that binding is verified, the `unavailable_capability` refusal stands. Task paths and working directories resolve relative to the manifest. A job's output expectation states what useful work must be in its result.

Ordinary jobs can set `model_choice` to a name from the model menu; omission uses
the policy's default entry unless an ordinary runtime or explicit override is set.
See [model routing](model-routing.md). The field is refused on jail routes.
Explicit tuple overrides win and are never substituted. Preview includes effective provider, effort, and the pinned route;
live preflight validates exact native model/provider/effort capabilities before
any pane or worker is created.

Every prepared job has a coordinator-owned `route_decision`; optional
`routing_assessment` records task-specific difficulty and sufficiency evidence.
Native dispatch uses the same manifest and launch boundary. See
[route decisions](route-decisions.md) for the schema, pin dimensions,
failed-preflight records, telemetry and parked-worker lease lifecycle.

The `local_lane` flag is a deliberate opt-in for an ordinary host job outside
the model menu. It requires the complete override tuple
`runtime: pi`, `provider: llama-local`, `model: qwen3.8-27b-uncensored`, and
`effort: medium`; do not include `model_choice`.
It also requires `task_class` from the policy allowlist: `triage`, `summary`,
`contract_artifact`, `bounded_code_edit`, `inventory`, or
`local_file_analysis`. A missing or unsupported class is refused during
request preparation, before host preflight or launch. These classes are for
trivial, self-contained, validator-checkable work with supplied local inputs;
networked, credentialed, destructive, and review-verdict tasks are excluded.
Each request must also declare `local_lane_scope` with `network_access`,
`credential_access`, `credentials_in_environment`, and `destructive_actions`
all set to `false`; any missing or true field is refused during preparation.
Do not put credentials or secrets in task files or override instructions. The
final prompt is checked for common secret-value patterns before launch. The
worker instructions prohibit reading the process environment or secret files;
the launcher adds no credential values to the worker prompt. Before a local Pi
start, the launcher replaces the moved pane's shell with an `env -i` shell and
runs its Herdr CLI calls with the same allowlist: `HOME`, `PATH`, `TERM`,
`LANG`, Herdr pane integration variables, and Pi agent/session directory
variables when present. API keys and tokens from the coordinator environment
are not passed to the worker.
The job must set `writes_repository: true`, use its recorded throwaway linked
worktree for `cwd`, declare acceptance tests, and provide
`independent_validator: {"argv": ["...", "{output_dir}"]}`. The command is
run without a shell at `finish`. Admission caps `llama-local` at one active
lease across managed and direct launches. Preflight also requires the active
`llama-server.service` user unit and at least 2048 MiB free GPU memory. The
service is expected to pin `reasoning_effort=medium`; the route records medium
but does not send Pi's unsupported `--thinking` value. The route never uses the
jail.

Managed Pi workers start with `--approve`, which trusts the worker's project files
for that process only. On this host Pi may stop at a permission prompt; Herdr
then reports the pane as blocked. Matt answers it, or the coordinator
reports it. Never add `--auto-approve` to avoid it.

Pi starts with its normal `PI_CODING_AGENT_DIR` (default `~/.pi/agent`), so its
configured MCP servers and extensions remain available. The local route does
not add `--no-mcp` or `--no-extensions`, replace the agent directory, or edit
live Pi configuration. Configured tools remain available, but their use must
stay within the declared bounded class and must not disclose credential
material. Read-only setup inspection and any future config changes belong in
the task's `live-config-proposal.md`.

For a jailed research job, optional `task_class` selects the per-run idle
timeout from `launch-policy.json`: `short_routine` uses 300000 ms and
`long_form_research` uses 600000 ms. A missing or unrecognized class uses the
300000 ms default; `deep_research` alone does not select 600000 ms. The helper
passes `--http-idle-timeout-ms <value>` to the Pi jail adapter or, for an
explicit Codex policy, `-c model_providers.train-openai.stream_idle_timeout_ms=<value>`.
Neither setting limits total job time or changes shared configuration. Host
`retry_override` settings do not apply to jail workers.

Every prepared job carries `worker_mode` (`literal` or `inferential`) and the
default protected-path list. The mode changes how ambiguity is handled in the
brief; it never changes the model choice. `acceptance_tests` are added
to the protected list automatically, and a declared `editable_paths` entry
that overlaps any protected path is rejected before launch. Jailed jobs must
also provide `required_context` entries with at least one test and one fixture.
For `/ctx` inputs, each host-side check reads `/var/lib/pii-jail/build/current`
to select `build/ctx-<id>`. The pointer must be a regular file containing one
ASCII ID (`[A-Za-z0-9][A-Za-z0-9._-]{0,63}`) with at most one final newline.
A missing or unreadable pointer, invalid ID, missing or symlinked generation,
or path from an older generation (including `build/ctx`) fails validation.
The separate `work` export still maps to `/work` and does not need the pointer.

The managed helper checks the current staged inputs. The host-side runner
rechecks the required files against the then-current generation from its launch
request before invoking the jail launcher. These checks do not pin a generation
or prove which bytes reach the worker. The launcher’s newly sealed generation
is the launch boundary and may differ from the one observed during preflight.

The task is sent inline and must carry exactly one `json jail-preflight` inventory block from the
[jailed-task brief template](../templates/jail-task-brief.md) listing every
file the worker reads. Launch preflight refuses a jailed task with no inventory,
or with an invalid one, as `invalid_input` before any jail effect; there is no
fallback to scanning prose. Each production, test, fixture, and prior input
must be a declared `required_context` path as the worker sees it: a
bundle-relative entry resolves under `/ctx`, and an absolute entry is taken as
a path under an exported jail root (`/ctx/` or `/work/`) such as
`/work/brief.md` (use it only when that path is a declared `required_context`
file staged outside the bundle). An undeclared, host-spelled, or directory entry
is refused. Prose is not parsed, so wording such as "read-only on /ctx" or "do
not read /etc/shadow" never causes a refusal, and a path named only in prose is
not checked: put it in the inventory. The staged-bundle
`check-brief --jail --bundle-root` check accepts the same entry forms: it opens
bundle-relative and `/ctx/<entry>` files in the bundle, checks only the shape of
`/work/<entry>` paths, which are not in the bundle, and refuses any other
absolute path (host-spelled, `/etc`, `/tmp`, bare `/ctx` or `/work`); the launch
check then matches `/work/` entries against `required_context`.

A task file that is a structured worker brief must carry a `json worker-brief`
declaration matching the job’s identity, `cwd`, repository binding, and path
scope; see [pre-launch brief validation](workers.md#pre-launch-brief-validation).
A mismatch, leftover, or duplicate instruction is `invalid_input` before any
run state or launch effect.

Offline `run --preview` and `add --preview` include per-job
`edit_scope_warnings` when local symlinks in declared editable paths or literal
task path references resolve outside the declared editable locations. The
warning does not grant access or determine whether a reference is an edit.
Follow the [worker pre-dispatch checklist](workers.md#pre-dispatch-checklist)
to inventory every required edit and verify its destination; jail namespaces
are reported as unverified by this host-only check.

`worker_result` opts a job into the shared worker-record contract. The helper
then asks for a `result.json` bound to that task ID and assignment revision,
collects it and every artifact it names, and lets `finish` validate it before
writing `disposition.json`. Jobs without `worker_result` keep the original
receipt contract (`result.md` plus `receipt.json`) and remain valid with
existing manifests and receipts. `finish` reports that worker-result
validation was not requested for these receipt-only jobs.

For integration evidence, enable `worker_result` on coding jobs and have review
jobs collect their `review/` (or `review-rN/`) Markdown, sidecar and completed
capture as a single uncompressed `capture.tar` artifact. This avoids consuming
one receipt slot per capture file; retain the `review/` or `review-rN/` prefix
on capture paths inside the archive. The usual artifact size limits still apply.
Run `integration-preflight.py --managed-run RUN_DIR` once per source
run, with the usual `--repo`, `--target`, `--run-dir` evidence destination and
`--candidate` arguments. The managed adapter generates the roster, derives
author/reviewer identities and panes from helper state, and checks collected
snapshots directly. Follow [the managed review brief contract](review.md) for
sidecar task IDs, omitted identity fields, completion counts and dispositions;
receipt-only coding jobs do not supply the required candidate record.

Effort overrides are
validated against each runtime's supported values and mapped to that runtime's
native argument:

| Runtime | Accepted effort values | Native argument |
|---|---|---|
| `codex` | `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `-c model_reasoning_effort=<value>` |
| `pi` | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `--thinking <value>` |
| `claude-code` | `low`, `medium`, `high`, `xhigh` | `--effort <value>` |
| `omp` (retired; saved jobs only) | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `auto` | `--thinking <value>` |

Every prompt names one canonical output directory in both its worker brief and
collection contract. Workers must write the expected result, receipt, and
supporting files there; the collector reads that same directory. Preflight
rejects task text that explicitly names a different output or editable
directory and reports the conflicting declaration and source task file.
This includes prose such as `Place the report at /tmp/review.md` and
`Save the report under ./out`, including quoted paths. Refer to the assigned
output directory in task text instead of choosing a destination.

Other runtimes, including Gemini CLI, reject an effort override before launch;
the launcher does not assume every runtime accepts a generic `--effort` flag.
Effort values are runtime-level capabilities; a selected model may support a
smaller subset. Claude Code receives the resolved exact model as
`--model <id>` when a model is selected, and its requested effort as
`--effort <value>`; the host binding must verify these arguments. Effort is
preserved as requested. Claude effort is capped at `xhigh`: `max` is refused
without downgrading, including when a saved route is preflighted for a new
start. A Pi provider override is also passed to Pi as `--provider` and
used for admission, and requires an explicit model because Pi requires
`--model` with `--provider`.

Managed Claude jobs use `herdr agent start NAME --kind claude --pane PANE --
--model EXACT_ID --effort VALUE`. The adapter checks the bound kind again before
starting or prompting. Startup must produce the owned idle Claude identity
before one prompt is sent; a visible `Working` observation or an attempt-bound
receipt proves delivery. Trust and authentication dialogs remain blocked.
For a selected Haiku model (including its native alias), the launcher first
exports `CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000` in that owned pane and verifies
an attempt-specific readback. An unverified environment leaves the start effect
unresolved and sends no runtime start or task prompt. The environment is scoped
to the worker pane; the shared config edit is limited to exact-cwd trust above.

Claude leases and backoffs use the `claude` provider pool, independently of
Codex. The usual receipt/artifact collector applies to Claude: list `DONE` as a
receipt artifact when it must be collected. A `DONE` marker alone neither
proves delivery nor replaces the receipt or coordinator acceptance.

`retry_override` is an optional run-level object, pinned in `state.json` and
applied only to matching workers in that run. Pi accepts `max_retries` (0–100)
and `max_agent_delay_ms` (0–600000). The helper creates a private pi settings
and session directory under the run folder and selects them in the worker pane;
it uses Pi's documented [`PI_CODING_AGENT_DIR` and
`PI_CODING_AGENT_SESSION_DIR`](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/environment-variables.md)
variables. The shared `~/.pi/agent/settings.json` is read but never edited. A project
`.pi/settings.json` that overrides the selected retry keys stops preflight.
Codex accepts `provider_id` plus `request_max_retries` and/or
`stream_max_retries` (0–100). It requires that provider to be the already
selected, configured custom provider in `$CODEX_HOME/config.toml`; Codex's
retry fields are provider-scoped ([provider implementation](https://github.com/openai/codex/blob/main/codex-rs/model-provider-info/src/lib.rs)).
The built-in `openai`, `ollama`, and `lmstudio` provider IDs are reserved
([validation source](https://github.com/openai/codex/blob/main/codex-rs/config/src/config_toml.rs)),
so those providers and the jail route are refused.

```json
{
  "retry_override": {
    "pi": {"max_retries": 10, "max_agent_delay_ms": 120000}
  }
}
```

If retry tuning is needed and no supported run override exists, leave shared
settings alone. Record the proposed settings change, affected run and worker,
and exact staged command in the run's decision record; wait for authorization
before applying it or retrying work under a new shared setting.

The coordinator writes launcher-owned `telemetry.json` (schema version 1) as a
sidecar in each task output directory. This keeps the schema-v1 `state.json`
checkpoint and public engine result byte-compatible. Older checkpoints that
embedded telemetry in job records remain loadable; the next checkpoint moves
that data to the sidecar. The sidecar records the selected route (`lane`,
`level`, `choice`, `model`, `effort`, `harness`, `provider`), start/end times,
continuation count and reasons, quota signals, a `coordinator_grade` slot that
must remain `pending`, and independent-validation status. A non-pending grade in
worker-writable telemetry is treated as tampering and ignored. `finish` stores
the actual grade in coordinator-owned `coordinator-grades.json` in the run
directory. A local-lane `finish` requires a coordinator grade; an `accepted`
grade additionally requires a passing independent validator.

Limits: 1–128 jobs, an expanded request of at most 8 MiB, and each final worker prompt of at most 100,000 UTF-8 bytes. JSON input files are bounded to 1 MiB. Preview and execution both validate the complete batch and every synthesized prompt before any launch. The run checkpoint has a separate 64 MiB limit. Receipts and collected metadata are each bounded to 256 KiB per job, with 1–256 relative artifact paths, 16 MiB per artifact and 64 MiB total per job.

Every job must explicitly declare `writes_repository` as `true` or `false`.
Existing manifests without this field are rejected; omission never means
non-writer. Set it to `false` for jobs that do not write repository files. A
repository-writing job sets it to `true`, must include either `repository_worktree`
or the approved `repository_checkout` record below,
must declare at least one `editable_paths` entry, and must set `cwd` to that
record's `path`. An empty or omitted editable scope is rejected during
preparation, before launch. A record on a `false` job is rejected.
An optional `candidate_branch` names the branch the writer will commit to; it
must be a plain branch name that `git check-ref-format --branch` accepts
and is rejected on a non-writer. A JSON brief that declares a repository requires
`candidate_branch`; prose tasks with a candidate branch need no JSON declaration.
Optional `structured_brief: true` requires a structured
worker brief on any job; see [pre-launch brief validation](workers.md#pre-launch-brief-validation).
For a user-approved merge or other action in an existing checkout, use
`repository_checkout` instead of a leased worktree:

```json
"writes_repository": true,
"repository_checkout": {
  "path": "/absolute/repository/checkout",
  "base_commit": "<full current HEAD commit>",
  "instruction": "<the user's instruction authorizing work in this checkout>"
},
"editable_paths": ["README.md"],
"structured_brief": false
```

Set `cwd` to that checkout. Live preflight verifies the Git root, pinned HEAD,
and clean tracked/untracked state before launch. Keep the task prose short and
name the authorized merge and checks. This checkout is never removed by `finish`.
The local model lane still requires its isolated leased worktree and validator.

Produce a writer record with:

```sh
python3 scripts/lease-worktree.py acquire --repo <expected-repository> \
  --lease-holder <run-task-id> --expected-base <full-commit-id>
```

Omit `--expected-base` only when the assignment does not pin a base. The record has
`schema_version`, `path`, `lease_id`, `lease_holder`, `repo_root`,
`git_common_dir`, and `base_commit`. Acquisition always stores the primary checkout
as `repo_root`, including when called from a linked worktree. Status and release
resolve legacy temporary roots through the worktree's verified Git common directory;
list reports broken neighbours as issue rows while healthy leases remain usable.
A managed writer preflight confirms the
current lease ID and holder, then verifies that the canonical cwd is a
registered linked worktree of the recorded repository and that `HEAD` still
matches `base_commit`. It does this before the first pane is created and while
resuming that writer's prelaunch phases. Add and resume skip the base check for
already submitted writers, whose own commits may have advanced `HEAD`; pending
writers still require their own recorded base. Preview
checks the explicit writer intent, record shape, and cwd pairing offline; it
does not claim that the live lease is valid. Every writer record is verified
before the first pane is created.

If verification fails after the worktree is created, the helper tries to remove
it and names the path when it cannot. Inspect that path before another allocation
attempt. The helper never retries and emits a record only after allocation and
verification succeed.

Ordinary runtime/model/effort defaults come from the configured model menu, as described in [model routing](model-routing.md). A legacy policy without a menu or ladder still requires a settled ordinary runtime or explicit request override. The override instruction leads the worker prompt as the current user instruction. A runtime override on an `ordinary` job selects that Herdr-agent runtime. On a `deep_research` job it may only restate the policy runtime; naming a different one is refused (`decision_needed`) rather than converting the job out of its isolation route. When the user explicitly names another runtime for deep-research work, re-issue it as `task_kind: ordinary`. Exact unavailable runtimes/models produce an actionable failure, without substitution. Exact models are checked against discovery and pinned. Exact jail model selection is unsupported until its separate catalog is verified; omit the model for the jail runtime default. For admission, an explicit `provider` override wins; otherwise the provider comes from the resolved model ID prefix or the runtime ID. The model key is the resolved model ID, or `default` when no model was requested.

## State and recovery

For desktop unattended fleets, the tested out-of-session driver is
[`codex-heartbeat.timer`](unattended.md#desktop-codex-heartbeat). It calls
`resume` when quota permits and feeds an approved `ORDER`
backlog up to the run's stored concurrency. The launcher labels workspaces at creation; the heartbeat does not rename them.
It uses the recorded coordinator pane as the worker split origin and retries
`finish` until every returned job either has a closed workspace or no pane.
`DONE` and `CANCELLED` markers count as terminal for this feeder; cancelled jobs
are skipped during pane supervision. JSON add errors stop feeding for the pass
and queue a wake. These markers and wakes do not replace receipts, acceptance, or
`check-closeout`. The canonical heartbeat uses per-job route files (defaulting
to Codex `gpt-6-luna`/low) and requires fresh quota above 10% in every reported
window before launching; check routes and authorization before enrolling a run.
It is separate from the helper's own recovery and does not install itself when
this skill is loaded.

The explicit run directory contains `state.json`, a per-run lock, worker output directories, immutable collection revisions, and (for jail work) launcher requests and exit records. Files are written through temporary files and atomic replacement. State retains request/policy digests, attempts, returned IDs, observations, and pending effects. The same request and run directory resume; altered content conflicts. Different directories are independent runs, even if the caller reuses a request ID. Provider admission is the shared exception: all launch paths use the locked host file `~/.local/state/orchestrator/provider-admission.json` and its adjacent lock.

Plan → act → observe → checkpoint: persist an effect intent, issue the command, validate the response, then persist its result. A pane move changes the ID; all later operations use the returned ID. A lost response can leave an effect ambiguous. A matching worker receipt proves prompt delivery. For a pending prompt-bearing Codex start, require a matching receipt, or verified owned identity plus visible `Working` activity or an observed `done` lifecycle. The timed Codex status can sit above its input/footer and be truncated in narrow panes. A completed turn proves delivery even when no active turn was sampled; it does not prove result collection. Idle, unknown, blocked, and unverified identities remain unresolved. Other agent kinds retain the verified startup then prompt sequence. An unidentified split or move stays unresolved. Inspect host resources under the original request's authority before deciding how to handle that case; creating a fresh run is not an automatic retry.

If Codex shows a trust or resume/session dialog, or delivery remains unproven,
the job is blocked or unresolved and the managed launcher sends no dialog input.
Inspect the owned pane with `herdr agent get <name>` and
`herdr pane read <pane-id> --source recent-unwrapped --lines 120`. Never choose
**Use session directory**. A coordinator must verify the exact assigned path
before a human resolves a trust prompt. Reconcile whether the prompt started or
produced output before retrying. An authorized retry requires the old Codex
process to have exited, the pane to be at a shell prompt, and any prior result
to be collected; create a new run directory only for that fresh attempt.

The run concurrency and shared provider cap both apply. Managed jobs reserve provider capacity before the first pane is created and report the same provider-wide active count as the admission CLI. Capacity, backoff and [launch-policy](admission-gates.md) waits appear as `admission_wait` and do not count as task failures. Startup, working, blocked, and ambiguously active workers occupy slots. A worker with proven settled activity releases its slot while collection stays incomplete. Idle without a matching receipt or previously observed visible `Working` marker does not prove that the submitted prompt landed. An owned Codex `done` observation reconciles its pending prompt-bearing start and releases capacity while a missing receipt remains a collection error. The heartbeat may feed unrelated backlog when every unresolved effect is a verified live Codex start; those workers still count toward the concurrency cap. Other unresolved effects and unknown identities block new backlog. For non-Codex agents, the helper verifies the owned worker is idle after startup before sending the prompt, detects trust and authentication dialogs, then requires a matching receipt or visible `Working` marker. It never sends input to a startup dialog. A recognized 429 records model-specific backoff; after the response is terminal, the attempt is queued in the same run and a fresh attempt starts after the window expires. Earlier output folders and repository-worktree lease records remain intact. With no Retry-After or reset metadata, the configured default is 60 seconds.

For finite jail jobs, the internal `jail-runner.py` runs the fixed launcher command and writes an attempt-bound exit record on the host after it returns. This survives disappearance of Herdr's live agent classification. It is not a general shell runner. A missing or mismatched exit record establishes no completion. Created panes/workspaces remain available for inspection.

## Attempt scratch directory

Before the first launch effect of an attempt, the launcher creates a new, empty
directory with mode 700 and names it in the worker prompt. Every attempt gets
its own, including a rate-limit retry. The directories are in `attempt-scratch/`
beside the shared admission state (`~/.local/state/orchestrator/`), outside every
run directory, so scans of a run never find a worker's temporary files. If the
directory cannot be created, the job stays pending with that issue, no worker
starts, and the provider lease is released; `resume` tries again.

The worker need not empty or remove the directory. Do not ask for that in a
brief: a broad delete can be refused and stall finished work.

`finish` removes the directory after the result is validated and the workspace
is closed. It needs a `complete` receipt, no disposition other than `completed`,
and no `rework` or `rejected` grade, and it keeps a directory that the result
names. A grade given after `finish` comes too late, so review first if you may
need the worker's temporary files. The `scratch_created` history entry of the
attempt in `state.json` is the ownership record. Immediately before removal, the
launcher opens the recorded path without following links and checks the attempt,
job, scratch root, inode, owner and mount. It deletes links as links. In any
doubt it leaves the directory. A process that outlives the workspace and moves
files out of the directory during removal can still lose them. A refused or failed removal does not change the
result or the settlement; a later `finish` tries again.

The directory of a failed, blocked, cancelled or rate-limited attempt is kept as
evidence. JSON results list every attempt's directory under the job's
`scratch_directories` with `path`, `status` (`in_use`, `kept` or `removed`) and
`detail`. Nothing removes kept directories automatically; the `finish` message
names them. A launcher crash
between creating and recording a directory can leave an empty one without a
record; the next launch creates another.

| Launch way | Scratch path |
|---|---|
| `herdr-jobs.py`, agent route (Codex, Claude Code, Pi, local lane) | Yes |
| `native-dispatch.py`, agent route | Yes; same engine |
| Either command, jail route (`jail-runner.py`) | No; the jail cannot see the host path |
| `native-jail-runner.py` | No; it keeps its own `scratch_root`, which nothing removes |
| Reducer library (`NativeHerdrAdapter`) | No |
| Isolated audit and offline canary | No; their containers have a private `/tmp` |
| Harness-native subagents | No; this launcher does not start them |

A harness sandbox that limits writes must allow the scratch root.

## Ticket receipt comments

Set a job's `ticket_id` to the positive numeric Vikunja task ID to authorize the
coordinator to post a receipt comment on that ticket. The binding is part of the
pinned job request. Set `VIKUNJA_URL` to the HTTPS instance URL,
`VIKUNJA_PROJECT_ID` to the coordinator's Vikunja project, and one token source:
`ORCHESTRATOR_VIKUNJA_VAULT_KEY`, a key name that `vault-run` can read, or
`ORCHESTRATOR_VIKUNJA_ENV_FILE`, an absolute path to a private,
coordinator-owned file that sets `VIKUNJA_TOKEN`. The vault key wins if both are
set. The token needs task read and task-comment read and create access. The
coordinator reads the token into its HTTP client without exporting it to worker
processes. It verifies the exact ticket belongs to the configured project
before reading or writing its comments.

After the receipt and listed artifacts are verified and copied, the coordinator
posts the receipt outcome, worker-reported candidate and check results, and
outstanding work. Only receipt-listed, assignment-matching `result.json` records
supply candidate and check fields. Receipt-only jobs still report their outcome
and outstanding work. The comment omits artifact contents and check evidence,
bounds text, and redacts known credential patterns. Collection and coordinator
acceptance are independent of comment delivery.

The attempt's journal lives under `ticket-comments/` in the run directory.
Retain it with the run. CLI JSON reports delivery under each bound job's
`ticket_comment` field. A positive-budget resume or status can retry pending
delivery after an explicit rejection or an unavailable tracker. If a send may
have reached the tracker, the coordinator only looks for its unique marker.
An absent marker leaves delivery uncertain and requires manual reconciliation.
A new worker attempt has a new marker, even on the same ticket. Preview and
zero-budget status perform no tracker calls.

## Worker receipt

The helper appends exact output instructions and generated identities to each worker prompt. Workers write their result and supporting artifacts, then atomically write `receipt.json` in the supplied output directory. The schema is:

```json
{
  "schema_version": 1,
  "request_id": "REQUEST_ID_FROM_PROMPT",
  "job_id": "JOB_ID_FROM_PROMPT",
  "attempt_id": "ATTEMPT_ID_FROM_PROMPT",
  "outcome": "complete",
  "artifacts": ["result.md"],
  "unresolved": []
}
```

Outcome is `complete`, `partial`, `blocked`, or `failed`; unresolved items are strings. Artifact paths are bounded relative paths and may not traverse symlinks. The collector hashes and copies the receipt and artifacts into a revision directory, preserving old revisions. The receipt's existence or valid structure does not establish factual correctness.

Deep-research artifacts keep their content contracts. Receipts and intermediate
artifacts are internal state, not publication payloads. The final-report delivery
contract remains separate. Before a jailed research report is queued for delivery,
follow the [canonical deep-research fact-check gate](../../deep-research/SKILL.md#check-and-deliver).

## Results, effects, and fallback

Every successful operation emits one JSON object naming request/run identity, batch state, cap, active count, per-job state, collection evidence, and next-action arguments. Error objects name `error` and `message`; when a validated checkpoint exists, it is included for inspection.

| Exit | Meaning |
|---|---|
| 0 | Operation completed: preview, checkpoint, active work, or collected results; inspect `batch_state` |
| 2 | Invalid input or record |
| 3 | Request/state conflict, changed binding/session, or concurrent caller |
| 4 | Missing/unverified capability or preflight budget exhausted |
| 5 | Unsettled runtime choice |
| 6 | Unresolved external effect |
| 7 | File/encoding error |
| 10 | Partial batch or work needing attention |
| 130 | Interrupted; resume from durable state |

Host calls can create workspaces/panes, start provider-backed workers, and submit task content under existing task authority. The helper writes only its run state, attempt scratch directories, configured artifact locations, collected snapshots, and explicit finish dispositions. `finish` releases the job's provider lease and closes the exact workspace ID recorded from its pane-move response; Herdr 0.9.3 exposes that ID at `result.move_result.created_workspace.workspace_id` (the helper also accepts `workspace.workspace_id` or `workspace_id`). For repository writers, it releases the separate worktree lease after verifying that the candidate branch/head/base matches the lease and is cleanly merged into `main`; it keeps an unmerged lease for review unless the coordinator explicitly abandons it. It performs no installation, registration, automatic cancellation, background-adapter launch, or successor handoff.

If the helper or required binding is unavailable, return the capability gap and its recovery path. A manual continuation must be explicit, preserve policy and receipt obligations, and account for existing owned resources. Unknown effects are not evidence that nothing happened.
