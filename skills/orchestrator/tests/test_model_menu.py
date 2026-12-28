"""The model menu: default, named choices, pins and the retired ladder fields."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from support import ladder_policy_bytes
from herdr_jobs.model_ladder import native_arguments
from herdr_jobs.model_menu import load_menu
from herdr_jobs.records import JobError, prepare
from herdr_jobs.routing_decision import validate_decision
from herdr_jobs.telemetry import task_telemetry

MENU = {
    "sol": ("gpt-6.2-sol", "high", "codex", "openai-codex"),
    "luna": ("gpt-6-luna", "max", "codex", "openai-codex"),
    "sonnet": ("claude-sonnet-5-6", "medium", "claude", "claude-bridge"),
    "opus": ("claude-opus-5-6", "high", "claude", "claude-bridge"),
    "astra": ("gpt-6.3-astra", "high", "codex", "openai-codex"),
}
HEADER = "name,model,effort,harness,provider,use\n"


class ModelMenuTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "task.md").write_text("Summarize the supplied notes.")
        self.policy = PACKAGE / "launch-policy.json"

    def request(self, **values):
        job = {"job_id": "job", "name": "Job", "task_kind": "ordinary", "task_file": "task.md",
               "cwd": str(self.root), "output_expectation": "Summary", "writes_repository": False, **values}
        manifest = self.root / "request.json"
        manifest.write_text(json.dumps({"schema_version": 1, "request_id": "menu", "jobs": [job]}))
        return prepare(manifest, self.policy)

    def resolved(self, **values):
        request = self.request(**values)
        return validate_decision(request["jobs"][0], request["policy"])["resolved"]

    def pin(self, **pins):
        return {"instruction": "Matt's pin.", **pins}

    def test_unassigned_job_uses_the_sol_default(self):
        request = self.request()
        spec = request["jobs"][0]
        decision = validate_decision(spec, request["policy"])
        self.assertEqual(decision["resolved"], {"runtime": "pi", "provider": "codex",
                                                "model": "gpt-6.2-sol", "effort": "high"})
        self.assertEqual((decision["choice"], decision["level"], decision["pins"]), ("sol", None, {}))
        self.assertEqual(decision["csv_sha256"], request["policy"]["model_menu"]["sha256"])
        route = task_telemetry(spec, spec["model"], spec["provider"])["route"]
        self.assertEqual((route["lane"], route["choice"], route["effort"]), ("model_menu", "sol", "high"))

    def test_each_choice_resolves_to_its_exact_tuple_without_prior_evidence(self):
        for name, (model, effort, provider, native) in MENU.items():
            with self.subTest(name=name):
                spec = self.request(model_choice=name)["jobs"][0]
                self.assertEqual((spec["model"], spec["override"]["effort"], spec["provider"], spec["kind"]),
                                 (model, effort, provider, "pi"))
                self.assertEqual(native_arguments(spec["model_route"]),
                                 ["--provider", native, "--model", model, "--thinking", effort])

    def test_pins_narrow_the_menu_and_never_reach_astra_unnamed(self):
        for pins, expected in (
            ({"provider": "claude"}, ("pi", "claude-sonnet-5-6", "medium")),
            ({"runtime": "claude"}, ("claude-code", "claude-sonnet-5-6", "medium")),
            ({"runtime": "codex"}, ("codex", "gpt-6.2-sol", "high")),
            ({"effort": "medium"}, ("pi", "gpt-6.2-sol", "medium")),
            ({"model": "claude-opus-5-6", "effort": "xhigh"}, ("pi", "claude-opus-5-6", "xhigh")),
        ):
            with self.subTest(pins=pins):
                got = self.resolved(override=self.pin(**pins))
                self.assertEqual((got["runtime"], got["model"], got["effort"]), expected)
        policy = json.loads(self.policy.read_text())
        policy["model_menu"]["csv"] = "menu.csv"
        (self.root / "menu.csv").write_text(
            HEADER + "opus,claude-opus-5-6,high,pi,claude,Default\nastra,gpt-6.3-astra,high,pi,codex,Approval\n")
        policy["model_menu"]["default"] = "opus"
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps(policy))
        with self.assertRaisesRegex(JobError, "no model menu entry"):
            self.request(override=self.pin(provider="codex"))

    def test_choice_combines_with_effort_and_cli_but_not_a_conflicting_pin(self):
        got = self.resolved(model_choice="opus", override=self.pin(runtime="claude", effort="xhigh"))
        self.assertEqual(got, {"runtime": "claude-code", "provider": "claude",
                               "model": "claude-opus-5-6", "effort": "xhigh"})
        with self.assertRaisesRegex(JobError, "conflicts with the user's pins"):
            self.request(model_choice="opus", override=self.pin(provider="codex"))
        full = self.pin(runtime="pi", provider="codex", model="gpt-6.2-sol", effort="high")
        with self.assertRaisesRegex(JobError, "conflicts with the user's pins"):
            self.request(model_choice="opus", override=full)

    def test_unknown_choices_retired_fields_and_jail_jobs_hold(self):
        with self.assertRaisesRegex(JobError, "not on the menu: sol, luna"):
            self.request(model_choice="terra")
        for field in ({"model_level": 4}, {"model_fallback": {}}, {"escalation": {}}):
            with self.subTest(field=field), self.assertRaisesRegex(JobError, "ladder is retired"):
                self.request(**field)
        with self.assertRaisesRegex(JobError, "jail route"):
            self.request(task_kind="deep_research", model_choice="opus")

    def test_legacy_ladder_policy_still_loads_but_has_no_choices(self):
        self.policy = self.root / "policy.json"
        self.policy.write_bytes(ladder_policy_bytes())
        self.assertEqual(self.request()["jobs"][0]["model_route"]["level"], 1)
        with self.assertRaisesRegex(JobError, "requires a model_menu"):
            self.request(model_choice="sol")
        policy = json.loads(self.policy.read_text())
        policy["model_menu"] = {"csv": "model-menu.csv", "default": "sol"}
        self.policy.write_text(json.dumps(policy))
        with self.assertRaisesRegex(JobError, "not both"):
            self.request()

    def test_malformed_menus_are_rejected(self):
        row = "sol,gpt-6.2-sol,high,pi,codex,Default\n"
        for data, default in (("name,model\nsol,x\n", "sol"), (HEADER + row + row, "sol"), (HEADER + row, "opus"),
                              (HEADER + "sol,gpt-6.2-sol,high,pi,codex\n", "sol"),
                              (HEADER + "sol, gpt-6.2-sol,high,pi,codex,Default\n", "sol"),
                              (HEADER + "sol,gpt-6.2-sol,high,codex,claude,Default\n", "sol"),
                              (HEADER + "astra,gpt-6.3-astra,high,pi,codex,Default\n", "astra")):
            with self.subTest(data=data), self.assertRaises(JobError):
                load_menu(data.encode(), default)

    def test_preview_command_lists_the_default_first(self):
        script = [sys.executable, str(PACKAGE / "scripts/model-route.py")]
        listed = subprocess.run(script, capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual([line.split(":")[0] for line in listed], list(MENU))
        chosen = json.loads(subprocess.run([*script, "--choice", "luna"], capture_output=True,
                                           text=True, check=True).stdout)
        self.assertEqual(chosen["model"], "gpt-6-luna")
        self.assertEqual(subprocess.run([*script, "--choice", "terra"], capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
