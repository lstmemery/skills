# Capture a fixed review version

Use [scripts/capture.py](scripts/capture.py) with Python 3 and Git. It captures
source and authority bytes so both reviewers can use the same version. It does
not run reviews, decide whether a spec exists, or supply a semantic verdict.

```sh
python3 <skill-dir>/scripts/capture.py capture --repo <repo-root> --mode branch --base main --out <outside-repo>/review --authority <spec> --authority <standards>
python3 <skill-dir>/scripts/capture.py capture --repo <repo-root> --mode since --base <commit-or-tag> --out <outside-repo>/review
python3 <skill-dir>/scripts/capture.py capture --repo <repo-root> --mode wip --out <outside-repo>/review
```

`branch` captures merge-base-to-HEAD changes and base-to-HEAD history. `since`
captures the exact selected endpoint through HEAD; it is not just that commit's
own patch. `wip` uses the net `git diff HEAD` and automatically includes every
non-ignored regular untracked file returned by Git. Index identity is recorded
so a staged-state change can invalidate freshness even when the net diff agrees.

`--preview` lists the selected refs, changed/untracked paths, authorities, and
destination without copying bodies or writing files. Capture writes a new
artifact directory; its parent must exist, and it must be outside the repo.
Existing destinations are never overwritten. No fetch, checkout, index update,
commit, external diff, or text-conversion program is run.

## Reading the capture

`manifest.json` records scope, resolved object IDs, exact Git argv, before/after
inventories, changed/untracked paths, hashes, authorities, gaps, and coverage.
Content lives at `blobs/<sha256>`; `diff.patch` and `commits.txt` are ordinary
files. `COMPLETE` identifies a fully written capture. A directory left without
that marker after interruption is incomplete; select a new destination.

```sh
python3 <skill-dir>/scripts/capture.py verify --capture <capture-dir>
python3 <skill-dir>/scripts/capture.py read --capture <capture-dir> --path src/example.py
python3 <skill-dir>/scripts/capture.py read --capture <capture-dir> --side before --path src/example.py
```

`read` returns JSON containing captured UTF-8 source. It can read unchanged
surrounding files as well as changed files. Give both axes the same capture ID;
provide each only its relevant authority references from the manifest. Additional
live-checkout reads do not inherit the capture's version guarantee. If needed
context is absent, report that gap or prepare a new capture with it included.

A Git symlink keeps its captured link text. When that text points directly to an
in-tree regular file with its own captured blob on the same side, the link
entry also records `resolved_target` with the target's `path` and `sha256`.
`read` returns the link text at the symlink path. Use the target path on the
same side to read its captured content. Verification checks the link text and
the independent target digest using the saved capture. Committed sides use Git
blobs. The WIP side uses the captured working state for paths tracked in HEAD or
the index. Absolute paths, traversal outside the tree, links through other
symlinks, missing or uncaptured targets, untracked WIP symlinks, and authority
symlinks remain gaps.

Missing authority files, unresolved symlinks, binary files, submodules,
oversized files, and unreadable content remain explicit gaps when in the changed
scope. Binary bytes may be retained but still need a suitable reviewer.
Reviewers must report gaps in unchanged context they rely on. A directory walk
also finds Git-untracked special files (FIFOs, sockets, devices) that Git's own
untracked-file listing omits; their content is not captured, but their path is
recorded as a visible gap rather than silently dropped.

`coverage: complete` means no known capture gaps for the selected change; it
never means review passed. With gaps, perform useful partial review and label the
findings partial. Full-scope review stays incomplete until gaps are covered or
the scope is explicitly revised. Keep the revised scope and exclusions visible.

## Secrets gate

Before any payload is written, every captured byte — source blobs from both
sides (including unchanged context files), authorities, `diff.patch`,
`commits.txt`, and `manifest.json` — is scanned for secrets. A capture with a
match fails closed with outcome `secret_detected` (exit 6) and nothing is
written to the destination. Findings name the payload, line, and rule; values
are never reported — built-in-rule findings carry only a length and a sha256
prefix (gitleaks reports stay redacted end to end).

