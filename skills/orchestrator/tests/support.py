"""Shared test environment helpers."""

import json
import os
from pathlib import Path
from unittest.mock import patch


PACKAGE = Path(__file__).resolve().parents[1]
RETIRED_LADDER = PACKAGE / "references/retired-model-ladder.csv"


def ladder_policy_bytes(csv=RETIRED_LADDER):
    """Return the packaged policy as it was saved before the menu replaced the ladder."""
    policy = json.loads((PACKAGE / "launch-policy.json").read_text())
    del policy["model_menu"]
    policy["model_ladder"] = {"csv": str(csv), "default_level": 1}
    return json.dumps(policy).encode()


def install_quota_fixture(bin_dir):
    """Install the healthy quota command in a caller-owned offline PATH."""
    quota_bin = Path(bin_dir)
    quota_bin.mkdir(parents=True, exist_ok=True)
    executable = quota_bin / "quota-axi"
    # A shell script: the launch probe's share of a short call budget is small.
    executable.write_text(
        "#!/bin/sh\n"
        "[ \"$*\" = '--provider codex --json --no-credential-refresh' ] || exit 2\n"
        "echo '{\"providers\": [{\"provider\": \"codex\", \"state\": {\"status\": \"fresh\", "
        "\"stale\": false}, \"windows\": [{\"percentRemaining\": 100}]}]}'\n")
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
