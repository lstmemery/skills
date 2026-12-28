# Runtime operations

Read for launch, observation, stop, runtime/model discovery, or worktree lifecycle.
Use standalone installed tools. Learn the relevant command contract from live
help; examples below are starting points, not evidence of installation.

## Select the backend and harness

- Inside an authorized Herdr-managed session, load and follow skill `herdr`.
  Its generic topology default is overridden by the user's Orchestrator
  preference for a new workspace per worker. The active profile still wins:
  a jail cannot connect to or create work in a host session.
- Outside Herdr, ordinary worker launches need an adapter that consumes the
  same coordinator decision and shared lease. The packaged guarded adapter
  requires Herdr; hold the worker when that binding is unavailable. Exact
  deterministic shell jobs may still use the CLI shell route when permitted.
- Preserve a named harness exactly. A missing CLI process registration can be
  repaired as below; it does not establish a missing Herdr agent kind. Use only
  a verified matching route, or report the specific gap. `omp` and `pi` remain
  distinct. Use native current-session child tools only when task policy permits
  that route and its harness identity is known.

For CLI-backed operations, start with `orchestrator --help` and
`orchestrator help --json --compact`. Inspect `orchestrator doctor --json --compact`
when availability is uncertain. Its registered `runtimeSummary.availableIds`
applies to CLI launches, not all possible Herdr kinds.

If the CLI is missing, installation via the published `@backnotprop/orchestrator-cli`
package is a setup action only where the current task/profile permits it. Preserve
existing configuration. A setup failure leaves the affected route unavailable;
avoid expanding this task into unrelated host provisioning.

## Models and quotas

For ordinary agents, pick the menu entry through
[model routing](model-routing.md); explicit user pins win. Keep jail defaults
outside that menu. Before passing a model, use
`orchestrator models <runtime> --json --compact` or the selected harness's live
equivalent. Match requested labels to returned IDs/aliases; preserve provider-native
values. Resolve latest/default through returned metadata, not version-name sorting.
Partial discovery is incomplete evidence. An unavailable exact model requires
another menu entry or a reported blocker.

When preferences depend on usage, inspect `orchestrator limits --json --compact`
or the provider's available read-only equivalent. Unknown limits are not exhausted.
Apply only specified fallbacks; pause affected new work if policy requires it.

## Run-scoped retry tuning

Retry values belong to a worker run. In a managed-job manifest, set the optional
run-level `retry_override`; the helper pins it in `state.json` and applies it
only to matching workers. Pi uses a run-private `PI_CODING_AGENT_DIR` and
`PI_CODING_AGENT_SESSION_DIR` selected in the owned pane. Codex receives native
`-c model_providers.<id>.*` arguments only when the selected provider is already
a configured custom provider. The built-in Codex providers and jail route have
no supported per-run retry override; stop with a capability gap instead of
editing a shared Codex or pi settings file.

If a worker needs tuning and the requested harness has no supported per-run
override, record a staged proposal and wait for authorization before applying a
shared setting or restarting work. For the known pi retry change, the staged
restore helper is dry-run by default:

```sh
python3 scripts/restore-pi-retry-settings.py
python3 scripts/restore-pi-retry-settings.py --apply
python3 scripts/restore-pi-retry-settings.py --rollback
```

The helper reads only `retry.maxRetries` and `retry.maxAgentDelayMs` from the
live file and the `settings.json.bak-orch-retry-20260930` baseline. It prints a
diff of those two keys, preserves all other settings, and keeps a private
pre-apply snapshot for rollback. `--apply` and `--rollback` are separate
authorized live actions; tests use temporary files.

## Prepare the location

For repository changes, allocate a local Git worktree lease with the checked
helper:

```sh
python3 scripts/lease-worktree.py acquire --repo <expected-repository> \
  --lease-holder <run-task-id> --expected-base <full-commit-id>
```

