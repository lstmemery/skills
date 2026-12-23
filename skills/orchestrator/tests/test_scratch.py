"""Each worker attempt gets a private scratch directory that only the launcher removes."""

import copy
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_host import FakeHost
from herdr_jobs import scratch
from herdr_jobs.admission import AdmissionStore
from herdr_jobs.engine import Engine
from herdr_jobs.records import JobError, encoded
from herdr_jobs.transport import Deadline
import test_jobs


def snapshot(root):
    """Every path below root with its type, mode and exact content."""
    found = {}
    for current, directories, files in os.walk(root):
        for name in directories + files:
            path = Path(current, name)
            mode = path.lstat().st_mode
            content = (os.readlink(path) if stat.S_ISLNK(mode)
                       else path.read_bytes() if stat.S_ISREG(mode) else None)
            found[str(path.relative_to(root))] = (mode, content)
    return found


class ScratchDirectoryTest(unittest.TestCase):
    ATTEMPT, OTHER = "a" * 32, "b" * 32

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.record = scratch.create(self.state, "job0", self.ATTEMPT)
        self.path = Path(self.record["path"])
        (self.path / "tree/deep").mkdir(parents=True)
        (self.path / "tree/deep/file").write_text("temporary")

    def refuse(self, message, record=None, job_id="job0", attempt=ATTEMPT):
        before = snapshot(self.root)
        with self.assertRaisesRegex(JobError, message):
            scratch.remove(self.state, job_id, attempt, self.record if record is None else record)
        self.assertEqual(snapshot(self.root), before)

    def test_new_directories_are_distinct_empty_and_private(self):
        # The same attempt again is a launch that crashed before its checkpoint.
        records = [scratch.create(self.state, "job0", self.ATTEMPT),
                   scratch.create(self.state, "job0", self.OTHER)]
        self.assertEqual(len({self.record["path"], *(item["path"] for item in records)}), 3)
        for item in records:
            self.assertEqual(stat.S_IMODE(os.lstat(item["path"]).st_mode), 0o700)
            self.assertEqual(os.listdir(item["path"]), [])
        self.assertTrue((self.path / "tree/deep/file").is_file())

    def test_create_never_reuses_an_existing_directory(self):
        with patch.object(scratch, "new_path", return_value=self.path), self.assertRaises(FileExistsError):
            scratch.create(self.state, "job0", self.ATTEMPT)
        self.assertTrue((self.path / "tree/deep/file").is_file())

    def test_create_refuses_a_symlinked_scratch_root(self):
        state, elsewhere = self.root / "state2", self.root / "elsewhere"
        state.mkdir()
        elsewhere.mkdir()
        (state / scratch.ROOT_NAME).symlink_to(elsewhere)
        with self.assertRaises(OSError):
            scratch.create(state, "job0", self.ATTEMPT)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_removal_takes_links_and_read_only_directories_but_not_link_targets(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        os.link(outside / "keep", self.path / "hard")
        (self.path / "to-directory").symlink_to(outside)
        (self.path / "tree/to-file").symlink_to(outside / "keep")
        (self.path / "dangling").symlink_to("missing")
        os.mkfifo(self.path / "pipe")
        (self.path / "tree/deep").chmod(0o500)
        other = scratch.create(self.state, "job0", self.OTHER)
        (Path(other["path"]) / "file").write_text("other attempt")
        before = snapshot(self.root)

        self.assertTrue(scratch.remove(self.state, "job0", self.ATTEMPT, self.record))

        prefix = str(self.path.relative_to(self.root))
        self.assertEqual(snapshot(self.root), {name: value for name, value in before.items()
                                               if name != prefix and not name.startswith(prefix + "/")})
        self.assertFalse(scratch.remove(self.state, "job0", self.ATTEMPT, self.record))

    def test_refuses_missing_or_foreign_ownership(self):
        for record in ({}, {"path": str(self.path)}, {**self.record, "inode": None}, {**self.record, "path": None}):
            with self.subTest(record=record):
                self.refuse("no ownership record", record)
        with self.assertRaisesRegex(JobError, "no ownership record"):
            scratch.remove(self.state, "job0", self.ATTEMPT, None)
        self.refuse("another attempt", attempt=self.OTHER)
        self.refuse("another job or attempt", {**self.record, "attempt_id": self.OTHER}, attempt=self.OTHER)
        self.refuse("another job or attempt", job_id="job1")

    def test_refuses_a_path_outside_the_scratch_root(self):
        outside = self.root / self.path.name
        outside.mkdir()
        (outside / "keep").write_text("keep")
        for path in (outside, self.path / "tree", self.path.parent, self.root,
                     f"{self.path.parent}/../{self.path.name}", f"{self.path.parent}/.."):
            with self.subTest(path=path):
                self.refuse("outside the scratch root|another job or attempt",
                            {**self.record, "path": str(path), "inode": os.stat(outside).st_ino})

    def test_refuses_a_replaced_path(self):
        moved = self.root / "moved"
        self.path.rename(moved)
        self.path.symlink_to(moved)
        self.refuse("no longer a directory")
        self.path.unlink()
        self.path.write_text("file")
        self.refuse("no longer a directory")
        self.path.unlink()
        self.path.mkdir()
        (self.path / "keep").write_text("someone else's file")
        self.refuse("another directory")

    def test_refuses_a_mount_point_at_or_below_the_directory(self):
        real = scratch._mount_id
        for mounted in (self.path, self.path / "tree/deep"):
            inode = mounted.stat().st_ino
            with self.subTest(mounted=mounted), patch.object(
                    scratch, "_mount_id",
                    side_effect=lambda fd, inode=inode: "other" if os.fstat(fd).st_ino == inode else real(fd)):
                self.refuse("mount point")

    def test_mount_identity_differs_between_mounts(self):
        def mount_of(path):
            descriptor = os.open(path, os.O_RDONLY)
            try:
                return scratch._mount_id(descriptor)
            finally:
                os.close(descriptor)
        self.assertNotEqual(mount_of("/"), mount_of("/proc"))
        self.assertEqual(mount_of(self.path), mount_of(self.path / "tree"))


class ScratchLaunchTest(unittest.TestCase):
    """Runs the public command boundary against the offline host."""

    # The job tests' fixtures, without inheriting and repeating their tests.
    setUp = test_jobs.JobsTest.setUp
    write_jobs = test_jobs.JobsTest.write_jobs
    configure = test_jobs.JobsTest.configure
    argv = test_jobs.JobsTest.argv
    call = test_jobs.JobsTest.call
    state = test_jobs.JobsTest.state

    def pi_jobs(self, count=1, worker_result=False, **kwargs):
        self.write_jobs(count, runtime="pi", provider="codex", model="gpt-6-luna", effort="low", **kwargs)
        if worker_result:
            manifest = json.loads(self.manifest.read_text())
            for index, job in enumerate(manifest["jobs"]):
                job["worker_result"] = {"task_id": f"task-{index}", "assignment_revision": 1}
            self.manifest.write_text(json.dumps(manifest))

    def records(self, index=0):
        return [item for item in self.state()["jobs"][index]["history"] if item["action"] == "scratch_created"]

    def leases(self):
        return AdmissionStore(self.admission_dir).status()["leases"]

    def prompt(self, index=0):
        return (self.root / f"prompt-job{index}.txt").read_text()

    def test_two_running_attempts_have_their_own_empty_directories(self):
        self.pi_jobs(2)
        self.configure(jobs={"job0": "working", "job1": "working"})
        code, result = self.call()
        self.assertEqual((code, result["active_jobs"]), (0, 2), result)
        paths = [Path(self.records(index)[0]["path"]) for index in range(2)]
        self.assertNotEqual(*paths)
        self.assertEqual([os.listdir(path) for path in paths], [[], []])

    def test_concurrent_attempts_and_a_retry_get_three_directories(self):
        self.pi_jobs(2)
        self.configure(jobs={"job0": "rate_limited_once"})
        code, result = self.call(wait_seconds=1.2)
        self.assertEqual((code, result["batch_state"]), (0, "collected"), result)

        records = [*self.records(0), *self.records(1)]
        self.assertEqual([len(self.records(0)), len(self.records(1))], [2, 1])
        self.assertEqual(len({item["path"] for item in records}), 3)
        for item in records:
            path = Path(item["path"])
            self.assertEqual(path.parent, self.admission_dir / scratch.ROOT_NAME)
            self.assertFalse(path.is_relative_to(self.run))
            self.assertEqual((os.listdir(path), stat.S_IMODE(path.lstat().st_mode)), ([], 0o700))
        self.assertEqual([item["status"] for item in result["jobs"][0]["scratch_directories"]], ["kept", "in_use"])
        self.assertIn("rate-limited", result["jobs"][0]["scratch_directories"][0]["detail"])
        self.assertIn(f"Scratch directory: {records[1]['path']}\n", self.prompt(0))
        self.assertNotIn(records[0]["path"], self.prompt(0))
        self.assertIn(f"Scratch directory: {records[2]['path']}\n", self.prompt(1))
        self.assertIn("You do not need to empty or remove it", self.prompt(1))

        # The successful retry's directory goes; the rate-limited attempt's stays and stays listed.
        code, result = self.call("finish")
        self.assertEqual((code, result["finish_complete"]), (0, True))
        self.assertEqual([item["status"] for item in result["jobs"][0]["scratch_directories"]], ["kept", "removed"])
        self.assertEqual([Path(item["path"]).exists() for item in records], [True, False, False])

    def test_removal_leaves_other_scratch_documents_and_receipt_unchanged(self):
        self.pi_jobs(2, worker_result=True)
        self.configure(jobs={"job1": "working"})
        self.call()
        finished, running = Path(self.records(0)[0]["path"]), Path(self.records(1)[0]["path"])
        for path in (finished, running):
            (path / "cache").mkdir()
            (path / "cache/state.json").write_text("not a run")
        output = Path(self.state()["jobs"][0]["host_output"])
        documents = snapshot(output)
        collected = snapshot(self.run / "collected")
        other = snapshot(running)

        code, result = self.call("finish")

        self.assertTrue(result["finish"]["jobs"]["job0"]["finished"])
        self.assertFalse(result["finish"]["jobs"]["job1"]["finished"])
        self.assertFalse(finished.exists())
        self.assertEqual(snapshot(running), other)
        self.assertEqual(snapshot(self.run / "collected"), collected)
        after = snapshot(output)
        for name in ("result.json", "worker-report.md", "receipt.json"):
            self.assertEqual(after[name], documents[name])

    def test_a_refused_removal_keeps_the_finished_job_and_a_later_finish_retries(self):
        self.pi_jobs(worker_result=True)
        self.call()
        path = Path(self.records()[0]["path"])
        moved = self.root / "moved"
        path.rename(moved)
        path.symlink_to(moved)
        (moved / "file").write_text("keep")

        code, result = self.call("finish")

        job = result["jobs"][0]
        self.assertEqual((code, result["finish_complete"], job["settled"], job["worker_disposition"], job["issue"]),
                         (0, True, True, "completed", None))
        self.assertEqual(job["scratch_directories"][0]["status"], "kept")
        self.assertIn("not removed: the recorded path is no longer a directory",
                      job["scratch_directories"][0]["detail"])
        self.assertTrue((moved / "file").is_file())
        self.assertEqual(self.leases(), [])

        path.unlink()
        moved.rename(path)
        code, result = self.call("finish")
        self.assertEqual((code, result["jobs"][0]["scratch_directories"][0]["status"]), (0, "removed"))
        self.assertFalse(path.exists())

    def test_a_directory_that_the_result_names_is_kept(self):
        self.pi_jobs(worker_result=True)
        self.call()
        path = Path(self.records()[0]["path"])
        (path / "test.log").write_text("evidence")
        state = self.state()
        collected = state["jobs"][0]["collection"]["artifacts"]
        output = Path(state["jobs"][0]["host_output"]) / "result.json"
        result = json.loads(output.read_text())
        result["checks"] = [{"name": "tests", "status": "passed", "evidence": str(path / "test.log")}]
        output.write_text(json.dumps(result))
        self.assertIn("result.json", [item["source"] for item in collected])
        code, result = self.call("finish")
        self.assertEqual((code, result["finish_complete"]), (0, True), result)
        self.assertIn("result names this directory", result["jobs"][0]["scratch_directories"][0]["detail"])
        self.assertTrue((path / "test.log").is_file())
        self.assertIn(f"which nothing removes automatically: {path}.", result["next_action"]["message"])

    def test_removal_waits_until_every_workspace_is_closed(self):
        self.pi_jobs(2)
        self.call()
        host = FakeHost(self.fixture, Deadline(5))
        engine = Engine(self.run, host, host.deadline, admission_store=AdmissionStore(self.admission_dir))
        engine.load()
        engine.drive(status_only=True, wait_for_active=False)
        closed = []
        with patch.object(scratch, "remove", side_effect=lambda *_: closed.append(
                [job["workspace_closed"] for job in engine.state["jobs"]]) or True):
            engine.finish()
        self.assertEqual(closed, [[True, True]] * 2)

    def test_a_partly_failed_removal_can_be_repeated(self):
        self.pi_jobs()
        self.call()
        path = Path(self.records()[0]["path"])
        (path / "a").write_text("removed first")
        (path / "z").mkdir()
        host = FakeHost(self.fixture, Deadline(5))
        engine = Engine(self.run, host, host.deadline, admission_store=AdmissionStore(self.admission_dir))
        engine.load()
        engine.drive(status_only=True, wait_for_active=False)
        with patch.object(scratch.os, "rmdir", side_effect=PermissionError(13, "Permission denied")):
            self.assertTrue(engine.finish()["complete"])
        self.assertEqual((self.records()[0]["status"], os.listdir(path)), ("kept", ["z"]))
        code, result = self.call("finish")
        self.assertEqual((code, result["jobs"][0]["scratch_directories"][0]["status"]), (0, "removed"))
        self.assertFalse(path.exists())

    def test_a_damaged_record_does_not_stop_finish(self):
        self.pi_jobs()
        self.call()
        state = self.state()
        next(item for item in state["jobs"][0]["history"] if item["action"] == "scratch_created")["path"] += "\0"
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        code, result = self.call("finish")
        self.assertEqual((code, result["finish_complete"]), (0, True), result)
        self.assertEqual(result["jobs"][0]["scratch_directories"][0]["status"], "kept")

    def test_failed_and_cancelled_attempts_keep_their_directory(self):
        self.pi_jobs(2, worker_result=True)
        self.configure(worker_results={"job0": {"outcome": "failed", "unresolved": ["Synthetic failure"]}},
                       jobs={"job1": "missing"})
        self.call()
        code, result = self.call("finish", coordinator_disposition_override="job1=cancelled",
                                 coordinator_override_reason="Stopped for the test.")
        self.assertTrue(result["finish_complete"], result)
        for index, disposition in enumerate(("failed", "cancelled")):
            job = result["jobs"][index]
            self.assertEqual(job["worker_disposition"], disposition)
            self.assertEqual(job["scratch_directories"][0]["status"], "kept")
            self.assertIn("kept as evidence", job["scratch_directories"][0]["detail"])
            self.assertTrue(Path(job["scratch_directories"][0]["path"]).is_dir())

    def test_a_complete_result_the_coordinator_rejects_keeps_its_directory(self):
        self.pi_jobs(2, worker_result=True)
        self.call()
        code, result = self.call("finish", coordinator_disposition_override="job0=failed",
                                 coordinator_override_reason="Rejected for the test.",
                                 coordinator_grade="job1=rework")
        self.assertEqual((code, result["finish_complete"]), (0, True), result)
        for index in range(2):
            self.assertEqual(result["jobs"][index]["scratch_directories"][0]["status"], "kept")
            self.assertTrue(Path(self.records(index)[0]["path"]).is_dir())

    def test_creation_failure_starts_no_worker_and_holds_no_lease(self):
        self.pi_jobs()
        self.admission_dir.mkdir(mode=0o700)
        blocker = self.admission_dir / scratch.ROOT_NAME
        blocker.write_text("not a directory")

        code, result = self.call()

        self.assertEqual((code, result["batch_state"], result["active_jobs"]), (10, "partial", 0))
        self.assertIn("no worker was started", result["jobs"][0]["issue"])
        self.assertEqual((result["jobs"][0]["phase"], result["jobs"][0]["admission_acquired"]), ("pending", False))
        self.assertFalse((self.root / "events.json").exists())
        self.assertEqual(self.leases(), [])

        blocker.unlink()
        code, result = self.call("resume")
        self.assertEqual((code, result["batch_state"]), (0, "collected"))
        self.assertEqual(len(self.records()), 1)

    def test_jail_jobs_get_no_host_path(self):
        self.write_jobs(1, kinds=["deep_research"])
        code, result = self.call()
        self.assertEqual((code, result["batch_state"]), (0, "collected"), result)
        self.assertEqual(self.records(), [])
        self.assertNotIn("Scratch directory:", self.prompt())
        self.assertNotIn("scratch_directories", result["jobs"][0])
        self.assertFalse((self.admission_dir / scratch.ROOT_NAME).exists())

    def test_saved_jobs_without_a_scratch_record_resume_and_settle(self):
        self.pi_jobs()
        self.configure(jobs={"job0": "missing"})
        self.call()
        state = self.state()
        job = state["jobs"][0]
        unrecorded = Path(self.records()[0]["path"])
        job["history"] = [item for item in job["history"] if item["action"] != "scratch_created"]
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        host = FakeHost(self.fixture, Deadline(5))
        host.fixture["request_id"] = "test-request"
        host.receipt(job, "normal")

        code, result = self.call("resume")
        self.assertEqual((code, result["batch_state"]), (0, "collected"), result)
        code, result = self.call("finish")
        self.assertEqual((code, result["finish_complete"]), (0, True))
        self.assertNotIn("scratch_directories", result["jobs"][0])
        self.assertTrue(unrecorded.is_dir())

    def test_a_saved_pending_job_gets_a_directory_when_it_launches(self):
        self.pi_jobs()
        self.call()
        state = self.state()
        first = self.records()[0]["path"]
        job = state["jobs"][0]
        job["history"] = []
        job.update(phase="pending", pane_id=None, workspace_id=None, settled=False, observed=None,
                   activity_seen=False, collection=None)
        (Path(job["host_output"]) / "receipt.json").unlink()
        (self.run / "state.json").write_bytes(encoded(state) + b"\n")
        (self.root / "events.json").write_text("[]")
        code, result = self.call("resume")
        self.assertEqual((code, result["batch_state"]), (0, "collected"), result)
        self.assertNotEqual(self.records()[0]["path"], first)
        self.assertIn(self.records()[0]["path"], self.prompt())

    def test_a_directory_lost_before_the_launch_is_replaced(self):
        self.pi_jobs()
        self.call()
        engine = Engine(self.run, None, Deadline(5), admission_store=AdmissionStore(self.admission_dir))
        engine.load()
        job = engine.state["jobs"][0]
        job.update(phase="pending", pane_id=None)
        lost = Path(engine.scratch_record(job)["path"])
        lost.rmdir()
        with patch.object(engine, "checkpoint"):
            self.assertTrue(engine.prepare_scratch(job))
        self.assertNotEqual(engine.scratch_record(job)["path"], str(lost))
        self.assertTrue(Path(engine.scratch_record(job)["path"]).is_dir())

    def test_a_saved_job_without_room_for_the_text_gets_no_directory(self):
        self.pi_jobs()
        self.call()
        engine = Engine(self.run, None, Deadline(5), admission_store=AdmissionStore(self.admission_dir))
        engine.load()
        job = engine.state["jobs"][0]
        job.update(phase="pending", pane_id=None, history=[])
        with patch("herdr_jobs.engine.MAX_PROMPT_BYTES", len(engine.prompt(job).encode())):
            self.assertTrue(engine.prepare_scratch(job))
        self.assertIsNone(engine.scratch_record(job))

    def test_the_prompt_limit_counts_the_scratch_text_before_launch(self):
        self.pi_jobs()
        self.call()
        engine = Engine(self.run, None, Deadline(5))
        engine.load()
        launched = engine.state["jobs"][0]
        pending = copy.deepcopy(launched)
        pending.update(history=[], phase="pending", pane_id=None)
        self.assertEqual(engine.prompt_size(pending), len(engine.prompt(launched).encode()))
        self.assertEqual(engine.prompt_size(launched), len(engine.prompt(launched).encode()))


if __name__ == "__main__":
    unittest.main()
