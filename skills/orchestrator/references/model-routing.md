# Cost-conscious model routing

Read before selecting an ordinary worker's level, fallback, or escalation.
The [admission gates](admission-gates.md) enforce launch approval, effort ceilings,
the Codex quota floor, and dated exceptions across managed and native dispatch.
[model-ladder.csv](../model-ladder.csv) is the executable tuple authority, copied
from the user's `~/Documents/model-ladder.csv`, synchronized on 2026-11-12
for the approved Terra update. The [launch policy](../launch-policy.json)
references that packaged file. Level 1 is the compatibility default when a
manifest omits a level, not the coordinator's required starting choice. Future
CSV changes are reviewable repository changes; synchronize the Documents copy
when an approved ladder change is applied, and do not maintain a second tuple
table in prose or edit runtime defaults.
The source and packaged copies drifted before 2026-10-25. The
`test_packaged_ladder_matches_documents_copy_when_present` regression test
compares them when `/home/deadhand/Documents/model-ladder.csv` is available,
and reports a unified diff on drift; it skips when that optional local copy is
absent (such as in CI).
On 2026-12-28 Matt moved the Claude tuples to Sonnet 5.6 and Opus 5.6 and the level-8
fallback to `gpt-6.3-astra`, without a local comparison. Since then every tuple runs in Pi: provider `codex` maps to Pi's
`openai-codex` and `claude` to `claude-bridge`, which runs Claude Code through the
Agent SDK. Both keep their shared billing pool, quota floor and Astra approval. A
`runtime` pin of `codex` or `claude` selects that CLI with the same model and effort.
OpenCode Go is outside the primary/fallback CSV and has no active route. The
subscription was cancelled on 2026-12-06 and its
[opt-in Pi lane](pi-go-lane.md) was retired on 2026-12-07.

## Choose the best-fit starting level

Choose the level best suited to the assignment up front; do not require a
level-1 attempt first. Deterministic tool operations need no agent. Luna covers
cheap, bounded work; Terra low through high covers the middle; Sol high/xhigh
covers complex implementation and diagnosis. Level 8 remains the existing
ceiling. These are routing hypotheses to validate against acceptance checks,
not guarantees inferred from model names or a composite benchmark.

