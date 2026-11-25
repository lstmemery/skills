"""Shared test environment helpers."""

import os
from pathlib import Path
from unittest.mock import patch


def install_quota_fixture(bin_dir):
    """Install the healthy quota command in a caller-owned offline PATH."""
    quota_bin = Path(bin_dir)
    quota_bin.mkdir(parents=True, exist_ok=True)
    executable = quota_bin / "quota-axi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "assert sys.argv[1:] == ['--provider', 'codex', '--json', '--no-credential-refresh']\n"
        "print(json.dumps({'providers': [{'provider': 'codex', 'state': {'status': 'fresh', 'stale': False}, "
        "'windows': [{'percentRemaining': 100}]}]}))\n")
    executable.chmod(0o700)


def isolate_admission_state(test_case, state_dir):
    """Point subprocesses at fixture state and quota; restore the caller's env."""
    quota_bin = Path(state_dir).parent / "quota-fixture-bin"
    install_quota_fixture(quota_bin)
    fixture_env = patch.dict(os.environ, {"PATH": str(quota_bin) + os.pathsep + os.environ["PATH"]})
    fixture_env.start()
    test_case.addCleanup(fixture_env.stop)
    previous = os.environ.get("ORCHESTRATOR_ADMISSION_DIR")
    os.environ["ORCHESTRATOR_ADMISSION_DIR"] = str(state_dir)
    test_case.addCleanup(_restore_admission_state, previous)


def _restore_admission_state(previous):
    if previous is None:
        os.environ.pop("ORCHESTRATOR_ADMISSION_DIR", None)
    else:
        os.environ["ORCHESTRATOR_ADMISSION_DIR"] = previous
