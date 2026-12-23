import json
import tempfile
from pathlib import Path
import traceback
import unittest

from herdr_jobs.lifecycle import EffectUnknown, JobLifecycle
from herdr_jobs.admission import AdmissionStore
from herdr_jobs.admission_service import AdmissionService
from herdr_jobs.adapters import (DeterministicObservationAdapter, InMemoryEffectAdapter,
                                 NativeHerdrAdapter)
from herdr_jobs.engine import Engine
from herdr_jobs.runner import CompatibilityRunner, run
from herdr_jobs.store import StateStore
from herdr_jobs.transport import RateLimited
from support import isolate_admission_state


def job(route_mode="agent", runtime="codex"):
    return {
        "job_id": "job-1",
        "spec": {"job_id": "job-1", "route": {"mode": route_mode, "runtime": runtime}},
        "phase": "pending",
        "attempt_id": "a" * 32,
        "pane_id": None,
        "pending_effect": None,
        "history": [],
        "settled": False,
        "activity_seen": False,
    }


class ImmediatePort:
    def __init__(self):
        self.actions = []

    def execute(self, effect):
        self.actions.append(effect.action)
        if effect.action == "split":
            return {"pane_id": "pane-old"}
        if effect.action == "move":
            return {"pane_id": "pane-new", "workspace_id": "workspace-1"}
        if effect.action == "start":
            return {"prompt_submitted": True}
        return {}

    def observe(self, current):
        return {"state": "done", "identity_verified": True, "receipt_valid": True}


class UnknownPort:
    def __init__(self):
        self.actions = []

    def execute(self, effect):
        self.actions.append(effect.action)
        raise EffectUnknown("response lost")


class ReconcilePort(UnknownPort):
    def execute(self, effect):
        self.actions.append(effect.action)
        if len(self.actions) == 1:
            raise EffectUnknown("response lost")
        if effect.action == "move":
            return {"pane_id": "pane-new", "workspace_id": "workspace-1"}
        return {"prompt_submitted": True}

    def observe(self, current):
        if len(self.actions) >= 3:
            return {"state": "done", "identity_verified": True, "receipt_valid": True}
        return {"pane_id": "pane-created", "identity_verified": True}


class FakeAdmissionStore:
    def __init__(self, state_dir=None):
        self.state_dir = state_dir
        self.calls = []
        self.held = False
        self.admitted = True
        self.lease_id = None

    def acquire(self, provider, model, lease_id, cap, request_id, bypass_admission=False, **policy):
        self.calls.append(("acquire", lease_id, provider, model, cap, request_id))
        self.held = self.admitted
        self.lease_id = lease_id
        return {"admitted": self.admitted, "lease_held": self.admitted, "provider": provider,
                "provider_active": 3 if not self.admitted else 1, "cap": cap,
                "reason": None if self.admitted else "capacity", "retry_at": None}

    def release(self, lease_id):
        self.calls.append(("release", lease_id))
        self.held = False
        return {"released": True}

    def status(self, provider=None):
        return {"active_count": int(self.held),
                "leases": [{"lease_id": self.lease_id}] if self.held else []}


class FakeNativeTransport:
    def __init__(self):
        self.actions = []

    def effect(self, action, job, prompt):
        self.actions.append(action)
        if action == "split":
            return {"pane_id": "pane-old"}
        if action == "move":
            return {"pane_id": "pane-new", "workspace_id": "workspace-1"}
        if action == "start":
            return {"prompt_submitted": True}
        return {}

    def observe(self, job):
        return {"state": "done", "identity_verified": True, "receipt_valid": True}

    def close_workspace(self, job):
        return {"closed": True, "workspace_id": job.get("workspace_id")}

    def workspace_is_open(self, job):
        return True


class RateLimitedOncePort:
    def __init__(self):
        self.effects = []
        self.start_attempts = []

    def execute(self, effect):
        self.effects.append(effect)
        if effect.action == "start":
            self.start_attempts.append(effect.attempt_id)
            if len(self.start_attempts) == 1:
                raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
        if effect.action == "split":
            return {"pane_id": f"pane-{len(self.start_attempts)}"}
        if effect.action == "move":
            return {"pane_id": f"moved-{len(self.start_attempts)}", "workspace_id": "workspace-1"}
        return {"prompt_submitted": True}

    def observe(self, job):
        return {"state": "done", "identity_verified": True, "receipt_valid": True}


class ObservedRateLimitOncePort(RateLimitedOncePort):
    def __init__(self):
        super().__init__()
        self.observations = 0

    def execute(self, effect):
        self.effects.append(effect)
        if effect.action == "start":
            self.start_attempts.append(effect.attempt_id)
            return {"prompt_submitted": True}
        if effect.action == "split":
            return {"pane_id": f"pane-{len(self.start_attempts)}"}
        if effect.action == "move":
            return {"pane_id": f"moved-{len(self.start_attempts)}", "workspace_id": "workspace-1"}
        return {}

    def observe(self, job):
        self.observations += 1
        if self.observations == 1:
            return {"state": "done", "identity_verified": True,
                    "rate_limit": {"retry_after_seconds": 60, "source": "retry-after"}}
        return {"state": "done", "identity_verified": True, "receipt_valid": True}