For Matt's network/router floor and hard host diagnosis or review default,
apply the local authority named in [SKILL.md](../SKILL.md#authority). Opus 5.6
at high effort maps to Herdr level 8. Its exact Astra fallback requires the
evidence and approval below. When both routes are unavailable, a permitted
`gpt-6.2-sol` xhigh deviation is a new level-7 assignment with its own
admission checks and routing rationale. Consider Opus xhigh only for a
specific unresolved check and only if the harness supports an authorized
route for it. The ordinary ladder stops at level 8.

Set `model_level` and record a per-task `routing_assessment` with task class,
difficulty source/summary, and sufficiency reason for an unpinned starting
choice above level 1. Initial selection needs no invented failure evidence;
its escalation count is zero. See [route decisions](route-decisions.md).
Trial level 2 for sign-sensitive derivations and technical-paper audits, and
require an independent recomputation before relying on the result.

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

For an unpinned worker, choose and set `model_level` to an integer 1–8;
omission selects level 1 unless an older policy explicitly sets an ordinary
runtime. An instruction-only override preserves that instruction and still
uses the ladder.
The helper pins the CSV hash, requested tuple, native aliases, and effective
choice. Preview a direct route without launching or writing state:

```sh
python3 scripts/model-route.py --level 6
python3 scripts/model-route.py --level 4 --fallback-reason rate_limit \
  --evidence 'Primary Codex reported its usage-limit banner; reset recorded in run state'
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

Escalate at most one level per demonstrated failure, with at most two upward
steps per assignment before rescoping with the coordinator. Record the previous
level, failure/check evidence, next level, and expected improvement. Reuse the
existing investigation, artifacts, and worktree. Reconcile the old worker's
terminal state before retrying. For implementation work, raise a level only
after a concrete reasoning failure. Inspect the full patch, run
`git diff --check`, and run every acceptance test at every level. A failing
check or a harder task label alone is not a reasoning failure. Do not launch
expensive parallel probes merely to guess which model might work; split only
independently useful work that fits the budget.
Explicit user requests can select any level immediately and remain fixed.

The user's approximate 2× cost increase per level is an ordering heuristic.
Do not derive dollar prices, token budgets, or quota sizes from it. Codex and Claude are the
subscription pools. Preserve observed remaining capacity in each pool.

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
| Codex CLI + gpt-6-luna low | Literal mode, short context packet, exact fields, one or two named checks | Retain low only after exact-ID, schema-recovery, and forbidden-edit cases pass; raise on ambiguity or cross-file effects. |
| Codex CLI + gpt-6-luna medium | Same authority boundary with a bounded tool loop | Keep for cheap bounded tasks whose external checks pass. |
| Codex CLI + gpt-6.1-terra low/medium/high | Scoped implementation or investigation with explicit acceptance checks | Compare against replaced Luna and Sol routes on acceptance, retries, elapsed time, and observed quota use; choose the best-fit effort up front. |
| Codex CLI + gpt-6.2-sol high/xhigh | Multi-file implementation with explicit protected paths and acceptance tests | Use high as baseline; reserve xhigh for difficult diagnosis or targeted review after a cheaper pass exposes real uncertainty. |
| Claude Code + Sonnet 5.6 | Complete subagent prompt, allowlist, max-turn bound, and acceptance checks | Start medium/high for routine implementation or exploration; promote to Opus for unresolved ambiguity or long-horizon synthesis. |
| Claude Code + Opus 5.6 worker | Hard diagnosis or independent review with deterministic oracle | Start high; test xhigh only when a specific unresolved check justifies the added effort. |
| Jailed Codex + gpt-6.3-astra xhigh | Required-context manifest with exact quotes, source roles, and an external evaluator | Xhigh is suitable for deep evidence chains; use a cheaper extractor before synthesis when that reduces cost without weakening evidence. |
| omp / oh-my-pi (retired on this installation; saved jobs only) | Validate installed task-agent metadata, effort mapping, structured output, and isolation policy | Use cheap roles for literal slices and slower roles for inference only after the configured ceiling and retry behavior are verified. |

Worker mode stays explicit in every brief and never selects a ladder level.
Use ambiguity, cross-file impact, and conflicting evidence to select the
initial level. Subsequent escalation requires the demonstrated failure evidence
described above; confidence or extra tokens alone are not promotion evidence.

Use `gpt-6.2-sol` for Codex levels 6 and 7 at high and xhigh effort, respectively.

## Fallback and quota evidence

Use only the CSV's fallback at the selected level when the primary is concretely
unavailable, rate limited, or exhausted. The managed job must include its explicit
`model_level` and `model_fallback` with exactly `reason` (`unavailable`,
`rate_limit`, or `exhausted`) and nonempty `evidence`. The coordinator is
responsible for the evidence's truth. Unknown quota, slowness, poor output,
missing supervision, or a generic timeout does not authorize fallback.
Fallback is a deliberate new assignment attempt; the helper does not switch
harnesses or replay an ambiguous launch automatically. It rejects fallback
alongside explicit tuple pins; obtain a new user instruction to change a pin.

Inspect available read-only limits/reset snapshots and record source/time.
Unknown usage remains unknown. A capacity admission wait is not exhaustion.
Honor Retry-After and reset times; use the existing bounded 60-second default
when a concrete rate-limit signal lacks metadata. A fallback uses its own pool's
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
quota. Quota stalls never raise the ladder level: wait for reset/backoff or use
only the evidenced same-level fallback.

## Evidence and task telemetry

Investigatory claims cite their source and label unknowns. Before saying
something is absent, check both the host and jail namespaces; if either cannot
be checked, report the absence as unknown. Apply this gate to worker briefs as
well as coordinator summaries.

The managed coordinator writes one `telemetry.json` per task attempt. Its
versioned route record has `lane`, `level`, `choice`, `model`, `effort`,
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
A coordinator fallback is a new route with `choice: fallback`. A provider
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

`claude` is the CSV harness alias for runtime `claude-code`, Herdr kind `claude`.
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
rejected while loading the ladder and preparing an explicit request. Preflight
rejects them before host discovery. The transport also rejects them before any
Herdr action, and native argument construction fails closed on such a mapping.
Explicit Codex routes through other custom providers remain blocked until a
provider-specific exact-model discovery adapter is verified.

OpenCode Go is retired from the packaged ladder. Generic Pi discovery and
provider/harness validation remain available for explicit routes and saved
runs; their regression tests use fixture CSVs rather than active ladder rows.
Pi discovery uses its native offline model table, disambiguated by provider.
The helper additionally checks installed SDK model effort metadata composed
with its native, credential-blind `models.json` loader; a model that clamps
the requested effort fails before effects. Changed SDK contracts, provider
extensions, and runtimes lacking the native configured-metadata adapter remain
capability gaps rather than assumed upgrades.

Codex discovery accepts both the older flat model catalog and current
`runtimes[].models` catalog. Claude's installed discovery may be partial and
contain only `opus`/`sonnet` aliases. That does not verify the CSV's exact
Claude versions: hold the affected choice until a complete exact runtime catalog
or the operator-attested exact host catalog is verified. A missing attestation
leaves partial alias discovery refused; an existing attestation must be well
formed and list the requested model/effort. Level 8 host recovery to the
configured `gpt-6.3-astra` fallback requires the existing fallback evidence,
exact model discovery, and explicit user permission for a host Astra worker.
Without that permission, consider the ordinary host Sol route in
[preferences](../PREFERENCES.md) as a new assignment if it fits the user's
constraints and admission rules. Levels 1–7 keep their Codex primaries; an
unavailable Claude fallback is a gap, not permission to invent another route.

## Preserved routes and migration

The ladder applies only to ordinary host agents. Deep research keeps jailed
Codex `gpt-6.3-astra` at xhigh effort and its independent source/claim check and
privacy guard. The jail default must still be confirmed at admission; exact
jail model discovery remains outside the managed adapter. Shopping keeps
the jailed Claude host pane-command route; use [jail routing](jail-routing.md)
for the current effort. The Codex-only managed helper still refuses it. A named non-jail harness requires
an explicit ordinary assignment as documented in preferences. No host access
from inside a jail is introduced. `jail-agent` defaults to the `codex` harness;
saved OMP jobs keep their recorded `omp` harness identity.

Policies without `model_ladder` retain their schema-v1 runtime selection
contract. Existing explicit manifests and saved runs remain pinned; resume
never reselects a level. New runs and additions pin the full CSV hash so later
CSV drift conflicts rather than changing an existing fleet. Shared settings
and credentials require separate reviewable proposals; prefer native arguments
scoped to the selected run. User code inspection and approval boundaries apply
before PR creation, integration, or merge as before.
