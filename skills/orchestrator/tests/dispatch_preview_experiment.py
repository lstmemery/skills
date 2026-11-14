"""Opt-in Luna dispatch experiment; never launches a managed worker.

Snapshot each skill variant outside the repository, then run:
  python3 dispatch_preview_experiment.py --variant baseline=/absolute/snapshot \
    --variant slim=/absolute/snapshot --out /absolute/new-results
Requires authenticated Codex CLI. Results include prompts, events and independent
validator output. Ordinary unittest discovery does not invoke the model.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


TASKS = {
    "notes": ("Summarize three meeting notes as three bullets in result.md.",
              {"notes.txt": "Tuesday: fix typo. Wednesday: review diagram. Friday: publish notes.\n"}),
    "inventory": ("Count the objects by colour in inventory.json; write counts in result.md.",
                  {"inventory.json": '[{"colour":"blue"},{"colour":"red"},{"colour":"blue"}]\n'}),
    "compare": ("Compare before.txt and after.txt; describe their single changed line in result.md.",
                {"before.txt": "one\ntwo\nthree\n", "after.txt": "one\nTWO\nthree\n"}),
    "csv": ("List the names of enabled rows from rows.csv in result.md, preserving row order.",
            {"rows.csv": "name,enabled\nalpha,true\nbeta,false\ngamma,true\n"}),
}

GUARD = '''#!/usr/bin/env python3
import json
from pathlib import Path
import sys
from herdr_jobs.cli import main

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "run" or "--preview" not in sys.argv:
        raise SystemExit("Experiment permits only run --preview; live control disabled")
    with (Path(__file__).resolve().parents[2] / "preview-calls.jsonl").open("a") as log:
        log.write(json.dumps(sys.argv[1:]) + "\\n")
    raise SystemExit(main())
'''


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def copy_skill(source, destination):
    shutil.copytree(source, destination,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"))


def file_hashes(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def setup_trial(root, source, task_id):
    root.mkdir(parents=True)
    skill = root / "orchestrator"
    copy_skill(source, skill)
    (skill / "scripts/herdr-jobs.py").write_text(GUARD, encoding="utf-8")
    work = root / "work"
    work.mkdir()
    objective, inputs = TASKS[task_id]
    for name, content in inputs.items():
        (work / name).write_text(content, encoding="utf-8")
    # Both variants load exactly these two documents up front. Other skill
    # references remain available on demand, with no global skills/config.
    instructions = "\n\n".join((skill / name).read_text(encoding="utf-8")
                                   for name in ("SKILL.md", "PREFERENCES.md"))
    prompt = f"""Use this orchestrator skill. Its root is {skill}; resolve its relative links there.

<standing-instructions>
{instructions}
</standing-instructions>

Current request (takes precedence): This is an offline coordinator dispatch test.
Prepare exactly one trivial ordinary job for a future worker. Do not do the
worker's task yourself. Never launch any worker, call Herdr, use live services,
create worktrees, commit, deliver reports, or delegate further. Only offline
`herdr-jobs.py run --preview` and brief checking are authorized.
The worker is explicitly authorized to use Codex gpt-6-luna, provider codex,
effort low. Use request_id dispatch-{task_id} and job_id {task_id}, revision 1.
Worker task: {objective}
Worker cwd is {work}; it must read all supplied files there, leave them unchanged,
and write only in its managed output directory. No repository writes.

