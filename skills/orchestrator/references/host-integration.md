# Bind and verify the host

This package has offline verification. Its host binding is intentionally unconfigured. Complete these checks on the authorized host before adopting the managed-job skill branch. The jail cannot perform them.

## Bind the installed contract

Copy [host-contract.example.json](../examples/host-contract.example.json) to the host's chosen configuration location. The example contains no claims about installed response shapes.

1. Run the read-only discovery commands `herdr --help`, `herdr agent --help`, `herdr agent start --help`, `herdr pane --help`, `herdr status --json`, `orchestrator help --json --compact`, and `orchestrator doctor --json --compact`. Capture only the outputs needed for the binding.
2. Hash the exact stdout bytes of `herdr --help`, `herdr agent --help`, and `herdr pane --help` with SHA-256. For `orchestrator help --json --compact`, the helper parses the JSON and replaces the final value of `fullHelp.args` (the path following `--workspace`) with a fixed placeholder before compact serialization and SHA-256 hashing. This removes only the invocation cwd; other help-content changes stop preflight for reverification. Store those four digests. After upgrading this helper, reverify the `orchestrator_help_sha256` binding once using the normalized digest; do not copy the raw-output digest. Future changes stop preflight for reverification.
3. From `herdr status --json`, bind JSON key paths for the server endpoint and its version. Herdr 0.9.3 exposes `server.socket` and `server.version`; verify the values on the authorized host and pin the version. The socket path identifies the endpoint, not a server-process generation UUID. It distinguishes different socket endpoints, but if a server process is replaced while reusing the same socket path, Herdr 0.9.3 provides no value that lets this helper detect that replacement. Detecting same-socket process replacement requires a Herdr feature.
4. From the installed agent command contract and a named, helper-owned worker, bind paths for lifecycle state, pane ID, kind, and name in `herdr agent get` output. Herdr 0.9.3 reports the agent at `result.agent`; candidate fields are `agent_status`, `pane_id`, `agent`, and `name`. The name is optional in `AgentInfo` and may be omitted for auto-detected agents, so verify it on a helper-created named worker. Record only kinds verified as supported by this host. To enable kind `claude`, `herdr agent start --help` must document `--kind`, `--pane`, and the `-- [AGENT_ARG]...` separator. A disposable named Claude verification worker must also be provisioned through the coordinator's authorized host setup process because managed preflight refuses an unbound kind. Record its name, pane, and exact start arguments so the helper can verify the owned identity. This one-time contract check does not authorize unmanaged launches for assigned production work. Observe the worker through `herdr agent get <name>` with the bound kind field exactly `claude`, its bound pane ID matching the recorded pane, and the expected name. Verify idle startup and the native Claude `--model <exact-id>` / `--effort <requested-value>` arguments against the installed Claude Code CLI, then verify a prompt produces the worker's active-turn state. Do not add `claude` to `supported_kinds` based only on runtime discovery or help text. The adapter rejects an unrecognized state or mismatched worker identity.
5. Verify `herdr pane read <pane-id> --source visible --lines 200` returns raw terminal text on stdout and that an owned agent's active turn visibly reports `Working`. Verify the native-argument boundary of `herdr agent start ... -- <AGENT_ARG>...`; the Codex prompt is one argument, alongside `-C`, any resolved `-m` value, and requested `model_reasoning_effort`. Verify the coordinator and worker use the same `CODEX_HOME` (default `~/.codex`) and that the helper persists exact-cwd trust in that home's config.toml before launch, with a backup and atomic replace under its sibling lock. The `-c projects.*.trust_level` override alone failed the 2026-10-21 canary. Check quoted/Unicode paths and a fresh ordinary worker cwd; confirm Working without a trust dialog. A remaining startup trust dialog must produce a settled failed launch and allow `finish` to record a failed/blocked disposition and close the owned workspace without a worker receipt. Verify Claude `--model` and `--effort` and Pi provider, model, and `--thinking` arguments for the exact installed runtimes. The helper checks the owned identity and idle startup state before submitting non-Codex prompts, and it refuses trust or authentication dialogs without sending input. The start command may exit with a readiness timeout while a Codex turn is working.
6. Run the exact command `herdr workspace list` and verify its JSON response has `result.type` equal to `workspace_list`, `result.workspaces` as an array, and each workspace record has a nonempty string `workspace_id`. `workspace_is_open()` relies on this shape when reconciling workspace closure and fails if it differs. Also verify the split and move response paths: `result.pane.pane_id` and `result.move_result.pane.pane_id`. Herdr 0.9.3's `PaneMoveResult` exposes a newly created workspace at `result.move_result.created_workspace.workspace_id`; verify the installed response and confirm `herdr workspace close <workspace-id>` closes only that owned workspace. If the installed API differs, adjust the narrow adapter and its response fixtures before use.
7. For jail jobs, verify the actual launcher/export mechanism. This version supports a stable host directory that mirrors the worker workspace root and preserves job-specific relative paths. Bind `host_root` and `worker_root` only when that property has been demonstrated, and bind the directory the jail's own instructions allow for deliverables (for example `/work/out`, not `/work`), or the worker will decline the job. Ensure the launcher returns after artifacts have been exported. If this host instead allocates dynamic per-container export paths, adapt `check_export` and the output binding before enabling jail work; do not invent a mapping or use publication markers as transport.
8. Verify the managed Pi jail command using the installed `codex-jail-agent` adapter and the actual jail image. Confirm the exact model and effective effort, that `--http-idle-timeout-ms` applies the per-job idle limit, and that `--` forwards one literal prompt, including a leading dash. Check the finite process and its host-side exit record, which must survive agent exit. If enabling an explicit Codex jail policy, verify that route separately. Confirm native model and effort arguments for every ordinary runtime/model combination to be enabled.

