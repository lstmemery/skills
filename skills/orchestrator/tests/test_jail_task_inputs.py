"""Launch-time jail input checks read the brief's jail-preflight inventory, not its prose."""

import json
from pathlib import Path, PurePosixPath
import sys
import unittest


PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.records import JobError, validate_jail_task_inputs  # noqa: E402


HOST = Path("/host/pii-jail")
EXPORTS = ((HOST / "build/ctx", PurePosixPath("/ctx")), (HOST / "work", PurePosixPath("/work")))
# Worker-visible: /ctx/inputs/data.md and /work/brief.md.
CONTEXT = [{"path": str(HOST / "build/ctx/inputs/data.md")}, {"path": str(HOST / "work/brief.md")}]


def brief(prose, **groups):
    inventory = {"schema": 1, "artifact_paths": ["report.md"],
                 "production_inputs": ["inputs/data.md"], "test_inputs": ["/work/brief.md"],
                 "fixture_inputs": ["/ctx/inputs/data.md"], "prior_inputs": []}
    inventory.update(groups)
    return f"{prose}\n\n```json jail-preflight\n{json.dumps(inventory, indent=2)}\n```\n"


class JailTaskInputsTest(unittest.TestCase):
    def check(self, task):
        validate_jail_task_inputs(task, CONTEXT, EXPORTS)

    def assertRefused(self, task, pattern):
        with self.assertRaisesRegex(JobError, pattern):
            self.check(task)

    def test_prose_that_used_to_be_refused_is_accepted(self):
        for line in ("The bundle is read-only on /ctx; write only under /work.",
                     "Do not read /etc/shadow.",
                     "Read /ctx/inputs/ before starting.",
                     "Read /ctx/inputs/data.md and write /work/out/report.md.",
                     "Please read /ctx/inputs/data.md first."):
            with self.subTest(line=line):
                self.check(brief(line))

    def test_relative_spellings_in_prose_are_not_refused(self):
        for line in ("Read ./x before starting.", "Read ~/x before starting.",
                     "Read undeclared.md first."):
            with self.subTest(line=line):
                self.check(brief(line))

    def test_undeclared_inventory_input_is_refused_whatever_the_prose_says(self):
        for line, path in (("The brief is at /work/missing-brief.md.", "/work/missing-brief.md"),
                           ("Inputs: /work/undeclared.md - read it first.", "/work/undeclared.md"),
                           ("Start with the notes.", "/etc/shadow")):
            with self.subTest(path=path):
                self.assertRefused(brief(line, production_inputs=[path]),
                                   f"worker input {path} is not a readable declared jail context path")

    def test_bundle_relative_inventory_input_resolves_under_ctx(self):
        self.check(brief("Read the data.", prior_inputs=["inputs/data.md"]))
        self.assertRefused(brief("Read the notes.", prior_inputs=["undeclared.md"]),
                           "worker input /ctx/undeclared.md is not")
        self.assertRefused(brief("Read the brief.", prior_inputs=["brief.md"]),
                           "worker input /ctx/brief.md is not")

    def test_every_group_is_checked(self):
        for group in ("production_inputs", "test_inputs", "fixture_inputs", "prior_inputs"):
            with self.subTest(group=group):
                self.assertRefused(brief("Go.", **{group: ["/work/brief.md", "/work/missing.md"]}),
                                   "worker input /work/missing.md is not")

    def test_non_file_inventory_paths_are_refused_as_invalid(self):
        for path in ("./x", "/ctx/inputs/", "/ctx/../work/brief.md", "/work//brief.md", "", 7):
            with self.subTest(path=path):
                self.assertRefused(brief("Go.", prior_inputs=[path]), "invalid prior input path")

    def test_task_without_inventory_is_refused_with_the_template_pointer(self):
        self.assertRefused("Please read /ctx/inputs/data.md first.",
                           r"needs a valid worker input inventory: .*exactly one ```json "
                           r"jail-preflight.*templates/jail-task-brief.md")

    def test_malformed_inventory_is_refused(self):
        self.assertRefused(brief("Go.", test_inputs=[]), "at least one test input")
        self.assertRefused(brief("Go.", prior_inputs="inputs/data.md"), "prior_inputs must be an array")
        self.assertRefused(brief("Go.") + brief("Again."), "exactly one")


if __name__ == "__main__":
    unittest.main()
