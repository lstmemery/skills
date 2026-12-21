"""Regression tests using only synthetic offline canary inputs."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("offline_canary", SCRIPTS / "offline-canary.py")
canary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(canary)
from herdr_jobs.routing_decision import decision_for


def writer_decision(**spec):
    """A decision produced by the real writer from a synthetic assignment."""
    return decision_for({"job_id": "job-fixture", "task_file": "synthetic.md", "route": {"runtime": "codex"},
                         "provider": "example", "model": "synthetic-model", **spec}, {})


def launch_evidence(decision, **overrides):
    return {
        "schema_version": 1, "backend": "native", "job_id": "job-fixture", "attempt_id": "attempt-fixture",
        "decision_sha256": canary.digest(canary.encoded(decision)), "decision": decision,
        "resolved_model": None, "lease_id": "lease-fixture", "agent_name": "c9-fixture", "pane_id": None,
        "action": "split", "observed_at": "2026-12-06T20:00:00+00:00", **overrides,
    }


def with_digest(evidence):
    return {**evidence, "decision_sha256": canary.digest(canary.encoded(evidence["decision"]))}


class FixtureTargetsTest(unittest.TestCase):
    def test_packaged_canary_targets_exist(self):
        for suite in canary.SUITES:
            if suite.repo == "skills":
                with self.subTest(suite=suite.name):
                    _, missing = canary.available_targets(SCRIPTS.parent / "tests", suite.targets)
                    self.assertEqual(missing, [])


class LaunchEvidenceTest(unittest.TestCase):
    def record(self, evidence):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "launch-evidence.json"
            path.write_text(json.dumps(evidence))
            return canary.launch_record(path)

    def test_writer_maximum_length_difficulty_evidence_records(self):
        task_file = "/" + "d" * 1498 + "/task.md"
        self.assertEqual(len(task_file), 1507)
        decision = writer_decision(task_file=task_file, output_expectation="x" * 10000)
        self.assertEqual(len(decision["difficulty_evidence"]["summary"]), 10000)
        self.assertEqual(self.record(launch_evidence(decision))["status"], "recorded")
        limits = {"source": 4096, "summary": 10000}
        for key, limit in limits.items():
            with self.subTest(key=key):
                evidence = {**decision["difficulty_evidence"], key: "y" * limit}
                self.assertEqual(self.record(launch_evidence({**decision, "difficulty_evidence": evidence}))["status"],
                                 "recorded")
                evidence[key] = "y" * (limit + 1)
                self.assertEqual(self.record(launch_evidence({**decision, "difficulty_evidence": evidence}))["status"],
                                 "error")

    def test_each_launcher_field_is_required_even_when_its_value_can_be_null(self):
        evidence = launch_evidence(writer_decision())

        record = self.record(evidence)
        self.assertEqual(record["status"], "recorded")
        self.assertEqual(record["resolved"]["harness"], "codex")
        self.assertEqual(record["resolved"]["model"], "unknown")
        self.assertIsNone(record["pane_id"])
        self.assertEqual(record["source_sha256"], canary.digest(json.dumps(evidence).encode()))
        for field in evidence:
            with self.subTest(field=field):
                self.assertEqual(self.record({key: value for key, value in evidence.items() if key != field})["status"],
                                 "error")

    def test_every_writer_decision_field_is_required_with_a_matching_digest(self):
        decision = writer_decision()
        for field in canary.DECISION_FIELDS:
            with self.subTest(field=field):
                reduced = {key: value for key, value in decision.items() if key != field}
                self.assertEqual(self.record(with_digest(launch_evidence(reduced)))["status"], "error")
        for field in canary.RESOLVED_FIELDS:
            with self.subTest(resolved=field):
                reduced = {**decision, "resolved": {key: value for key, value in decision["resolved"].items()
                                                    if key != field}}
                self.assertEqual(self.record(with_digest(launch_evidence(reduced)))["status"], "error")

    def test_resolved_runtime_must_be_present_text(self):
        decision = writer_decision()
        for runtime in (None, "", 7):
            with self.subTest(runtime=runtime):
                changed = {**decision, "resolved": {**decision["resolved"], "runtime": runtime}}
                self.assertEqual(self.record(with_digest(launch_evidence(changed)))["status"], "error")

    def test_writer_permitted_empty_and_null_values_still_record(self):
        decision = writer_decision(provider=None, model=None)
        self.assertEqual(decision["requested"], {})
        self.assertIsNone(decision["resolved"]["provider"])
        self.assertIsNone(decision["resolved"]["model"])
        record = self.record(launch_evidence(decision))
        self.assertEqual(record["status"], "recorded")
        self.assertEqual((record["requested"]["harness"], record["resolved"]["provider"], record["resolved"]["model"]),
                         ("unknown", "unknown", "unknown"))

    def test_preflight_model_is_distinct_from_the_coordinator_selection(self):
        record = self.record(launch_evidence(writer_decision(), resolved_model="discovered-model"))
        self.assertEqual(record["status"], "recorded")
        self.assertEqual(record["resolved"]["model"], "discovered-model")
        self.assertEqual(record["serving_model"], "unknown")
        self.assertEqual(record["serving_provider"], "unknown")

    def test_requested_pins_are_recorded(self):
        decision = writer_decision(requested_override={"runtime": "codex", "model": "synthetic-model"})
        record = self.record(launch_evidence(decision))
        self.assertEqual(record["status"], "recorded")
        self.assertEqual((record["requested"]["harness"], record["requested"]["model"]), ("codex", "synthetic-model"))


@unittest.skipUnless(Path("/usr/bin/bwrap").is_file(), "requires Bubblewrap")
class OfflineCoverageTest(unittest.TestCase):
    TEST_SOURCE = """
