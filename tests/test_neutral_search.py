"""Offline checks for the shared neutral search guidance."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def section(document, heading):
    body = document.partition(f"\n## {heading}\n")[2].partition("\n## ")[0]
    return " ".join(body.split())


class NeutralSearchTests(unittest.TestCase):
    def test_guidance_precedes_sources_and_covers_provenance(self):
        evidence = (ROOT / "skills/research/EVIDENCE.md").read_text()
        headings = [
            line for line in evidence.splitlines() if line.startswith("## ")
        ]
        self.assertEqual(
            headings[:2], ["## Search before guessing", "## Sources and records"]
        )
        search = section(evidence, "Search before guessing")
        for phrase in (
            "source-finding queries without candidate values",
            "candidate value only to check a figure already seen in an opened "
            "source or given by the user",
            "Fixed inputs such as a requested year or model number can narrow "
            "the search",
            "Record the origin of each number",
            "representative source",
            "Treat matching pages as discovery leads",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, search)

    def test_single_lookup_loads_contract_before_searching(self):
        research = (ROOT / "skills/research/SKILL.md").read_text()
        routes = section(research, "Choose the path")
        single_lookup = routes.split("**Single lookup:**", 1)[1].split(
            "**Focused investigation:**", 1
        )[0]
        self.assertIn(
            "read [EVIDENCE.md](EVIDENCE.md) before searching", single_lookup
        )
        self.assertIn(
            "Keep evidence and any search records with the answer", single_lookup
        )
        self.assertIn(
            "requires an evidence artifact, keep the full evidence and search records there",
            single_lookup,
        )

    def test_focused_investigation_loads_contract_in_gathering_step(self):
        research = (ROOT / "skills/research/SKILL.md").read_text()
        investigation = section(research, "Focused investigation")
        gather = investigation.split("**Gather.**", 1)[1].split(
            "**Synthesize and check.**", 1
        )[0]
        self.assertTrue(
            gather.strip().startswith(
                "Read [EVIDENCE.md](EVIDENCE.md) before searching for sources"
            )
        )

    def test_deep_research_loads_contract_before_gathering(self):
        deep = (ROOT / "skills/deep-research/SKILL.md").read_text()
        scope = section(deep, "Scope and decompose")
        self.assertIn(
            "[research evidence contract](../research/EVIDENCE.md)", scope
        )
        self.assertIn("read it before gathering", scope)

    def test_shopping_applies_local_guidance_before_either_path_searches(self):
        shopping = (ROOT / "skills/shopping/SKILL.md").read_text()
        scope = section(shopping, "Scope and route")
        guidance = scope.split("- **Focused query:**", 1)[0]
        for phrase in (
            "Before searching on either path",
            "[research evidence contract](../research/EVIDENCE.md) when available",
            "source-finding queries without candidate prices, fees, or other estimates",
            "candidate value only to check a figure already seen in an opened source "
            "or given by the user",
            "Include fixed inputs such as model numbers and pack counts",
            "representative source",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, guidance)

        self.assertIn("every submitted query with its engine or tool, timestamp", scope)
        self.assertIn("the origin of each number", scope)
        self.assertIn("A focused query can keep these records inline", scope)
        self.assertIn(
            "keep the search history with the run metadata in `run.json`", scope
        )


if __name__ == "__main__":
    unittest.main()
