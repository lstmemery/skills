---
name: code-review
description: Review branches, PRs, fixed commits, or working changes against repository standards and the originating spec.
---

# Code review

Report findings and leave implementation to a separate requested change. Report Standards and Spec separately. Preserve every finding. For integration preflight both axes must be complete.

## Capture the requested scope

If the assignment names a finished capture, use it and do not capture again. `python3 <skill-dir>/scripts/capture.py verify --capture <dir>` checks it and prints its coverage and gaps; `diff.patch` and `commits.txt` are in its folder; `read --capture <dir> [--side before] --path <file>` on the same script prints a captured file. Do not print `manifest.json`, which can be megabytes on one line. Then read [CAPTURE.md](CAPTURE.md) only if a command fails or there are gaps.

Otherwise use [CAPTURE.md](CAPTURE.md) and `scripts/capture.py` to capture the branch, exact base-to-HEAD range, or working changes outside the repository. Both axes use the same verified capture and its saved inventories. For a particular non-root commit, use a detached checkout at that commit and its parent as the exact base. For a merge, establish which parent the user wants. Clarify ambiguous scope.

Include authority files with `--authority`. Use the spec identified by the user. Otherwise follow commit issue references via `docs/agents/issue-tracker.md`, then search `docs/`, `specs/` and `.scratch/`. If tracker setup is missing, mention `/setup-matt-pocock-skills` and continue discovery. Ask for an unresolved spec. Skip Spec only when the user confirms there is none. Find repository standards such as `CONTRIBUTING.md`.

A bad ref blocks capture. If a secret rule refuses capture, follow CAPTURE.md and recapture after an authorized correction. Report a valid empty scope, offering WIP if there are local changes. Record missing inputs or unsupported content and return available findings as partial.

## Review

Use one reviewer for both axes, inline or as a single worker. Complete Standards and Spec in turn with their captured authorities and the shared capture ID, and report them separately. Use separate reviewers only when the user asks. If the user confirms no spec, perform Standards only.

- **Standards** uses [STANDARDS.md](STANDARDS.md), even when no repository standards exist. Identify the changed location, rule and concrete consequence. Label a smell without a consequence SUGGESTION. For Python apply the installed Python review skill and use tool results for rules the tools cover.
- **Spec** quotes the requirement and identifies the changed location and consequence for missing, partial, incorrect or unrequested behavior.

Use stable finding IDs, with confidence and evidence as [STANDARDS.md](STANDARDS.md) describes. Record executable checks as reproducers and evidence-only findings with their unresolved assumption. Keep each full axis result. If it exceeds about 400 words, save it under the active output root and return the path plus a summary of at most 200 words. Recover missing results or report the blocker.

## Report

Present the complete Standards and Spec findings under separate headings. When the assignment asks for `review-evidence.json` or an integration preflight, use the exact `review.md` grammar in the [review evidence contract](../orchestrator/references/review.md#machine-readable-review-evidence), including matching IDs, summaries and the empty-axis form. It is one section of a long file, so print only that: `sed -n '/^### Machine-readable review evidence/,/^## Close or merge/p' <skill-dir>/../orchestrator/references/review.md`. Put blockers, skipped axes, file links and drift notes in the accompanying result. Preserve historical records. Surface material disagreements and any failed required check in the summary. Verify the evidence for each material rejection against the captured requirement or reproducer.

Return the capture ID. Run capture `check` before describing a checkout as reviewed. If it drifted, report findings for the captured version and require a new capture and review for the current version.
