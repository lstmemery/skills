# Orchestrator Preferences

## User Preferences

Current explicit user instructions take precedence.

- Run up to 4 workers at once; use concurrency 4 unless quota, a shared resource,
  or the user says otherwise (Matt 2026-10-27).
- Delegate substantive execution and review; keep coordination, task state, and
  user communication small. Prefer fast coordinators, with no exact model pinned.
- Honor explicit model/effort requests. Change defaults only through an accepted
  policy update backed by a task-class comparison. For ordinary workers, choose
  the suitable starting level of the cost-conscious CSV ladder and escalate on
  demonstrated failure; [model routing](references/model-routing.md) owns mechanics.
  The temporary [Pi / OpenCode Go lane](references/pi-go-lane.md) is opt-in, uses
  its own level-1–6 mapping, and is never an automatic fallback.
- Ask Matt before any host Astra worker (`gpt-6.2-astra` or older); default to `gpt-6.2-sol` instead.
  Jailed workers may keep astra (Matt 2026-10-24).
- Cap Astra (`gpt-6.2-astra` and older), Sol (`gpt-6.2-sol` and older) and Claude Opus 5.5 at xhigh, inside and outside the jail;
  pass xhigh explicitly if a route defaults higher (Matt 2026-10-12).
- "Luna agents" or "luna workers" means Codex `gpt-6-luna` at max effort,
  pinned independently of the integer ladder through a complete explicit Codex
  tuple; Luna max is no longer a ladder primary. Never translate this request
  into Terra medium or a Claude fallback.
  A named `omp` means that distinct harness, never `pi`.
- Deep research uses jailed Codex `gpt-6.2-astra` at xhigh (since 2026-11-21); never substitute.
  Shopping uses jailed Claude with its managed model/effort. Read
  [jail routing](references/jail-routing.md) before either route.
- Give absolute paths for every file/folder in reports, task cards, and decision
  docs; never relative or `~`-elided paths (Matt 2026-10-24).
- Use a new Herdr pane and workspace for each worker, preserve user focus, and
  label it `<harness> · <short task>` immediately; relabel on cleanup.
- Use isolated worktrees even for small repository fixes; prefer standalone
  Treehouse. An explicitly approved existing checkout may use
  `repository_checkout` as described in [managed jobs](references/managed-jobs.md).
  Other work uses ordinary task output folders.
- Local commits are allowed; opening PRs and merging changes need Matt's decision.
- Deliver finished focused/deep research reports through the active delivery
  contract by default after synthesis and validation; honor explicit opt-outs.
  Do not ask again. Claim email delivery only with verified receipt.
- Continue routine authorized follow-ups while Matt is away; queue his decisions.
  When ready, write one decision doc with a quick answer sheet, recommendations,
  exact commands, and one-line reply format; upload using research-delivery's
  PrivateBin step. No secrets/account numbers. Follow
  [unattended decision docs](references/unattended.md#decision-doc).
- Keep a compact ledger and renew coordinators at safe boundaries before context
  gets large; no universal 200k trigger.
- Keep personal policy here and in standalone tool settings; upstream clones are
  not workflow dependencies. Prefer deterministic guarantees and task/repository
  verification; add project-wide modes only when explicitly selected.
- Retry tuning stays run-scoped. Never edit shared Pi/Codex settings for transient
  limits; stage unsupported changes and await authorization before applying or
  retrying. Mechanics: [managed jobs](references/managed-jobs.md).
