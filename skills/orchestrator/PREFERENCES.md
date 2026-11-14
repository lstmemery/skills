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
- Ask Matt before any host `gpt-6-astra` worker; default to `gpt-6.1-sol` instead.
  Jailed workers may keep astra (Matt 2026-10-24).
- Cap `gpt-6-astra` and Claude Opus 5.5 at xhigh, inside and outside the jail;
  pass xhigh explicitly if a route defaults higher (Matt 2026-10-12).
- "Luna agents" or "luna workers" means Codex `gpt-6-luna` at max effort.
  A named `omp` means that distinct harness, never `pi`.
- Deep research uses jailed Codex `gpt-6-astra` at xhigh; never substitute.
  Shopping uses jailed Claude with its managed model/effort. Read
  [jail routing](references/jail-routing.md) before either route.
- Give absolute paths for every file/folder in reports, task cards, and decision
  docs; never relative or `~`-elided paths (Matt 2026-10-24).
- Use a new Herdr pane and workspace for each worker, preserve user focus, and
  label it `<harness> · <short task>` immediately; relabel on cleanup.
- Use isolated worktrees even for small repository fixes; prefer standalone
  Treehouse. Other work uses ordinary task output folders.
- Show the complete coding diff, including committed work, and files in a Herdr
  pane beside the worker; use reviewr when compatible.
- Local commits are allowed. Present code for the user's decision before opening
  a PR or applying/merging into the target branch, including local fixes.
  PR approval does not authorize merge.
- Omit AI co-author and attribution trailers from worker briefs, commits, and PR
  bodies, including `Co-Authored-By` and `Generated with/by` lines.
- Run applicable repository checks and code-review Standards/Spec before human
  inspection. Resolve accepted findings; record rejected findings with reasons.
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
