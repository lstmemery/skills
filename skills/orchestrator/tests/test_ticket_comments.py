from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from fake_host import FakeHost
from herdr_jobs.cli import main
from herdr_jobs.engine import Engine
from herdr_jobs.records import digest, encoded, run_lock, save
from herdr_jobs.ticket_comments import (
    CommentRejected, TrackerScopeMismatch, TrackerUnavailable, VikunjaTracker, has_marker,
)
from herdr_jobs.transport import Deadline
from support import isolate_admission_state


class FakeTracker:
    destination = "test-table"

    def __init__(self):
        self.comments = {}
        self.puts = []
        self.lookups = []
        self.response = "ok"
        self.readable = True

    def find_comments(self, ticket_id, marker):
        self.lookups.append(ticket_id)
        if not self.readable:
            raise TrackerUnavailable
        return [comment_id for comment_id, body in self.comments.get(ticket_id, [])
                if has_marker(body, marker)]

    def add_comment(self, ticket_id, body, marker):
        self.puts.append((ticket_id, body))
        if self.response == "rejected":
            raise CommentRejected
        if self.response == "lost_without_create":
            raise TrackerUnavailable
        rows = self.comments.setdefault(ticket_id, [])
        comment_id = len(rows) + 1
        rows.append((comment_id, body))
        if self.response == "lost_after_create":
            raise TrackerUnavailable
        return comment_id


class TicketCommentTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = self.root / "run"
        self.output = self.root / "output"
        self.output.mkdir()
        isolate_admission_state(self, self.root / "admission")
        self.tracker = FakeTracker()
        self.job = {"spec": {"job_id": "fixture-job", "ticket_id": 41,
                             "worker_result": {"task_id": "fixture-result", "assignment_revision": 2},
                             "writes_repository": True},
                    "attempt_id": "1" * 32, "host_output": str(self.output), "collection": None}
        self.result = {"task_id": "fixture-result", "assignment_revision": 2, "outcome": "partial",
                       "summary": "Artifact prose stays local.",
                       "artifacts": [{"path": "test.log", "kind": "log"}],
                       "checks": [
                           {"name": "unit <tests>", "status": "passed", "evidence": "RAW-EVIDENCE"},
                           {"name": "system tests", "status": "failed", "evidence": "RAW-EVIDENCE"},
                           {"name": "release checks", "status": "not_run", "evidence": "RAW-EVIDENCE"}],
                       "unresolved": ["fix remaining check", "request next fixture"],
                       "next_action": "Review the collected result.",
                       "candidate": {"repo": "example/repo", "branch": "topic-a",
                                     "base": "a" * 40, "head": "b" * 40}}
        self.receipt = {"schema_version": 1, "request_id": "fixture-request",
                        "job_id": "fixture-job", "attempt_id": self.job["attempt_id"],
                        "outcome": "partial", "artifacts": ["result.json", "test.log"],
                        "unresolved": ["fix remaining check", "finish rollout notes"]}

    def write_worker(self):
        (self.output / "test.log").write_text("RAW-LOG-CONTENTS")
        save(self.output / "result.json", self.result)
        save(self.output / "receipt.json", self.receipt)

    def engine(self, tracker):
        engine = Engine(self.run, None, Deadline(5), ticket_tracker=tracker)
        engine.state = {"request": {"request_id": "fixture-request"}}
        return engine

    def collect(self, tracker=None):
        self.write_worker()
        engine = self.engine(self.tracker if tracker is None else tracker)
        engine.collect(self.job)
        return self.status(engine)

    def status(self, engine):
        return engine.ticket_comments.status("fixture-request", self.job)

    def test_verified_partial_report_is_redacted_and_posted_only_once_across_revisions(self):
        self.result["checks"].append({"name": "Bearer synthetic-sensitive-token", "status": "failed",
                                      "evidence": "RAW-EVIDENCE"})
        self.result["unresolved"] += ["token=synthetic-redact-me", "<img src=x>",
                                      "-----BEGIN PRIVATE KEY-----\nSYNTHETIC-KEY\n-----END PRIVATE KEY-----",
                                      "Cookie: session=synthetic-cookie"]
        self.result["candidate"]["repo"] = "https://user:synthetic-credential@example.invalid/repo"
        status = self.collect()
        self.assertEqual(status["status"], "posted")
        self.assertEqual(status["comment_id"], 1)
        self.assertEqual(status["receipt_revision"], self.job["collection"]["revision"])
        ticket, body = self.tracker.puts[0]
        self.assertEqual(ticket, 41)
        for expected in ("Worker outcome: partial", "Coordinator acceptance is pending",
                         "topic-a", "a" * 40, "b" * 40, "unit &lt;tests&gt;: passed",
                         "system tests: failed", "release checks: not_run", "request next fixture",
                         "finish rollout notes", "&lt;img src=x&gt;", "[redacted]"):
            self.assertIn(expected, body)
        self.assertEqual(body.count("fix remaining check"), 1)
        for excluded in ("synthetic-sensitive-token", "synthetic-redact-me", "synthetic-credential",
                         "SYNTHETIC-KEY", "synthetic-cookie", "RAW-EVIDENCE", "RAW-LOG-CONTENTS",
                         "Artifact prose"):
            self.assertNotIn(excluded, body)

        self.result["unresolved"].append("A new revision of the same attempt")
        self.assertEqual(self.collect(), status)
        self.assertNotEqual(status["receipt_revision"], self.job["collection"]["revision"])
        self.assertEqual(len(self.tracker.puts), 1)
        self.assertEqual(self.tracker.lookups, [41])

    def test_invalid_receipt_and_invalid_structured_result_keep_tracker_idle(self):
        self.receipt["attempt_id"] = "2" * 32
        self.assertEqual(self.collect()["status"], "awaiting_receipt")
        self.assertIn("different request/job/attempt", self.job["collection_error"])
        self.receipt["attempt_id"] = self.job["attempt_id"]
        self.result["artifacts"][0]["path"] = "not-collected.log"
        self.assertEqual(self.collect()["status"], "report_unverified")
        self.assertIsNone(self.job["collection_error"])
        self.result["artifacts"][0]["path"] = "test.log"
        self.result["assignment_revision"] = 1
        self.assertEqual(self.collect()["status"], "report_unverified")
        self.assertEqual(self.tracker.lookups, [])
        self.result["assignment_revision"] = 2
        self.assertEqual(self.collect()["status"], "posted")

    def test_lost_response_reconciles_from_journal_with_mutable_worker_output_gone(self):
        self.tracker.response = "lost_after_create"
        self.assertEqual(self.collect()["status"], "uncertain")
        (self.output / "receipt.json").unlink()
        (self.output / "result.json").unlink()
        self.tracker.readable = False
        engine = self.engine(self.tracker)
        engine.ticket_comments.deliver("fixture-request", self.job)
        self.assertEqual(self.status(engine)["status"], "uncertain")
        self.tracker.readable = True
        engine = self.engine(self.tracker)
        engine.ticket_comments.deliver("fixture-request", self.job)
        self.assertEqual(self.status(engine)["status"], "posted")
        self.assertEqual(len(self.tracker.puts), 1)

    def test_unknown_delivery_without_marker_remains_uncertain_and_never_reposts(self):
        self.tracker.response = "lost_without_create"
        self.assertEqual(self.collect()["status"], "uncertain")
        self.tracker.response = "ok"
        status = self.collect()
        self.assertEqual(status["status"], "uncertain")
        self.assertIn("marker is absent", status["issue"])
        self.assertEqual(len(self.tracker.puts), 1)

    def test_conflicting_tracker_comments_are_exposed_as_uncertain(self):
        marker = "Orchestrator receipt " + digest(encoded(
            ["fixture-request", "fixture-job", self.job["attempt_id"], 41]))
        self.tracker.comments[41] = [(1, f"<p>{marker}</p>"), (2, f"<p>{marker}</p>")]
        status = self.collect()
        self.assertEqual(status["status"], "uncertain")
        self.assertIn("conflicting", status["issue"])
        self.assertEqual(self.tracker.puts, [])

    def test_definite_rejection_retries_on_same_attempt_and_new_attempt_has_own_marker(self):
        self.tracker.response = "rejected"
        self.assertEqual(self.collect()["status"], "pending")
        self.tracker.response = "ok"
        posted = self.collect()
        self.assertEqual(posted["status"], "posted")
        old_job = deepcopy(self.job)
        self.receipt["attempt_id"] = self.job["attempt_id"] = "2" * 32
        self.assertEqual(self.collect()["comment_id"], 2)
        self.assertEqual(self.tracker.puts[0], self.tracker.puts[1])
        self.assertNotEqual(self.tracker.puts[1], self.tracker.puts[2])
        self.assertEqual(
            self.engine(self.tracker).ticket_comments.status("fixture-request", old_job), posted)

    def test_unavailable_tracker_does_not_block_collection_and_retries_when_available(self):
        self.write_worker()
        engine = self.engine(None)
        engine.collect(self.job)
        self.assertIsNone(self.job["collection_error"])
        self.assertEqual(self.status(engine)["status"], "pending")
        self.assertFalse(self.tracker.puts)
        self.assertEqual(self.collect()["status"], "posted")

    def test_changed_tracker_does_not_retry_a_pinned_destination(self):
        self.tracker.response = "rejected"
        self.assertEqual(self.collect()["status"], "pending")
        different_instance = FakeTracker()
        different_instance.destination = "other-test-table"
        status = self.collect(tracker=different_instance)
        self.assertEqual(status["status"], "pending")
        self.assertIn("differs", status["issue"])
        self.assertEqual(different_instance.lookups, [])
        self.assertEqual(different_instance.puts, [])

    def test_concurrent_collectors_post_once(self):
        self.write_worker()
        entered_send = Event()
        release_send = Event()
        second_waiting = Event()
        existing_add_comment = self.tracker.add_comment

        def hold_send(ticket, body, marker):
            entered_send.set()
            self.assertTrue(release_send.wait(timeout=5))
            return existing_add_comment(ticket, body, marker)

        self.tracker.add_comment = hold_send
        first_job, second_job = deepcopy(self.job), deepcopy(self.job)
        first, second = self.engine(self.tracker), self.engine(self.tracker)

        def observe_lock(directory, deadline):
            if entered_send.is_set():
                second_waiting.set()
            return run_lock(directory, deadline)

        with patch("herdr_jobs.ticket_comments.run_lock", side_effect=observe_lock):
            with ThreadPoolExecutor(max_workers=2) as pool:
                one = pool.submit(first.collect, first_job)
                try:
                    self.assertTrue(entered_send.wait(timeout=5))
                    two = pool.submit(second.collect, second_job)
                    self.assertTrue(second_waiting.wait(timeout=5))
                finally:
                    release_send.set()
                one.result(timeout=5)
                two.result(timeout=5)
        self.assertEqual(len(self.tracker.puts), 1)
        self.assertEqual(self.tracker.lookups, [41])
        self.assertEqual(self.status(second)["status"], "posted")

    def test_unticketed_job_never_creates_a_journal_or_calls_tracker(self):
        del self.job["spec"]["ticket_id"]
        self.write_worker()
        engine = self.engine(self.tracker)
        engine.collect(self.job)
        self.assertIsNone(self.job["collection_error"])
        self.assertEqual(self.tracker.lookups, [])
        self.assertEqual(self.tracker.puts, [])
        self.assertFalse((self.run / "ticket-comments").exists())

    def test_legacy_receipt_reports_outstanding_work_only(self):
        del self.job["spec"]["worker_result"]
        self.receipt["artifacts"] = ["test.log"]
        self.assertEqual(self.collect()["status"], "posted")
        body = self.tracker.puts[0][1]
        self.assertIn("Candidate: unavailable", body)
        self.assertIn("Checks: unavailable", body)
        self.assertIn("fix remaining check", body)
        self.assertNotIn("RAW-LOG-CONTENTS", body)

    def test_public_command_dispatches_through_injected_tracker_and_preview_is_offline(self):
        task, manifest, binding = (self.root / name for name in ("task.md", "manifest.json", "binding.json"))
        task.write_text("Check the fixture.\n")
        policy = PACKAGE / "launch-policy.json"
        job = {"job_id": "fixture-job", "ticket_id": 41, "name": "Fixture", "task_kind": "ordinary",
               "task_file": str(task), "cwd": str(self.root),
               "output_expectation": "A fixture report.", "writes_repository": False,
               "override": {"runtime": "codex", "instruction": "Use Codex for the fixture."},
               "worker_result": self.job["spec"]["worker_result"]}
        save(binding, {"request_id": "fixture-request",
                       "worker_results": {"fixture-job": {"outcome": "partial", "unresolved": ["review fixture"]}}})
        tracker_factory = Mock(return_value=self.tracker)
        args = ["--run-dir", str(self.run), "--host-contract", str(binding), "--wait-seconds", "3"]
        inputs = ["--manifest", str(manifest), "--policy", str(policy)]

        def invoke(argv):
            stdout = StringIO()
            with redirect_stdout(stdout):
                status = main(argv, transport_factory=FakeHost, ticket_tracker_factory=tracker_factory)
            return status, json.loads(stdout.getvalue())

        job["ticket_id"] = True
        save(manifest, {"schema_version": 1, "request_id": "fixture-request", "jobs": [job]})
        self.assertEqual(invoke(["run", *args, *inputs, "--preview"])[0], 2)
        job["ticket_id"] = 41
        save(manifest, {"schema_version": 1, "request_id": "fixture-request", "jobs": [job]})
        self.assertEqual(invoke(["run", *args, *inputs, "--preview"])[0], 0)
        tracker_factory.assert_not_called()
        status, response = invoke(["run", *args, *inputs])
        self.assertEqual(status, 10)
        self.assertTrue(response["collection_complete"])
        self.assertEqual(response["jobs"][0]["ticket_comment"]["status"], "posted")
        self.assertIn("review fixture", self.tracker.puts[0][1])
        self.assertEqual(invoke(["status", *args, "--wait-seconds", "0"])[1]["jobs"][0]["ticket_comment"]["status"],
                         "posted")
        self.assertEqual(len(self.tracker.puts), 1)
        tracker_factory.assert_called_once()


