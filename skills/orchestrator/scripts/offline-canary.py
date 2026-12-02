#!/usr/bin/env python3
"""Compare the versioned orchestrator incident tests in offline Git snapshots."""

import argparse
import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from herdr_jobs.records import JobError, digest, encoded, load_json, now, text


SKILLS_TESTS = "skills/orchestrator/tests"
AGENTS_TESTS = "tools/leak-guard"
SOURCE_PATHS = {
    "skills": ("skills/orchestrator", "skills/code-review/scripts", "tests/compatibility"),
    "agents": (AGENTS_TESTS,),
}
GIT = "/usr/bin/git"
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_TERMINAL_PROMPT": "0",
}
SIDES = ("baseline", "candidate")
UNKNOWN = "unknown"
TEST_TIMEOUT = 120


@dataclass(frozen=True)
class Suite:
    name: str
    repo: str
    directory: str
    targets: tuple[str, ...]


SUITES = (
    Suite("bad_artifacts_1475", "skills", SKILLS_TESTS, (
        "test_bad_artifacts.FakedReviewTest",
        "test_bad_artifacts.ResultJsonTest",
        "test_bad_artifacts.CandidateHeadTest",
        "test_bad_artifacts.SilentDeathTest",
        "test_bad_artifacts.CapabilityGapTest",
    )),
    Suite("guard_cli_boundary_1474", "agents", AGENTS_TESTS, (
        "test_boundary_recording.GuardCliBoundaryTests.test_normal_output_filters_marker_and_preserves_benign_content",
        "test_boundary_recording.GuardCliBoundaryTests.test_error_output_is_filtered_before_cli_result",
        "test_boundary_recording.GuardCliBoundaryTests.test_two_separate_invocations_are_filtered",
        "test_boundary_recording.GuardCliBoundaryTests.test_synthetic_diagnostic_shapes_at_guard_cli",
        "test_boundary_recording.GuardCliBoundaryTests.test_scanner_failure_withholds_all_output",
    )),
    Suite("brief_readability_1476", "skills", SKILLS_TESTS, (
        "test_transport.TransportTest.test_jail_preflight_refuses_an_unreadable_worker_path_named_in_brief",
        "test_transport.TransportTest.test_jail_preflight_accepts_declared_worker_input_and_rejects_host_spelling",
        "test_transport.TransportTest.test_jail_preflight_checks_each_input_in_a_single_instruction",
    )),
    Suite("attempt_stall_1476", "skills", SKILLS_TESTS, (
        "test_jobs.JobsTest.test_codex_timer_does_not_prevent_timeout_or_release_the_worker_slot",
        "test_jobs.JobsTest.test_progress_timeout_yields_to_prompt_and_pending_effect_diagnoses",
        "test_lifecycle.LifecycleTest.test_silent_working_attempt_reports_timeout_without_releasing_reservation",
        "test_lifecycle.LifecycleTest.test_verified_identity_clears_its_stale_diagnosis_and_allows_progress_timeout",
        "test_lifecycle.LifecycleTest.test_observation_diagnosis_follows_current_launch_evidence",
        "test_lifecycle.LifecycleTest.test_verified_identity_preserves_a_separate_specific_issue",
        "test_lifecycle.LifecycleTest.test_progress_clock_is_owned_by_the_attempt",
        "test_transport.TransportTest.test_working_observation_includes_fingerprint_of_visible_pane",
        "test_transport.TransportTest.test_progress_fingerprint_preserves_codex_status_shaped_transcript_lines",
        "test_transport.TransportTest.test_progress_fingerprint_preserves_an_echoed_codex_status_line",
        "test_transport.TransportTest.test_working_claude_fingerprint_ignores_the_supported_working_spinner",
    )),
    Suite("slot_release_1476", "skills", SKILLS_TESTS, (
        "test_admission.AdmissionTest.test_duplicate_old_attempt_release_leaves_current_reservation",
        "test_lifecycle.LifecycleTest.test_receipt_for_another_effect_does_not_complete_pending_release",
        "test_lifecycle.LifecycleTest.test_delayed_release_receipt_from_old_attempt_does_not_free_current_slot",
    )),
)


def git(checkout, *args, input_data=None):
    return subprocess.run(
        [GIT, "--no-replace-objects", "-C", str(checkout), *args],
        input=input_data, env=GIT_ENV, capture_output=True, check=True, timeout=30,
    ).stdout


