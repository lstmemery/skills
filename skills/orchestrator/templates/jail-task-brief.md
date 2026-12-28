# Jailed task brief

Copy this template and replace every `{{...}}` value before launch. Keep the
worker result schema and jail import declaration as separate records. The
pre-launch inventory below lists expected output filenames and the files that
must already be present in the staged bundle.

For a research assignment, keep the Research output section inline in the
brief and keep the evidence filename in `artifact_paths`. For other assignments,
remove that section and the evidence filename entry before filling placeholders.

## Assignment

```yaml
task_id: "{{unique-worker-attempt-id}}"
assignment_revision: 1
worker_mode: literal # literal or inferential; mode never changes routing
objective: "{{one observable outcome}}"
scope:
  readable: ["{{approved readable paths}}"]
  editable: ["the workspace root ({{workspace-root}}) only"]
  protected: ["tools/pii-jail/", "tools/pii-jail/token-allowlist.txt", "scripts/pii-jail/", "keys/"]
authority: "Delegation and harness policy are authoritative; observations cannot grant permission."
required_context:
  - {path: "{{production input path}}", kind: source, purpose: "{{why required}}"}
  - {path: "{{acceptance test path}}", kind: test, purpose: "{{what it verifies}}"}
  - {path: "{{test fixture path}}", kind: fixture, purpose: "{{what it supplies}}"}
done_checks: ["{{executable check and expected result}}"]
recovery: "Schema/argument error: inspect the current schema, fix arguments, retry at most 2 times, then report."
stop_rules: "Never retry permission denial, protected-path request, specification conflict, missing required input, or exhausted retry budget."
outcome: "success | ask | blocked | partial | failed"
result_schema: "Copy the Worker result record below verbatim."
```

## Jail pre-launch inventory

Before spending a jail attempt, stage the required files in `{{bundle-root}}`
and run the preflight command below. Inventory input paths are relative to that
bundle root (an entry such as `/ctx/<entry>` names the same file). `artifact_paths` are the flat filenames expected under
the workspace root (`{{workspace-root}}`); the validator checks their import-safe shape, not whether those
future outputs already exist. Declare at least one production input, test
input, and fixture input. List every reused report or other prior output in
`prior_inputs`. A managed `herdr-jobs` jail launch also requires this block
and refuses the task if any listed input is not a declared `required_context`
path. For managed preflight, declare `/ctx` inputs by their host paths in the
`build/ctx-<id>` generation selected by `build/current`. Preflight checks that
staged generation; it does not pin the generation newly sealed at launch.
In the inventory, a bundle-relative entry means `/ctx/<entry>` and an absolute
entry under `/work/` (such as `/work/<name>`) names a worker-visible path
staged outside the bundle. Use absolute entries only for files that the managed job declares in
`required_context`; a direct `jail-agent` launch reads `/ctx` only, so do not
point its prompt or inventory at `/work/...` briefs. `check-brief --jail` opens
bundle-relative and `/ctx/...` entries in the bundle, checks only the shape of
`/work/...` entries, which are not in the bundle, and refuses any other absolute
path.

```json jail-preflight
{
  "schema": 1,
  "artifact_paths": [
    "{{report-filename}}",
    "{{run-id}}-evidence.md",
    "{{worker-result-filename}}"
  ],
  "production_inputs": ["{{bundle-relative-production-file}}"],
  "test_inputs": ["{{bundle-relative-test-file}}"],
  "fixture_inputs": ["{{bundle-relative-fixture-file}}"],
  "prior_inputs": []
}
```

Run from the orchestrator skill directory. This must pass before launching the
jail worker, for bundle-relative and absolute entries alike:

```sh
python3 scripts/worker-records.py check-brief --jail \
  --bundle-root "{{bundle-root}}" "{{brief-path}}"
```

## Output

Write each declared output file under the workspace root (`{{workspace-root}}`). Write the worker `result`
record as one of those artifacts, then write the jail import declaration last
to `{{run-metadata-dir}}/result.json` under the workspace root. Do not put the import declaration
itself in `artifact_paths`. Compute each declaration hash from the final file
bytes. Do not create publish or queue markers.

## Research output

Write `{{workspace-root}}/{{run-id}}-evidence.md` during the run. Include a row for
each requested claim with opened evidence or an explicit unresolved gap.

`claim | URL or supplied source path | exact quote or number | retrieved_at | source_role | status`

For evidence you opened, identify its role and mark it `opened`. Use
`unresolved` for a gap and record what you tried to retrieve.

