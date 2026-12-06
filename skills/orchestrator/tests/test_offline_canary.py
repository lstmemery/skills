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


class LaunchEvidenceTest(unittest.TestCase):
    def test_each_launcher_field_is_required_even_when_its_value_can_be_null(self):
        decision = {
            "job_id": "job-fixture",
            "requested": {},
            "resolved": {"runtime": "codex", "model": "test-model"},
        }
        evidence = {
            "schema_version": 1,
            "backend": "native",
            "job_id": "job-fixture",
            "attempt_id": "attempt-fixture",
            "decision_sha256": canary.digest(canary.encoded(decision)),
            "decision": decision,
            "resolved_model": None,
            "lease_id": "lease-fixture",
            "agent_name": "c9-fixture",
            "pane_id": None,
            "action": "split",
            "observed_at": "2026-12-06T20:00:00+00:00",
        }

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "launch-evidence.json"
            path.write_text(json.dumps(evidence))
            record = canary.launch_record(path)
            self.assertEqual(record["status"], "recorded")
            self.assertEqual(record["resolved"]["model"], "unknown")
            self.assertIsNone(record["pane_id"])
            self.assertEqual(record["source_sha256"], canary.digest(path.read_bytes()))
            for field in evidence:
                with self.subTest(field=field):
                    path.write_text(json.dumps({key: value for key, value in evidence.items() if key != field}))
                    self.assertEqual(canary.launch_record(path)["status"], "error")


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

    def compare(self, candidate_source=TEST_SOURCE, candidate_value="synthetic baseline", baseline_source=TEST_SOURCE):
        baseline = self.checkout("baseline", baseline_source, "synthetic baseline")
        candidate = self.checkout("candidate", candidate_source, candidate_value)
        suite = canary.Suite("synthetic", "skills", "skills/orchestrator/tests", self.TARGETS)
        arguments = ["offline-canary.py", "--reviewed-checkouts",
                     "--baseline-skills", str(baseline), "--candidate-skills", str(candidate),
                     "--baseline-agents", str(baseline), "--candidate-agents", str(candidate)]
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
