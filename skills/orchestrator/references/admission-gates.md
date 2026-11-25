# Launch admission gates

`scripts/herdr_jobs/admission.py` applies
`scripts/herdr_jobs/admission_gates.py` before reserving or reacquiring a launch
lease. Capacity and observed provider backoff remain enforced. A gate refusal
returns `decision_needed`; no new lease or pane effect is created.

- Host Astra (any version, `gpt-6-astra` and `gpt-6.2-astra` included) requires
  Matt's explicit approval of the exact preview token. Any resolved or requested
  name containing `astra` counts, so a catalog alias cannot hide the family. Only
  an exact version can be approved: an unversioned alias gets no token and is
  refused, and a token for one version never admits another. Prefer `gpt-6.2-sol`
  when Astra is not approved. Jailed Astra needs no token.
- Astra and Claude Opus require explicit effort at or below `xhigh`, including
  inside the jail. Implicit/`auto` effort cannot establish the ceiling. Luna
  `max` and Sol `max` remain allowed.
- New Codex launches require more than 10% remaining in every reported window.
  The gate runs exactly `quota-axi --provider codex --json --no-credential-refresh`,
  with a 10-second timeout. It requires one Codex provider, `state.status: "fresh"`,
  `state.stale: false`, no error, a nonempty windows array, and finite
  `percentRemaining` values in [0, 100]. Errors, stale/unknown state, invalid
  windows and unreadable output refuse launch. Provider aliases share the check;
  a Codex runtime cannot evade it by selecting another provider. Jailed Astra
  alone is exempt from this quota check, by exact version ID. Other jail routes
  retain the floor when they use Codex.
- New host launches need an explicit resolved model; an unresolved default is refused.

## Paths covered

| Path | Gate |
|---|---|
| `run`, `add` (managed and native dispatch) | Approval and effort are checked after discovery and before the job is pinned in run state; a refusal leaves a preflight hold, so the same run directory accepts the corrected manifest |
| Every launch effect, `resume`, requeue and bounded rate-limit retry | All gates rerun on each lease acquisition, including one already held |
| `continue` (same-pane quota recovery) | All gates run before intent is journaled; a refusal sends nothing and keeps the recovery budget |
| Reducer adapter | Admission and `start`/`prompt`/`jail` recheck; a refusal is an admission wait, retried on the next run |
| `herdr-admission.py acquire` | All gates |
| `herdr-admission.py release`, cleanup and finish | Free a slot only; the next launch is gated |
| `local-lane.py` | Shared admission; the local pool uses no Codex quota |
| `native-jail-runner.py` | Effort cap, and the floor for jailed Codex models other than Astra; a profile is refused because it hides both |
| `codex-heartbeat.sh` | Its own floor precedes `resume`/`add` and the capacity nudge; the helper gates again. It ignores dated exceptions, so it can only be stricter |

A refused job does not starve independent jobs: the call finishes one pass over
the run, then reports the refusal. Running workers continue. Restoring their
accounting uses the internal `bypass_admission` path, which never authorizes a
launch. `jail-runner.py` accepts only the fixed default command that managed
admission already gated; its tuple is preflight-attested as Codex Astra xhigh.
These gates do not see commands typed into a pane by hand.

A host Astra worker started before activation has no token, so `continue`
refuses it; recover it manually.

## Exact-job approval

Run the usual `herdr-jobs.py run --manifest ... --policy ... --run-dir ...
--preview` (or native dispatch preview). The host Astra job includes an
`approval_token` when it names an exact Astra version, by ID or by a display name
that spells the version (`GPT-6.2 Astra`). Preview is offline, so launch compares
the token with the version discovery resolves and refuses a difference. Other
jobs, jailed jobs and unversioned Astra aliases show a null token.
Present the proposed job, exact Astra version and reason to Matt. After his
explicit approval, copy that token into that job's top-level `approval_token`
field and launch with the same request. Do not approve a token on Matt's behalf.

As in `tools/torrents/safe_delete.py`, the token is a SHA-256 digest of canonical
JSON and is compared in constant time. It binds the request ID, provider,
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

Remove those files and index entries when this candidate is integrated and the
executable gate is activated. No live settings or jail controls are changed by
this candidate.
