"""Offline tests for ct-lock-report.py; ssh is always replaced by a fake."""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ct_lock_report", ROOT / "scripts" / "ct-lock-report.py")
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

# Fake credential-shaped line assembled at runtime so no secret-looking literal is committed.
FAKE_KEY = "sec" + "ret"
FAKE_VALUE = "not" + "-real"
STUCK = (
    "arch: amd64\nlock: snapshot\nnet0: name=eth0,hwaddr=AA\n\n[pre]\nsnapstate: prepare\n"
    + FAKE_KEY + ": " + FAKE_VALUE + "\n--pct-exit=0\n--freeze--\n1\n"
)
CLEAN = "arch: amd64\nhostname: x\n--pct-exit=0\n--freeze--\n0\n"


class CtLockReportTest(unittest.TestCase):
    def run_with(self, output, host="pve", ctid=122):
        calls = []

        def runner(h, command):
            calls.append((h, command))
            return output

        return ct.report(host, ctid, runner), calls

    def test_stuck_ct(self):
        result, calls = self.run_with(STUCK)
        self.assertEqual(result["lock"], "snapshot")
        self.assertEqual(result["snapstates"], [{"snapshot": "pre", "snapstate": "prepare"}])
        self.assertTrue(result["frozen"])
        self.assertTrue(result["stuck"])
        self.assertNotIn(FAKE_VALUE, repr(result))
        self.assertEqual(len(calls), 1)

    def test_clean_ct(self):
        result, _ = self.run_with(CLEAN)
        self.assertIsNone(result["lock"])
        self.assertFalse(result["stuck"])
        self.assertEqual(result["freeze"], "0")

    def test_missing_freeze_file_is_unavailable(self):
        result, _ = self.run_with("hostname: x\n--pct-exit=0\n--freeze--\nunavailable\n")
        self.assertEqual(result["freeze"], "unavailable")
        self.assertFalse(result["frozen"])

    def test_command_is_read_only_and_uses_freeze_path(self):
        _, calls = self.run_with(CLEAN)
        command = calls[0][1]
        self.assertIn("/sys/fs/cgroup/lxc/122/ns/cgroup.freeze", command)
        for forbidden in ("unlock", "unfreeze", "> /sys", "echo 0", "snapshot", "iptables", "kill"):
            self.assertNotIn(forbidden, command)

    def test_failed_pct_query_is_unknown_not_clear(self):
        for output in ("--pct-exit=2\n--freeze--\nunavailable\n",
                       "--freeze--\nunavailable\n"):
            result, _ = self.run_with(output)
            self.assertEqual(result["state"], "unknown", output)
            self.assertIsNone(result["stuck"], output)

    def test_failed_pct_query_keeps_positive_frozen_signal(self):
        result, _ = self.run_with("--pct-exit=2\n--freeze--\n1\n")
        self.assertEqual(result["state"], "unknown")
        self.assertIs(result["stuck"], True)

    def test_known_state_is_marked(self):
        result, _ = self.run_with(CLEAN)
        self.assertEqual(result["state"], "known")
        self.assertIs(result["stuck"], False)

    def test_main_exits_nonzero_when_pct_query_fails(self):
        real = ct.ssh_runner
        ct.ssh_runner = lambda h, c: "--freeze--\nunavailable\n"
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                code = ct.main(["pve", "999"])
        finally:
            ct.ssh_runner = real
        self.assertEqual(code, 3)
        self.assertIn('"state": "unknown"', out.getvalue())

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            ct.report("pve; rm -rf /", 122, lambda h, c: "")
        with self.assertRaises(ValueError):
            ct.report("pve", 0, lambda h, c: "")

    def test_main_never_reaches_ssh_on_bad_input(self):
        self.assertEqual(ct.main(["-bad host", "122"]), 2)


class DocsTest(unittest.TestCase):
    def test_redaction_reference_has_live_host_safety_rules(self):
        text = " ".join((ROOT / "references" / "redaction.md").read_text().split())
        self.assertIn("## Live host safety", text)
        for needle in ("/sys/fs/cgroup/lxc/ID/ns/cgroup.freeze", "never flush firewall",
                       "`lxc-unfreeze` did not clear", "Do not recover anything without asking",
                       "ct-lock-report.py"):
            self.assertIn(needle.lower(), text.lower())


if __name__ == "__main__":
    unittest.main()