The helper creates a detached linked worktree with `git worktree add`, writes a
lease marker, then checks the canonical path, linked-worktree registration,
repository identity, and base commit. It does not use Treehouse. Include its
complete JSON output as the job's
`repository_worktree` record, set `writes_repository: true`, and set `cwd` to
that record's `path`. Every other job must explicitly set
`writes_repository: false`; manifests that omit writer intent are rejected.
Supply `--expected-base` whenever the assignment pins a base; otherwise the
helper records the worktree's current `HEAD`.

The managed launcher repeats the lease, repository, linked-worktree, and base
checks before creating a pane for a repository writer. If allocation reports that
a created worktree may remain, inspect that path before retrying; do not launch
from an unverified path. Older Treehouse lease IDs are still verified through
`treehouse status --json`; do not allocate new ones.
Lease ownership persists through worker exit and human review.

Inspect active leases without changing them:

```sh
python3 scripts/lease-worktree.py list
python3 scripts/lease-worktree.py status --lease-id <lease-id>
```

The output includes the holder, canonical path, marker creation time, current
branch and `HEAD`, whether the worktree is clean, and whether `HEAD` is an
ancestor of the repository's local `main` branch. `merged_into_main` is `null`
when that branch is unavailable. `status` also returns the saved release record
after a lease has been released.

Release a lease by its exact ID and record the responsible person or process and
reason:

```sh
python3 scripts/lease-worktree.py release --lease-id <lease-id> \
  --who <person-or-process> --why "<reason>"
```

Release removes the linked worktree only when it is clean and merged into
`main` and has no detected active use. It checks visible same-user process
working directories (including subdirectories), live numeric or `pid:<PID>`
holders, and unsettled managed jobs registered in checkpoints below
`~/.local/share/orchestrator/runs` by lease ID, worktree path, or holder task/run
identity. `list` and `status` expose the detected reason as `active_use`.
Processes hidden by OS permissions cannot be inspected. It refuses in-use,
dirty, or unmerged worktrees unless `--force` is supplied.
Forced release removes the worktree and may discard uncommitted files; use it
only after deciding that worktree can be abandoned. The helper writes a pending
audit record to `~/.local/share/orchestrator/worktrees/lease-history.json` before
removing the worktree and its marker. If that write fails, both remain intact.
It marks the record released after removal; a retry completes a pending release
with the original actor, reason, and force policy. A completed release returns
the original record unchanged on subsequent calls. Pending history alone does
not report the lease as released.

For research or other work with no repository writes, create an ordinary output
folder and supply any read-only source paths. A Git repository is unnecessary.
If scope expands to repository writes, isolate them before proceeding.

A plain `git worktree add` without a lease record cannot be a managed
repository-writer location; acquire a lease instead. `list`, `status`, and
`release` handle only local Git leases, whose IDs are `git-worktree-` followed by
32 lowercase hexadecimal digits. An older Treehouse lease ID is accepted only
when an existing writer record is verified.
Preserve work rather than silently share the primary checkout. A read-only
reviewer may inspect a pinned candidate without another worktree, with output
elsewhere and any checkout-changing commands separately isolated.

## Provider admission

Ordinary managed and native dispatch reserve provider capacity through the same
locked admission store. Use the [dispatch entrypoint](route-decisions.md), which
binds the lease to the validated decision and worker identity before creating a
pane. The admission CLI remains an inspection and reconciliation tool:

```sh
python3 scripts/herdr-admission.py status --provider codex
```

An `acquire` result alone is not launch authorization. Keep a lease through an
active or ambiguously started worker's lifetime. Release only after terminal
state or verified absence; a parked coordinator does not release workers.

An ad-hoc launcher must also verify that the submitted prompt landed by checking
the runtime's active-turn status line in the owned pane. A generic occurrence of
“working” in echoed prompt text or other pane prose is not proof of a live turn;
leave the attempt unresolved and inspect the pane before retrying when the
status line is absent.

## Opt-in local Pi route

The local Qwen route is an explicit ordinary host route outside the model
menu. It requires a throwaway repository worktree, active user service
`llama-server.service`, at least 2048 MiB free GPU memory, one shared
`llama-local` admission lease, an allowlisted `task_class`, an explicit safe
`local_lane_scope`, and an independent output validator. The direct launcher
and managed jobs use the same task-class and scope validator. Do not start Pi
directly with `herdr agent start --approve`; the direct launcher must validate
the request before starting the worker. Check the service and GPU before a
direct start:

