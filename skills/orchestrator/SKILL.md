---
name: orchestrator
description: Coordinate delegated coding, research, and everyday work through managed harnesses, including dispatch, supervision, review handoff, resumption, and cleanup. Use Herdr in place of built-in Agent dispatch unless native subagents are explicitly requested.
---

# Orchestrator

## Authority

Apply the current request and applicable repository instructions. In Matt's
environment, read the local orchestration authority at
`/home/deadhand/agents/docs/agents/orchestrator-authority.md` before routing or
dispatch. Within the request and repository constraints, the local authority
takes precedence over skill preferences and procedures for local routing
defaults and permissions. Use [preferences](PREFERENCES.md) and the Herdr
references for dispatch and admission. Preserve explicit pins and permission
boundaries, and independently verify collected output.

For independent Herdr jobs, read [managed jobs](references/managed-jobs.md) and
use `scripts/herdr-jobs.py`. Before assignment, read [model routing](references/model-routing.md)
and the [worker contract](references/workers.md). Plain prose tasks are supported;
for an opted-in structured brief, use [the template](references/worker-brief.md)
and set `structured_brief: true`.
Preview offline before live control (paths below are relative to this skill):

```sh
python3 scripts/herdr-jobs.py run --manifest REQUEST.json \
  --policy launch-policy.json --run-dir RUN_DIR --preview
```

Retain that run directory. Before first live use or a changed host contract,
read [host integration](references/host-integration.md). Copyable examples:
[tool card](references/tool-card.md). Other execution paths:
[runtime operations](references/runtime.md). Research/shopping:
[jail routing](references/jail-routing.md).

Load only the procedures relevant to the next action:

- Resume, state-dependent implementation, supervision, inspection, or closeout:
  [coordinator lifecycle](references/coordinator.md).
- AFK/night batches: [unattended runs](references/unattended.md).
- Ownership transfer: [successor](references/successor.md) before mutation.
- Usage limits: [quota recovery](references/quota-recovery.md).
- Integration/merge: [review and preflight](references/review.md).
- Model, harness, or image change: [regression canary](references/offline-canary.md).

Return verified outcomes, absolute artifact paths, checks, worker dispositions,
and any blocker or pending user decision. Preserve work with uncertain ownership.
