#!/usr/bin/env python3
"""Compare the versioned orchestrator incident tests in offline Git snapshots."""

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from herdr_jobs.records import JobError, digest, encoded, fields, now, parse_json, read_regular, text


SKILLS_TESTS = "skills/orchestrator/tests"
AGENTS_TESTS = "tools/leak-guard"
SOURCE_PATHS = {
    "skills": ("skills/orchestrator", "skills/code-review/scripts", "tests/compatibility"),
    "agents": (AGENTS_TESTS,),
}
FIXTURE_PATHS = {
    "skills": (
        f"{SKILLS_TESTS}/fixtures/**/*",
        f"{SKILLS_TESTS}/driver.py", f"{SKILLS_TESTS}/fake_host.py", f"{SKILLS_TESTS}/support.py",
        "skills/orchestrator/launch-policy.json", "skills/orchestrator/model-ladder.csv",
        "tests/compatibility/*.py", "tests/compatibility/fixtures/**/*",
    ),
    "agents": (
        f"{AGENTS_TESTS}/test*.py", f"{AGENTS_TESTS}/fake_*.py", f"{AGENTS_TESTS}/support.py",
        f"{AGENTS_TESTS}/fixtures/**/*", f"{AGENTS_TESTS}/tests/**/*",
    ),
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
TEST_IDS_MARKER = "\nCANARY_PASSED_TEST_IDS "
TEST_RUNNER = """
import json
import sys
import unittest

class CaseResults(unittest.TextTestResult):
    def __init__(self, *args):
        super().__init__(*args)
        self.passed_ids = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed_ids.append(test.id())

suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
result = unittest.TextTestRunner(verbosity=2, resultclass=CaseResults).run(suite)
print(sys.argv[1] + json.dumps(result.passed_ids))
sys.exit(0 if result.wasSuccessful() else 1)
"""
LAUNCH_FIELDS = (
    "schema_version", "backend", "job_id", "attempt_id", "decision_sha256", "decision",
    "resolved_model", "lease_id", "agent_name", "pane_id", "action", "observed_at",
)


@dataclass(frozen=True)
class Suite:
    name: str
    repo: str
    directory: str
    targets: tuple[str, ...]


SUITES = (
    Suite("bad_artifacts_1475", "skills", SKILLS_TESTS, (
        "test_bad_artifacts.FakedReviewTest.test_prose_only_review_is_rejected_for_missing_evidence_sidecar",
        "test_bad_artifacts.FakedReviewTest.test_prose_with_sidecars_but_no_capture_of_real_shas_is_rejected",
        "test_bad_artifacts.ResultJsonTest.test_missing_result_json_names_the_missing_file",
        "test_bad_artifacts.ResultJsonTest.test_wrong_task_id_is_rejected",
        "test_bad_artifacts.ResultJsonTest.test_wrong_assignment_revision_is_rejected",
        "test_bad_artifacts.ResultJsonTest.test_the_matching_fixture_is_accepted",
        "test_bad_artifacts.CandidateHeadTest.test_result_head_that_is_not_the_worktree_head_blocks_the_candidate",
        "test_bad_artifacts.SilentDeathTest.test_rostered_worker_without_result_or_disposition_blocks_closeout",
        "test_bad_artifacts.SilentDeathTest.test_finish_refuses_a_managed_job_whose_pane_ended_without_a_receipt",
        "test_bad_artifacts.CapabilityGapTest.test_no_network_claim_without_logged_attempts_is_rejected",
        "test_bad_artifacts.CapabilityGapTest.test_no_network_claim_with_one_attempt_is_still_rejected",
        "test_bad_artifacts.CapabilityGapTest.test_two_failed_attempts_with_evidence_prove_the_claim",
        "test_bad_artifacts.CapabilityGapTest.test_declared_gap_is_rejected_for_every_non_ready_outcome",
        "test_bad_artifacts.CapabilityGapTest.test_passing_environment_note_in_a_partial_result_is_not_a_claim",
        "test_bad_artifacts.CapabilityGapTest.test_declaration_variants_are_all_rejected_without_attempts",
        "test_bad_artifacts.CapabilityGapTest.test_a_word_that_merely_starts_like_the_declaration_is_not_one",
        "test_bad_artifacts.CapabilityGapTest.test_decision_with_no_network_calls_note_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_decision_worked_without_network_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_permission_denied_cannot_access_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_protected_path_unable_to_access_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_merge_conflict_could_not_resolve_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_spec_conflict_no_tools_may_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_protected_path_with_no_network_access_attempted_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_decision_with_no_network_access_needed_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_command_not_installed_stated_with_a_decision_is_accepted",
        "test_bad_artifacts.CapabilityGapTest.test_blocked_decision_without_a_capability_claim_is_unaffected",
    )),
    Suite("guard_cli_boundary_1474", "agents", AGENTS_TESTS, (
        "test_boundary_recording.AdapterBoundaryTests.test_normal_output_filters_marker_and_preserves_benign_content",
        "test_boundary_recording.AdapterBoundaryTests.test_error_output_is_filtered_before_guard_result",
        "test_boundary_recording.AdapterBoundaryTests.test_two_separate_invocations_are_filtered",
        "test_boundary_recording.AdapterBoundaryTests.test_synthetic_diagnostic_shapes_through_adapter",
        "test_boundary_recording.AdapterBoundaryTests.test_scanner_failure_withholds_all_output",
        "test_boundary_recording.AdapterBoundaryTests.test_adapter_payload_for_a_denied_command_carries_no_fixture",
    )),
    Suite("brief_readability_1476", "skills", SKILLS_TESTS, (
        "test_transport.TransportTest.test_jail_preflight_refuses_an_unreadable_worker_path_named_in_brief",
        "test_transport.TransportTest.test_jail_preflight_accepts_declared_worker_input_and_rejects_host_spelling",
        "test_transport.TransportTest.test_jail_preflight_checks_each_input_in_an_inventory_group",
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


def fixture_manifest(staged, repo):
    modules = {
        f"{suite.directory}/{target.split('.')[0]}.py"
        for suite in SUITES if suite.repo == repo for target in suite.targets
    }
    paths = {path for pattern in (*FIXTURE_PATHS[repo], *modules)
             for path in staged.glob(pattern) if path.is_file()}
    return {
        path.relative_to(staged).as_posix(): {
            "sha256": digest(path.read_bytes()), "executable": bool(path.stat().st_mode & 0o100),
        }
        for path in sorted(paths)
    }


def available_targets(directory, targets):
    classes = {}
    available = []
    missing = []
    for target in targets:
        module, class_name, method = target.split(".")
        if module not in classes:
            try:
                tree = ast.parse((directory / f"{module}.py").read_bytes())
            except FileNotFoundError:
                classes[module] = {}
            else:
                classes[module] = {
                    node.name: {member.name for member in node.body
                                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))}
                    for node in tree.body if isinstance(node, ast.ClassDef)
                }
        methods = classes[module].get(class_name, set())
        (available if method in methods else missing).append(target)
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
        "/usr/bin/python3", "-B", "-s", "-c", TEST_RUNNER, TEST_IDS_MARKER, *targets,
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
    stdout, marker, result_json = completed.stdout.rpartition(TEST_IDS_MARKER)
    record.update(exit_code=completed.returncode, test_summary=summary,
                  stdout=stdout if marker else completed.stdout, stderr=completed.stderr)
    try:
        passed_ids = json.loads(result_json)
        if not isinstance(passed_ids, list) or not all(isinstance(case, str) for case in passed_ids):
            raise ValueError("expected a list of passed test IDs")
    except ValueError as error:
        return {**record, "status": "error", "detail": f"unusable sandbox test result: {error}"}
    record["passed_test_ids"] = passed_ids
    status = "failed"
    if not summary:
        status = "error"
    elif completed.returncode == 0 and re.match(r"Ran [1-9]\d* ", summary) and lines[-1] == "OK":
        if sorted(passed_ids) != sorted(targets):
            return {**record, "status": "error", "detail": "passed test IDs do not match pinned targets"}
        status = "missing" if missing else "passed"
    return {**record, "status": status}


def route_tuple(value):
    if not isinstance(value, dict):
        raise ValueError("route tuple must be an object")
    keys = {"harness": "runtime", "model": "model", "provider": "provider", "effort": "effort"}
    return {key: optional_identity(value.get(source), key) for key, source in keys.items()}


def optional_identity(value, label):
    return UNKNOWN if value is None else text(value, label, 200)


DECISION_FIELDS = ("schema_version", "job_id", "task_sha256", "requested", "pins", "resolved", "task_class",
                   "difficulty_evidence", "sufficiency_reason", "level", "choice", "csv_sha256",
                   "escalation", "escalation_steps", "fallback")
RESOLVED_FIELDS = ("runtime", "provider", "model", "effort")


def nullable_object(value, label):
    if value is not None and not isinstance(value, dict):
        raise ValueError(f"{label} must be an object or null")


def route_decision(decision):
    """Validate the version 1 shape written by herdr_jobs.routing_decision.decision_for."""
    fields(decision, DECISION_FIELDS, ("lane", "lane_sha256"), label="route decision")
    if type(decision["schema_version"]) is not int or decision["schema_version"] != 1:
        raise ValueError("expected version 1 route decision")
    for key, limit in (("job_id", 200), ("task_class", 100), ("choice", 100), ("sufficiency_reason", 4000)):
        text(decision[key], f"decision {key}", limit)
    if not re.fullmatch(r"[0-9a-f]{64}", str(decision["task_sha256"])):
        raise ValueError("decision task_sha256 must be a SHA-256 digest")
    for key in ("requested", "pins"):
        if not isinstance(decision[key], dict):
            raise ValueError(f"decision {key} must be an object")
    # Requested and pins may legitimately be empty; resolved always carries the full tuple.
    fields(decision["resolved"], RESOLVED_FIELDS, label="decision resolved")
    text(decision["resolved"]["runtime"], "decision resolved runtime", 200)
    for key in RESOLVED_FIELDS[1:]:
        optional_identity(decision["resolved"][key], f"decision resolved {key}")
    evidence = fields(decision["difficulty_evidence"], ("source", "summary"), label="decision difficulty evidence")
    # The writer's default path copies task_file (4096) and output_expectation (10000).
    text(evidence["source"], "difficulty source", 4096)
    text(evidence["summary"], "difficulty summary", 10000)
    if decision["level"] is not None and type(decision["level"]) is not int:
        raise ValueError("decision level must be an integer or null")
    if decision["csv_sha256"] is not None:
        text(decision["csv_sha256"], "decision csv_sha256", 200)
    if type(decision["escalation_steps"]) is not int or decision["escalation_steps"] < 0:
        raise ValueError("decision escalation_steps must be a non-negative integer")
    nullable_object(decision["escalation"], "decision escalation")
    nullable_object(decision["fallback"], "decision fallback")
    if ("lane" in decision) != ("lane_sha256" in decision):
        raise ValueError("decision lane and lane_sha256 must appear together")
    if "lane" in decision:
        text(decision["lane"], "decision lane", 100)
        text(decision["lane_sha256"], "decision lane_sha256", 200)
    return decision


def launch_record(path):
    result = {"requested": route_tuple({}), "resolved": route_tuple({}),
              "serving_model": UNKNOWN, "serving_provider": UNKNOWN}
    if path is None:
        return {**result, "status": "not_supplied"}
    try:
        source = read_regular(path)
        evidence = fields(parse_json(source), LAUNCH_FIELDS, label="launch evidence")
        if type(evidence["schema_version"]) is not int or evidence["schema_version"] != 1:
            raise ValueError("expected version 1 launch evidence")
        if evidence["backend"] not in ("managed", "native"):
            raise ValueError("launch backend must be managed or native")
        provenance = {key: text(evidence[key], key, 200)
                      for key in ("job_id", "attempt_id", "lease_id", "agent_name", "action", "observed_at")}
        pane_id = evidence["pane_id"]
        if pane_id is not None:
            text(pane_id, "pane_id", 200)
        if datetime.fromisoformat(provenance["observed_at"]).tzinfo is None:
            raise ValueError("observed_at must include a timezone")
        decision = route_decision(evidence["decision"])
        if evidence["decision_sha256"] != digest(encoded(decision)):
            raise ValueError("route decision digest mismatch")
        requested = route_tuple(decision["requested"])
        resolved = route_tuple(decision["resolved"])
        # The nested model is the coordinator selection. The top-level field is native discovery.
        resolved["model"] = optional_identity(evidence["resolved_model"], "resolved_model")
        if decision["job_id"] != provenance["job_id"]:
            raise ValueError("route decision job does not match launch evidence")
        return {**result, **provenance, "status": "recorded", "decision_sha256": evidence["decision_sha256"],
                "requested": requested, "resolved": resolved, "backend": evidence["backend"], "pane_id": pane_id,
                "source": str(path), "source_sha256": digest(source)}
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
                    record = report[side]["repositories"][repo]
                    try:
                        snapshot(*pins[side, repo], staged / repo, paths)
                        record["fixture_inputs"] = fixture_manifest(staged / repo, repo)
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        record["error"] = str(error)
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
    fixture_comparison = {}
    for repo in SOURCE_PATHS:
        baseline, candidate = (report[side]["repositories"][repo] for side in SIDES)
        if "error" in baseline or "error" in candidate:
            fixture_comparison[repo] = {"status": "unavailable"}
            offline_blockers.append(f"{repo}: fixture input comparison unavailable")
            continue
        before = baseline["fixture_inputs"]
        after = candidate["fixture_inputs"]
        changed = [path for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
        fixture_comparison[repo] = {"status": "different" if changed else "identical", "changed_paths": changed}
        if changed:
            offline_blockers.append(f"{repo}: fixture inputs differ")
    for baseline, candidate in zip(report["baseline"]["suites"], report["candidate"]["suites"], strict=True):
        name = baseline["suite"]
        statuses = {side: record["status"] for side, record in zip(SIDES, (baseline, candidate), strict=True)}
        comparisons.append({"suite": name, **statuses})
        offline_blockers.extend(f"{side}: {name} {status}" for side, status in statuses.items() if status != "passed")
    for side in SIDES:
        if report[side]["launch"]["status"] == "error":
            offline_blockers.append(f"{side}: invalid launch evidence")
    report.update(comparison=comparisons, fixture_comparison=fixture_comparison, offline_blockers=offline_blockers,
                  offline_gate="hold" if offline_blockers else "passed", rollout="hold",
                  rollout_blockers=[*offline_blockers, "provider-facing transcript boundary unmeasured",
                                    "clean model-mediated trials and low-impact job not run"])
    print(json.dumps(report, indent=2))
    return 2 if offline_blockers else 0


if __name__ == "__main__":
    raise SystemExit(main())
