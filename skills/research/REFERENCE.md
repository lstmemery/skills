# Focused investigation reference

## Investigation report

Use these fields when several claims or sources need a durable report. Combine
sections when short; a single lookup follows the concise branch in SKILL.md.

- Question, audience, preparation date, scope and recency boundary.
- Cited answer, followed by findings organized around the requested parts.
- Brief method: prior-art reuse, sources opened, and limits of verification.
- Caveats, contradictions, and explicit could-not-verify items.
- Sources annotated with support, role, and retrieval date.

Use a comparison table or recommendation only when the question calls for one.
The answer must stand alone without the working notes. Before delivery, confirm
the shared [evidence contract](EVIDENCE.md), valid filename/date, and the active
runtime's delivery requirements. Deliver only the finished report.

## Jailed research delivery

Before delivering a jailed or third-party report, the coordinator assigns a
worker who did not write it to check every cited claim against its primary
source. The checker corrects the report and rechecks each correction. Keep one
record, `fact-check.md`, beside the corrected report. Identify the evidence for
each claim and record what changed and the result of the recheck.

Give the checker the original user input, the report, the run's query log,
and the source-opening history. Use this instruction in the checker brief:

> First, check every cited claim against its primary source. Correct the report
> and recheck each correction. In `fact-check.md` beside the report, identify
> the evidence for each claim, what changed, and the result of each recheck.
>
> 1. Read the run's query log. Its fields are
>    `query | engine/tool | timestamp | origin of any number in the query (opened source URL / user-supplied / none)`.
>    An `unverified` origin is a violation. A missing query log fails the audit.
> 2. Flag any candidate answer in a query (a dollar figure, percentage, numeric
>    range, or other specific answer) unless it was available before the query ran
>    in user input or an opened source. Verify the provenance against the original
>    input or the source passage and opening time. Flag a claimed source
>    opened after the query, even if it supports the final report's wording.
> 3. For each flagged estimate or typical-value claim, rerun the search without
>    the candidate answer or consult a representative source such as a survey or
>    official dataset. Compare the evidence with the claim and correct or qualify
>    the report if it differs. In `fact-check.md`, record the flagged query, the
>    provenance gap, the neutral query and its results (or the representative
>    source and what it showed), and the outcome. Record a disposition for every
>    other flag, including whether it affected a retained claim and how that claim
>    was independently verified or corrected. Recheck any further corrections.
> 4. Add a `search-smuggling:` line to `fact-check.md` with `pass` for an audit
>    without flags, `flagged-and-resolved` when every flag is resolved, or `fail`
>    for a missing query log or any unresolved audit item.

The coordinator delivers the corrected report once `fact-check.md` is present,
the evidence is complete, every failed claim check is resolved, and the
search-smuggling status is `pass` or `flagged-and-resolved`. For a report the
coordinator researched and checked directly inline, such as a single lookup,
record that basis in the delivery results.

## Worker contract

For a delegated focused investigation, give one bounded question, non-goals,
source context, and a path in the active output root. Include or provide access
to [EVIDENCE.md](EVIDENCE.md); the worker must read it.

Write the worker evidence artifact with support or an explicit unresolved
row for every requested part, contradictions, and retrieval gaps. Record
every submitted search, including failed attempts and retries, in the artifact's
query log using the shared evidence contract. Return the evidence artifact
path and unresolved items. The coordinator reads the artifact and owns scope
changes, synthesis, claim checking, and final delivery. A worker never queues
its slice artifact.

## Retrieval and worker recovery

Use the runtime's filesystem, search, and fetch tools. Search results locate
sources; open/fetch yields source text or an error. Validate the source identity,
retrieval date, and supporting passage. A redirect, paywall, truncated result,
or malformed response does not establish the missing claim. Try one alternate
owner URL or one transient retry, then retain a gap if it remains unavailable.

If a worker's artifact is malformed or incomplete, request one correction.
If it remains incomplete, narrow the answer with the gap visible, or route to
deep-research when the actual question has expanded. No retrieval or artifact
operation authorizes unrelated account writes or external messages.
