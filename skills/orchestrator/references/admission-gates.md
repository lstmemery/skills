# Launch admission gates

`scripts/herdr_jobs/admission.py` applies
`scripts/herdr_jobs/admission_gates.py` to each new worker, once, before its first
launch effect. Capacity and observed provider backoff remain enforced. A refusal
creates no lease or pane effect and releases a lease reserved just before it.
Running workers continue: an attempt that has begun launching finishes, is
continued, nudged or restored without these gates. A rate-limit retry starts a
fresh worker, so its attempt passes them again with the job's own approval.

- Host Astra (any version, `gpt-6-astra`, `gpt-6.2-astra` and `gpt-6.3-astra` included) requires
  Matt's explicit approval of the exact preview token. Any resolved or requested
  name with `astra` as a whole word counts, wherever it appears, so a catalog
  alias or suffix cannot hide the family. A family glued to other letters
  (`astramax`, `claude-opusplus`) is outside the whole-word rule and is not
  matched; digits and punctuation are boundaries (`astra2`, `opus5`). Only an exact version, optionally with
  a `-YYYY-MM-DD` date, can be approved: other names get no token and are
  refused, and a token for one version never admits another. Prefer
  `gpt-6.2-sol` when Astra is not approved. Jailed Astra needs no token.
- Astra, Sol and Claude Opus (`astra`, `sol`, `opus` or `opusplan` as a whole
  word) require explicit effort at or below `xhigh`, including inside the jail;
  pass `xhigh` if a route defaults higher. Implicit/`auto` effort and a
  `max`/`ultra` suffix after the family word are refused; a provider prefix does
  not count. Luna `max` remains allowed. Sol joined the cap on 2026-11-26.
- New Codex launches require more than 10% remaining in every reported window.
  The gate runs exactly `quota-axi --provider codex --json --no-credential-refresh`
  at most once per call, for at most 10 seconds and half of the call's remaining
  budget. It requires one Codex provider, `state.status: "fresh"`,
  `state.stale: false`, no error, a nonempty windows array, and finite
  `percentRemaining` values in [0, 100]. Errors, stale/unknown state, invalid
  windows and unreadable output refuse every Codex launch in that call. A healthy
  reading serves the whole call: if quota falls meanwhile, one call can start
  several short jobs on it, since concurrency bounds how many run at a time, not
  how many start. The first provider limit observed for an attempt discards the
  reading, also when that job's recovery is spent. Provider
  aliases share the check; a Codex runtime cannot evade it by selecting another
  provider. In managed admission jailed Astra alone is exempt, by exact version.
- New host launches need an explicit resolved model; an unresolved default is refused.

## Paths covered

| Path | Gate |
|---|---|
| `run`, `add` (managed and native dispatch) | Approval and effort are checked after discovery and before the job is pinned in run state; a refusal leaves one preflight hold, so the same run directory accepts the corrected manifest |
| First launch effect, on `run`, `add` or `resume` | All gates |
| First launch effect of a bounded rate-limit retry | All gates |
| Later launch effects, `continue`, heartbeat nudge, restored leases | None: the worker is no longer new |
| Reducer adapter | All gates at the first admission |
| `herdr-admission.py acquire` | All gates |
| `herdr-admission.py release`, cleanup and finish | Free a slot only; the next launch is gated |
| `local-lane.py` | Shared admission; the local pool uses no Codex quota |
| `native-jail-runner.py` | Effort cap only; it reads neither host quota nor the exception file |
| `codex-heartbeat.sh` | Its own floor precedes `resume`/`add`, and the helper gates again. It ignores dated exceptions, so it can only be stricter |

A job refused at launch stays pending without a lease and shows
`admission_wait.reason: "policy"`, or `"assignment"` when waiting cannot cure it,
with the reason in `detail`. Like a capacity
wait it is not a task failure: independent jobs proceed, `resume` and `status`
succeed, and the hold clears when a later call finds the job admissible. `run`
and `add` return `decision_needed` only for a job they were asked to launch,
with `refusal: "assignment"` or `"policy"`. A held job can be cancelled through
`finish`; for a held retry that also verifies its previous worker inactive and
closes that workspace. If the provider rejected that worker's start, only Herdr's
structured `agent_not_found` reply shows that no worker remains; any other failed
or unrecognized observation refuses and leaves the workspace open.

