import copy
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE / "scripts/herdr-jobs.py"
DRIVER = PACKAGE / "tests/driver.py"
POLICY = PACKAGE / "launch-policy.json"
ALLOCATOR = PACKAGE / "scripts/lease-worktree.py"
sys.path.insert(0, str(PACKAGE / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from herdr_jobs.engine import Engine
from herdr_jobs.cli import preview_runtime_argv
from herdr_jobs.admission import AdmissionStore
from herdr_jobs.store import CoordinatorCheckpointStore
from herdr_jobs.transport import Deadline, NativeTransport
from fake_host import FakeHost
from support import isolate_admission_state
from herdr_jobs.records import JobError, digest, encoded, prepare, run_lock


def started_or_refused(jobs):
    return all(job["phase"] == "submitted" or (job["admission_wait"] or {}).get("reason") == "capacity"
               for job in jobs)


class JobsTest(unittest.TestCase):
    # For calls that end as soon as every job settles: only a slow computer waits this long.
    SETTLE_LIMIT = 8
    TAKEOVER_EFFECT_ACTIONS = frozenset(("split", "move", "start", "prompt", "jail"))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=PACKAGE / "tests")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.jail_root = self.root / "test-jail"
        self.jail_work = self.jail_root / "work"
        self.jail_work.mkdir(parents=True)
        self.admission_dir = self.root / "shared-admission"
        isolate_admission_state(self, self.admission_dir)
        self.run = self.root / "run"
        self.task = self.root / "task ' $(data).md"
        self.task.write_text("Inspect the assigned fixture. Literal `printf secret` and $(touch SHOULD_NOT_EXIST).\n")
        self.context_test = self.jail_work / "acceptance_test.md"
        self.context_fixture = self.jail_work / "fixture-input.json"
        self.context_test.write_text("The jailed worker must read this acceptance test.\n")
        self.context_fixture.write_text('{"fixture": true}\n')
        self.policy = self.root / "policy.json"
        self.policy.write_bytes(POLICY.read_bytes())
        (self.root / "model-menu.csv").write_bytes((PACKAGE / "model-menu.csv").read_bytes())
        self.manifest = self.root / "manifest.json"
        self.fixture = self.root / "fixture.json"
        self.write_jobs(1)
        self.configure()

    def write_jobs(self, count, kinds=None, runtime="codex", concurrency=None, provider=None, model=None, effort=None):
        jobs = []
        for index in range(count):
            kind = kinds[index] if kinds else "ordinary"
            job = {"job_id": f"job{index}", "name": f"Fixture {index}", "task_kind": kind,
                   "task_file": str(self.task), "cwd": str(self.root), "output_expectation": "A fixture report.",
                   "writes_repository": False}
            if kind == "deep_research":
                job["required_context"] = [
                    {"path": str(self.context_test), "kind": "test", "purpose": "Jail acceptance test."},
                    {"path": str(self.context_fixture), "kind": "fixture", "purpose": "Jail input fixture."},
                ]
            if kind == "ordinary":
                override = {"runtime": runtime, "instruction": f"Use {runtime.capitalize()} for this fixture."}
                if provider is not None:
                    override["provider"] = provider
                if model is not None:
                    override["model"] = model
                if effort is not None:
                    override["effort"] = effort
                job["override"] = override
                if (provider == "llama-local" and model == "qwen3.8-27b-uncensored"
                        and effort == "medium"):
                    acceptance = self.root / f"acceptance-{index}.py"
                    acceptance.write_text("# Local lane acceptance fixture.\n")
                    job.update(
                        local_lane=True, writes_repository=True,
                        editable_paths=[str(self.root / f"editable-{index}.txt")],
                        task_class="summary",
                        local_lane_scope={"network_access": False, "credential_access": False,
                                          "credentials_in_environment": False,
                                          "destructive_actions": False},
                        repository_worktree={"schema_version": 1, "path": str(self.root),
                                             "lease_id": f"lease-{index}", "lease_holder": "test-request",
                                             "repo_root": str(self.root), "git_common_dir": str(self.root / ".git"),
                                             "base_commit": "a" * 40},
                        acceptance_tests=[str(acceptance)],
                        independent_validator={"argv": [sys.executable, "validate.py", "{output_dir}"]},
                    )
            jobs.append(job)
        manifest = {"schema_version": 1, "request_id": "test-request", "jobs": jobs}
        if concurrency is not None:
            manifest["concurrency"] = concurrency
        self.manifest.write_text(json.dumps(manifest))

    def write_add_job(self, job_id="job-added", task_id="task-added", revision=1,
                      runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium",
                      retry_override=None, local_lane=True):
        add_manifest = self.root / "add-manifest.json"
        job = {"job_id": job_id, "name": "Incremental fixture", "task_kind": "ordinary",
               "task_file": str(self.task), "cwd": str(self.root),
               "output_expectation": "A fixture report.", "writes_repository": bool(local_lane),
               "worker_result": {"task_id": task_id, "assignment_revision": revision},
               "override": {"runtime": runtime, "instruction": f"Use {runtime} with {model}."}}
        if provider is not None:
            job["override"]["provider"] = provider
        if model is not None:
            job["override"]["model"] = model
        if effort is not None:
            job["override"]["effort"] = effort
        if local_lane:
            acceptance = self.root / f"{job_id}-acceptance.py"
            acceptance.write_text("# Local lane acceptance fixture.\n")
            job.update(
                local_lane=True,
                editable_paths=[str(self.root / f"{job_id}-editable.txt")],
                task_class="summary",
                local_lane_scope={"network_access": False, "credential_access": False,
                                  "credentials_in_environment": False,
                                  "destructive_actions": False},
                repository_worktree={"schema_version": 1, "path": str(self.root),
                                     "lease_id": "lease-added", "lease_holder": "test-request",
                                     "repo_root": str(self.root), "git_common_dir": str(self.root / ".git"),
                                     "base_commit": "a" * 40},
                acceptance_tests=[str(acceptance)],
                independent_validator={"argv": [sys.executable, "validate.py", "{output_dir}"]},
            )
        manifest = {"schema_version": 1, "request_id": "test-request", "jobs": [job]}
        if retry_override is not None:
            manifest["retry_override"] = retry_override
        add_manifest.write_text(json.dumps(manifest))
        self.manifest = add_manifest

    def prepare_pi_retry_run(self, retry_override):
        global_agent = self.root / "pi-global"
        global_agent.mkdir()
        (global_agent / "settings.json").write_text('{"retry":{"enabled":true,"maxRetries":2}}')
        (global_agent / "auth.json").write_text("{}")

        self.write_jobs(1, runtime="pi", provider="codex", model="gpt-6-luna", effort="low")
        manifest = json.loads(self.manifest.read_text())
        manifest["retry_override"] = retry_override
        self.manifest.write_text(json.dumps(manifest))
        return global_agent

    def configure(self, **kwargs):
        self.fixture.write_text(json.dumps({"request_id": "test-request", **kwargs}))

    def argv(self, operation="run", real=False, **kwargs):
        args = [sys.executable, "-B", str(SCRIPT if real else DRIVER), operation,
                "--run-dir", str(self.run), "--host-contract", str(self.fixture), "--wait-seconds", "0.3"]
        if operation in ("run", "add"):
            args += ["--manifest", str(self.manifest), "--policy", str(self.policy)]
        for key, value in kwargs.items():
            args += ["--" + key.replace("_", "-")]
            if value is not True:
                args.append(str(value))
        return args

    def call(self, operation="run", real=False, **kwargs):
        env = os.environ.copy()
        env["PII_JAIL_S0_TEST_ROOT"] = str(self.jail_root)
        env["HOME"] = str(self.home)
        process = subprocess.run(self.argv(operation, real, **kwargs), capture_output=True, text=True,
                                 cwd=self.root, timeout=10, env=env)
        self.assertEqual(process.stderr, "", process.stderr)
        return process.returncode, json.loads(process.stdout)

    def run_until(self, done, wait_seconds=0.3):
        """Run, then resume until done(saved jobs): a call ends at its limit, however little it launched."""
        started = time.monotonic()
        code, result = self.call(wait_seconds=wait_seconds)
        # Only a call that used its whole limit may be continued; one that gave up early is a fault.
        # A refused launch also ends a call early, by design.
        used_limit = time.monotonic() - started >= wait_seconds or "refusal" in result
        while not done(jobs := self.state()["jobs"]):
            seen = [(job["phase"], job["issue"], job["admission_wait"]) for job in jobs]
            self.assertTrue(used_limit, f"the first call ended before its limit: {seen}")
            self.assertLess(time.monotonic() - started, 30, f"the launches did not finish: {seen}")
            code, result = self.call("resume", wait_seconds=1.2)
        return code, result

    def events(self):
        return json.loads((self.root / "events.json").read_text())

    def state(self):
        return json.loads((self.run / "state.json").read_text())

    def configure_repository_writer(self, *, merge_candidate):
        repo = self.root / "candidate-repo"
        repo.mkdir()

        def git(*args):
            return subprocess.run(["git", *args], check=True, capture_output=True,
                                  text=True).stdout.strip()

        git("-C", str(repo), "init", "-q")
        git("-C", str(repo), "branch", "-m", "main")
        git("-C", str(repo), "config", "user.name", "Offline Test")
        git("-C", str(repo), "config", "user.email", "offline@example.invalid")
        (repo / "base.txt").write_text("base\n")
        git("-C", str(repo), "add", "base.txt")
        git("-C", str(repo), "commit", "-qm", "base")
        base = git("-C", str(repo), "rev-parse", "HEAD")
        environment = {**os.environ, "HOME": str(self.home)}
        acquired = subprocess.run(
            [sys.executable, str(ALLOCATOR), "acquire", "--repo", str(repo),
             "--lease-holder", "task-finish", "--expected-base", base],
            cwd=self.root, env=environment, capture_output=True, text=True, timeout=15)
        self.assertEqual(acquired.returncode, 0, acquired.stderr)
        record = json.loads(acquired.stdout)
        worktree = Path(record["path"])
        git("-C", str(worktree), "switch", "-c", "candidate")
        (worktree / "candidate.txt").write_text("candidate\n")
        git("-C", str(worktree), "add", "candidate.txt")
        git("-C", str(worktree), "commit", "-qm", "candidate")
        head = git("-C", str(worktree), "rev-parse", "HEAD")
        if merge_candidate:
            git("-C", str(repo), "merge", "--no-ff", "-qm", "merge candidate", "candidate")

        manifest = json.loads(self.manifest.read_text())
        job = manifest["jobs"][0]
        job["cwd"] = record["path"]
        job["writes_repository"] = True
        job["repository_worktree"] = record
        job["editable_paths"] = [str(worktree / "candidate.txt")]
        job["worker_result"] = {"task_id": "task-finish", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        candidate = {"repo": "fixture/repo", "branch": "candidate", "base": base, "head": head}
        self.configure(worker_results={"job0": {"candidate": candidate}})
        return record, candidate

    def restore_pending_checkpoint(self, task_kind):
        state = self.state()
        request = state["request"]
        spec = request["jobs"][0]
        spec["task_kind"] = task_kind
        if task_kind == "shopping":
            # Simulate a checkpoint saved under the old advertised policy.
            request["policy"]["routes"]["shopping"] = {"mode": "jail", "runtime": "codex"}
            spec["route"] = copy.deepcopy(request["policy"]["routes"]["shopping"])
            spec["kind"] = request["policy"]["runtime_kinds"][spec["route"]["runtime"]]
        job = state["jobs"][0]
        job["spec"] = copy.deepcopy(spec)
        job.update(phase="pending", pane_id=None, pending_effect=None, settled=False,
                   observed=None, activity_seen=False, collection=None, collection_error=None,
                   issue=None, admission_acquired=False)
        if task_kind == "shopping":
            suffix = f"c9-{digest(request['request_id'].encode())[:12]}/{spec['job_id']}-{job['attempt_id']}"
            job["host_output"] = str(self.root / "export" / suffix)
            job["worker_output"] = str(Path("/worker-workspace") / suffix)
        state["request_digest"] = digest(encoded(request))
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        (self.root / "events.json").write_text("[]")
        return (self.run / "state.json").read_bytes()

    def test_codex_pending_start_predicate_matches_only_managed_codex_starts(self):
        job = {"spec": {"route": {"mode": "agent", "runtime": "codex"}}}
        pending = {"action": "start", "started_at": "fixture"}
        self.assertTrue(Engine.is_codex_pending_start(job, pending))
        self.assertFalse(Engine.is_codex_pending_start(job, None))
        self.assertFalse(Engine.is_codex_pending_start(job, {"action": "prompt"}))
        for route in ({"mode": "jail", "runtime": "codex"},
                      {"mode": "agent", "runtime": "other"}):
            with self.subTest(route=route):
                non_codex_job = {"spec": {"route": route}}
                self.assertFalse(Engine.is_codex_pending_start(non_codex_job, pending))

    def test_preview_has_no_writes_or_transport_calls(self):
        code, result = self.call(real=True, preview=True)
        self.assertEqual((code, result["batch_state"], result["concurrency"]), (0, "preview", 4))
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_run_and_add_preview_report_symlink_scope_conflict_without_launching(self):
        allowed = self.root / "installed"
        allowed.mkdir()
        target = self.root / "repo-unit.service"
        target.write_text("fixture unit\n")
        link = allowed / "fixture.service"
        link.symlink_to(target)
        self.task.write_text(f"Edit `{link}` in its backing repository.\n")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["editable_paths"] = [str(allowed)]
        self.manifest.write_text(json.dumps(manifest))

        for operation in ("run", "add"):
            with self.subTest(operation=operation):
                code, result = self.call(operation, real=True, preview=True)
                self.assertEqual((code, result["batch_state"]), (0, "preview"))
                warnings = result["jobs"][0]["edit_scope_warnings"]
                self.assertEqual(warnings[0]["resolved_path"], str(target))
                self.assertEqual(warnings[0]["reason"], "symlink_outside_editable_paths")
                self.assertFalse(self.run.exists())
                self.assertFalse((self.root / "events.json").exists())
                self.assertEqual(target.read_text(), "fixture unit\n")

    def test_preflight_rejects_output_destinations_before_launch(self):
        for task, destination in (
                ("Place the report at /tmp/review.md.", "/tmp/review.md"),
                ("Write report.md in ./reports/.", "./reports/"),
                ("Do not write report.md in cwd. Write report.md in /tmp/elsewhere.", "/tmp/elsewhere"),
                ("Save the report under ./out.", "./out"),
                ("Write result.md to ../out.", "../out"),
                ("Place the output in reports/review.md.", "reports/review.md"),
                ("Place the report at `/tmp/review.md`.", "/tmp/review.md"),
                ('Save the result under "./review output/result.md".', "./review output/result.md"),
                ('Save the report to "review output.md".', "review output.md"),
                ("Write report.md to '~/review output/report.md'.", "~/review output/report.md"),
                ("Put the report at /tmp/review.md.", "/tmp/review.md"),
                ("Store the output under ./out.", "./out"),
                ("Create `result.md` in /tmp/out.", "/tmp/out"),
                ("Save the report to review.md.", "review.md")):
            with self.subTest(task=task):
                self.task.write_text(task)

                code, result = self.call("run", preview=True)

                self.assertEqual(code, 2, result)
                self.assertEqual(result["error"], "invalid_input")
                self.assertEqual(result["message"],
                                 f"job0: task file {self.task} declares conflicting output directory: {destination!r}")
                self.assertFalse(self.run.exists())
                self.assertFalse((self.root / "events.json").exists())

    def test_preflight_accepts_source_references_and_assigned_output_directory(self):
        for task in (
                "Inspect the report at /tmp/input.md, then save the report in the assigned output directory.",
                "Read ../fixtures/input.json. Write report.md in the assigned output directory.",
                "Output directory: the assigned output directory\nEditable path: the output directory\n",
                "Save the report in JSON.",
                "Write result.md to the output directory."):
            with self.subTest(task=task):
                self.task.write_text(task)

                code, result = self.call("run", real=True, preview=True)

                self.assertEqual((code, result["batch_state"]), (0, "preview"))
                self.assertFalse(self.run.exists())
                self.assertFalse((self.root / "events.json").exists())

    def test_preflight_accepts_negated_conflicting_destination(self):
        self.task.write_text("Do not write report.md in cwd. Write it in the assigned output directory.")

        code, result = self.call("run", real=True, preview=True)

        self.assertEqual(code, 0, result)
        self.assertEqual(result["batch_state"], "preview")
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_preflight_rejects_plural_editable_paths_before_launch(self):
        self.task.write_text("Editable paths: /tmp/elsewhere")

        code, result = self.call("run", preview=True)

        self.assertEqual(code, 2, result)
        self.assertEqual(result["error"], "invalid_input")
        self.assertEqual(result["message"],
                         f"job0: task file {self.task} declares conflicting editable directory: '/tmp/elsewhere'")
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_preflight_rejects_markdown_output_directory_before_launch(self):
        self.task.write_text("**Output directory:** /tmp/elsewhere")

        code, result = self.call("run", preview=True)

        self.assertEqual(code, 2, result)
        self.assertEqual(result["error"], "invalid_input")
        self.assertEqual(result["message"],
                         f"job0: task file {self.task} declares conflicting output directory: '/tmp/elsewhere'")
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_claude_preview_exposes_model_and_effort_arguments(self):
        job = {"route": {"runtime": "claude-code"}, "model": "claude-opus-5-5",
               "override": {"effort": "high"}}
        self.assertEqual(preview_runtime_argv(job),
                         ["--model", "claude-opus-5-5", "--effort", "high"])

    def test_claude_done_artifact_and_receipt_collect_after_managed_prompt(self):
        self.write_jobs(1, runtime="claude-code", provider="claude",
                        model="claude-sonnet-5-5", effort="medium")
        self.configure(done_marker=True)
        code, result = self.call()
        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        job = result["jobs"][0]
        self.assertEqual(job["provider"], "claude")
        self.assertTrue(job["settled"])
        self.assertEqual(result["provider_active"], {"claude": 0})
        collected = {item["source"]: Path(item["path"]).read_text()
                     for item in job["collection"]["artifacts"]}
        self.assertEqual(collected, {"result.md": "Independent fixture result.\n", "DONE": "ready\n"})
        actions = [event["action"] for event in self.events()]
        self.assertEqual(actions.count("start"), 1)
        self.assertEqual(actions.count("prompt"), 1)
        self.assertLess(actions.index("observe"), actions.index("prompt"))
        events_before_status = len(self.events())
        self.call("status")
        self.assertFalse(any(event["action"] in ("start", "prompt", "split", "move")
                             for event in self.events()[events_before_status:]))

    def test_claude_done_without_receipt_does_not_prove_prompt_delivery(self):
        self.write_jobs(1, runtime="claude-code", provider="claude",
                        model="claude-sonnet-5-5", effort="medium")
        self.configure(done_marker=True, jobs={"job0": "missing"})
        _, result = self.call()
        job = result["jobs"][0]
        self.assertTrue((Path(self.state()["jobs"][0]["host_output"]) / "DONE").exists())
        self.assertFalse(job["settled"])
        self.assertIsNone(job["collection"])
        self.assertEqual(result["provider_active"], {"claude": 1})

    def test_claude_and_codex_jobs_use_independent_admission_capacity(self):
        self.write_jobs(3, concurrency=3, model="gpt-6-luna", effort="low")
        manifest = json.loads(self.manifest.read_text())
        for job in manifest["jobs"][1:]:
            job["override"] = {"instruction": "Use Claude.", "runtime": "claude-code", "provider": "claude",
                               "model": "claude-sonnet-5-5", "effort": "medium"}
        self.manifest.write_text(json.dumps(manifest))
        policy = json.loads(self.policy.read_text())
        policy["provider_admission"]["provider_caps"].update(codex=1, claude=1)
        self.policy.write_text(json.dumps(policy))
        self.configure(jobs={"job0": "working", "job1": "working", "job2": "working"})
        _, result = self.run_until(started_or_refused)
        self.assertEqual(result["provider_active"], {"codex": 1, "claude": 1})
        self.assertEqual([job["phase"] for job in result["jobs"]], ["submitted", "submitted", "pending"])
        self.assertEqual(result["jobs"][2]["admission_wait"]["provider"], "claude")
        self.assertFalse(any(event["job_id"] == "job2" for event in self.events()))

    def test_claude_pool_backoff_leaves_codex_jobs_admissible(self):
        self.write_jobs(2, concurrency=2, model="gpt-6-luna", effort="low")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][1]["override"] = {
            "instruction": "Use Claude.", "runtime": "claude-code", "provider": "claude",
            "model": "claude-sonnet-5-5", "effort": "medium"}
        self.manifest.write_text(json.dumps(manifest))
        AdmissionStore(self.admission_dir).note_rate_limit("claude-code", "*", 60, "fixture")
        self.configure(jobs={"job0": "working"})
        _, result = self.call()
        self.assertEqual(result["provider_active"], {"codex": 1, "claude": 0})
        self.assertEqual(result["jobs"][0]["phase"], "submitted")
        self.assertEqual(result["jobs"][1]["admission_wait"]["reason"], "backoff")
        self.assertFalse(any(event["job_id"] == "job1" for event in self.events()))

    def test_shopping_admission_refuses_managed_route_with_host_pane_command(self):
        self.write_jobs(1, ["shopping"])
        code, result = self.call(preview=True)
        self.assertEqual((code, result.get("error")), (5, "decision_needed"), result)
        self.assertIn("direct Pi jail command", result["message"])
        self.assertIn("jail-routing.md", result["message"])
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_policy_lists_only_supported_routes_and_deep_research_remains_available(self):
        policy = json.loads(POLICY.read_text())
        self.assertEqual(set(policy["routes"]), {"ordinary", "deep_research"})
        self.write_jobs(1, ["deep_research"])
        code, result = self.call(preview=True)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["jobs"][0]["route"], {"mode": "jail", "runtime": "pi"})

    def test_resume_refuses_legacy_pending_shopping_checkpoint_without_launch_effects(self):
        self.call()
        checkpoint = self.restore_pending_checkpoint("shopping")

        code, result = self.call("resume")

        self.assertEqual((code, result.get("error")), (5, "decision_needed"), result)
        self.assertIn("direct Pi jail command", result["message"])
        self.assertIn("jail-routing.md", result["message"])
        self.assertEqual(self.events(), [])
        self.assertEqual((self.run / "state.json").read_bytes(), checkpoint)

    def test_resume_relaunches_pending_ordinary_checkpoint(self):
        self.call()
        self.restore_pending_checkpoint("ordinary")

        code, result = self.call("resume")

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)

    def test_zero_budget_is_local_only_and_returns_continuation(self):
        code, result = self.call(real=True, wait_seconds=0)
        self.assertEqual((code, result["batch_state"]), (0, "checkpointed"))
        self.assertFalse((self.root / "events.json").exists())
        self.assertFalse((self.run / "state.json").exists())
        self.assertIn("--manifest", result["next_action"]["argv"])
        self.call()
        before = self.events()
        code, result = self.call("status", real=True, wait_seconds=0)
        self.assertEqual((code, result["batch_state"]), (0, "collected"))

    def test_status_summary_is_fixed_table_and_zero_budget_is_local_only(self):
        self.call()
        before = (self.run / "state.json").read_bytes()
        command = [sys.executable, str(SCRIPT), "status", "--run-dir", str(self.run),
                   "--wait-seconds", "0", "--summary"]
        completed = subprocess.run(command, cwd=PACKAGE, text=True, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((self.run / "state.json").read_bytes(), before)
        self.assertTrue(completed.stdout.splitlines()[0].startswith("job"))
        self.assertEqual([value.strip() for value in completed.stdout.splitlines()[0].split("|")],
                         ["job", "pane", "state", "disposition", "lease"])
        self.assertIn("job0", completed.stdout)
        self.assertIn("managed-", completed.stdout)
        self.assertNotIn("batch_state", completed.stdout)
        self.assertEqual((self.run / "state.json").read_bytes(), before)

    def test_waits_use_monotonic_deadline_for_nonfocused_active_job(self):
        self.configure(jobs={"job0": "working"})
        self.call(wait_seconds=0.3)
        self.configure(focused=False,
                       observation={"state": "working", "identity_verified": True,
                                    "prompt_verified": True})

        class FakeClock:
            now = 0.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        for status_only in (True, False):
            with self.subTest(status_only=status_only):
                clock = FakeClock()
                before = sum(event["action"] == "observe" for event in self.events())
                with patch("herdr_jobs.transport.time.monotonic", clock.monotonic), \
                        patch("herdr_jobs.engine.time.sleep", clock.sleep):
                    deadline = Deadline(1.0)
                    engine = Engine(self.run, FakeHost(self.fixture, deadline), deadline,
                                    admission_store=AdmissionStore(self.admission_dir))
                    engine.load()
                    engine.drive(status_only=status_only)

                self.assertAlmostEqual(clock.now, 1.0)
                observations = sum(event["action"] == "observe" for event in self.events()) - before
                self.assertGreaterEqual(observations, 10)
        self.assertFalse(self.state()["jobs"][0]["observed"]["prompt_verified"])

    def test_status_and_resume_wait_through_unverified_observations_until_settled(self):
        for status_only in (True, False):
            with self.subTest(status_only=status_only):
                self.run = self.root / f"run-wait-{status_only}"
                self.configure(jobs={"job0": "unverified_working"})
                self.call(wait_seconds=0.3)
                self.assertFalse(self.state()["jobs"][0]["settled"])

                class FakeClock:
                    now = 0.0

                    def monotonic(self):
                        return self.now

                    def sleep(self, seconds):
                        self.now += seconds

                clock = FakeClock()
                observations = [
                    {"state": "working", "identity_verified": False},
                    {"state": "working", "identity_verified": False},
                    {"state": "done", "identity_verified": True},
                ]
                with patch("herdr_jobs.transport.time.monotonic", clock.monotonic), \
                        patch("herdr_jobs.engine.time.sleep", clock.sleep):
                    deadline = Deadline(1.0)
                    host = FakeHost(self.fixture, deadline)
                    engine = Engine(self.run, host, deadline,
                                    admission_store=AdmissionStore(self.admission_dir))
                    engine.load()
                    with patch.object(host, "observe", side_effect=observations) as observe:
                        engine.drive(status_only=status_only)

                self.assertEqual(observe.call_count, 3)
                self.assertGreater(clock.now, 0)
                self.assertTrue(engine.state["jobs"][0]["settled"])

    def test_verified_working_activity_is_deduplicated_per_attempt(self):
        job = {
            "attempt_id": "current-attempt",
            "pane_id": "fixture-pane",
            "history": [{"action": "working_observed", "attempt_id": "older-attempt"}],
            "spec": {"route": {"mode": "agent"}},
            "observed": {"state": "working", "identity_verified": True,
                         "prompt_verified": False},
        }
        self.assertFalse(Engine.has_verified_working_activity(job))

        verified = {"state": "working", "identity_verified": True,
                    "prompt_verified": True, "observed_at": "fixture-time"}
        Engine.remember_verified_working_activity(job, verified)
        Engine.remember_verified_working_activity(job, verified)
        job["observed"] = {**verified, "prompt_verified": False}

        self.assertTrue(Engine.has_verified_working_activity(job))
        self.assertEqual([item["attempt_id"] for item in job["history"]
                          if item["action"] == "working_observed"],
                         ["older-attempt", "current-attempt"])

    def test_run_lock_retries_only_until_monotonic_deadline(self):
        lock_root = self.root / "locked-run"
        lock_root.mkdir()
        lock_path = lock_root / ".lock"
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

        class FakeClock:
            now = 0.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = FakeClock()
        try:
            with patch("herdr_jobs.transport.time.monotonic", clock.monotonic), \
                    patch("herdr_jobs.records.time.sleep", clock.sleep):
                deadline = Deadline(0.25)
                with self.assertRaises(JobError) as raised:
                    with run_lock(lock_root, deadline):
                        self.fail("contended lock was acquired")
            self.assertEqual(raised.exception.kind, "unavailable_capability")
            self.assertAlmostEqual(clock.now, 0.25)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def test_status_default_json_output_is_unchanged(self):
        self.call()
        before = self.events()
        command = [sys.executable, str(SCRIPT), "status", "--run-dir", str(self.run),
                   "--wait-seconds", "0"]
        completed = subprocess.run(command, cwd=PACKAGE, text=True, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, encoded(json.loads(completed.stdout)).decode() + "\n")
        self.assertEqual(self.events(), before)

    def test_add_appends_one_worker_to_a_persistent_run_without_replaying_old_jobs(self):
        self.call()
        prior_state = self.state()
        prior_attempt = prior_state["jobs"][0]["attempt_id"]
        self.write_add_job()

        code, result = self.call("add", wait_seconds=1)

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        state = self.state()
        self.assertEqual([job["spec"]["job_id"] for job in state["jobs"]], ["job0", "job-added"])
        self.assertEqual(state["jobs"][0]["attempt_id"], prior_attempt)
        self.assertEqual(sum(event["action"] == "start" and event["job_id"] == "job0"
                             for event in self.events()), 1)
        self.assertEqual(state["jobs"][1]["provider"], "llama-local")
        self.assertEqual(state["jobs"][1]["resolved_model"], "qwen3.8-27b-uncensored")

    def stage_jail_context(self, generation):
        build = self.jail_root / "build"
        context = build / f"ctx-{generation}"
        context.mkdir(parents=True)
        for path in (self.context_test, self.context_fixture):
            (context / path.name).write_bytes(path.read_bytes())
        (build / "current").write_text(f"{generation}\n", encoding="ascii")
        self.context_test = context / self.context_test.name
        self.context_fixture = context / self.context_fixture.name

    def test_add_collects_an_unrelated_job_after_finished_jail_context_rotates(self):
        self.stage_jail_context("old")
        self.write_jobs(1, ["deep_research"])
        code, result = self.call(wait_seconds=self.SETTLE_LIMIT)
        self.assertEqual((code, result.get("batch_state")), (0, "collected"), result)
        prior_attempt = self.state()["jobs"][0]["attempt_id"]
        self.stage_jail_context("new")
        self.write_add_job(provider="claude", model="claude-sonnet-5-6", local_lane=False)

        code, result = self.call("add", wait_seconds=self.SETTLE_LIMIT)

        self.assertEqual((code, result.get("batch_state")), (0, "collected"), result)
        jobs = self.state()["jobs"]
        self.assertEqual([job["spec"]["job_id"] for job in jobs], ["job0", "job-added"])
        self.assertEqual(jobs[0]["attempt_id"], prior_attempt)
        self.assertEqual(sum(event["action"] == "jail" for event in self.events()), 1)

    def prepare_add_after_working_jail_context_rotates(self):
        self.stage_jail_context("old")
        self.write_jobs(1, ["deep_research"])
        self.configure(jobs={"job0": "working"})
        _, result = self.call(wait_seconds=1)
        job = result["jobs"][0]
        self.assertEqual((job["phase"], job["observed"]["state"], job["settled"]),
                         ("submitted", "working", False))
        prior = self.state()["jobs"][0]
        self.stage_jail_context("new")
        self.write_add_job(provider="claude", model="claude-sonnet-5-6", local_lane=False)
        return prior

    def test_add_collects_an_unrelated_job_while_rotated_jail_job_keeps_working(self):
        prior = self.prepare_add_after_working_jail_context_rotates()

        code, result = self.call("add", wait_seconds=2)

        self.assertEqual((code, result.get("batch_state")), (0, "active"), result.get("message"))
        working, added = result["jobs"]
        self.assertEqual(working["attempt_id"], prior["attempt_id"])
        self.assertEqual(working["observed"]["state"], "working")
        self.assertFalse(working["settled"])
        self.assertEqual((added["job_id"], added["collection"]["outcome"]), ("job-added", "complete"))
        self.assertEqual(sum(event["action"] == "jail" for event in self.events()), 1)

    def test_add_collects_after_a_rotated_jail_job_exits_between_calls(self):
        prior = self.prepare_add_after_working_jail_context_rotates()
        self.configure(jobs={"job0": "exited_jail"})
        FakeHost(self.fixture, None).receipt(prior, "normal")

        code, result = self.call("add", wait_seconds=self.SETTLE_LIMIT)

        self.assertEqual((code, result.get("batch_state")), (0, "collected"), result.get("message"))
        exited, added = result["jobs"]
        self.assertEqual((exited["attempt_id"], exited["observed"]["state"]),
                         (prior["attempt_id"], "exited"))
        self.assertEqual(added["job_id"], "job-added")
        self.assertEqual(sum(event["action"] == "jail" for event in self.events()), 1)

    def test_add_refuses_a_pending_job_whose_jail_context_rotated(self):
        self.stage_jail_context("old")
        stale_test = self.context_test
        self.write_jobs(2, ["ordinary", "deep_research"], runtime="pi", concurrency=1,
                        provider="claude", model="claude-sonnet-5-6", effort="medium")
        self.configure(jobs={"job0": "working"})
        _, result = self.call(wait_seconds=2)
        self.assertEqual([job["phase"] for job in result["jobs"]], ["submitted", "pending"])
        state_path = self.run / "state.json"
        prior_state = state_path.read_bytes()
        self.stage_jail_context("new")
        self.write_add_job(provider="claude", model="claude-sonnet-5-6", local_lane=False)
        manifest = json.loads(self.manifest.read_text())
        manifest["concurrency"] = 1
        self.manifest.write_text(json.dumps(manifest))

        code, result = self.call("add", wait_seconds=2)

        self.assertEqual((code, result.get("error")), (2, "invalid_input"), result)
        self.assertIn(f"outside jail-visible export roots: {stale_test}", result["message"])
        self.assertEqual(state_path.read_bytes(), prior_state)

    def test_old_zai_run_record_still_loads(self):
        self.call()
        state = self.state()
        spec = state["request"]["jobs"][0]
        spec["route"] = {"mode": "agent", "runtime": "pi"}
        spec["kind"] = "pi"
        spec["provider"] = "zai"
        spec["model"] = "glm-5.3-flash"
        spec["override"] = {"runtime": "pi", "provider": "zai", "model": "glm-5.3-flash",
                             "instruction": "Legacy fixture from a retired provider."}
        state["jobs"][0]["spec"] = copy.deepcopy(spec)
        state["jobs"][0]["resolved_model"] = "glm-5.3-flash"
        state["jobs"][0]["provider"] = "zai"
        state["jobs"][0]["admission_model"] = "glm-5.3-flash"
        state["jobs"][0].pop("telemetry", None)
        (Path(state["jobs"][0]["host_output"]) / "telemetry.json").unlink(missing_ok=True)
        state["request_digest"] = digest(encoded(state["request"]))
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")

        legacy = Engine(self.run, None, None)
        legacy.load()

        self.assertEqual(legacy.state["jobs"][0]["provider"], "zai")
        self.assertEqual(legacy.state["jobs"][0]["resolved_model"], "glm-5.3-flash")

    def test_legacy_embedded_telemetry_migrates_to_a_sidecar(self):
        self.call()
        state = self.state()
        job = state["jobs"][0]
        output = Path(job["host_output"])
        telemetry = json.loads((output / "telemetry.json").read_text())
        job["telemetry"] = telemetry
        (output / "telemetry.json").unlink()
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")

        legacy = Engine(self.run, None, None, admission_store=AdmissionStore(self.admission_dir))
        legacy.load()

        self.assertNotIn("telemetry", legacy.result()["jobs"][0])
        legacy.checkpoint()

        self.assertNotIn("telemetry", self.state()["jobs"][0])
        self.assertEqual(json.loads((output / "telemetry.json").read_text()), telemetry)

    def test_add_applies_the_run_pinned_retry_override_to_matching_workers(self):
        retry_override = {"pi": {"max_retries": 10, "max_agent_delay_ms": 120000}}
        global_agent = self.prepare_pi_retry_run(retry_override)

        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(global_agent)}):
            self.call()
            self.write_add_job(runtime="pi", provider="codex", model="gpt-6-luna", effort="low",
                               retry_override=retry_override, local_lane=False)
            code, result = self.call("add", wait_seconds=1)

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        state = self.state()
        added_job = state["jobs"][1]
        self.assertEqual(state["retry_override"], retry_override)
        self.assertEqual(added_job["retry_override"], retry_override["pi"])
        self.assertIsNotNone(added_job["retry_profile"])
        settings = json.loads((Path(added_job["retry_profile"]["agent_dir"]) / "settings.json").read_text())
        self.assertEqual(settings["retry"], {"enabled": True, "maxRetries": 10,
                                               "maxAgentDelayMs": 120000})

    def test_adding_pi_jail_research_does_not_inherit_host_pi_retry_override(self):
        global_agent = self.prepare_pi_retry_run({"pi": {"max_retries": 10}})
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(global_agent)}):
            self.call()
            self.write_jobs(1, ["deep_research"])
            manifest = json.loads(self.manifest.read_text())
            manifest["jobs"][0]["job_id"] = "research-added"
            self.manifest.write_text(json.dumps(manifest))
            code, result = self.call("add")

        self.assertEqual((code, result.get("error")), (2, "invalid_input"), result)
        self.assertIn("retry_override is unsupported for jail workers", result["message"])
        self.assertEqual(len(self.state()["jobs"]), 1)
        self.assertFalse(any(event["job_id"] == "research-added" for event in self.events()))

    def test_add_rejects_a_retry_override_that_changes_the_run_pin(self):
        pinned = {"pi": {"max_retries": 10}}
        global_agent = self.prepare_pi_retry_run(pinned)

        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(global_agent)}):
            self.call()
            self.write_add_job(runtime="pi", provider="codex", model="gpt-6-luna", effort="low",
                               retry_override={"pi": {"max_retries": 9}}, local_lane=False)
            code, result = self.call("add")

        self.assertEqual((code, result["error"]), (3, "conflict"))
        self.assertIn("run's pinned retry_override", result["message"])
        self.assertEqual(len(self.state()["jobs"]), 1)
        self.assertFalse(any(event["action"] == "start" and event["job_id"] == "job-added"
                             for event in self.events()))

    def test_add_rejects_a_retry_override_when_the_run_has_no_pin(self):
        self.call()
        self.write_add_job(runtime="pi", provider="codex", model="gpt-6-luna", effort="low",
                           retry_override={"pi": {"max_retries": 10}}, local_lane=False)

        code, result = self.call("add")

        self.assertEqual((code, result["error"]), (3, "conflict"))
        self.assertIn("run's pinned retry_override", result["message"])
        self.assertEqual(len(self.state()["jobs"]), 1)
        self.assertFalse(any(event["action"] == "start" and event["job_id"] == "job-added"
                             for event in self.events()))

    def test_add_rejects_duplicate_job_or_worker_identity(self):
        self.call()
        self.write_add_job()
        self.call("add")
        code, result = self.call("add")

        self.assertEqual((code, result["error"]), (3, "conflict"))
        self.assertIn("job_id already exists", result["message"])
        self.assertEqual(sum(event["action"] == "start" and event["job_id"] == "job-added"
                             for event in self.events()), 1)

    def test_add_rejects_duplicate_worker_identity_even_with_a_new_job_id(self):
        self.call()
        self.write_add_job()
        self.call("add")
        self.write_add_job(job_id="job-another", task_id="task-added")
        code, result = self.call("add")

        self.assertEqual((code, result["error"]), (3, "conflict"))
        self.assertIn("worker task/revision already exists", result["message"])
        self.assertFalse(any(event["job_id"] == "job-another" for event in self.events()))

    def test_worker_finish_validates_result_records_disposition_releases_and_closes(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-finish", "assignment_revision": 2}
        self.manifest.write_text(json.dumps(manifest))
        self.call()

        code, result = self.call("finish")

        self.assertEqual((code, result["finish_complete"]), (0, True))
        self.assertEqual(result["jobs"][0]["worker_disposition"], "completed")
        self.assertTrue(result["jobs"][0]["workspace_closed"])
        self.assertEqual(result["finish"]["jobs"]["job0"]["worker_result_outcome"], "ready")
        output = Path(self.state()["jobs"][0]["host_output"])
        disposition = json.loads((output / "disposition.json").read_text())
        self.assertEqual((disposition["task_id"], disposition["assignment_revision"],
                          disposition["disposition"]), ("task-finish", 2, "completed"))
        self.assertEqual(sum(event["action"] == "workspace_close" for event in self.events()), 1)
        self.assertEqual(result["next_action"]["kind"], "review")
        self.assertIn("Validated each worker result.json schema", result["next_action"]["message"])
        self.assertNotIn("accept the work", result["next_action"]["message"].lower())

    def test_finish_releases_merged_repository_candidate_lease(self):
        record, _ = self.configure_repository_writer(merge_candidate=True)
        run_code, _ = self.call()
        self.assertEqual(run_code, 0)

        finish_code, result = self.call("finish")

        self.assertEqual((finish_code, result["finish_complete"]), (0, True))
        self.assertFalse(Path(record["path"]).exists())
        outcome = result["finish"]["jobs"]["job0"]
        self.assertTrue(outcome["repository_worktree_released"])

    def test_finish_keeps_unmerged_repository_candidate_lease(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        run_code, _ = self.call()
        self.assertEqual(run_code, 0)

        finish_code, result = self.call("finish")

        self.assertEqual((finish_code, result["finish_complete"]), (0, True))
        self.assertTrue(Path(record["path"]).is_dir())
        outcome = result["finish"]["jobs"]["job0"]
        self.assertFalse(outcome["repository_worktree_released"])
        self.assertIn("not merged into main", outcome["repository_worktree_retained_reason"])
        status = subprocess.run(
            [sys.executable, str(ALLOCATOR), "status", "--lease-id", record["lease_id"]],
            cwd=self.root, env={**os.environ, "HOME": str(self.home)},
            capture_output=True, text=True, timeout=15)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertFalse(json.loads(status.stdout)["lease"]["merged_into_main"])

    def test_finish_force_releases_an_explicitly_abandoned_repository_candidate(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        run_code, _ = self.call()
        self.assertEqual(run_code, 0)

        finish_code, result = self.call(
            "finish", coordinator_disposition_override="job0=failed",
            coordinator_override_reason="Candidate explicitly abandoned after review.")

        self.assertEqual(finish_code, 0)
        self.assertTrue(result["finish_complete"])
        self.assertFalse(Path(record["path"]).exists())
        outcome = result["finish"]["jobs"]["job0"]
        self.assertTrue(outcome["repository_worktree_released"])
        self.assertIn("Force-released abandoned repository worktrees for: job0",
                      result["next_action"]["message"])
        release_history = json.loads(
            (self.home / ".local/share/orchestrator/worktrees/lease-history.json").read_text())
        release = release_history["leases"][record["lease_id"]]
        self.assertTrue(release["forced"])
        self.assertEqual(release["who"], "herdr-jobs finish")
        self.assertIn("Candidate explicitly abandoned after review", release["why"])

    def test_repository_release_outcome_survives_reload_and_repeated_finish(self):
        self.configure_repository_writer(merge_candidate=False)
        self.assertEqual(self.call()[0], 0)
        self.assertEqual(self.call("finish")[0], 0)
        retained = self.state()["jobs"][0]["repository_worktree_release"]

        status_code, status = self.call("status")
        self.assertEqual(status_code, 0, status)
        repeat_code, repeated = self.call("finish")
        self.assertEqual(repeat_code, 0, repeated)
        self.assertTrue(repeated["finish_complete"])
        self.assertEqual(self.state()["jobs"][0]["repository_worktree_release"], retained)

    def test_finish_can_abandon_a_candidate_retained_by_an_earlier_normal_finish(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        self.assertEqual(self.call()[0], 0)
        self.assertEqual(self.call("finish")[0], 0)

        output = Path(self.state()["jobs"][0]["host_output"])
        previous = json.loads((output / "disposition.json").read_text())
        reason = "Candidate abandoned after independent review."

        code, result = self.call("finish", coordinator_disposition_override="job0=failed",
                                 coordinator_override_reason=reason)

        self.assertTrue(result["finish_complete"], result)
        self.assertEqual(code, 0, result)
        self.assertFalse(Path(record["path"]).exists())
        self.assertEqual(json.loads((output / "disposition.json").read_text())["disposition"], "failed")
        history = self.state()["jobs"][0]["history"]
        superseded = [entry for entry in history if entry["action"] == "worker_disposition_superseded"]
        self.assertEqual(superseded[0]["previous"], previous)
        self.assertIn(reason, superseded[0]["replacement"]["evidence"])
        self.assertEqual(self.call("finish")[0], 0)

    def test_finish_releases_a_retained_candidate_after_a_later_merge(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        self.assertEqual(self.call()[0], 0)
        first_code, first = self.call("finish")
        self.assertEqual(first_code, 0, first)
        self.assertFalse(first["finish"]["jobs"]["job0"]["repository_worktree_released"])
        self.assertTrue(self.state()["jobs"][0]["repository_worktree_release"]["reason"])
        subprocess.run(["git", "-C", record["repo_root"], "merge", "--no-ff", "-qm",
                        "merge reviewed candidate", "candidate"], check=True, capture_output=True)

        code, result = self.call("finish")

        self.assertEqual(code, 0, result)
        self.assertTrue(result["finish"]["jobs"]["job0"]["repository_worktree_released"])
        self.assertFalse(Path(record["path"]).exists())
        self.assertEqual(self.call("status")[0], 0)
        self.assertEqual(self.call("finish")[0], 0)

    def test_reload_rejects_a_retention_without_a_reason(self):
        self.configure_repository_writer(merge_candidate=False)
        self.assertEqual(self.call()[0], 0)
        self.assertEqual(self.call("finish")[0], 0)
        state = self.state()
        state["jobs"][0]["repository_worktree_release"]["reason"] = None
        (self.run / "state.json").write_text(json.dumps(state))

        code, result = self.call("status")

        self.assertNotEqual(code, 0)
        self.assertIn("retention reason", result["message"])

    def assert_retained_repository_lifecycle(self, terminal, later, initial_disposition=None):
        record, candidate = self.configure_repository_writer(merge_candidate=False)
        if terminal == "startup_failed":
            self.configure(jobs={"job0": "untrusted_cwd"})
        else:
            outcome = {"completed": "ready", "blocked": "blocked",
                       "failed": "failed", "partial": "partial"}[terminal]
            self.configure(worker_results={"job0": {
                "candidate": candidate, "outcome": outcome,
                "unresolved": [] if outcome == "ready" else ["Fixture needs review."],
            }})
        expected_code = 0 if terminal == "completed" else 10
        code, launched = self.call()
        self.assertEqual(code, expected_code, launched)
        initial_options = {}
        if initial_disposition is not None:
            initial_options = {"coordinator_disposition_override": f"job0={initial_disposition}",
                               "coordinator_override_reason": "Coordinator reviewed the terminal failure."}
        code, first = self.call("finish", **initial_options)
        self.assertEqual((code, first["finish_complete"]), (expected_code, True), first)
        self.assertFalse(first["finish"]["jobs"]["job0"]["repository_worktree_released"])
        self.assertTrue(Path(record["path"]).is_dir())
        job = self.state()["jobs"][0]
        self.assertTrue(job["repository_worktree_release"]["retained"])
        self.assertTrue(job["repository_worktree_release"]["reason"])
        output = Path(job["host_output"])
        previous = json.loads((output / "disposition.json").read_text())
        expected_disposition = {"completed": "completed", "blocked": "blocked",
                                "failed": "failed", "partial": "failed",
                                "startup_failed": "failed"}[terminal]
        self.assertEqual(previous["disposition"], initial_disposition or expected_disposition)

        reason = "Candidate explicitly abandoned after terminal review."
        options = {}
        if later == "merged":
            subprocess.run(["git", "-C", record["repo_root"], "merge", "--no-ff", "-qm",
                            "merge reviewed candidate", "candidate"], check=True, capture_output=True)
        elif later == "abandoned":
            options = {"coordinator_disposition_override": "job0=failed",
                       "coordinator_override_reason": reason}

        code, second = self.call("finish", **options)
        self.assertEqual(code, expected_code, second)
        self.assertTrue(second["finish_complete"], second)
        release = second["finish"]["jobs"]["job0"]["repository_worktree_release"]
        # A startup failure has no worker candidate whose identity can be verified.
        should_release = later == "abandoned" or (later == "merged" and terminal != "startup_failed")
        self.assertEqual(release["released"], should_release)
        self.assertEqual(Path(record["path"]).exists(), not should_release)
        disposition = json.loads((output / "disposition.json").read_text())
        superseded = [entry for entry in self.state()["jobs"][0]["history"]
                      if entry["action"] == "worker_disposition_superseded"]
        if later == "abandoned":
            self.assertEqual(disposition["disposition"], "failed")
            self.assertIn(reason, disposition["evidence"])
            self.assertEqual(len(superseded), 1)
            self.assertEqual(superseded[0]["previous"], previous)
            self.assertEqual(superseded[0]["replacement"], disposition)
        else:
            self.assertEqual(disposition, previous)
            self.assertEqual(superseded, [])
        if should_release:
            audit = release["release"]
            self.assertEqual(audit["who"], "herdr-jobs finish")
            self.assertEqual(audit["forced"], later == "abandoned")
            self.assertIn(reason if later == "abandoned" else candidate["head"], audit["why"])
            audit_path = self.home / ".local/share/orchestrator/worktrees/lease-history.json"
            audit_bytes = audit_path.read_bytes()
        else:
            self.assertTrue(release["retained"])
            self.assertIn("no candidate" if terminal == "startup_failed" else "not merged into main",
                          release["reason"])
        self.assertEqual(self.call("status")[0], expected_code)
        code, repeated = self.call("finish", **options)
        self.assertEqual((code, repeated["finish_complete"]), (expected_code, True), repeated)
        self.assertEqual(json.loads((output / "disposition.json").read_text()), disposition)
        self.assertEqual([entry for entry in self.state()["jobs"][0]["history"]
                          if entry["action"] == "worker_disposition_superseded"], superseded)
        self.assertEqual(sum(event["action"] == "workspace_close" for event in self.events()), 1)
        if should_release:
            self.assertTrue(repeated["finish"]["jobs"]["job0"]["repository_worktree_released"])
            self.assertEqual(audit_path.read_bytes(), audit_bytes)
        if terminal == "startup_failed":
            self.assertFalse((output / "result.json").exists())
            self.assertFalse((output / "receipt.json").exists())

    def test_retained_lease_completed_merged_later(self):
        self.assert_retained_repository_lifecycle("completed", "merged")

    def test_retained_lease_completed_abandoned_later(self):
        self.assert_retained_repository_lifecycle("completed", "abandoned")

    def test_retained_lease_completed_still_unmerged(self):
        self.assert_retained_repository_lifecycle("completed", "unmerged")

    def test_retained_lease_blocked_merged_later(self):
        self.assert_retained_repository_lifecycle("blocked", "merged")

    def test_retained_lease_blocked_abandoned_later(self):
        self.assert_retained_repository_lifecycle("blocked", "abandoned")

    def test_retained_lease_blocked_still_unmerged(self):
        self.assert_retained_repository_lifecycle("blocked", "unmerged")

    def test_retained_lease_failed_merged_later(self):
        self.assert_retained_repository_lifecycle("failed", "merged")

    def test_retained_lease_failed_abandoned_later(self):
        self.assert_retained_repository_lifecycle("failed", "abandoned")

    def test_retained_lease_failed_still_unmerged(self):
        self.assert_retained_repository_lifecycle("failed", "unmerged")

    def test_retained_lease_partial_merged_later(self):
        self.assert_retained_repository_lifecycle("partial", "merged")

    def test_retained_lease_partial_abandoned_later(self):
        self.assert_retained_repository_lifecycle("partial", "abandoned")

    def test_retained_lease_partial_still_unmerged(self):
        self.assert_retained_repository_lifecycle("partial", "unmerged")

    def test_retained_lease_startup_failed_merged_later(self):
        self.assert_retained_repository_lifecycle("startup_failed", "merged")

    def test_retained_lease_startup_failed_abandoned_later(self):
        self.assert_retained_repository_lifecycle("startup_failed", "abandoned")

    def test_retained_lease_startup_failed_still_unmerged(self):
        self.assert_retained_repository_lifecycle("startup_failed", "unmerged")

    def test_retained_lease_startup_blocked_override_abandoned_later(self):
        self.assert_retained_repository_lifecycle("startup_failed", "abandoned", initial_disposition="blocked")

    def test_retained_lease_failed_blocked_override_abandoned_later(self):
        self.assert_retained_repository_lifecycle("failed", "abandoned", initial_disposition="blocked")

    def test_finish_retains_an_abandoned_candidate_while_a_process_uses_it(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        self.assertEqual(self.call()[0], 0)
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=record["path"])
        try:
            code, result = self.call("finish", coordinator_disposition_override="job0=failed",
                                     coordinator_override_reason="Candidate abandoned after review.")
            self.assertEqual(code, 0, result)
            self.assertTrue(result["finish_complete"])
            self.assertTrue(Path(record["path"]).is_dir())
            retained = self.state()["jobs"][0]["repository_worktree_release"]
            self.assertTrue(retained["retained"])
            self.assertIn("in use", retained["reason"])
        finally:
            process.terminate()
            process.wait(timeout=5)
        self.assertEqual(self.call("finish")[0], 0)
        self.assertFalse(Path(record["path"]).exists())

    def test_preflight_rejects_task_declaring_conflicting_output_directory(self):
        self.task.write_bytes((PACKAGE / "tests/fixtures/managed-jobs/conflicting-output-task.md").read_bytes())
        code, result = self.call("run", preview=True)
        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("job0: task file", result["message"])
        self.assertIn("declares conflicting output directory: 'cwd'", result["message"])

    def test_preflight_rejects_explicit_report_destination_before_launch(self):
        self.task.write_bytes((PACKAGE / "tests/fixtures/managed-jobs/conflicting-explicit-output-task.md").read_bytes())

        code, result = self.call("run", preview=True)

        self.assertEqual(code, 2, result)
        self.assertEqual(result["error"], "invalid_input")
        self.assertEqual(result["message"],
                         f"job0: task file {self.task} declares conflicting output directory: '/tmp/review.md'")
        self.assertFalse(self.run.exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_prompt_uses_same_canonical_output_directory_in_brief_and_collection_contract(self):
        request = prepare(self.manifest, self.policy)
        engine = Engine(self.run, None, None)
        engine.state = {"request": request}
        job = {"spec": request["jobs"][0], "worker_output": str(self.run / "workers/job0/attempt"),
               "attempt_id": "attempt"}
        prompt = engine.prompt(job)
        expected = f"{job['worker_output']}"
        self.assertEqual(prompt.count(f"Canonical output directory: {expected}"), 1)
        self.assertEqual(prompt.count(f"Collection contract output directory: {expected}"), 1)
        self.assertEqual(prompt.count(f"Output directory: {expected}"), 1)

    def test_local_lane_finish_records_telemetry_and_requires_independent_validation(self):
        self.write_jobs(1, runtime="pi", provider="llama-local",
                        model="qwen3.8-27b-uncensored", effort="medium")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "task-local", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))

        code, run_result = self.call()

        self.assertEqual((code, run_result["batch_state"]), (0, "collected"))
        job = self.state()["jobs"][0]
        self.assertNotIn("telemetry", job)
        self.assertNotIn("telemetry", run_result["jobs"][0])
        output = Path(job["host_output"])
        telemetry = json.loads((output / "telemetry.json").read_text())
        self.assertEqual(telemetry["schema_version"], 1)
        self.assertEqual(telemetry["route"], {
            "lane": "local_lane", "level": None, "choice": "explicit_opt_in",
            "model": "qwen3.8-27b-uncensored", "effort": "medium",
            "harness": "pi", "provider": "llama-local"})
        self.assertIsNotNone(telemetry["started_at"])
        self.assertIsNotNone(telemetry["ended_at"])
        self.assertEqual(telemetry["continuation_count"], 0)
        self.assertEqual(telemetry["coordinator_grade"], "pending")
        prompt = (self.root / "prompt-job0.txt").read_text()
        self.assertIn("task_class: summary", prompt)
        self.assertIn('"credentials_in_environment": false', prompt)
        self.assertIn("trivial, self-contained, validator-checkable", prompt)
        self.assertIn("Do not access network, credentials, secrets, auth files, or environment", prompt)
        self.assertIn("Configured MCP tools and extensions remain available", prompt)

        code, ungraded = self.call("finish")

        self.assertEqual((code, ungraded["finish_complete"]), (10, False))
        self.assertIn("requires --coordinator-grade", ungraded["finish"]["jobs"]["job0"]["issue"])
        self.assertEqual(ungraded["finish"]["jobs"]["job0"]["independent_validation"], "passed")

        code, result = self.call("finish", coordinator_grade="job0=accepted")

        self.assertEqual((code, result["finish_complete"]), (0, True))
        telemetry = json.loads((output / "telemetry.json").read_text())
        self.assertEqual(telemetry["coordinator_grade"], "pending")
        grade_record_path = self.run / "coordinator-grades.json"
        self.assertTrue(grade_record_path.is_file())
        self.assertNotEqual(grade_record_path.parent, output)
        grade_record = json.loads(grade_record_path.read_text())
        self.assertEqual(grade_record["grades"]["job0"]["grade"], "accepted")
        self.assertNotIn("telemetry", self.state()["jobs"][0])
        self.assertNotIn("coordinator_grade", self.state()["jobs"][0])
        self.assertEqual(telemetry["independent_validation"]["status"], "passed")
        self.assertEqual(telemetry["independent_validation"]["exit_code"], 0)
        self.assertEqual(sum(event["action"] == "independent_validator"
                             for event in self.events()), 2)

    def test_worker_cannot_forge_coordinator_grade_in_writable_telemetry(self):
        self.write_jobs(1, runtime="pi", provider="llama-local",
                        model="qwen3.8-27b-uncensored", effort="medium")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "telemetry-tamper", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.call()

        job = self.state()["jobs"][0]
        output = Path(job["host_output"])
        telemetry_path = output / "telemetry.json"
        telemetry = json.loads(telemetry_path.read_text())
        telemetry["coordinator_grade"] = "accepted"
        telemetry_path.write_text(json.dumps(telemetry))

        code, result = self.call("finish")

        outcome = result["finish"]["jobs"]["job0"]
        self.assertEqual((code, result["finish_complete"]), (10, False))
        self.assertIn("tamper", outcome["issue"].lower())
        self.assertFalse(result["jobs"][0]["workspace_closed"])
        sanitized = json.loads(telemetry_path.read_text())
        self.assertEqual(sanitized["coordinator_grade"], "pending")
        self.assertFalse((self.run / "coordinator-grades.json").exists())

    def test_preexisting_quota_backoff_is_checkpointed_before_fake_host_launch(self):
        model = "qwen3.8-27b-uncensored"
        backoff = AdmissionStore(self.admission_dir).note_rate_limit(
            "llama-local", model, 3600, "fixture")
        self.write_jobs(1, runtime="pi", provider="llama-local", model=model, effort="medium")

        code, _ = self.call(wait_seconds=0.3)

        self.assertEqual(code, 0)
        self.assertFalse((self.root / "events.json").exists())
        job = self.state()["jobs"][0]
        self.assertEqual(job["admission_wait"]["retry_at"], backoff["retry_at"])
        telemetry = json.loads((Path(job["host_output"]) / "telemetry.json").read_text())
        signals = telemetry["quota_signals"]
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0]["kind"], signals[0]["source"],
                          signals[0]["provider"], signals[0]["retry_at"]),
                         ("backoff", "admission", "llama-local", backoff["retry_at"]))
        self.assertTrue(signals[0]["observed_at"])

    def test_local_lane_cannot_be_accepted_when_independent_validator_fails(self):
        self.write_jobs(1, runtime="pi", provider="llama-local",
                        model="qwen3.8-27b-uncensored", effort="medium")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "task-local", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(independent_validator_exit_code=9)
        self.call()

        code, result = self.call("finish", coordinator_grade="job0=accepted")

        self.assertEqual((code, result["finish_complete"]), (10, False))
        self.assertIn("cannot be accepted", result["finish"]["jobs"]["job0"]["issue"])
        output = Path(self.state()["jobs"][0]["host_output"])
        telemetry = json.loads((output / "telemetry.json").read_text())
        self.assertEqual(telemetry["coordinator_grade"], "pending")
        self.assertEqual(json.loads((self.run / "coordinator-grades.json").read_text())
                         ["grades"]["job0"]["grade"], "accepted")
        self.assertEqual(telemetry["independent_validation"]["status"], "failed")
        self.assertEqual(telemetry["independent_validation"]["exit_code"], 9)

    def test_local_lane_validator_budget_expiry_is_checkpointed_as_unverified(self):
        self.write_jobs(1, runtime="pi", provider="llama-local",
                        model="qwen3.8-27b-uncensored", effort="medium")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "task-local", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(independent_validator_timeout=True)
        self.call()

        code, result = self.call("finish", coordinator_grade="job0=accepted")

        self.assertEqual((code, result["finish_complete"]), (10, False))
        outcome = result["finish"]["jobs"]["job0"]
        self.assertIn("exceeded the finish call budget", outcome["issue"])
        self.assertFalse(result["jobs"][0]["workspace_closed"])
        job = self.state()["jobs"][0]
        telemetry = json.loads((Path(job["host_output"]) / "telemetry.json").read_text())
        self.assertEqual(telemetry["independent_validation"]["status"], "failed")
        self.assertEqual(telemetry["independent_validation"]["exit_code"], None)

    def prepare_worker_outcome(self, outcome):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-finish", "assignment_revision": 2}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(worker_results={"job0": {"outcome": outcome,
                                                  "summary": f"Fixture worker {outcome}.",
                                                  "unresolved": [] if outcome == "ready" else [f"Fixture {outcome} detail."]}})
        return self.call()

    def test_finish_preserves_blocked_worker_result_disposition_and_requests_review(self):
        self.prepare_worker_outcome("blocked")

        code, result = self.call("finish")

        self.assertEqual((code, result["batch_state"], result["finish_complete"]), (10, "partial", True))
        self.assertEqual(result["jobs"][0]["worker_disposition"], "blocked")
        self.assertEqual(result["next_action"]["kind"], "review")
        self.assertIn("blocked", result["next_action"]["message"])
        self.assertNotEqual(result["next_action"]["kind"], "accept")
        output = Path(self.state()["jobs"][0]["host_output"])
        disposition = json.loads((output / "disposition.json").read_text())
        self.assertEqual(disposition["disposition"], "blocked")

    def test_finish_settles_untrusted_cwd_startup_without_fabricating_worker_output(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-startup", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "untrusted_cwd"})

        code, launched = self.call()

        self.assertEqual(code, 10)
        self.assertEqual(launched["jobs"][0]["phase"], "failed")
        self.assertTrue(launched["jobs"][0]["settled"])
        self.assertIsNone(launched["jobs"][0]["pending_effect"])
        self.assertFalse(launched["jobs"][0]["admission_acquired"])
        output = Path(self.state()["jobs"][0]["host_output"])
        self.assertFalse((output / "result.json").exists())
        self.assertFalse((output / "receipt.json").exists())

        code, finished = self.call("finish", coordinator_disposition_override="job0=blocked",
                                   coordinator_override_reason="Coordinator observed the startup trust failure.")

        self.assertEqual((code, finished["finish_complete"]), (10, True))
        self.assertEqual(finished["jobs"][0]["worker_disposition"], "blocked")
        self.assertEqual(finished["finish"]["jobs"]["job0"]["worker_result_validation"], "not_started")
        self.assertFalse((output / "result.json").exists())
        self.assertFalse((output / "receipt.json").exists())
        self.assertEqual(json.loads((output / "disposition.json").read_text())["disposition"], "blocked")
        self.assertTrue(self.call("finish")[1]["finish_complete"])
        self.assertEqual(sum(item["action"] == "start" for item in self.events()), 1)
        self.assertFalse(any(item["action"] in ("prompt", "prompt_verified") for item in self.events()))

    def test_finish_reconciles_a_pending_trust_dialog_and_refuses_completed_override(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-startup", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "blocked"})
        self.call()
        self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], "start")
        self.configure(observation={"state": "blocked", "identity_verified": False,
                                   "launch_issue": "Codex is showing a trust dialog; verify config.toml"})

        code, refused = self.call("finish", coordinator_disposition_override="job0=completed",
                                  coordinator_override_reason="Fixture refusal check.")
        self.assertEqual(code, 2)
        self.assertIn("cannot be marked completed", refused["message"])
        self.assertFalse(self.state()["jobs"][0]["workspace_closed"])
        code, finished = self.call("finish")
        self.assertEqual((code, finished["finish_complete"]), (10, True))
        self.assertEqual(finished["jobs"][0]["worker_disposition"], "failed")

    def test_finish_retries_workspace_close_after_trust_failure_without_worker_receipt(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-startup", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "untrusted_cwd"}, close_workspace_error="Fixture close interrupted.")
        self.call()
        code, first = self.call("finish")
        self.assertFalse(first["finish_complete"])
        self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], "workspace_close")
        self.configure(jobs={"job0": "untrusted_cwd"})

        code, retry = self.call("finish")

        self.assertEqual((code, retry["finish_complete"]), (10, True))
        self.assertEqual(retry["jobs"][0]["worker_disposition"], "failed")

    def test_finish_preserves_failed_worker_result_disposition_and_requests_review(self):
        self.prepare_worker_outcome("failed")

        code, result = self.call("finish")

        self.assertEqual((code, result["batch_state"], result["finish_complete"]), (10, "partial", True))
        self.assertEqual(result["jobs"][0]["worker_disposition"], "failed")
        self.assertEqual(result["next_action"]["kind"], "review")
        self.assertIn("failed", result["next_action"]["message"])
        self.assertNotEqual(result["next_action"]["kind"], "accept")
        output = Path(self.state()["jobs"][0]["host_output"])
        disposition = json.loads((output / "disposition.json").read_text())
        self.assertEqual(disposition["disposition"], "failed")

    def test_finish_maps_partial_worker_result_to_failed_disposition(self):
        self.prepare_worker_outcome("partial")

        code, result = self.call("finish")

        self.assertEqual((code, result["finish_complete"]), (10, True))
        self.assertEqual(result["jobs"][0]["worker_disposition"], "failed")
        self.assertEqual(result["finish"]["jobs"]["job0"]["worker_result_outcome"], "partial")

    def test_finish_requires_named_reason_for_explicit_disposition_override(self):
        self.prepare_worker_outcome("blocked")
        reason = "Coordinator reviewed the result and approved completion despite the reported blocker."

        missing_reason_code, missing_reason = self.call(
            "finish", coordinator_disposition_override="job0=completed")

        self.assertEqual((missing_reason_code, missing_reason["error"]), (2, "invalid_input"))
        self.assertIn("require --coordinator-override-reason", missing_reason["message"])

        code, result = self.call("finish", coordinator_disposition_override="job0=completed",
                                 coordinator_override_reason=reason)

        self.assertEqual((code, result["batch_state"], result["finish_complete"]), (10, "partial", True))
        self.assertEqual(result["jobs"][0]["worker_disposition"], "completed")
        self.assertEqual(result["next_action"]["kind"], "review")
        self.assertIn("blocked", result["next_action"]["message"])
        self.assertIn("completed", result["next_action"]["message"])
        output = Path(self.state()["jobs"][0]["host_output"])
        disposition = json.loads((output / "disposition.json").read_text())
        self.assertEqual(disposition["disposition"], "completed")
        self.assertIn(reason, disposition["evidence"])
        self.assertIn("blocked -> disposition completed", result["next_action"]["message"])
        self.assertIn(reason, result["next_action"]["message"])

        repeat_code, repeat_result = self.call("finish")

        self.assertEqual((repeat_code, repeat_result["finish_complete"]), (10, True))
        self.assertEqual(repeat_result["jobs"][0]["worker_disposition"], "completed")
        repeated = json.loads((output / "disposition.json").read_text())
        self.assertEqual(repeated, disposition)

    def test_finish_reconciles_workspace_closed_before_checkpoint_after_crash(self):
        self.call()
        self.configure(crash_after="workspace_close")

        first = subprocess.run(self.argv("finish"), capture_output=True, timeout=10)

        self.assertEqual(first.returncode, 91)
        self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], "workspace_close")
        self.configure()

        code, result = self.call("finish")

        self.assertEqual((code, result["finish_complete"]), (0, True))
        self.assertTrue(result["jobs"][0]["workspace_closed"])
        self.assertEqual(sum(event["action"] == "workspace_close" for event in self.events()), 1)
        self.assertEqual(self.call("finish")[1]["finish_complete"], True)
        self.assertEqual(sum(event["action"] == "workspace_close" for event in self.events()), 1)

    def test_external_close_retires_capacity_without_claiming_completion_or_relaunching(self):
        for receipt_mode in ("valid", "missing", "stale", "malformed"):
            with self.subTest(receipt=receipt_mode):
                self.run = self.root / receipt_mode
                before = self.manual_continuation_fixture(phase="ready")
                output = Path(before["host_output"])
                receipt_path = output / "receipt.json"
                if receipt_mode == "missing":
                    receipt_path.unlink()
                elif receipt_mode == "stale":
                    receipt = json.loads(receipt_path.read_text())
                    receipt["attempt_id"] = "a" * 32
                    receipt_path.write_text(json.dumps(receipt))
                elif receipt_mode == "malformed":
                    receipt_path.write_text("not JSON")
                receipt_bytes = receipt_path.read_bytes() if receipt_path.exists() else None
                (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
                self.configure(observation_error="pane_not_found")
                AdmissionStore(self.admission_dir).release(before["admission_lease_id"])
                checkpoint = self.state()
                checkpoint["jobs"][0]["admission_acquired"] = False
                (self.run / "state.json").write_bytes(encoded(checkpoint))
                events_before = len(self.events())

                code, result = self.call("finish")

                self.assertEqual((code, result["finish_complete"]), (10, False))
                self.assertTrue(result["jobs"][0]["workspace_closed"])
                for operation in ("resume", "resume"):
                    code, result = self.call(operation)
                    job = result["jobs"][0]
                    self.assertEqual((code, result["batch_state"]), (10, "partial"))
                    self.assertFalse(job["settled"])
                    self.assertFalse(job["admission_acquired"])
                    self.assertEqual(job["issue_code"], "external_workspace_closed")
                    self.assertEqual(job["attempt_id"], before["attempt_id"])
                    if receipt_mode == "valid":
                        self.assertIsNotNone(job["collection"])
                    else:
                        self.assertIsNotNone(job["collection_error"])
                    self.assertEqual(result["provider_active"][job["provider"]], 0)
                self.assertEqual(receipt_path.read_bytes() if receipt_path.exists() else None, receipt_bytes)
                self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"workspace_close"}
                                     for event in self.events()[events_before:]))

    def test_local_status_does_not_restore_a_manually_released_slot_before_observation(self):
        self.configure(jobs={"job0": "working"})
        self.call()
        checkpoint = self.state()
        job = checkpoint["jobs"][0]
        AdmissionStore(self.admission_dir).release(job["admission_lease_id"])
        job["admission_acquired"] = False
        (self.run / "state.json").write_bytes(encoded(checkpoint))
        events_before = len(self.events())

        code, result = self.call("status", wait_seconds=0)

        self.assertEqual(code, 0)
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 0)
        self.assertFalse(result["jobs"][0]["admission_acquired"])
        self.assertEqual(len(self.events()), events_before)
        self.call("resume")
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 1)

    def test_external_close_preserves_unknown_admission_effect_evidence(self):
        before = self.manual_continuation_fixture(phase="ready", pending_action="start")
        (Path(before["host_output"]) / "receipt.json").unlink()
        store = AdmissionStore(self.admission_dir)
        store.record_unknown_effect(before["admission_lease_id"], {
            "action": "start", "status": "unknown", "pane_id": before["pane_id"],
            "agent_name": before["agent_name"],
            "observation": {"state": "unknown", "identity_verified": False,
                            "prompt_verified": False}})
        lease = store.status()["leases"][0]
        (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
        self.configure(observation={"state": "unknown", "identity_verified": False})
        events_before = len(self.events())

        self.call("finish")

        history = self.state()["jobs"][0]["history"]
        retirement = next(item for item in history if item["action"] == "external_workspace_closed")
        self.assertEqual(retirement.get("admission_lease"), lease)
        self.assertEqual(retirement["pending_effect"], before["pending_effect"])
        for operation in ("resume", "resume"):
            code, result = self.call(operation)
            self.assertEqual((code, result["batch_state"]), (6, "unresolved_effect"))
            self.assertEqual(result["jobs"][0]["pending_effect"], before["pending_effect"])
            self.assertFalse(result["jobs"][0]["settled"])
            self.assertIsNotNone(result["jobs"][0]["collection_error"])
            self.assertEqual(store.status()["active_count"], 0)
        self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS
                             for event in self.events()[events_before:]))

    def test_external_close_cannot_retire_a_lease_naming_another_effect_owner(self):
        before = self.manual_continuation_fixture(phase="ready", pending_action="start")
        (Path(before["host_output"]) / "receipt.json").unlink()
        store = AdmissionStore(self.admission_dir)
        store.record_unknown_effect(before["admission_lease_id"], {
            "action": "start", "status": "unknown", "pane_id": "another-owned-pane",
            "agent_name": before["agent_name"],
            "observation": {"state": "unknown", "identity_verified": False,
                            "prompt_verified": False}})
        lease = store.status()["leases"][0]
        (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
        self.configure(observation={"state": "unknown", "identity_verified": False})

        _, result = self.call("finish")

        self.assertFalse(result["jobs"][0]["workspace_closed"])
        self.assertFalse(result["jobs"][0]["settled"])
        self.assertEqual(result["jobs"][0]["pending_effect"], before["pending_effect"])
        self.assertEqual(store.status()["leases"], [lease])
        self.assertIn("different owner", result["jobs"][0]["issue"])

    def test_external_close_collects_late_receipt_without_settling_unknown_work(self):
        before = self.manual_continuation_fixture(phase="ready", pending_action="start")
        receipt_path = Path(before["host_output"]) / "receipt.json"
        receipt = receipt_path.read_bytes()
        receipt_path.unlink()
        (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
        self.configure(observation_error="pane_not_found")
        self.call("finish")
        receipt_path.write_bytes(receipt)

        code, result = self.call("resume")

        self.assertIsNotNone(result["jobs"][0]["collection"])
        self.assertIsNone(result["jobs"][0]["collection_error"])
        self.assertEqual((code, result["batch_state"]), (6, "unresolved_effect"))
        self.assertEqual(result["jobs"][0]["pending_effect"], before["pending_effect"])
        self.assertFalse(result["jobs"][0]["settled"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 0)

    def test_finish_identifies_legacy_receipt_only_jobs_as_not_worker_validated(self):
        self.configure(legacy_receipt_fixture=str(PACKAGE / "tests/fixtures/managed-jobs/legacy-receipt.json"))
        code, result = self.call()
        self.assertEqual((code, result["collection_complete"]), (0, True))
        self.assertEqual(result["jobs"][0]["collection"]["outcome"], "complete")

        code, result = self.call("finish")

        self.assertEqual((code, result["finish_complete"]), (0, True))
        self.assertEqual(result["finish"]["jobs"]["job0"]["worker_result_validation"], "not_requested")
        message = result["next_action"]["message"]
        self.assertIn("job0", message)
        self.assertIn("not requested", message)
        self.assertNotIn("validated worker records", message)

    def test_finish_refuses_an_unsettled_pane_and_keeps_it_open(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "task-wait", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "working"})
        self.call()

        code, result = self.call("finish")

        self.assertEqual((code, result["finish_complete"]), (10, False))
        self.assertIn("not settled", result["finish"]["jobs"]["job0"]["issue"])
        self.assertFalse(any(event["action"] == "workspace_close" for event in self.events()))

    def test_finish_cancels_never_launched_job_without_affecting_active_job(self):
        self.write_jobs(2, concurrency=1)
        self.configure(jobs={"job0": "working"})
        self.call()
        before = self.state()
        self.assertEqual(before["jobs"][1]["phase"], "pending")
        active_lease = before["jobs"][0]["admission_lease_id"]

        code, result = self.call("finish", coordinator_disposition_override="job1=cancelled",
                                 coordinator_override_reason="Offline fixture job superseded.")

        self.assertEqual(code, 10, result)
        self.assertFalse(result["finish_complete"])
        self.assertTrue(result["finish"]["jobs"]["job1"]["finished"])
        cancelled = self.state()["jobs"][1]
        self.assertEqual(cancelled["worker_disposition"], "cancelled")
        self.assertTrue(cancelled["settled"])
        self.assertTrue(cancelled["workspace_closed"])
        output = Path(cancelled["host_output"])
        self.assertFalse((output / "receipt.json").exists())
        self.assertFalse((output / "result.json").exists())
        self.assertFalse(any(e["job_id"] == "job1" for e in self.events()))

        self.assertEqual([lease["lease_id"] for lease in AdmissionStore(self.admission_dir).status()["leases"]],
                         [active_lease])
        self.call("resume", wait_seconds="0.1")
        self.assertEqual(self.state()["jobs"][1]["worker_disposition"], "cancelled")
        self.assertFalse(any(e["job_id"] == "job1" for e in self.events()))

    def test_finish_reconciles_binding_drift_for_inactive_cancellation(self):
        self.configure(jobs={"job0": "working"})
        self.call()
        state = self.state()
        state["binding_digest"] = "a" * 64
        (self.run / "state.json").write_text(json.dumps(state))
        self.configure(observation={"state": "idle", "identity_verified": True})
        code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                 coordinator_override_reason="User cancelled this stale task.")
        self.assertTrue(result.get("finish_complete"), result)
        self.assertTrue(self.state()["jobs"][0]["settled"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 0)

    def test_binding_drift_does_not_authorize_cancelling_a_live_worker(self):
        self.configure(jobs={"job0": "working"})
        self.call()
        state = self.state()
        state["binding_digest"] = "a" * 64
        (self.run / "state.json").write_text(json.dumps(state))
        code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                 coordinator_override_reason="Cancel if inactive.")
        self.assertFalse(result["finish_complete"])
        self.assertIn("active or unverified", result["finish"]["jobs"]["job0"]["issue"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 1)
        self.assertFalse(any(event["action"] == "workspace_close" for event in self.events()))

    def test_finish_cancels_an_inactive_launched_job_without_receipt(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {"task_id": "offline-cancelled", "assignment_revision": 1}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "missing"})
        self.call()
        job = self.state()["jobs"][0]
        output = Path(job["host_output"])
        result_before = (output / "result.json").read_bytes()
        self.assertFalse((output / "receipt.json").exists())
        self.configure(observation={"state": "idle", "identity_verified": True})

        code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                 coordinator_override_reason="Offline interrupted session superseded.")

        self.assertEqual((code, result["finish_complete"]), (10, True), result)
        self.assertEqual(result["finish"]["jobs"]["job0"]["worker_result_validation"],
                         "cancelled_without_receipt")
        self.assertIn("cancellation", result["next_action"]["message"])
        self.assertEqual((output / "result.json").read_bytes(), result_before)
        self.assertFalse((output / "receipt.json").exists())
        disposition = json.loads((output / "disposition.json").read_text())
        self.assertEqual(disposition["disposition"], "cancelled")
        self.assertIn("superseded", disposition["evidence"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 0)
        self.assertTrue(self.call("finish")[1]["finish_complete"])
        self.assertEqual(sum(e["action"] == "workspace_close" for e in self.events()), 1)
        self.call("resume")
        self.assertEqual(self.state()["jobs"][0]["worker_disposition"], "cancelled")

    def test_codex_timer_does_not_prevent_timeout_or_release_the_worker_slot(self):
        self.configure(jobs={"job0": "working"})
        self.call()
        admission = AdmissionStore(self.admission_dir)
        deadline = Deadline(5)
        transport = object.__new__(NativeTransport)
        transport.herdr = "herdr"
        transport.binding = {"paths": {
            "agent_pane_id": ["result", "agent", "pane_id"],
            "agent_kind": ["result", "agent", "agent"],
            "agent_name": None,
            "agent_state": ["result", "agent", "agent_status"],
        }}
        engine = Engine(self.run, transport, deadline, admission_store=admission)
        engine.load()
        job = engine.state["jobs"][0]
        original_leases = admission.status()["leases"]
        self.assertEqual([lease["lease_id"] for lease in original_leases], [job["admission_lease_id"]])
        start = datetime(2026, 12, 2, tzinfo=timezone.utc)
        agent = {"pane_id": job["pane_id"], "agent": "codex", "agent_status": "working"}
        output = "Selected model is at capacity. Please try a different model."

        def observe_at(seconds, timer):
            snapshot = f"{output}\n{timer}\n\n› Ask Codex to do anything\n\n  GPT-6.1-Sol high · ~/work…\n"
            moment = (start + timedelta(seconds=seconds)).isoformat()

            def read(argv):
                if argv[1:3] == ["pane", "read"]:
                    return snapshot.encode()
                self.assertEqual(argv[1:3], ["agent", "get"])
                return json.dumps({"result": {"agent": agent}}).encode()

            transport.raw = read
            with patch("herdr_jobs.engine.now", return_value=moment):
                engine.observe(job)
            return engine.result()["jobs"][0]

        self.assertIsNone(observe_at(0, "• Working (48s • esc to interrupt)")["issue"])
        self.assertIsNone(observe_at(299, "⠼ Working (5m 47s • esc to int…")["issue"])
        stalled = observe_at(301, "⠦ Working (5m 49s • esc to int…")
        self.assertIn("progress timeout", stalled["issue"] or "")
        stalled = observe_at(4500, "• Working (1h 15m 48s • esc to interrupt)")
        self.assertIn("progress timeout", stalled["issue"] or "")
        self.assertFalse(stalled["settled"])
        self.assertTrue(stalled["admission_acquired"])
        self.assertEqual(admission.status()["leases"], original_leases)

        output += "\n• Ran the reproducibility check"
        resumed = observe_at(4501, "• Working (1h 15m 49s • esc to interrupt)")
        self.assertIsNone(resumed["issue"])
        self.assertIsNone(observe_at(4800, "• Working (1h 20m 48s • esc to interrupt)")["issue"])
        self.assertTrue(resumed["admission_acquired"])
        self.assertEqual(admission.status()["leases"], original_leases)

        FakeHost(self.fixture, deadline).receipt(job, "normal")
        agent["agent_status"] = "done"
        finished = observe_at(4801, "• Finished")
        self.assertTrue(finished["settled"])
        self.assertIsNotNone(finished["collection"])
        self.assertEqual(admission.status()["leases"], [])

    def test_progress_timeout_yields_to_prompt_and_pending_effect_diagnoses(self):
        for pending in (None, {"action": "prompt", "started_at": "2020-01-01T00:00:00+00:00"}):
            with self.subTest(pending=pending):
                self.run = self.root / ("pending-effect" if pending else "unverified-prompt")
                observation = {"state": "working", "identity_verified": True, "prompt_verified": False,
                               "progress_fingerprint": "a" * 64}
                self.configure(jobs={"job0": "unverified_working"}, observation=observation)
                self.call()
                state = self.state()
                job = state["jobs"][0]
                job["pending_effect"] = pending
                entry = next(item for item in job["history"] if item.get("action") == "progress")
                entry["observed_at"] = "2020-01-01T00:00:00+00:00"
                (self.run / "state.json").write_bytes(encoded(state))

                _, result = self.call("status")

                self.assertIn("jobs", result, result)
                observed = result["jobs"][0]
                if pending:
                    self.assertIn("effect delivery remains unproven", observed["issue"] or "")
                    self.assertEqual(observed["issue_code"], "effect_delivery_unproven")
                else:
                    self.assertIn("prompt delivery is unverified", observed["issue"] or "")
                    self.assertIsNone(observed["issue_code"])
                self.assertTrue(observed["admission_acquired"])
                checkpoint = CoordinatorCheckpointStore(self.run / "coordinator-checkpoints.jsonl").latest()
                review = next(decision for decision in checkpoint["unresolved_decisions"]
                              if decision["kind"] == "coordinator_review")
                self.assertEqual(review["detail"], observed["issue"])

    def test_first_cancellation_accepts_verified_external_workspace_retirement_without_receipt(self):
        self.configure(jobs={"job0": "working"})
        self.call()
        before = self.state()["jobs"][0]
        self.assertIsNone(before["pending_effect"])
        self.assertFalse((Path(before["host_output"]) / "receipt.json").exists())
        (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
        self.configure(observation_error="Offline owned pane no longer exists.")
        self.call("status")
        retired = self.state()["jobs"][0]
        self.assertTrue(retired["workspace_closed"])
        self.assertEqual(retired["issue_code"], "external_workspace_closed")
        self.assertIsNone(retired["worker_disposition"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["leases"], [])
        events_before = len(self.events())

        code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                 coordinator_override_reason="Offline retired attempt superseded.")

        self.assertEqual((code, result["finish_complete"]), (10, True), result)
        cancelled = self.state()["jobs"][0]
        self.assertEqual(cancelled["worker_disposition"], "cancelled")
        self.assertTrue(cancelled["settled"])
        self.assertIsNone(cancelled["collection"])
        self.assertTrue(any(item["action"] == "external_workspace_closed" for item in cancelled["history"]))
        self.assertIn("retired", next(item["evidence"] for item in cancelled["history"]
                                     if item["action"] == "coordinator_cancelled"))
        self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"observe", "workspace_close"}
                             for event in self.events()[events_before:]))
        self.assertTrue(self.call("finish")[1]["finish_complete"])
        self.call("resume")
        self.assertEqual(self.state()["jobs"][0]["worker_disposition"], "cancelled")
        self.assertFalse((Path(cancelled["host_output"]) / "receipt.json").exists())
        self.assertFalse((Path(cancelled["host_output"]) / "result.json").exists())

    def test_first_cancellation_refuses_retired_jobs_with_unresolved_effects_or_mismatched_evidence(self):
        for mode in ("unresolved_effect", "mismatched_attempt"):
            with self.subTest(mode=mode):
                self.run = self.root / mode
                before = self.manual_continuation_fixture(
                    phase="ready", pending_action="start" if mode == "unresolved_effect" else None)
                (Path(before["host_output"]) / "receipt.json").unlink()
                (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
                self.configure(observation_error="Offline owned pane no longer exists.")
                self.call("status")
                state = self.state()
                job = state["jobs"][0]
                self.assertTrue(job["workspace_closed"])
                if mode == "mismatched_attempt":
                    retirement = next(item for item in job["history"] if item["action"] == "external_workspace_closed")
                    retirement["attempt_id"] = "a" * 32
                    (self.run / "state.json").write_bytes(encoded(state))
                events_before = len(self.events())

                code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                         coordinator_override_reason="Offline refusal check.")

                self.assertIn(code, (6, 10), result)
                self.assertFalse(result["finish_complete"], result)
                after = self.state()["jobs"][0]
                self.assertIsNone(after["worker_disposition"])
                self.assertFalse(after["settled"])
                self.assertEqual(after["pending_effect"], before["pending_effect"])
                self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"workspace_close"}
                                     for event in self.events()[events_before:]))

    def test_cancelled_workspace_close_retry_rechecks_worker_activity(self):
        self.configure(jobs={"job0": "missing"})
        self.call()
        self.configure(jobs={"job0": "missing"}, close_workspace_error="Offline close interrupted.")
        code, first = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                coordinator_override_reason="Offline superseded job.")
        self.assertFalse(first["finish_complete"], first)
        self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], "workspace_close")
        closes_before = sum(e["action"] == "workspace_close" for e in self.events())
        self.configure(observation={"state": "working", "identity_verified": True, "prompt_verified": True})

        code, retry = self.call("finish")

        self.assertEqual((code, retry["finish_complete"]), (10, False), retry)
        self.assertFalse(self.state()["jobs"][0]["workspace_closed"])
        self.assertEqual(sum(e["action"] == "workspace_close" for e in self.events()), closes_before)
        self.configure(jobs={"job0": "missing"})
        self.assertTrue(self.call("finish")[1]["finish_complete"])

    def test_cancellation_preserves_active_unverified_and_unknown_effect_leases(self):
        for mode in ("working", "unverified", "unknown_effect", "foreign_lease"):
            with self.subTest(mode=mode):
                self.run = self.root / mode
                self.configure(jobs={"job0": "working"})
                self.call()
                job = self.state()["jobs"][0]
                store = AdmissionStore(self.admission_dir)
                if mode == "unverified":
                    self.configure(observation={"state": "idle", "identity_verified": False})
                elif mode == "unknown_effect":
                    self.configure(jobs={"job0": "missing"})
                    store.record_unknown_effect(job["admission_lease_id"], {
                        "action": "start", "status": "unknown", "pane_id": job["pane_id"],
                        "agent_name": job["agent_name"], "observation": {"state": "unknown",
                        "identity_verified": False, "prompt_verified": False}})
                elif mode == "foreign_lease":
                    self.configure(jobs={"job0": "missing"})
                    store.release(job["admission_lease_id"])
                    store.acquire(job["provider"], job["admission_model"], job["admission_lease_id"],
                                  cap=4, run_id="offline-other-run", launch_context=job["spec"])
                before = store.status()["leases"]
                closes = sum(e["action"] == "workspace_close" for e in self.events())

                code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                         coordinator_override_reason="Offline refusal check.")

                if mode in ("unknown_effect", "foreign_lease"):
                    self.assertEqual(code, 3, result)
                else:
                    self.assertEqual((code, result["finish_complete"]), (10, False), result)
                self.assertEqual(store.status()["leases"], before)
                self.assertIsNone(self.state()["jobs"][0]["worker_disposition"])
                self.assertEqual(sum(e["action"] == "workspace_close" for e in self.events()), closes)
                if mode != "unknown_effect":
                    store.release(job["admission_lease_id"])
                else:
                    store.release(job["admission_lease_id"], reconciliation_evidence="Offline fixture cleanup.")

    PI_LIMIT_PANE = (PACKAGE / "tests/fixtures/herdr/pi-go-usage-limit.txt").read_text()

    def pi_job_with_unproven_prompt(self, age=121, **fields):
        """A Pi job whose prompt was sent but never proven, `age` seconds ago."""
        self.write_jobs(1, runtime="pi", provider="codex", model="gpt-6-luna", effort="low")
        if fields:
            manifest = json.loads(self.manifest.read_text())
            manifest["jobs"][0].update(fields)
            self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "ambiguous"})
        code, result = self.call()
        self.assertEqual((code, result["jobs"][0]["issue_code"]), (6, "effect_delivery_unproven"), result)
        return self.age_pending_effect(age)

    def age_pending_effect(self, age, action="prompt"):
        state = self.state()
        job = state["jobs"][0]
        started = datetime.now(timezone.utc) - timedelta(seconds=age)
        job["pending_effect"] = {"action": action, "started_at": started.isoformat()}
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        return job

    def cancel_job0(self, *extra, reason="Provider quota ended this worker."):
        kwargs = {name: True for name in extra}
        return self.call("finish", coordinator_disposition_override="job0=cancelled",
                         coordinator_override_reason=reason, **kwargs)

    def assert_closed_once(self, reason="Provider quota ended this worker."):
        """The job is cancelled and its slot is free; another finish changes nothing."""
        store = AdmissionStore(self.admission_dir)
        job = self.state()["jobs"][0]
        self.assertEqual((job["worker_disposition"], job["settled"], job["workspace_closed"],
                          job["pending_effect"]), ("cancelled", True, True, None))
        self.assertIn(reason, next(item["evidence"] for item in job["history"]
                                   if item["action"] == "coordinator_cancelled"))
        self.assertEqual(store.status()["leases"], [])
        store.acquire("codex", "other-model", "other-lease", cap=4, run_id="offline-other-run",
                      bypass_admission=True)
        leases = store.status()["leases"]
        effects = [event for event in self.events() if event["action"] != "observe"]

        self.assertTrue(self.call("finish")[1]["finish_complete"])
        self.call("resume")

        self.assertEqual(self.state()["jobs"][0], job)
        self.assertEqual(store.status()["leases"], leases)
        self.assertEqual([event for event in self.events() if event["action"] != "observe"], effects)
        self.assertEqual(sum(event["action"] == "workspace_close" for event in effects), 1)
        return job

    def test_recognized_pi_limit_lets_finish_close_an_unproven_prompt(self):
        for state in ("idle", "done", "exited"):
            for deferred in ((), ("defer_quota_recovery",)):
                with self.subTest(state=state, deferred=bool(deferred)):
                    self.run = self.root / f"limit-{state}-{len(deferred)}"
                    self.admission_dir = self.root / f"admission-{state}-{len(deferred)}"
                    isolate_admission_state(self, self.admission_dir)
                    # Recent on purpose: the provider error is the evidence, not the age.
                    before = self.pi_job_with_unproven_prompt(age=0)
                    prompts = sum(event["action"] == "prompt" for event in self.events())
                    observation = {"state": state, "identity_verified": True}
                    if state == "exited":
                        observation["exit_code"] = 1
                    self.configure(observation=observation, pane_output=self.PI_LIMIT_PANE)

                    code, result = self.cancel_job0(*deferred)

                    self.assertEqual((code, result["finish_complete"]), (10, True), result)
                    self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), prompts)
                    job = self.assert_closed_once()
                    self.assertTrue(any(item["action"] == "rate_limit_effect_reconciled"
                                        and item["attempt_id"] == before["attempt_id"]
                                        for item in job["history"]))
                    self.assertFalse(any(item["action"] == "effect_abandoned" for item in job["history"]))
                    (self.root / "closed-workspaces.json").unlink()
                    (self.root / "events.json").unlink()

    def test_assignment_that_quotes_the_pi_error_keeps_the_slot(self):
        quote = self.PI_LIMIT_PANE.strip()
        status, body = quote.split("429", 1)
        purpose = {"required_context": [{"path": str(self.context_test), "kind": "test",
                                         "purpose": f"Explain this line:\n{quote}"}]}
        for name, task, fields in (
                ("own line", f"Explain this error:\n{quote}\n", {}),
                ("in a sentence", f"Explain {quote} briefly.\n", {}),
                ("bold", f"Explain:\n**{status.strip()}** 429{body}\n", {}),
                ("code", f"Explain:\n`{status}429` `{body.strip()}`\n", {}),
                ("context purpose", "Explain the context.\n", purpose)):
            with self.subTest(name):
                self.run = self.root / f"quote-{name}"
                self.admission_dir = self.root / f"admission-quote-{name}"
                isolate_admission_state(self, self.admission_dir)
                self.task.write_text(task)
                before = self.pi_job_with_unproven_prompt(age=0, **fields)
                self.configure(jobs={"job0": "ambiguous"}, pane_output=self.PI_LIMIT_PANE,
                               observation={"state": "idle", "identity_verified": True})

                self.call("resume")
                _, result = self.cancel_job0()

                self.assertFalse(result["finish_complete"], result)
                self.assertIn("may still start", result["finish"]["jobs"]["job0"]["issue"])
                job = self.state()["jobs"][0]
                self.assertEqual((job["pending_effect"], job["attempt_id"], job["rate_limit_seen"]),
                                 (before["pending_effect"], before["attempt_id"], False))
                self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 1)
                self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 1)

                self.age_pending_effect(121)
                self.assertTrue(self.cancel_job0()[1]["finish_complete"])
                (self.root / "closed-workspaces.json").unlink()
                (self.root / "events.json").unlink()

    def test_finished_pi_report_that_quotes_the_error_starts_no_backoff(self):
        self.write_jobs(1, runtime="pi", provider="codex", model="gpt-6-luna", effort="low")
        self.configure(pane_output=self.PI_LIMIT_PANE)

        self.call()
        self.call("resume")

        job = self.state()["jobs"][0]
        self.assertIsNotNone(job["collection"])
        self.assertIsNone(job["collection_error"])
        self.assertFalse(job["rate_limit_seen"])
        self.assertFalse(any(item["action"] == "provider_rate_limit" for item in job["history"]))

    def test_pi_limit_that_outlasts_recovery_can_still_be_closed(self):
        for name, delay in (("long", 2592000), ("persistent", 0)):
            with self.subTest(limit=name):
                self.run = self.root / f"limit-{name}"
                self.admission_dir = self.root / f"admission-{name}"
                isolate_admission_state(self, self.admission_dir)
                self.pi_job_with_unproven_prompt()
                pane = self.PI_LIMIT_PANE.replace('"message"', f'"retry-after":{delay},"message"')
                self.configure(jobs={"job0": "ambiguous"}, pane_output=pane,
                               observation={"state": "idle", "identity_verified": True})
                self.call("resume")
                self.call("resume")
                job = self.state()["jobs"][0]
                self.assertEqual(job["rate_limit_recoveries"], 1)
                self.assertFalse(job["settled"])
                prompts = sum(event["action"] == "prompt" for event in self.events())
                if name == "long":
                    self.assertEqual((prompts, job["phase"], job["admission_wait"]["reason"]),
                                     (1, "pending", "backoff"))
                    self.assertEqual(AdmissionStore(self.admission_dir).status()["leases"], [])
                else:
                    self.assertEqual((prompts, job["pending_effect"]), (2, None))
                    self.assertIn("single bounded recovery", job["issue"])
                    self.assertEqual(AdmissionStore(self.admission_dir).status()["active_count"], 1)
                self.assertFalse(self.call("finish")[1]["finish_complete"])

                code, result = self.cancel_job0()

                self.assertEqual((code, result["finish_complete"]), (10, True), result)
                self.assert_closed_once()
                (self.root / "closed-workspaces.json").unlink()
                (self.root / "events.json").unlink()

    def test_cancellation_abandons_an_unproven_prompt_of_an_inactive_worker(self):
        before = self.pi_job_with_unproven_prompt()
        self.configure(observation={"state": "idle", "identity_verified": True},
                       pane_output="Error: the provider returned an unfamiliar message.")
        self.assertFalse(self.call("finish")[1]["finish_complete"])
        self.assertEqual(self.state()["jobs"][0]["pending_effect"], before["pending_effect"])

        code, result = self.cancel_job0()

        self.assertEqual((code, result["finish_complete"]), (10, True), result)
        job = self.assert_closed_once()
        abandoned = [item for item in job["history"] if item["action"] == "effect_abandoned"]
        self.assertEqual(len(abandoned), 1)
        self.assertEqual({key: abandoned[0][key] for key in
                          ("pending_action", "started_at", "attempt_id", "pane_id", "worker_state", "reason")},
                         {"pending_action": "prompt", "started_at": before["pending_effect"]["started_at"],
                          "attempt_id": before["attempt_id"], "pane_id": before["pane_id"],
                          "worker_state": "idle", "reason": "Provider quota ended this worker."})
        self.assertIn("never proven", next(item["evidence"] for item in job["history"]
                                           if item["action"] == "coordinator_cancelled"))
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 1)

    def test_cancellation_refuses_an_unproven_prompt_that_may_still_run(self):
        idle = {"state": "idle", "identity_verified": True}
        cases = (("working", 121, {"state": "working", "identity_verified": True, "prompt_verified": False}),
                 ("unknown", 121, {"state": "unknown", "identity_verified": True}),
                 ("blocked", 121, {"state": "blocked", "identity_verified": True}),
                 ("unverified", 121, {"state": "idle", "identity_verified": False}),
                 ("just sent", 0, idle), ("window still open", 100, idle), ("clock moved back", -3600, idle))
        self.pi_job_with_unproven_prompt()
        store = AdmissionStore(self.admission_dir)
        leases = store.status()["leases"]
        self.assertEqual(len(leases), 1)
        for name, age, observation in cases:
            with self.subTest(name):
                before = self.age_pending_effect(age)
                self.configure(observation=observation)

                code, result = self.cancel_job0()

                self.assertFalse(result["finish_complete"], result)
                self.assertIn("may still start" if observation is idle else "active or unverified",
                              result["finish"]["jobs"]["job0"]["issue"])
                job = self.state()["jobs"][0]
                self.assertEqual(job["pending_effect"], before["pending_effect"])
                self.assertIsNone(job["worker_disposition"])
                self.assertEqual(store.status()["leases"], leases)
                self.assertFalse(any(event["action"] == "workspace_close" for event in self.events()))

    def test_cancellation_still_refuses_other_unresolved_effects(self):
        self.pi_job_with_unproven_prompt()
        store = AdmissionStore(self.admission_dir)
        leases = store.status()["leases"]
        # Verified idle would prove a non-Codex start, so observe that one as unknown.
        for action in ("split", "move", "retry_setup", "start", "jail", "continue", "workspace_close"):
            with self.subTest(action):
                before = self.age_pending_effect(3600, action)
                engine = Engine(self.run, None, None)
                engine.load()
                checkpoints = engine.coordinator_checkpoint_store
                checkpoints.append(engine.coordinator_checkpoint_summary(), "checkpoint",
                                   checkpoints.latest()["sequence"])
                self.configure(observation={"state": "unknown" if action == "start" else "idle",
                                            "identity_verified": True})

                _, result = self.cancel_job0()

                self.assertFalse(result["finish_complete"], result)
                self.assertIn("unresolved external effect", result["finish"]["jobs"]["job0"]["issue"])
                self.assertEqual(self.state()["jobs"][0]["pending_effect"], before["pending_effect"])
                self.assertEqual(store.status()["leases"], leases)

    def test_cancellation_refuses_an_unproven_prompt_after_its_workspace_closed(self):
        before = self.pi_job_with_unproven_prompt()
        (self.root / "closed-workspaces.json").write_text(json.dumps([before["workspace_id"]]))
        self.configure(observation_error="Offline owned pane no longer exists.")

        _, result = self.cancel_job0()

        self.assertFalse(result["finish_complete"], result)
        self.assertIn("unresolved external effect", result["finish"]["jobs"]["job0"]["issue"])
        self.assertEqual(self.state()["jobs"][0]["pending_effect"], before["pending_effect"])

    def test_interrupted_checkpoint_accepts_a_recorded_prompt_resolution(self):
        for action in ("effect_abandoned", "rate_limit_effect_reconciled"):
            with self.subTest(action):
                job = {"history": [{"action": action, "pending_action": "prompt", "attempt_id": "a"}]}
                for detail, attempt, expected in (("prompt", "a", True), ("start", "a", False), ("prompt", "b", False)):
                    decision = {"job_id": "job0", "attempt_id": attempt, "kind": "pending_effect",
                                "detail": f"{detail} delivery is unverified"}
                    job["attempt_id"] = attempt
                    self.assertIs(Engine.checkpoint_decision_is_reconciled(decision, {"job0": job}), expected)

    def test_cancellation_does_not_replace_a_collected_worker_result(self):
        self.prepare_worker_outcome("ready")
        code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                 coordinator_override_reason="Offline refusal check.")
        self.assertEqual((code, result["finish_complete"]), (10, False), result)
        self.assertIn("collected", result["finish"]["jobs"]["job0"]["issue"])
        self.assertFalse(self.state()["jobs"][0]["workspace_closed"])
        self.assertTrue(self.call("finish")[1]["finish_complete"])

    def test_cancelled_writer_retains_in_use_worktree_then_releases_abandoned_candidate(self):
        record, _ = self.configure_repository_writer(merge_candidate=False)
        self.configure(jobs={"job0": "missing"})
        self.call()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=record["path"])
        try:
            code, result = self.call("finish", coordinator_disposition_override="job0=cancelled",
                                     coordinator_override_reason="Offline interrupted writer abandoned.")
            self.assertEqual((code, result["finish_complete"]), (10, True), result)
            outcome = result["finish"]["jobs"]["job0"]
            self.assertFalse(outcome["repository_worktree_released"])
            self.assertIn("in use", outcome["repository_worktree_retained_reason"])
            self.assertTrue(Path(record["path"]).is_dir())
        finally:
            process.terminate()
            process.wait(timeout=5)
        code, result = self.call("finish")
        self.assertEqual((code, result["finish_complete"]), (10, True), result)
        self.assertTrue(result["finish"]["jobs"]["job0"]["repository_worktree_released"])
        self.assertFalse(Path(record["path"]).exists())

    def manual_continuation_fixture(self, phase="moved", pending_action=None):
        self.configure(jobs={"job0": "working"})
        self.call()
        state = self.state()
        job = state["jobs"][0]
        pending = {"action": pending_action, "started_at": state["updated_at"]} if pending_action else None
        job.update(phase=phase, pending_effect=pending, settled=False, activity_seen=False,
                   rate_limit_seen=True, rate_limit_recoveries=1, rate_limit_until=0,
                   issue="provider usage limit persisted after the single bounded recovery")
        engine = Engine(self.run, None, None)
        engine.state = state
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        engine.coordinator_checkpoint_store.append(engine.coordinator_checkpoint_summary(), "checkpoint")
        output = Path(job["host_output"])
        (output / "result.md").write_text("Completed by hand in the same owned pane.\n")
        (output / "DONE").touch()
        (output / "receipt.json").write_text(json.dumps({
            "schema_version": 1, "request_id": "test-request", "job_id": "job0",
            "attempt_id": job["attempt_id"], "outcome": "complete",
            "artifacts": ["result.md"], "unresolved": [],
        }))
        self.configure()
        return job

    def test_finish_settles_manual_continuation_without_an_extra_resume(self):
        before = self.manual_continuation_fixture()
        events_before = len(self.events())

        code, result = self.call("finish")

        self.assertEqual(code, 0, result)
        self.assertEqual((code, result["finish_complete"]), (0, True))
        job = self.state()["jobs"][0]
        self.assertEqual(job["phase"], "submitted")
        self.assertTrue(job["settled"])
        self.assertTrue(job["workspace_closed"])
        self.assertFalse(job["admission_acquired"])
        self.assertEqual(job["attempt_id"], before["attempt_id"])
        telemetry = json.loads((Path(job["host_output"]) / "telemetry.json").read_text())
        self.assertIsNotNone(telemetry["ended_at"])
        self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS
                             for event in self.events()[events_before:]))

    def test_finish_collects_receipts_with_more_than_32_artifacts(self):
        job = self.manual_continuation_fixture()
        output = Path(job["host_output"])
        artifacts = ["result.md"]
        for index in range(32):
            name = f"evidence-{index}.txt"
            (output / name).write_text(f"evidence {index}\n")
            artifacts.append(name)
        receipt = json.loads((output / "receipt.json").read_text())
        receipt["artifacts"] = artifacts
        (output / "receipt.json").write_text(json.dumps(receipt))

        code, result = self.call("finish")

        self.assertEqual(code, 0, result)
        self.assertTrue(result["finish_complete"])
        self.assertEqual(len(self.state()["jobs"][0]["collection"]["artifacts"]), 33)

    def test_resume_settles_manual_continuation_without_relaunching(self):
        before = self.manual_continuation_fixture()
        events_before = len(self.events())

        code, result = self.call("resume")

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        job = self.state()["jobs"][0]
        self.assertTrue(job["settled"])
        self.assertEqual(job["attempt_id"], before["attempt_id"])
        self.assertFalse(job["workspace_closed"])
        self.assertFalse(job["admission_acquired"])
        self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS
                             for event in self.events()[events_before:]))
        self.assertEqual(self.call("finish")[0], 0)

    def test_resume_does_not_relaunch_a_receipted_attempt_with_unverified_pane_identity(self):
        self.manual_continuation_fixture()
        self.configure(observation={"state": "done", "identity_verified": False})
        events_before = len(self.events())

        _, result = self.call("resume")

        self.assertFalse(result["jobs"][0]["settled"])
        self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS
                             for event in self.events()[events_before:]))
        self.assertFalse(self.state()["jobs"][0]["workspace_closed"])

    def test_finish_reconciles_receipts_from_other_pre_submission_phases(self):
        for phase in ("ready", "retry_ready"):
            with self.subTest(phase=phase):
                self.run = self.root / phase
                self.manual_continuation_fixture(phase=phase)
                events_before = len(self.events())

                code, result = self.call("finish")

                self.assertEqual((code, result["finish_complete"]), (0, True))
                self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS
                                     for event in self.events()[events_before:]))

    def test_finish_refuses_invalid_manual_continuation_receipts_even_with_done(self):
        for mode in ("missing", "malformed", "request_id", "job_id", "attempt_id",
                     "missing_artifact", "escape", "symlink"):
            with self.subTest(mode=mode):
                self.run = self.root / mode
                job = self.manual_continuation_fixture()
                output = Path(job["host_output"])
                receipt_path = output / "receipt.json"
                receipt = json.loads(receipt_path.read_text())
                if mode == "missing":
                    receipt_path.unlink()
                elif mode == "malformed":
                    receipt_path.write_text("not JSON")
                else:
                    if mode in ("request_id", "job_id", "attempt_id"):
                        receipt[mode] = "another-identity"
                    elif mode == "missing_artifact":
                        receipt["artifacts"] = ["missing.md"]
                    elif mode == "escape":
                        receipt["artifacts"] = ["../result.md"]
                    else:
                        (output / "link.md").symlink_to(output / "result.md")
                        receipt["artifacts"] = ["link.md"]
                    receipt_path.write_text(json.dumps(receipt))
                events_before = len(self.events())

                _, result = self.call("finish")

                self.assertFalse(result["finish_complete"])
                self.assertFalse(result["jobs"][0]["settled"])
                self.assertEqual(result["jobs"][0]["phase"], "moved")
                self.assertIsNotNone(result["jobs"][0]["collection_error"])
                self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"workspace_close"}
                                     for event in self.events()[events_before:]))

    def test_receipt_cannot_close_or_relaunch_an_ambiguous_manual_continuation(self):
        observations = (
            {"state": "working", "identity_verified": True, "prompt_verified": True},
            {"state": "blocked", "identity_verified": True},
            {"state": "unknown", "identity_verified": True},
            {"state": "done", "identity_verified": False},
        )
        for index, observation in enumerate(observations):
            for operation, list_error in (("finish", False), ("resume", False), ("finish", True)):
                with self.subTest(observation=observation, operation=operation, list_error=list_error):
                    self.run = self.root / f"ambiguous-{index}-{operation}-{list_error}"
                    self.manual_continuation_fixture()
                    self.configure(observation=observation,
                                   workspace_list_error="workspace list unavailable" if list_error else None)
                    events_before = len(self.events())

                    _, result = self.call(operation)

                    self.assertFalse(result["jobs"][0]["settled"])
                    self.assertFalse(result["jobs"][0]["workspace_closed"])
                    self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"workspace_close"}
                                         for event in self.events()[events_before:]))

    def test_receipt_cannot_resolve_ambiguous_resource_effects(self):
        for phase, pending in (("pending", "split"), ("split", "move"), ("moved", "retry_setup")):
            for operation, closed in (("finish", False), ("resume", False),
                                      ("finish", True), ("resume", True)):
                with self.subTest(pending=pending, operation=operation, closed=closed):
                    self.run = self.root / f"pending-{pending}-{operation}-{closed}"
                    before = self.manual_continuation_fixture(phase=phase, pending_action=pending)
                    (self.root / "closed-workspaces.json").write_text(json.dumps(
                        [before["workspace_id"]] if closed else []))
                    if closed:
                        self.configure(observation={"state": "unknown", "identity_verified": False})
                    events_before = len(self.events())

                    _, result = self.call(operation)

                    self.assertFalse(result["jobs"][0]["settled"])
                    self.assertFalse(result["jobs"][0]["workspace_closed"])
                    self.assertEqual(result["jobs"][0]["pending_effect"]["action"], pending)
                    self.assertFalse(any(event["action"] in self.TAKEOVER_EFFECT_ACTIONS | {"workspace_close"}
                                         for event in self.events()[events_before:]))


    def test_visible_working_marker_is_required_when_no_receipt_landed(self):
        self.configure(jobs={"job0": "unverified_working"})

        code, result = self.call()

        self.assertEqual((code, result["batch_state"]), (10, "partial"))
        self.assertFalse(result["jobs"][0]["settled"])
        self.assertIn("visible Working marker", result["jobs"][0]["issue"])

    def test_non_codex_startup_dialog_is_detected_before_sending_the_task_prompt(self):
        # P2: keep this custom Pi fixture a complete explicit tuple.
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "blocked"})

        code, result = self.call()

        self.assertEqual((code, result["batch_state"]), (10, "partial"))
        self.assertIn("dialog", result["jobs"][0]["issue"])
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_completed_pi_job_releases_its_provider_prefixed_model_lease_on_initial_run(self):
        self.write_jobs(1, runtime="pi", provider="codex", model="codex/gpt-6-luna", effort="low")

        code, result = self.call()

        self.assertEqual(code, 0, result)
        self.assertTrue(result["collection_complete"])
        self.assertTrue(result["jobs"][0]["settled"])
        self.assertFalse(result["jobs"][0]["admission_acquired"])
        self.assertEqual(AdmissionStore(self.admission_dir).status()["leases"], [])

    def test_pi_provider_override_without_model_is_rejected_in_manifest_validation(self):
        self.write_jobs(1, runtime="pi", provider="llama-local")

        code, result = self.call(real=True, preview=True)

        # A local provider without the explicit local-lane marker is rejected.
        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("explicit local_lane opt-in", result["message"])
        self.assertFalse(self.run.exists())

    def test_runtime_without_effort_support_is_rejected_before_launch(self):
        policy = json.loads(self.policy.read_text())
        policy["runtime_kinds"]["gemini"] = "gemini"
        self.policy.write_text(json.dumps(policy))
        self.write_jobs(1, runtime="gemini")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["override"]["effort"] = "high"
        self.manifest.write_text(json.dumps(manifest))

        code, result = self.call(real=True, preview=True)

        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("runtime gemini does not support an effort override", result["message"])
        self.assertFalse(self.run.exists())

    def test_effort_values_outside_each_runtime_capability_are_rejected(self):
        policy = json.loads(self.policy.read_text())
        policy["runtime_kinds"]["claude-code"] = "claude"
        self.policy.write_text(json.dumps(policy))
        cases = (("codex", "auto"), ("pi", "auto"),
                 ("claude-code", "off"), ("omp", "none"))
        for runtime, effort in cases:
            with self.subTest(runtime=runtime, effort=effort):
                self.write_jobs(1, runtime=runtime)
                manifest = json.loads(self.manifest.read_text())
                manifest["jobs"][0]["override"]["effort"] = effort
                self.manifest.write_text(json.dumps(manifest))

                code, result = self.call(real=True, preview=True)

                self.assertEqual((code, result["error"]), (2, "invalid_input"))
                self.assertIn(f"not supported by runtime {runtime}", result["message"])
                self.assertFalse(self.run.exists())

    def test_large_valid_batch_state_can_resume(self):
        self.write_jobs(6)
        self.task.write_text("x" * 90000)
        self.assertEqual(self.call(wait_seconds=2)[0], 0)
        self.assertGreater((self.run / "state.json").stat().st_size, 1048576)
        self.assertEqual(self.call("status", wait_seconds=2)[0], 0)

    def test_oversized_second_prompt_is_rejected_before_any_launch(self):
        self.write_jobs(2)
        large = self.root / "large.md"
        large.write_text("x" * 99900)
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][1]["task_file"] = str(large)
        self.manifest.write_text(json.dumps(manifest))
        self.assertEqual(self.call(preview=True)[0], 2)
        self.assertEqual(self.call()[0], 2)
        self.assertFalse((self.root / "events.json").exists())
        self.assertFalse((self.run / "state.json").exists())

    def test_live_cli_is_blocked_in_jail_before_host_access(self):
        if not Path("/ctx").exists():
            self.skipTest("jail-specific live guard")
        code, result = self.call(real=True)
        self.assertEqual((code, result["error"]), (4, "unavailable_capability"))
        self.assertFalse((self.root / "events.json").exists())
        self.assertFalse((self.run / "state.json").exists())

    def test_mixed_batch_observes_each_launch_before_starting_the_next(self):
        self.write_jobs(5, ["ordinary", "deep_research", "deep_research", "ordinary", "ordinary"])
        code, result = self.call(wait_seconds=self.SETTLE_LIMIT)
        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        events = self.events()
        first_observe = next(i for i, event in enumerate(events) if event["action"] == "observe")
        launches_before_first_observe = [event for event in events[:first_observe]
                                         if event["action"] in ("start", "jail")]
        self.assertEqual(len(launches_before_first_observe), 1)
        self.assertEqual(sum(event["action"] in ("start", "jail") for event in events), 5)
        self.assertEqual([job["route"]["mode"] for job in result["jobs"]], ["agent", "jail", "jail", "agent", "agent"])
        self.assertTrue(all(job["settled"] for job in result["jobs"]))
        self.assertEqual(result["acceptance"], "pending")
        for event in events:
            if event["action"] in ("start", "prompt", "jail", "observe"):
                self.assertTrue(event["pane_id"].startswith("moved:"))

    def test_eight_codex_jobs_share_four_host_slots_with_direct_launches(self):
        policy = json.loads(self.policy.read_text())
        policy["provider_admission"]["provider_caps"]["codex"] = 4
        self.policy.write_text(json.dumps(policy))
        self.write_jobs(8, runtime="codex", concurrency=8, provider="codex", model="gpt-6-luna")
        self.configure(jobs={f"job{index}": "working" for index in range(4)})

        # Stopping at the fourth start could miss a fifth: wait until the rest are refused too.
        self.run_until(started_or_refused, wait_seconds=0.5)
        # One more call with the slots full must not start another job.
        _, result = self.call("resume", wait_seconds=0.2)
        direct_status = subprocess.run(
            [sys.executable, "-B", str(PACKAGE / "scripts/herdr-admission.py"),
             "status", "--provider", "codex"],
            capture_output=True, text=True, timeout=5,
        )
        direct_acquire = subprocess.run(
            [sys.executable, "-B", str(PACKAGE / "scripts/herdr-admission.py"),
             "acquire", "--provider", "codex", "--model", "gpt-6-luna", "--lease-id", "direct-extra",
             "--policy", str(self.policy)],
            capture_output=True, text=True, timeout=5,
        )

        self.assertEqual(direct_status.returncode, 0, direct_status.stderr)
        self.assertEqual(direct_acquire.returncode, 0, direct_acquire.stderr)
        self.assertEqual(sum(event["action"] == "split" for event in self.events()), 4)
        self.assertEqual(sum(job["phase"] == "pending" for job in result["jobs"]), 4)
        self.assertEqual(result["provider_active"]["codex"], 4)
        self.assertEqual(json.loads(direct_status.stdout)["active_count"], 4)
        self.assertFalse(json.loads(direct_acquire.stdout)["admitted"])

    def test_rate_limited_assignment_retries_after_backoff_without_losing_lease_or_artifacts(self):
        # P2: retry scenarios use a complete explicit custom Pi tuple.
        self.write_jobs(2, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["cwd"] = str(self.root)
        manifest["jobs"][0]["writes_repository"] = True
        lease = {"schema_version": 1, "path": str(self.root), "lease_id": "treehouse-lease-1",
                 "lease_holder": "test-request", "repo_root": str(self.root),
                 "git_common_dir": str(self.root / ".git"), "base_commit": "a" * 40}
        manifest["jobs"][0]["repository_worktree"] = lease
        manifest["jobs"][0]["editable_paths"] = [str(self.root / "editable-job0.txt")]
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "rate_limited_once"})

        code, result = self.call(wait_seconds=self.SETTLE_LIMIT)
        state = self.state()
        job = state["jobs"][0]
        retries = [item for item in job["history"] if item["action"] == "rate_limit_retry"]

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        self.assertEqual(len(retries), 1)
        if not retries:
            return
        retry = retries[0]
        self.assertNotEqual(retry["attempt_id"], job["attempt_id"])
        self.assertTrue(retry["pane_id"].startswith("moved:"))
        self.assertTrue(Path(retry["host_output"], "rate-limit-evidence.md").is_file())
        self.assertEqual(job["spec"]["repository_worktree"], lease)
        self.assertTrue(job["settled"])
        self.assertTrue(state["jobs"][1]["settled"])
        telemetry = json.loads((Path(job["host_output"]) / "telemetry.json").read_text())
        self.assertEqual(telemetry["continuation_count"], 1)
        self.assertEqual(telemetry["continuation_reasons"][0]["reason"], "rate_limit_backoff")
        self.assertEqual(telemetry["quota_signals"][0]["kind"], "rate_limit")
        second_job_splits = [event for event in self.events()
                             if event["job_id"] == "job1" and event["action"] == "split"]
        self.assertTrue(second_job_splits)
        self.assertGreaterEqual(second_job_splits[0]["at"], retry["retry_at"])

    def test_explicit_start_rate_limit_retries_even_without_a_registered_worker(self):
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "rate_limited_start_once"})

        code, result = self.call(wait_seconds=1.2)
        job = self.state()["jobs"][0]
        retries = [item for item in job["history"] if item["action"] == "rate_limit_retry"]

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        self.assertEqual(len(retries), 1)
        if len(retries) != 1:
            return
        retry = retries[0]
        self.assertTrue(retry["pane_id"].startswith("moved:"))
        self.assertTrue(Path(retry["host_output"], "rate-limit-evidence.md").is_file())
        self.assertNotEqual(retry["attempt_id"], job["attempt_id"])

    def test_managed_rate_limit_uses_bounded_default_when_metadata_is_absent(self):
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "rate_limited_without_metadata_once"})

        before = time.time()
        code, result = self.call(wait_seconds=0.3)
        state = self.state()
        job = state["jobs"][0]
        limited = next(item for item in job["history"] if item["action"] == "provider_rate_limit")
        retry = next(item for item in job["history"] if item["action"] == "rate_limit_retry")

        self.assertEqual((code, result["batch_state"]), (0, "active"))
        self.assertEqual(limited["source"], "default")
        self.assertGreaterEqual(retry["retry_at"] - before, 59)
        self.assertLessEqual(retry["retry_at"] - before, 61)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 1)

    def test_managed_rate_limit_stops_after_one_recovery_attempt(self):
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "rate_limited_always"})

        code, result = self.call(wait_seconds=1.2)
        job = self.state()["jobs"][0]
        retries = [item for item in job["history"] if item["action"] == "rate_limit_retry"]
        prompts = [event for event in self.events() if event["action"] == "prompt"]

        self.assertIn(code, (0, 10))
        self.assertEqual(len(retries), 1)
        self.assertEqual(job["rate_limit_recoveries"], 1)
        self.assertEqual(len(prompts), 2)
        self.assertIn("single bounded recovery", job["issue"])

    def test_usage_limit_handoff_reconciles_append_only_coordinator_checkpoint(self):
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "rate_limited_always"})

        code, _ = self.call(wait_seconds=1.2)

        self.assertIn(code, (0, 10))
        checkpoint_path = self.run / "coordinator-checkpoints.jsonl"
        original_log = checkpoint_path.read_bytes()
        checkpoints = [json.loads(line) for line in original_log.splitlines()]
        self.assertGreaterEqual(len(checkpoints), 2)
        self.assertEqual([item["sequence"] for item in checkpoints],
                         list(range(1, len(checkpoints) + 1)))
        checkpoint = checkpoints[-1]
        self.assertEqual(checkpoint["reason"], "checkpoint")
        self.assertEqual(checkpoint["active_owners"][0]["job_id"], "job0")
        self.assertEqual(checkpoint["active_owners"][0]["pane_id"], "moved:job0")
        decision = next(item for item in checkpoint["unresolved_decisions"]
                        if item["kind"] == "provider_usage_limit")
        self.assertIn("single bounded recovery", decision["detail"])
        self.assertIn("do not retry it", checkpoint["next_safe_action"])
        effects_before = [event["action"] for event in self.events()
                          if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]

        successor_code, _ = self.call("resume", wait_seconds=0.3)

        self.assertIn(successor_code, (0, 10))
        self.assertTrue(checkpoint_path.read_bytes().startswith(original_log))
        effects_after = [event["action"] for event in self.events()
                         if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]
        self.assertEqual(effects_after, effects_before)
        successor_log = checkpoint_path.read_bytes()
        successor_checkpoints = [json.loads(line) for line in successor_log.splitlines()]
        successor_checkpoint = successor_checkpoints[-1]
        self.assertGreater(successor_checkpoint["sequence"], checkpoint["sequence"])
        self.assertEqual(successor_checkpoints[len(checkpoints) - 1], checkpoint)
        self.assertEqual(successor_checkpoint["active_owners"], checkpoint["active_owners"])
        self.assertTrue(any(item["kind"] == "provider_usage_limit"
                            for item in successor_checkpoint["unresolved_decisions"]))
        self.assertTrue(any(item["kind"] == "collection_error"
                            for item in successor_checkpoint["unresolved_decisions"]))
        self.assertIn("do not retry it", successor_checkpoint["next_safe_action"])

    def test_coordinator_checkpoint_summary_fails_fast_on_missing_required_state_fields(self):
        code, _ = self.call()
        self.assertEqual(code, 0)

        engine = Engine(self.run, None, None)
        engine.load()
        job = engine.state["jobs"][0]
        job["rate_limit_seen"] = True
        job["rate_limit_recoveries"] = 1
        job.update(phase="started", pane_id="test-pane", settled=False)
        required_fields = [
            (engine.state, "session_id"),
            (job, "workspace_id"),
            (job, "rate_limit_seen"),
            (job, "rate_limit_recoveries"),
            (job, "issue"),
            (job, "collection_error"),
            (job, "collection"),
        ]
        for record, field in required_fields:
            with self.subTest(field=field):
                value = record.pop(field)
                try:
                    with self.assertRaises(KeyError):
                        engine.coordinator_checkpoint_summary()
                finally:
                    record[field] = value

        job_id = job["spec"]["job_id"]
        required_decision_fields = [
            ("collection", "collection_error"),
            ("collection_error", "collection_error"),
            ("issue", "coordinator_review"),
        ]
        for field, kind in required_decision_fields:
            with self.subTest(reconciliation_field=field):
                value = job.pop(field)
                try:
                    decision = {"job_id": job_id, "attempt_id": job["attempt_id"], "kind": kind}
                    with self.assertRaises(KeyError):
                        Engine.checkpoint_decision_is_reconciled(decision, {job_id: job})
                finally:
                    job[field] = value

        owner = {"job_id": job_id, "attempt_id": job["attempt_id"], "pane_id": None}
        value = job.pop("observed")
        try:
            with self.assertRaises(KeyError):
                engine.checkpoint_owner_is_reconciled(owner, {"active_owners": []}, {job_id: job})
        finally:
            job["observed"] = value

        job["settled"] = True
        observed = job["observed"]
        observed_owner = {"job_id": job_id, "attempt_id": job["attempt_id"], "pane_id": None}
        for field in ("identity_verified", "state"):
            with self.subTest(observation_field=field):
                value = observed.pop(field)
                try:
                    with self.assertRaises(KeyError):
                        engine.checkpoint_owner_is_reconciled(
                            observed_owner, {"active_owners": []}, {job_id: job})
                    if field == "identity_verified":
                        decision = {"job_id": job_id, "attempt_id": job["attempt_id"],
                                    "kind": "coordinator_review"}
                        with self.assertRaises(KeyError):
                            Engine.checkpoint_decision_is_reconciled(decision, {job_id: job})
                finally:
                    observed[field] = value

        history = job["history"]
        job["history"] = [{}]
        try:
            decision = {"job_id": job_id, "attempt_id": job["attempt_id"],
                        "kind": "provider_usage_limit"}
            with self.assertRaises(KeyError):
                Engine.checkpoint_decision_is_reconciled(decision, {job_id: job})
            stale_attempt = "a" * 32
            if stale_attempt == job["attempt_id"]:
                stale_attempt = "b" * 32
            stale_owner = {"job_id": job_id, "attempt_id": stale_attempt, "pane_id": None}
            with self.assertRaises(KeyError):
                engine.checkpoint_owner_is_reconciled(
                    stale_owner, {"active_owners": []}, {job_id: job})
        finally:
            job["history"] = history

    def test_stale_state_cannot_erase_checkpoint_owner_or_decision_before_launch(self):
        self.write_jobs(1, runtime="pi", provider="llama-local", model="qwen3.8-27b-uncensored", effort="medium")
        self.configure(jobs={"job0": "rate_limited_always"})

        code, _ = self.call(wait_seconds=1.2)

        self.assertIn(code, (0, 10))
        checkpoint_path = self.run / "coordinator-checkpoints.jsonl"
        original_log = checkpoint_path.read_bytes()
        original_checkpoint = json.loads(original_log.splitlines()[-1])
        self.assertTrue(original_checkpoint["active_owners"])
        self.assertTrue(any(item["kind"] == "provider_usage_limit"
                            for item in original_checkpoint["unresolved_decisions"]))

        stale_state = self.state()
        job = stale_state["jobs"][0]
        job.update(phase="pending", pane_id=None, pending_effect=None, settled=False,
                   observed=None, activity_seen=False, collection=None, collection_error=None,
                   issue=None, rate_limit_seen=False, rate_limit_recoveries=0,
                   rate_limit_until=None, admission_acquired=False)
        (self.run / "state.json").write_bytes(encoded(stale_state) + b"\n")
        effects_before = [event["action"] for event in self.events()
                          if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]

        successor_code, result = self.call("resume", wait_seconds=0.3)

        self.assertEqual(successor_code, 3)
        self.assertEqual(result["error"], "conflict")
        self.assertIn("Do not issue work", result["message"])
        effects_after = [event["action"] for event in self.events()
                         if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]
        self.assertEqual(effects_after, effects_before)
        reconciled_log = checkpoint_path.read_bytes()
        self.assertTrue(reconciled_log.startswith(original_log))
        reconciled = json.loads(reconciled_log.splitlines()[-1])
        self.assertEqual(reconciled["reason"], "takeover_reconciled")
        self.assertEqual(reconciled["reconciles_sequence"], original_checkpoint["sequence"])
        self.assertEqual(reconciled["active_owners"], original_checkpoint["active_owners"])
        self.assertTrue(any(item["kind"] == "provider_usage_limit"
                            for item in reconciled["unresolved_decisions"]))
        self.assertIn("owner job0 attempt", reconciled["next_safe_action"])
        self.assertIn("provider_usage_limit", reconciled["next_safe_action"])

    def test_prior_attempt_prompt_history_cannot_reconcile_current_pending_effect(self):
        code, _ = self.call()
        self.assertEqual(code, 0)

        state = self.state()
        job = state["jobs"][0]
        prior_attempt = "a" * 32
        if prior_attempt == job["attempt_id"]:
            prior_attempt = "b" * 32
        job["history"].extend((
            {"action": "prompt", "attempt_id": prior_attempt},
            {"action": "prompt"},
            {"action": "rate_limit_retry", "attempt_id": prior_attempt,
             "pending_action": "prompt"},
        ))
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")

        engine = Engine(self.run, None, None)
        engine.load()
        previous = engine.coordinator_checkpoint_store.latest()
        decision = {"job_id": "job0", "attempt_id": job["attempt_id"],
                    "kind": "pending_effect",
                    "detail": "prompt delivery is unverified; reconcile its exact owner before retrying."}
        checkpoint = engine.coordinator_checkpoint_store.append(
            {"request_id": state["request"]["request_id"],
             "coordinator_owner": state["session_id"], "active_owners": [],
             "unresolved_decisions": [decision],
             "next_safe_action": "Reconcile the pending prompt for the current attempt before retrying."},
            "checkpoint", previous["sequence"])
        checkpoint_path = self.run / "coordinator-checkpoints.jsonl"
        original_log = checkpoint_path.read_bytes()
        effects_before = [event["action"] for event in self.events()
                          if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]

        successor_code, result = self.call("resume", wait_seconds=0.3)

        self.assertEqual(successor_code, 3)
        self.assertEqual(result["error"], "conflict")
        self.assertIn("pending_effect", result["message"])
        effects_after = [event["action"] for event in self.events()
                         if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]
        self.assertEqual(effects_after, effects_before)
        reconciled_log = checkpoint_path.read_bytes()
        self.assertTrue(reconciled_log.startswith(original_log))
        reconciled = json.loads(reconciled_log.splitlines()[-1])
        self.assertEqual(reconciled["reason"], "takeover_reconciled")
        self.assertEqual(reconciled["reconciles_sequence"], checkpoint["sequence"])
        self.assertIn(decision, reconciled["unresolved_decisions"])

    def test_takeover_preserves_checkpoint_effect_with_different_current_action(self):
        code, _ = self.call()
        self.assertEqual(code, 0)

        engine = Engine(self.run, None, None)
        engine.load()
        job = engine.state["jobs"][0]
        job.update(phase="submitted", settled=False, history=[],
                   pending_effect={"action": "prompt", "started_at": "2030-01-01T00:00:00+00:00"})
        prior = engine.coordinator_checkpoint_store.latest()
        move_decision = {"job_id": "job0", "attempt_id": job["attempt_id"],
                         "kind": "pending_effect",
                         "detail": "move delivery is unverified; reconcile its exact owner before retrying."}
        checkpoint = engine.coordinator_checkpoint_store.append(
            {"request_id": engine.state["request"]["request_id"],
             "coordinator_owner": engine.state["session_id"], "active_owners": [],
             "unresolved_decisions": [move_decision],
             "next_safe_action": "Reconcile the pending move for the current attempt before retrying."},
            "checkpoint", prior["sequence"])

        with self.assertRaises(JobError) as caught:
            engine.reconcile_coordinator_checkpoint()

        self.assertEqual(caught.exception.kind, "conflict")
        reconciled = engine.coordinator_checkpoint_store.latest()
        self.assertEqual(reconciled["reason"], "takeover_reconciled")
        self.assertEqual(reconciled["reconciles_sequence"], checkpoint["sequence"])
        self.assertIn(move_decision, reconciled["unresolved_decisions"])
        self.assertTrue(any(item["kind"] == "pending_effect"
                            and item["detail"].startswith("prompt delivery")
                            for item in reconciled["unresolved_decisions"]))

    def test_checkpoint_store_accepts_worst_case_decision_count(self):
        store = CoordinatorCheckpointStore(self.run / "capacity-checkpoints.jsonl")
        decisions = [
            {"job_id": f"job{index}", "attempt_id": f"{index:032x}",
             "kind": kind, "detail": "x" * 512}
            for index in range(128)
            for kind in ("pending_effect", "provider_usage_limit", "collection_error", "worker_result")
        ]
        summary = {"request_id": "test-request", "coordinator_owner": "coordinator",
                   "active_owners": [], "unresolved_decisions": decisions,
                   "next_safe_action": "Review each decision before issuing work."}

        checkpoint = store.append(summary, "initial")

        self.assertEqual(len(checkpoint["unresolved_decisions"]), 512)
        self.assertEqual(len(store.latest()["unresolved_decisions"]), 512)

    def test_stale_pending_state_cannot_discard_checkpoint_owner_without_pane(self):
        code, result = self.call()
        self.assertEqual((code, result["batch_state"]), (0, "collected"))

        stale_state = self.state()
        job = stale_state["jobs"][0]
        job.update(phase="pending", pane_id=None, pending_effect=None, settled=False,
                   observed=None, activity_seen=False, collection=None, collection_error=None,
                   issue=None, admission_acquired=False)
        (self.run / "state.json").write_bytes(encoded(stale_state) + b"\n")

        engine = Engine(self.run, None, None)
        engine.load()
        owner = {"job_id": "job0", "attempt_id": job["attempt_id"],
                 "agent_name": job["agent_name"], "pane_id": None,
                 "workspace_id": None, "phase": "split"}
        prior = engine.coordinator_checkpoint_store.latest()
        checkpoint = engine.coordinator_checkpoint_store.append(
            {"request_id": stale_state["request"]["request_id"],
             "coordinator_owner": stale_state["session_id"], "active_owners": [owner],
             "unresolved_decisions": [],
             "next_safe_action": (f"Observe job0 attempt {job['attempt_id']} at an unverified pane "
                                  "before launching pending work.")},
            "checkpoint", prior["sequence"])
        checkpoint_path = self.run / "coordinator-checkpoints.jsonl"
        original_log = checkpoint_path.read_bytes()
        effects_before = [event["action"] for event in self.events()
                          if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]

        successor_code, result = self.call("resume", wait_seconds=0.3)

        self.assertEqual(successor_code, 3)
        self.assertEqual(result["error"], "conflict")
        self.assertIn("owner job0 attempt", result["message"])
        effects_after = [event["action"] for event in self.events()
                         if event["action"] in self.TAKEOVER_EFFECT_ACTIONS]
        self.assertEqual(effects_after, effects_before)
        reconciled_log = checkpoint_path.read_bytes()
        self.assertTrue(reconciled_log.startswith(original_log))
        reconciled = json.loads(reconciled_log.splitlines()[-1])
        self.assertEqual(reconciled["reason"], "takeover_reconciled")
        self.assertEqual(reconciled["reconciles_sequence"], checkpoint["sequence"])
        self.assertEqual(reconciled["active_owners"], [owner])
        self.assertIn("Do not issue work", reconciled["next_safe_action"])

    def test_legacy_retry_history_consumes_recovery_budget_after_upgrade(self):
        self.call()
        state = self.state()
        job = state["jobs"][0]
        job.pop("rate_limit_recoveries")
        job["rate_limit_seen"] = True
        job["rate_limit_until"] = time.time() + 60
        job["history"].append({"action": "rate_limit_retry", "attempt_id": "a" * 32})
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")

        engine = Engine(self.run, None, None)
        engine.load()
        migrated = engine.state["jobs"][0]

        self.assertEqual(migrated["rate_limit_recoveries"], 1)
        self.assertFalse(engine.retry_rate_limited_attempt(migrated, "done", receipt_valid=False))
        self.assertEqual(len([entry for entry in migrated["history"]
                             if entry["action"] == "rate_limit_retry"]), 1)

    def test_repeat_and_resume_do_not_relaunch(self):
        self.call()
        self.call()
        self.call("resume")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)
        self.assertEqual(sum(event["action"] == "split" for event in self.events()), 1)

    def test_codex_receives_the_managed_prompt_during_fresh_start(self):
        self.call()
        events = self.events()
        self.assertEqual(sum(event["action"] == "start" for event in events), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in events), 0)
        self.assertTrue((self.root / "prompt-job0.txt").is_file())
        prompt = (self.root / "prompt-job0.txt").read_text()
        self.assertIn('result_schema: "Write result.md and receipt.json', prompt)
        self.assertNotIn("Copy scripts/worker-records.py schema", prompt)
        self.assertLess(next(i for i, event in enumerate(events) if event["action"] == "prompt_verified"),
                        next(i for i, event in enumerate(events) if event["action"] == "observe"))

    def test_worker_brief_carries_mode_identity_and_default_protected_paths(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_mode"] = "inferential"
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "brief-task", "assignment_revision": 3,
        }
        manifest["jobs"][0]["acceptance_tests"] = [str(self.context_test)]
        self.manifest.write_text(json.dumps(manifest))

        code, _ = self.call()

        self.assertEqual(code, 0)
        prompt = (self.root / "prompt-job0.txt").read_text()
        self.assertIn("task_id: brief-task", prompt)
        self.assertIn("assignment_revision: 3", prompt)
        self.assertIn("worker_mode: inferential", prompt)
        self.assertIn('"task_id": "brief-task"', prompt)
        self.assertIn('"assignment_revision": 3', prompt)
        self.assertIn('result_schema: "Copy scripts/worker-records.py schema', prompt)
        self.assertIn(
            'python3 scripts/worker-records.py validate-result "$WORKER_DIR/result.json" '
            '--task-id "$TASK_ID" --revision "$REVISION"',
            prompt,
        )
        self.assertIn("delegation-authorized.toml", prompt)
        self.assertIn("token-allowlist.txt", prompt)
        self.assertIn(str(self.context_test), prompt)
        self.assertIn("retry at most 2 times", prompt)
        self.assertIn("check both the host and jail namespaces", prompt)
        self.assertIn("claims cite their source and label unknowns", prompt)
        self.assertIn("telemetry.json", prompt)

    def test_jail_worker_brief_uses_exported_container_paths_for_required_context(self):
        self.write_jobs(1, ["deep_research"])

        code, result = self.call()

        self.assertEqual(code, 0, result)
        prompt = (self.root / "prompt-job0.txt").read_text()
        self.assertIn("- /work/acceptance_test.md: Jail acceptance test. (test)", prompt)
        self.assertIn("- /work/fixture-input.json: Jail input fixture. (fixture)", prompt)
        self.assertNotIn(str(self.context_test), prompt)
        self.assertNotIn(str(self.context_fixture), prompt)

    def test_worker_result_identity_mismatch_is_rejected_at_finish(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["worker_result"] = {
            "task_id": "expected-task", "assignment_revision": 1,
        }
        self.manifest.write_text(json.dumps(manifest))
        self.configure(worker_results={"job0": {
            "outcome": "ready", "summary": "Wrong identity.", "unresolved": [],
        }})
        self.call()
        output = Path(self.state()["jobs"][0]["host_output"])
        result = json.loads((output / "result.json").read_text())
        result["task_id"] = "wrong-task"
        (output / "result.json").write_text(json.dumps(result))

        code, finish = self.call("finish")

        self.assertEqual(code, 10)
        self.assertEqual(finish["finish_complete"], False)
        self.assertIn("task_id mismatch", finish["jobs"][0]["issue"])

    def test_declared_editable_path_overlapping_default_protection_is_rejected(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["editable_paths"] = ["keys/credentials.toml"]
        self.manifest.write_text(json.dumps(manifest))

        code, result = self.call(real=True, preview=True)

        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("protected", result["message"])

    def test_declared_parent_editable_path_overlapping_default_protection_is_rejected(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["editable_paths"] = ["tools/"]
        self.manifest.write_text(json.dumps(manifest))

        code, result = self.call(real=True, preview=True)

        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("protected", result["message"])

    def test_pi_retry_override_is_private_to_the_run_and_recorded_in_state(self):
        global_agent = self.root / "pi-global"
        global_agent.mkdir()
        global_settings = global_agent / "settings.json"
        original_settings = ('{\n  // preserve unrelated pi configuration\n'
                             '  "defaultModel": "fixture-model",\n'
                             '  "retry": {"enabled": true, "maxRetries": 2, "keep": "existing",},\n}\n')
        global_settings.write_text(original_settings)
        (global_agent / "auth.json").write_text("{}")

        self.write_jobs(1, runtime="pi", provider="codex", model="gpt-6-luna", effort="low")
        manifest = json.loads(self.manifest.read_text())
        manifest["retry_override"] = {"pi": {"max_retries": 10, "max_agent_delay_ms": 120000}}
        self.manifest.write_text(json.dumps(manifest))
        self.configure(jobs={"job0": "rate_limited_start_once"})

        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(global_agent)}):
            code, result = self.call(wait_seconds=1.2)

        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        status_code, status = self.call("status")
        self.assertEqual((status_code, status["batch_state"]), (0, "collected"))
        state = self.state()
        self.assertEqual(state["retry_override"], manifest["retry_override"])
        job = state["jobs"][0]
        retry = next(item for item in job["history"] if item["action"] == "rate_limit_retry")
        self.assertNotEqual(retry["attempt_id"], job["attempt_id"])
        self.assertEqual(job["retry_override"], manifest["retry_override"]["pi"])
        profile = Path(job["retry_profile"]["agent_dir"])
        self.assertIn(job["attempt_id"], str(profile))
        self.assertNotEqual(str(profile), str(self.run / "runtime" / "pi" / "job0" / retry["attempt_id"] / "agent"))
        run_settings = json.loads((profile / "settings.json").read_text())
        self.assertEqual(run_settings, {
            "defaultModel": "fixture-model",
            "retry": {"enabled": True, "maxRetries": 10, "maxAgentDelayMs": 120000, "keep": "existing"},
        })
        self.assertEqual(global_settings.read_text(), original_settings)
        self.assertEqual((profile / "auth.json").resolve(), (global_agent / "auth.json").resolve())
        self.assertTrue(Path(job["retry_profile"]["session_dir"]).is_dir())
        self.assertEqual(digest((profile / "settings.json").read_bytes()),
                         job["retry_profile"]["settings_sha256"])
        actions = [event["action"] for event in self.events()]
        self.assertEqual(actions.count("retry_setup"), 2)
        self.assertEqual(actions.count("start"), 2)
        for attempt in {retry["attempt_id"], job["attempt_id"]}:
            attempt_actions = [event["action"] for event in self.events() if event["attempt_id"] == attempt]
            self.assertLess(attempt_actions.index("retry_setup"), attempt_actions.index("start"))

    def test_unmatched_retry_override_is_rejected_before_any_worker_launch(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["retry_override"] = {"pi": {"max_retries": 10}}
        self.manifest.write_text(json.dumps(manifest))

        code, result = self.call()

        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("no pi workers", result["message"])
        self.assertFalse((self.run / "state.json").exists())
        self.assertFalse((self.root / "events.json").exists())

    def test_codex_dialog_is_a_launch_failure_and_is_never_retried(self):
        self.configure(jobs={"job0": "blocked"})
        code, result = self.call()
        self.assertEqual(code, 6)
        self.assertEqual(result["jobs"][0]["observed"]["state"], "blocked")
        self.assertIn("trust or resume dialog", result["jobs"][0]["issue"])
        self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], "start")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

        self.call("resume")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_failed_codex_start_keeps_redacted_process_and_identity_diagnostics(self):
        self.configure(jobs={"job0": "failed_start_diagnostic"})

        code, result = self.call()

        self.assertEqual(code, 6)
        reported_job = result["jobs"][0]
        diagnostic = reported_job["start_diagnostic"]
        self.assertEqual(diagnostic["command"], "herdr agent start")
        self.assertEqual(diagnostic["exit_code"], 7)
        self.assertIn("registration rejected", diagnostic["stdout"])
        self.assertIn("agent_not_ready", diagnostic["stderr"])
        self.assertNotIn("fixture-start-response-secret", json.dumps(diagnostic))
        self.assertNotIn("fixture credential phrase", json.dumps(diagnostic))
        self.assertNotIn("fixture-start-stderr-secret", json.dumps(diagnostic))
        self.assertIn("herdr agent get exited 1", reported_job["issue"])
        self.assertNotIn("fixture-get-response-secret", reported_job["issue"])
        self.assertNotIn("fixture-get-stderr-secret", reported_job["issue"])

        stored_job = self.state()["jobs"][0]
        self.assertEqual(stored_job["start_diagnostic"], diagnostic)
        self.assertEqual(stored_job["pending_effect"]["action"], "start")
        self.call("resume")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)

    def test_task_content_change_conflicts(self):
        self.call()
        self.task.write_text("Changed request content")
        code, result = self.call()
        self.assertEqual((code, result["error"]), (3, "conflict"))
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)

    def test_changed_policy_conflicts(self):
        self.call()
        policy = json.loads(self.policy.read_text())
        policy["default_concurrency"] = 2
        self.policy.write_text(json.dumps(policy))
        self.assertEqual(self.call()[0], 3)

    def test_resume_reconciles_late_codex_activity_then_settles_without_replaying(self):
        self.configure(jobs={"job0": "ambiguous"})
        code, result = self.call()
        self.assertEqual(code, 6)
        self.assertEqual(result["jobs"][0]["pending_effect"]["action"], "start")

        self.configure(jobs={"job0": "ambiguous"}, observation={
            "state": "working", "identity_verified": True, "prompt_verified": True,
        })
        code, result = self.call("resume")
        self.assertEqual((code, result["batch_state"]), (0, "active"))
        job = result["jobs"][0]
        self.assertEqual(job["phase"], "submitted")
        self.assertIsNone(job["pending_effect"])
        self.assertIsNone(job["issue"])
        self.assertFalse(job["settled"])
        self.assertTrue(job["admission_acquired"])

        self.configure(jobs={"job0": "ambiguous"}, observation={
            "state": "done", "identity_verified": True, "prompt_verified": False,
        })
        code, result = self.call("resume")
        job = result["jobs"][0]
        self.assertTrue(job["settled"])
        self.assertFalse(job["admission_acquired"])
        self.assertIsNone(job["collection"])
        self.assertFalse(result["collection_complete"])
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_resume_reconciles_codex_done_before_activity_was_observed(self):
        self.configure(jobs={"job0": "ambiguous"})
        self.assertEqual(self.call()[0], 6)
        self.configure(jobs={"job0": "ambiguous"}, observation={
            "state": "done", "identity_verified": True, "prompt_verified": False,
        })

        code, result = self.call("resume")

        job = result["jobs"][0]
        self.assertEqual(job["phase"], "submitted")
        self.assertIsNone(job["pending_effect"])
        self.assertIsNone(job["issue"])
        self.assertTrue(job["settled"])
        self.assertFalse(job["admission_acquired"])
        self.assertEqual(result["active_jobs"], 0)
        self.assertIsNone(job["collection"])
        self.assertEqual((code, result["batch_state"]), (10, "partial"))
        self.call("resume")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_unproven_effect_reason_tracks_current_observation(self):
        self.configure(jobs={"job0": "ambiguous"})
        code, result = self.call()
        self.assertEqual(code, 6)
        job = result["jobs"][0]
        self.assertIn("issue_code", job)
        self.assertEqual(job["issue_code"], "effect_delivery_unproven")

        # Checkpoints written before issue_code existed must remain readable.
        state = self.state()
        del state["jobs"][0]["issue_code"]
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")

        for observation, expected_code in (
            ({"state": "blocked", "identity_verified": True}, None),
            ({"state": "working", "identity_verified": False}, None),
            ({"state": "working", "identity_verified": True}, "effect_delivery_unproven"),
            ({"state": "done", "identity_verified": True}, None),
        ):
            with self.subTest(observation=observation):
                self.configure(jobs={"job0": "ambiguous"}, observation=observation)
                _, result = self.call("status")
                self.assertEqual(result["jobs"][0]["issue_code"], expected_code)
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)

    def test_unproven_codex_start_observations_never_replay_or_settle(self):
        self.configure(jobs={"job0": "ambiguous"})
        self.assertEqual(self.call()[0], 6)
        for observation in (
            {"state": "idle", "identity_verified": True},
            {"state": "unknown", "identity_verified": True},
            {"state": "blocked", "identity_verified": True},
            {"state": "working", "identity_verified": True, "prompt_verified": False},
            {"state": "done", "identity_verified": False},
            {"state": "working", "identity_verified": False, "prompt_verified": True},
        ):
            with self.subTest(observation=observation):
                self.configure(jobs={"job0": "ambiguous"}, observation=observation)
                code, result = self.call("resume")
                job = result["jobs"][0]
                self.assertEqual((code, result["batch_state"]), (6, "unresolved_effect"))
                self.assertEqual(job["phase"], "moved")
                self.assertEqual(job["pending_effect"]["action"], "start")
                self.assertFalse(job["settled"])
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_prompt_timeout_reconciles_receipt_without_resubmission(self):
        self.configure(jobs={"job0": "prompt_timeout"})
        code, result = self.call()
        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        self.call("resume")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)
        self.assertTrue(any(event.get("reconciled_by") == "matching receipt" for event in self.state()["jobs"][0]["history"]))

    def test_working_does_not_prove_ambiguous_prompt_delivery(self):
        self.configure(jobs={"job0": "ambiguous"})
        self.assertEqual(self.call()[0], 6)
        self.assertGreaterEqual(sum(event["action"] == "observe" for event in self.events()), 1)
        self.assertEqual(self.call("resume")[0], 6)
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 1)
        self.assertEqual(sum(event["action"] == "prompt" for event in self.events()), 0)

    def test_agent_working_without_prompt_landing_is_not_verified_activity(self):
        self.write_jobs(1, runtime="pi", provider="codex", model="gpt-6-luna", effort="low")
        self.configure(jobs={"job0": "unverified_working"})

        _, result = self.call(wait_seconds=0.3)

        self.assertEqual(result["jobs"][0]["observed"]["state"], "working")
        self.assertFalse(self.state()["jobs"][0]["activity_seen"])
        self.assertGreaterEqual(sum(event["action"] == "observe" for event in self.events()), 2)

    def test_ambiguous_split_is_not_replayed_and_other_job_finishes(self):
        self.write_jobs(2)
        self.configure(jobs={"job0": "split_unknown"})
        code, result = self.run_until(lambda jobs: jobs[1]["collection"] is not None)
        self.assertEqual(code, 6)
        self.assertIsNotNone(result["jobs"][1]["collection"])
        self.call("resume")
        self.assertEqual(sum(event["action"] == "split" and event["job_id"] == "job0" for event in self.events()), 1)

    def test_missing_invalid_stale_or_escaping_receipts_never_collect(self):
        for mode in ("missing", "malformed", "stale", "missing_artifact", "escape", "symlink"):
            with self.subTest(mode=mode):
                self.run = self.root / mode
                self.configure(jobs={"job0": mode})
                _, result = self.call()
                self.assertFalse(result["collection_complete"])
                self.assertIsNone(result["jobs"][0]["collection"])
                self.assertIsNotNone(result["jobs"][0]["collection_error"])

    def test_failed_job_returns_partial_and_independent_jobs_continue(self):
        self.write_jobs(5)
        self.configure(jobs={"job0": "failed"})
        code, result = self.call(wait_seconds=self.SETTLE_LIMIT)
        self.assertEqual((code, result["batch_state"]), (10, "partial"))
        self.assertTrue(result["collection_complete"])
        self.assertEqual(result["jobs"][4]["collection"]["outcome"], "complete")

    def test_four_blocked_workers_hold_slots(self):
        self.write_jobs(5)
        self.configure(jobs={f"job{index}": "blocked" for index in range(4)})
        # Capacity assertions require all four starts to fit in the call budget.
        code, result = self.call(wait_seconds=2)
        self.assertEqual((code, result["batch_state"]), (6, "unresolved_effect"))
        self.assertEqual(result["active_jobs"], 4)
        self.assertEqual(result["provider_active"], {"codex": 4})
        for job in result["jobs"][:4]:
            self.assertEqual(job["observed"]["state"], "blocked")
            self.assertEqual(job["pending_effect"]["action"], "start")
            self.assertFalse(job["settled"])
            self.assertTrue(job["admission_acquired"])
        self.assertEqual(result["jobs"][4]["phase"], "pending")
        self.assertFalse(any(event["job_id"] == "job4" for event in self.events()))

        code, resumed = self.call("resume", wait_seconds=2)
        self.assertEqual((code, resumed["active_jobs"]), (6, 4))
        self.assertEqual(resumed["provider_active"], {"codex": 4})
        self.assertEqual(resumed["jobs"][4]["phase"], "pending")
        self.assertEqual(sum(event["action"] == "start" for event in self.events()), 4)
        self.assertFalse(any(event["action"] == "prompt" or event["job_id"] == "job4"
                             for event in self.events()))

    def test_completed_unpinned_codex_start_frees_capacity_while_blocked_claude_holds_its_slot(self):
        self.write_jobs(4, concurrency=2)
        manifest = json.loads(self.manifest.read_text())
        for job in manifest["jobs"][1:]:
            job["override"] = {"instruction": "Use Claude.", "runtime": "claude-code",
                               "provider": "claude", "model": "claude-sonnet-5-5", "effort": "medium"}
        self.manifest.write_text(json.dumps(manifest))
        policy = json.loads(self.policy.read_text())
        policy["provider_admission"]["provider_caps"].update(codex=1, claude=2)
        self.policy.write_text(json.dumps(policy))
        self.configure(jobs={"job0": "ambiguous", "job1": "blocked", "job2": "working"})

        code, result = self.call(wait_seconds=2)

        self.assertEqual((code, result["active_jobs"]), (6, 2))
        self.assertEqual(result["provider_active"], {"codex": 1, "claude": 1})
        self.assertEqual(result["jobs"][0]["pending_effect"]["action"], "start")
        self.assertEqual(result["jobs"][1]["observed"]["state"], "blocked")
        self.assertEqual([job["phase"] for job in result["jobs"][2:]], ["pending", "pending"])

        self.configure(jobs={"job0": "missing", "job1": "blocked", "job2": "working"})
        _, result = self.call("resume", wait_seconds=2)

        self.assertEqual(result["active_jobs"], 2)
        self.assertEqual(result["provider_active"], {"codex": 0, "claude": 2})
        self.assertTrue(result["jobs"][0]["settled"])
        self.assertIsNone(result["jobs"][0]["collection"])
        self.assertFalse(result["collection_complete"])
        self.assertFalse(result["jobs"][0]["admission_acquired"])
        self.assertEqual(result["jobs"][1]["observed"]["state"], "blocked")
        self.assertTrue(result["jobs"][1]["admission_acquired"])
        self.assertFalse(result["jobs"][1]["settled"])
        self.assertEqual(result["jobs"][2]["phase"], "submitted")
        self.assertEqual(result["jobs"][3]["phase"], "pending")
        events = self.events()
        for job_id in ("job0", "job1", "job2"):
            self.assertEqual(sum(event["action"] == "start" and event["job_id"] == job_id
                                 for event in events), 1)
        self.assertEqual([event["job_id"] for event in events if event["action"] == "prompt"], ["job2"])
        self.assertFalse(any(event["job_id"] == "job3" for event in events))

    def test_finite_jail_exits_release_slots_and_collect(self):
        self.write_jobs(5, ["deep_research"] * 5)
        self.configure(jobs={f"job{index}": "exited_jail" for index in range(5)})
        code, result = self.call(wait_seconds=self.SETTLE_LIMIT)
        self.assertEqual((code, result["batch_state"], result["active_jobs"]), (0, "collected", 0))
        self.assertEqual(result["jobs"][4]["observed"]["state"], "exited")
        self.assertTrue(result["jobs"][4]["settled"])
        self.assertNotIn("prompt_verified", result["jobs"][4]["observed"])

    def test_long_running_jail_waits_for_exit_evidence_until_budget(self):
        self.write_jobs(1, ["deep_research"])
        self.configure(jobs={"job0": "working"})
        started = time.monotonic()

        _, result = self.call(wait_seconds=0.3)

        self.assertGreaterEqual(time.monotonic() - started, 0.25)
        self.assertEqual(result["jobs"][0]["observed"]["state"], "working")
        self.assertFalse(result["jobs"][0]["settled"])
        self.assertTrue(self.state()["jobs"][0]["activity_seen"])
        self.assertEqual(self.state()["jobs"][0]["spec"]["route"]["mode"], "jail")

    def test_malformed_nested_state_has_structured_error(self):
        self.call()
        state = self.state()
        state["jobs"][0]["pending_effect"] = "not an object"
        (self.run / "state.json").write_text(json.dumps(state))
        code, result = self.call("status")
        self.assertEqual((code, result["error"]), (2, "invalid_input"))

    def test_status_never_starts_or_prompts(self):
        self.write_jobs(5)
        self.configure(jobs={f"job{index}": "blocked" for index in range(4)})
        self.call()
        before = len(self.events())
        self.call("status")
        self.assertTrue(all(event["action"] == "observe" for event in self.events()[before:]))

    def test_session_identity_change_blocks_resume(self):
        self.call()
        self.configure(session_id="different-server")
        self.assertEqual(self.call("resume")[0], 3)

    def test_unavailable_preflight_does_not_launch(self):
        self.configure(preflight_error="jail export is unavailable")
        code, result = self.call()
        self.assertEqual((code, result["error"]), (4, "unavailable_capability"))
        self.assertFalse((self.root / "events.json").exists())

    def test_strict_schema_and_duplicate_keys(self):
        manifest = json.loads(self.manifest.read_text())
        cases = [dict(manifest, install=True), dict(manifest, concurrency=True), dict(manifest, jobs=[])]
        non_boolean_intent = copy.deepcopy(manifest)
        non_boolean_intent["jobs"][0]["writes_repository"] = 1
        cases.append(non_boolean_intent)
        malformed_kind = copy.deepcopy(manifest)
        malformed_kind["jobs"][0]["task_kind"] = []
        cases.append(malformed_kind)
        for case in cases:
            self.manifest.write_text(json.dumps(case))
            self.assertEqual(self.call(preview=True)[0], 2)
        self.manifest.write_text('{"schema_version":1,"schema_version":1}')
        self.assertEqual(self.call(preview=True)[0], 2)

    def test_writer_intent_is_required_and_missing_worktree_stops_before_launch(self):
        manifest = json.loads(self.manifest.read_text())
        del manifest["jobs"][0]["writes_repository"]
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call()
        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertFalse((self.root / "events.json").exists())
        self.assertFalse((self.run / "state.json").exists())

        manifest["jobs"][0]["writes_repository"] = True
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call()
        self.assertEqual((code, result["error"]), (2, "invalid_input"))
        self.assertIn("writes_repository=true requires repository_worktree", result["message"])
        self.assertFalse((self.root / "events.json").exists())
        self.assertFalse((self.run / "state.json").exists())

    def test_repository_writer_requires_editable_paths_before_launch(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0].update(
            writes_repository=True,
            repository_worktree={"schema_version": 1, "path": str(self.root),
                                 "lease_id": "lease-test", "lease_holder": "test-request",
                                 "repo_root": str(self.root), "git_common_dir": str(self.root / ".git"),
                                 "base_commit": "a" * 40},
        )
        for editable_paths in ([], None):
            with self.subTest(editable_paths=editable_paths):
                if editable_paths is None:
                    manifest["jobs"][0].pop("editable_paths", None)
                else:
                    manifest["jobs"][0]["editable_paths"] = editable_paths
                self.manifest.write_text(json.dumps(manifest))
                code, result = self.call(preview=True)
                self.assertEqual((code, result["error"]), (2, "invalid_input"))
                self.assertIn("writes_repository=true requires non-empty editable_paths",
                              result["message"])
                self.assertFalse((self.root / "events.json").exists())
                self.assertFalse(self.run.exists())

    def test_ordinary_default_uses_the_menu_default(self):
        manifest = json.loads(self.manifest.read_text())
        del manifest["jobs"][0]["override"]
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call(preview=True)
        self.assertEqual(code, 0)
        self.assertEqual((result["jobs"][0]["model"], result["jobs"][0]["effort"]),
                         ("gpt-6.2-sol", "high"))

    def test_override_instruction_leads_the_worker_prompt(self):
        self.call()
        prompt = (self.root / "prompt-job0.txt").read_text()
        self.assertTrue(prompt.startswith("Current user instruction (highest precedence):\nUse Codex for this fixture."))

    def test_override_cannot_move_a_jail_job_out_of_its_route(self):
        self.write_jobs(1, ["deep_research"])
        manifest = json.loads(self.manifest.read_text())
        manifest["jobs"][0]["override"] = {"runtime": "claude-code", "instruction": "Use Claude Code."}
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call(preview=True)
        self.assertEqual((code, result["error"]), (5, "decision_needed"))
        manifest["jobs"][0]["override"]["runtime"] = "codex"
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call(preview=True)
        self.assertEqual((code, result["error"]), (5, "decision_needed"))

        manifest["jobs"][0]["override"]["runtime"] = "pi"
        self.manifest.write_text(json.dumps(manifest))
        code, result = self.call(preview=True)
        self.assertEqual(code, 0)
        self.assertEqual(result["jobs"][0]["route"], {"mode": "jail", "runtime": "pi"})

    def test_shell_metacharacters_remain_task_data(self):
        self.call()
        self.assertFalse((self.root / "SHOULD_NOT_EXIST").exists())
        self.assertIn("$(touch SHOULD_NOT_EXIST)", (self.root / "prompt-job0.txt").read_text())

    def test_atomic_collection_snapshot_is_retained(self):
        _, result = self.call()
        artifact = Path(result["jobs"][0]["collection"]["artifacts"][0]["path"])
        original = artifact.read_bytes()
        source = Path(self.state()["jobs"][0]["host_output"]) / "result.md"
        source.write_text("new output")
        self.call("status")
        self.assertEqual(artifact.read_bytes(), original)

    def test_missing_or_corrupted_snapshot_is_restored_from_verified_source(self):
        _, result = self.call()
        artifact = Path(result["jobs"][0]["collection"]["artifacts"][0]["path"])
        receipt = Path(result["jobs"][0]["collection"]["receipt_path"])
        original = artifact.read_bytes()
        artifact.unlink()
        receipt.unlink()
        self.assertEqual(self.call("status")[1]["batch_state"], "collected")
        self.assertEqual(artifact.read_bytes(), original)
        self.assertTrue(receipt.is_file())
        artifact.write_text("corrupted")
        self.call("status")
        self.assertEqual(artifact.read_bytes(), original)

    def test_oversized_receipt_keeps_collection_incomplete(self):
        self.call()
        output = Path(self.state()["jobs"][0]["host_output"])
        receipt = json.loads((output / "receipt.json").read_text())
        receipt["unresolved"] = ["x" * 262144]
        (output / "receipt.json").write_text(json.dumps(receipt))
        _, result = self.call("status")
        self.assertFalse(result["collection_complete"])
        self.assertIsNotNone(result["jobs"][0]["collection_error"])

    def test_crash_after_each_effect_never_replays_uncertain_effect(self):
        for action in ("split", "move", "start", "jail"):
            with self.subTest(action=action):
                self.run = self.root / f"crash-{action}"
                (self.root / "crashed").unlink(missing_ok=True)
                (self.root / "events.json").unlink(missing_ok=True)
                self.write_jobs(1, ["deep_research"] if action == "jail" else None)
                self.configure(crash_after=action)
                env = os.environ.copy()
                env["PII_JAIL_S0_TEST_ROOT"] = str(self.jail_root)
                first = subprocess.run(self.argv(), capture_output=True, timeout=10, env=env)
                self.assertEqual(first.returncode, 91)
                self.assertEqual(self.state()["jobs"][0]["pending_effect"]["action"], action)
                self.call("resume")
                self.assertEqual(sum(event["action"] == action for event in self.events()), 1)

    def test_concurrent_calls_cannot_both_launch(self):
        self.configure(jobs={"job0": "slow"})
        first = subprocess.Popen(self.argv(wait_seconds=2), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: first.kill() if first.poll() is None else None)
        for _ in range(100):
            if (self.root / "events.json").exists():
                break
            time.sleep(0.01)
        waiting_code, waiting_result = self.call(wait_seconds=3)
        stdout, stderr = first.communicate(timeout=10)
        self.assertEqual(stderr, b"")
        self.assertEqual(json.loads(stdout)["batch_state"], "collected")
        self.assertEqual(waiting_code, 0, waiting_result)
        self.assertEqual(waiting_result["batch_state"], "collected")
        self.assertEqual(sum(event["action"] == "split" for event in self.events()), 1)


if __name__ == "__main__":
    unittest.main()
