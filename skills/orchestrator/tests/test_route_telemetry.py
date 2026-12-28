"""Offline tests for route-telemetry.py using synthetic run fixtures in a temp dir."""

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("route_telemetry", ROOT / "scripts" / "route-telemetry.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

LADDER = ROOT / "references/retired-model-ladder.csv"
CANARY = "canary-" + "transcript-text"


def attempt_id(n):
    return f"{n:032x}"


def job(job_id, n, model, effort, level=None, outcome="complete", provider="codex"):
    route = {"effort": effort, "model": model}
    if level is not None:
        route["level"] = level
    return {"attempt_id": attempt_id(n), "provider": provider, "resolved_model": model,
            "collection": {"outcome": outcome, "acceptance": "pending"},
            "worker_disposition": None,
            "spec": {"job_id": job_id, "model": model, "model_route": route,
                     "task": CANARY, "cwd": "/secret/tree/" + CANARY}}


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def make_session(base, jobs, grades=None, telemetry=None):
    """telemetry: {(job_id, attempt_n): dict}; extra attempts get a workers dir."""
    write(base / "state.json", {"jobs": jobs})
    if grades is not None:
        write(base / "coordinator-grades.json", {"schema_version": 1, "grades": grades})
    for (job_id, n), doc in (telemetry or {}).items():
        write(base / "workers" / job_id / attempt_id(n) / "telemetry.json", doc)


def tel(model, effort, start, end, level=None, **extra):
    route = {"model": model, "effort": effort, "level": level, "lane": "model_ladder"}
    return {"route": route, "started_at": f"2026-11-27T10:{start:02d}:00+00:00",
            "ended_at": f"2026-11-27T10:{end:02d}:00+00:00", "continuation_count": 0, **extra}


def snapshot(root):
    return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in Path(root).rglob("*"))


