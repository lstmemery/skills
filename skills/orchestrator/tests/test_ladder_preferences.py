"""Named Luna requests stay pinned after Luna max leaves the ladder."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from herdr_jobs.records import prepare


class LadderPreferencesTest(unittest.TestCase):
    def test_named_luna_preference_remains_pinned_outside_ladder(self):
        preferences = (PACKAGE / "PREFERENCES.md").read_text()
        luna_guidance = next(
            paragraph for paragraph in preferences.split("\n- ")
            if paragraph.startswith('"Luna agents"')
        )
        guidance = " ".join(luna_guidance.split())
        self.assertIn("Codex `gpt-6-luna` at max effort", guidance)
        self.assertIn("pinned independently of the integer ladder", guidance)
        self.assertIn("Never translate this request into Terra medium or a Claude fallback", guidance)

    def test_named_luna_max_request_remains_explicit_outside_ladder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "task.md").write_text("Summarize the supplied notes.")
            override = {
                "instruction": "Use Luna agents: Codex running Luna max.",
                "runtime": "codex", "provider": "codex",
                "model": "gpt-6-luna", "effort": "max",
            }
            manifest = root / "request.json"
            manifest.write_text(json.dumps({
                "schema_version": 1, "request_id": "named-luna",
                "jobs": [{
                    "job_id": "summary", "name": "Summary", "task_kind": "ordinary",
                    "task_file": "task.md", "cwd": directory,
                    "output_expectation": "Summary", "writes_repository": False,
                    "override": override,
                }],
            }))
            job = prepare(manifest, PACKAGE / "launch-policy.json")["jobs"][0]
            self.assertEqual(job["route_decision"]["pins"], {
                "runtime": "codex", "provider": "codex",
                "model": "gpt-6-luna", "effort": "max",
            })
            self.assertEqual(job["route_decision"]["resolved"], job["route_decision"]["pins"])
            self.assertIsNone(job["route_decision"]["level"])
            self.assertNotIn("model_route", job)


if __name__ == "__main__":
    unittest.main()
