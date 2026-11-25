"""Offline end-to-end admission through preview, launch and resume."""

import json
import os
import subprocess
import sys
import unittest

import test_jobs


class AdmissionGateLaunchTest(unittest.TestCase):
    def setUp(self):
        self.jobs = test_jobs.JobsTest()
        self.jobs.setUp()
        self.addCleanup(self.jobs.doCleanups)

    def set_quota(self, remaining=None, stale=False):
        payload = {"providers": [{"provider": "codex", "state": {"status": "fresh", "stale": stale},
                                 "windows": [{"percentRemaining": remaining}]}]}
        executable = self.jobs.root / "quota-fixture-bin" / "quota-axi"
        executable.write_text("#!/usr/bin/env python3\nprint(" + repr(json.dumps(payload)) + ")\n")

    def test_unresolved_host_default_refuses_before_pane_effect(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", effort="max")
        policy = json.loads(fixture.policy.read_text())
        del policy["model_ladder"]
        fixture.policy.write_text(json.dumps(policy))
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertIn("explicit resolved model", refused["message"])
        self.assertFalse((fixture.root / "events.json").exists())

    def test_host_astra_preview_token_can_be_approved_for_exact_launch(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", model="gpt-6-astra", effort="xhigh")
        code, preview = fixture.call(preview=True)
        self.assertEqual(code, 0, preview)
        token = preview["jobs"][0]["approval_token"]
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertFalse(fixture.run.exists())
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertIn("approval token", refused["message"])
        self.assertFalse((fixture.root / "events.json").exists())
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][0]["approval_token"] = token
        fixture.manifest.write_text(json.dumps(manifest))
        fixture.run = fixture.root / "approved-run"
        code, launched = fixture.call()
        self.assertEqual(code, 0, launched)
        self.assertTrue(any(event["action"] == "start" for event in fixture.events()))

    def test_catalog_display_name_preview_approves_resolved_astra(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", model="GPT-6.2 Astra", effort="xhigh")
        fixture.configure(model_ids={"GPT-6.2 Astra": "gpt-6.2-astra"})
        code, preview = fixture.call(preview=True)
        self.assertEqual(code, 0, preview)
        token = preview["jobs"][0]["approval_token"]
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertIn("approval token", refused["message"])
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][0]["approval_token"] = token
        fixture.manifest.write_text(json.dumps(manifest))
        fixture.run = fixture.root / "approved-alias-run"
        code, launched = fixture.call()
        self.assertEqual(code, 0, launched)
        self.assertTrue(any(event["action"] == "start" for event in fixture.events()))

    def test_unversioned_alias_gets_no_token_and_never_launches(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", model="Astra", effort="xhigh")
        fixture.configure(model_ids={"Astra": "gpt-6.2-astra"})
        code, preview = fixture.call(preview=True)
        self.assertEqual(code, 0, preview)
        self.assertIsNone(preview["jobs"][0]["approval_token"])
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertFalse((fixture.root / "events.json").exists())

    def test_ladder_fallback_to_host_astra_needs_the_preview_token(self):
        fixture = self.jobs
        manifest = json.loads(fixture.manifest.read_text())
        del manifest["jobs"][0]["override"]
        manifest["jobs"][0].update(
            model_level=8,
            routing_assessment={"task_class": "research", "sufficiency_reason": "Fixture.",
                                "difficulty_evidence": {"source": "fixture", "summary": "Hard fixture."}},
            model_fallback={"reason": "unavailable", "evidence": {
                "source": "fixture", "observed_at": "2026-11-24T00:00:00Z",
                "error": {"kind": "unavailable", "message": "Provider returned 503", "code": "503"}}})
        fixture.manifest.write_text(json.dumps(manifest))
        code, preview = fixture.call(preview=True)
        self.assertEqual(code, 0, preview)
        self.assertEqual(preview["jobs"][0]["model"], "gpt-6-astra")
        self.assertRegex(preview["jobs"][0]["approval_token"], r"^[0-9a-f]{64}$")
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertFalse((fixture.root / "events.json").exists())

    def test_refused_assignment_is_not_pinned_so_the_same_run_can_be_approved(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", model="gpt-6.2-astra", effort="xhigh")
        code, preview = fixture.call(preview=True)
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertFalse((fixture.run / "state.json").exists())
        self.assertEqual(len(list((fixture.run / "preflight-holds").iterdir())), 1)
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][0]["approval_token"] = preview["jobs"][0]["approval_token"]
        fixture.manifest.write_text(json.dumps(manifest))
        code, launched = fixture.call()
        self.assertEqual(code, 0, launched)

    def test_added_astra_is_refused_without_changing_the_run(self):
        fixture = self.jobs
        self.assertEqual(fixture.call()[0], 0)
        before = fixture.state()
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][0].update(job_id="added")
        manifest["jobs"][0]["override"].update(model="gpt-6.2-astra", provider="codex", effort="xhigh")
        fixture.manifest.write_text(json.dumps(manifest))
        code, refused = fixture.call("add")
        self.assertEqual(code, 5, refused)
        self.assertIn("approval token", refused["message"])
        self.assertEqual([job["spec"]["job_id"] for job in fixture.state()["jobs"]],
                         [job["spec"]["job_id"] for job in before["jobs"]])

    def test_held_codex_job_does_not_starve_an_independent_provider(self):
        fixture = self.jobs
        fixture.write_jobs(2)
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][1]["override"] = {"instruction": "Use Claude.", "runtime": "claude-code",
                                           "provider": "claude", "model": "claude-sonnet-5-5",
                                           "effort": "low"}
        fixture.manifest.write_text(json.dumps(manifest))
        self.set_quota(10)
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertIn("10%", refused["message"])
        jobs = {job["spec"]["job_id"]: job for job in fixture.state()["jobs"]}
        self.assertEqual((jobs["job0"]["phase"], jobs["job0"]["admission_acquired"]), ("pending", False))
        self.assertIn("10%", jobs["job0"]["issue"])
        self.assertEqual(jobs["job1"]["phase"], "submitted")

    def test_changed_task_invalidates_preview_approval_before_any_pane_effect(self):
        fixture = self.jobs
        fixture.write_jobs(1, provider="codex", model="gpt-6-astra", effort="xhigh")
        code, preview = fixture.call(preview=True)
        self.assertEqual(code, 0, preview)
        manifest = json.loads(fixture.manifest.read_text())
        manifest["jobs"][0]["approval_token"] = preview["jobs"][0]["approval_token"]
        fixture.manifest.write_text(json.dumps(manifest))
        fixture.task.write_text("A different task than the approved preview.\n")
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertFalse((fixture.root / "events.json").exists())

    def test_floor_blocks_run_and_resume_then_launches_when_quota_recovers(self):
        fixture = self.jobs
        self.set_quota(10)
        code, refused = fixture.call()
        self.assertEqual(code, 5, refused)
        self.assertIn("10%", refused["message"])
        self.assertFalse((fixture.root / "events.json").exists())
        self.set_quota(80, stale=True)
        code, refused = fixture.call("resume")
        self.assertEqual(code, 5, refused)
        self.assertIn("stale or unreadable", refused["message"])
        self.assertFalse((fixture.root / "events.json").exists())
        self.set_quota(80)
        code, launched = fixture.call("resume")
        self.assertEqual(code, 0, launched)
        self.assertTrue(any(event["action"] == "start" for event in fixture.events()))

    def test_preflight_jail_default_remains_exempt_at_zero_host_quota(self):
        fixture = self.jobs
        fixture.write_jobs(1, kinds=["deep_research"])
        self.set_quota(0, stale=True)
        code, launched = fixture.call()
        self.assertEqual(code, 0, launched)
        self.assertTrue(any(event["action"] == "jail" for event in fixture.events()))

    def test_direct_admission_dry_run_token_round_trip(self):
        fixture = self.jobs
        cli = test_jobs.PACKAGE / "scripts/herdr-admission.py"
        argv = [sys.executable, str(cli), "acquire", "--provider", "codex",
                "--model", "gpt-6.2-astra", "--effort", "xhigh", "--lease-id", "direct-approved"]
        def invoke(*extra):
            process = subprocess.run([*argv, *extra], capture_output=True, text=True,
                                     env=os.environ.copy(), timeout=5)
            return process.returncode, json.loads(process.stdout)
        code, preview = invoke("--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertFalse(fixture.admission_dir.exists())
        code, refused = invoke()
        self.assertEqual(code, 2, refused)
        self.assertIn("approval token", refused["message"])
        code, acquired = invoke("--approve-token", preview["approval_token"])
        self.assertEqual(code, 0, acquired)
        self.assertTrue(acquired["admitted"])
        self.assertEqual(acquired["lease_id"], "direct-approved")


if __name__ == "__main__":
    unittest.main()