class VikunjaTrackerTest(unittest.TestCase):
    def test_tracker_loads_only_an_explicit_private_credential_file(self):
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / "tracker.env"
            env_file.write_text("VIKUNJA_TOKEN='fixture-token' # scoped token\n")
            env_file.chmod(0o600)
            env = {"VIKUNJA_URL": "https://tracker.example", "VIKUNJA_TOKEN": "unused-token"}
            deadline = Deadline(5)
            self.assertIsNone(VikunjaTracker.from_environment(env, deadline))
            env["ORCHESTRATOR_VIKUNJA_ENV_FILE"] = str(env_file)
            self.assertIsNone(VikunjaTracker.from_environment(env, deadline))
            env["VIKUNJA_PROJECT_ID"] = "3"
            tracker = VikunjaTracker.from_environment(env, deadline)
            self.assertEqual(tracker.api_url, "https://tracker.example/api/v1")
            self.assertEqual(tracker.project_id, 3)
            self.assertEqual(tracker.token, "fixture-token")
            self.assertEqual(env["VIKUNJA_TOKEN"], "unused-token")
            env_file.chmod(0o644)
            self.assertIsNone(VikunjaTracker.from_environment(env, deadline))

    def test_tracker_reads_a_vault_key_and_refuses_a_failed_read(self):
        env = {"VIKUNJA_URL": "https://tracker.example", "VIKUNJA_PROJECT_ID": "3",
               "ORCHESTRATOR_VIKUNJA_VAULT_KEY": "some-key"}
        with TemporaryDirectory() as directory:
            helper = Path(directory) / "vault-run"
            for body, expected in (("echo fixture-token", "fixture-token"), ("exit 1", None), ("echo two words", None)):
                helper.write_text(f"#!/bin/sh\n{body}\n")
                helper.chmod(0o700)
                with self.subTest(body=body), patch.dict(os.environ, {"PATH": directory}):
                    tracker = VikunjaTracker.from_environment(env, Deadline(5))
                    self.assertEqual(tracker and tracker.token, expected)

    def test_reads_comment_pages_to_empty_nil_page(self):
        tracker = VikunjaTracker("https://tracker.example/api/v1", 3, "fixture-token", Deadline(5))
        marker = "test marker"
        tracker.request = Mock(side_effect=[
            {"id": 41, "project_id": 3},
            [{"id": 1, "comment": "<p>Earlier comment</p>"}],
            [{"id": 2, "comment": f"<p>{marker}</p>\n<p>Report</p>"}],
            None,
        ])
        self.assertEqual(tracker.find_comments(41, marker), [2])
        self.assertEqual([call.args for call in tracker.request.call_args_list],
                         [("GET", "/tasks/41"), *[
                             ("GET", f"/tasks/41/comments?page={page}") for page in range(1, 4)]])

    def test_wrong_project_does_not_read_or_create_comments(self):
        tracker = VikunjaTracker("https://tracker.example/api/v1", 3, "fixture-token", Deadline(5))
        tracker.request = Mock(return_value={"id": 41, "project_id": 9})
        with self.assertRaises(TrackerScopeMismatch):
            tracker.find_comments(41, "test marker")
        tracker.request.assert_called_once_with("GET", "/tasks/41")

    def test_put_requires_comment_id_and_marker_and_distinguishes_definite_rejection(self):
        tracker = VikunjaTracker("https://tracker.example/api/v1", 3, "fixture-token", Deadline(5))
        tracker.opener = MagicMock()
        response = tracker.opener.open.return_value.__enter__.return_value
        body = "<p>test marker</p>"
        response.read.return_value = encoded({"id": 9, "comment": body})
        self.assertEqual(tracker.add_comment(41, body, "test marker"), 9)
        request = tracker.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.full_url, "https://tracker.example/api/v1/tasks/41/comments")
        self.assertEqual(json.loads(request.data), {"comment": body})

        response.read.return_value = encoded({"id": 9, "comment": "<p>Some other comment</p>"})
        with self.assertRaises(TrackerUnavailable):
            tracker.add_comment(41, body, "test marker")

        for status, exception in ((429, CommentRejected), (502, TrackerUnavailable)):
            with self.subTest(status=status):
                tracker.opener.open.side_effect = HTTPError(request.full_url, status, "", {}, None)
                with self.assertRaises(exception) as caught:
                    tracker.add_comment(41, body, "test marker")
                self.assertIs(type(caught.exception), exception)