```sh
python3 scripts/local-lane.py preflight
```

The `start` command writes a pending-effect marker atomically with acquiring
the shared one-slot `llama-local` lease. It releases the lease with
reconciliation evidence when the start command was never issued or when the
worker reaches a verified terminal state. An unsuccessful or missing start
response, including an interrupted wait, keeps the lease and its pending
effect. Inspect the exact agent and pane/process before retrying; release the
retained lease only after reconciliation proves no worker started.
`python3 scripts/herdr-admission.py status --provider
llama-local` shows the retained lease and pending effect. After inspection
proves the worker did not start, release that exact lease and record the
observation:

```sh
python3 scripts/herdr-admission.py release --lease-id <lease-id> \
  --reconciliation-evidence "<pane/process observation>"
```

The admission CLI refuses to release a lease with a pending effect unless
reconciliation evidence is supplied. In the owned worktree, create and move a
pane. Compile the coordinator decision with a bounded task class, four false
scope declarations, and a brief file. Preview is read-only; retain its
`route_decision` object as `decision.json` and pass it to start with identical
name, task class, scope, and prompt:

```sh
herdr pane split --current --direction right --cwd <worktree> --no-focus
herdr pane move <returned-pane-id> --new-workspace --label "pi · <task-name>" --no-focus
python3 scripts/local-lane.py preview --name <unique-name> \
  --task-class summary \
  --local-lane-scope-json '{"network_access":false,"credential_access":false,"credentials_in_environment":false,"destructive_actions":false}' \
  --prompt-file <brief-file>
# Save the returned route_decision object to <task-output-dir>/decision.json.
python3 scripts/local-lane.py start --pane <moved-pane-id> --name <unique-name> \
  --task-class summary \
  --local-lane-scope-json '{"network_access":false,"credential_access":false,"credentials_in_environment":false,"destructive_actions":false}' \
  --prompt-file <brief-file> \
  --telemetry-file <task-output-dir>/telemetry.json \
  --route-decision <task-output-dir>/decision.json
```

