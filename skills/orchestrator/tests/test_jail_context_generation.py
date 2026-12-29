"""Managed jail context resolution against synthetic local generations."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.engine import Engine  # noqa: E402
from herdr_jobs.records import (  # noqa: E402
    JobError, jail_context_path, validate_jail_task_inputs, validate_required_context,
)
from test_jail_task_inputs import brief


class JailContextGenerationTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        environment = patch.dict(os.environ, {"PII_JAIL_S0_TEST_ROOT": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.build = self.root / "build"
        self.build.mkdir()
        self.pointer = self.build / "current"

    def stage(self, generation):
        path = self.build / f"ctx-{generation}" / "inputs" / "data.md"
        path.parent.mkdir(parents=True)
        path.write_text("synthetic input\n", encoding="ascii")
        return path

    def test_required_context_accepts_a_file_only_in_current_generation(self):
        path = self.stage("gen-1._A")
        self.pointer.write_bytes(b"gen-1._A\n")

        context = validate_required_context([str(path)], jail_visible=True)

        self.assertEqual(context[0]["path"], str(path))
        self.assertEqual(jail_context_path(path), "/ctx/inputs/data.md")

    def test_stale_only_file_is_refused_even_when_the_legacy_root_has_it(self):
        stale = self.stage("stale")
        legacy = self.build / "ctx" / "inputs" / "data.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(stale.read_bytes())
        (self.build / "ctx-new").mkdir()
        self.pointer.write_bytes(b"new")

        for path in (stale, legacy):
            with self.subTest(path=path), self.assertRaisesRegex(JobError, "outside jail-visible"):
                validate_required_context([str(path)], jail_visible=True)
        with self.assertRaisesRegex(JobError, "required_context path is unavailable"):
            validate_required_context([str(self.build / "ctx-new/inputs/data.md")], jail_visible=True)

    def test_missing_unreadable_or_nonregular_pointer_is_refused(self):
        path = self.stage("gen")
        with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
            jail_context_path(path)
        self.pointer.mkdir()
        with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
            jail_context_path(path)
        self.pointer.rmdir()
        other = self.build / "other"
        other.write_bytes(b"gen")
        self.pointer.symlink_to(other)
        with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
            jail_context_path(path)
        self.pointer.unlink()
        self.pointer.write_bytes(b"gen")
        open_file = os.open

        def deny_pointer(file, flags, *args, **kwargs):
            if file == "current" or file == self.pointer:
                raise PermissionError("synthetic unreadable pointer")
            return open_file(file, flags, *args, **kwargs)

        with patch("os.open", side_effect=deny_pointer):
            with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
                jail_context_path(path)

    def test_pointer_requires_one_bounded_ascii_id(self):
        path = self.stage("gen")
        for raw in (b"", b" gen", b"gen ", b"gen\t", b"gen\r\n", b"gen\n\n", b"gen\nother",
                    b"../gen", b"/gen", b".gen", b"_gen", b"-gen", b"g\xffn", b"gen\x00", b"g" * 65):
            with self.subTest(raw=raw):
                self.pointer.write_bytes(raw)
                with self.assertRaisesRegex(JobError, "jail generation (ID|pointer)"):
                    jail_context_path(path)
        for generation in ("0", "G" * 64):
            with self.subTest(generation=generation):
                path = self.stage(generation)
                self.pointer.write_bytes(generation.encode("ascii") + b"\n")
                self.assertEqual(jail_context_path(path), "/ctx/inputs/data.md")

    def test_missing_non_directory_or_symlinked_generation_is_refused(self):
        staged = self.stage("other")
        self.pointer.write_bytes(b"gen")
        selected = self.build / "ctx-gen"
        for shape in ("missing", "file", "symlink"):
            with self.subTest(shape=shape):
                if shape == "file":
                    selected.write_bytes(b"not a directory")
                elif shape == "symlink":
                    selected.symlink_to(self.build / "ctx-other", target_is_directory=True)
                with self.assertRaisesRegex(JobError, "generation directory is unavailable or unsafe"):
                    jail_context_path(selected / staged.relative_to(self.build / "ctx-other"))
                if shape != "missing":
                    selected.unlink()

    def test_symlinked_build_directory_is_refused(self):
        self.stage("gen")
        self.pointer.write_bytes(b"gen")
        moved = self.build.with_name("renamed-build")
        self.build.rename(moved)
        self.build.symlink_to(moved, target_is_directory=True)

        with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
            jail_context_path(self.build / "ctx-gen" / "inputs" / "data.md")

    def test_inventory_rechecks_current_after_required_context_validation(self):
        old = self.stage("old")
        new = self.stage("new")
        work = self.root / "work" / "brief.md"
        work.parent.mkdir()
        work.write_text("synthetic brief\n", encoding="ascii")
        self.pointer.write_bytes(b"old")
        task = brief("Read the declared inputs.")
        context = validate_required_context([str(old), str(work)], jail_visible=True)
        validate_jail_task_inputs(task, context)

        next_pointer = self.build / "next"
        next_pointer.write_bytes(b"new\n")
        next_pointer.replace(self.pointer)
        with self.assertRaisesRegex(JobError, "outside jail-visible"):
            validate_jail_task_inputs(task, context)
        context = validate_required_context([str(new), str(work)], jail_visible=True)
        validate_jail_task_inputs(task, context)

        self.pointer.unlink()
        with self.assertRaisesRegex(JobError, "cannot read jail generation pointer"):
            validate_jail_task_inputs(task, context)

    def test_managed_prompt_uses_worker_paths_and_refuses_context_after_rotation(self):
        path = self.stage("gen")
        self.stage("new")
        self.pointer.write_bytes(b"gen\n")
        engine = Engine.__new__(Engine)
        engine.state = {"request": {"request_id": "fixture"}}
        spec = {"job_id": "fixture", "route": {"mode": "jail"},
                "required_context": [{"path": str(path), "purpose": "Sample", "kind": "fixture"}]}
        job = {"spec": spec, "attempt_id": "attempt1", "worker_output": "/work/result"}

        prompt = engine.prompt(job)
        self.assertIn("- /ctx/inputs/data.md: Sample (fixture)", prompt)
        self.assertNotIn(str(path), prompt)

        self.pointer.write_bytes(b"new\n")
        with self.assertRaisesRegex(JobError, "outside jail-visible"):
            engine.prompt(job)
        spec["route"]["mode"] = "agent"
        self.assertIn(f"- {path}: Sample (fixture)", engine.prompt(job))

    def test_work_exports_and_non_jail_inputs_do_not_need_current(self):
        work = self.root / "work"
        work.mkdir()
        path = work / "brief.md"
        path.write_text("synthetic brief\n", encoding="ascii")
        staged = self.stage("gen")

        self.assertEqual(jail_context_path(path), "/work/brief.md")
        self.assertEqual(validate_required_context([str(path)], jail_visible=True)[0]["path"], str(path))
        self.assertEqual(validate_required_context([str(staged)])[0]["path"], str(staged))