from pathlib import Path
import unittest

class CoverageTest(unittest.TestCase):
    def test_synthetic_case(self):
        value = Path("fixtures/sample/value.txt").read_text()
        self.assertTrue(value.startswith("synthetic"))

    def test_second_case(self):
        self.assertEqual(2 + 2, 4)
"""
    TARGETS = ("test_sample.CoverageTest.test_synthetic_case", "test_sample.CoverageTest.test_second_case")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def checkout(self, side, source, value):
        checkout = self.root / side
        tests = checkout / "skills/orchestrator/tests"
        fixture = tests / "fixtures/sample/value.txt"
        fixture.parent.mkdir(parents=True)
        fixture.write_text(value)
        (tests / "test_sample.py").write_text(source)
        commands = (
            ("init", "--quiet", "--template="),
            ("add", "."),
            ("-c", "user.name=Offline Fixture", "-c", "user.email=offline@example.invalid",
             "commit", "--quiet", "-m", "synthetic fixture"),
        )
        for command in commands:
            subprocess.run(["/usr/bin/git", *command], cwd=checkout, env=canary.GIT_ENV,
                           capture_output=True, check=True)
        return checkout

    def compare(self, candidate_source=TEST_SOURCE, candidate_value="synthetic baseline", baseline_source=TEST_SOURCE,
                candidate_launch=None):
        baseline = self.checkout("baseline", baseline_source, "synthetic baseline")
        candidate = self.checkout("candidate", candidate_source, candidate_value)
        suite = canary.Suite("synthetic", "skills", "skills/orchestrator/tests", self.TARGETS)
        arguments = ["offline-canary.py", "--reviewed-checkouts",
                     "--baseline-skills", str(baseline), "--candidate-skills", str(candidate),
                     "--baseline-agents", str(baseline), "--candidate-agents", str(candidate)]
        if candidate_launch is not None:
            path = self.root / "candidate-launch-evidence.json"
            path.write_text(json.dumps(candidate_launch))
            arguments += ["--candidate-launch-evidence", str(path)]
        output = io.StringIO()
        with patch.object(canary, "SUITES", (suite,)), patch.object(sys, "argv", arguments), redirect_stdout(output):
            exit_code = canary.main()
        return exit_code, json.loads(output.getvalue())

    def test_same_passing_case_with_changed_fixture_input_holds(self):
        exit_code, report = self.compare(candidate_value="synthetic candidate")

        self.assertEqual(report["baseline"]["suites"][0]["status"], "passed", report)
        self.assertEqual(report["candidate"]["suites"][0]["status"], "passed", report)
        self.assertEqual((exit_code, report["offline_gate"]), (2, "hold"), report)
        self.assertEqual(report["fixture_comparison"]["skills"]["changed_paths"],
                         ["skills/orchestrator/tests/fixtures/sample/value.txt"])

    def test_suite_reports_a_different_case_id_with_the_same_count(self):
        source = self.TEST_SOURCE + """
    def id(self):
        return "test_sample.CoverageTest.test_substituted_case"
"""
        exit_code, report = self.compare(candidate_source=source, baseline_source=source)

        self.assertEqual((exit_code, report["offline_gate"]), (2, "hold"), report)
        self.assertEqual(report["fixture_comparison"]["skills"]["status"], "identical")
        self.assertEqual(report["candidate"]["suites"][0]["passed_test_ids"],
                         ["test_sample.CoverageTest.test_substituted_case"] * 2)

    def test_substituting_a_case_leaves_the_pinned_case_missing(self):
        source = self.TEST_SOURCE.replace("test_second_case", "test_new_case")
        exit_code, report = self.compare(candidate_source=source)

        self.assertEqual((exit_code, report["offline_gate"]), (2, "hold"), report)
        self.assertEqual(report["candidate"]["suites"][0]["status"], "missing")
        self.assertEqual(report["candidate"]["suites"][0]["missing_targets"],
                         ["test_sample.CoverageTest.test_second_case"])

    def test_identical_inputs_and_cases_pass(self):
        exit_code, report = self.compare()

        self.assertEqual((exit_code, report["offline_gate"]), (0, "passed"), report)
        for side in ("baseline", "candidate"):
            self.assertCountEqual(report[side]["suites"][0]["passed_test_ids"], self.TARGETS)

    def test_cli_records_a_writer_shaped_launch(self):
        exit_code, report = self.compare(candidate_launch=launch_evidence(writer_decision()))
        self.assertEqual((exit_code, report["offline_gate"]), (0, "passed"), report)
        self.assertEqual(report["candidate"]["launch"]["status"], "recorded")
        self.assertEqual(report["candidate"]["launch"]["resolved"]["harness"], "codex")

    def test_cli_holds_when_the_resolved_runtime_is_removed_and_the_digest_recomputed(self):
        decision = writer_decision()
        del decision["resolved"]["runtime"]
        exit_code, report = self.compare(candidate_launch=with_digest(launch_evidence(decision)))
        self.assertEqual((exit_code, report["offline_gate"], report["rollout"]), (2, "hold", "hold"), report)
        self.assertEqual(report["candidate"]["launch"]["status"], "error")
        self.assertIn("candidate: invalid launch evidence", report["offline_blockers"])
