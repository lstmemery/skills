from pathlib import Path
import csv
import unittest


PACKAGE = Path(__file__).resolve().parents[1]


class LadderPreferencesTest(unittest.TestCase):
    def test_named_luna_preference_and_level_four_fallback(self):
        preferences = (PACKAGE / "PREFERENCES.md").read_text()
        luna_guidance = next(
            paragraph for paragraph in preferences.split("\n- ")
            if paragraph.startswith('"Luna agents"')
        )
        guidance = " ".join(luna_guidance.split())

        self.assertIn("Codex `gpt-6-luna` at max effort", guidance)
        with (PACKAGE / "model-ladder.csv").open(newline="") as stream:
            level_four = next(row for row in csv.DictReader(stream) if row["level"] == "4")
        self.assertEqual(level_four["fallback_model"], "claude-sonnet-5-5")
        self.assertEqual(level_four["fallback_effort"], "high")
        self.assertNotIn("opencode-go", guidance.lower())
        self.assertNotIn("opencode go", guidance.lower())


if __name__ == "__main__":
    unittest.main()