For the default managed jail route, after verifying the launcher and the
jail's Pi `gpt-6.3-astra` xhigh tuple, add this top-level sibling to
`jail_export` in `host-contract.json`:

```json
"jail_default": {
  "verified": true,
  "harness": "pi",
  "model": "gpt-6.3-astra",
  "effort": "xhigh"
}
```

Set `verified` only after confirming this tuple and command in the actual
jail. The helper also requires the selected kind in the host's verified
`supported_kinds`. It refuses a missing attestation or any harness, model,
or effort mismatch. An explicit Codex jail policy instead requires an
independently verified `harness: "codex"` attestation for the same model and
effort. The binding attests a single jail route; do not relabel an existing
attestation without reverifying. Offline tests do not attest either route.

For ordinary Claude jobs, the operator may bind an exact catalog independently
of `orchestrator models claude-code`, which can return only partial aliases.
After verifying the exact model and each enabled effort on the installed CLI,
add this top-level sibling and include `claude` in `supported_kinds` only after
the named-worker identity checks above pass:

```json
"claude_exact_catalog": {
  "verified": true,
  "models": [
    {"id": "claude-sonnet-5-6", "efforts": ["medium"]}
  ]
}
```

This minimal addition enables only Sonnet 5.6 at medium effort. Add other exact
IDs and efforts only after verifying those pairs. Each entry has exactly `id`
and a nonempty, unique `efforts` list. IDs must be versioned
`claude-{sonnet,opus,haiku}-N-N` IDs (optionally with further numeric version/date
segments); aliases, duplicate IDs, unknown fields, and efforts outside `low`,
`medium`, `high`, `xhigh` invalidate the whole attestation. When present, this
catalog is authoritative: malformed, unverified, or unlisted entries do not fall
back to runtime discovery. Without it, only the existing complete exact runtime
catalog can pass; a partial alias catalog still fails closed. Runtime availability,
Herdr kind/identity binding, routing authority, and provider admission remain
separate required gates.

Verify the coordinator and worker share Claude's config location and canonical
cwd. Managed starts pre-trust only that cwd as described in
[managed jobs](managed-jobs.md). Check a fresh cwd with quotes/Unicode, backup
permissions and idempotence, idle startup, then exactly one prompt. A remaining
trust/authentication dialog must remain blocked with no input sent. Never use
an offline fixture result as the live canary attestation.

Set `verified: true` only after those facts are established. It is an operator assertion about a verified contract, not a script-generated attestation. No keys or private configuration snapshots belong in this file. A changed socket endpoint, server version, or help digest stops execution rather than silently retargeting an existing run. The endpoint binding cannot identify a process replacement that reuses the same socket path; Herdr must expose a process-generation value before the contract can enforce that stronger guarantee.

## Exercise the integration

Claude support in the adapter does not enable it on an unverified host. Stage
the proposed `supported_kinds` addition separately from the live contract, and
keep that live contract unchanged until the operator verification above passes.
For each enabled exact Claude model, verify the operator-attested exact catalog
above or complete runtime discovery supplies its exact ID and effort metadata;
a partial alias catalog alone still refuses launch. Claude
efforts above `xhigh` are refused even if the catalog advertises them. Before
enabling Haiku, also verify `herdr pane run` exports persist into a later agent
start in the same pane, and that the attempt-specific compaction readback is
raw terminal output. A Haiku start must inherit
`CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000`; setting it only on the Herdr client is
insufficient. No unmanaged production fallback is authorized by this proposal.

Use a small authorized ordinary-agent job, a jail job, and then a mixed batch. Verify the results through the public helper command:

- retained pane IDs match actual moves;
- provider/model/task choices match the request and policy;
- a Codex start carries the prompt in argv, verifies owned identity plus visible `Working` before observation, and sends no separate prompt;
- trust and resume/session dialogs fail closed, with no automated dialog input and no selection of **Use session directory**;
- workers write the expected artifacts and attempt-bound receipts;
- a Claude job verifies idle startup identity before a single prompt, collects a
  receipt-listed `DONE` artifact, and uses Claude admission independently of Codex;
- jail output is collected on the host after the launcher exits;
- a prompt timeout followed by resume does not submit again;
- an exited jail job releases a slot, while missing output remains incomplete;
- `status` does not launch or prompt;
- only owned resources were created, and cleanup remains an explicit operator action.

Record the installed CLI/server versions, exact outputs used for bindings, helper revision, manifest/policy digests, model snapshot/effort where available, and artifact paths. Then run a small trace comparison using the intended weaker coordinator. Promote the skill changes only after critical predicates pass without an observed regression. Offline fake success is not evidence of host integration success.
