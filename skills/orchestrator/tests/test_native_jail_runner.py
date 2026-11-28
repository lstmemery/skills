import importlib.util
import os
import shutil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch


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

    def _request(self, root, **extra):
        return {"schema_version": 1, "job_id": "job1", "attempt_id": "attempt1",
                "cwd": str(root), "exit_path": str(root / "exit.json"),
                "argv": ["jail-agent", "--harness", "codex", "exec", "--skip-git-repo-check", "t"],
                **extra}

    def test_missing_launcher_still_writes_exit_record(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(runner.JobError, "not on PATH"):
                runner.execute(self._request(root), run_process=lambda *a, **k: self.fail("launched"),
                               which=lambda name: None)
            record = runner.load_json(root / "exit.json")
            self.assertEqual((record["attempt_id"], record["job_id"], record["exit_code"]),
                             ("attempt1", "job1", 127))

    def test_refused_scratch_root_still_writes_exit_record(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            request = self._request(root, scratch_root="/var/lib/pii-jail/work")
            with self.assertRaises(runner.JobError):
                runner.execute(request, run_process=lambda *a, **k: self.fail("launched"), which=FAKE_WHICH)
            self.assertEqual(runner.load_json(root / "exit.json")["exit_code"], 127)

    def test_scratch_staging_failure_writes_exit_record(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "blocker").write_text("file, not a directory")
            request = self._request(root, scratch_root=str(root / "blocker"))
            with self.assertRaises(OSError):
                runner.execute(request, run_process=lambda *a, **k: self.fail("launched"), which=FAKE_WHICH)
            self.assertEqual(runner.load_json(root / "exit.json")["exit_code"], 127)

    def test_relative_scratch_root_resolves_against_request_cwd(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            runner.execute(self._request(root, scratch_root="scr"),
                           run_process=lambda *a, **k: SimpleNamespace(returncode=0), which=FAKE_WHICH)
            self.assertTrue((root.resolve() / "scr" / "work").is_dir())

    def test_task_file_not_referenced_by_task_is_refused_without_staging(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            brief = root / "brief.md"
            brief.write_text("x")
            request = self._request(root, scratch_root=str(root / "scr"), task_file=str(brief))
            with self.assertRaisesRegex(runner.JobError, "task_file"):
                runner.execute(request, run_process=lambda *a, **k: self.fail("launched"), which=FAKE_WHICH)
            self.assertFalse((root / "scr" / "work" / "brief.md").exists())
            self.assertEqual(runner.load_json(root / "exit.json")["exit_code"], 127)

    def run_options(self, *options):
        launched = []
        # No quota command and no valid override file: neither may matter here.
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"ORCHESTRATOR_ADMISSION_DIR": temp,
                                                                    "PATH": "/nonexistent"}):
            root = Path(temp)
            (root / "admission-overrides.json").write_text("{}")
            request = self._request(root, argv=["jail-agent", "--harness", "codex", "exec",
                                                "--skip-git-repo-check", *options, "t"])
            try:
                runner.execute(request, which=FAKE_WHICH, run_process=lambda argv, **kw: (
                    launched.append(argv) or SimpleNamespace(returncode=0)))
            except runner.JobError as error:
                self.assertEqual(runner.load_json(root / "exit.json")["exit_code"], 127)
                self.assertEqual(launched, [])
                return str(error)
        self.assertEqual(len(launched), 1)
        return None

    def test_jail_launch_ignores_quota_overrides_and_profiles(self):
        for options in ((), ("-m", "gpt-6.2-astra"), ("--model=gpt-6-astra",),
                        ("-m", "gpt-6.2-astra", "-c", "model_reasoning_effort=xhigh"),
                        ("-c", "model_reasoning_effort=none"), ("-p", "research"), ("-c", "profile=deep"),
                        ("-m", "gpt-6-luna", "-c", "model_reasoning_effort=max"),
                        ("-c", 'model="gpt-6-luna" # cheap', "-c", "model_reasoning_effort=max"),
                        ("-c", "model=gpt-6-luna", "-c", r'model_reasoning_effort="m\u0061x"'),
                        ("-mgpt-6.2-sol", "-c", "model_reasoning_effort=xhigh"),
                        ("-c", "model_providers.train-openai.stream_idle_timeout_ms=600000")):
            with self.subTest(options=options):
                self.assertIsNone(self.run_options(*options))

    def test_jailed_astra_above_xhigh_is_refused(self):
        for options in (("-c", "model_reasoning_effort=max"), ("--config", 'model_reasoning_effort="max"'),
                        ("--config=model_reasoning_effort=max",), ("-cmodel_reasoning_effort=ultra",),
                        ("-m", "gpt-6.2-astra/x", "-c", "model_reasoning_effort=max"),
                        ("-m", "gpt-6.2-astra:max"),
                        ("-c", "model_reasoning_effort=max", "-m"),
                        *(("-c", f"model={value}", "-c", "model_reasoning_effort=max") for value in (
                            "", '""', "' '", '"" # default', r'"gpt-6.2-\u0061stra"', "default")),
                        ("-c", "model=gpt-6-luna", "-c", 'model=""', "-c", "model_reasoning_effort=max"),
                        ("-c", r'model_reasoning_effort="m\u0061x"'),
                        ("-m", "default", "-c", "model_reasoning_effort=max"),
                        ("-m", "gpt-6-luna", "-c", 'model="gpt-6.2-astra"', "-c", "model_reasoning_effort=max"),
                        ("-m", "gpt-6.2-astra", "-c", "model_reasoning_effort=xhigh",
                         "-c", "model_reasoning_effort=max"),
                        ("-mgpt-6.2-sol", "-c", "model_reasoning_effort=max"),
                        ("-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=max")):
            with self.subTest(options=options):
                self.assertIn("xhigh", self.run_options(*options))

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
