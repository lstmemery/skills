# Model routing

Read before choosing an ordinary worker's model or changing it after a failure.
The [admission gates](admission-gates.md) enforce launch approval, effort ceilings,
the Codex quota floor, and dated exceptions across managed and native dispatch.

[model-menu.csv](../model-menu.csv) is the executable authority for model, effort,
harness and provider. The [launch policy](../launch-policy.json) names the file and
the default entry. Do not keep a second table in prose. Print the menu with:

```sh
python3 scripts/model-route.py
```

On 2026-12-28 Matt retired the eight-level ladder for this menu, with Sol as the
default. New jobs that carry `model_level`, `model_fallback` or `escalation` are
refused. Runs saved under a ladder policy still load. The last ladder is kept in
[retired-model-ladder.csv](retired-model-ladder.csv) for those runs and for
telemetry history.

Every entry runs in Pi: provider `codex` maps to Pi's `openai-codex` and `claude`
to `claude-bridge`, which runs Claude Code through the Agent SDK. Both keep their
shared billing pool, quota floor and Astra approval. A `runtime` pin of `codex` or
`claude` selects that CLI with the same model and effort. OpenCode Go has no active
route; its [opt-in Pi lane](pi-go-lane.md) is retired.

## Choose from the menu

Read the assignment, then set `model_choice` to the entry whose stated use fits.
Omit it for the default. A choice needs no prior failure and no evidence record.
Add a `routing_assessment` when the reason will not be obvious to a reviewer. See
[route decisions](route-decisions.md). Deterministic tool operations need no agent.

- Spare capacity is a reason to use a stronger model, and not a reason to launch
  more workers.
- Read both pools before a batch (`quota-axi`). When either Codex window is low or
  is being used faster than it refills, choose the Claude entries, except for reviews,
  which follow the next rule. At the quota floor the gate refuses Codex and the coordinator must choose.
- A reviewer is never the author and never `luna`. Changes that can delete data, handle
  secrets, or touch hosts, services, the network, backups, permissions or safety checks
  go to `opus`. Other changes go to the model family that did not write them: `sonnet`
  for Codex work, `sol` for Claude work.
- `astra` still needs Matt's approval token for each host launch. The default and
  unnamed pins never select it.