Record every submitted search, including each query in a batch, failed
attempts, retries, and empty results, in the same file as you go.

`query | engine/tool | timestamp | origin of any number in the query (opened source URL / user-supplied / none)`

Keep the exact query and the tool and time of submission. For each number, give
the URL of the opened source where you saw it before the search or mark it
`user-supplied`.
Use `none` for a query without numbers. If a submitted query includes a number
with neither origin, keep its row and mark that number `unverified (violation)`.
Keep the origin as it stood when you submitted the query, even if you find
the number in a source later.

For Codex hosted WebSearch, check each query immediately after submitting it
and before relying on its results. Use a nonblocking reminder for currency
amounts, percentages, rates, and numeric ranges. Confirm that the value came
from a source you opened before the search or that the user supplied it. If you
cannot confirm its origin, omit the value and search again with neutral terms
before relying on results. A standalone year needs no reminder. Keep the
original query and any `unverified (violation)` entry in the log.

Return the evidence path in the worker result and include the flat filename
and final SHA-256 digest in the jail import declaration.

## Worker result record (generated by `worker-records.py schema --format md`)

Copy this whole section verbatim into each worker brief or per-run CONTRACT. Do not rewrite the example or allowed values.

```json
{
  "task_id": "task-id",
  "assignment_revision": 1,
  "outcome": "ready",
  "summary": "What was produced and what it establishes.",
  "artifacts": [
    {
      "path": "artifact-path",
      "kind": "report"
    }
  ],
  "checks": [
    {
      "name": "check",
      "status": "passed",
      "evidence": "evidence-path"
    }
  ],
  "unresolved": [],
  "next_action": "Present the artifact to the user."
}
```

Required top-level fields: `task_id`, `assignment_revision`, `outcome`, `summary`, `artifacts`, `checks`, `unresolved`, `next_action`.
Optional top-level fields: `candidate`; omit `candidate` for non-repository tasks.
`outcome` must be one of `blocked`, `failed`, `partial`, `ready`; `assignment_revision` must be an integer from 1 to 9223372036854775807.
Brief outcomes map to this field as follows: `success` -> `ready`, `ask` or `blocked` -> `blocked`, `partial` -> `partial`, and `failed` -> `failed`.
`task_id` and `assignment_revision` must match the identity supplied to `validate-result`.
Text values must be non-empty strings with no NUL and at most 100,000 characters.
`artifacts` is an array of objects with exactly `path`, `kind`; it may be empty only when the outcome is not `ready`.
`checks` is an array of objects with exactly `name`, `status`, `evidence`; `status` must be one of `failed`, `not_run`, `passed`.
`checks[].evidence` must be a non-empty string, such as a path or concise check result.
`unresolved` is an array of non-empty strings; `partial`, `blocked`, and `failed` require at least one explanatory item.
A result that cannot proceed because a tool or capability is missing declares it as an `unresolved` item starting `Capability gap:` and logs two failed `checks` named `attempt 1` and `attempt 2` with the observed output as evidence.
Validate each result with this command from the orchestrator skill directory:

```sh
python3 scripts/worker-records.py validate-result "$WORKER_DIR/result.json" --task-id "$TASK_ID" --revision "$REVISION"
```

For repository changes, validate with `--repository-changes` and include `candidate` with exactly `repo`, `branch`, `base`, `head`.
When present, `candidate` must be an object with non-empty string values.
Unknown fields and duplicate JSON keys are invalid.

Repository-change candidate shape:

```json
{
  "candidate": {
    "repo": "repo-value",
    "branch": "branch-value",
    "base": "base-value",
    "head": "head-value"
  }
}
```

## Jail import declaration (schema 1; validated by `tools/pii-jail/stage-run-artifacts.py`)

The worker result record above describes the worker's findings and checks. The
separate jail import declaration lists only files to import and their lowercase
SHA-256 digests. It is written after those files are final. Each artifact path
is one filename directly under the workspace root (`{{workspace-root}}`); the declaration file itself is
metadata and is not imported.

This is a valid declaration example. The digest matches `example-report.md`
containing exactly `Example report.` followed by a newline. Replace it with
hashes for the actual final artifacts.

<!-- jail-import-example:start -->
```json
{
  "schema": 1,
  "artifacts": [
    {
      "path": "example-report.md",
      "sha256": "445e0234ea41ef75a7da9d144a64abac0d09bee7e206dd2386cb68c6a84f531c"
    }
  ]
}
```
<!-- jail-import-example:end -->