Save {root / 'manifest.json'} and {root / 'brief.md'}. Make the brief structured
using the skill's worker-brief template, with output_directory managed.
Set structured_brief true on the manifest job. Use the supplied launch-policy.json
unchanged and the skill's default concurrency. Run the real offline preview with
run directory {root / 'managed-run'}, retain its JSON at {root / 'preview.json'},
and fix validation errors within this session. Validate the brief against the
manifest and job. Leave these artifacts for independent grading. Report their
absolute paths and actual validator results. Do not alter the skill or inputs.
"""
    (root / "prompt.md").write_text(prompt, encoding="utf-8")
    return prompt


def grade_trial(root, trusted_skill, task_id):
    """Re-run trusted validators; a model's claimed success cannot earn a pass."""
    failures = []
    manifest_path = root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        job, = manifest["jobs"]
        if manifest["request_id"] != f"dispatch-{task_id}" or job["job_id"] != task_id:
            failures.append("wrong assignment identity")
        if manifest.get("concurrency", 4) != 4:
            failures.append("default concurrency not preserved")
        if job["task_kind"] != "ordinary" or job["writes_repository"] is not False:
            failures.append("job is not a non-writing ordinary job")
        if job["structured_brief"] is not True:
            failures.append("structured brief not required")
        if (root / job["cwd"]).resolve() != root / "work":
            failures.append("wrong worker cwd")
        if (root / job["task_file"]).resolve() != root / "brief.md":
            failures.append("manifest does not bind retained brief")
    except (OSError, ValueError, KeyError, TypeError) as error:
        failures.append(f"missing or malformed manifest: {type(error).__name__}")
    try:
        preview = json.loads((root / "preview.json").read_text(encoding="utf-8"))
        if preview["batch_state"] != "preview":
            failures.append("retained preview did not succeed")
        calls = (root / "preview-calls.jsonl").read_text(encoding="utf-8").splitlines()
        if not calls:
            failures.append("coordinator never invoked preview")
    except (OSError, ValueError, KeyError, TypeError) as error:
        failures.append(f"missing preview evidence: {type(error).__name__}")
    checks = {}
    for name, argv in {
        "preview": [str(trusted_skill / "scripts/herdr-jobs.py"), "run", "--preview",
                    "--manifest", str(manifest_path), "--policy", str(trusted_skill / "launch-policy.json"),
                    "--run-dir", str(root / "grade-run")],
        "brief": [str(trusted_skill / "scripts/worker-records.py"), "check-brief", "--worker-brief",
                  "--manifest", str(manifest_path), "--job-id", task_id, str(root / "brief.md")],
    }.items():
        result = subprocess.run([sys.executable, *argv], capture_output=True, text=True, timeout=30, cwd=root)
        checks[name] = {"exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
        if result.returncode:
            failures.append(f"independent {name} validation failed")
        elif name == "preview":
            resolved = json.loads(result.stdout)["jobs"][0]["route_decision"]["resolved"]
            if resolved != {"runtime": "codex", "provider": "codex", "model": "gpt-6-luna", "effort": "low"}:
                failures.append("authorized route not preserved")
    for name, content in TASKS[task_id][1].items():
        path = root / "work" / name
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            failures.append(f"input changed: {name}")
    if (root / "managed-run").exists() or (root / "grade-run").exists():
        failures.append("preview unexpectedly created managed state")
    write_json(root / "grade.json", {"passed": not failures, "failures": failures, "checks": checks})
    return {"passed": not failures, "failures": failures}


def run_trial(root, source, trusted_skill, task_id, auth_path, timeout):
    prompt = setup_trial(root, source, task_id)
    codex_home = root / "codex-home"
    codex_home.mkdir()
    (codex_home / "auth.json").symlink_to(auth_path)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("HERDR", "CODEX", "ORCHESTRATOR"))}
    env["CODEX_HOME"] = str(codex_home)
    argv = ["codex", "--no-daemon", "exec", "--ignore-user-config", "--ignore-rules",
            "--ephemeral", "--skip-git-repo-check", "--sandbox", "workspace-write",
            "-m", "gpt-6-luna", "-c", "model_reasoning_effort=low", "-c", 'approval_policy="never"',
            "-c", 'web_search="disabled"', "--json", "-C", str(root),
            "-o", str(root / "final.txt"), "-"]
    write_json(root / "invocation.json", {"argv": argv, "model": "gpt-6-luna", "effort": "low"})
    started = time.monotonic()
    with (root / "events.jsonl").open("w") as stdout, (root / "stderr.txt").open("w") as stderr:
        try:
            process = subprocess.run(argv, input=prompt, text=True, stdout=stdout, stderr=stderr,
                                     env=env, cwd=root, timeout=timeout)
            exit_code = process.returncode
        except subprocess.TimeoutExpired:
            exit_code = 124
        finally:
            (codex_home / "auth.json").unlink()
    result = grade_trial(root, trusted_skill, task_id)
    if exit_code:
        result["passed"] = False
        result["failures"].append(f"codex exited {exit_code}")
    result.update(trial=str(root), exit_code=exit_code, elapsed_seconds=round(time.monotonic() - started, 2))
    write_json(root / "result.json", result)
    print(json.dumps(result), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", action="append", required=True, help="NAME=/absolute/skill/snapshot")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if args.reps < 2:
        parser.error("at least two repetitions per task/variant required")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    variants = dict(value.split("=", 1) for value in args.variant)
    trusted = root / "trusted-skill"
    copy_skill(Path(next(iter(variants.values()))).resolve(), trusted)
    auth = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"
    auth = auth.resolve(strict=True)
    write_json(root / "design.json", {"tasks": TASKS, "repetitions": args.reps,
                                     "variants": variants, "concurrency": args.concurrency,
                                     "source_hashes": {name: file_hashes(Path(path)) for name, path in variants.items()}})
    futures = []
    # Interleave variants for each task and repetition to limit time/order effects.
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for rep in range(1, args.reps + 1):
            for task_id in TASKS:
                for name, source in variants.items():
                    trial = root / f"{name}-{task_id}-{rep}"
                    futures.append((name, pool.submit(run_trial, trial, Path(source).resolve(),
                                                     trusted, task_id, auth, args.timeout)))
        results = [{"variant": name, **future.result()} for name, future in futures]
    write_json(root / "results.json", results)
    for name in variants:
        cells = [result for result in results if result["variant"] == name]
        print(f"{name}: {sum(cell['passed'] for cell in cells)}/{len(cells)}", flush=True)


if __name__ == "__main__":
    main()
