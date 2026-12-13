"""Offline replay of the research query-log handoff contract."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIELDS = (
    "query | engine/tool | timestamp | origin of any number in the query "
    "(opened source URL / user-supplied / none)"
)


class ResearchQueryLogTest(unittest.TestCase):
    def test_synthetic_run_replays_every_search_and_provenance(self):
        # These calls and results are synthetic. The test uses no network.
        searches = [
            ("solar panel recycling", "search", "2026-01-01T10:00:00Z"),
            ("solar panel recycling 2024", "search", "2026-01-01T10:01:00Z"),
            ("solar panel recycling 2024 50 percent", "search",
             "2026-01-01T10:02:00Z"),
        ]
        evidence_file = """Evidence rows:
recycling | https://example.org/report | synthetic passage | 2026-01-01 | PRIMARY | opened

Query log:
query | engine/tool | timestamp | origin of any number in the query (opened source URL / user-supplied / none)
solar panel recycling | search | 2026-01-01T10:00:00Z | none
solar panel recycling 2024 | search | 2026-01-01T10:01:00Z | 2024: user-supplied
solar panel recycling 2024 50 percent | search | 2026-01-01T10:02:00Z | 2024: user-supplied; 50: https://example.org/report
"""
        lines = evidence_file.splitlines()
        header = lines.index(FIELDS)
        rows = [tuple(part.strip() for part in line.split(" | "))
                for line in lines[header + 1:]]
        self.assertEqual([row[:3] for row in rows], searches)
        self.assertEqual([row[3] for row in rows], [
            "none", "2024: user-supplied",
            "2024: user-supplied; 50: https://example.org/report",
        ])
        self.assertIn("Evidence rows:", evidence_file)

    def test_contracts_require_log_in_handoff_and_jail_output(self):
        evidence = (ROOT / "skills/research/EVIDENCE.md").read_text()
        focused = (ROOT / "skills/research/REFERENCE.md").read_text()
        deep = (ROOT / "skills/deep-research/REFERENCE.md").read_text()
        jail = (ROOT / "skills/orchestrator/references/jail-routing.md").read_text()
        self.assertIn(FIELDS, evidence)
        self.assertTrue(evidence.rstrip().endswith(
            "the evidence rows so the coordinator can inspect the search history."))
        for contract in (focused, deep, jail):
            self.assertIn("query log", " ".join(contract.split()))
        self.assertIn("/work/out/<run-id>-*", jail)
        self.assertIn("/work/out/.runs/<run-id>/result.json", jail)
        self.assertIn("sha256", jail)


if __name__ == "__main__":
    unittest.main()
