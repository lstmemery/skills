#!/usr/bin/env python3
"""Host-side launcher receipt: completion survives disappearance of the agent."""

import argparse
import os
from pathlib import Path
import subprocess

from herdr_jobs.jail_command import LAUNCHER, validate_pi_jail_argv
from herdr_jobs.records import (JobError, fields, identifier, load_json, now, save, text,
                                validate_protected_paths, validate_required_context, version)


def execute(request, run_process=subprocess.run, jail_exports=None):
    fields(request, ["schema_version", "job_id", "attempt_id", "argv", "exit_path",
                     "required_context", "protected_paths", "editable_paths"], label="jail launch request")
    version(request["schema_version"])
    identifier(request["job_id"], "job_id")
    identifier(request["attempt_id"], "attempt_id")
    validate_required_context(request["required_context"], require_test_fixture=True,
                              jail_visible=True, jail_exports=jail_exports)
    protected_paths = validate_protected_paths(request["protected_paths"], request["editable_paths"])
    if protected_paths != request["protected_paths"]:
        raise JobError("invalid_input", "jail launch request must carry the default protected paths")
    argv = request["argv"]
    supported_prefixes = (
        ["jail-agent", "--harness", "codex", "exec", "--skip-git-repo-check"],
        [LAUNCHER, "--harness", "codex", "exec", "--skip-git-repo-check"],
        ["omp-train", "--harness", "codex", "exec", "--skip-git-repo-check"],
    )
    supported_stream_timeouts = (
        ["-c", "model_providers.train-openai.stream_idle_timeout_ms=300000"],
        ["-c", "model_providers.train-openai.stream_idle_timeout_ms=600000"],
    )
    if isinstance(argv, list) and argv[:3] == [LAUNCHER, "--harness", "pi"]:
        validate_pi_jail_argv(argv)
    elif (
        not isinstance(argv, list)
        or not ((len(argv) == 6 and argv[:5] in supported_prefixes)
                or (len(argv) == 8 and argv[:5] in supported_prefixes
                    and argv[5:7] in supported_stream_timeouts))
    ):
        raise JobError(
            "invalid_input",
            "launcher request must use a supported Pi or Codex jail command",
        )
    text(argv[-1], "task")
    text(request["exit_path"], "exit path", 4096)
    try:
        result = run_process(argv, check=False)
        exit_code = result.returncode
    except OSError:
        exit_code = 127
    save(request["exit_path"], {"schema_version": 1, "job_id": request["job_id"],
                              "attempt_id": request["attempt_id"], "exit_code": exit_code, "exited_at": now()})
    return exit_code if exit_code >= 0 else 128 - exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    args = parser.parse_args()
    if Path("/ctx").exists() or os.environ.get("HERDR_ENV") != "1":
        raise JobError("unavailable_capability", "jail-runner executes only in the authorized Herdr host session")
    return execute(load_json(args.request))


if __name__ == "__main__":
    raise SystemExit(main())
