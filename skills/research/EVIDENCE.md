# Research evidence contract

Shared by research, deep research, and shopping. Read before searching for
sources, building evidence records, or checking claims. A single lookup can
keep its evidence with the answer.

## Search before guessing

For estimates, distributions, or typical values (including prices, rates, fees,
percentiles, and ranges), use source-finding queries without candidate values.
Include a candidate value only to check a figure already seen in an opened
source or given by the user. Fixed inputs such as a requested year or model
number can narrow the search when supplied by the user or established by an
opened source. Record the origin of each number in the query.

Typical or percentile claims require a representative source, such as a survey,
official or administrative dataset, or published fee schedule. Treat matching
pages as discovery leads until representative coverage is established.

## Sources and records

Use sources that own the claim: official documents, source code, specifications,
first-party APIs, or original papers. Secondary sources may own independent
analysis or corroborate a claim; search snippets and roundups are discovery
leads until opened and assessed. Label author/vendor measurements as self-reported.

Record:

`claim | URL or supplied source path | exact quote or number | retrieved_at | source_role | status`

Roles: `PRIMARY`, `INDEPENDENT`, `PRIOR-NOTE`, `DISCOVERED, unverified`.
Statuses: `opened`, `prior-note`, `discovered-unverified`, `unresolved`.
Retain units, denominator, version, time boundary, and qualification where they
matter. An unresolved row names the missing evidence and attempted retrieval.

Supplied reports remain `PRIOR-NOTE` evidence until their underlying source is
opened. Reopen prior claims when material to the answer or liable to change.
If reopening fails, preserve the prior-note label and explain its limit.
Discovery-only items belong in gaps, never as retained factual findings.

## Claim check

Before delivery, compare every material claim in the answer, including uncited
prose and the summary, with captured source evidence:

- The passage supports the exact assertion, not a nearby value or stronger claim.
- Numbers, dates, versions, prices, comparisons, and superlatives retain their
  units, denominators, scope, time, attribution, and uncertainty.
- Recommendations are identified as judgments and explain the tradeoff.
- Contradictions retain both sources and a disposition; unresolved conflicts
  stay visible rather than being averaged or silently reconciled.
- Every requested part has support or an explicit could-not-verify statement.
- Compare any required method, population and depth with what actually ran.
  Identify omissions and how they affect the conclusion. Label substitutes
  separately. Keep the original requirement open until met or explicitly changed.

Checking captured evidence is an audit. It does not require fetching the same
complete, sufficiently current passage twice. Fetch again when evidence is
stale for the question, incomplete, ambiguous, contradicted, or missing.
Record pass or the specific gap. Fix, remove, or qualify unsupported wording
before release; an unsupported claim does not pass merely because it has a URL.

## Query log

Record every submitted search as it is made in the run's evidence file,
including each query in a batch, failed attempts, retries, and empty results.
When a single lookup keeps its evidence with the answer, keep its search
rows there. Use these fields.

`query | engine/tool | timestamp | origin of any number in the query (opened source URL / user-supplied / none)`

Keep the exact query, the engine or tool used, and the search timestamp. For
each number, give the URL of the opened source where you saw it before the
search or mark it `user-supplied`. Use `none` for a query without numbers. If
a submitted query contains a number that lacks either origin, keep the row and
mark that number `unverified (violation)`. Preserve the provenance at
submission time, even if a later search finds the number. Return the complete
query log with the evidence rows so the coordinator can inspect the search
history.
