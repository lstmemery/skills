"""Offline checks for the shared neutral search guidance."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class NeutralSearchTests(unittest.TestCase):
    def test_guidance_precedes_sources_and_covers_provenance(self):
        evidence = (ROOT / "skills/research/EVIDENCE.md").read_text()
        search = evidence.split("## Search before guessing\n", 1)[1].split(
            "## Sources and records", 1
        )[0]
        for phrase in (
            "without a candidate value",
            "already seen in an opened source or given\nby the user",
            "record where that figure came from",
            "representative source",
            "Matching pages alone are not\nrepresentative evidence",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, search)

    def test_consumers_link_to_shared_contract(self):
        for skill, link in (
            ("research", "(EVIDENCE.md)"),
            ("deep-research", "(../research/EVIDENCE.md)"),
            ("shopping", "(../research/EVIDENCE.md)"),
        ):
            with self.subTest(skill=skill):
                self.assertIn(link, (ROOT / "skills" / skill / "SKILL.md").read_text())


if __name__ == "__main__":
    unittest.main()
