"""Offline transport: no subprocess, socket, provider, or Herdr access."""

import os
from pathlib import Path
import shutil
import tarfile
import time

from herdr_jobs.admission import rate_limit_from_output
from herdr_jobs.records import JobError, load_json, save
from herdr_jobs.transport import (AgentNotFound, BudgetExpired, EffectUnknown, RateLimited,
                                  cli_diagnostic, cli_diagnostic_message)


class FakeHost:
    def __init__(self, fixture_path, deadline):
        self.path = Path(fixture_path)
        self.deadline = deadline
        self.fixture = load_json(self.path)
        self.events_path = self.path.with_name("events.json")
        self.events = load_json(self.events_path) if self.events_path.exists() else []
        self.rate_limited_jobs = set()
        self.rate_limited_attempts = set()

    def event(self, action, job):
        self.events.append({"action": action, "job_id": job["spec"]["job_id"],
                            "pane_id": job["pane_id"], "attempt_id": job["attempt_id"],
                            "at": time.time()})
        save(self.events_path, self.events)

    def preflight(self, request, existing=None, status_only=False):
        if self.fixture.get("preflight_error"):
            raise JobError("unavailable_capability", self.fixture["preflight_error"])
        models = ({job["spec"]["job_id"]: job["resolved_model"] for job in existing["jobs"]
                   if job["resolved_model"] is not None} if existing else {})
        models.update({job["job_id"]: self.fixture.get("model_ids", {}).get(job["model"], job["model"])
                       for job in request["jobs"] if job["model"]})
        return {"session_id": self.fixture.get("session_id", "fixture-session"),
                "models": models,
                "binding": {"jail_export": {"host_root": str(self.path.parent / "export"), "worker_root": "/worker-workspace"}}}

    def receipt(self, job, mode):
        output = Path(job["host_output"])
        output.mkdir(parents=True, exist_ok=True)
        worker = job["spec"].get("worker_result")
        if worker:
            worker_fixture = self.fixture.get("worker_results", {}).get(job["spec"]["job_id"], {})
            worker_outcome = worker_fixture.get("outcome", "ready")
            (output / "worker-report.md").write_text("Independent fixture result.\n")
            result = {"task_id": worker["task_id"],
                      "assignment_revision": worker["assignment_revision"],
                      "outcome": worker_outcome,
                      "summary": worker_fixture.get("summary", "Fixture worker completed."),
                      "artifacts": [{"path": "worker-report.md", "kind": "report"}],
                      "checks": [{"name": "fixture", "status": "passed", "evidence": "fixture"}],
                      "unresolved": worker_fixture.get("unresolved", []),
                      "next_action": "Review the fixture result."}
            if job["spec"]["writes_repository"]:
                result["candidate"] = worker_fixture.get("candidate", {
                    "repo": "fixture/repo", "branch": "fixture-branch",
                    "base": "a" * 40, "head": "b" * 40})
            save(output / "result.json", result)
            artifact_paths = ["result.json", "worker-report.md"]
        else:
            (output / "result.md").write_text("Independent fixture result.\n")
            artifact_paths = ["result.md"]
        review_fixture = self.fixture.get("review_outputs", {}).get(job["spec"]["job_id"])
        if review_fixture:
            source = Path(review_fixture)
            review = output / source.name
            shutil.copytree(source, review, dirs_exist_ok=True)
            with tarfile.open(review / "capture.tar", "w") as archive:
                archive.add(review / "capture", arcname=f"{review.name}/capture")
            review_paths = [str((review / name).relative_to(output)) for name in
                            ("review.md", "review-evidence.json", "done.json", "capture.tar")]
            artifact_paths.extend(review_paths)
            if worker:
                result["artifacts"].extend({"path": path, "kind": "review"} for path in review_paths)
                save(output / "result.json", result)
        if self.fixture.get("done_marker"):
            (output / "DONE").write_text("ready\n")
            artifact_paths.append("DONE")
        receipt = {"schema_version": 1, "request_id": self.fixture["request_id"],
                   "job_id": job["spec"]["job_id"], "attempt_id": job["attempt_id"],
                   "outcome": "complete", "artifacts": artifact_paths, "unresolved": []}
        if worker:
            receipt["outcome"] = {"ready": "complete", "partial": "partial",
                                  "blocked": "blocked", "failed": "failed"}[worker_outcome]
            receipt["unresolved"] = worker_fixture.get("unresolved", [])
        if not worker and self.fixture.get("legacy_receipt_fixture"):
            receipt = load_json(self.fixture["legacy_receipt_fixture"])
            receipt.update({"request_id": self.fixture["request_id"],
                            "job_id": job["spec"]["job_id"], "attempt_id": job["attempt_id"]})
        if mode == "stale":
            receipt["attempt_id"] = "another-attempt"
        elif mode == "missing_artifact":
            receipt["artifacts"] = ["missing.md"]
        elif mode == "escape":
            receipt["artifacts"] = ["../result.md"]
        elif mode == "symlink":
            link = output / "link.md"
            if not link.exists():
                link.symlink_to(output / "result.md")
            receipt["artifacts"] = ["link.md"]
        elif mode == "failed":
            receipt["outcome"] = "failed"
            receipt["unresolved"] = ["Synthetic failure"]
        if mode == "malformed":
            (output / "receipt.json").write_text("not JSON")
        elif mode not in ("missing", "working", "blocked", "ambiguous", "unverified_working"):
            save(output / "receipt.json", receipt)

    def validate_independent(self, job):
        code = self.fixture.get("independent_validator_exit_code", 0)
        self.events.append({"action": "independent_validator", "job_id": job["spec"]["job_id"],
                            "exit_code": code, "at": time.time()})
        save(self.events_path, self.events)
        if self.fixture.get("independent_validator_timeout"):
            raise BudgetExpired()
        return {"exit_code": code, "evidence": f"fixture validator exit={code}"}

    def effect(self, action, job, prompt):
        self.event(action, job)
        mode = self.fixture.get("jobs", {}).get(job["spec"]["job_id"], "normal")
        codex_start = (action == "start" and job["spec"]["route"]["mode"] == "agent"
                       and job["spec"]["route"]["runtime"] == "codex")
        failed_codex_start = codex_start and mode == "failed_start_diagnostic"
        if action == "start" and mode == "rate_limited_start_once" and job["spec"]["job_id"] not in self.rate_limited_jobs:
            self.rate_limited_jobs.add(job["spec"]["job_id"])
            self.rate_limited_attempts.add(job["attempt_id"])
            output = Path(job["host_output"])
            output.mkdir(parents=True, exist_ok=True)
            (output / "rate-limit-evidence.md").write_text("Provider rejected this attempt with HTTP 429.\n")
            raise RateLimited({"retry_after_seconds": 0.2, "source": "retry-after"})
        if action in ("prompt", "jail") and mode == "rate_limited_always":
            self.rate_limited_attempts.add(job["attempt_id"])
            output = Path(job["host_output"])
            output.mkdir(parents=True, exist_ok=True)
            (output / "rate-limit-evidence.md").write_text("Provider rejected this attempt with HTTP 429.\n")
        pi_retry_start = (action == "start" and job["spec"]["route"]["runtime"] == "pi"
                          and job.get("retry_profile") is not None)
        if (action in ("prompt", "jail")
                or (codex_start and mode not in ("failed_start_diagnostic", "blocked", "untrusted_cwd"))
                or pi_retry_start):
            (self.path.parent / f"prompt-{job['spec']['job_id']}.txt").write_text(prompt)
            rate_limited_first_attempt = (mode == "rate_limited_always" or
                                          (mode in ("rate_limited_once", "rate_limited_without_metadata_once")
                                           and job["spec"]["job_id"] not in self.rate_limited_jobs))
            if rate_limited_first_attempt:
                self.rate_limited_jobs.add(job["spec"]["job_id"])
                self.rate_limited_attempts.add(job["attempt_id"])
                output = Path(job["host_output"])
                output.mkdir(parents=True, exist_ok=True)
                (output / "rate-limit-evidence.md").write_text("Provider rejected this attempt with HTTP 429.\n")
            else:
                self.receipt(job, mode)
        crash = self.fixture.get("crash_after")
        if crash == action and not (self.path.parent / "crashed").exists():
            (self.path.parent / "crashed").write_text(action)
            os._exit(91)
        if mode == "slow" and action == "split":
            time.sleep(0.5)
        if mode == "split_unknown" and action == "split":
            raise EffectUnknown("split response lost")
        if failed_codex_start:
            diagnostic = cli_diagnostic(
                ["herdr", "agent", "start", job["agent_name"]], 7,
                b'{"error":{"message":"registration rejected","api_key":"fixture-start-response-secret",'
                b'"client_secret":"fixture credential phrase"}',
                b"agent_not_ready: token=fixture-start-stderr-secret")
            raise EffectUnknown("Codex startup could not be verified; inspect the owned pane before retrying",
                                start_diagnostic=diagnostic)
        if mode == "blocked" and codex_start:
            return {"launch_blocked": True, "issue": "Codex is showing a trust or resume dialog"}
        if mode == "untrusted_cwd" and codex_start:
            return {"launch_blocked": True,
                    "issue": "Codex startup failed because the managed worker cwd is untrusted (trust dialog); verify config.toml",
                    "observation": {"state": "blocked", "identity_verified": False}}
        if mode in ("prompt_timeout", "ambiguous") and (action in ("prompt", "jail") or codex_start):
            raise EffectUnknown("prompt response lost")
        if action == "split":
            return {"pane_id": f"old:{job['spec']['job_id']}"}
        if action == "move":
            return {"pane_id": f"moved:{job['spec']['job_id']}",
                    "workspace_id": f"workspace:{job['spec']['job_id']}"}
        if codex_start:
            self.event("prompt_verified", job)
            return {"prompt_submitted": True}
        return {}

    def observe(self, job):
        observation = self.observe_worker(job)
        # The pane shows this text once the attempt's prompt was sent.
        if "pane_output" in self.fixture and any(
                item["action"] == "prompt" and item["attempt_id"] == job["attempt_id"] for item in self.events):
            signal = rate_limit_from_output(self.fixture["pane_output"],
                                            runtime=job["spec"]["route"]["runtime"])
            if signal is not None:
                observation = {**observation, "rate_limit": signal}
        return observation

    def observe_worker(self, job):
        self.event("observe", job)
        if self.fixture.get("agent_not_found"):
            raise AgentNotFound("unavailable_capability", "herdr agent get exited 1")
        if self.fixture.get("observation_error"):
            raise JobError("unavailable_capability", self.fixture["observation_error"])
        if "observation" in self.fixture:
            observation = self.fixture["observation"]
            if (self.fixture.get("focused") is False and isinstance(observation, dict)
                    and observation.get("state") == "working"):
                observation = {**observation, "prompt_verified": False}
            return observation
        mode = self.fixture.get("jobs", {}).get(job["spec"]["job_id"], "normal")
        if mode == "failed_start_diagnostic" and job.get("pending_effect", {}).get("action") == "start":
            diagnostic = cli_diagnostic(
                ["herdr", "agent", "get", job["pane_id"]], 1,
                b'{"error":{"message":"agent not found","token":"fixture-get-response-secret"}}',
                b"agent lookup failed: Authorization: Bearer fixture-get-stderr-secret")
            raise JobError("unavailable_capability", cli_diagnostic_message(diagnostic))
        if mode == "rate_limited_start_once" and job["attempt_id"] in self.rate_limited_attempts:
            raise JobError("unavailable_capability", "worker was not registered after provider rejection")
        if mode in ("rate_limited_once", "rate_limited_without_metadata_once", "rate_limited_always") and job["attempt_id"] in self.rate_limited_attempts:
            delay = None if mode == "rate_limited_without_metadata_once" else 0.2
            source = None if delay is None else "retry-after"
            return {"state": "done", "identity_verified": True,
                    "rate_limit": {"retry_after_seconds": delay, "source": source}}
        if mode == "exited_jail":
            return {"state": "exited", "identity_verified": True, "exit_code": 0}
        prompt_seen = any(item["job_id"] == job["spec"]["job_id"]
                          and item["attempt_id"] == job["attempt_id"]
                          and item["action"] in ("prompt", "prompt_verified", "jail")
                          for item in self.events)
        before_prompt = job["phase"] == "ready" and not prompt_seen
        lifecycle = ("blocked" if mode in ("blocked", "untrusted_cwd") else "idle" if before_prompt else
                     "working" if mode in ("working", "ambiguous", "unverified_working") else "done")
        observation = {"state": lifecycle, "identity_verified": True}
        if job["spec"]["route"]["mode"] == "agent":
            observation["prompt_verified"] = lifecycle == "working" and mode not in ("ambiguous", "unverified_working")
            if lifecycle == "blocked":
                observation["launch_issue"] = ("Codex is showing a trust or resume dialog"
                                                if job["spec"]["route"]["runtime"] == "codex"
                                                else "worker startup is waiting on a trust dialog")
        return observation

    def close_workspace(self, job):
        self.event("workspace_close", job)
        if self.fixture.get("close_workspace_error"):
            raise JobError("unavailable_capability", self.fixture["close_workspace_error"])
        closed_path = self.path.with_name("closed-workspaces.json")
        closed = load_json(closed_path) if closed_path.exists() else []
        workspace_id = job.get("workspace_id")
        if workspace_id not in closed:
            closed.append(workspace_id)
            save(closed_path, closed)
        if self.fixture.get("crash_after") == "workspace_close":
            crash_path = self.path.with_name("crashed")
            if not crash_path.exists():
                save(crash_path, {"action": "workspace_close"})
                os._exit(91)
        return {"closed": True, "workspace_id": job.get("workspace_id")}

    def workspace_is_open(self, job):
        if self.fixture.get("workspace_list_error"):
            raise JobError("unavailable_capability", self.fixture["workspace_list_error"])
        closed_path = self.path.with_name("closed-workspaces.json")
        closed = load_json(closed_path) if closed_path.exists() else []
        return job.get("workspace_id") not in closed