- For Matt's network/router floor and the hard host diagnosis or review default,
  apply the local authority named in [SKILL.md](../SKILL.md#authority). Both map to
  `opus`. If it is unavailable, use `sol` at xhigh effort and report the deviation.
- Require an independent recomputation before relying on sign-sensitive
  derivations or technical-paper audits, whichever entry produced them.

After a concrete reasoning failure, choose a stronger entry or raise the effort for
the retry, at most twice before rescoping. Record what failed and reuse the existing
investigation, artifacts and worktree. Reconcile the old worker's terminal state
first. A quota stall, a slow worker or a missing file is not a reasoning failure.
Inspect the full patch, run `git diff --check`, and run every acceptance test
whichever model did the work. Do not launch parallel probes to find out which model
works.

An explicit user model, effort, provider, or harness remains pinned by dimension.
Record only the requested dimensions in `override`, together with the user's
instruction. A harness/provider preference is not a model/effort override.
The coordinator decision records the original pins separately from the resolved
tuple. See [route decisions](route-decisions.md) for constraint completion,
per-task evidence, actionable holds and the shared native dispatch entrypoint.
OMP (oh-my-pi) retired on this installation on 2026-12-07: hold a new explicit
`omp` request and report it, never sending it to another harness. Saved `omp`
jobs keep their recorded identity. `pi` is a separate, available harness and
never an alias for `omp`.

A pin narrows the menu. A provider or harness pin takes the first matching entry,
an effort pin replaces that entry's effort, and a complete tuple needs no entry.
`model_choice` may be combined with an effort or CLI pin; a conflicting pin holds.
The helper pins the menu hash, requested tuple, native aliases, and effective
choice. Preview one choice without launching or writing state:

```sh
python3 scripts/model-route.py --choice opus
```

The returned argv contains only model/provider/effort arguments. It is not
launch authorization or capability validation. Ordinary native dispatch must
use `scripts/native-dispatch.py` with the managed manifest and host contract.
It consumes the same coordinator decision, exact discovery and shared provider
lease before creating a pane; do not run preview argv directly. Preserve the existing host
binding, startup verification, isolated worktree, and route-specific isolation;
the explicit local lane uses a host worktree and no jail. Direct local Pi starts
must use `scripts/local-lane.py start`, which applies the same
`task_class`/`local_lane_scope` validator as managed jobs, validates the retained
coordinator decision from `local-lane.py preview`, and requires exact offline
Pi discovery before acquiring a lease or resetting the pane. Do not start the
local model through a raw `herdr agent start --approve` command.
The managed local lane requires an allowlisted `task_class` (`triage`,
`summary`, `contract_artifact`, `bounded_code_edit`, `inventory`, or
`local_file_analysis`) and refuses missing or unsupported classes before
launch. Keep its work trivial, self-contained, validator-checkable, and
limited to supplied local inputs. Exclude networked, credentialed, destructive,
and review-verdict tasks; never include secrets in the prompt or inspect them
in the process environment. Both direct and managed launches replace the pane
shell with an `env -i` allowlist containing `HOME`, `PATH`, `TERM`, `LANG`,
Herdr pane integration values, and Pi agent/session directory values when set;
API keys and tokens are not passed to Pi. Each request declares `local_lane_scope` with
`network_access`, `credential_access`, `credentials_in_environment`, and
`destructive_actions` all false; configured MCP tools and extensions stay
available under the user's settings and must remain within this scope.

## Calibration by model and harness

These are local routing hypotheses for the installed fleet, not capability
claims inferred from a model name. Keep the same brief core, protected paths,
required context, result schema, and external checks while measuring each
configuration. Record model/version, harness/version, effort, prompt and tool
registry, context packet, retries, checks, latency, and cost.

| Worker or orchestrator | Starting contract | Calibration and promotion signal |
|---|---|---|
| Claude Code + Opus 5.6 orchestrator | Complete handoffs, hooks/permission rules, high effort for synthesis | Start high; compare with xhigh on a fixed regression set when a specific synthesis failure warrants it. |
| Codex + gpt-6.2-sol orchestrator | Outcome-first brief, transport-bound IDs, deterministic trace checks | Use high for ordinary orchestration; promote to xhigh only for measured high-risk synthesis or debugging. |
| Pi + gpt-6-luna max | Literal mode, short context packet, exact fields, one or two named checks | Keep for bounded tasks whose external checks pass; move to Sol on ambiguity or cross-file effects. |
| Pi + gpt-6.2-sol high/xhigh | Multi-file implementation with explicit protected paths and acceptance tests | Use high as baseline; reserve xhigh for difficult diagnosis or targeted review. |
| Pi + Sonnet 5.6 | Complete subagent prompt, allowlist, max-turn bound, and acceptance checks | Start medium/high for routine implementation or exploration; promote to Opus for unresolved ambiguity or long-horizon synthesis. |
| Pi + Opus 5.6 worker | Hard diagnosis or review of risky changes with deterministic oracle | Start high; test xhigh only when a specific unresolved check justifies the added effort. |
| Jailed Pi + gpt-6.3-astra xhigh | Required-context manifest with exact quotes, source roles, and an external evaluator | Xhigh is suitable for deep evidence chains; use a cheaper extractor before synthesis when that reduces cost without weakening evidence. |
| omp / oh-my-pi (retired on this installation; saved jobs only) | Validate installed task-agent metadata, effort mapping, structured output, and isolation policy | Use cheap roles for literal slices and slower roles for inference only after the configured ceiling and retry behavior are verified. |

Worker mode stays explicit in every brief and never selects a model. Use ambiguity,
cross-file impact, and conflicting evidence to choose.

## Quota and unavailable models

If the chosen model is unavailable, rate limited or exhausted, choose another menu
entry as a deliberate new assignment attempt, normally one from the other pool. The
helper does not switch models or replay an ambiguous launch automatically. A user's
pin changes only with a new user instruction.

Inspect available read-only limits/reset snapshots and record source/time.
Unknown usage remains unknown. A capacity admission wait is not exhaustion.
Honor Retry-After and reset times; use the existing bounded 60-second default
when a concrete rate-limit signal lacks metadata. The other pool has its own
admission and backoff, and may wait too. For observed pool-wide exhaustion,
record a wildcard backoff (quote `*` to prevent shell expansion):

```sh
python3 scripts/herdr-admission.py rate-limit --provider codex --model '*' \
  --reset-at '<observed reset timestamp>'
```

`codex` and `openai-codex` share the Codex pool; `claude` and `claude-code`
share the Claude pool. The retired `opencode go` and `opencode-go` aliases
continue to share a pool for explicit and saved routes; those routes require
Pi. Admission counts and resets are shared across provider aliases.
Older alias-keyed leases migrate on read; colliding alias backoffs retain the
later reset. Older policies with different caps for aliases use the stricter
cap. Pool exhaustion blocks every model in that pool; model-specific rate limits
continue to block only that model. Never treat switching harnesses as new
quota.

## Evidence and task telemetry

Investigatory claims cite their source and label unknowns. Before saying
something is absent, check both the host and jail namespaces; if either cannot
be checked, report the absence as unknown. Apply this gate to worker briefs as
well as coordinator summaries.

The managed coordinator writes one `telemetry.json` per task attempt. Its
versioned route record has `lane`, `level` (null since the menu), `choice`, `model`, `effort`,
`harness`, and `provider`; the task record also has `started_at`, `ended_at`,
`continuation_count`, `continuation_reasons`, `quota_signals`, a
`coordinator_grade` slot that remains `pending`, and `independent_validation`.
The actual coordinator grade lives in coordinator-owned `coordinator-grades.json`
in the run directory. A non-pending grade in worker-writable telemetry is
treated as tampering and ignored. Workers must not edit telemetry or claim the
coordinator's grade. A quota retry records its signal/reset and continuation
reason, and local-lane completion records the independent validator result.

### Serving model observations

Keep the requested pins and resolved effort in the original launch decision.
A provider
substitution can happen within an attempt. Preserve the same permissions,
destinations and data boundaries. A safeguard refusal is neither a quota
event nor permission to reroute. Record the affected check and continue
independent authorized work.

When the provider or harness identifies the serving model or reports a
fallback, the coordinator records the observed IDs and signal in the run's
`model-observations/<attempt_id>.json`. Use the actual job and attempt IDs.
Keep the underlying evidence with the coordinator. For example:

```json
{"job_id":"review","attempt_id":"0123456789abcdef0123456789abcdef","source":"provider","serving_models":["observed-id"],"fallback_observed":false}
```

Use `provider` or `harness` for the source. Include only observed serving IDs,
or an empty array if only the switch was reported. Set the boolean true only
for an explicit provider fallback signal. A mismatch alone cannot establish
the cause. The launcher selection and a worker's own claim cannot establish
serving identity. Missing observations leave identity unknown. Even a
matching observation can miss a one-turn substitution.

`scripts/route-telemetry.py` reports counts for matching, differing and
unknown serving IDs and counts the two kinds of fallback separately. These
records inform evaluation only. They cannot authorize a launch or a grade.

## Native contracts and capability gaps

`claude` is the menu's harness alias for runtime `claude-code`, Herdr kind `claude`.
Its managed start requires the verified host binding, exact model/effort
discovery or the operator-attested `claude_exact_catalog` in
[host integration](host-integration.md), and the Claude admission pool.
Claude effort is capped at `xhigh`;
Haiku starts additionally require the pane-scoped compaction environment
described in [managed jobs](managed-jobs.md). Offline support does not attest a
live host contract or authorize a manual fallback launch.
`opencode go` maps to native provider `opencode-go`, and every OpenCode Go tuple
must use Pi. Pi passes `--provider opencode-go`; it passes models unchanged with
`--model` and efforts with `--thinking`. Codex/OpenCode Go combinations are
rejected while loading the menu and preparing an explicit request. Preflight
rejects them before host discovery. The transport also rejects them before any
Herdr action, and native argument construction fails closed on such a mapping.
Explicit Codex routes through other custom providers remain blocked until a
provider-specific exact-model discovery adapter is verified.

OpenCode Go is not on the menu. Generic Pi discovery and
provider/harness validation remain available for explicit routes and saved
runs; their regression tests use fixture CSVs.
Pi discovery uses its native offline model table, disambiguated by provider.
The helper additionally checks installed SDK model effort metadata composed
with its native, credential-blind `models.json` loader; a model that clamps
the requested effort fails before effects. Changed SDK contracts, provider
extensions, and runtimes lacking the native configured-metadata adapter remain
capability gaps rather than assumed upgrades.

Codex discovery accepts both the older flat model catalog and current
`runtimes[].models` catalog. Claude's installed discovery may be partial and
contain only `opus`/`sonnet` aliases. That does not verify the menu's exact
Claude versions: hold the affected choice until a complete exact runtime catalog
or the operator-attested exact host catalog is verified. A missing attestation
leaves partial alias discovery refused; an existing attestation must be well
formed and list the requested model/effort.

## Preserved routes and migration

The menu applies only to ordinary host agents. Managed deep research defaults
to jailed Pi with `gpt-6.3-astra` at xhigh, with the same independent
source/claim check and privacy guard. The exact jailed route must be attested
at admission; the helper does not discover an in-jail model catalog. Shopping
uses the [direct Pi jail route](jail-routing.md#direct-jail-launches) with
the same model and effort and is not a managed task kind. Keep the harness
explicit for direct launches and preserve explicit Codex policies and saved
runs. A non-jail route requires an explicit ordinary assignment; a jailed
worker never reaches outward to the host.

Policies without `model_menu` or `model_ladder` retain their schema-v1 runtime selection
contract. Existing explicit manifests and saved runs remain pinned; resume
never reselects a model. New runs and additions pin the full CSV hash so later
CSV drift conflicts rather than changing an existing fleet. Shared settings
and credentials require separate reviewable proposals; prefer native arguments
scoped to the selected run. User code inspection and approval boundaries apply
before PR creation, integration, or merge as before.