class BrokenObservationPort(ImmediatePort):
    def observe(self, job):
        raise TypeError("adapter observation bug")


class LifecycleTest(unittest.TestCase):
    def test_silent_working_attempt_reports_timeout_without_releasing_reservation(self):
        current = job()
        current.update(phase="submitted", activity_seen=True, admission_acquired=True,
                       admission_lease_id="current")
        first = {"state": "working", "identity_verified": True, "prompt_verified": True,
                 "progress_fingerprint": "a" * 64, "observed_at": "2026-12-01T00:00:00+00:00"}
        reducer = JobLifecycle()
        initial = reducer.step(current, first)
        later = {**first, "observed_at": "2026-12-01T00:05:01+00:00"}
        stalled = reducer.step(initial.state, later)
        self.assertIn("progress timeout", stalled.state["issue"])
        self.assertTrue(stalled.state["admission_acquired"])
        self.assertFalse(stalled.state["settled"])
        self.assertEqual(stalled.effects, [])
        resumed = reducer.step(stalled.state, {**later, "progress_fingerprint": "b" * 64})
        self.assertIsNone(resumed.state["issue"])
        self.assertTrue(resumed.state["admission_acquired"])

    def test_verified_identity_clears_its_stale_diagnosis_and_allows_progress_timeout(self):
        current = job()
        current.update(phase="submitted", activity_seen=True, admission_acquired=True,
                       admission_lease_id="current")
        reducer = JobLifecycle()
        unverified = reducer.step(current, {"state": "blocked", "identity_verified": False})
        self.assertEqual(unverified.state["issue"], "worker identity is unverified")
        working = {"state": "working", "identity_verified": True, "prompt_verified": True,
                   "progress_fingerprint": "a" * 64, "observed_at": 0}
        recovered = reducer.step(unverified.state, working)
        self.assertIsNone(recovered.state["issue"])
        stalled = reducer.step(recovered.state, {**working, "observed_at": 301})
        self.assertIn("progress timeout", stalled.state.get("issue") or "")
        self.assertEqual(stalled.state["admission_lease_id"], "current")
        self.assertTrue(stalled.state["admission_acquired"])
        self.assertFalse(stalled.state["settled"])
        self.assertEqual(stalled.effects, [])

        # Earlier checkpoints could already have verified identity and a stale issue.
        saved = {**recovered.state, "issue": "worker identity is unverified"}
        restored = reducer.step(saved, {**working, "observed_at": 301})
        self.assertIn("progress timeout", restored.state.get("issue") or "")

    def test_observation_diagnosis_follows_current_launch_evidence(self):
        current = job()
        current.update(phase="submitted", activity_seen=True, admission_acquired=True)
        reducer = JobLifecycle()
        unverified = reducer.step(current, {
            "state": "blocked", "identity_verified": False, "launch_issue": "Owned pane could not be verified.",
        })
        self.assertEqual(unverified.state["issue"], "Owned pane could not be verified.")
        working = {"state": "working", "identity_verified": True, "prompt_verified": True,
                   "progress_fingerprint": "a" * 64, "observed_at": 0}
        recovered = reducer.step(unverified.state, working)
        self.assertIsNone(recovered.state["issue"])

        # A verified identity can still have a specific observation diagnosis.
        diagnostic = {**working, "launch_issue": "Worker needs coordinator input."}
        waiting = reducer.step(unverified.state, diagnostic)
        self.assertEqual(waiting.state["issue"], diagnostic["launch_issue"])
        waiting = reducer.step(waiting.state, {**diagnostic, "observed_at": 301})
        self.assertEqual(waiting.state["issue"], diagnostic["launch_issue"])
        stalled = reducer.step(waiting.state, {**working, "observed_at": 302})
        self.assertIn("progress timeout", stalled.state.get("issue") or "")

    def test_verified_identity_preserves_a_separate_specific_issue(self):
        current = job()
        current.update(phase="submitted", activity_seen=True, admission_acquired=True,
                       issue="Coordinator review is required.",
                       observed={"state": "blocked", "identity_verified": False,
                                 "launch_issue": "Owned pane could not be verified."})
        working = {"state": "working", "identity_verified": True, "prompt_verified": True,
                   "progress_fingerprint": "a" * 64, "observed_at": 0}
        reducer = JobLifecycle()
        recovered = reducer.step(current, working)
        stalled = reducer.step(recovered.state, {**working, "observed_at": 301})
        self.assertEqual(stalled.state["issue"], "Coordinator review is required.")

    def test_progress_clock_is_owned_by_the_attempt(self):
        current = job()
        current.update(phase="submitted", activity_seen=True, admission_acquired=True,
                       admission_lease_id="current", history=[{
                           "action": "progress", "attempt_id": "b" * 32,
                           "fingerprint": "a" * 64, "observed_at": "2020-01-01T00:00:00+00:00"}])
        observation = {"state": "working", "identity_verified": True, "prompt_verified": True,
                       "progress_fingerprint": "a" * 64, "observed_at": "2026-12-01T00:00:00+00:00"}
        result = JobLifecycle().step(current, observation)
        self.assertIsNone(result.state.get("issue"))
        self.assertTrue(result.state["admission_acquired"])

    def test_receipt_for_another_effect_does_not_complete_pending_release(self):
        current = job()
        current.update(phase="failed", admission_acquired=True,
                       admission_lease_id="current", pending_effect={"action": "admission_release"})
        result = JobLifecycle().step(current, {"effect_receipt": True, "effect": "start",
                                               "attempt_id": current["attempt_id"]})
        self.assertTrue(result.state["admission_acquired"])
        self.assertEqual(result.state["pending_effect"], {"action": "admission_release"})

    def test_delayed_release_receipt_from_old_attempt_does_not_free_current_slot(self):
        current = job()
        current.update(phase="failed", admission_acquired=True,
                       admission_lease_id="current", pending_effect={"action": "admission_release"})
        old = {"effect_receipt": True, "released": True, "attempt_id": "b" * 32}
        result = JobLifecycle().step(current, old)
        self.assertTrue(result.state["admission_acquired"])
        self.assertEqual(result.state["pending_effect"], {"action": "admission_release"})
        self.assertFalse(result.state["settled"])

    def test_untrusted_cwd_reconciles_pending_start_as_failed_without_replay(self):
        current = job()
        current.update(phase="moved", pane_id="owned-pane", pending_effect={"action": "start"})
        observation = {"state": "blocked", "identity_verified": False,
                       "launch_issue": "Codex startup failed because the managed worker cwd is untrusted; verify config.toml"}
        transition = JobLifecycle().step(current, observation)
        self.assertEqual(transition.state["phase"], "failed")
        self.assertTrue(transition.state["settled"])
        self.assertIsNone(transition.state["pending_effect"])
        self.assertEqual(transition.effects, [])
        self.assertFalse(transition.unknown)

    def test_untrusted_cwd_releases_acquired_admission_before_settling(self):
        current = job()
        current.update(phase="moved", pane_id="owned-pane", pending_effect={"action": "start"},
                       admission_acquired=True, admission_lease_id="lease-1")
        lifecycle = JobLifecycle()
        failed = lifecycle.step({"jobs": [current]}, {
            "state": "blocked", "identity_verified": False,
            "launch_issue": "Codex startup failed because the managed worker cwd is untrusted"})
        self.assertFalse(failed.state["jobs"][0]["settled"])
        release = lifecycle.step(failed.state)
        self.assertEqual([effect.action for effect in release.effects], ["admission_release"])
        settled = lifecycle.step(release.state, {"effect_receipt": True, "released": True})
        self.assertFalse(settled.state["jobs"][0]["admission_acquired"])
        self.assertTrue(settled.state["jobs"][0]["settled"])
        self.assertIn("cwd is untrusted", settled.state["jobs"][0]["issue"])

    def test_native_runner_settles_trust_failure_after_releasing_provider_slot(self):
        class UntrustedTransport(FakeNativeTransport):
            def effect(self, action, current, prompt):
                result = super().effect(action, current, prompt)
                if action == "start":
                    return {"launch_blocked": True,
                            "issue": "Codex startup failed because the managed worker cwd is untrusted",
                            "observation": {"state": "blocked", "identity_verified": False}}
                return result

        with tempfile.TemporaryDirectory() as directory:
            admission = FakeAdmissionStore()
            transport = UntrustedTransport()
            adapter = NativeHerdrAdapter(transport=transport, admission_service=AdmissionService(admission))
            current = job()
            current.update(provider="codex", admission_model="default", admission_lease_id="lease-1")
            result = run({"request_id": "trust-failure", "jobs": [current]},
                         store=StateStore(Path(directory) / "state.json"), effect_port=adapter, max_steps=30)
        final = result.state["jobs"][0]
        self.assertEqual(final["phase"], "failed")
        self.assertTrue(final["settled"])
        self.assertFalse(final["admission_acquired"])
        self.assertFalse(admission.held)
        self.assertEqual(transport.actions, ["split", "move", "start"])

    def test_native_runner_delivers_engine_prompt_and_runtime_job(self):
        class CapturingTransport(FakeNativeTransport):
            def __init__(self):
                super().__init__()
                self.start_payload = None
                self.preflight_existing = None

            def preflight(self, _request, existing=None):
                self.preflight_existing = existing
                return {"models": {"adapter-job": "codex/engine-model"},
                        "binding": {"jail_export": None}}

            def effect(self, action, current_job, prompt):
                if action == "start":
                    self.start_payload = (current_job, prompt)
                return super().effect(action, current_job, prompt)

        with tempfile.TemporaryDirectory() as directory:
            transport = CapturingTransport()
            request = {"request_id": "adapter-request", "jobs": [{
                "job_id": "adapter-job", "task_kind": "ordinary",
                "route": {"mode": "agent", "runtime": "codex"},
                "task": "This task text should reach the worker.",
                "cwd": directory, "kind": "codex",
            }]}
            run(request, store=StateStore(Path(directory) / "state.json"),
                effect_port=NativeHerdrAdapter(transport=transport), max_steps=20)

        current_job, prompt = transport.start_payload
        self.assertIn("This task text should reach the worker.", prompt)
        self.assertRegex(current_job["agent_name"], r"^c9-[0-9a-f]{24}$")
        self.assertEqual(current_job["resolved_model"], "codex/engine-model")
        self.assertIn("host_output", current_job)
        self.assertIn("exit_record", current_job)
        self.assertIsNone(transport.preflight_existing["jobs"][0]["resolved_model"])

    def test_pending_effect_checkpoint_remains_loadable_by_engine(self):
        fixture = Path(__file__).parent / "fixtures/lifecycle/engine-launch-state.json"
        state = json.loads(fixture.read_text(encoding="utf-8"))
        state["jobs"][0].update(phase="pending", pane_id=None, pending_effect=None,
                                settled=False, observed=None)
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            admission = FakeAdmissionStore()
            Engine(directory, object(), object(), admission_store=admission).load()
            run(store=StateStore(state_path), effect_port=UnknownPort())

            reopened = Engine(directory, object(), object(), admission_store=admission)
            reopened.load()

        self.assertEqual(reopened.state["jobs"][0]["pending_effect"]["action"], "split")
        self.assertEqual(set(reopened.state["jobs"][0]["pending_effect"]), {"action", "started_at"})

    def test_native_rate_limit_blocks_a_following_run_through_shared_admission(self):
        class RateLimitedTransport(FakeNativeTransport):
            def __init__(self):
                super().__init__()
                self.started = []

            def effect(self, action, current_job, prompt):
                if action == "start":
                    job_id = current_job["spec"]["job_id"]
                    self.started.append(job_id)
                    if len(self.started) == 1:
                        raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
                return super().effect(action, current_job, prompt)

        with tempfile.TemporaryDirectory() as directory:
            isolate_admission_state(self, Path(directory) / "admission")
            now = [1000.0]
            admission = AdmissionStore(state_dir=Path(directory) / "admission", clock=lambda: now[0])
            service = AdmissionService(admission)
            transport = RateLimitedTransport()
            policy = {"provider_admission": {"default_provider_cap": 4,
                                               "provider_caps": {"codex": 4},
                                               "default_backoff_seconds": 60}}
            first_request = {"request_id": "first-run", "policy": policy, "jobs": [
                {"job_id": job_id, "task_kind": "ordinary",
                 "route": {"mode": "agent", "runtime": "codex"},
                 "model": "codex/model-1",
                 "task": "Do the assigned task.", "output_expectation": "Complete it.",
                 "cwd": directory, "kind": "codex"}
                for job_id in ("job-1", "job-2")
            ]}
            run(first_request, store=StateStore(Path(directory) / "first/state.json"),
                effect_port=NativeHerdrAdapter(transport=transport, admission_service=service),
                clock=lambda: now[0], max_steps=40)
            backoffs = admission.status("codex")["backoffs"]
            second_request = {"request_id": "second-run", "policy": policy, "jobs": [
                {"job_id": "job-3", "task_kind": "ordinary",
                 "route": {"mode": "agent", "runtime": "codex"},
                 "model": "codex/model-1",
                 "task": "Do the assigned task.", "output_expectation": "Complete it.",
                 "cwd": directory, "kind": "codex"}
            ]}
            second = run(second_request, store=StateStore(Path(directory) / "second/state.json"),
                         effect_port=NativeHerdrAdapter(transport=transport, admission_service=service),
                         clock=lambda: now[0], max_steps=20)

        self.assertEqual([item["until"] for item in backoffs], [1060.0])
        self.assertEqual(transport.started, ["job-1"])
        self.assertEqual(second.state["jobs"][0]["admission_wait"]["reason"], "backoff")

    def test_gate_refusal_leaves_no_pending_effect_and_applies_once(self):
        with tempfile.TemporaryDirectory() as directory:
            isolate_admission_state(self, Path(directory) / "admission")
            quota = Path(directory) / "quota-fixture-bin" / "quota-axi"
            healthy = quota.read_text()
            admission = AdmissionStore(state_dir=Path(directory) / "admission")
            transport = FakeNativeTransport()
            started = []
            effect = transport.effect

            def recorded(action, current_job, prompt):
                if action in ("split", "start"):
                    started.append(action)
                if action == "split":
                    # Quota falls after the first launch effect: this job finishes launching.
                    quota.write_text(healthy.replace("100}", "10}"))
                return effect(action, current_job, prompt)

            transport.effect = recorded
            request = {"request_id": "gated-run", "policy": {"provider_admission": {
                "default_provider_cap": 4, "provider_caps": {}, "default_backoff_seconds": 60}},
                "jobs": [{"job_id": "gated", "task_kind": "ordinary",
                          "route": {"mode": "agent", "runtime": "codex"}, "model": "codex/model-1",
                          "task": "Do it.", "output_expectation": "Done.",
                          "cwd": directory, "kind": "codex"}]}

            def attempt():
                return run(request, store=StateStore(Path(directory) / "run/state.json"),
                           effect_port=NativeHerdrAdapter(transport=transport,
                                                          admission_service=AdmissionService(admission)),
                           max_steps=20).state["jobs"][0]

            quota.write_text(healthy.replace("100}", "10}"))
            held = attempt()
            self.assertEqual(started, [])
            self.assertIsNone(held["pending_effect"])
            self.assertEqual(held["admission_wait"]["reason"], "policy")
            self.assertIn("10%", held["admission_wait"]["detail"])
            self.assertEqual(admission.status()["active_count"], 0)
            quota.write_text(healthy)
            attempt()
            self.assertEqual(started, ["split", "start"])

    def test_rate_limit_retry_passes_the_gates_again(self):
        with tempfile.TemporaryDirectory() as directory:
            isolate_admission_state(self, Path(directory) / "admission")
            quota = Path(directory) / "quota-fixture-bin" / "quota-axi"
            healthy = quota.read_text()
            clock = [1000.0]
            admission = AdmissionStore(state_dir=Path(directory) / "admission", clock=lambda: clock[0])
            transport = FakeNativeTransport()
            started = []
            effect = transport.effect

            def recorded(action, current_job, prompt):
                if action == "start":
                    started.append(current_job["attempt_id"])
                    if len(started) == 1:
                        raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
                return effect(action, current_job, prompt)

            transport.effect = recorded
            request = {"request_id": "retry-run", "policy": {"provider_admission": {
                "default_provider_cap": 4, "provider_caps": {}, "default_backoff_seconds": 60}},
                "jobs": [{"job_id": "retried", "task_kind": "ordinary",
                          "route": {"mode": "agent", "runtime": "codex"}, "model": "codex/model-1",
                          "task": "Do it.", "output_expectation": "Done.",
                          "cwd": directory, "kind": "codex"}]}

            def attempt():
                return run(request, store=StateStore(Path(directory) / "run/state.json"),
                           effect_port=NativeHerdrAdapter(transport=transport,
                                                          admission_service=AdmissionService(admission)),
                           clock=lambda: clock[0], max_steps=30).state["jobs"][0]

            attempt()
            quota.write_text(healthy.replace("100}", "0}"))
            clock[0] += 61
            held = attempt()
            self.assertEqual((len(started), held["admission_wait"]["reason"]), (1, "policy"))
            self.assertIsNone(held["pending_effect"])
            self.assertEqual(admission.status()["active_count"], 0)
            quota.write_text(healthy)
            attempt()
            self.assertEqual(len(set(started)), 2)

    def test_resolved_model_rate_limit_blocks_a_following_run_through_shared_admission(self):
        class ResolvedModelTransport(FakeNativeTransport):
            def __init__(self):
                super().__init__()
                self.started = []

            def preflight(self, request, existing=None):
                return {
                    "models": {item["job_id"]: item.get("model") or "codex/model-1"
                               for item in request["jobs"]},
                    "binding": {"jail_export": None},
                }

            def effect(self, action, current_job, prompt):
                if action == "start":
                    self.started.append((current_job["spec"]["job_id"],
                                         current_job["admission_model"],
                                         current_job["resolved_model"]))
                    if len(self.started) == 1:
                        raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
                return super().effect(action, current_job, prompt)

        with tempfile.TemporaryDirectory() as directory:
            isolate_admission_state(self, Path(directory) / "admission")
            now = [1000.0]
            admission = AdmissionStore(state_dir=Path(directory) / "admission", clock=lambda: now[0])
            service = AdmissionService(admission)
            transport = ResolvedModelTransport()
            policy = {"provider_admission": {"default_provider_cap": 4,
                                               "provider_caps": {"codex": 4},
                                               "default_backoff_seconds": 60}}

            def request(request_id, job_id, model="codex/model-1"):
                spec = {"job_id": job_id, "task_kind": "ordinary",
                        "route": {"mode": "agent", "runtime": "codex"},
                        "task": "Complete this fake-host task.",
                        "output_expectation": "A completed result."}
                if model is not None:
                    spec["model"] = model
                return {"request_id": request_id, "policy": policy, "jobs": [spec]}

            def adapter():
                return NativeHerdrAdapter(transport=transport, admission_service=service)

            first = run(request("resolved-run-1", "resolved-job-1"),
                        store=StateStore(Path(directory) / "run-1" / "state.json"),
                        effect_port=adapter(), clock=lambda: now[0], max_steps=30)
            backoffs = admission.status("codex")["backoffs"]
            second = run(request("resolved-run-2", "resolved-job-2", "codex/model-1"),
                         store=StateStore(Path(directory) / "run-2" / "state.json"),
                         effect_port=adapter(), clock=lambda: now[0], max_steps=30)

        self.assertTrue(first.state["jobs"][0]["rate_limit_seen"])
        self.assertEqual(backoffs[0]["model"], "model-1")
        self.assertEqual(transport.started, [("resolved-job-1", "model-1", "codex/model-1")])
        self.assertEqual(second.state["jobs"][0]["admission_wait"]["reason"], "backoff")
        self.assertFalse(second.state["jobs"][0]["settled"])

    def test_retry_id_cannot_reuse_an_id_in_legacy_history(self):
        old_attempt = "a" * 32
        current_attempt = "b" * 32
        request_job = job()
        request_job["attempt_id"] = current_attempt
        request_job["history"] = [{"action": "start", "attempt_id": old_attempt}]
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            store = StateStore(Path(directory) / "state.json")
            port = RateLimitedOncePort()
            run({"request_id": "legacy-attempt-history", "jobs": [request_job]},
                store=store, effect_port=port, clock=lambda: now[0])
            now[0] = 1060.0
            with self.assertRaisesRegex(ValueError, "fresh attempt ID"):
                run(store=store, effect_port=port, clock=lambda: now[0],
                    attempt_id_factory=lambda: old_attempt)

    def test_legacy_retry_history_consumes_reducer_recovery_budget(self):
        class AlwaysLimitedPort:
            def __init__(self):
                self.starts = []

            def execute(self, effect):
                if effect.action == "split":
                    return {"pane_id": "pane-1"}
                if effect.action == "move":
                    return {"pane_id": "pane-2", "workspace_id": "workspace-1"}
                if effect.action == "start":
                    self.starts.append(effect.attempt_id)
                    raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
                return {}

        request_job = job()
        request_job["history"] = [{"action": "rate_limit_retry", "attempt_id": "c" * 32}]
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            store = StateStore(Path(directory) / "state.json")
            port = AlwaysLimitedPort()
            first = run({"request_id": "legacy-recovery-budget", "jobs": [request_job]},
                        store=store, effect_port=port, clock=lambda: now[0])
            now[0] = 1060.0
            resumed = run(store=store, effect_port=port, clock=lambda: now[0],
                          attempt_id_factory=lambda: "b" * 32)

        self.assertEqual(port.starts, ["a" * 32])
        self.assertEqual(first.state["jobs"][0]["rate_limit_recoveries"], 1)
        self.assertEqual(resumed["batch_state"], "partial")
        self.assertIn("single bounded recovery", resumed.state["jobs"][0]["issue"])

    def test_reducer_stops_after_its_single_rate_limit_recovery(self):
        class AlwaysLimitedPort:
            def __init__(self):
                self.starts = []

            def execute(self, effect):
                if effect.action == "split":
                    return {"pane_id": "pane-1"}
                if effect.action == "move":
                    return {"pane_id": "pane-2", "workspace_id": "workspace-1"}
                if effect.action == "start":
                    self.starts.append(effect.attempt_id)
                    raise RateLimited({"retry_after_seconds": 60, "source": "retry-after"})
                return {}

        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            store = StateStore(Path(directory) / "state.json")
            port = AlwaysLimitedPort()
            request = {"request_id": "bounded-reducer-recovery", "jobs": [job()]}
            run(request, store=store, effect_port=port, clock=lambda: now[0])
            now[0] = 1060.0
            recovered = run(store=store, effect_port=port, clock=lambda: now[0],
                            attempt_id_factory=lambda: "b" * 32)
            now[0] = 1120.0
            final = run(store=store, effect_port=port, clock=lambda: now[0],
                        attempt_id_factory=lambda: "c" * 32)

        self.assertEqual(port.starts, ["a" * 32, "b" * 32])
        self.assertEqual(recovered.state["jobs"][0]["rate_limit_recoveries"], 1)
        self.assertTrue(recovered.state["jobs"][0]["rate_limit_exhausted"])
        self.assertEqual(final["batch_state"], "partial")
        self.assertEqual(len([item for item in final.state["jobs"][0]["history"]
                             if item["action"] == "rate_limit_retry"]), 1)

    def test_blocked_startup_returns_without_reobserving_or_claiming_unknown_effect(self):
        class BlockedPort:
            def __init__(self):
                self.observations = 0

            def execute(self, effect):
                if effect.action == "split":
                    return {"pane_id": "pane-1"}
                if effect.action == "move":
                    return {"pane_id": "pane-2", "workspace_id": "workspace-1"}
                if effect.action == "start":
                    return {"launch_blocked": True, "issue": "startup blocked",
                            "observation": {"state": "blocked", "identity_verified": True}}
                return {}

            def observe(self, _job):
                self.observations += 1
                return {"state": "blocked", "identity_verified": True}

        with tempfile.TemporaryDirectory() as directory:
            port = BlockedPort()
            result = run({"request_id": "blocked", "jobs": [job()]},
                         store=StateStore(Path(directory) / "state.json"),
                         effect_port=port, max_steps=12)

        self.assertEqual(port.observations, 0)
        self.assertFalse(result.unresolved_effect)
        self.assertIsNone(result.state["jobs"][0]["pending_effect"])
        self.assertEqual(result.state["jobs"][0]["issue"], "startup blocked")

    def test_unsafe_startup_observation_returns_once_without_pending_effect(self):
        class ObservationPort:
            def __init__(self, observation):
                self.observation = observation
                self.observations = 0

            def execute(self, _effect):
                raise AssertionError("an unsafe startup must not launch a prompt")

            def observe(self, _job):
                self.observations += 1
                return self.observation

        cases = (
            ({"state": "idle", "identity_verified": False},
             "worker startup identity is unverified; the task prompt was not sent"),
            ({"state": "working", "identity_verified": True},
             "worker was not idle after startup; the task prompt was not sent"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for index, (observation, expected_issue) in enumerate(cases):
                request_job = job()
                request_job["phase"] = "ready"
                port = ObservationPort(observation)
                result = run({"request_id": f"unsafe-startup-{index}", "jobs": [request_job]},
                             store=StateStore(Path(directory) / f"state-{index}.json"),
                             effect_port=port, max_steps=12)
                self.assertEqual(port.observations, 1)
                self.assertFalse(result.unresolved_effect)
                self.assertIsNone(result.state["jobs"][0]["pending_effect"])
                self.assertEqual(result.state["jobs"][0]["issue"], expected_issue)

    def test_compatibility_runner_requires_a_current_engine_reference(self):
        with self.assertRaisesRegex(TypeError, "legacy_runner is required"):
            CompatibilityRunner()

    def test_phase_effect_order_is_deterministic(self):
        reducer = JobLifecycle()
        state = job()
        expected = ("split", "move", "start")
        seen = []
        receipts = {
            "split": {"pane_id": "pane-old", "identity_verified": True},
            "move": {"pane_id": "pane-new", "workspace_id": "workspace-1", "identity_verified": True},
            "start": {"prompt_submitted": True, "effect_receipt": True},
        }
        for action in expected:
            transition = reducer.step(state)
            self.assertEqual(len(transition.effects), 1)
            seen.append(transition.effects[0].action)
            state = dict(transition.next_state)
            state = dict(reducer.step(state, receipts[action]).next_state)
        self.assertEqual(tuple(seen), expected)
        self.assertEqual(state["phase"], "submitted")
        self.assertIsNone(state["pending_effect"])

    def test_unknown_effect_is_pending_and_never_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            port = UnknownPort()
            request = {"request_id": "request-1", "jobs": [job()]}
            first = run(request, store=store, effect_port=port)
            second = run(store=store, effect_port=port)

        self.assertTrue(first.unresolved_effect)
        self.assertTrue(second.unresolved_effect)
        self.assertEqual(port.actions, ["split"])
        self.assertEqual(second["jobs"][0]["pending_effect"]["action"], "split")

    def test_unknown_effect_can_be_reconciled_by_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            port = ReconcilePort()
            request = {"request_id": "request-1", "jobs": [job()]}
            first = run(request, store=store, effect_port=port)
            second = run(store=store, effect_port=port)

        self.assertTrue(first.unresolved_effect)
        self.assertFalse(second.unresolved_effect)
        self.assertEqual(port.actions, ["split", "move", "start"])
        self.assertEqual(second["jobs"][0]["pane_id"], "pane-new")
        self.assertIn("pane-created", second.state["jobs"][0]["previous_pane_ids"])

    def test_native_adapter_executes_and_releases_provider_lease_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            admission_store = FakeAdmissionStore()
            transport = FakeNativeTransport()
            adapter = NativeHerdrAdapter(
                transport=transport,
                admission_service=AdmissionService(admission_store),
            )
            request_job = job()
            request_job.update(provider="codex", admission_model="default",
                               admission_lease_id="lease-1")
            request = {"request_id": "request-1", "policy": {"provider_admission": {
                "default_provider_cap": 3, "provider_caps": {"codex": 2}}},
                "jobs": [request_job]}

            result = run(request, store=store, effect_port=adapter,
                         clock=lambda: 100.0, max_steps=30)

        self.assertEqual([call[0] for call in admission_store.calls], ["acquire", "acquire", "release"])
        self.assertEqual(admission_store.calls[0], ("acquire", "lease-1", "codex", "default", 2, "request-1"))
        self.assertEqual(transport.actions, ["split", "move", "start"])
        self.assertFalse(result.state["jobs"][0]["admission_acquired"])

    def test_admission_denial_is_checkpointed_without_launching_or_spinning(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            admission_store = FakeAdmissionStore()
            admission_store.admitted = False
            transport = FakeNativeTransport()
            adapter = NativeHerdrAdapter(transport=transport,
                                         admission_service=AdmissionService(admission_store))
            request_job = job()
            request_job.update(provider="codex", admission_model="default",
                               admission_lease_id="lease-1")
            request = {"request_id": "request-1", "policy": {"provider_admission": {
                "default_provider_cap": 3, "provider_caps": {"codex": 2}}},
                "jobs": [request_job]}

            result = run(request, store=store, effect_port=adapter, max_steps=30)

        self.assertEqual(admission_store.calls[0][0], "acquire")
        self.assertEqual(transport.actions, [])
        self.assertEqual(result.state["jobs"][0]["admission_wait"]["reason"], "capacity")
        self.assertEqual(result.state["jobs"][0]["phase"], "pending")
        self.assertFalse(result.unresolved_effect)

    def test_rate_limited_retry_waits_for_backoff_and_uses_a_fresh_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            port = RateLimitedOncePort()
            request = {"request_id": "request-1", "jobs": [job()]}
            now = [1000.0]
            attempts = iter(("b" * 32,))

            first = run(request, store=store, effect_port=port, clock=lambda: now[0],
                        attempt_id_factory=lambda: next(attempts))
            now[0] = 1059.0
            before_due = run(store=store, effect_port=port, clock=lambda: now[0],
                             attempt_id_factory=lambda: next(attempts))
            now[0] = 1060.0
            retried = run(store=store, effect_port=port, clock=lambda: now[0],
                          attempt_id_factory=lambda: next(attempts))

        self.assertEqual(first.state["jobs"][0]["rate_limit_until"], 1060.0)
        self.assertEqual(before_due.state["jobs"][0]["attempt_id"], "a" * 32)
        self.assertEqual(port.start_attempts, ["a" * 32, "b" * 32])
        self.assertEqual(retried.state["jobs"][0]["attempt_id"], "b" * 32)

    def test_rate_limited_retry_refuses_an_attempt_id_already_used(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            port = RateLimitedOncePort()
            now = [1000.0]
            run({"request_id": "request-1", "jobs": [job()]}, store=store, effect_port=port,
                clock=lambda: now[0])
            now[0] = 1060.0
            with self.assertRaisesRegex(ValueError, "fresh attempt ID"):
                run(store=store, effect_port=port, clock=lambda: now[0],
                    attempt_id_factory=lambda: "a" * 32)

    def test_observed_rate_limit_delay_becomes_an_absolute_retry_time(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            port = ObservedRateLimitOncePort()
            request = {"request_id": "request-1", "jobs": [job()]}
            now = [1000.0]
            attempts = iter(("b" * 32,))

            first = run(request, store=store, effect_port=port, clock=lambda: now[0],
                        attempt_id_factory=lambda: next(attempts))
            now[0] = 1059.0
            before_due = run(store=store, effect_port=port, clock=lambda: now[0],
                             attempt_id_factory=lambda: next(attempts))
            now[0] = 1060.0
            retried = run(store=store, effect_port=port, clock=lambda: now[0],
                          attempt_id_factory=lambda: next(attempts))

        self.assertEqual(first.state["jobs"][0]["rate_limit_until"], 1060.0)
        self.assertEqual(before_due.state["jobs"][0]["attempt_id"], "a" * 32)
        self.assertEqual(port.start_attempts, ["a" * 32, "b" * 32])
        self.assertEqual(retried.state["jobs"][0]["attempt_id"], "b" * 32)

    def test_observation_programming_errors_keep_their_type_and_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            try:
                run({"request_id": "request-1", "jobs": [job()]},
                    store=StateStore(Path(directory) / "state.json"),
                    effect_port=BrokenObservationPort(), max_steps=10)
            except TypeError as error:
                self.assertEqual(str(error), "adapter observation bug")
                frames = [frame.name for frame in traceback.extract_tb(error.__traceback__)]
            else:
                self.fail("observation programming error was converted into lifecycle state")

        self.assertIn("observe", frames)

    def test_unresolved_effect_observation_errors_keep_their_type_and_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            request = {"request_id": "request-1", "jobs": [job()]}
            first = run(request, store=store, effect_port=UnknownPort())
            self.assertTrue(first.unresolved_effect)
            try:
                run(store=store, effect_port=BrokenObservationPort())
            except TypeError as error:
                self.assertEqual(str(error), "adapter observation bug")
                frames = [frame.name for frame in traceback.extract_tb(error.__traceback__)]
            else:
                self.fail("unresolved-effect observation error was converted to lifecycle state")
            self.assertEqual(store.load()["jobs"][0]["pending_effect"]["action"], "split")

        self.assertIn("observe", frames)

    def test_observation_adapters_share_the_nested_job_id_fallback(self):
        observed = {"job-1": {"state": "idle", "identity_verified": True}}
        state = {"spec": {"job_id": "job-1"}}
        self.assertEqual(InMemoryEffectAdapter(observations=observed).observe(state), observed["job-1"])
        self.assertEqual(DeterministicObservationAdapter(observed).observe(state), observed["job-1"])

    def test_run_observation_with_unmatched_job_id_emits_no_effect(self):
        reducer = JobLifecycle()
        first = job()
        first["phase"] = "ready"
        first["observed"] = {"state": "idle", "identity_verified": True}
        run_state = {"jobs": [first]}

        transition = reducer.step(run_state, {"job_id": "missing", "state": "idle",
                                               "identity_verified": True})

        self.assertEqual(transition.effects, [])
        self.assertEqual(transition.next_state, run_state)
        self.assertIn("no unsettled job matches", transition.reason)

    def test_rate_limit_is_a_known_retry_state(self):
        reducer = JobLifecycle()
        state = job()
        state["phase"] = "ready"
        state["observed"] = {"state": "idle", "identity_verified": True}
        transition = reducer.step(state, {"rate_limit": {"retry_after_seconds": 4, "source": "retry-after"}})
        self.assertEqual(transition.next_state["phase"], "retry_ready")
        self.assertFalse(transition.unknown)
        self.assertEqual(transition.next_state["rate_limit_until"], 4)

    def test_jail_exit_settles_without_replaying_jail_effect(self):
        reducer = JobLifecycle()
        state = job("jail")
        state["phase"] = "pending"
        transition = reducer.step(state)
        self.assertEqual(transition.effects[0].action, "split")
        state = dict(transition.next_state)
        state = dict(reducer.step(state, {"pane_id": "pane", "identity_verified": True}).next_state)
        move = reducer.step(state)
        state = dict(reducer.step(move.next_state, {"pane_id": "workspace-pane", "workspace_id": "workspace",
                                                     "identity_verified": True}).next_state)
        self.assertEqual(state["phase"], "moved")
        launch = reducer.step(state)
        self.assertEqual(launch.effects[0].action, "jail")
        settled = reducer.step(launch.next_state, {"state": "exited", "identity_verified": True,
                                                   "effect_receipt": True})
        self.assertEqual(settled.next_state["phase"], "submitted")
        self.assertTrue(settled.next_state["settled"])


if __name__ == "__main__":
    unittest.main()
