import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR.parents[1] / "tests"))
from compatibility.fixture_builders import review_evidence
CLI = SKILL_DIR / "scripts" / "integration-preflight.py"
CAPTURE_CLI = SKILL_DIR.parent / "code-review" / "scripts" / "capture.py"
PREFLIGHT_SPEC = importlib.util.spec_from_file_location("integration_preflight", CLI)
PREFLIGHT = importlib.util.module_from_spec(PREFLIGHT_SPEC)
PREFLIGHT_SPEC.loader.exec_module(PREFLIGHT)
from herdr_jobs.engine import Engine
from herdr_jobs.managed_preflight import expand_capture_bundles
from herdr_jobs.review_evidence import ReviewEvidenceError
from herdr_jobs.records import save


class IntegrationPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.task_dir = self.run_dir / "task-1"
        self.task_dir.mkdir()
        self.git("init", "-b", "main", str(self.repo))
        self.git("-C", str(self.repo), "config", "user.name", "Synthetic Worker")
        self.git("-C", str(self.repo), "config", "user.email", "worker@example.invalid")
        (self.repo / "README.md").write_text("base\n")
        self.git("-C", str(self.repo), "add", "README.md")
        self.git("-C", str(self.repo), "commit", "-m", "base")
        self.base = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "switch", "-c", "orch/task-1")
        (self.repo / "README.md").write_text("candidate\n")
        self.git("-C", str(self.repo), "commit", "-am", "candidate")
        self.head = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "switch", "main")
        self.write_result()
        self.write_workers()

    def git(self, *args):
        environment = os.environ.copy()
        environment.update(
            GIT_AUTHOR_NAME="Synthetic Worker",
            GIT_AUTHOR_EMAIL="worker@example.invalid",
            GIT_COMMITTER_NAME="Synthetic Worker",
            GIT_COMMITTER_EMAIL="worker@example.invalid",
        )
        result = subprocess.run(
            ["git", *args],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
        )
        return result.stdout.strip()

    def write_result(self, *, base=None, head=None):
        result = {
            "task_id": "task-1",
            "outcome": "ready",
            "candidate": {
                "repo": "synthetic/repo",
                "branch": "orch/task-1",
                "base": base or self.base,
                "head": head or self.head,
            },
        }
        (self.task_dir / "result.json").write_text(json.dumps(result) + "\n")

    def test_approved_fast_forward_needs_no_worker_roster_or_review_bundle(self):
        shutil.rmtree(self.task_dir)
        (self.run_dir / "workers.txt").unlink()
        result = subprocess.run([sys.executable, str(CLI), "--repo", str(self.repo),
                                 "--target", "main", "--run-dir", str(self.run_dir),
                                 "--candidate", f"orch/task-1={self.head}",
                                 "--approved-instruction", "Merge this reviewed README change."],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        self.assertEqual(report["outcome"], "ready")
        self.assertEqual(report["target_head"], self.base)
        self.assertEqual(report["candidates"][0]["head"], self.head)
        self.assertEqual(self.git("-C", str(self.repo), "rev-parse", "HEAD"), self.base)

    def test_approved_fast_forward_preserves_dirty_divergent_and_secret_guards(self):
        command = [sys.executable, str(CLI), "--repo", str(self.repo), "--target", "main",
                   "--run-dir", str(self.run_dir), "--candidate", "orch/task-1",
                   "--approved-instruction", "Merge the approved candidate."]
        (self.repo / "untracked.txt").write_text("preserve\n")
        dirty = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(dirty.returncode, 0)
        self.assertIn("clean checkout", dirty.stderr)
        (self.repo / "untracked.txt").unlink()
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        (self.repo / "credential.txt").write_text("ghp_" + "A1b2C3d4" * 5)
        self.git("-C", str(self.repo), "add", "credential.txt")
        self.git("-C", str(self.repo), "commit", "-m", "synthetic credential fixture")
        self.git("-C", str(self.repo), "switch", "main")
        secret = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(secret.returncode, 0)
        self.assertIn("secret screening refused", secret.stderr)
        self.assertNotIn("A1b2C3d4", secret.stdout + secret.stderr)
        (self.repo / "main-only.txt").write_text("target changed\n")
        self.git("-C", str(self.repo), "add", "main-only.txt")
        self.git("-C", str(self.repo), "commit", "-m", "target divergence")
        divergent = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(divergent.returncode, 0)
        self.assertIn("no target divergence", divergent.stderr)
        self.assertFalse((self.run_dir / "integration-preflight").exists())

    def test_approved_fast_forward_checks_target_checkout_when_called_from_linked_worktree(self):
        linked = self.root / "linked"
        self.git("-C", str(self.repo), "worktree", "add", "--detach", str(linked), self.head)
        (self.repo / "untracked.txt").write_text("preserve target work\n")
        result = subprocess.run([sys.executable, str(CLI), "--repo", str(linked),
                                 "--target", "main", "--run-dir", str(self.run_dir),
                                 "--candidate", "orch/task-1", "--approved-instruction", "Merge this candidate."],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("clean checkout", result.stderr)
        self.assertFalse((self.run_dir / "integration-preflight").exists())
        self.assertEqual((self.repo / "untracked.txt").read_text(), "preserve target work\n")

    def test_managed_capture_expansion_accepts_real_worker_bundle(self):
        bundle = SKILL_DIR / "tests/fixtures/integration-preflight/real-worker-capture.tar"

        expanded = expand_capture_bundles({"review/capture.tar": bundle.read_bytes()})

        self.assertNotIn("review/capture.tar", expanded)
        self.assertIn("review/capture/manifest.json", expanded)
        self.assertIn("review/capture/COMPLETE", expanded)
        self.assertIn("review/capture/diff.patch", expanded)
        self.assertIn("review/capture/commits.txt", expanded)
        self.assertIn("review-r1/capture/manifest.json", expanded)
        self.assertGreater(len(expanded), 600)

    def test_managed_capture_expansion_enforces_payload_size_limit(self):
        payload = b"x" * (16 * 1024 * 1024 + 1)
        bundle = io.BytesIO()
        member = tarfile.TarInfo("review/capture/diff.patch")
        member.size = len(payload)
        with tarfile.open(fileobj=bundle, mode="w:") as archive:
            archive.addfile(member, io.BytesIO(payload))

        with self.assertRaisesRegex(ReviewEvidenceError, "exceeds payload size limits"):
            expand_capture_bundles({"review/capture.tar": bundle.getvalue()})

    def write_review(
        self,
        name="review",
        *,
        schema_version=1,
        base=None,
        head=None,
        reviewer="reviewer-1",
        standards_findings=None,
        spec_findings=None,
        unfixed=0,
    ):
        standards_findings = standards_findings or []
        spec_findings = spec_findings or []
        review_dir = self.task_dir / name
        capture_dir = review_dir / "capture"
        review_dir.mkdir(parents=True)
        capture = self.create_capture(capture_dir, base or self.base, head or self.head)
        capture_id = capture["capture_id"]
        done = {"task_id": "task-1", "capture_id": capture_id}
        if name == "review":
            done["standards_findings"] = len(standards_findings)
            done["spec_findings"] = len(spec_findings)
        else:
            done["new_findings"] = len(standards_findings) + len(spec_findings)
            if unfixed is not None:
                done["unfixed"] = unfixed
        (review_dir / "done.json").write_text(json.dumps(done) + "\n")
        standards_markdown = self.markdown_findings(standards_findings, "Standards")
        spec_markdown = self.markdown_findings(spec_findings, "Spec")
        (review_dir / "review.md").write_text(
            "# Independent review\n\n## Standards\n\n"
            + standards_markdown
            + "\n\n## Spec\n\n"
            + spec_markdown
            + "\n"
        )
        evidence = review_evidence(
            schema_version=schema_version, reviewer=reviewer, capture_id=capture_id,
            standards=standards_findings, spec=spec_findings,
        )
        (review_dir / "review-evidence.json").write_text(json.dumps(evidence) + "\n")
        dispositions = []
        for finding in [*standards_findings, *spec_findings]:
            dispositions.append(
                f"- `{name}/{finding['id']}`: {finding['disposition']} — recorded synthetic disposition"
            )
        response_path = self.task_dir / "review-response.md"
        old = response_path.read_text() if response_path.exists() else "# Review response\n\n"
        response_path.write_text(old + "\n".join(dispositions) + ("\n" if dispositions else ""))

    @staticmethod
    def markdown_findings(findings, axis):
        if not findings:
            entries = ["No findings."]
            worst = "none"
        else:
            entries = [
                f"- [{finding['id']}] Synthetic {axis} finding."
                for finding in findings
            ]
            worst = f"Synthetic {axis} finding"
        entries.append(f"Summary: findings={len(findings)}; worst={worst}.")
        return "\n".join(entries)

    def create_capture(self, capture_dir, base, head):
        self.git("-C", str(self.repo), "switch", "--detach", head)
        try:
            result = subprocess.run(
                [
                    "python3",
                    str(CAPTURE_CLI),
                    "capture",
                    "--repo",
                    str(self.repo),
                    "--mode",
                    "since",
                    "--base",
                    base,
                    "--out",
                    str(capture_dir),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                self.fail(f"capture fixture generation failed: {result.stdout}{result.stderr}")
            return json.loads(result.stdout)
        finally:
            self.git("-C", str(self.repo), "switch", "main")

    def write_workers(self, additional_rows=()):
        rows = [
            "task-1 coder-1 w1:p1 codex test-model max working",
            "task-1 reviewer-1 w2:p1 codex test-model max (reviewer) head=" + self.head,
            *additional_rows,
        ]
        (self.run_dir / "workers.txt").write_text("\n".join(rows) + "\n")

    def managed_fixture(self, *, standards_findings=None, bundle_capture=False,
                        capture_transform=None, extra_artifacts=0, review_of=None):
        """Collect actual job outputs, without assembling the preflight layout."""
        self.write_review(schema_version=2, standards_findings=standards_findings)
        evidence_path = self.task_dir / "review/review-evidence.json"
        evidence = json.loads(evidence_path.read_text())
        del evidence["author_identity"]
        del evidence["reviewer_identity"]
        evidence_path.write_text(json.dumps(evidence))
        if review_of is None:
            (self.task_dir / "review/done.json").unlink()
        result = json.loads((self.task_dir / "result.json").read_text())
        result.update(assignment_revision=1, summary="Candidate ready.",
                      artifacts=[{"path": "result.md", "kind": "report"}],
                      checks=[], unresolved=[], next_action="Review candidate.")
        roots = []
        jobs = []
        for index, (job_id, writer) in enumerate((("coder", True), ("reviewer", False))):
            root = self.root / ("managed-" + job_id)
            engine = Engine(root, None, None)
            request = {"request_id": "fixture-" + job_id}
            spec = {"job_id": job_id, "writes_repository": writer,
                    "route": {"mode": "agent", "runtime": "codex"}}
            if writer:
                spec["worker_result"] = {"task_id": "task-1", "assignment_revision": 1}
            elif review_of is not None:
                spec["review_of"] = review_of
            job = engine.new_job(spec, request, {"models": {}}, attempt_id=str(index + 1) * 32)
            job.update(pane_id=f"w-fixture:p{index + 1}", settled=True)
            output = Path(job["host_output"])
            output.mkdir(parents=True)
            if writer:
                save(output / "result.json", result)
                (output / "result.md").write_text("Candidate ready.\n")
                shutil.copy2(self.task_dir / "review-response.md", output / "review-response.md")
            else:
                shutil.copytree(self.task_dir / "review", output / "review")
                for extra_index in range(extra_artifacts):
                    (output / f"support-{extra_index}.txt").write_text("support\n")
                if review_of is not None:
                    done_path = output / "review/done.json"
                    done = json.loads(done_path.read_text())
                    done["verdict"] = "approve"
                    save(done_path, done)
                if bundle_capture:
                    capture = output / "review/capture"
                    if capture_transform is not None:
                        capture_transform(capture)
                    with tarfile.open(output / "review/capture.tar", "w") as archive:
                        archive.add(capture, arcname="review/capture")
                    shutil.rmtree(capture)
            artifacts = sorted(str(path.relative_to(output)) for path in output.rglob("*") if path.is_file())
            save(output / "receipt.json", {
                "schema_version": 1, "request_id": request["request_id"], "job_id": job_id,
                "attempt_id": job["attempt_id"], "outcome": "complete",
                "artifacts": artifacts, "unresolved": [],
            })
            engine.state = {"schema_version": 1, "request": request, "jobs": [job]}
            engine.collect(job)
            self.assertIsNone(job["collection_error"])
            save(root / "state.json", engine.state)
            roots.append(root)
            jobs.append(job)
        shutil.rmtree(self.task_dir)
        (self.run_dir / "workers.txt").unlink()
        return roots, jobs

    def native_fixture(self, result_path):
        run = self.root / "native-run"
        task_dir = run / "tasks" / "task-1"
        task_dir.mkdir(parents=True)
        shutil.copyfile(result_path, task_dir / "result.json")
        response_path = Path(result_path).with_name("review-response.md")
        if response_path.is_file():
            shutil.copyfile(response_path, task_dir / response_path.name)
        (run / "workers.json").write_text(json.dumps({"workers": [{
            "task_id": "task-1", "assignment_revision": 1,
            "directory": "tasks/task-1",
        }]}) + "\n")
        return run

    def prepare_batch(self, *outputs, candidate=None, response=None, output=None):
        managed = self.root / "legacy-managed"
        managed.mkdir(exist_ok=True)
        shutil.copyfile(
            SKILL_DIR / "tests/fixtures/preflight-batch/author-state.json",
            managed / "state.json",
        )
        options = []
        for review_output in outputs:
            options.extend(["--review-output", str(review_output)])
        return self.run_prepare_command(
            managed, *options, candidate=candidate, response=response, output=output,
        )

    def run_prepare_command(self, managed, *options, candidate=None, response=None, output=None):
        command = [
            sys.executable, str(SKILL_DIR / "scripts/worker-records.py"),
            "prepare-preflight", "--managed-run", str(managed),
            "--job-id", "author", "--task-id", "task-1", "--repo", str(self.repo),
            "--target", "main", "--candidate", candidate or f"orch/task-1={self.head}",
            "--output", str(output or self.root / "batch"),
            *options,
        ]
        if response is not None:
            command.extend(["--review-response", str(response)])
        return subprocess.run(command, capture_output=True, text=True, timeout=20)

    def batch_gate(self):
        return subprocess.run([
            sys.executable, str(CLI), "--repo", str(self.repo), "--target", "main",
            "--run-dir", str(self.root / "batch"), "--candidate", f"orch/task-1={self.head}",
        ], capture_output=True, text=True, timeout=20)

    def test_prepare_legacy_clean_batch_passes_existing_gate(self):
        self.write_review()
        source = self.task_dir / "review"
        evidence = json.loads((source / "review-evidence.json").read_text())
        evidence["axis_reviewers"] = {"standards": "/root/standards", "spec": "/root/spec"}
        (source / "review-evidence.json").write_text(json.dumps(evidence))
        original = {str(p.relative_to(source)): p.read_bytes()
                    for p in source.rglob("*") if p.is_file()}
        (source / "done.json").unlink()

        prepared = self.prepare_batch(self.task_dir)

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        result = self.batch_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        batch = self.root / "batch/task-1"
        self.assertEqual(json.loads((batch / "result.json").read_text())["candidate"], {
            "repo": str(self.repo), "branch": "orch/task-1", "base": self.base, "head": self.head,
        })
        for relative, data in original.items():
            if relative != "done.json":
                self.assertEqual((source / relative).read_bytes(), data)
                self.assertEqual((batch / "review" / relative).read_bytes(), data)

    def assembly_state(self):
        managed = self.root / "managed-assembly"
        managed.mkdir(exist_ok=True)
        if not (managed / "state.json").exists():
            state = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/author-state.json").read_text())
            state["jobs"][0].update(host_output=str(self.root / "author-output"))
            state["jobs"].append({
                "spec": {"job_id": "reviewer", "cwd": str(self.root),
                         "editable_paths": ["run/task-1"]},
                "agent_name": "reviewer-1", "pane_id": "w1:p2",
                "host_output": str(self.root / "unused-canonical-output"),
            })
            (managed / "state.json").write_text(json.dumps(state))
        return managed / "state.json"

    def prepare_jobs(self, *, response=None, aliases=(), reviews=("reviewer",)):
        managed = self.assembly_state().parent
        options = []
        for job in reviews:
            options.extend(["--review-job", job])
        for job in aliases:
            options.extend(["--author-alias-job", job])
        return self.run_prepare_command(managed, *options, response=response)

    def test_prepare_selects_review_job_and_normalizes_v2_envelope(self):
        self.write_review(schema_version=2)
        source = self.task_dir / "review/review-evidence.json"
        evidence = json.loads(source.read_text())
        evidence["axis_reviewers"] = {"standards": "/root/standards", "spec": "/root/spec"}
        source.write_text(json.dumps(evidence))
        before = source.read_bytes()
        (self.task_dir / "report.md").write_text("Verdict: approve.\n")

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        task = self.root / "batch/task-1"
        assembled = json.loads((task / "review/review-evidence.json").read_text())
        self.assertEqual(set(assembled), {"schema_version", "task_id", "author_identity",
                                         "reviewer_identity", "capture_id", "axes"})
        self.assertEqual(assembled["schema_version"], 2)
        self.assertEqual((self.root / "batch/workers.txt").read_text().splitlines(),
                         ["task-1 coder-1 w1:p1", "task-1 reviewer-1 w1:p2"])
        self.assertEqual(json.loads((task / "review/done.json").read_text())["verdict"], "approve")
        self.assertEqual(source.read_bytes(), before)
        gate = self.batch_gate()
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)

    def direct_review_output(self, verdict):
        self.write_review(schema_version=2)
        state_path = self.assembly_state()
        direct = self.root / "direct-output"
        shutil.move(self.task_dir / "review", direct)
        (direct / "report.md").write_text(f"Verdict: {verdict}.\n")
        state = json.loads(state_path.read_text())
        state["jobs"][1]["host_output"] = str(direct)
        state["jobs"][1]["spec"]["editable_paths"] = []
        state_path.write_text(json.dumps(state))
        return direct

    def test_prepare_accepts_direct_output_report_only_verdict(self):
        direct = self.direct_review_output("approve")
        (direct / "done.json").unlink()

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        done = json.loads((self.root / "batch/task-1/review/done.json").read_text())
        self.assertEqual(done["verdict"], "approve")
        gate = self.batch_gate()
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)

    def test_prepare_preserves_direct_output_verdict_despite_unrelated_parent_report(self):
        direct = self.direct_review_output("changes-requested")
        (direct.parent / "report.md").write_text("Verdict: approve.\n")

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        done = json.loads((self.root / "batch/task-1/review/done.json").read_text())
        self.assertEqual(done["verdict"], "changes-requested")

    def test_prepare_refuses_conflicting_direct_output_report_and_done_verdicts(self):
        direct = self.direct_review_output("changes-requested")
        done_path = direct / "done.json"
        done = json.loads(done_path.read_text())
        done["verdict"] = "approve"
        done_path.write_text(json.dumps(done))

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
        self.assertIn("unambiguous explicit verdict", prepared.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_refuses_ambiguous_report_roots_for_one_review(self):
        self.write_review(schema_version=2)
        state_path = self.assembly_state()
        state = json.loads(state_path.read_text())
        state["jobs"][1]["host_output"] = str(self.task_dir / "review")
        state_path.write_text(json.dumps(state))
        (self.task_dir / "report.md").write_text("Verdict: approve.\n")
        (self.task_dir / "review/report.md").write_text("Verdict: changes-requested.\n")

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
        self.assertIn("exactly one review source and report root", prepared.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_normalizes_explicit_fix_author_and_unique_truncated_reviewer(self):
        self.write_review(schema_version=2, head=self.base)
        self.write_review("review-r1", schema_version=2)
        (self.task_dir / "report.md").write_text("Verdict: approve.\n")
        state_path = self.assembly_state()
        state = json.loads(state_path.read_text())
        state["jobs"][1]["spec"]["editable_paths"] = ["first-review"]
        shutil.move(self.task_dir / "review", self.root / "first-review")
        state["jobs"].extend([
            {"spec": {"job_id": "fixer"}, "agent_name": "fix-author", "pane_id": "w1:p4"},
            {"spec": {"job_id": "delta", "cwd": str(self.root),
                      "editable_paths": ["run/task-1/review-r1"]},
             "agent_name": "c9-1234567890abcdef12345678", "pane_id": "w1:p3"},
        ])
        state_path.write_text(json.dumps(state))
        source = self.task_dir / "review-r1/review-evidence.json"
        evidence = json.loads(source.read_text())
        evidence.update(author_identity="fix-author", reviewer_identity="c9-1234567890abcdef1234567")
        source.write_text(json.dumps(evidence))
        (self.root / "first-review/done.json").write_text(json.dumps({"verdict": "approve"}))
        (self.task_dir / "review-r1/done.json").write_text(json.dumps({"verdict": "approve"}))
        before = source.read_bytes()

        prepared = self.prepare_jobs(aliases=("fixer",), reviews=("reviewer", "delta"))

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        assembled = json.loads((self.root / "batch/task-1/review-r1/review-evidence.json").read_text())
        self.assertEqual(assembled["author_identity"], "coder-1")
        self.assertEqual(assembled["reviewer_identity"], "c9-1234567890abcdef12345678")
        self.assertEqual(source.read_bytes(), before)
        gate = self.batch_gate()
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)

    def test_prepare_refuses_two_review_jobs_resolving_to_same_source(self):
        self.write_review(schema_version=2)
        (self.task_dir / "report.md").write_text("Verdict: approve.\n")
        state_path = self.assembly_state()
        state = json.loads(state_path.read_text())
        duplicate = json.loads(json.dumps(state["jobs"][1]))
        duplicate["spec"]["job_id"] = "duplicate"
        state["jobs"].append(duplicate)
        state_path.write_text(json.dumps(state))

        prepared = self.prepare_jobs(reviews=("reviewer", "duplicate"))

        self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
        self.assertIn("same review source", prepared.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_job_assembly_refuses_ambiguous_or_conflicting_inputs_without_publication(self):
        self.write_review(schema_version=2)
        state_path = self.assembly_state()
        original_state = state_path.read_text()
        evidence_path = self.task_dir / "review/review-evidence.json"
        original_evidence = evidence_path.read_text()
        done_path = self.task_dir / "review/done.json"
        original_done = done_path.read_text()
        report = self.task_dir / "report.md"
        cases = ("unknown-job", "duplicate-job", "duplicate-state-job", "multiple-sources",
                 "missing-verdict", "conflicting-verdict", "undeclared-fix-author",
                 "ambiguous-identity", "self-review", "shared-pane", "old-schema", "wrong-capture")
        for case in cases:
            with self.subTest(case=case):
                state = json.loads(original_state)
                evidence = json.loads(original_evidence)
                done = json.loads(original_done)
                report.write_text("Verdict: approve.\n")
                reviews = ("reviewer",)
                extra = self.root / "unused-canonical-output"
                if case == "unknown-job":
                    reviews = ("unknown",)
                elif case == "duplicate-job":
                    reviews = ("reviewer", "reviewer")
                elif case == "duplicate-state-job":
                    state["jobs"].append(state["jobs"][1])
                elif case == "multiple-sources":
                    shutil.copytree(self.task_dir / "review", extra)
                elif case == "missing-verdict":
                    report.unlink()
                elif case == "conflicting-verdict":
                    done["verdict"] = "changes-requested"
                elif case == "undeclared-fix-author":
                    state["jobs"].append({"spec": {"job_id": "fixer"}, "agent_name": "fix-author"})
                    evidence["author_identity"] = "fix-author"
                elif case == "ambiguous-identity":
                    state["jobs"][1]["agent_name"] = "c9-1234567890abcdef12345678"
                    state["jobs"].append({"spec": {"job_id": "other"},
                                          "agent_name": "c9-1234567890abcdef12345679"})
                    evidence["reviewer_identity"] = "c9-1234567890abcdef1234567"
                elif case == "self-review":
                    state["jobs"][1]["agent_name"] = "coder-1"
                elif case == "shared-pane":
                    state["jobs"][1]["pane_id"] = "w1:p1"
                elif case == "old-schema":
                    evidence["schema_version"] = 1
                elif case == "wrong-capture":
                    done["capture_id"] = "wrong"
                state_path.write_text(json.dumps(state))
                evidence_path.write_text(json.dumps(evidence))
                done_path.write_text(json.dumps(done))

                prepared = self.prepare_jobs(reviews=reviews)

                self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
                self.assertFalse((self.root / "batch").exists())
                self.assertNotIn("Traceback", prepared.stderr)
                if extra.exists():
                    shutil.rmtree(extra)

    def test_job_assembly_syncs_only_explicit_response_and_preserves_pending_source(self):
        findings = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/round-findings.json").read_text())
        self.write_review(schema_version=2, standards_findings=findings["standards"])
        (self.task_dir / "report.md").write_text("Verdict: changes-requested.\n")
        response = self.root / "response.md"
        response.write_text("- `review/S1`: fixed — Guard restored and verified.\n")
        source = self.task_dir / "review/review-evidence.json"
        original = source.read_bytes()

        prepared = self.prepare_jobs(response=response)

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        task = self.root / "batch/task-1"
        finding = json.loads((task / "review/review-evidence.json").read_text())["axes"]["standards"]["findings"][0]
        self.assertEqual(finding["disposition"], "fixed")
        self.assertEqual(finding["reason"], "Guard restored and verified.")
        self.assertEqual((task / "review-response.md").read_bytes(), response.read_bytes())
        self.assertTrue((task / "review/review-evidence.json.pre-disposition-sync").exists())
        self.assertEqual(source.read_bytes(), original)
        gate = self.batch_gate()
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)

    def test_job_assembly_refuses_missing_unknown_or_malformed_dispositions(self):
        findings = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/round-findings.json").read_text())
        self.write_review(schema_version=2, standards_findings=findings["standards"])
        (self.task_dir / "report.md").write_text("Verdict: changes-requested.\n")
        response = self.root / "response.md"
        for text in ("", "- `review/unknown`: fixed — Unknown.\n", "- `review/S1`: fixed - Malformed.\n"):
            with self.subTest(response=text):
                response.write_text(text)
                prepared = self.prepare_jobs(response=response)
                self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
                self.assertFalse((self.root / "batch").exists())

    def test_job_assembly_requires_response_when_review_has_findings(self):
        findings = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/round-findings.json").read_text())
        self.write_review(schema_version=2, standards_findings=findings["standards"])
        (self.task_dir / "report.md").write_text("Verdict: changes-requested.\n")

        prepared = self.prepare_jobs()

        self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
        self.assertIn("missing disposition", prepared.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_job_assembly_refuses_reviewer_who_is_an_explicit_fix_author(self):
        self.write_review(schema_version=2)
        (self.task_dir / "report.md").write_text("Verdict: approve.\n")
        source = self.task_dir / "review/review-evidence.json"
        evidence = json.loads(source.read_text())
        evidence["author_identity"] = "reviewer-1"
        source.write_text(json.dumps(evidence))

        prepared = self.prepare_jobs(aliases=("reviewer",))

        self.assertEqual(prepared.returncode, 2, prepared.stdout + prepared.stderr)
        self.assertIn("author", prepared.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_preserves_explicit_reviewer_verdict_in_done(self):
        self.write_review()
        source = self.task_dir / "review/done.json"
        done = json.loads(source.read_text())
        done["verdict"] = "approve"
        source.write_text(json.dumps(done))

        prepared = self.prepare_batch(self.task_dir)

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        assembled = json.loads((self.root / "batch/task-1/review/done.json").read_text())
        self.assertEqual(assembled.get("verdict"), "approve")

    def test_prepare_orders_delta_rounds_and_leaves_dispositions_to_coordinator(self):
        findings = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/round-findings.json").read_text())
        initial = self.head
        self.write_review(schema_version=2, standards_findings=findings["standards"])
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        (self.repo / "README.md").write_text("fixed candidate\n")
        self.git("-C", str(self.repo), "commit", "-am", "fix")
        self.head = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "switch", "main")
        self.write_review("review-r1", schema_version=2, base=initial, spec_findings=findings["spec"])
        # Historical reviewers emitted initial-round keys even for delta reviews.
        (self.task_dir / "review-r1/done.json").write_text(json.dumps({
            "task_id": "task-1", "standards_findings": 0, "spec_findings": 1,
        }))

        prepared = self.prepare_batch(self.task_dir / "review", self.task_dir / "review-r1")

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        task = self.root / "batch/task-1"
        done = json.loads((task / "review-r1/done.json").read_text())
        self.assertEqual(done["new_findings"], 1)
        self.assertEqual(done["unfixed"], 1)
        self.assertNotIn("spec_findings", done)
        response = (task / "review-response.md").read_text()
        self.assertIn("review/S1", response)
        self.assertIn("review-r1/P1", response)
        self.assertNotIn(": fixed", response)
        self.assertNotIn(": rejected", response)
        self.assertEqual(self.batch_gate().returncode, 1)

    def test_prepare_applies_only_supplied_coordinator_dispositions_and_recounts_delta(self):
        findings = json.loads((SKILL_DIR / "tests/fixtures/preflight-batch/round-findings.json").read_text())
        self.write_review(head=self.base)
        self.write_review("review-r1", schema_version=2, standards_findings=findings["standards"])
        response = self.root / "coordinator-response.md"
        response.write_text("- `review-r1/S1`: rejected — Approved bounded follow-up.\n")

        prepared = self.prepare_batch(
            self.task_dir / "review", self.task_dir / "review-r1", response=response,
        )

        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        result = self.batch_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        task = self.root / "batch/task-1"
        self.assertEqual((task / "review-response.md").read_bytes(), response.read_bytes())
        self.assertEqual(json.loads((task / "review-r1/done.json").read_text())["unfixed"], 0)
        original = json.loads((self.task_dir / "review-r1/review-evidence.json").read_text())
        self.assertEqual(original["axes"]["standards"]["findings"][0]["disposition"], "pending")

    def test_prepare_refuses_damaged_capture_without_publishing_batch(self):
        self.write_review()
        (self.task_dir / "review/capture/diff.patch").write_text("tampered\n")

        result = self.prepare_batch(self.task_dir)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("capture", result.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_refuses_capture_links_without_following_them(self):
        self.write_review()
        capture = self.task_dir / "review/capture"
        external = self.root / "external.patch"
        (capture / "diff.patch").rename(external)
        (capture / "diff.patch").symlink_to(external)

        result = self.prepare_batch(self.task_dir)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("symlink", result.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_refuses_review_chain_that_does_not_reach_candidate(self):
        self.write_review(head=self.base)

        result = self.prepare_batch(self.task_dir)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("candidate", result.stderr)
        self.assertFalse((self.root / "batch").exists())

    def test_prepare_refuses_mismatched_task_author_and_self_review(self):
        self.write_review()
        path = self.task_dir / "review/review-evidence.json"
        original = json.loads(path.read_text())
        for key, value in (("task_id", "other-task"), ("author_identity", "other-author"),
                           ("reviewer_identity", "coder-1")):
            with self.subTest(key=key):
                path.write_text(json.dumps({**original, key: value}))
                result = self.prepare_batch(self.task_dir)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse((self.root / "batch").exists())

    def test_prepare_refuses_moved_pin_and_existing_output(self):
        self.write_review()
        moved = self.prepare_batch(self.task_dir, candidate=f"orch/task-1={self.base}")
        self.assertEqual(moved.returncode, 2, moved.stdout + moved.stderr)
        self.assertFalse((self.root / "batch").exists())
        prepared = self.prepare_batch(self.task_dir, candidate=self.head)
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        before = (self.root / "batch/workers.txt").read_bytes()
        repeated = self.prepare_batch(self.task_dir)
        self.assertEqual(repeated.returncode, 2, repeated.stdout + repeated.stderr)
        self.assertEqual((self.root / "batch/workers.txt").read_bytes(), before)

    def test_managed_large_capture_passes_as_one_collected_bundle(self):
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        for index in range(295):
            (self.repo / f"module_{index}.py").write_text(f"VALUE = {index}\n")
        self.git("-C", str(self.repo), "add", ".")
        self.git("-C", str(self.repo), "commit", "-m", "representative repository capture")
        self.head = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "switch", "main")
        self.write_result()
        roots, jobs = self.managed_fixture(bundle_capture=True)
        self.assertEqual(len(jobs[1]["collection"]["artifacts"]), 3)
        # Preflight must depend only on immutable collected artifacts.
        for job in jobs:
            shutil.rmtree(job["host_output"])

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        snapshot = Path(report["managed_input_dir"])
        captures = list(snapshot.glob("task-*/review/capture"))
        self.assertEqual(len(captures), 1)
        self.assertEqual(sum(path.is_file() for path in captures[0].rglob("*")), 301)

    def test_managed_preflight_accepts_more_than_32_collected_artifacts(self):
        roots, jobs = self.managed_fixture(extra_artifacts=32)
        self.assertGreater(len(jobs[1]["collection"]["artifacts"]), 32)
        for job in jobs:
            shutil.rmtree(job["host_output"])

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_managed_bundle_payload_still_requires_manifest_verification(self):
        roots, _ = self.managed_fixture(
            bundle_capture=True,
            capture_transform=lambda capture: (capture / "diff.patch").write_text("tampered\n"),
        )

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("capture payload verification failed", result.stdout)

    def test_managed_bundle_missing_payload_is_refused(self):
        roots, _ = self.managed_fixture(
            bundle_capture=True,
            capture_transform=lambda capture: (capture / "commits.txt").unlink(),
        )

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("capture payload verification failed", result.stdout)

    def test_managed_bundle_refuses_unsafe_and_duplicate_members(self):
        roots, jobs = self.managed_fixture(bundle_capture=True)
        bundle = Path(jobs[1]["host_output"]) / "review/capture.tar"
        original = bundle.read_bytes()
        cases = (
            ("../escaped", tarfile.REGTYPE, "", b"bad", "unsafe member"),
            ("/tmp/escaped", tarfile.REGTYPE, "", b"bad", "unsafe member"),
            ("review/capture/../review.md", tarfile.REGTYPE, "", b"bad", "unsafe member"),
            ("review/capture/blobs/" + "0" * 64, tarfile.SYMTYPE, "/tmp/escaped", b"", "unsafe member"),
            ("review/capture/blobs/" + "0" * 64, tarfile.LNKTYPE, "review/capture/diff.patch", b"", "unsafe member"),
            ("review/capture/blobs/" + "0" * 64, tarfile.FIFOTYPE, "", b"", "unsafe member"),
            ("review/capture/manifest.json", tarfile.REGTYPE, "", b"{}", "repeats a path"),
        )
        for name, kind, link, data, diagnostic in cases:
            with self.subTest(member=name, kind=kind):
                bundle.write_bytes(original)
                member = tarfile.TarInfo(name)
                member.type, member.linkname, member.size = kind, link, len(data)
                with tarfile.open(bundle, "a") as archive:
                    archive.addfile(member, io.BytesIO(data))
                engine = Engine(roots[1], None, None)
                engine.state = json.loads((roots[1] / "state.json").read_text())
                engine.collect(engine.state["jobs"][0])
                self.assertIsNone(engine.state["jobs"][0]["collection_error"])
                save(roots[1] / "state.json", engine.state)

                result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(diagnostic, result.stderr)

    def test_managed_coder_and_reviewer_pass_without_manual_assembly(self):
        roots, jobs = self.managed_fixture()

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        review = report["candidates"][0]["reviews"][0]
        self.assertEqual(review["author_identity"], jobs[0]["agent_name"])
        self.assertEqual(review["reviewer_identity"], jobs[1]["agent_name"])
        self.assertEqual([item["pane_id"] for item in report["managed_jobs"]],
                         ["w-fixture:p1", "w-fixture:p2"])
        self.assertFalse((self.run_dir / "workers.txt").exists())

    def declare_checkout_tests(self, body):
        tests = self.repo / "skills/orchestrator/tests"
        tests.mkdir(parents=True)
        (tests / "test_probe.py").write_text(body)
        (tests / "checkout-sensitive.json").write_text(json.dumps({
            "version": 1, "cwd": "skills/orchestrator",
            "tests": [{"module": "test_probe", "reason": "synthetic"}]}))
        self.git("-C", str(self.repo), "add", "-A")
        self.git("-C", str(self.repo), "commit", "-m", "declare checkout tests")

    def test_ready_report_names_the_fresh_primary_checkout_for_each_test(self):
        self.declare_checkout_tests(
            "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n")
        self.write_review()

        result = self.command()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        checkout = report["checkout_preflight"]
        self.assertEqual(checkout["status"], "ready")
        self.assertEqual(checkout["tests"][0]["checkout_context"]["kind"], "fresh-primary-checkout")
        self.assertTrue(checkout["tests"][0]["checkout_context"]["primary"])
        self.assertEqual(checkout["tests"][0]["tests_run"], 1)

    def test_linked_worktree_only_test_blocks_otherwise_ready_batch(self):
        self.declare_checkout_tests(
            "import subprocess, unittest\n"
            "def rev(*a):\n"
            "    return subprocess.run(['git', 'rev-parse', *a], capture_output=True, text=True).stdout.strip()\n"
            "class T(unittest.TestCase):\n"
            "    def test_linked(self):\n"
            "        self.assertNotEqual(rev('--absolute-git-dir'),"
            " rev('--path-format=absolute', '--git-common-dir'))\n")
        self.write_review()

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "blocked")
        self.assertIn("fresh primary checkout", result.stdout)

    def test_native_candidate_can_be_reviewed_in_a_later_managed_run(self):
        roots, jobs = self.managed_fixture(review_of="task-1")
        native_run = self.native_fixture(Path(jobs[0]["host_output"]) / "result.json")

        result = self.command(
            "--native-run", str(native_run),
            "--native-author", "task-1=native-coder,w-native:p1",
            "--managed-run", str(roots[1]),
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        self.assertEqual(report["outcome"], "ready")
        imported = report["native_imports"][0]
        self.assertEqual(imported["task_id"], "task-1")
        self.assertEqual(imported["author_identity"], "native-coder")
        self.assertEqual(imported["author_pane"], "w-native:p1")
        self.assertEqual(imported["candidate"]["head"], self.head)
        self.assertEqual(
            imported["result_sha256"],
            hashlib.sha256(
                (native_run / "tasks/task-1/result.json").read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(
            imported["review_response_sha256"],
            hashlib.sha256(
                (native_run / "tasks/task-1/review-response.md").read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(
            report["candidates"][0]["reviews"][0]["author_identity"], "native-coder"
        )

    def test_native_candidate_review_requires_explicit_verdict_without_review_of(self):
        roots, jobs = self.managed_fixture()
        native_run = self.native_fixture(Path(jobs[0]["host_output"]) / "result.json")

        result = self.command(
            "--native-run", str(native_run),
            "--native-author", "task-1=native-coder,w-native:p1",
            "--managed-run", str(roots[1]),
        )

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("scheduled review requires an explicit verdict in done.json", result.stderr)

    def test_native_candidate_import_preserves_coordinator_disposition_response(self):
        finding = {
            "id": "S1", "disposition": "fixed", "reason": "Applied the fix.",
            "confidence": "high", "reproducer": "Run the focused check; the guard holds.",
        }
        roots, jobs = self.managed_fixture(
            standards_findings=[finding], review_of="task-1"
        )
        native_run = self.native_fixture(Path(jobs[0]["host_output"]) / "result.json")

        result = self.command(
            "--native-run", str(native_run),
            "--native-author", "task-1=native-coder,w-native:p1",
            "--managed-run", str(roots[1]),
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(Path(json.loads(result.stdout)["evidence"]).read_text())
        self.assertEqual(report["candidates"][0]["status"], "ready")

    def test_native_candidate_result_must_match_its_roster_assignment(self):
        roots, jobs = self.managed_fixture(review_of="task-1")
        native_run = self.native_fixture(Path(jobs[0]["host_output"]) / "result.json")
        roster_path = native_run / "workers.json"
        roster = json.loads(roster_path.read_text())
        roster["workers"][0]["assignment_revision"] = 2
        roster_path.write_text(json.dumps(roster) + "\n")

        result = self.command(
            "--native-run", str(native_run),
            "--native-author", "task-1=native-coder,w-native:p1",
            "--managed-run", str(roots[1]),
        )

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("native result does not match its worker roster", result.stderr)

    def test_native_candidate_cannot_share_managed_review_identity_or_pane(self):
        roots, jobs = self.managed_fixture(review_of="task-1")
        native_run = self.native_fixture(Path(jobs[0]["host_output"]) / "result.json")

        result = self.command(
            "--native-run", str(native_run),
            "--native-author", f"task-1={jobs[1]['agent_name']},w-native:p1",
            "--managed-run", str(roots[1]),
        )

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("candidate author or shares its pane", result.stderr)

    def test_managed_evidence_refuses_a_tampered_candidate_head(self):
        roots, _ = self.managed_fixture(bundle_capture=True)
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        (self.repo / "README.md").write_text("Unreviewed change.\n")
        self.git("-C", str(self.repo), "commit", "-am", "unreviewed")
        self.git("-C", str(self.repo), "switch", "main")

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]),
                              candidate=f"orch/task-1={self.head}")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no longer points", result.stdout)

        unpinned = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))
        self.assertEqual(unpinned.returncode, 1, unpinned.stdout + unpinned.stderr)
        self.assertIn("expected one worker result", unpinned.stdout)

    def test_managed_collection_tampering_is_refused(self):
        roots, jobs = self.managed_fixture()
        artifact = Path(jobs[1]["collection"]["artifacts"][0]["path"])
        artifact.write_bytes(artifact.read_bytes() + b"tampered")

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("managed artifact digest or size mismatch", result.stderr)

    def test_managed_review_requires_a_settled_independent_worker(self):
        roots, jobs = self.managed_fixture()
        state_path = roots[1] / "state.json"
        original = state_path.read_text()
        for change, diagnostic in (
            ({"settled": False}, "not settled"),
            ({"pane_id": jobs[0]["pane_id"]}, "shares its pane"),
            ({"agent_name": jobs[0]["agent_name"]}, "does not match its attempt"),
        ):
            with self.subTest(change=change):
                state = json.loads(original)
                state["jobs"][0].update(change)
                save(state_path, state)
                result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(diagnostic, result.stderr)

    def test_managed_duplicate_coding_assignments_are_ambiguous(self):
        roots, _ = self.managed_fixture()
        state_path = roots[0] / "state.json"
        state = json.loads(state_path.read_text())
        state["jobs"].append(state["jobs"][0])
        save(state_path, state)

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("multiple managed coding jobs", result.stderr)

    def test_managed_review_preserves_the_disposition_gate(self):
        finding = {"id": "S1", "disposition": "unresolved", "reason": "Awaiting decision.",
                   "confidence": "high", "reproducer": "Run the failing focused check."}
        roots, _ = self.managed_fixture(standards_findings=[finding])

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no terminal disposition", result.stdout)

    def test_managed_review_with_recorded_fixed_findings_passes(self):
        finding = {"id": "S1", "disposition": "fixed", "reason": "Added the guard.",
                   "confidence": "high", "reproducer": "Run the now passing focused check."}
        roots, _ = self.managed_fixture(standards_findings=[finding])

        result = self.command("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_managed_snapshot_refuses_injected_evidence_on_reuse(self):
        roots, _ = self.managed_fixture()
        args = ("--managed-run", str(roots[0]), "--managed-run", str(roots[1]))
        first = self.command(*args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        report = json.loads(Path(json.loads(first.stdout)["evidence"]).read_text())
        snapshot = Path(report["managed_input_dir"])
        (snapshot / "injected-evidence.json").write_text("{}\n")

        result = self.command(*args)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("managed evidence snapshot was modified", result.stderr)

    def add_roster_only_candidate(self):
        self.write_workers(["task-2 coder-2 w3:p1 codex test-model max working"])

    def add_result_only_candidate(self, *, include_task_id=True):
        task_dir = self.run_dir / "task-2"
        task_dir.mkdir()
        result = {"candidate": {"head": "2" * 40}}
        if include_task_id:
            result["task_id"] = "task-2"
        (task_dir / "result.json").write_text(
            json.dumps(result) + "\n"
        )

    def add_delta_review(self, *, unfixed=0):
        first_review_head = self.head
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        (self.repo / "README.md").write_text("final candidate\n")
        self.git("-C", str(self.repo), "commit", "-am", "final candidate")
        self.head = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "switch", "main")
        self.write_result()
        self.write_workers()
        self.write_review(head=first_review_head)
        self.write_review(
            "review-r2",
            base=first_review_head,
            standards_findings=[
                {"id": "S2", "disposition": "fixed", "reason": "Corrected the delta issue."}
            ],
            unfixed=unfixed,
        )
        return self.task_dir / "review-r2" / "done.json"

    def install_review_fixture(self):
        fixture = SKILL_DIR / "tests" / "fixtures" / "integration-preflight" / "run"
        shutil.copytree(fixture, self.run_dir, dirs_exist_ok=True)
        for path in self.run_dir.rglob("*"):
            if path.is_file():
                contents = path.read_text(encoding="utf-8")
                path.write_text(
                    contents.replace("@BASE@", self.base).replace("@HEAD@", self.head),
                    encoding="utf-8",
                )
        review_dir = self.task_dir / "review"
        capture_dir = review_dir / "capture"
        shutil.rmtree(capture_dir)
        capture = self.create_capture(capture_dir, self.base, self.head)
        for record_name in ("done.json", "review-evidence.json"):
            record_path = review_dir / record_name
            record = json.loads(record_path.read_text())
            record["capture_id"] = capture["capture_id"]
            record_path.write_text(json.dumps(record) + "\n")

    def test_complete_independent_review_passes_and_is_recorded(self):
        self.install_review_fixture()

        result = self.command(candidate=self.head)

        self.assertEqual(result.returncode, 0, result.stderr)
        output_files = list((self.run_dir / "integration-preflight").glob("*.json"))
        self.assertEqual(len(output_files), 1)
        report = json.loads(output_files[0].read_text())
        self.assertEqual(report["outcome"], "ready")
        self.assertEqual(report["candidates"][0]["head"], self.head)
        self.assertEqual(self.git("-C", str(self.repo), "rev-parse", "main"), self.base)

    def test_finding_evidence_metadata_passes_without_changing_markdown_grammar(self):
        self.write_review(
            schema_version=2,
            standards_findings=[
                {
                    "id": "S1",
                    "disposition": "fixed",
                    "reason": "Added the missing guard.",
                    "confidence": "high",
                    "reproducer": (
                        "Run the focused test; expected result: the missing guard is "
                        "exercised."
                    ),
                }
            ],
            spec_findings=[
                {
                    "id": "P1",
                    "disposition": "rejected",
                    "reason": "The behavior is outside the accepted requirements.",
                    "confidence": "medium",
                    "evidence": "The submitted specification has no requirement for this behavior.",
                    "unresolved_assumption": "No linked follow-up requirement exists.",
                }
            ],
        )

        result = self.command()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "ready")

    def test_legacy_schema_v1_finding_without_evidence_remains_valid(self):
        self.write_review(
            standards_findings=[
                {"id": "S1", "disposition": "fixed", "reason": "Added the guard."}
            ],
        )

        result = self.command()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "ready")

    def test_partial_finding_evidence_metadata_is_rejected(self):
        self.write_review(
            standards_findings=[
                {
                    "id": "S1",
                    "disposition": "fixed",
                    "reason": "Added the missing guard.",
                    "confidence": "high",
                }
            ]
        )

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "needs a reproducer or evidence and unresolved assumption",
            result.stdout,
        )

    def test_schema_v2_finding_requires_evidence_metadata(self):
        self.write_review(
            schema_version=2,
            standards_findings=[
                {"id": "S1", "disposition": "fixed", "reason": "Added the guard."}
            ],
        )

        result = self.command()

        self.assertEqual(result.returncode, 1)
        output = json.loads(result.stdout)
        self.assertEqual(output["outcome"], "blocked")
        self.assertIn(
            "schema version 2 finding requires evidence metadata",
            output["issues"][0]["issues"][0],
        )

    def command(self, *extra, candidate="orch/task-1"):
        return subprocess.run(
            [
                "python3",
                str(CLI),
                "--repo",
                str(self.repo),
                "--target",
                "main",
                "--run-dir",
                str(self.run_dir),
                "--candidate",
                candidate,
                *extra,
            ],
            check=False,
            capture_output=True,
            text=True,
        )

    def test_candidate_without_review_evidence_is_refused(self):
        result = self.command()

        self.assertEqual(result.returncode, 1)
        output = json.loads(result.stdout)
        self.assertEqual(output["outcome"], "blocked")
        self.assertIn(
            "missing independent review evidence",
            output["issues"][0]["issues"][0],
        )
        evidence_files = list((self.run_dir / "integration-preflight").glob("*.json"))
        self.assertEqual(len(evidence_files), 1)
        report = json.loads(evidence_files[0].read_text())
        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["candidates"][0]["head"], self.head)

    def test_capture_without_payload_is_refused(self):
        self.write_review()
        capture_dir = self.task_dir / "review" / "capture"
        for entry in capture_dir.iterdir():
            if entry.name in {"manifest.json", "COMPLETE"}:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("capture payload verification failed", result.stdout)

    def test_modified_capture_payload_is_refused(self):
        self.write_review()
        diff_path = self.task_dir / "review" / "capture" / "diff.patch"
        diff_path.write_bytes(diff_path.read_bytes() + b"tampered\n")

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("capture payload verification failed", result.stdout)

    def test_mismatched_capture_completion_marker_is_refused(self):
        self.write_review()
        complete_path = self.task_dir / "review" / "capture" / "COMPLETE"
        complete_path.write_text("different capture ID\n")

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("capture payload verification failed", result.stdout)

    def test_capture_verifier_requires_all_result_keys(self):
        self.write_review()
        review_dir = self.task_dir / "review"
        capture_dir = review_dir / "capture"
        manifest = json.loads((capture_dir / "manifest.json").read_text())
        verification = {
            "outcome": "verified",
            "capture_id": manifest["capture_id"],
            "coverage": "complete",
        }
        completed = subprocess.CompletedProcess([], 0, json.dumps(verification), "")

        with patch.object(PREFLIGHT.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(
                PREFLIGHT.PreflightError,
                "capture verifier is missing required keys: gaps",
            ):
                PREFLIGHT.verify_capture_payload(review_dir, capture_dir, manifest)

    def test_capture_verifier_rejects_result_mismatches(self):
        self.write_review()
        review_dir = self.task_dir / "review"
        capture_dir = review_dir / "capture"
        manifest = json.loads((capture_dir / "manifest.json").read_text())
        valid = {
            "outcome": "verified",
            "capture_id": manifest["capture_id"],
            "coverage": "complete",
            "gaps": [],
        }
        mismatches = [
            ("outcome", {**valid, "outcome": "failed"}),
            ("capture ID", {**valid, "capture_id": "different-capture"}),
            ("coverage", {**valid, "coverage": "partial"}),
            ("gaps", {**valid, "gaps": ["missing source"]}),
        ]

        for name, verification in mismatches:
            with self.subTest(name=name):
                completed = subprocess.CompletedProcess([], 0, json.dumps(verification), "")
                with patch.object(PREFLIGHT.subprocess, "run", return_value=completed):
                    with self.assertRaisesRegex(
                        PREFLIGHT.PreflightError,
                        "capture verifier did not verify complete matching coverage",
                    ):
                        PREFLIGHT.verify_capture_payload(review_dir, capture_dir, manifest)

    def test_markdown_finding_missing_from_sidecar_is_refused(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "- [S1] MAJOR · CONFIRMED — Missing validation.\n"
            "Summary: findings=1; worst=Missing validation.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Markdown finding IDs disagree with review-evidence.json", result.stdout)

    def test_code_review_skill_format_passes(self):
        finding = {"id": "S1", "disposition": "fixed", "reason": "Corrected the issue."}
        self.write_review(standards_findings=[finding])
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n"
            "- [S1] **MAJOR · CONFIRMED** — Missing validation for captured payloads.\n"
            "Summary: findings=1; worst=Missing payload verification.\n\n"
            "## Spec\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "ready")

    def test_markdown_prose_finding_is_refused(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "The reviewer found a MAJOR validation issue.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unrecognized nonblank line in the Standards section", result.stdout)

    def test_fresh_prose_only_review_is_refused(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "Scope: this is a fresh review with no findings.\n\n"
            "## Standards\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unrecognized content outside its axis sections", result.stdout)

    def test_legacy_prose_exception_is_exactly_pinned_to_three_prior_records(self):
        allowlist = PREFLIGHT.LEGACY_PRECHANGE_REVIEWS
        self.assertEqual(set(allowlist), {"1131", "1132", "1133"})
        self.assertEqual(
            PREFLIGHT.LEGACY_PRECEDENT["sha256"],
            "9706b575d12793163f61b5120fcd728b74ee8a2b73961fa1b341b1cc272ea8a7",
        )
        for task_id, expected in allowlist.items():
            with self.subTest(task_id=task_id):
                self.assertEqual(
                    set(expected),
                    set(PREFLIGHT.LEGACY_REVIEW_RECORD_FIELDS),
                )
                self.assertTrue(PREFLIGHT.legacy_review_record_matches(task_id, expected))
                forged = dict(expected)
                forged["review_markdown_sha256"] = "0" * 64
                self.assertFalse(PREFLIGHT.legacy_review_record_matches(task_id, forged))
                self.assertFalse(PREFLIGHT.legacy_review_record_matches("fresh-task", expected))

    def test_legacy_prose_requires_the_previously_ready_preflight_report(self):
        task_id = "1132"
        observed = PREFLIGHT.LEGACY_PRECHANGE_REVIEWS[task_id]
        self.assertIsNone(
            PREFLIGHT.legacy_review_precedent(task_id, observed, self.run_dir)
        )
        report_dir = self.run_dir / "integration-preflight"
        report_dir.mkdir()
        (report_dir / PREFLIGHT.LEGACY_PRECEDENT["report"]).write_text("{}\n")
        self.assertIsNone(
            PREFLIGHT.legacy_review_precedent(task_id, observed, self.run_dir)
        )

    def test_legacy_precedent_refuses_nonmatching_synthetic_reports(self):
        task_id = "task-1"
        observed = {
            field: f"synthetic-{field}"
            for field in PREFLIGHT.LEGACY_REVIEW_RECORD_FIELDS
        }
        observed["finding_ids"] = {axis: [] for axis in PREFLIGHT.AXES}

        def precedent_review():
            review = {
                field: observed[field]
                for field in PREFLIGHT.LEGACY_REVIEW_SHARED_FIELDS
            }
            review.update({"review_path": observed["review_id"], "finding_count": 0})
            return review

        def ready_candidate(reviews):
            return {"task_id": task_id, "status": "ready", "reviews": reviews}

        def precedent(report_payload, sha256=None):
            report_dir = self.run_dir / "integration-preflight"
            report_dir.mkdir(exist_ok=True)
            report_path = report_dir / "synthetic-precedent.json"
            report_path.write_text(json.dumps(report_payload) + "\n")
            return {
                "report": report_path.name,
                "sha256": sha256 or PREFLIGHT.sha256_file(report_path),
            }

        def refused(precedent):
            with (
                patch.object(PREFLIGHT, "LEGACY_PRECHANGE_REVIEWS", {task_id: observed}),
                patch.object(PREFLIGHT, "LEGACY_PRECEDENT", precedent),
            ):
                return PREFLIGHT.legacy_review_precedent(task_id, observed, self.run_dir)

        cases = {
            "non-ready outcome": {
                "outcome": "blocked",
                "candidates": [ready_candidate([precedent_review()])],
            },
            "zero matching ready candidates": {"outcome": "ready", "candidates": []},
            "duplicate matching ready candidates": {
                "outcome": "ready",
                "candidates": [
                    ready_candidate([precedent_review()]),
                    ready_candidate([precedent_review()]),
                ],
            },
            "zero matching precedent reviews": {
                "outcome": "ready",
                "candidates": [ready_candidate([])],
            },
            "multiple matching precedent reviews": {
                "outcome": "ready",
                "candidates": [
                    ready_candidate([precedent_review(), precedent_review()])
                ],
            },
        }
        for name, report_payload in cases.items():
            with self.subTest(case=name):
                self.assertIsNone(refused(precedent(report_payload)))

        matching_report = {
            "outcome": "ready",
            "candidates": [ready_candidate([precedent_review()])],
        }
        control = precedent(matching_report)
        self.assertEqual(refused(control), control["sha256"])
        report_path = self.run_dir / "integration-preflight" / control["report"]
        tampered = {"report": control["report"], "sha256": control["sha256"]}
        report_path.write_text(json.dumps(matching_report, indent=2) + "\n")
        self.assertNotEqual(PREFLIGHT.sha256_file(report_path), tampered["sha256"])
        self.assertIsNone(refused(tampered))

    def test_allowlisted_prechange_review_yields_ready_record_with_synthetic_pin(self):
        self.write_review()
        review_dir = self.task_dir / "review"
        review_path = review_dir / "review.md"
        review_path.write_text(
            "Independent synthetic review. Both Standards and Spec axes are complete; "
            "neither found an issue.\n"
        )
        evidence_path = review_dir / "review-evidence.json"
        done_path = review_dir / "done.json"
        evidence = json.loads(evidence_path.read_text())
        capture = PREFLIGHT.find_capture(review_dir, evidence["capture_id"])
        observed = {
            "review_id": review_dir.name,
            "base": capture["base"],
            "head": capture["head"],
            "capture_id": evidence["capture_id"],
            "author_identity": evidence["author_identity"],
            "reviewer_identity": evidence["reviewer_identity"],
            "review_markdown_sha256": PREFLIGHT.sha256_file(review_path),
            "review_evidence_sha256": PREFLIGHT.sha256_file(evidence_path),
            "done_sha256": PREFLIGHT.sha256_file(done_path),
            "capture_manifest_sha256": capture["manifest_sha256"],
            "capture_complete_sha256": capture["complete_sha256"],
            "finding_ids": {axis: [] for axis in PREFLIGHT.AXES},
        }
        precedent_review = {
            field: observed[field]
            for field in PREFLIGHT.LEGACY_REVIEW_SHARED_FIELDS
        }
        precedent_review.update({"review_path": review_dir.name, "finding_count": 0})
        precedent_report = {
            "outcome": "ready",
            "candidates": [
                {
                    "task_id": "task-1",
                    "status": "ready",
                    "reviews": [precedent_review],
                }
            ],
        }
        report_dir = self.run_dir / "integration-preflight"
        report_dir.mkdir()
        report_path = report_dir / "synthetic-precedent.json"
        report_path.write_text(json.dumps(precedent_report) + "\n")
        precedent = {
            "report": report_path.name,
            "sha256": PREFLIGHT.sha256_file(report_path),
        }

        with (
            patch.object(PREFLIGHT, "LEGACY_PRECHANGE_REVIEWS", {"task-1": observed}),
            patch.object(PREFLIGHT, "LEGACY_PRECEDENT", precedent),
        ):
            records, diagnostics = PREFLIGHT.review_records(
                self.task_dir,
                "task-1",
                self.run_dir / "workers.txt",
            )

        self.assertEqual(diagnostics, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["markdown_compatibility"], "allowlisted-pre-change")
        self.assertEqual(records[0]["legacy_precedent_sha256"], precedent["sha256"])
        self.assertEqual(records[0]["finding_count"], 0)

    def test_markdown_heading_finding_is_refused(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "### S1 — MAJOR: Missing validation.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unrecognized nonblank line in the Standards section", result.stdout)

    def test_parser_refuses_specific_malformed_review_branches(self):
        review_dir = self.task_dir / "review"
        review_dir.mkdir()
        review_path = review_dir / "review.md"
        valid_empty_standards = "## Standards\nNo findings.\nSummary: findings=0; worst=none.\n"
        valid_empty_spec = "## Spec\nNo findings.\nSummary: findings=0; worst=none.\n"
        cases = {
            "repeated axis section": (
                valid_empty_standards + "\n## Standards\n",
                "repeats the Standards section",
            ),
            "duplicate finding ID across axes": (
                "## Standards\n- [S1] Finding.\nSummary: findings=1; worst=Finding.\n\n"
                "## Spec\n- [S1] Duplicate finding.\n",
                "repeats finding ID S1",
            ),
            "finding after No findings": (
                "## Standards\nNo findings.\n- [S1] Finding.\n",
                "has a finding after No findings.",
            ),
            "summary not last": (
                valid_empty_standards + "Unexpected trailing text.\n",
                "summary must be the last nonblank line in the Standards section",
            ),
            "missing summary": (
                "## Standards\nNo findings.\n\n" + valid_empty_spec,
                "lacks a Standards summary line",
            ),
            "empty axis without No findings": (
                "## Standards\nSummary: findings=0; worst=none.\n",
                "empty Standards summary requires No findings. and worst=none",
            ),
            "worst none with finding": (
                "## Standards\n- [S1] Finding.\nSummary: findings=1; worst=none.\n",
                "nonempty Standards summary requires a worst-issue description",
            ),
            "worst None variant with finding": (
                "## Standards\n- [S1] Finding.\nSummary: findings=1; worst=None.\n",
                "nonempty Standards summary requires a worst-issue description",
            ),
            "second title": (
                "# Independent review\n# Extra title\n" + valid_empty_standards,
                "unrecognized content outside its axis sections",
            ),
            "content before title": (
                "Introductory text.\n# Independent review\n" + valid_empty_standards,
                "unrecognized content outside its axis sections",
            ),
        }

        for name, (markdown, diagnostic) in cases.items():
            with self.subTest(name=name):
                review_path.write_text(markdown)
                with self.assertRaisesRegex(PREFLIGHT.PreflightError, diagnostic):
                    PREFLIGHT.parse_review_markdown(review_dir)

    def test_other_heading_cannot_hide_a_finding_outside_axis_sections(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Additional findings\n"
            "- [S1] MAJOR · CONFIRMED — Missing validation.\n\n"
            "## Spec\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unsupported level-two heading", result.stdout)

    def test_markdown_summary_count_must_match_finding_entries(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "No findings.\n"
            "Summary: findings=1; worst=Missing validation.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Standards summary count does not match Markdown findings", result.stdout)

    def test_unlabeled_markdown_finding_is_refused(self):
        self.write_review()
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "1. MAJOR · CONFIRMED — Missing validation.\n\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("finding entry must use the new '- [ID] <finding>' format", result.stdout)

    def test_sidecar_finding_missing_from_markdown_is_refused(self):
        finding = {"id": "S1", "disposition": "fixed", "reason": "Corrected the issue."}
        self.write_review(standards_findings=[finding])
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Markdown finding IDs disagree with review-evidence.json", result.stdout)

    def test_finding_id_moved_to_the_wrong_axis_is_refused(self):
        finding = {"id": "S1", "disposition": "fixed", "reason": "Corrected the issue."}
        self.write_review(standards_findings=[finding])
        review_path = self.task_dir / "review" / "review.md"
        review_path.write_text(
            "# Independent review\n\n"
            "## Standards\n\n"
            "No findings.\n"
            "Summary: findings=0; worst=none.\n\n"
            "## Spec\n\n"
            "- [S1] MAJOR · CONFIRMED — Missing validation.\n"
            "Summary: findings=1; worst=Missing validation.\n"
        )

        result = self.command()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Markdown finding IDs disagree with review-evidence.json", result.stdout)

    def test_capture_of_a_different_base_or_head_is_stale(self):
        self.write_review(base=self.head)

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("no complete review capture chain", result.stdout)

    def test_capture_that_ends_before_the_candidate_is_stale(self):
        self.write_review(head=self.base)

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("no complete review capture chain", result.stdout)

    def test_revision_review_requires_unfixed_field(self):
        done_path = self.add_delta_review(unfixed=None)
        done = json.loads(done_path.read_text())
        self.assertNotIn("unfixed", done)

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("'unfixed'", result.stdout)

    def test_revision_review_requires_zero_unfixed_findings(self):
        self.add_delta_review(unfixed=1)

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("unfixed", result.stdout)

    def test_pinned_branch_must_still_point_to_the_reviewed_candidate(self):
        self.git("-C", str(self.repo), "switch", "orch/task-1")
        (self.repo / "README.md").write_text("branch moved\n")
        self.git("-C", str(self.repo), "commit", "-am", "branch moved")
        self.git("-C", str(self.repo), "switch", "main")

        result = self.command(candidate=f"orch/task-1={self.head}")

        self.assertEqual(result.returncode, 1)
        self.assertIn("no longer points", result.stdout)

    def test_author_cannot_review_their_own_candidate(self):
        self.write_review(reviewer="coder-1")

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("reviewer is the candidate author", result.stdout)

    def test_author_identity_must_match_first_task_worker(self):
        self.write_review(reviewer="coder-1")
        evidence_path = self.task_dir / "review" / "review-evidence.json"
        evidence = json.loads(evidence_path.read_text())
        evidence["author_identity"] = "reviewer-1"
        evidence["reviewer_identity"] = "coder-1"
        evidence_path.write_text(json.dumps(evidence) + "\n")

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("author identity does not match", result.stdout)

    def test_both_review_axes_must_be_complete(self):
        self.write_review()
        evidence_path = self.task_dir / "review" / "review-evidence.json"
        evidence = json.loads(evidence_path.read_text())
        evidence["axes"]["spec"]["status"] = "blocked"
        evidence_path.write_text(json.dumps(evidence) + "\n")

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("spec review is incomplete", result.stdout)

    def test_every_finding_needs_a_recorded_disposition(self):
        self.write_review(
            standards_findings=[
                {"id": "S1", "disposition": "fixed", "reason": "Corrected the issue."}
            ]
        )
        response_path = self.task_dir / "review-response.md"
        response_path.write_text("# Review response\n")

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("missing recorded disposition for review/S1", result.stdout)

    def test_complete_full_review_and_contiguous_delta_review_cover_final_head(self):
        self.add_delta_review()

        result = self.command()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence_files = list((self.run_dir / "integration-preflight").glob("*.json"))
        self.assertEqual(len(evidence_files), 1)
        report = json.loads(evidence_files[0].read_text())
        self.assertEqual(report["candidates"][0]["head"], self.head)
        self.assertEqual(
            [review["review_id"] for review in report["candidates"][0]["reviews"]],
            ["review", "review-r2"],
        )

    def test_omitted_rostered_coding_candidate_blocks_batch(self):
        self.write_review()
        self.add_roster_only_candidate()

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("unaccounted coding candidates: task-2", result.stdout)

    def test_omitted_result_candidate_blocks_batch(self):
        self.write_review()
        self.add_result_only_candidate()

        result = self.command()

        self.assertEqual(result.returncode, 1)
        self.assertIn("unaccounted coding candidates: task-2", result.stdout)

    def test_candidate_result_without_task_id_is_rejected(self):
        self.add_result_only_candidate(include_task_id=False)

        result = self.command()

        self.assertEqual(result.returncode, 2)
        self.assertIn("candidate result has no valid task_id", result.stderr)

    def test_deferred_candidate_is_recorded_and_allows_partial_batch(self):
        self.install_review_fixture()
        self.add_roster_only_candidate()

        result = self.command("--defer", "task-2:waiting for review")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report_path = json.loads(result.stdout)["evidence"]
        report = json.loads(Path(report_path).read_text())
        self.assertEqual(report["outcome"], "ready")
        self.assertEqual(
            report["deferred"],
            [{"task_id": "task-2", "reason": "waiting for review"}],
        )


if __name__ == "__main__":
    unittest.main()