Two layers run. When the gitleaks binary is installed it scans the payloads in
redacted directory mode; its own configuration and ignore files are deliberately
not consulted, and one false-positive class is suppressed: hex-shaped matches of
its generic rule (digests, UUIDs, commit SHAs). A built-in rule set always runs
alongside it: private-key PEM blocks, common token prefixes (`ghp_`,
`github_pat_`, `sk-`, `xox…`, `AKIA…`, `glpat-`, `tk_`), and high-entropy
literal-like assignments to names containing password/passwd/secret/token/api-key/access-key.
A candidate followed by an opening parenthesis is treated as a callable
expression whose runtime result is assigned, not as a literal credential value.
Direct high-entropy literal assignments remain blocked. Hex-shaped values and
placeholders are not flagged by the built-in rules. If
gitleaks is missing, the built-in rules still apply and the capture result says
`unavailable` under `secret_scan`. If gitleaks is present but cannot run, times
out, returns an unexpected status, or produces malformed output, capture fails
closed with `secret_detected` and `secrets scanner failed`; no payload is
written. Operators who deliberately accept the reduced coverage can set
`CODE_REVIEW_SECRETS_SCANNER=stdlib-only` to skip gitleaks and use only the
built-in rules. This opt-in is not a fallback after a scanner failure.

A private deployment can block known live values without publishing them: point
the environment variable `CODE_REVIEW_SECRET_FINGERPRINTS` at a file of sha256
prefixes (one per line, 8–64 hex characters, `#` comments). Any payload token of
8+ characters — or the value side of a `KEY=value` or `KEY:value` token — whose
sha256 starts with a listed prefix fails the capture. An unreadable or
malformed denylist file is an explicit input error.

A repository with a reviewed false positive may track `.code-review-secrets-allow`
with one full SHA-256 fingerprint and a tab-separated reason per line. Blank and
`#` comment lines are ignored; malformed entries fail capture. The fingerprint
must match the exact value reported by a built-in rule or the exact byte span
reported by gitleaks. Changing the matched bytes invalidates the exception. The
allowlist does not suppress the private fingerprint denylist. Never add a real
credential; replace it instead.

## Freshness and errors

```sh
python3 <skill-dir>/scripts/capture.py check --capture <capture-dir>
```

`check` verifies stored hashes and compares fresh source observations with the
capture. Drift exits 3 with `fresh_review_required: true`. Finish the old-version
review, but require a fresh review before claiming the new checkout was reviewed.
A committed review with dirty WIP explicitly flags that uncommitted checkout
content lies outside its reviewed version. Scope changes require a new capture;
never edit the existing manifest to turn partial coverage into complete coverage.
Older captures with gap-only symlink entries remain verifiable. The freshness
check may report drift when a new capture can resolve one of those entries.

Exit 0 means capture/preview/read/verification succeeded; exit 2 means invalid
input, an unrecognized or malformed manifest, or a Git failure; exit 3 means
conflict/drift; exit 4 means a well-formed capture whose stored content no longer
matches its recorded digests or completion marker; exit 5 means
unsupported/unavailable input or I/O; exit 6 means the secrets gate refused the
capture. Missing refs, an unborn HEAD,
unmerged WIP, or multiple merge bases are explicit failures. The helper observes
twice and rejects changed inputs; it does not lock developers out of editing, and
cannot prove the absence of an external change-and-revert between observations.

This first version snapshots the full before/after tracked trees for context.
Bounds are 8 MiB per source file, 256 MiB unique source bytes, and 20,000 tree
entries. It favors reliable local evidence over minimal disk use; it claims correctness of
the recorded evidence only, not review speed. Authorities
are explicit local paths; spec discovery and missing-spec handling remain in the
calling skill.

## Commit-path gate

