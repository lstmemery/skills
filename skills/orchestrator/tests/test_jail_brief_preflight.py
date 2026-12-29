import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE / "scripts/worker-records.py"


class JailBriefPreflightTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        for relative in (
            "production/spec.md",
            "tests/test_contract.py",
            "fixtures/sample.json",
            "prior/previous-report.md",
        ):
            path = self.bundle / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("supplied input\n", encoding="utf-8")

    def make_brief(self, **overrides):
        inventory = {
            "schema": 1,
            "artifact_paths": ["report.md", "result-record.json"],
            "production_inputs": ["production/spec.md"],
            "test_inputs": ["tests/test_contract.py"],
            "fixture_inputs": ["fixtures/sample.json"],
            "prior_inputs": ["prior/previous-report.md"],
        }
        inventory.update(overrides)
        brief = self.root / "brief.md"
        brief.write_text(
            "# Jailed task\n\n"
            "## Jail pre-launch inventory\n\n"
            "```json jail-preflight\n"
            + json.dumps(inventory, indent=2)
            + "\n```\n",
            encoding="utf-8",
        )
        return brief

    def call(self, brief):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT),
                "check-brief",
                "--jail",
                "--bundle-root",
                str(self.bundle),
                str(brief),
            ],
            capture_output=True,
            text=True,
            cwd=self.root,
            timeout=5,
        )

    def test_check_brief_accepts_complete_jail_inventory_and_bundle(self):
        process = self.call(self.make_brief())

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("BRIEF OK:", process.stdout)

    def test_check_brief_refuses_uninspected_unit_action(self):
        # #686 P5: check-brief --jail runs the inspected-steps gate as well.
        brief = self.make_brief()
        brief.write_text(brief.read_text(encoding="utf-8")
                         + "\n## Task\n\nRestart backup.service after the import.\n", encoding="utf-8")

        process = self.call(brief)

        self.assertEqual(process.returncode, 1, process.stdout)
        self.assertNotIn("BRIEF OK", process.stdout)
        self.assertIn("systemd unit action requires inspected steps for backup.service", process.stderr)

    def test_check_brief_agrees_with_launch_check_on_absolute_work_entries(self):
        sys.path.insert(0, str(PACKAGE / "scripts"))
        try:
            from herdr_jobs.records import validate_jail_task_inputs
        finally:
            sys.path.pop(0)

        host = Path("/host/pii-jail")
        exports = ((host / "build/ctx", PurePosixPath("/ctx")), (host / "work", PurePosixPath("/work")))
        context = [{"path": str(host / "build/ctx" / name)} for name in (
            "production/spec.md", "tests/test_contract.py", "fixtures/sample.json",
            "prior/previous-report.md")]
        context.append({"path": str(host / "work/fixture.json")})
        context.append({"path": str(host / "work/brief.md")})
        for label, groups in (
            ("bundle-relative only", {}),
            ("absolute /ctx entry", {"production_inputs": ["/ctx/production/spec.md"]}),
            ("absolute /work entries", {"fixture_inputs": ["/work/fixture.json"],
                                        "prior_inputs": ["/work/brief.md"]}),
        ):
            with self.subTest(label):
                brief = self.make_brief(**groups)
                validate_jail_task_inputs(brief.read_text(encoding="utf-8"), context, exports)
                process = self.call(brief)
                self.assertEqual(process.returncode, 0, process.stderr)

    def test_check_brief_still_rejects_malformed_and_missing_absolute_entries(self):
        for entry in ("/work/../etc/passwd", "/work/", "/work//x", "/", "/ctx/", "/ctx/../x"):
            with self.subTest(entry=entry):
                process = self.call(self.make_brief(fixture_inputs=[entry]))
                self.assertEqual(process.returncode, 1)
                self.assertIn(f"invalid fixture input path {entry!r}", process.stderr)
        process = self.call(self.make_brief(production_inputs=["/ctx/production/missing.md"]))
        self.assertEqual(process.returncode, 1)
        self.assertIn("missing production input in bundle: production/missing.md", process.stderr)

    def test_check_brief_refuses_absolute_entries_outside_the_exported_jail_roots(self):
        for entry in ("/home/deadhand/agents/notes.md", "/etc/shadow", "/tmp/x.md",
                      "/ctx", "/work", "/ctxfoo/x", "/workspace/x"):
            for group in ("production_inputs", "test_inputs", "fixture_inputs", "prior_inputs"):
                with self.subTest(entry=entry, group=group):
                    process = self.call(self.make_brief(**{group: [entry]}))
                    self.assertEqual(process.returncode, 1)
                    self.assertIn(f"input path {entry!r}", process.stderr)
                    self.assertIn("under /ctx/ or /work/", process.stderr)

    def test_check_brief_roots_match_the_launch_check_exports(self):
        sys.path.insert(0, str(PACKAGE / "scripts"))
        try:
            from herdr_jobs import jail_brief, records
        finally:
            sys.path.pop(0)
        generation = self.root / "build" / "ctx-sample"
        generation.mkdir(parents=True)
        (generation.parent / "current").write_bytes(b"sample\n")
        work = self.root / "work"
        work.mkdir()
        with patch.dict(os.environ, {"PII_JAIL_S0_TEST_ROOT": str(self.root)}):
            self.assertEqual(set(records.jail_context_paths([generation, work])),
                             set(jail_brief.JAIL_VISIBLE_ROOTS))

    def test_check_brief_rejects_artifacts_that_are_not_flat_import_filenames(self):
        process = self.call(self.make_brief(artifact_paths=["reports/report.md"]))

        self.assertEqual(process.returncode, 1)
        self.assertIn("invalid declared artifact path 'reports/report.md'", process.stderr)
        self.assertIn("single filenames directly under the workspace root", process.stderr)

    def test_check_brief_reports_missing_production_input_before_launch(self):
        process = self.call(
            self.make_brief(production_inputs=["production/missing-spec.md"])
        )

        self.assertEqual(process.returncode, 1)
        self.assertIn("missing production input in bundle: production/missing-spec.md", process.stderr)

    def test_check_brief_reports_missing_test_input_before_launch(self):
        process = self.call(self.make_brief(test_inputs=["tests/missing_test.py"]))

        self.assertEqual(process.returncode, 1)
        self.assertIn("missing test input in bundle: tests/missing_test.py", process.stderr)

    def test_check_brief_reports_missing_fixture_and_prior_inputs_before_launch(self):
        process = self.call(self.make_brief(
            fixture_inputs=["fixtures/missing.json"],
            prior_inputs=["prior/missing-report.md"],
        ))

        self.assertEqual(process.returncode, 1)
        self.assertIn("missing fixture input in bundle: fixtures/missing.json", process.stderr)
        self.assertIn("missing prior input in bundle: prior/missing-report.md", process.stderr)

    def test_jail_template_copies_worker_schema_and_has_a_valid_import_declaration(self):
        template = PACKAGE / "templates/jail-task-brief.md"
        content = template.read_text(encoding="utf-8")
        schema_process = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "schema", "--format", "md"],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertEqual(schema_process.returncode, 0, schema_process.stderr)
        self.assertIn(schema_process.stdout.rstrip(), content)
        worker_schema_title = (
            "## Worker result record (generated by "
            "`worker-records.py schema --format md`)"
        )
        self.assertEqual(content.count(worker_schema_title), 1)
        self.assertIn("Jail import declaration", content)
        self.assertIn("`tools/pii-jail/stage-run-artifacts.py`", content)
        start = content.index("<!-- jail-import-example:start -->")
        end = content.index("<!-- jail-import-example:end -->")
        example_text = content[start:end]
        example = json.loads(example_text.split("```json", 1)[1].split("```", 1)[0])
        self.assertEqual(set(example), {"schema", "artifacts"})
        self.assertEqual(example["schema"], 1)
        self.assertEqual(set(example["artifacts"][0]), {"path", "sha256"})
        self.assertEqual(example["artifacts"][0]["path"], "example-report.md")
        self.assertEqual(
            example["artifacts"][0]["sha256"],
            "445e0234ea41ef75a7da9d144a64abac0d09bee7e206dd2386cb68c6a84f531c",
        )


if __name__ == "__main__":
    unittest.main()