`--defer-quota-recovery` callers, the heartbeat included, never launch a fresh
retry. A held retry they find admissible shows `admission_wait.reason: "deferred"`
and blocks neither the run nor other backlog; a plain `resume` launches it.

The heartbeat cannot approve Astra. It skips a backlog route refused as an
assignment until that route or task changes, leaving one hold and one wake, and
the route stays pending in `ORDER` until the coordinator acts. While a run has a
job held by policy, the heartbeat adds no further backlog for that provider. A backlog route must be a
full tuple (`runtime`, `provider`, `model`, `effort`). For a partial one the
heartbeat guesses the provider from `provider`, else `runtime`, else `codex`,
while the helper completes it from the ladder, so it may be skipped while another
provider is held, or added and held although its own provider already is.

`jail-runner.py` accepts only the fixed default command that managed admission
already gated; its tuple is preflight-attested as Codex Astra xhigh. These gates
do not see commands typed into a pane by hand, and they trust saved run state: a
hand-edited `state.json` is outside the threat model.

## Exact-job approval

Run the usual `herdr-jobs.py run --manifest ... --policy ... --run-dir ...
--preview` (or native dispatch preview). The host Astra job includes an
`astra_approval` digest, the approval token, when it names an exact Astra version, by ID or by a display name
that spells the version (`GPT-6.2 Astra`). Preview is offline, so launch compares
the token with the version discovery resolves and refuses a difference. Other
jobs, jailed jobs and unversioned Astra aliases show a null token.
Present the proposed job, exact Astra version and reason to Matt. After his
explicit approval, copy that token into that job's top-level `astra_approval`
field and launch with the same request. Do not approve a token on Matt's behalf.

As in `tools/torrents/safe_delete.py`, the token is a SHA-256 digest of canonical
JSON and is compared in constant time. It binds the request ID, run directory, provider,
effective model/effort and complete prepared job (including task text, paths,
route decision and scope), excluding the token itself. Changing the assignment
requires another preview and approval. It is an exact-plan acknowledgement,
not a credential, signature, or proof of who supplied it. The gates still check
current quota and exceptions. Preview remains offline and creates no lease.

For a direct admission lease, `herdr-admission.py acquire` accepts `--effort`,
`--dry-run`, and `--approve-token`. Dry-run reports a token without writes or
quota calls. Repeat the exact provider, model, effort, lease and run identity
with `--approve-token` after approval. This token belongs to that direct lease;
it is not interchangeable with a managed job token.

## Dated exceptions

The gate reads `admission-overrides.json` in its admission state directory
(default `$HOME/.local/state/orchestrator`, or `ORCHESTRATOR_ADMISSION_DIR`).
`ORCHESTRATOR_ADMISSION_OVERRIDE_FILE` may select another explicit file. An
absent file means baseline policy. No active exception ships with the skill.
After user authorization, an operator can supply this versioned format:

```json
{
  "schema_version": 1,
  "issued_at": "2026-11-07T00:00:00-08:00",
  "expires_at": "2026-11-08T00:00:00-08:00",
  "reason": "Matt approved suspending the floor until the reset",
  "rules": {"suspend_codex_quota_floor": true}
}
```

This historical example is expired. Both dates require a timezone; expiry must
follow issue time. A valid future or expired override has no effect. Invalid or
unreadable files refuse admission, with static errors that do not echo contents.
Only boolean `suspend_codex_quota_floor` and `codex_only` rules are accepted.
`codex_only` holds non-Codex host pools; jailed routes are exempt from that
restriction because they use separate subscriptions. Rules can expire on
different dates by replacing the file at the earlier deadline; a single file
has one validity interval. Neither rule can bypass approval, effort ceilings,
provider capacity, or observed backoff. Do not revive expired prose exceptions.

## Memory migration

The following agents-repository files remain a separate, authorized follow-up;
this skill change does not mutate the live agents checkout:

- `/home/deadhand/agents/memory/astra-needs-permission.md`
- `/home/deadhand/agents/memory/effort-cap-xhigh.md`
- `/home/deadhand/agents/memory/codex-quota-90-gate.md`
- Their corresponding entries in `/home/deadhand/agents/memory/MEMORY.md`.
- The Astra and effort bullets in this skill's [PREFERENCES.md](../PREFERENCES.md),
  already reduced here to one line pointing at this file; check that the
  installed copy carries that line.

Remove those memory files and index entries when this candidate is integrated and
the executable gate is activated. No live settings or jail controls are changed by
this candidate.