`hooks/pre-commit` runs `scripts/commit_gate.py`, which feeds staged index
content through the same `SecretGate` used for capture (redacted gitleaks, hex
false-positive tuning, `.code-review-secrets-allow`, and the
`CODE_REVIEW_SECRET_FINGERPRINTS` live-fingerprint denylist). It is stricter in
one way: the commit is refused unless gitleaks actually ran, and
`CODE_REVIEW_SECRETS_SCANNER=stdlib-only` is ignored. Exit 1 means a match or
missing coverage; exit 2 means invalid input. The hook is not active until
enabled with `git config core.hooksPath` (or a copied hook) by the repo owner.
`core.hooksPath` is resolved relative to the repository root, and git silently
skips a hooks directory that does not exist, so verify after enabling that a
staged fake token is refused. For a repository that contains this skill at
`skills/code-review`, use `skills/code-review/hooks`; for one that holds this
checkout under `skills/` (such as `~/agents`), use `skills/skills/code-review/hooks`.

The commit gate requires a live-fingerprint denylist. It reads
`CODE_REVIEW_SECRET_FINGERPRINTS` or, when unset, `~/.config/code-review/secret-fingerprints`
(`$XDG_CONFIG_HOME` honoured). A missing or empty file refuses the commit (exit
2). Feed the file with `scripts/build_fingerprint_denylist.py`, which reads
secret values from stdin and stores only 16-character sha256 prefixes at mode 600.

### Feeding the denylist from a keys directory

`scripts/extract_secret_fingerprints.py` extracts the secret values from a
directory of credential files and feeds them to the builder in-process. It
never prints, logs, or raises a value: the report lists, per file, the extracted
count, the skipped line count, and the skipped line numbers, then a total. It
exits 0 even when lines were skipped, 2 when no value was found (or the keys
directory is missing), and 3 when something that should have been scanned was
not: a directory that could not be listed (`[unreadable directory]`), a file that
could not be read (`[unreadable]`) or classified (`[error: ...]`). A warning goes
to stderr and everything else is still processed. Treat exit 3 as a failed run:
fix the permissions and rerun. Symlinks, binary and oversized files are
documented skips and do not change the exit code. A human runs it, dry run first:

```sh
python3 <skill-dir>/scripts/extract_secret_fingerprints.py --keys-dir /home/deadhand/agents/keys --dry-run
python3 <skill-dir>/scripts/extract_secret_fingerprints.py --keys-dir /home/deadhand/agents/keys
```

`--dry-run` computes everything and writes nothing. `--file PATH` overrides the
denylist target (same default as the builder). Re-running is idempotent. Read
the dry-run counts before the real run: a skipped line is one the extractor
could not classify and refused to guess, so review those line numbers by hand
and add any real secret with the builder. Walked recursively; symlinks, binary
files and `README.md` are skipped. It takes whole-line single-token files,
`KEY=value` / `export KEY=value`, JSON string leaves with secret-like keys or
high-entropy values, WireGuard `PrivateKey`/`PresharedKey`, rclone-style
config, and prose `label: value` lines whose label is secret-like or whose
value is high-entropy. A label is secret-like when it ends in a secret word
(pass, password, secret, token, key, passphrase, credential, psk, or a word
ending in key/token/secret), read either as the whole label (`Backup of
password`, `Router password`) or as the words before a for/of/is (`Password for
router`); `Key rotation` and `Password policy` are not. High-entropy means length
>= 16, no whitespace, and all-hex with a digit and a letter, or at least three of
lowercase/uppercase/digit/symbol. Words and numbers joined only by `-`, `_` or
`.` (`Matthew-Emery-2026`) read as names: an unlabelled value of that shape is
neither taken nor counted, while one under a secret-like label is taken. A
one-line file named like a descriptor (`username.txt`, `gmail_account.txt`) is
skipped and counted unless its value is high-entropy or the name has a secret
word (`api_key_file.txt`). It never takes
usernames, plain URLs, hostnames, emails, dates, fingerprints, public keys or
placeholder words; for URLs with embedded credentials it takes the password
part only. The full rules are in the script's docstring.
The gate always scans the current directory's repository; no variable redirects it.
