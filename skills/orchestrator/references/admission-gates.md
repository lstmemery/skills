# Launch admission gates

`scripts/herdr_jobs/admission.py` applies
`scripts/herdr_jobs/admission_gates.py` before reserving or reacquiring a launch
lease. Managed Engine launches, reducer adapters, native dispatch and
`herdr-admission.py acquire` use this boundary. Capacity and observed provider
backoff remain enforced. A gate refusal returns `decision_needed`; no new lease
or pane effect is created. Resume retries the gates against current observations.

- Host launches require an explicit resolved model; an unknown runtime default is
  refused. Select a model explicitly before launching.
- Host `gpt-6-astra` requires Matt's explicit approval of the exact preview token.
  Prefer `gpt-6.1-sol` when Astra is not approved. Jailed Astra needs no token.
- Astra and Claude Opus require explicit effort at or below `xhigh`, including
  inside the jail. Implicit/`auto` effort cannot establish the ceiling. Luna
  `max` and Sol `max` remain allowed.
- New Codex launches require more than 10% remaining in every reported window.
  The gate runs exactly `quota-axi --provider codex --json --no-credential-refresh`,
  with a 10-second timeout. It requires one Codex provider, `state.stale: false`,
  a nonempty windows array, and finite `percentRemaining` values in [0, 100].
  Errors, stale/unknown state, invalid windows and unreadable output refuse
  launch. Provider aliases share the check; a Codex runtime cannot evade it by
  selecting another provider. Jailed Astra alone is exempt from this quota
  check. Other jail routes retain the floor when they use Codex.

The supported managed jail adapter is preflight-attested as Codex Astra xhigh;
its omitted model resolves to that tuple for these gates. This does not add a
jail model selector or weaken preflight attestation. Running workers continue;
restoring their accounting uses the existing internal `bypass_admission` path.
That path is for restoring active worker leases, never authorizing a new launch.
Every subsequent acquisition for launch rechecks policy even if a lease exists.
A held lease remains held on refusal, so effect reconciliation stays possible.

## Exact-job approval

Run the usual `herdr-jobs.py run --manifest ... --policy ... --run-dir ...
--preview` (or native dispatch preview). The host Astra job includes an
`approval_token`. Because preview is offline, every host job receives a token
conditional on discovery resolving it to `gpt-6-astra`, including jobs requested
by catalog display name. The token approves that Astra identity, not any other
resolved model. Present the proposed job, conditional Astra identity, and reason
to Matt. After his explicit
approval, copy that token into that job's top-level `approval_token` field and
launch with the same request. Do not approve a token on Matt's behalf.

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