def pin(checkout):
    checkout = checkout.resolve(strict=True)
    root = Path(git(checkout, "rev-parse", "--show-toplevel").decode().rstrip("\n"))
    if checkout != root:
        raise ValueError("checkout path must be the Git worktree root")
    commit = git(checkout, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    return checkout, commit


def snapshot(checkout, commit, destination, source_paths):
    listing = git(checkout, "ls-tree", "-rz", "--full-tree", commit, "--", *source_paths)
    files = []
    for entry in listing.split(b"\0")[:-1]:
        header, name = entry.split(b"\t", 1)
        mode, kind, object_id = header.split()
        relative = Path(name.decode("utf-8"))
        if (kind != b"blob" or mode not in (b"100644", b"100755")
                or relative.is_absolute() or ".." in relative.parts
                or ".git" in relative.parts):
            raise ValueError(f"unsupported snapshot entry {relative}")
        files.append((relative, mode, object_id))
    if not files:
        return
    # Read the immutable blobs directly so checkout filters and archive attributes cannot alter them.
    objects = git(checkout, "cat-file", "--batch",
                  input_data=b"".join(object_id + b"\n" for _, _, object_id in files))
    position = 0
    for relative, mode, object_id in files:
        line_end = objects.index(b"\n", position)
        found, kind, length = objects[position:line_end].split()
        size = int(length)
        start = line_end + 1
        end = start + size
        if found != object_id or kind != b"blob" or objects[end:end + 1] != b"\n":
            raise ValueError(f"unexpected Git object for {relative}")
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(objects[start:end])
        path.chmod(0o755 if mode == b"100755" else 0o644)
        position = end + 1


def available_targets(directory, targets):
    classes = {}
    available = []
    missing = []
    for target in targets:
        module, class_name, *method = target.split(".")
        if module not in classes:
            try:
                tree = ast.parse((directory / f"{module}.py").read_bytes())
            except FileNotFoundError:
                classes[module] = {}
            else:
                classes[module] = {
                    node.name: {member.name for member in node.body
                                if isinstance(member, ast.FunctionDef) and member.name.startswith("test")}
                    for node in tree.body if isinstance(node, ast.ClassDef)
                }
        methods = classes[module].get(class_name, set())
        (available if methods and (not method or method[0] in methods) else missing).append(target)
    return available, missing


def sandbox(staged, directory, targets):
    return [
        "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--cap-drop", "ALL", "--disable-userns",
        "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--size", "268435456", "--tmpfs", "/tmp",
        "--bind", str(staged), "/source", "--remount-ro", "/",
        "--dir", "/tmp/home", "--setenv", "HOME", "/tmp/home",
        "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LC_ALL", "C.UTF-8",
        "--setenv", "GIT_CONFIG_NOSYSTEM", "1", "--setenv", "GIT_CONFIG_GLOBAL", "/dev/null",
        "--setenv", "PYTHONPATH", "/source/skills/orchestrator/scripts",
        "--chdir", f"/source/{directory}", "--",
        "/usr/bin/python3", "-B", "-s", "-m", "unittest", "-v", *targets,
    ]


def run_suite(staged, suite):
    record = {"suite": suite.name, "repository": suite.repo, "targets": suite.targets}
    try:
        targets, missing = available_targets(staged / suite.directory, suite.targets)
        record.update(executed_targets=targets, missing_targets=missing)
        if not targets:
            return {**record, "status": "missing"}
        with tempfile.TemporaryDirectory(dir=staged.parent) as temporary:
            # Existing tests write temporary state beside their checked-in fixtures.
            working = shutil.copytree(staged, Path(temporary) / "source")
            completed = subprocess.run(
                sandbox(working, suite.directory, targets), env=GIT_ENV, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TEST_TIMEOUT,
            )
    except (OSError, SyntaxError) as error:
        return {**record, "status": "error", "detail": str(error)}
    except subprocess.TimeoutExpired as error:
        return {**record, "status": "error", "detail": f"timeout after {TEST_TIMEOUT}s",
                "stdout": (error.stdout or b"").decode("utf-8", "replace"),
                "stderr": (error.stderr or b"").decode("utf-8", "replace")}
    lines = completed.stderr.splitlines()
    summary = next((line for line in reversed(lines) if re.fullmatch(r"Ran \d+ tests? in .*", line)), "")
    status = "failed"
    if not summary:
        status = "error"
    elif completed.returncode == 0 and re.match(r"Ran [1-9]\d* ", summary) and lines[-1] == "OK":
        status = "missing" if missing else "passed"
    return {**record, "status": status, "exit_code": completed.returncode, "test_summary": summary,
            "stdout": completed.stdout, "stderr": completed.stderr}


def route_tuple(value):
    if not isinstance(value, dict):
        raise ValueError("route tuple must be an object")
    keys = {"harness": "runtime", "model": "model", "provider": "provider", "effort": "effort"}
    return {key: optional_identity(value.get(source), key) for key, source in keys.items()}


def optional_identity(value, label):
    return UNKNOWN if value is None else text(value, label, 200)


def launch_record(path):
    result = {"requested": route_tuple({}), "resolved": route_tuple({}),
              "serving_model": UNKNOWN, "serving_provider": UNKNOWN}
    if path is None:
        return {**result, "status": "not_supplied"}
    try:
        evidence = load_json(path)
        if not isinstance(evidence, dict) or evidence.get("schema_version") != 1:
            raise ValueError("expected version 1 launch evidence")
        decision = evidence["decision"]
        if evidence["decision_sha256"] != digest(encoded(decision)):
            raise ValueError("route decision digest mismatch")
        requested = route_tuple(decision["requested"])
        resolved = route_tuple(decision["resolved"])
        # The nested model is the coordinator selection. The top-level field is native discovery.
        resolved["model"] = optional_identity(evidence.get("resolved_model"), "resolved_model")
        job_id = text(evidence["job_id"], "job_id", 200)
        attempt_id = text(evidence["attempt_id"], "attempt_id", 200)
        if decision["job_id"] != job_id:
            raise ValueError("route decision job does not match launch evidence")
        return {**result, "status": "recorded", "decision_sha256": evidence["decision_sha256"],
                "requested": requested, "resolved": resolved,
                "source": str(path), "job_id": job_id, "attempt_id": attempt_id}
    except (OSError, JobError, KeyError, TypeError, ValueError) as error:
        return {**result, "status": "error", "source": str(path), "detail": str(error)}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    for side in SIDES:
        for repo in SOURCE_PATHS:
            parser.add_argument(f"--{side}-{repo}", type=Path, required=True, metavar="CHECKOUT")
        parser.add_argument(f"--{side}-launch-evidence", type=Path, metavar="JSON",
                            help="optional structured launch-evidence.json for an already recorded attempt")
    parser.add_argument("--reviewed-checkouts", action="store_true", required=True,
                        help="confirm that the committed source and fixtures at all four inputs were reviewed")
    return parser.parse_args()


def main():
    args = arguments()
    report = {"schema_version": 1, "recorded_at": now(), "scope": "offline_synthetic",
              "runner_sha256": digest(Path(__file__).read_bytes()),
              "provider_transcript_boundary": "unmeasured", "model_trials": "not_run",
              "low_impact_job": "not_run"}
    with tempfile.TemporaryDirectory(prefix="orchestrator-canary-") as temporary:
        pins = {}
        for side in SIDES:
            report[side] = {"repositories": {}, "suites": []}
            for repo in SOURCE_PATHS:
                supplied = getattr(args, f"{side}_{repo}")
                record = {"checkout": str(supplied.absolute()), "commit": UNKNOWN}
                report[side]["repositories"][repo] = record
                try:
                    checkout, commit = pin(supplied)
                    record.update(checkout=str(checkout), commit=commit)
                    pins[side, repo] = (checkout, commit)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    record["error"] = str(error)
            report[side]["launch"] = launch_record(getattr(args, f"{side}_launch_evidence"))

        for side in SIDES:
            staged = Path(temporary) / side
            for repo, paths in SOURCE_PATHS.items():
                if (side, repo) in pins:
                    try:
                        snapshot(*pins[side, repo], staged / repo, paths)
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        report[side]["repositories"][repo]["error"] = str(error)
            for suite in SUITES:
                record = report[side]["repositories"][suite.repo]
                if "error" in record:
                    result = {"suite": suite.name, "repository": suite.repo, "status": "error",
                              "detail": record["error"]}
                else:
                    result = run_suite(staged / suite.repo, suite)
                report[side]["suites"].append(result)

    comparisons = []
    offline_blockers = []
    for baseline, candidate in zip(report["baseline"]["suites"], report["candidate"]["suites"], strict=True):
        name = baseline["suite"]
        statuses = {side: record["status"] for side, record in zip(SIDES, (baseline, candidate), strict=True)}
        comparisons.append({"suite": name, **statuses})
        offline_blockers.extend(f"{side}: {name} {status}" for side, status in statuses.items() if status != "passed")
    for side in SIDES:
        if report[side]["launch"]["status"] == "error":
            offline_blockers.append(f"{side}: invalid launch evidence")
    report.update(comparison=comparisons, offline_blockers=offline_blockers,
                  offline_gate="hold" if offline_blockers else "passed", rollout="hold",
                  rollout_blockers=[*offline_blockers, "provider-facing transcript boundary unmeasured",
                                    "clean model-mediated trials and low-impact job not run"])
    print(json.dumps(report, indent=2))
    return 2 if offline_blockers else 0


if __name__ == "__main__":
    raise SystemExit(main())
