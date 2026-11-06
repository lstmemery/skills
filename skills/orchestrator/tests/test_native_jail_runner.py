import importlib.util
import shutil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace


PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
SPEC = importlib.util.spec_from_file_location("native_jail_runner", PACKAGE / "scripts/native-jail-runner.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


FAKE_WHICH = lambda name: f"/fake/bin/{name}"


class NativeJailRunnerTests(unittest.TestCase):
    def test_runtime_documents_native_route_setup_before_launch(self):
        runtime = (PACKAGE / "references/runtime.md").read_text()
        route = runtime.split("When an assignment explicitly authorizes edits to a normally protected jail", 1)[1]
        route = route.split("Before spending a jail attempt", 1)[0]

        for setup in ("lease", "trust", "workspace", "pointer"):
            self.assertIn(setup, route.lower())
        self.assertLess(route.lower().index("checklist"), route.index("native-jail-runner.py"))

    def test_runs_fixed_jail_command_without_shell_and_records_exit(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            exit_path = root / "exit.json"
            request = {"schema_version": 1, "job_id": "job1", "attempt_id": "attempt1",
                       "cwd": str(root), "exit_path": str(exit_path),
                       "argv": ["jail-agent", "--harness", "codex", "exec",
                                "--skip-git-repo-check", "change task"]}
            calls = []

            code = runner.execute(request, run_process=lambda argv, **kwargs: (
                calls.append((argv, kwargs)) or SimpleNamespace(returncode=23)), which=FAKE_WHICH)

            self.assertEqual(code, 23)
            scratch = str(root.resolve() / "jail-scratch-attempt1")
            self.assertEqual(calls, [(["/fake/bin/codex-jail-agent", "--scratch", scratch, "--harness", "codex",
                                       "exec", "--skip-git-repo-check", "change task"],
                                      {"cwd": str(root), "check": False})])
            self.assertTrue((Path(scratch) / "work").is_dir())
            self.assertEqual(runner.load_json(exit_path)["exit_code"], 23)
            self.assertEqual(runner.load_json(exit_path)["attempt_id"], "attempt1")

    def test_launcher_resolves_to_codex_jail_agent_and_needs_it_on_path(self):
        for name in ("jail-agent", "omp-train", "codex-jail-agent"):
            self.assertEqual(runner.resolve_launcher(name, FAKE_WHICH), "/fake/bin/codex-jail-agent")
        with self.assertRaises(runner.JobError):
            runner.resolve_launcher("jail-agent", lambda name: None)
        with self.assertRaises(runner.JobError):
            runner.resolve_launcher("codex", FAKE_WHICH)

    def test_only_codex_jail_agent_on_path_is_enough(self):
        with TemporaryDirectory() as temp:
            bindir = Path(temp) / "bin"
            bindir.mkdir()
            (bindir / "codex-jail-agent").write_text("#!/bin/sh\n")
            (bindir / "codex-jail-agent").chmod(0o755)
            self.assertEqual(runner.resolve_launcher("jail-agent", lambda n: shutil.which(n, path=str(bindir))),
                             str(bindir / "codex-jail-agent"))

    def test_task_file_is_staged_in_scratch_work_and_pointer_rewritten_cwd_unchanged(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "worktree"
            cwd.mkdir()
            task = root / "run" / "brief.md"
            task.parent.mkdir()
            task.write_text("do it")
            scratch = root / "scratch"
            request = {"schema_version": 1, "job_id": "job1", "attempt_id": "attempt1",
                       "cwd": str(cwd), "exit_path": str(root / "exit.json"),
                       "scratch_root": str(scratch), "task_file": str(task),
                       "argv": ["omp-train", "--harness", "codex", "exec", "--skip-git-repo-check",
                                f"Read {task.resolve()} and carry it out"]}
            calls = []

            runner.execute(request, run_process=lambda argv, **kw: (
                calls.append((argv, kw)) or SimpleNamespace(returncode=0)), which=FAKE_WHICH)

            argv, kwargs = calls[0]
            self.assertEqual(kwargs["cwd"], str(cwd.resolve()))
            self.assertEqual(argv[:3], ["/fake/bin/codex-jail-agent", "--scratch", str(scratch.resolve())])
            self.assertEqual(argv[-1], "Read /work/brief.md and carry it out")
            self.assertEqual((scratch / "work" / "brief.md").read_text(), "do it")

    def test_scratch_root_inside_live_jail_is_refused(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            request = {"schema_version": 1, "job_id": "job1", "attempt_id": "attempt1",
                       "cwd": str(root), "exit_path": str(root / "exit.json"),
                       "scratch_root": "/var/lib/pii-jail/work",
                       "argv": ["jail-agent", "--harness", "codex", "exec", "--skip-git-repo-check", "t"]}
            with self.assertRaises(runner.JobError):
                runner.execute(request, run_process=lambda *a, **k: self.fail("launched"), which=FAKE_WHICH)

    def test_rejects_non_jail_command_before_launch(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            request = {"schema_version": 1, "job_id": "job1", "attempt_id": "attempt1",
                       "cwd": str(root), "exit_path": str(root / "exit.json"),
                       "argv": ["codex", "exec", "change task"]}
            calls = []

            with self.assertRaisesRegex(runner.JobError, "supported jail-agent"):
                runner.execute(request, run_process=lambda *args, **kwargs: calls.append(args))

            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
