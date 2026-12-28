# Orchestrator Preferences

## User Preferences

Current explicit user instructions take precedence.

- Run up to 4 workers at once; use concurrency 4 unless quota, a shared resource,
  or the user says otherwise (Matt 2026-10-27).
- Delegate substantive execution and review; keep coordination, task state, and
  user communication small. Prefer fast coordinators, with no exact model pinned, except Codex coordinators and drains (next rule).
- Honor explicit model/effort requests. Change defaults only through an accepted
  policy update backed by a task-class comparison or Matt's decision. For ordinary
  workers, pick the fitting entry from the short model menu; Sol 6.2 is the default
  because Matt has spare capacity (Matt 2026-12-28). Prefer the Claude entries when
  Codex runs low. [Model routing](references/model-routing.md) owns mechanics.
  OpenCode Go is retired (cancelled 2026-12-06); never route to it. The
  [retired lane record](references/pi-go-lane.md) only documents saved requests.
- Follow the executable [admission gates](references/admission-gates.md) for Astra approval, frontier effort caps, Codex quota, and dated exceptions.
- "Work to exhaustion" means stop at 10% left in either Codex window, not 0: at the gate the coordinator also stops its own turns (no new rounds or polling), lets running workers finish, records state and wraps up. Run Codex coordinators and overnight drains on `gpt-6.2-sol` at `xhigh`, never the interactive host-Astra default, which stays for hand-started sessions (Matt 2026-12-06, 2026-12-12). Verify the effective model and effort before launch with the host's coordinator identity resolver (the local orchestration authority names it); worker admission is separate.
- Pi is the default harness for host workers on Claude and Codex models (Matt
  2026-12-28). The menu names `pi` with provider `claude` or `codex`. A request
  that names the Claude Code or Codex CLI keeps the menu's model and effort on
  that CLI. The ordinary-worker menu does not select jailed models.
- "Luna agents" or "luna workers" means Pi with Codex `gpt-6-luna` at max effort,
  which is the menu's `luna` entry. Pin the complete tuple (`runtime: pi`,
  `provider: codex`) when Matt asks by name. Never translate this request into
  another model.
- OMP (oh-my-pi) retired on 2026-12-07. Hold a new explicit `omp` request and
  report it; never send it to another harness. Saved OMP jobs keep their
  recorded identity. `pi` is a separate harness, never an alias for `omp`, and
  ordinary Pi stays available.
- Deep research and shopping both use jailed Pi with `gpt-6.3-astra` at xhigh
  (shopping since 2026-12-28). Shopping launches directly, not as a managed
  job. Preserve explicit pins; never substitute. Read
  [jail routing](references/jail-routing.md) before either route.
- Give absolute paths for every file/folder in reports, task cards, and decision
  docs; never relative or `~`-elided paths (Matt 2026-10-24).
- Use a new Herdr pane and workspace for each worker, preserve user focus, and
  relabel on cleanup.
- Use isolated worktrees even for small repository fixes, allocated with
  `scripts/lease-worktree.py`. An explicitly approved existing checkout may use
  `repository_checkout` as described in [managed jobs](references/managed-jobs.md).
  Other work uses ordinary task output folders.
- Coordinators may commit and push reviewed work to a repository's existing remote
  (Matt 2026-12-21). Workers commit locally and do not push. Opening PRs, merging
  and force-pushes need Matt's decision.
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
