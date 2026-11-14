import io
import json
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.cli import main


class TrustCwdCommandTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "orchestrator"
        (self.root / "runs" / "2026-11-14" / "new").mkdir(parents=True)
        self.cwd = self.root / "runs" / "2026-11-14" / "new"
        for target in ("herdr_jobs.cli.ORCHESTRATOR_ROOT", "herdr_jobs.codex_trust.ORCHESTRATOR_ROOT"):
            patched = patch(target, self.root)
            patched.start()
            self.addCleanup(patched.stop)
        self.codex = self.root.parent / "config.toml"
        self.claude = self.root.parent / ".claude.json"

    def run_command(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["trust-cwd", *map(str, args)])
        return code, output.getvalue()

    def test_trusts_exact_new_run_dir_in_both_configs_and_is_idempotent(self):
        flags = ["--codex-config", self.codex, "--claude-config", self.claude]
        code, text = self.run_command(self.cwd, *flags)
        self.assertEqual(code, 0, text)
        report = json.loads(text)
        self.assertTrue(report["results"]["codex"]["changed"] and report["results"]["claude"]["changed"])
        self.assertEqual(tomllib.loads(self.codex.read_text())["projects"],
                         {str(self.cwd): {"trust_level": "trusted"}})
        self.assertEqual(json.loads(self.claude.read_text())["projects"],
                         {str(self.cwd): {"hasTrustDialogAccepted": True}})
        code, text = self.run_command(self.cwd, *flags)
        self.assertEqual(code, 0, text)
        self.assertFalse(any(item["changed"] for item in json.loads(text)["results"].values()))

    def test_runtime_selects_one_config(self):
        code, text = self.run_command(self.cwd, "--runtime", "claude", "--claude-config", self.claude)
        self.assertEqual(code, 0, text)
        self.assertEqual(list(json.loads(text)["results"]), ["claude"])
        self.assertFalse(self.codex.exists())

    def test_refuses_paths_that_widen_trust_or_do_not_exist(self):
        outside = self.root.parent / "elsewhere"
        outside.mkdir()
        link = self.root / "link"
        link.symlink_to(outside)
        for bad in (self.root, outside, link, self.root / "runs" / "missing", "relative/path",
                    self.cwd / ".." / "new"):
            with self.subTest(bad=str(bad)):
                code, _ = self.run_command(bad, "--codex-config", self.codex, "--claude-config", self.claude)
                self.assertNotEqual(code, 0)
        self.assertFalse(self.codex.exists() or self.claude.exists())


if __name__ == "__main__":
    unittest.main()