class LevelMappingTest(unittest.TestCase):
    def setUp(self):
        self.ladder = rt.load_ladder(LADDER)

    def test_primary_pairs_map_to_their_level(self):
        self.assertEqual(rt.map_level(self.ladder, "gpt-6-luna", "low"), 1)
        self.assertEqual(rt.map_level(self.ladder, "gpt-6.1-terra", "high"), 5)
        self.assertEqual(rt.map_level(self.ladder, "claude-opus-5-6", "high"), 8)

    def test_unknown_pair_is_unmapped(self):
        self.assertEqual(rt.map_level(self.ladder, "gpt-9", "high"), "unmapped")
        self.assertEqual(rt.map_level(self.ladder, "gpt-6.1-terra", "xhigh"), "unmapped")
        self.assertEqual(rt.map_level(self.ladder, None, None), "unmapped")

    def test_fallback_pair_ambiguous_without_recorded_level(self):
        self.assertEqual(rt.map_level(self.ladder, "claude-sonnet-5-6", "medium"), "unmapped")
        self.assertEqual(rt.map_level(self.ladder, "claude-sonnet-5-6", "medium", recorded=6), 6)
        self.assertEqual(rt.map_level(self.ladder, "claude-sonnet-5-6", "low"), 1)

    def test_cohort_matching(self):
        self.assertTrue(rt.cohort_matches("2026-11-27", "2026-11-27"))
        self.assertTrue(rt.cohort_matches("2026-11-27-rule-hooks", "2026-11-27"))
        self.assertFalse(rt.cohort_matches("2026-11-270", "2026-11-27"))
        self.assertTrue(rt.cohort_matches("2026-11-27-rule-hooks", "*rule-hooks"))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name) / "runs"
        day = self.runs / "2026-11-30-demo"
        # Session A (fan-out, 3 jobs): a accepted L5, b rework L5, c unknown model.
        make_session(
            day / "managed",
            [job("a", 1, "gpt-6.1-terra", "high", 5), job("b", 2, "gpt-6.1-terra", "high", 5),
             job("c", 3, "mystery-model", "high")],
            grades={"a": {"attempt_id": attempt_id(1), "grade": "accepted"},
                    "b": {"attempt_id": attempt_id(2), "grade": "rework"}},
            telemetry={("a", 1): tel("gpt-6.1-terra", "high", 0, 10, 5),
                       ("b", 2): tel("gpt-6.1-terra", "high", 0, 20, 5, usage={"total_tokens": 100}),
                       ("c", 3): tel("mystery-model", "high", 0, 5)})
        # Session B (single, 1 job "a"): earlier superseded attempt 4, current 5 rejected at L2.
        make_session(
            day / "second",
            [job("a", 5, "gpt-6-luna", "medium", 2)],
            grades={"a": {"attempt_id": attempt_id(5), "grade": "rejected"}},
            telemetry={("a", 4): tel("gpt-6-luna", "low", 0, 3, 1),
                       ("a", 5): tel("gpt-6-luna", "medium", 0, 7, 2)})
        # Session C (single, 1 job "d"): blocked collection, no grade, no telemetry file.
        make_session(day / "third", [job("d", 6, "gpt-6-luna", "low", 1, outcome="blocked")])
        write(day / "tasks" / "a" / "disposition.json",
              {"task_id": "a", "disposition": "completed", "evidence": CANARY})
        # Unrelated cohort and a pruned copy that must be ignored.
        make_session(self.runs / "2026-10-01" / "m", [job("z", 7, "gpt-6-luna", "low", 1)])
        make_session(day / "wt" / "x", [job("w", 8, "gpt-6-luna", "low", 1)])
        self.report = rt.build_report(str(self.runs), "2026-11-30", str(LADDER))

    def level(self, level):
        return next(r for r in self.report["levels"] if r["level"] == level)

    def test_join_and_totals(self):
        r = self.report
        self.assertEqual((r["managed_sessions"], r["fan_out_sessions"], r["jobs"]), (3, 1, 5))
        self.assertEqual(r["attempts"], 6)
        self.assertEqual(r["attempts_with_telemetry"], 5)
        self.assertEqual(r["graded_attempts"], 3)
        self.assertEqual(r["dispositions_found"], 1)

    def test_counts_per_level(self):
        l5 = self.level(5)
        self.assertEqual((l5["attempts"], l5["accepted"], l5["rework"]), (2, 1, 1))
        self.assertEqual(l5["wall_clock_minutes"], 30.0)
        self.assertEqual(l5["wall_clock_minutes_per_accepted"], 30.0)
        self.assertEqual(l5["attempts_per_accepted"], 2.0)
        self.assertEqual(l5["dispositions"], {"completed": 1})  # same task id, joined per current attempt
        l2 = self.level(2)
        self.assertEqual((l2["attempts"], l2["rejected"], l2["accepted"]), (1, 1, 0))
        self.assertEqual(l2["dispositions"], {"completed": 1})
        self.assertIsNone(l2["wall_clock_minutes_per_accepted"])
        l1 = self.level(1)
        self.assertEqual((l1["attempts"], l1["failed"]), (2, 2))  # superseded + blocked
        self.assertFalse(l1["duration_complete"])
        self.assertTrue(l5["duration_complete"])
        self.assertEqual(l1["attempts_with_duration"], 1)  # blocked job has no telemetry file

    def test_provider_observations_are_distinct_from_route_choice(self):
        base = self.runs / "2026-12-03" / "demo"
        telemetry = tel("target", "high", 1, 2)
        telemetry["route"]["choice"] = "fallback"
        make_session(base, [job("a", 1, "target", "high"), job("b", 2, "target", "high"),
                            job("c", 3, "target", "high"), job("d", 4, "target", "high")],
                     telemetry={("a", 1): telemetry})
        for n, name, models, observed in [(1, "a", ["target"], False), (2, "b", [CANARY], True),
                                           (3, "c", ["other"], False), (4, "wrong", ["target"], True)]:
            write(base / "model-observations" / f"{attempt_id(n)}.json",
                  dict(job_id=name, attempt_id=attempt_id(n), serving_models=models,
                       source="provider", fallback_observed=observed))
        report = rt.build_report(str(self.runs), "2026-12-03", str(LADDER))
        self.assertEqual(report["serving_observations"], {
            "matches_route": 1, "differs_from_route": 2, "unknown": 1,
            "provider_fallback_observed": 1, "coordinator_fallback": 1})
        self.assertNotIn(CANARY, rt.render_markdown(report) + json.dumps(report))
        self.assertEqual(self.report["serving_observations"]["unknown"], 6)

    def test_markdown_flags_incomplete_duration(self):
        text = rt.render_markdown(self.report)
        self.assertIn("| 30 | 30 | 2 |", text)
        self.assertIn("lower bound", text)

    def test_unmapped_level_recorded(self):
        self.assertEqual(self.level("unmapped")["attempts"], 1)
        self.assertEqual(self.report["levels"][-1]["level"], "unmapped")

    def test_missing_fields_are_not_invented(self):
        self.assertIsNone(self.level(1)["tokens"])
        self.assertIsNone(self.level(1)["cost"])
        self.assertIsNone(self.level(1)["cost_per_accepted"])
        self.assertEqual(self.level(5)["tokens"]["total_tokens"], 100)
        self.assertEqual(self.level(5)["tokens_per_accepted"], 100.0)
        missing = " ".join(self.report["not_recorded"])
        self.assertIn("operator minutes", missing)
        self.assertIn("money cost", missing)
        self.assertNotIn("tokens (no", missing)  # some telemetry carries tokens
        self.assertIn("wall-clock duration for 1 of 6", missing)

    def test_matched_single_vs_fan_out(self):
        matched = self.report["matched_tasks"]
        self.assertEqual([m["task"] for m in matched], ["a"])
        self.assertEqual(matched[0]["fan_out"]["accepted"], 1)
        self.assertEqual(matched[0]["single"]["attempts"], 2)
        self.assertEqual(matched[0]["single"]["accepted"], 0)

    def test_no_matched_tasks_statement(self):
        report = rt.build_report(str(self.runs), "2026-10-01", str(LADDER))
        self.assertEqual(report["matched_tasks"], [])
        self.assertIn("No matched tasks", rt.render_markdown(report))

    def test_empty_cohort(self):
        report = rt.build_report(str(self.runs), "2099-01-01", str(LADDER))
        self.assertEqual(report["attempts"], 0)
        self.assertIn("No managed attempts", rt.render_markdown(report))

    def test_output_is_sanitized(self):
        text = rt.render_markdown(self.report) + json.dumps(self.report)
        self.assertNotIn(CANARY, text)
        self.assertNotIn("/secret", text)
        self.assertNotIn(self.tmp.name, text)

    def test_unsafe_task_id_is_replaced(self):
        base = self.runs / "2026-12-01"
        make_session(base / "m", [job("../etc/x y", 9, "gpt-6-luna", "low", 1)])
        make_session(base / "n", [job("../etc/x y", 10, "gpt-6-luna", "low", 1),
                                  job("q", 11, "gpt-6-luna", "low", 1)])
        report = rt.build_report(str(self.runs), "2026-12-01", str(LADDER))
        self.assertEqual(len(report["matched_tasks"]), 1)
        self.assertTrue(report["matched_tasks"][0]["task"].startswith("task#"))


class CliTest(unittest.TestCase):
    def test_cli_is_read_only_and_writes_only_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs, out = Path(tmp) / "runs", Path(tmp) / "out"
            out.mkdir()
            make_session(runs / "2026-11-30" / "m", [job("a", 1, "gpt-6-luna", "low", 1)],
                         grades={"a": {"attempt_id": attempt_id(1), "grade": "accepted"}},
                         telemetry={("a", 1): tel("gpt-6-luna", "low", 0, 4, 1)})
            before = snapshot(runs)
            for fmt, name in (("markdown", "r.md"), ("json", "r.json")):
                code = rt.main(["--runs-root", str(runs), "--cohort", "2026-11-30",
                                "--format", fmt, "--out", str(out / name)])
                self.assertEqual(code, 0)
            self.assertEqual(snapshot(runs), before)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["r.json", "r.md"])
            data = json.loads((out / "r.json").read_text())
            self.assertEqual(data["levels"][0]["wall_clock_minutes_per_accepted"], 4.0)
            self.assertIn("| 1 | 1 | 1 |", (out / "r.md").read_text())

    def test_stdout_when_no_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                rt.main(["--runs-root", tmp, "--cohort", "x"])
            self.assertIn("Route telemetry", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
