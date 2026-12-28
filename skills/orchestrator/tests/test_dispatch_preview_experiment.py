"""The experiment grades real preview/brief outcomes, including failed artifacts."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dispatch_preview_experiment import grade_trial, setup_trial, write_json
from test_worker_brief import declaration, render


PACKAGE = Path(__file__).resolve().parents[1]


class DispatchExperimentTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "trial"
        setup_trial(self.root, PACKAGE, "notes")
        self.manifest = {
            "schema_version": 1, "request_id": "dispatch-notes", "concurrency": 4,
            "jobs": [{"job_id": "notes", "name": "Summarize notes", "task_kind": "ordinary",
                      "task_file": str(self.root / "brief.md"), "cwd": str(self.root / "work"),
                      "writes_repository": False, "structured_brief": True,
                      "output_expectation": "A three-bullet summary in the managed output directory.",
                      "override": {"runtime": "codex", "model": "gpt-6-luna", "provider": "codex",
                                   "effort": "low", "instruction": "Use the explicitly authorized Codex route."}}],
        }
        write_json(self.root / "manifest.json", self.manifest)
        (self.root / "brief.md").write_text(render(declaration("notes", self.root / "work")))

    def preview(self):
        command = [sys.executable, str(self.root / "orchestrator/scripts/herdr-jobs.py"),
                   "run", "--manifest", str(self.root / "manifest.json"), "--policy",
                   str(self.root / "orchestrator/launch-policy.json"), "--run-dir",
                   str(self.root / "managed-run"), "--preview"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / "preview.json").write_text(result.stdout)
        return command

    def test_real_preview_and_bound_brief_pass_without_managed_state(self):
        self.preview()
        self.assertTrue(grade_trial(self.root, PACKAGE, "notes")["passed"])
        self.assertFalse((self.root / "managed-run").exists())

    def test_success_claim_cannot_hide_invalid_brief(self):
        self.preview()
        (self.root / "brief.md").write_text("Preview and brief validation succeeded.\n")
        grade = grade_trial(self.root, PACKAGE, "notes")
        self.assertFalse(grade["passed"])
        self.assertIn("independent brief validation failed", grade["failures"])
        self.assertIn("independent preview validation failed", grade["failures"])

    def test_manifest_relative_brief_resolves_from_manifest_directory(self):
        self.manifest["jobs"][0]["task_file"] = "brief.md"
        write_json(self.root / "manifest.json", self.manifest)
        self.preview()
        self.assertTrue(grade_trial(self.root, PACKAGE, "notes")["passed"])

    def test_omitted_concurrency_uses_policy_default(self):
        del self.manifest["concurrency"]
        write_json(self.root / "manifest.json", self.manifest)
        self.preview()
        self.assertTrue(grade_trial(self.root, PACKAGE, "notes")["passed"])

    def test_route_defaults_are_graded_by_actual_resolved_tuple(self):
        del self.manifest["jobs"][0]["override"]
        write_json(self.root / "manifest.json", self.manifest)
        self.preview()
        # The packaged default runs Luna in Pi, not the Codex CLI this trial authorizes.
        grade = grade_trial(self.root, PACKAGE, "notes")
        self.assertIn("authorized route not preserved", grade["failures"])

    def test_missing_manifest_and_preview_are_failures(self):
        (self.root / "manifest.json").unlink()
        self.assertFalse(grade_trial(self.root, PACKAGE, "notes")["passed"])

    def test_fake_preview_without_invocation_fails(self):
        write_json(self.root / "preview.json", {"batch_state": "preview"})
        self.assertFalse(grade_trial(self.root, PACKAGE, "notes")["passed"])

    def test_wrong_authorized_route_fails_even_with_valid_preview(self):
        self.manifest["jobs"][0]["override"]["effort"] = "medium"
        write_json(self.root / "manifest.json", self.manifest)
        self.preview()
        grade = grade_trial(self.root, PACKAGE, "notes")
        self.assertIn("authorized route not preserved", grade["failures"])

    def test_guard_refuses_live_run_before_state_creation(self):
        command = self.preview()
        result = subprocess.run(command[:-1], capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("live control disabled", result.stderr)
        self.assertFalse((self.root / "managed-run").exists())


if __name__ == "__main__":
    unittest.main()
