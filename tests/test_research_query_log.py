"""Exercise the research evidence handoff with offline search and source tools."""

from datetime import datetime, timedelta, timezone
from itertools import count
from pathlib import Path
import json
import os
import re
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
JAIL_TEMPLATE = ROOT / "skills/orchestrator/templates/jail-task-brief.md"
EVIDENCE_COLUMNS = (
    "claim | URL or supplied source path | exact quote or number | "
    "retrieved_at | source_role | status"
)
QUERY_COLUMNS = (
    "query | engine/tool | timestamp | origin of any number in the query "
    "(opened source URL / user-supplied / none)"
)
TOOL = "offline-search"
USER_YEAR = "2024"
SOURCE = "https://municipality.example/permit-fee-survey"
PASSAGE = f"In {USER_YEAR}, the median permit fee was $123 across the municipalities surveyed."
DISCOVERY = "municipal permit fees official dataset"
YEAR_QUERY = f"municipal permit fees survey {USER_YEAR}"
EMPTY_QUERY = "municipal permit fee administrative records"


def research_brief():
    return JAIL_TEMPLATE.read_text(encoding="utf-8").replace("{{run-id}}", "sample")


def inventory(brief):
    block = re.search(r"^```json jail-preflight\n(.*?)^```$", brief, re.M | re.S)
    return json.loads(block[1])


def section(content, heading):
    return content.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


class OfflineResearchTools:
    """Capture requests and outcomes without receiving any worker provenance."""

    def __init__(self, trace_path):
        self.trace_path = trace_path
        self.trace_path.write_text("", encoding="utf-8")

    def record(self, **event):
        with self.trace_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")

    def search(self, query, timestamp):
        if query == DISCOVERY:
            self.record(query=query, tool=TOOL, timestamp=timestamp, outcome="timeout")
            raise TimeoutError("Offline fixture timed out.")
        urls = [SOURCE] if query == YEAR_QUERY else []
        self.record(query=query, tool=TOOL, timestamp=timestamp,
                    outcome="found" if urls else "empty", urls=urls)
        return urls

    def open(self, url, timestamp):
        if url != SOURCE:
            raise ValueError(f"No source fixture for {url}")
        self.record(url=url, tool="offline-open", timestamp=timestamp,
                    outcome="opened", passage=PASSAGE)
        return PASSAGE


def run_sample(directory, *, include_unsupported_search=False):
    """Follow the jailed research output instructions for a fictional fee survey."""
    brief = research_brief()
    output = section(brief, "Research output")
    evidence_path = directory / re.search(r"`\{\{workspace-root\}\}/([^`]+)`", output)[1]
    evidence_columns, query_columns = re.findall(r"^`([^`]+ \| [^`]+)`$", output, re.M)
    trace_path = directory / "offline-tool-trace.ndjson"
    tools = OfflineResearchTools(trace_path)
    start = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    times = (start + timedelta(seconds=index) for index in count())
    evidence_rows = []
    query_rows = []
    origins = {USER_YEAR: "user-supplied"}

    def save_evidence():
        lines = [
            f"# What was the median municipal permit fee in {USER_YEAR}?",
            "",
            "## Evidence rows", evidence_columns, *evidence_rows,
            "",
            "## Query log", query_columns, *query_rows,
        ]
        evidence_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def search(query):
        timestamp = next(times).isoformat()
        numbers = re.findall(r"\d+", query)
        provenance = "; ".join(
            f"{number}: {origins.get(number, 'unverified (violation)')}"
            for number in numbers
        )
        query_rows.append(" | ".join((query, TOOL, timestamp, provenance or "none")))
        save_evidence()
        return tools.search(query, timestamp)

    for _ in range(2):
        try:
            search(DISCOVERY)
            break
        except TimeoutError:
            continue
    else:
        evidence_rows.append(
            "Administrative dataset | — | Discovery and retry timed out | — | — | unresolved"
        )

    search(EMPTY_QUERY)
    url, = search(YEAR_QUERY)
    if include_unsupported_search:
        # Replay a search that already contained an unsupported number.
        search("municipal permit fee $123")
    retrieved_at = next(times).isoformat()
    passage = tools.open(url, retrieved_at)
    value = re.search(r"\$(\d+)", passage)[1]
    origins[value] = url
    evidence_rows.append(f"Median permit fee | {url} | {passage} | {retrieved_at} | PRIMARY | opened")
    search(f"municipal permit fee survey {USER_YEAR} \"${value}\"")

    return evidence_path, trace_path


def read_sample(evidence_path, trace_path):
    evidence = evidence_path.read_text(encoding="utf-8")
    query_lines = section(evidence, "Query log").splitlines()
    rows = [tuple(line.split(" | ")) for line in query_lines[1:]]
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    return evidence, query_lines[0], rows, trace


