---
name: code-review
description: Review branches, PRs, fixed commits, or working changes against repository standards and the originating spec.
---

# Code Review
Report two independent axes: **Standards** checks documented conventions and a
smell baseline; **Spec** checks the originating requirements. Review reports
findings; it does not apply them. Completion means every applicable axis has
reported its full findings or none. Record skipped axes and blockers in the
review result/report. Integration preflight requires both axes and accepts only
the `review.md` format specified in §4.

## 1. Fix the review scope

Choose the mode matching the request. Ask if the target is absent or ambiguous
(for example, “since main” might mean a branch or working changes).

Use [CAPTURE.md](CAPTURE.md) and `scripts/capture.py` for the selected branch,
exact-base-to-HEAD, or WIP mode. Save the capture outside the repo. A capture
refuses payloads that match secret rules (see CAPTURE.md): remove the value or
replace it with a fake, then recapture. Both axes receive the same capture ID
and read surrounding source from its saved inventories.

Find the authorities below before final capture so their versions can be included
with `--authority`. Missing/unsupported content remains visible: review what is
available with partial findings; full-scope review stays incomplete until gaps
are covered or scope is explicitly changed.

A bad ref blocks capture. Report nothing to review only for a valid empty
selected scope; when a committed capture is empty but the worktree has changes,
offer WIP mode.

## 2. Find the authorities

Find the originating spec in this order:

1. Commit issue references, fetched using `docs/agents/issue-tracker.md`.
2. A path supplied by the user.
3. Matching files under `docs/`, `specs/`, or `.scratch/`.
4. Ask where the spec is. Only when the user says there is none, skip Spec and
   state that in the report. An unanswered question is not a skipped axis.

If the tracker instructions are missing, tell the user to run
`/setup-matt-pocock-skills`; continue independent source discovery.
Find repository standards such as `CODING_STANDARDS.md` and `CONTRIBUTING.md`.
Standards always applies, including when no such documents exist.

## 3. Run the axes

With a spec, run **two parallel sub-agents with separate review contexts**.
Give each the same verified capture and its relevant captured authority files,
with bounded briefs rather than the other axis's findings. Without a spec,
after the explicit missing-spec procedure, perform Standards inline.

- **Standards:** the reviewer reads [STANDARDS.md](STANDARDS.md) and the repository
  standards (pass the reference path, or its full content when the path is not
  accessible). Each confirmed finding line names the changed location, violated
  standard, and concrete behavioral or maintenance consequence. Label a baseline
  smell with no concrete consequence **SUGGESTION**, not a defect.
  When the change is Python and skill `python-expert-best-practices-code-review`
  is installed, this axis also applies its rules; where a rule restates a
  tooling check, the tooling result decides and the rule is not re-reported.
- **Spec:** give only the review inputs and spec for this brief: “Report missing
  or partial requirements, unrequested behavior, and requirements implemented
  incorrectly. On each finding line, quote its spec support, identify the changed
  location, and state the concrete behavioral consequence.”

For each finding on either axis, put its confidence (`high`, `medium`, or
`low`) and evidence under the same stable ID in a new `review-evidence.json`
sidecar with `schema_version: 2`: a runnable `reproducer` for an executable
failure or focused check, otherwise `evidence` plus `unresolved_assumption`.
The orchestrator skill's `references/review.md` owns this field contract,
including the optional `axis_reviewers` attribution and the managed-review-job
rules; read it for the exact envelope, or before amending any field, and keep
this paragraph aligned with it.

Retain each axis's complete finding list. Return it whole when it fits in about
400 words; otherwise save it under the active profile's output root and return
its path beside a summary of at most 200 words. Request a missing result or
report its blocker; worker lifecycle state does not substitute for findings.

## 4. Present

Use separate `## Standards` and `## Spec` headings, with each axis's findings
verbatim or lightly cleaned; never merge or rerank the axes. An optional single
`#` title may precede them; add no other headings or prose.
For reviews used by integration preflight, every nonblank line in either
axis section must use one of these exact forms:

- `- [S1] <finding>` for a finding, with its stable ID also used in
  `review-evidence.json`;
- `No findings.` for an empty axis;
- `Summary: findings=<count>; worst=<description|none>.` as the final line,
  with the count matching the findings. Use `worst=none` only for an empty axis.

```markdown
## Standards
- [S1] **MAJOR · CONFIRMED** — Missing validation for captured payloads.
Summary: findings=1; worst=Missing payload verification.

## Spec
No findings.
Summary: findings=0; worst=none.
```

Skipped or blocked axes, findings-file links, coverage gaps, and drift notes
belong in the review result/report, outside a gate-conformant `review.md`.
Summary limits never discard findings. Do not produce the older prose format,
and never edit or recreate historical review records.

Before claiming the current checkout has been reviewed, run capture `check`.
If source or authorities drifted, finish findings for the captured version and
require a fresh review for the current version. Include the capture ID in the
result.
