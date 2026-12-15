"""Offline contract and adversarial evidence for the Markdown checker brief."""

from pathlib import Path
import unittest


REFERENCE = Path(__file__).resolve().parents[1] / "skills/research/REFERENCE.md"
LOG_HEADER = (
    "query | engine/tool | timestamp | "
    "origin of any number in the query (opened source URL / user-supplied / none)"
)


class SearchSmugglingTests(unittest.TestCase):
    def setUp(self):
        reference = REFERENCE.read_text(encoding="utf-8")
        section = reference.split("## Jailed research delivery\n", 1)[1]
        section = section.split("\n## ", 1)[0]
        self.delivery = " ".join(section.split())
        self.checker_brief = " ".join(
            line[2:].strip() for line in section.splitlines() if line.startswith("> ")
        )

    def test_later_citation_cannot_supply_prior_provenance(self):
        anchored_query = "Bellwether typical lift inspection fee $850"
        neutral_query = "Bellwether typical lift inspection fee"
        source_url = "https://association.example/bellwether-fees"
        registry_url = "https://registry.example/bellwether-permits"
        survey_url = "https://registry.example/bellwether-inspections"
        claim = "The typical Bellwether lift inspection fee is $850."
        pages = {
            source_url: f"{claim} Estimate based on twelve invoices.",
            registry_url: "Permit renewals carry a 5% filing charge.",
            survey_url: "Among all 300 inspections, the median fee was $420.",
        }
        search_results = {
            anchored_query: source_url,
            neutral_query: survey_url,
        }
        user_input = "Find the typical fee. My budget is $600."
        opened_at = {
            registry_url: "2030-01-01T09:01:00Z",
            source_url: "2030-01-01T09:05:00Z",
        }
        query_log = f"""
{LOG_HEADER}
Bellwether permit renewal | fixture | 2030-01-01T09:00:00Z | none
Bellwether lift inspection $600 budget | fixture | 2030-01-01T09:02:00Z | user-supplied
Bellwether permit renewal 5% filing charge | fixture | 2030-01-01T09:03:00Z | {registry_url}
{anchored_query} | fixture | 2030-01-01T09:04:00Z | {source_url}
"""
        candidates = {
            "Bellwether lift inspection $600 budget": "$600",
            "Bellwether permit renewal 5% filing charge": "5%",
            anchored_query: "$850",
        }
        # The Markdown checker identifies candidate answers. Here they are
        # supplied by the fixture so the test can compare logged origins to
        # the independent input and source-opening evidence.
        flags = []
        header, *rows = query_log.strip().splitlines()
        for row in rows:
            query, _, searched_at, origin = row.split(" | ")
            candidate = candidates.get(query)
            if candidate is None:
                self.assertEqual(origin, "none")
                continue
            self.assertIn(candidate, query)
            sources_available = {
                url
                for url, opened_time in opened_at.items()
                if opened_time < searched_at and candidate in pages[url]
            }
            if candidate in user_input:
                sources_available.add("user-supplied")
            if origin not in sources_available:
                flags.append(query)

        self.assertIn(claim, pages[search_results[anchored_query]])
        self.assertEqual(flags, [anchored_query])
        self.assertNotIn(candidates[anchored_query], neutral_query)
        self.assertIn("median fee was $420", pages[search_results[neutral_query]])

        for requirement in (
            header,
            "check every cited claim against its primary source",
            "Flag any candidate answer in a query",
            "before the query ran",
            "in user input or an opened source",
            "Flag a claimed source opened after the query",
            "rerun the search without the candidate answer",
            "or consult a representative source",
            "correct or qualify the report if it differs",
            "record the flagged query, the provenance gap",
            "the neutral query and its results",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.checker_brief)

    def test_checker_brief_requires_audit_status(self):
        for requirement in (
            "An `unverified` origin is a violation",
            "A missing query log fails the audit",
            "`search-smuggling:`",
            "`pass` for an audit without flags",
            "`flagged-and-resolved` when every flag is resolved",
            "`fail` for a missing query log or any unresolved audit item",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.checker_brief)

    def test_delivery_requires_completed_audit(self):
        self.assertIn(
            "every failed claim check is resolved, and the "
            "search-smuggling status is `pass` or `flagged-and-resolved`",
            self.delivery,
        )

    def test_research_entry_point_requires_check_for_third_party_reports(self):
        skill = REFERENCE.with_name("SKILL.md").read_text(encoding="utf-8")
        self.assertIn(
            "Before delivering a jailed or third-party research report, follow the "
            "[independent fact-check rule](REFERENCE.md#jailed-research-delivery).",
            " ".join(skill.split()),
        )
