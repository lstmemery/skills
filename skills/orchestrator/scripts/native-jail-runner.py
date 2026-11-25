#!/usr/bin/env python3
"""Run a coordinator-authorized jail-agent command and persist its exit status."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess

from herdr_jobs.admission import AdmissionStore
from herdr_jobs.admission_gates import JAIL_DEFAULT_EFFORT, LaunchRefused
from herdr_jobs.records import JobError, fields, identifier, load_json, now, save, text, version


LAUNCHER = "codex-jail-agent"
LIVE_JAIL = Path("/var/lib/pii-jail")


def resolve_launcher(argv0, which=shutil.which):
    """Map the fish-function names to the executable adapter; fail if it is not on PATH."""
    if argv0 not in ("jail-agent", "omp-train", LAUNCHER):
        raise JobError("invalid_input", "unsupported jail launcher")
    path = which(LAUNCHER)
    if not path:
        raise JobError("unavailable_capability", f"{LAUNCHER} is not on PATH")
    return path


def check_gates(options, attempt_id):
    """Apply the shared launch gates to every model and effort the options name.

    Jailed Astra needs no approval and no quota; the effort cap still applies,
    and any other jailed Codex model keeps the quota floor.
    """
    models, efforts = [], []
    flags = {"-m": "model", "--model": "model", "-c": "config", "--config": "config",
             "-p": "profile", "--profile": "profile"}
    items = iter(options)
    for item in items:
        name, separator, value = item.partition("=")
        if name in flags:
            kind = flags[name]
            value = value if separator else next(items, "")
        elif item[:2] in flags and not item.startswith("--"):
            kind, value = flags[item[:2]], item[2:]
        else:
            continue
        if kind == "config":
            key, _, value = value.partition("=")
            kind = {"model": "model", "profile": "profile",
                    "model_reasoning_effort": "effort"}.get(key.strip())
            value = value.strip().strip("\"'")
        if kind == "profile":
            raise LaunchRefused("a jail profile hides its model and effort; name them explicitly")
        if kind == "model":
            models.append(value)
        elif kind == "effort":
            efforts.append(value)
    store = AdmissionStore()
    for model in models or ["default"]:
        for effort in efforts or [JAIL_DEFAULT_EFFORT]:
            store.check_launch("codex", model, attempt_id,
                               {"route": {"mode": "jail", "runtime": "codex"}, "effort": effort})


def prepare_scratch(request, cwd, task=None):
    """Create <root>/work for this attempt and stage the optional task file in it.

    The jail mounts <root>/work as /work, so this is the only way the task file
    becomes visible; the host cwd (the leased worktree) is not mounted.
    A relative scratch_root resolves against the request cwd, not the runner process cwd.
    When task is given and task_file is set, the task must mention the file's path.
    Returns (root, pointer_rewrite) where pointer_rewrite is (host_path, jail_path) or None.
    """
    exit_path = Path(text(request["exit_path"], "exit path", 4096)).resolve()
    root = Path(text(request["scratch_root"], "scratch_root", 4096)) if "scratch_root" in request \
        else exit_path.parent / f"jail-scratch-{request['attempt_id']}"
    root = (root if root.is_absolute() else cwd / root).resolve()
    if root == LIVE_JAIL or LIVE_JAIL in root.parents:
        raise JobError("invalid_input", "scratch root must be outside the live jail root")
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    rewrite = None
    if "task_file" in request:
        source = Path(text(request["task_file"], "task_file", 4096)).resolve(strict=True)
        if not source.is_file():
            raise JobError("invalid_input", "task_file must be a regular file")
        if task is not None and str(source) not in task:
            raise JobError("invalid_input", "task must reference the resolved task_file path")
        shutil.copyfile(source, work / source.name)
        rewrite = (str(source), f"/work/{source.name}")
    return root, rewrite


def execute(request, run_process=subprocess.run, which=shutil.which):
    fields(request, ["schema_version", "job_id", "attempt_id", "cwd", "argv", "exit_path"],
           optional=["scratch_root", "task_file"], label="native jail launch request")
    version(request["schema_version"])
    identifier(request["job_id"], "job_id")
    identifier(request["attempt_id"], "attempt_id")
    cwd = Path(text(request["cwd"], "cwd", 4096)).resolve(strict=True)
    if not cwd.is_dir():
        raise JobError("invalid_input", "cwd must be a directory")
    argv = request["argv"]
    prefixes = (["jail-agent", "--harness", "codex", "exec", "--skip-git-repo-check"],
                ["codex-jail-agent", "--harness", "codex", "exec", "--skip-git-repo-check"],
                ["omp-train", "--harness", "codex", "exec", "--skip-git-repo-check"])
    if not isinstance(argv, list) or len(argv) < 6 or argv[:5] not in prefixes:
        raise JobError("invalid_input", "argv must use a supported jail-agent Codex exec command")
    for index, value in enumerate(argv):
        text(value, f"argv[{index}]")
    text(argv[-1], "task")
    exit_path = text(request["exit_path"], "exit path", 4096)
    try:
        check_gates(argv[5:-1], request["attempt_id"])
        launcher = resolve_launcher(argv[0], which)
        root, rewrite = prepare_scratch(request, cwd, argv[-1])
    except (JobError, OSError):
        # Nothing was launched: still leave the attempt-bound record the coordinator verifies.
        save(exit_path, {"schema_version": 1, "job_id": request["job_id"],
                         "attempt_id": request["attempt_id"], "exit_code": 127,
                         "exited_at": now()})
        raise
    task = argv[-1].replace(*rewrite) if rewrite else argv[-1]
    argv = [launcher, "--scratch", str(root), *argv[1:-1], task]
    try:
        result = run_process(argv, cwd=str(cwd), check=False)
        exit_code = result.returncode
    except OSError:
        exit_code = 127
    save(exit_path, {"schema_version": 1, "job_id": request["job_id"],
                     "attempt_id": request["attempt_id"], "exit_code": exit_code,
                     "exited_at": now()})
    return exit_code if exit_code >= 0 else 128 - exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    args = parser.parse_args()
    if Path("/ctx").exists() or os.environ.get("HERDR_ENV") != "1":
        raise JobError("unavailable_capability", "native jail runner executes only in the authorized Herdr host session")
    return execute(load_json(args.request))


if __name__ == "__main__":
    raise SystemExit(main())
