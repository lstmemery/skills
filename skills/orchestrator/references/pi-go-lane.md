# Retired Pi / OpenCode Go lane

The temporary lane was retired on 2026-12-07 after the monthly quota ran out.
The examples below document the saved request format. New opt-ins hold. The CSV
ladder it mentions was retired on 2026-12-28 for the [model menu](model-routing.md).

Matt approved this temporary opt-in lane on 2026-11-12, to use the remaining
OpenCode Go subscription before cancellation. It does not change the primary
CSV ladder, Claude fallbacks, jail routes, or keepalives. Its executable tuples
live only in `launch-policy.json` under `pi_lane.levels`; every route uses Pi
and the shared `opencode-go` billing pool (currently capped at two workers).

Add these fields to an ordinary job in the existing managed manifest:

```json
{
  "pi_lane": true,
  "model_level": 3,
  "task_class": "summary",
  "routing_assessment": {
    "task_class": "summary",
    "difficulty_evidence": {
      "source": "task.md",
      "summary": "Bounded synthesis of supplied technical notes."
    },
    "sufficiency_reason": "The selected temporary Go level fits the task."
  }
}
```

This is a fragment, not a complete manifest. Preview and dispatch through
`herdr-jobs.py` or `native-dispatch.py` with the normal host contract, worktree,
acceptance, supervision, and provider admission requirements. No manual launch
bypass is introduced. Choose the best-fit starting level; subsequent escalation
still requires structured failure evidence and the existing step limits.

An explicit level 1–6 is required; omission, levels 7–8, a local-lane combination,
a jail assignment, conflicting tuple pins, and `model_fallback` are refused.
There is no automatic provider or model substitution. Ordinary jobs without
`pi_lane: true` use the model menu or their explicit pinned route.
Read-only Pi catalog discovery and exact effort checks run before launch.

## Calibration limits

The mapping follows AA Intelligence Index v5.0.1 as retrieved on 2026-11-12:
level 4 is marked `approximate` because Haiku max scores 36 against Terra
medium's 38. Level 5 is marked `trial`: Kimi K3.1 Pro scores 46, but AA does not
specify an effort for that result. Pi high is an approved trial, not a claim
that high achieved 46. Gemini high and Sol high both score 50, with different
coding strengths. Inspect acceptance, retries, elapsed time, and observed Go
usage; API benchmark costs do not measure subscription quota.

Sources: [Haiku](https://artificialanalysis.ai/models/claude-haiku-5-5),
[Kimi](https://artificialanalysis.ai/models/kimi-k3-1-pro),
[Gemini / Sol](https://artificialanalysis.ai/models/comparisons/gemini-4-argon-vs-gpt-6-1-sol-high).

The coordinator decision records `lane: pi_go` and a `lane_sha256`; the model
route retains its calibration status. Changed lane policy invalidates retained
decisions, while initialized runs retain their saved request/policy contract.

## Readiness and retirement

The managed-launcher discovery adapter resolves Pi's `install/current-version`
to the installed release before loading configured native metadata. It rejects
invalid version paths and missing executables without running the launcher.
All approved efforts were verified against the installed metadata. A read-only
`pi auth check --provider opencode-go --json --no-refresh` reported `ready` on
2026-11-12. This establishes credential availability, not successful inference,
remaining quota, or OpenCode's exact served model version.
When neither bundled nor configured metadata lists the exact model, the probe
falls back to Pi's persisted catalog (`models-store.json` in the agent
directory), whose entries come from Pi's remote catalog refresh; it parses the
file read-only, matches provider and id exactly, and fails closed otherwise.

The canonical policy sets `pi_lane.enabled` to false. Saved runs retain their
original provider and need explicit disposition. Use managed reconciliation
to preserve their output and leases until the runtime verifies disposition.
