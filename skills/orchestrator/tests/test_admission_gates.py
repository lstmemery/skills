"""Launch policy behavior through the shared admission boundary."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.admission import AdmissionStore
from herdr_jobs.admission_gates import approval_token
from herdr_jobs.records import JobError


class AdmissionGatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=PACKAGE / "tests")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = AdmissionStore(self.root, clock=lambda: 1794787200.0)
        self.quota = {"providers": [{"provider": "codex", "state": {"stale": False},
                                    "windows": [{"percentRemaining": 70},
                                                {"percentRemaining": 10}]}]}
        self.runner = patch("subprocess.run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(self.quota), ""))
        self.run = self.runner.start()
        self.addCleanup(self.runner.stop)

    def test_any_window_at_ten_percent_refuses_without_reserving_a_lease(self):
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6-luna", "new-job", 4)
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_stale_or_unreadable_quota_refuses(self):
        samples = [
            {}, {"providers": []}, {"providers": [None]},
            {"providers": [{"provider": "claude"}]},
            {"providers": [self.quota["providers"][0]] * 2},
        ]
        for field, value in (("state", {"stale": True}), ("state", {}),
                             ("windows", []), ("windows", [{}]),
                             ("windows", [{"percentRemaining": True}]),
                             ("windows", [{"percentRemaining": -1}]),
                             ("windows", [{"percentRemaining": 101}]),
                             ("windows", [{"percentRemaining": float("nan")}]),
                             ("error", "failed")):
            samples.append({"providers": [{**self.quota["providers"][0], field: value}]})
        for sample in samples:
            with self.subTest(sample=sample):
                self.run.return_value = subprocess.CompletedProcess([], 0, json.dumps(sample), "")
                with self.assertRaisesRegex(JobError, "stale or unreadable"):
                    self.store.acquire("codex", "gpt-6-luna", "new-job", 4)
        for result in (subprocess.CompletedProcess([], 1, "SECRET", "SECRET"),
                       subprocess.CompletedProcess([], 0, "SECRET", "SECRET")):
            self.run.return_value = result
            with self.assertRaisesRegex(JobError, "stale or unreadable") as raised:
                self.store.acquire("codex", "gpt-6-luna", "new-job", 4)
            self.assertNotIn("SECRET", str(raised.exception))
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("quota-axi", 10)):
            self.run.side_effect = error
            with self.assertRaisesRegex(JobError, "stale or unreadable"):
                self.store.acquire("codex", "gpt-6-luna", "new-job", 4)

    def test_oversized_quota_integer_refuses_as_unreadable(self):
        self.healthy_quota(10 ** 400)
        with self.assertRaisesRegex(JobError, "stale or unreadable") as raised:
            self.store.acquire("codex", "gpt-6-luna", "oversized", 4)
        self.assertEqual(raised.exception.kind, "decision_needed")
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_unresolved_host_default_refuses_before_reserving_a_lease(self):
        self.healthy_quota()
        for provider, runtime in (("codex", "codex"), ("claude", "claude-code"),
                                  ("custom", "pi")):
            with self.subTest(runtime=runtime), self.assertRaisesRegex(JobError, "explicit.*model"):
                self.store.acquire(provider, "default", "unresolved-" + runtime, 4,
                                   launch_context={"route": {"mode": "agent", "runtime": runtime}})
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_host_astra_requires_approval(self):
        spec = {"job_id": "research", "route": {"mode": "agent", "runtime": "codex"},
                "model": "gpt-6-astra", "override": {"effort": "xhigh"}, "task": "Read paper A"}
        with self.assertRaisesRegex(JobError, "approval token"):
            self.store.acquire("codex", "gpt-6-astra", "new-job", 4, launch_context=spec)
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_frontier_effort_above_xhigh_or_implicit_refuses_everywhere(self):
        for model, provider in (("gpt-6-astra", "codex"),
                                ("claude-opus-5-5", "claude"),
                                ("anthropic/claude-opus-5-5", "claude"), ("opus", "claude")):
            for mode in ("agent", "jail"):
                for effort in ("max", "auto", None):
                    with self.subTest(model=model, mode=mode, effort=effort):
                        spec = {"route": {"mode": mode}, "effort": effort}
                        spec["approval_token"] = approval_token(provider, model, "request", spec)
                        with self.assertRaisesRegex(JobError, "xhigh"):
                            self.store.acquire(provider, model, "new-job", 4, "request",
                                               launch_context=spec)
        self.assertEqual(self.store.status()["active_count"], 0)

    def healthy_quota(self, remaining=10.01):
        self.run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"providers": [
            {"provider": "codex", "state": {"stale": False},
             "windows": [{"percentRemaining": remaining}]}]}), "")

    def test_luna_max_and_other_models_are_allowed_above_the_floor(self):
        self.healthy_quota()
        for provider, model, effort in (("openai-codex", "gpt-6-luna", "max"),
                                        ("codex", "gpt-6.1-sol", "max"),
                                        ("claude", "claude-opus-5-5", "xhigh")):
            result = self.store.acquire(provider, model, model, 4,
                                        launch_context={"effort": effort})
            self.assertTrue(result["admitted"])

    def test_jailed_astra_exempts_approval_and_quota_but_not_capacity(self):
        self.run.side_effect = FileNotFoundError()
        jailed = {"route": {"mode": "jail", "runtime": "codex"}, "effort": "xhigh"}
        first = self.store.acquire("codex", "gpt-6-astra", "jail-a", 1, launch_context=jailed)
        second = self.store.acquire("codex", "gpt-6-astra", "jail-b", 1, launch_context=jailed)
        self.assertTrue(first["admitted"])
        self.assertEqual((second["admitted"], second["reason"]), (False, "capacity"))
        self.store.release("jail-a")
        default = self.store.acquire("codex", "default", "jail-default", 1,
                                     launch_context={"route": jailed["route"]})
        self.assertTrue(default["admitted"])
        with self.assertRaisesRegex(JobError, "stale or unreadable"):
            self.store.acquire("codex", "gpt-6-luna", "jailed-luna", 4, launch_context=jailed)

    def test_approval_is_bound_to_exact_task_tuple_and_request(self):
        self.healthy_quota()
        spec = {"route": {"mode": "agent", "runtime": "codex"}, "model": "gpt-6-astra",
                "override": {"effort": "xhigh"}, "task": "Read paper A"}
        spec["approval_token"] = approval_token("codex", "gpt-6-astra", "request", spec)
        admitted = self.store.acquire("codex", "gpt-6-astra", "approved", 4, "request",
                                      launch_context=spec)
        self.assertTrue(admitted["admitted"])
        mutations = [({**spec, "task": "Read paper B"}, "request"),
                     ({**spec, "override": {"effort": "high"}}, "request"),
                     (spec, "different-request")]
        for changed, request in mutations:
            with self.subTest(changed=changed, request=request), self.assertRaisesRegex(JobError, "approval token"):
                self.store.acquire("codex", "gpt-6-astra", "unapproved", 4, request,
                                   launch_context=changed)
        for token in ("", "wrong", "é" * 64, None, 123):
            with self.subTest(token=token), self.assertRaisesRegex(JobError, "approval token"):
                self.store.acquire("codex", "gpt-6-astra", "unapproved", 4, "request",
                                   launch_context={**spec, "approval_token": token})

    def write_override(self, **changes):
        record = {"schema_version": 1, "issued_at": "2026-11-15T00:00:00Z",
                  "expires_at": "2026-11-17T00:00:00Z", "reason": "Approved temporary exception",
                  "rules": {"suspend_codex_quota_floor": True}}
        record.update(changes)
        (self.root / "admission-overrides.json").write_text(json.dumps(record))

    def test_dated_floor_suspension_expires_back_to_the_floor(self):
        self.write_override()
        self.run.side_effect = FileNotFoundError()
        self.assertTrue(self.store.acquire("codex", "gpt-6-luna", "allowed", 4)["admitted"])
        for expires_at in ("2026-11-16T00:00:00Z", "2026-11-15T23:59:59Z"):
            self.write_override(expires_at=expires_at)
            with self.assertRaisesRegex(JobError, "stale or unreadable"):
                self.store.acquire("codex", "gpt-6-luna", "expired", 4)

    def test_codex_only_override_preserves_jail_and_expires(self):
        self.write_override(rules={"codex_only": True})
        with self.assertRaisesRegex(JobError, "Codex-only"):
            self.store.acquire("claude", "claude-sonnet-5-5", "host", 4)
        self.assertTrue(self.store.acquire("claude", "claude-sonnet-5-5", "jailed", 4,
                                          launch_context={"route": {"mode": "jail"}})["admitted"])
        self.healthy_quota()
        self.assertTrue(self.store.acquire("codex", "gpt-6-luna", "codex", 4)["admitted"])
        self.write_override(expires_at="2026-11-16T00:00:00Z", rules={"codex_only": True})
        self.assertTrue(self.store.acquire("claude", "claude-sonnet-5-5", "expired", 4)["admitted"])

    def test_future_and_invalid_overrides_fail_closed(self):
        self.write_override(issued_at="2026-11-16T01:00:00Z")
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6-luna", "future", 4)
        for changes in ({"expires_at": "never"}, {"expires_at": "2026-11-17"},
                        {"expires_at": "2026-11-14T00:00:00Z"},
                        {"rules": {"suspend_codex_quota_floor": "yes"}},
                        {"rules": {"disable_approval": True}}, {"extra": "forbidden"}):
            self.write_override(**changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(JobError, "override file is invalid"):
                self.store.acquire("codex", "gpt-6-luna", "invalid", 4)
        (self.root / "admission-overrides.json").write_text("SECRET")
        with self.assertRaisesRegex(JobError, "override file is unreadable") as raised:
            self.store.acquire("codex", "gpt-6-luna", "invalid", 4)
        self.assertNotIn("SECRET", str(raised.exception))

    def test_override_cannot_disable_astra_approval_or_effort_cap(self):
        self.write_override()
        with self.assertRaisesRegex(JobError, "approval token"):
            self.store.acquire("codex", "gpt-6-astra", "host", 4,
                               launch_context={"effort": "xhigh"})
        with self.assertRaisesRegex(JobError, "xhigh"):
            self.store.acquire("claude", "claude-opus-5-5", "opus", 4,
                               launch_context={"effort": "max"})

    def test_acquired_launch_is_rechecked_before_another_effect(self):
        self.healthy_quota()
        self.store.acquire("codex", "gpt-6-luna", "held", 4)
        self.healthy_quota(10)
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6-luna", "held", 4)
        self.assertEqual(self.store.status()["active_count"], 1)
        # Restoration of accounting for an already running worker remains available.
        self.assertTrue(self.store.acquire("codex", "gpt-6-luna", "held", 4,
                                          bypass_admission=True)["admitted"])

    def test_codex_runtime_cannot_escape_floor_with_a_provider_override(self):
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("custom", "gpt-6-luna", "new-job", 4,
                               launch_context={"route": {"mode": "agent", "runtime": "codex"}})

    def test_ambiguous_quota_json_refuses(self):
        self.run.return_value = subprocess.CompletedProcess([], 0,
            '{"providers":[{"provider":"codex","state":{"stale":true,"stale":false},'
            '"windows":[{"percentRemaining":99}]}]}', "")
        with self.assertRaisesRegex(JobError, "stale or unreadable"):
            self.store.acquire("codex", "gpt-6-luna", "ambiguous", 4)


if __name__ == "__main__":
    unittest.main()
