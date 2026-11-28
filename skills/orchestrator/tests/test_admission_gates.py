"""Launch policy behavior through the shared admission boundary."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.admission import AdmissionStore
from herdr_jobs.admission_gates import JAIL_DEFAULT_MODEL, QuotaProbe, approval_token, launch_context, preview_token
from herdr_jobs.model_ladder import load_ladder
from herdr_jobs.records import JobError


class AdmissionGatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=PACKAGE / "tests")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = AdmissionStore(self.root, clock=lambda: 1794787200.0)
        self.quota = {"providers": [{"provider": "codex", "state": {"status": "fresh", "stale": False},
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
        healthy = {"status": "fresh", "stale": False}
        for field, value in (("state", {**healthy, "stale": True}), ("state", {}),
                             ("state", {"stale": False}), ("state", {"status": "fresh"}),
                             ("state", {**healthy, "error": "failed"}),
                             *(("state", {**healthy, "status": status}) for status in
                               ("stale", "unavailable", "auth_required", "rate_limited", "error", "unknown")),
                             ("windows", []), ("windows", [{}]),
                             ("windows", [{"percentRemaining": 90}, {"percentRemaining": None}]),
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

    ASTRA_NAMES = ("gpt-6-astra", "gpt-6.2-astra", "GPT-6.2-Astra", "GPT-6.2 Astra",
                   "openai-codex/gpt-6.2-astra", "github-copilot/gpt-6.2-astra",
                   "openrouter/openai/gpt-6.2-astra", "gpt-6.2-astra-2026-11-20", "gpt-7-astra",
                   "Astra", "astra-latest", "Astra 6.2", "GPT_6.2_ASTRA", "gpt-6.2-astra/",
                   "gpt-6.2-astra/high", "openai-codex/gpt-6.2-astra/latest", "google/project-astra")

    def test_every_host_astra_name_requires_approval(self):
        self.healthy_quota()
        for name in self.ASTRA_NAMES:
            spec = {"route": {"mode": "agent", "runtime": "codex"}, "override": {"effort": "xhigh"}}
            for model, context in ((name, spec), ("opaque-catalog-id", {**spec, "model": name}),
                                   ("opaque-catalog-id", {**spec, "override": {"model": name, "effort": "high"}})):
                with self.subTest(name=name, model=model), self.assertRaisesRegex(JobError, "approval token"):
                    self.store.acquire("codex", model, "host", 4, "request", launch_context=context)
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_every_astra_in_the_ladder_is_gated_on_the_host(self):
        self.healthy_quota()
        levels = load_ladder(PACKAGE / "model-ladder.csv")
        astra = {choice["model"] for level in levels.values() for choice in level.values()
                 if "astra" in choice["model"]}
        self.assertTrue(astra)
        for model in astra | {JAIL_DEFAULT_MODEL}:
            spec = {"route": {"mode": "agent", "runtime": "codex"}, "model": model,
                    "override": {"effort": "high"}}
            with self.subTest(model=model), self.assertRaisesRegex(JobError, "approval token"):
                self.store.acquire("codex", model, "host", 4, "request", launch_context=spec)
            self.assertRegex(preview_token("codex", model, "request", spec), r"^[0-9a-f]{64}$")

    def test_approval_for_one_astra_version_never_admits_another(self):
        self.healthy_quota()
        spec = {"route": {"mode": "agent", "runtime": "codex"}, "model": "GPT-6.2 Astra",
                "override": {"effort": "xhigh"}}
        spec["astra_approval"] = preview_token("codex", "GPT-6.2 Astra", "request", spec)
        with self.assertRaisesRegex(JobError, "approval token"):
            self.store.acquire("codex", "gpt-6-astra", "wrong", 4, "request", launch_context=spec)
        self.assertTrue(self.store.acquire("codex", "gpt-6.2-astra", "right", 4, "request",
                                           launch_context=spec)["admitted"])

    def test_unversioned_astra_alias_cannot_be_approved(self):
        self.healthy_quota()
        for name in ("Astra", "astra-latest", "gpt-6.2-astra-latest", "gpt-6-astra-preview",
                     "gpt-6.2-astra:max", "gpt-6.2-astra high", "gpt-6.2-astra-2026", "gpt-6.2-astra/"):
            spec = {"effort": "xhigh"}
            self.assertIsNone(preview_token("codex", name, "request", spec))
            spec["astra_approval"] = approval_token("codex", name, "request", spec)
            with self.subTest(name=name), self.assertRaisesRegex(JobError, "exact version"):
                self.store.acquire("codex", name, "alias", 4, "request", launch_context=spec)

    def test_unrelated_names_are_not_the_family(self):
        self.healthy_quota()
        for provider, model, effort in (("openrouter", "octopus-v4", "max"), ("openrouter", "mastra-coder", "high"),
                                        ("opencode-go", "castrato-7b", "max"), ("codex", "gpt-6.2-astrazeneca", "max"),
                                        ("openrouter", "solar-pro", "max"), ("openrouter", "console-7b", "max")):
            with self.subTest(model=model):
                self.assertIsNone(preview_token(provider, model, "request", {"effort": effort}))
                self.assertTrue(self.store.acquire(provider, model, model, 4,
                                                   launch_context={"effort": effort})["admitted"])

    def test_approved_host_astra_still_obeys_the_floor(self):
        spec = {"route": {"mode": "agent", "runtime": "codex"}, "override": {"effort": "xhigh"}}
        spec["astra_approval"] = preview_token("codex", "gpt-6.2-astra", "request", spec)
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6.2-astra", "approved", 4, "request", launch_context=spec)
        self.healthy_quota()
        self.assertTrue(self.store.acquire("codex", "gpt-6.2-astra", "approved", 4, "request",
                                           launch_context=spec)["admitted"])

    def test_jail_exemption_needs_an_exact_version(self):
        jailed = {"route": {"mode": "jail", "runtime": "codex"}, "effort": "xhigh"}
        for model in ("gpt-6.2-astra-latest", "gpt-6.2-astra:x", "gpt-6.2-astra-2026"):
            with self.subTest(model=model), self.assertRaisesRegex(JobError, "10%"):
                self.store.acquire("codex", model, "moving", 4, launch_context=jailed)

    def test_approval_is_bound_to_one_run_directory(self):
        self.healthy_quota()
        spec = {"route": {"mode": "agent", "runtime": "codex"}, "override": {"effort": "xhigh"}}
        spec["astra_approval"] = preview_token("codex", "gpt-6.2-astra", "request", launch_context(spec, "/runs/a"))
        with self.assertRaisesRegex(JobError, "approval token"):
            self.store.acquire("codex", "gpt-6.2-astra", "replay", 4, "request",
                               launch_context=launch_context(spec, "/runs/b"))
        self.assertTrue(self.store.acquire("codex", "gpt-6.2-astra", "first", 4, "request",
                                           launch_context=launch_context(spec, "/runs/a"))["admitted"])

    def test_provider_prefix_is_not_an_effort_suffix(self):
        for model in ("anthropic-max/claude-opus-5-5", "claude-max/claude-opus-5-5", "ultra/claude-opus-5-5"):
            with self.subTest(model=model):
                self.assertTrue(self.store.acquire("claude", model, model, 4,
                                                   launch_context={"effort": "xhigh"})["admitted"])
                with self.assertRaisesRegex(JobError, "xhigh"):
                    self.store.acquire("claude", model + ":max", "suffix", 4, launch_context={"effort": "xhigh"})

    def test_healthy_reading_expires_but_a_failed_one_does_not(self):
        self.healthy_quota(90)
        probe = QuotaProbe()
        probe()
        probe.expire()
        self.healthy_quota(5)
        for _ in range(2):
            with self.assertRaisesRegex(JobError, "10%"):
                probe()
            probe.expire()
        self.assertEqual(self.run.call_count, 2)

    def test_quota_probe_reads_once_within_the_remaining_budget(self):
        probe = QuotaProbe(SimpleNamespace(remaining=lambda: 4.0))
        for lease in ("a", "b", "c"):
            with self.assertRaisesRegex(JobError, "10%"):
                self.store.acquire("codex", "gpt-6-luna", lease, 4, quota_probe=probe)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.kwargs["timeout"], 2.0)
        with self.assertRaises(JobError):
            QuotaProbe(SimpleNamespace(remaining=lambda: 60.0))()
        self.assertEqual(self.run.call_args.kwargs["timeout"], 10)

    def test_frontier_effort_above_xhigh_or_implicit_refuses_everywhere(self):
        for model, provider in (("gpt-6-astra", "codex"), ("gpt-6.2-astra", "codex"),
                                ("us.anthropic.claude-opus-5-5-v1:0", "amazon-bedrock"),
                                ("Claude Opus 5.5", "github-copilot"), ("opusplan", "claude"),
                                ("claude-opus-5-5/max", "claude"), ("qwen3.8-27b-claude-opus-distill", "llama-local"),
                                ("claude-opus-5-5", "claude"),
                                ("anthropic/claude-opus-5-5", "claude"), ("opus", "claude"),
                                ("gpt-6.2-sol", "codex"), ("gpt-6.1-sol", "codex"),
                                ("openai-codex/gpt-6.2-sol", "openai-codex"), ("gpt-6.2-sol/max", "codex")):
            for mode in ("agent", "jail"):
                for effort in ("max", "auto", None):
                    with self.subTest(model=model, mode=mode, effort=effort):
                        spec = {"route": {"mode": mode}, "effort": effort}
                        spec["astra_approval"] = approval_token(provider, model, "request", spec)
                        with self.assertRaisesRegex(JobError, "xhigh"):
                            self.store.acquire(provider, model, "new-job", 4, "request",
                                               launch_context=spec)
        self.assertEqual(self.store.status()["active_count"], 0)

    def healthy_quota(self, remaining=10.01):
        self.run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"providers": [
            {"provider": "codex", "state": {"status": "fresh", "stale": False},
             "windows": [{"percentRemaining": remaining}]}]}), "")

    def test_luna_max_and_other_models_are_allowed_above_the_floor(self):
        self.healthy_quota()
        for provider, model, effort in (("openai-codex", "gpt-6-luna", "max"),
                                        ("codex", "gpt-6.2-sol", "xhigh"),
                                        ("claude", "claude-opus-5-5", "xhigh")):
            result = self.store.acquire(provider, model, model, 4,
                                        launch_context={"effort": effort})
            self.assertTrue(result["admitted"])

    def test_jailed_astra_exempts_approval_and_quota_but_not_capacity(self):
        self.run.side_effect = FileNotFoundError()
        jailed = {"route": {"mode": "jail", "runtime": "codex"}, "effort": "xhigh"}
        for model in ("gpt-6-astra", "gpt-6.2-astra"):
            first = self.store.acquire("codex", model, "jail-a", 1, launch_context=jailed)
            second = self.store.acquire("codex", model, "jail-b", 1, launch_context=jailed)
            self.assertTrue(first["admitted"])
            self.assertEqual((second["admitted"], second["reason"]), (False, "capacity"))
            self.store.release("jail-a")
        default = self.store.acquire("codex", "default", "jail-default", 1,
                                     launch_context={"route": jailed["route"]})
        self.assertTrue(default["admitted"])
        with self.assertRaisesRegex(JobError, "stale or unreadable"):
            self.store.acquire("codex", "gpt-6-luna", "jailed-luna", 4, launch_context=jailed)
        # A family resemblance is enough to refuse, never enough to exempt.
        with self.assertRaisesRegex(JobError, "stale or unreadable"):
            self.store.acquire("codex", "gpt-6-luna", "renamed", 4,
                               launch_context={**jailed, "model": "gpt-6.2-astra"})

    def test_approval_is_bound_to_exact_task_tuple_and_request(self):
        self.healthy_quota()
        spec = {"route": {"mode": "agent", "runtime": "codex"}, "model": "gpt-6-astra",
                "override": {"effort": "xhigh"}, "task": "Read paper A"}
        spec["astra_approval"] = approval_token("codex", "gpt-6-astra", "request", spec)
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
                                   launch_context={**spec, "astra_approval": token})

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
        with self.assertRaisesRegex(JobError, "xhigh"):
            self.store.acquire("codex", "gpt-6.2-sol", "sol", 4,
                               launch_context={"effort": "max"})

    def test_gates_apply_until_the_job_has_launched(self):
        self.healthy_quota()
        self.store.acquire("codex", "gpt-6-luna", "held", 4)
        self.healthy_quota(10)
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6-luna", "held", 4)
        self.assertEqual(self.store.status()["active_count"], 1)
        self.assertTrue(self.store.acquire("codex", "gpt-6-luna", "held", 4, launched=True)["admitted"])
        # Restoration of accounting for an already running worker remains available.
        self.assertTrue(self.store.acquire("codex", "gpt-6-luna", "held", 4,
                                          bypass_admission=True)["admitted"])

    def test_codex_runtime_cannot_escape_floor_with_a_provider_override(self):
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("custom", "gpt-6-luna", "new-job", 4,
                               launch_context={"route": {"mode": "agent", "runtime": "codex"}})

    def test_codex_pool_aliases_cannot_escape_the_floor(self):
        for provider, model, runtime in (("openai-codex", "gpt-6-luna", "pi"),
                                         ("openai", "gpt-6-luna", "openai"),
                                         ("claude", "openai-codex/gpt-6-luna", "omp")):
            with self.subTest(provider=provider, model=model), self.assertRaisesRegex(JobError, "10%"):
                self.store.acquire(provider, model, "alias", 4,
                                   launch_context={"route": {"mode": "agent", "runtime": runtime}})

    def test_release_frees_the_slot_but_not_the_gate(self):
        self.healthy_quota()
        self.store.acquire("codex", "gpt-6-luna", "held", 1)
        self.store.release("held")
        self.healthy_quota(10)
        with self.assertRaisesRegex(JobError, "10%"):
            self.store.acquire("codex", "gpt-6-luna", "next", 1)
        self.assertEqual(self.store.status()["active_count"], 0)

    def test_ambiguous_quota_json_refuses(self):
        self.run.return_value = subprocess.CompletedProcess([], 0,
            '{"providers":[{"provider":"codex","state":{"stale":true,"stale":false},'
            '"windows":[{"percentRemaining":99}]}]}', "")
        with self.assertRaisesRegex(JobError, "stale or unreadable"):
            self.store.acquire("codex", "gpt-6-luna", "ambiguous", 4)


if __name__ == "__main__":
    unittest.main()