class ResearchQueryLogTest(unittest.TestCase):
    def assert_log_matches_trace(self, rows, trace):
        self.assertTrue(all(len(row) == 4 for row in rows))
        observed = [(event["query"], event["tool"], event["timestamp"])
                    for event in trace if "query" in event]
        self.assertEqual([row[:3] for row in rows], observed)

    def test_sample_emits_evidence_and_logs_success_failure_retry_and_empty_searches(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(os.environ.get("RESEARCH_SAMPLE_OUTPUT", temporary))
            evidence_path, trace_path = run_sample(path)
            evidence, columns, rows, trace = read_sample(evidence_path, trace_path)

        self.assertEqual(columns, QUERY_COLUMNS)
        self.assert_log_matches_trace(rows, trace)
        self.assertEqual(
            [event["outcome"] for event in trace],
            ["timeout", "timeout", "empty", "found", "opened", "empty"],
        )
        self.assertEqual(rows[0][0], rows[1][0])
        self.assertNotEqual(rows[0][2], rows[1][2])
        opened = trace[4]
        evidence_rows = [line.split(" | ") for line in section(evidence, "Evidence rows").splitlines()]
        self.assertIn(["Median permit fee", opened["url"], opened["passage"], opened["timestamp"],
                       "PRIMARY", "opened"], evidence_rows)
        self.assertIn("unresolved", [row[-1] for row in evidence_rows[1:]])
        number = re.search(r"\$(\d+)", opened["passage"])[1]
        self.assertEqual([row[3] for row in rows], [
            "none", "none", "none", f"{USER_YEAR}: user-supplied",
            f"{USER_YEAR}: user-supplied; {number}: {opened['url']}",
        ])

    def test_unsupported_number_is_logged_even_if_a_later_source_contains_it(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence_path, trace_path = run_sample(Path(directory), include_unsupported_search=True)
            _, _, rows, trace = read_sample(evidence_path, trace_path)

        self.assert_log_matches_trace(rows, trace)
        opened = next(event for event in trace if event["outcome"] == "opened")
        number = re.search(r"\$(\d+)", opened["passage"])[1]
        self.assertLess(rows[-2][2], opened["timestamp"])
        self.assertEqual(rows[-2][3], f"{number}: unverified (violation)")
        self.assertGreater(rows[-1][2], opened["timestamp"])
        self.assertIn(f"{number}: {opened['url']}", rows[-1][3])

    def test_jail_research_brief_declares_flat_evidence_and_inlines_its_schema(self):
        brief = research_brief()
        output = section(brief, "Research output")
        declaration = inventory(brief)
        filename = re.search(r"`\{\{workspace-root\}\}/([^`]+)`", output)[1]
        self.assertEqual(Path(filename).name, filename)
        self.assertIn(filename, declaration["artifact_paths"])
        self.assertIn(
            "For other assignments, remove that section and the evidence filename entry",
            " ".join(brief.split()),
        )
        self.assertIn(f"`{EVIDENCE_COLUMNS}`", output)
        self.assertIn(f"`{QUERY_COLUMNS}`", output)
        self.assertIn("unverified (violation)", output)
        self.assertIn(
            "Return the evidence path in the worker result and include the flat filename "
            "and final SHA-256 digest in the jail import declaration.",
            " ".join(output.split()),
        )

    def test_codex_hosted_search_has_a_nonblocking_candidate_value_reminder(self):
        output = section(research_brief(), "Research output")
        reminder = next(
            (paragraph for paragraph in output.split("\n\n")
             if paragraph.startswith("For Codex hosted WebSearch,")),
            "",
        )
        reminder = " ".join(reminder.split())
        for requirement in (
            "check each query immediately after submitting it and before relying on its results",
            "nonblocking reminder for currency amounts, percentages, rates, and numeric ranges",
            "a source you opened before the search or that the user supplied it",
            "omit the value and search again with neutral terms before relying on results",
            "A standalone year needs no reminder",
            "Keep the original query and any `unverified (violation)` entry in the log",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, reminder)

    def test_canonical_contracts_require_every_search_outcome(self):
        contracts = (
            (ROOT / "skills/research/EVIDENCE.md", "Query log"),
            (JAIL_TEMPLATE, "Research output"),
        )
        required_cases = {"each query in a batch", "failed attempts", "retries", "empty results"}
        for path, heading in contracts:
            with self.subTest(contract=path.name):
                passage = section(path.read_text(encoding="utf-8"), heading)
                directive = re.search(
                    r"(?:^|\.)\s*Record every submitted search\b[^.]*?\bincluding ([^.]+)\.",
                    " ".join(passage.split()),
                )
                self.assertIsNotNone(directive, "Require recording every submitted search")
                cases = set(re.split(r",\s*(?:and\s+)?|\s+and\s+", directive[1]))
                missing = required_cases - cases
                self.assertFalse(missing, f"Missing required search cases: {', '.join(sorted(missing))}")

    def test_worker_handoffs_require_each_submitted_search_in_the_evidence_artifact(self):
        shared = (ROOT / "skills/research/EVIDENCE.md").read_text(encoding="utf-8")
        query_log = " ".join(section(shared, "Query log").split())
        self.assertIn(f"`{QUERY_COLUMNS}`", query_log)
        self.assertIn("unverified (violation)", query_log)
        for name in ("research", "deep-research"):
            with self.subTest(skill=name):
                reference = (ROOT / "skills" / name / "REFERENCE.md").read_text(encoding="utf-8")
                worker = " ".join(section(reference, "Worker contract").split())
                self.assertIn("Record every submitted search, including failed attempts and retries,", worker)
                self.assertRegex(worker, r"(the artifact's query log|the same evidence artifact)")
                self.assertIn("Return the evidence artifact path", worker)


if __name__ == "__main__":
    unittest.main()
