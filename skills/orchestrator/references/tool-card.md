# Managed Herdr job tool card

Read [managed-jobs.md](managed-jobs.md) for the full contract. Preview each
request before any live call; a preview validates routing and prompts offline.

## Complete explicit tuple

An override pins the entire route. Include all five fields when specifying a
tuple; the instruction must reflect actual authorization.

```json
{
  "override": {
    "runtime": "codex",
    "model": "gpt-6-luna",
    "provider": "codex",
    "effort": "medium",
    "instruction": "Use the user-authorized Codex route to implement this task."
  }
}
```

Put that override on a normal job in a manifest, then validate it with:

```sh
python3 scripts/herdr-jobs.py run --manifest request.json \
  --policy launch-policy.json --run-dir RUN_DIR --preview
```

## Choose a model

Omit `model_choice` for the default, or name the menu entry that fits the job:

```json
{"model_choice": "opus"}
```

`python3 scripts/model-route.py` prints the menu. Add the field to a normal job and
run the same `run --preview` command above. See
[model routing](model-routing.md#choose-from-the-menu).

## Add and validate

- `run` starts an initial batch. `add` appends exactly one new job to an existing
  run; use the same `request_id`, pinned policy, and run concurrency, with a
  unique `job_id`. Keep the same run directory.
- Worker result commands take positional paths: `worker-records.py
  validate-result PATH --task-id ID --revision REVISION` validates a result;
  `worker-records.py check-closeout RUN_DIR` checks run closeout. `validate-result`
  also accepts `--repository-changes` when validating a repository candidate.
- `status` is observation-only. `status --summary` prints `job`, `pane`, `state`,
  `disposition`, and `lease`; `--wait-seconds 0` reports local state only.