The launcher validates the coordinator decision against the fixed policy tuple,
class, scope, and task digest; reruns service/GPU preflight; and requires the
exact provider/model in Pi's offline catalog. Missing or changed decisions and
incomplete discovery create no telemetry, lease, pane reset, or worker. It then
creates a task telemetry file using the managed route's schema, acquires
admission with the pending-effect marker, replaces the pane shell with an
`env -i` shell, starts Pi, submits the brief through the verified submit
helper, and waits for the worker to finish before releasing admission. The
telemetry records route, model, effort, harness, start/end times, continuation
count and reasons, quota signals, a coordinator-grade slot that remains pending,
and independent-validation status, plus the native backend, coordinator decision,
decision digest, and shared lease identity. Each launch effect checks that the
lease still exists and the provider has no backoff. The actual coordinator grade is stored in
coordinator-owned `coordinator-grades.json` in the run directory. It records the
start time before issuing the Herdr start command and
the end time only after the worker reaches `done`. The telemetry path must be
new; the launcher refuses to overwrite an existing record.
Its environment is limited to `HOME`, `PATH`, `TERM`, `LANG`, Herdr's pane
integration variables, and Pi's agent/session directory variables when set; it
does not pass API keys or tokens. Herdr `agent start` starts its canonical
executable in the existing pane shell and passes arguments after `--` to that
executable; it does not use the launcher's environment as the worker
environment. See Herdr's [agent automation](https://herdr.dev/docs/agent-automation/)
and [CLI reference](https://herdr.dev/docs/cli-reference/). The launcher
verifies the owned pane and visible active-turn status, waits for the worker to
reach `done`, then releases admission. Run the declared independent validator
against its output directory after the launcher returns. A pre-start failure
releases admission; an ambiguous start or later unverified state retains the
lease and emits an unresolved effect for reconciliation. This route does not
enter the jail. Pi uses its normal
`PI_CODING_AGENT_DIR` (default `~/.pi/agent`), preserving configured MCP
servers and extensions. The local server pins `reasoning_effort=medium`; Pi's
local model metadata does not advertise an effort list, so this route omits
Pi's `--thinking` argument and relies on the server pin. Pi documents MCP
server configuration in
[MCP Servers](https://pi.dev/docs/latest/mcp), extension loading in
[Extensions](https://pi.dev/docs/latest/extensions), and configuration
locations in [Configuration](https://pi.dev/docs/latest/configuration). Do not
disable these resources for the local route.

The managed equivalent is an ordinary job with `local_lane: true`, the exact
Pi/`llama-local`/Qwen/medium tuple, a repository worktree, named acceptance
tests, an allowlisted `task_class` (`triage`, `summary`, `contract_artifact`,
`bounded_code_edit`, `inventory`, or `local_file_analysis`), and
`independent_validator.argv` containing `{output_dir}`. Refuse missing or
unsupported classes before launch. The class scope is trivial, self-contained,
validator-checkable work on supplied local inputs; do not use the route for
networked, credentialed, destructive, or review-verdict tasks. Do not place
credentials or secrets in the task prompt or inspect them in the process
environment. Each request declares `local_lane_scope` with
`network_access`, `credential_access`, `credentials_in_environment`, and
`destructive_actions` all false; the helper refuses any omitted or enabled
scope. The configured MCP and extension resources remain available and must
stay within the declared class. Its preflight, single-slot admission, telemetry,
and finish-time validation use the same policy as direct launches; see
[managed jobs](managed-jobs.md).

When a direct worker reports HTTP 429 or a rate-limit response, record its
Retry-After or reset metadata before another start, then release the completed
attempt's admission lease:

```sh
python3 /path/to/orchestrator/scripts/herdr-admission.py rate-limit \
  --provider codex --model gpt-6-luna --retry-after 30
```

Use `--reset-at` when the provider supplies reset metadata. If neither is
available, the policy's bounded 60-second default applies. A new acquisition
for that provider/model remains denied until the recorded time expires. The
CLI reads provider caps from the adjacent `launch-policy.json`; set an explicit
`provider` in a managed job override when its model ID does not identify the
provider. For a direct/unmanaged worker, also persist a continuation record in
the task directory so the existing coordinator watcher can surface the due
reset:

```sh
python3 /path/to/orchestrator/scripts/herdr-admission.py rate-limit \
  --provider codex --model gpt-6-luna --retry-after 30 \
  --continuation-record "$RUN_DIR/tasks/$TASK_ID/quota-continuation.json" \
  --task-id "$TASK_ID" --pane-id "$PANE_ID" --attempt-id "$ATTEMPT_ID"
```

Keep `durable_watch.py` armed for `tasks/$TASK_ID`. When its reconcile event
reports `worker-continuation-due`, the coordinator verifies the task, pane,
attempt, current worker identity, and unused continuation budget, records the
continuation in `STATE.md`, and queues the original brief on that exact pane.
The watcher records and notifies the due event; it does not start or prompt a
worker. See [quota recovery](quota-recovery.md) for the full sequence.

## Herdr launch

For ordinary workers, use the shared [native dispatch entrypoint](route-decisions.md)
with a coordinator-prepared manifest, policy, host contract and run directory.
It verifies the exact model and effort, reserves shared admission, and records
workspace/pane/name before prompting. A managed preflight refusal remains a hold
on the native path. Do not manually create a worker from `model-route.py` argv.

The Herdr split/move/start operations below describe transport internals, not an
alternate launch procedure. Keep native arguments as structured argv and retain
the installed CLI's argument boundary.

For ad-hoc prompts, use the submit-and-verify operation in
`scripts/herdr_jobs/prompt.py`. It checks the owned worker before writing,
submits once through `herdr agent prompt` or `pane send-text` followed by Enter,
and requires an active-turn `Working` observation. A trust or authentication
dialog before or after submission stops the operation without dialog input.
The managed launcher uses the same operation for its non-Codex prompt step.
Managed job manifests can select the pane route per job with
`"prompt_transport": "pane_text"`; this sends the prompt with `pane send-text`
and then presses Enter. The default `"agent_prompt"` route uses
`herdr agent prompt`. Both routes run through the same submit-and-verify helper,
and a failed or unverified submission is never replayed through the other route.

For intentional raw Codex pane input, follow the observed text-to-Enter delay
and inspect-before-resend guidance in
[Herdr agent control](../../herdr/AGENT-CONTROL.md#submission-and-waits).
Do not assume the helper implements that workaround.

For a managed Codex job, start a fresh Codex session and pass the prompt as one
native argument. When the prompt contains a line break, the launcher writes its
exact UTF-8 text to a run-adjacent prompt file and passes a one-line instruction
to read that file; this avoids Herdr's unsafe multiline argument encoding. Scope
project trust by letting the launcher persist exact-cwd trust in
`$CODEX_HOME/config.toml` immediately before this start (see
[managed jobs](managed-jobs.md)); the former `-c projects.*.trust_level`
override did not suppress the dialog and is not passed. Pass a resolved model
only when one was requested:

```python
argv = [
    "herdr", "agent", "start", name, "--kind", "codex", "--pane", pane,
    "--timeout", "5000", "--", "-C", cwd,
]
if resolved_model is not None:
    argv += ["-m", resolved_model]
argv.append(prompt)  # The launcher substitutes a file pointer for multiline text.
```

For managed jobs with an explicit model pin, the launch argument carries a
verification probe. The helper uses the current session's rollout to verify the
exact model before a separate task submission. See [managed jobs](managed-jobs.md).

Construct the prompt-bearing launch above as an argv array; do not shell-escape or flatten the prompt. Do not follow this launch with
`herdr agent prompt`, `pane send-text`, or text keystrokes. Herdr may time out
while waiting for an argv-started Codex session to become idle. Treat that
timeout as an ambiguous start until `herdr agent get` confirms the owned
pane/name/kind and `herdr pane read <pane-id> --source visible --lines 200`
shows `Working`.
Only then mark the prompt submitted and begin normal observation. A blocked
state, a trust/resume dialog, or output that does not prove `Working` is a
launch failure or unresolved effect; do not answer the dialog or replay the
prompt. Other harnesses use the guarded transport's verified `agent start`
then `agent prompt` sequence.

A worker started outside the managed launcher (a hand-run `claude`/`codex`, a
scheduled lane script, a jail) gets no automatic pre-trust, so a new run or
worktree directory shows the trust screen. Before such a start, pre-trust the
exact directory with `python3 scripts/herdr-jobs.py trust-cwd RUN_OR_WORKTREE_DIR`
(`--runtime codex|claude` narrows it). If a managed launch still shows the
screen, it stops for inspection; it does not auto-accept the folder.

Recovery for a blocked Codex launch:

1. Inspect the owned pane and path with `herdr agent get <name>` and
   `herdr pane read <pane-id> --source recent-unwrapped --lines 120`.
2. Never choose **Use session directory**. If Codex shows a resume/session
   picker, leave the existing session untouched. If it shows a trust dialog,
   have the coordinator verify the exact assigned path before a human resolves
   it interactively; the launcher does not press Enter or choose a trust option.
3. Reconcile whether the managed prompt started or produced output. Do not
   launch a duplicate while that attempt may still be working. Before an
   authorized retry, confirm the old Codex process is gone, the pane is at a
   shell prompt, and no result from the prior attempt needs collection. A
   pending/blocked managed run is never replayed automatically; retry from a
   fresh Codex session and a new run directory.

The runtime id `claude-code` maps to Herdr kind `claude` in managed routing.
Managed execution requires `claude` in the live host contract's
`supported_kinds`, added only after the named helper-owned Claude worker check
in [host integration](host-integration.md) verifies kind, pane, name, idle
startup, native `--model`/`--effort` arguments, and prompt observation. Until
that live binding is verified, the managed refusal stands. Verify
model/effort authority via complete exact discovery or the verified
`claude_exact_catalog` host attestation; aliases alone never suffice. Managed
start pre-trusts only the canonical cwd as described in
[managed jobs](managed-jobs.md). Check startup
readiness before submission. A prompt timeout or stalled response can occur
after delivery; read agent state/output before any resend.

For a direct jailed job, use the [Pi jail pane command](jail-routing.md#direct-jail-launches)
from an authorized host Herdr session. If explicitly using Codex, the
pane-command prefix is `codex-jail-agent --harness codex exec --skip-git-repo-check`.
A bare host agent would lose the jail boundary. Observe the adapter's actual
foreground process, exit, and result; do not assume a native agent API owns
a wrapper-launched process. This branch is unavailable from inside the jail.

When an assignment explicitly authorizes edits to a normally protected jail
path, do not send it through managed Herdr Jobs or weaken `editable_paths`.
The coordinator must choose the separately authorized native Codex route
before launch; this bounded runner does not accept Pi. Complete this setup
checklist first:

1. Confirm the task's explicit authorization covers the protected paths and
   identify the task and attempt IDs. Keep the authorization with the task
   record; this route does not grant additional authority.
2. Verify the assigned repository worktree lease and exact worktree path with
   `lease-worktree.py status --lease-id LEASE_ID`; if no lease exists, acquire
   one using the [repository location procedure](#prepare-the-location). Keep
   the lease through review and closeout.
3. In the authorized Herdr host session, open or identify the dedicated
   workspace and pane for this attempt, and confirm the pane's working
   directory is the leased worktree.
4. Confirm that the Codex environment used by `jail-agent` trusts this exact
   worktree path. The managed host trust helper does not configure trust inside
   the jail. If Codex presents a trust or session dialog, stop and have the
   coordinator verify the path and resolve the setup before launching the task;
   do not accept an unverified path or replay a possibly started prompt.
5. Prepare the task prompt as UTF-8 text. For a multiline prompt, place the
   complete prompt in a run-adjacent file, named in `task_file` so the runner
   stages it into the jail's `/work`, and pass the documented one-line
   file-pointer instruction as the final task argument. The runner refuses a
   `task_file` whose resolved path the final argument does not mention.
   Confirm the pointer resolves to that exact file before launch.

Then prepare a request JSON containing
`schema_version`, unique `job_id` and `attempt_id`, the assigned worktree
`cwd`, the attempt-specific `exit_path`, and an argv array beginning with
`codex-jail-agent --harness codex exec --skip-git-repo-check` (the runner also
accepts the legacy `jail-agent` and `omp-train` spellings for saved requests). Optionally add `task_file` (the prompt
file; copied into the scratch root and any occurrence of its path in the final
argument is rewritten to `/work/<name>`) and `scratch_root` (default
`jail-scratch-<attempt_id>` beside `exit_path`; must be outside
`/var/lib/pii-jail`). Invoke the bounded runner:

```sh
python3 scripts/native-jail-runner.py --request REQUEST.json
```

The runner accepts only that jail command family. It resolves the launcher to
`codex-jail-agent` on PATH (the fish functions are not executables; nothing else
needs to be on PATH), stages the task file in `<scratch_root>/work`, and runs
`codex-jail-agent --scratch <scratch_root> ...`. The fish `jail-agent --scratch`
path keeps the ProtonVPN and credential guards, skips the bundle rebuild, and
never touches the live `/var/lib/pii-jail/work`; the jail sees only
`<scratch_root>/work` as `/work`, not the leased worktree (the cwd is host-side
only; jail mounts are unchanged). It executes without a shell in the declared
cwd and writes an attempt-bound exit record even when launch fails: a missing
launcher, refused scratch root or
[launch-gate](admission-gates.md) refusal records exit code 127 and then re-raises. A
relative `scratch_root` resolves against the request cwd. The coordinator observes the foreground process and verifies the exit
record, worker result, and requested checks; a zero exit alone is not task
acceptance. This helper does not grant edit, commit, or deployment authority.
Keep the jail-agent boundary and all task-specific authorization in force.

Before spending a jail attempt, validate its staged inputs with the
[jailed-task brief preflight](../templates/jail-task-brief.md) and its documented
`check-brief --jail --bundle-root` command; it accepts the same entry forms as the
managed launch check (bundle-relative, or absolute under `/ctx/` or `/work/`).

When explicitly using Claude Code rather than Pi, use the authorized jailed
Claude route (`codex-jail-agent --claude -p "…"`) and preserve the exact model
and effort request:

- Put this in every brief: run sub-agents and shells in the foreground only
  (parallel Agent calls in one message are fine), and write the report and
  result JSON before the final message. Headless Claude ends when its turn
  ends; before the jail policy set `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` it
  also killed background tasks at 600 s. That lost two deep-research runs on
  2026-09-30.
- The first session starts the container; later concurrent sessions use
  `--join`. Launch a join only after the primary pane prints `detached jail
  started` and its `claude -p Task: …` process exists. A too-early join
  exits with "no jail container to join".
- Supervise by process and output, not by Herdr state: `-p` panes show
  `idle` throughout. Wait on the worker process itself, e.g.
  `while pgrep -f '^claude -p Task: <task-id>' >/dev/null; do sleep 60; done`.
  Anchor the pattern (`^claude -p`) so it cannot match the watcher's own
  shell command line; an unanchored `pgrep -f "<brief text>"` inside a
  `bash -c`/`zsh -c` watcher matches itself and never exits. After exit,
  treat a missing report/result as a failure and read the pane output.

Label the coordinator `Orchestrator` where the backend supports naming, using
a unique legal agent name. Preserve existing names owned by others. Names are
presentation; actual IDs and recorded ownership determine control.

## Durable overnight watch

When a coordinator session may end before workers finish, arm one finite
systemd user timer for the run directory. It reconciles the listed task
directories every 30 seconds, records each newly observed `result.json` once
in `flags/events.jsonl`, and stops itself after every listed task has a
`disposition.json`. It survives the shell that armed it; it still requires the
user's systemd manager to remain running. If `NTFY_URL` or
`ORCH_WATCH_NTFY_URL` is set while arming, the URL is saved in a mode-600 file
under `.durable-watch/`; the transient unit receives only the run directory.
The transient service starts Python through `/usr/bin/env -i`, passing only a
fixed system `PATH`, the account `HOME`, `LANG=C.UTF-8`, and `XDG_RUNTIME_DIR`.
This clears the systemd user manager's inherited environment before the watcher
starts. Reconcile reads the URL and token only from their private files (the
config stores the URL hash and file paths, not their values), using the same
private token file as the shared `claude-settings/ntfy/publisher.sh` sender.
The configured `NTFY_TOKEN_FILE` path is retained as given and checked for
symlinks when arming and before each read. Watch configurations created before
this path policy must be disarmed and armed again before notifications resume.
The route must use HTTPS, except that HTTP is accepted for `localhost` and
loopback IP addresses. Do not use plain HTTP for a LAN ntfy server: the bearer
token would be visible to network observers. Authenticated sends never follow
redirects; a 3xx response is reported as a delivery failure while the event is
still recorded. Notifications are best-effort; the event file is the durable
record. `disarm` stops the units and clears the stored watch config and URL so
changed settings can be armed again.

```sh
RUN_DIR=/absolute/path/to/run
python3 -B skills/orchestrator/scripts/durable_watch.py arm "$RUN_DIR" task-1 task-2 --interval-seconds 30
python3 -B skills/orchestrator/scripts/durable_watch.py status "$RUN_DIR"
systemctl --user list-units 'orch-watch*'
python3 -B skills/orchestrator/scripts/durable_watch.py disarm "$RUN_DIR"
```

Pass task directory names relative to the run directory. Repeating `arm` with
the same configuration is safe and reuses the existing timer. `status` reports
the exact timer and each task's result/disposition presence. `disarm` stops the
timer and its active reconcile service, then removes its config; normal
completion disarms the timer automatically but leaves the config until an
explicit `disarm`. After upgrading from a version that did not use the
allowlisted launcher, disarm and re-arm an existing watch so its transient
service is recreated with the isolated command. Set `ORCH_WATCH_NTFY_URL` or
`NTFY_URL` in the environment for `arm` when notification routing differs from
the shared publisher's default. The URL is never passed as a command-line
argument or copied into the transient unit environment.

## CLI launch and observation

```sh
orchestrator launch <runtime> --name <task-name> --json --compact --brief <brief>
orchestrator read <task-id> --wait --json --compact
orchestrator ps --json --compact --active --brief
```

Use `shell` for exact commands, an AI harness for judgment. For independent
fan-out, the current CLI's manifest contract can launch several named tasks;
each retains its own ID. Do not collapse multiple task IDs into one argv value.
Use persistent sessions only when repeated steering requires them; for example,
inspect the installed `codex-app-server --session` and `send` contract. Start a
native goal only when the user requested one; set a hard budget only if requested.

Prefer returned `commands.*.args` and `stop.args` as argv arrays. Use events/watch
for normalized transitions, read for results, and raw logs for bounded diagnosis.
Use the execution harness's yield capability around long waits. Resume a finished
task only when the selected backend records support and provider metadata.

## Observe, stop, and clean up

In Herdr, use exact-identity `agent get`, `agent read --source recent-unwrapped`,
and `agent wait`. Its state is a lifecycle observation; inspect task artifacts
for completion. If terminal output is incomplete, use the worker's durable result
instead of repeatedly requesting longer scrollback.

Stop stale or cancelled work only by its recorded owned identity: a Herdr worker
pane/process or the CLI's exact task stop command. Confirm disposition before
reusing a location. All-workspace interruption requires an explicit user request;
the skill's ordinary cleanup never sweeps unrelated work.

Release a worktree only after preserving its outputs, settling review/feedback,
and proving its code is safely retained or integrated under the task's authority.
Dirty or unlanded changes remain held. The lease helper refuses to release an
in-use, dirty, or unmerged worktree; `--force` overrides all three checks and can
discard uncommitted files, so never use it to bypass missing evidence. An older
Treehouse lease is outside the helper: `treehouse return` can terminate lingering
processes and reset files, so check it against the recorded lease identity and
never repeat it blindly. Pane closure alone is not worktree release. Inspect an
ambiguous outcome before any retry.

## Missing CLI runtime registration

Inspect current CLI config discovery and the named harness's own help. A custom
process adapter uses `agents.<id>` with `adapter: "process"`, `command`, prompt
transport (`argv-last`, `argv-first`, or `stdin`), output contract, and any verified
model flag/timeout. Preserve unrelated settings and built-in identity rules.
Keep credentials in the harness's existing supported mechanism, not the brief.
After registration, doctor must show the requested id available before launch.
If registration is outside the active profile or fails, record the missing id.

## Tool cards

| Tool class | Inputs → observations | Effects, validation, and recovery |
|---|---|---|
| Discovery | Relevant help/runtime/model/limit query → current schema and capabilities. | Read-only; use bounded command timeout, retry one transient failure, retain unknowns. |
| Worktree allocation | Repository/base/task holder → path, actual base, lease ID. | Creates/fetches/reserves filesystem state. Verify identity; reconcile allocations after ambiguous failure before retrying. |
| Worker launch/prompt | Exact harness/model, cwd, name, brief/argv → identity and observed startup/submission. | Starts execution within the brief's authority. Observe startup within the backend timeout; inspect before retrying a possibly delivered action. |
| Wait/read | Owned identity and timeout/cursor → event/state/result or timeout. | Observation only. Use waits/yields; reconcile unknown or replacement identities. Keep foreground blocking intervals bounded. |
| Stop/release | Owned identity and recorded lease, explicit reason → observed stop/retention outcome. | Terminates processes and may reset a worktree. Validate scope and retained code first; never assume idempotency after identity changes. |

Live help/JSON schema owns exact machine fields. Record the tool/version used
with validation evidence when installing or testing a route. The skill owns
selection, authority, and observation requirements rather than a cached manual.
