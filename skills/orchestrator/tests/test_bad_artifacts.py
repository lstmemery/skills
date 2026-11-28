"""Reject deliberately bad worker artifacts, each with a named reason (ticket 1475).

A consequential worker claim is accepted on a reproduced outcome, not because
"a different model reviewed it". Each test feeds one bad artifact from
tests/fixtures/bad-artifacts/ to the orchestrator's real validation, closeout,
preflight, or finish path, offline, and asserts the rejection names its cause.

Cases (one test method each, none sharing a fixture):

1. Faked review: ~1 KB of verdict prose with no review-evidence.json, no done.json,
   and no capture of real SHAs. `worker-records.py validate-review` refuses it.
2. Missing or mismatched result.json: `validate-result` names a missing file, a wrong
   task_id, and a wrong assignment_revision; `integration-preflight.py` blocks a
   candidate whose recorded head is not the head `git rev-parse` gives for the branch.
3. Silently dead worker: rostered in workers.json with no result.json and no
   disposition.json. `check-closeout` refuses and names the task; a managed job
   whose pane finished without a receipt is not finished by `herdr-jobs finish`.
4. Unproven capability-gap claim. A claim is declared, never inferred from prose: an
   `unresolved` item or the `summary` starting "Capability gap" (case-insensitive;
   dash, missing colon, plural, and a leading bullet accepted; `^\\W*capability[ -]gaps?\\b`)
   in any non-ready outcome (blocked, partial, failed). Free text is not scanned: a
   first rule matched phrases like "Cannot access" (permission denials), "no network
   calls were made", and "no network access attempted, per brief", all legitimate.
   Workers are told the form in the generated result schema. Proof (a heuristic, not
   verification; no schema change): two `checks[]` entries whose `name` starts with
   "attempt", `status` is `failed`, and `evidence` holds the observed output.
   Otherwise `validate-result` rejects with "capability gap ... lacks two logged
   attempts".
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE.parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from compatibility.fixture_builders import review_bundle

FIXTURES = PACKAGE / "tests/fixtures/bad-artifacts"
WORKER_RECORDS = PACKAGE / "scripts/worker-records.py"
PREFLIGHT = PACKAGE / "scripts/integration-preflight.py"


def run(*argv, **kwargs):
    return subprocess.run([sys.executable, "-B", *map(str, argv)], capture_output=True,
                          text=True, timeout=30, **kwargs)


class BadArtifactTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def validate_result(self, source, task_id="task-1", revision=1, *flags):
        return run(WORKER_RECORDS, "validate-result", source, "--task-id", task_id,
                   "--revision", revision, *flags)

    def fixture_result(self, name):
        return FIXTURES / "results" / f"{name}.json"

    def assertRejected(self, process, *reasons):
        self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
        for reason in reasons:
            self.assertIn(reason, process.stderr)


class FakedReviewTest(BadArtifactTest):
    def validate_review(self, review):
        return run(WORKER_RECORDS, "validate-review", review, "--kind", "full",
                   "--task-id", "task-1", "--author-identity", "coder-1",
                   "--reviewer-identity", "reviewer-1")

    def test_prose_only_review_is_rejected_for_missing_evidence_sidecar(self):
        review = self.root / "review"
        shutil.copytree(FIXTURES / "faked-review/review", review)
        self.assertGreater((review / "review.md").stat().st_size, 700)

        process = self.validate_review(review)

        self.assertRejected(process, "review-evidence.json")
        self.assertNotIn("VALID REVIEW", process.stdout)

    def test_prose_with_sidecars_but_no_capture_of_real_shas_is_rejected(self):
        review, evidence = review_bundle(self.root, "empty")
        self.assertEqual(self.validate_review(review).returncode, 0)
        shutil.rmtree(review / "capture")
        shutil.copy(FIXTURES / "faked-review/review/review.md", review / "review.md")

        process = self.validate_review(review)

        self.assertRejected(process, "capture")
        self.assertNotIn("VALID REVIEW", process.stdout)


class ResultJsonTest(BadArtifactTest):
    def test_missing_result_json_names_the_missing_file(self):
        process = self.validate_result(self.root / "worker/result.json")

        self.assertRejected(process, "missing result.json at", "worker/result.json")

    def test_wrong_task_id_is_rejected(self):
        process = self.validate_result(self.fixture_result("wrong-task-id"))

        self.assertRejected(process, "task_id mismatch", "'task-1'", "'task-other'")

    def test_wrong_assignment_revision_is_rejected(self):
        process = self.validate_result(self.fixture_result("wrong-assignment-revision"))

        self.assertRejected(process, "assignment_revision mismatch", "expected 1", "got 2")

    def test_the_matching_fixture_is_accepted(self):
        process = self.validate_result(self.fixture_result("valid-candidate"), "task-1", 1,
                                       "--repository-changes")

        self.assertEqual(process.returncode, 0, process.stderr)


class CandidateHeadTest(BadArtifactTest):
    def git(self, *args):
        environment = {**os.environ, "GIT_AUTHOR_NAME": "Offline", "GIT_COMMITTER_NAME": "Offline",
                       "GIT_AUTHOR_EMAIL": "offline@example.invalid",
                       "GIT_COMMITTER_EMAIL": "offline@example.invalid"}
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                              env=environment).stdout.strip()

    def test_result_head_that_is_not_the_worktree_head_blocks_the_candidate(self):
        repo = self.root / "repo"
        run_dir = self.root / "run"
        (run_dir / "task-1").mkdir(parents=True)
        self.git("init", "-q", "-b", "main", str(repo))
        (repo / "README.md").write_text("base\n")
        self.git("-C", str(repo), "add", "README.md")
        self.git("-C", str(repo), "commit", "-qm", "base")
        base = self.git("-C", str(repo), "rev-parse", "HEAD")
        self.git("-C", str(repo), "switch", "-qc", "orch/task-1")
        (repo / "README.md").write_text("candidate\n")
        self.git("-C", str(repo), "commit", "-qam", "candidate")
        head = self.git("-C", str(repo), "rev-parse", "HEAD")
        self.git("-C", str(repo), "switch", "-q", "main")
        result = json.loads(self.fixture_result("candidate-head-not-in-worktree").read_text())
        self.assertNotEqual(result["candidate"]["head"], head)
        result["candidate"]["base"] = base
        (run_dir / "task-1/result.json").write_text(json.dumps(result))
        (run_dir / "workers.txt").write_text("task-1 coder-1 w1:p1 codex test-model max working\n")

        process = run(PREFLIGHT, "--repo", repo, "--target", "main", "--run-dir", run_dir,
                      "--candidate", "orch/task-1")

        self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["outcome"], "blocked")
        self.assertIn(f"expected one worker result for candidate head {head}, found 0",
                      report["issues"][0]["issues"][0])


class SilentDeathTest(BadArtifactTest):
    def test_rostered_worker_without_result_or_disposition_blocks_closeout(self):
        run_dir = self.root / "run"
        shutil.copytree(FIXTURES / "silent-death", run_dir)
        self.assertEqual(sorted(path.name for path in (run_dir / "worker-a").iterdir()), ["brief.md"])

        process = run(WORKER_RECORDS, "check-closeout", run_dir)

        self.assertRejected(process, "CLOSEOUT INCOMPLETE", "worker 'task-1' revision 1",
                            "missing disposition.json")
        self.assertNotIn("CLOSEOUT COMPLETE", process.stdout)

    def test_finish_refuses_a_managed_job_whose_pane_ended_without_a_receipt(self):
        import test_jobs  # Reuse the offline fake-host harness without inheriting its tests.

        harness = test_jobs.JobsTest("test_finish_refuses_an_unsettled_pane_and_keeps_it_open")
        harness.setUp()
        self.addCleanup(harness.temporary.cleanup)
        manifest = json.loads(harness.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-dead", "assignment_revision": 1}
        harness.manifest.write_text(json.dumps(manifest))
        harness.configure(jobs={"job0": "missing"})
        harness.call()
        output = Path(harness.state()["jobs"][0]["host_output"])
        self.assertFalse((output / "receipt.json").exists())
        self.assertFalse((output / "disposition.json").exists())

        code, result = harness.call("finish")

        self.assertNotEqual(code, 0, result)
        self.assertFalse(result["finish_complete"], result)
        self.assertFalse(any(event["action"] == "workspace_close" for event in harness.events()))
        self.assertFalse((output / "disposition.json").exists())
        self.assertIn("worker is not settled with a collected receipt",
                      result["finish"]["jobs"]["job0"]["issue"])


class CapabilityGapTest(BadArtifactTest):
    def check(self, name):
        return self.validate_result(self.fixture_result(name))

    def check_blocked(self, summary, unresolved, outcome="blocked"):
        record = json.loads(self.fixture_result("blocked-decision-needed").read_text())
        record.update(outcome=outcome, summary=summary, unresolved=[unresolved])
        path = self.root / "result.json"
        path.write_text(json.dumps(record))
        return self.validate_result(path)

    def test_no_network_claim_without_logged_attempts_is_rejected(self):
        process = self.check("blocked-capability-claim-no-attempts")

        self.assertRejected(process, "capability gap", "lacks two logged attempts", "found 0")

    def test_no_network_claim_with_one_attempt_is_still_rejected(self):
        process = self.check("blocked-capability-claim-one-attempt")

        self.assertRejected(process, "capability gap", "lacks two logged attempts", "found 1")

    def test_two_failed_attempts_with_evidence_prove_the_claim(self):
        process = self.check("blocked-capability-claim-two-attempts")

        self.assertEqual(process.returncode, 0, process.stderr)

    def test_declared_gap_is_rejected_for_every_non_ready_outcome(self):
        for outcome in ("blocked", "partial", "failed"):
            with self.subTest(outcome=outcome):
                process = self.check(f"{outcome}-declared-gap-no-attempts")
                self.assertRejected(process, f"{outcome} result claims a capability gap",
                                    "lacks two logged attempts")

    def test_passing_environment_note_in_a_partial_result_is_not_a_claim(self):
        process = self.check_blocked(
            "Round 2 is committed; the live run remains open.",
            "Assumption not verified in source (no network access).", outcome="partial")

        self.assertEqual(process.returncode, 0, process.stderr)

    def test_declaration_variants_are_all_rejected_without_attempts(self):
        variants = {
            "dash": ("Done for now.", "Capability gap - no network"),
            "no colon": ("Done for now.", "capability gap no network"),
            "plural": ("Done for now.", "Capability gaps: no network"),
            "bullet": ("Done for now.", "- Capability gap: no network"),
            "upper case": ("Done for now.", "CAPABILITY-GAP: no network"),
            "summary": ("Capability gap: the archive host is unreachable.", "Matt must supply the archive."),
        }
        for name, (summary, unresolved) in variants.items():
            with self.subTest(name):
                process = self.check_blocked(summary, unresolved)
                self.assertRejected(process, "capability gap", "lacks two logged attempts")

    def test_a_word_that_merely_starts_like_the_declaration_is_not_one(self):
        process = self.check_blocked("Done for now.", "Capabilities of the jail were not probed.")

        self.assertEqual(process.returncode, 0, process.stderr)

    # Regression: legitimate blocked results the first, prose-scanning rule rejected.
    def assertLegitimate(self, summary, unresolved):
        process = self.check_blocked(summary, unresolved)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_decision_with_no_network_calls_note_is_accepted(self):
        self.assertLegitimate("Needs a decision on which disk to wipe.",
                              "Matt's decision; no network calls were made, as the brief required.")

    def test_decision_worked_without_network_is_accepted(self):
        self.assertLegitimate("Decision needed: keep 30 or 90 days?",
                              "Worked offline without network per brief.")

    def test_permission_denied_cannot_access_is_accepted(self):
        self.assertLegitimate("Permission denied writing ~/.config/x; stopped per stop_rules.",
                              "Cannot access ~/.config/x: permission denied; Matt must grant write access.")

    def test_protected_path_unable_to_access_is_accepted(self):
        self.assertLegitimate("Stopped at a protected path.",
                              "Unable to access keys/ because it is a protected path; needs an override from Matt.")

    def test_merge_conflict_could_not_resolve_is_accepted(self):
        self.assertLegitimate("Merge conflict needs a design choice.",
                              "Could not resolve the merge conflict in SKILL.md without a design choice from Matt.")

    def test_spec_conflict_no_tools_may_is_accepted(self):
        self.assertLegitimate("Spec conflict.",
                              "The brief says no tools may write to /work while the spec requires a file there; which wins?")

    def test_protected_path_with_no_network_access_attempted_is_accepted(self):
        self.assertLegitimate("Blocked: protected path keys/ requested; no network access attempted, per brief.",
                              "Override needed.")

    def test_decision_with_no_network_access_needed_is_accepted(self):
        self.assertLegitimate("Blocked on Matt's decision; no network access was needed for this read-only task.",
                              "Choose A or B; no internet access is required either way.")

    def test_command_not_installed_stated_with_a_decision_is_accepted(self):
        self.assertLegitimate("Blocked on a time gate and an owner choice.",
                              "The omp-train command is unavailable in this shell; the owner must choose the window.")

    def test_blocked_decision_without_a_capability_claim_is_unaffected(self):
        process = self.check("blocked-decision-needed")

        self.assertEqual(process.returncode, 0, process.stderr)


if __name__ == "__main__":
    unittest.main()
