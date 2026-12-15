---
name: research
description: Answer focused questions from documents, APIs, or a few sources; route broad comparisons and high-stakes investigations to deep-research.
---

# Research

Answer the user's focused question from opened sources. Finish when each material
claim matches its evidence, contradictions and missing evidence are explicit,
and the active runtime's output and delivery contract is satisfied.

Load the active runtime's durable user preferences and delivery contract for
this step. When this run produces a finished report, deliver it through that
contract by default after the research coordinator has completed synthesis and
validation. Do not ask again whether to send it. Honor an explicit opt-out in
the current request. Workers return their slice artifacts to the coordinator
and never deliver them. Report only the delivery state observed; say the report
was emailed only after the delivery helper verifies receipt.
For jailed research's independent fact-check requirement before PrivateBin/PDF
delivery, follow the [delivery rule](REFERENCE.md#jailed-research-delivery).

Use the request first, then relevant supplied prior art and sources that own
the claims: official documentation, code, specifications, APIs, or original
papers. Search snippets and model memory are leads. A prior report is a
`[PRIOR-NOTE]`, not fresh verification; reopen material or changeable claims.

## Choose the path

- **Single lookup:** one fact or owner document. Inspect relevant supplied
  context and read [EVIDENCE.md](EVIDENCE.md) before searching. Open the source,
  answer from the supporting passage, cite it, and state material limitations.
  Compare the final wording, units, qualifiers, and date with the passage before
  returning. Keep evidence and any search records with the answer. If the run
  requires an evidence artifact, keep the full evidence and search records there.
- **Focused investigation:** several disputed claims, a few sources, or a short
  causal chain. Follow the investigation below.
- **Broad or high-stakes investigation:** load and follow skill `deep-research`
  before gathering sources. Scope, rather than a fixed source count, decides.

A required saved report may be the same concise answer as a single lookup.
Use the runtime's output root and delivery mechanism. Queue only the finished
report, never plans, drafts, or worker slices. If no delivery mechanism exists,
say so and leave the report available. Confirm only the delivery state
observed.

## Focused investigation

1. **Scope.** Inspect supplied prior art before searching. Record the question,
   audience, recency boundary, relevant definitions, exclusions, and stop rule
   in a compact note. Infer ordinary details; ask only when a missing decision
   would materially change the answer.
2. **Gather.** Read [EVIDENCE.md](EVIDENCE.md) before searching for sources.
   Find and open owner sources. Keep one evidence table with support or an
   explicit gap for each requested part.
3. **Synthesize and check.** Map findings to evidence; resolve contradictions
   or carry both claims into the gap statement. Separate recommendations from
   source claims. Apply the shared claim check to all retained material claims,
   including uncited prose. A captured passage can satisfy the check; fetch
   again when freshness, incomplete capture, or a contradiction requires it.
4. **Deliver.** Use [REFERENCE.md](REFERENCE.md#investigation-report) for the
   report fields. Stop when the scoped parts are supported or unresolved,
   further retrieval repeats existing evidence, and the claim check passes.
   Preserve limitations rather than implying that missing evidence proves a
   negative. Deliver through the active runtime's contract.

For long, independent reading that earns a worker's overhead, or explicit
user-requested delegation, read [REFERENCE.md](REFERENCE.md#worker-contract).
A single-owner fact stays inline or uses at most one worker. If scope grows,
record why the route changed.

## Continuity and recovery

Across turns, preserve scope, selected route, evidence/artifact locations,
decisions, contradictions, gaps, check results, and the next action. Keep these
in the existing run artifact rather than creating a second state system.

For retrieval failure, try one transient retry or an alternate owner source;
record a continuing failure as a gap. Read
[REFERENCE.md](REFERENCE.md#retrieval-and-worker-recovery) when retrieval or a
worker result is incomplete. Missing evidence may narrow the answer; it cannot
justify an unsupported claim.
