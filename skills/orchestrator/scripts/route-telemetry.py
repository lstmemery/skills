#!/usr/bin/env python3
"""Read-only route-telemetry report: attempts, grades and cost per menu choice.

Discovers managed herdr-jobs runs (state.json) for one cohort under a runs
root and joins, per attempt: the job's provider/model/effort (state.json),
the coordinator grade (coordinator-grades.json), the launcher telemetry
(workers/<job>/<attempt>/telemetry.json), optional coordinator observations
(model-observations/<attempt>.json) and any disposition.json whose
task_id equals the job id. Attempts are grouped by the recorded menu
choice. Attempts from before the menu (2026-12-28) are grouped by the ladder
level they recorded, or mapped with the retired ladder CSV; unknown or
ambiguous combinations are "unmapped".

Output is sanitized counts only (no prompts, transcripts, result text, paths,
or config values). The runs tree is opened for reading only; the report is
written only to --out (or printed when --out is omitted).

Cost: the launcher records no tokens or money today. Wall-clock minutes
(telemetry started_at to ended_at) is the only per-attempt cost proxy; token
and cost fields are summed only if a telemetry.json carries them. A field
that is not recorded is reported as "not recorded", never estimated.
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_RUNS_ROOT = Path("/home/deadhand/.local/share/orchestrator/runs")
DEFAULT_LADDER = Path(__file__).resolve().parents[1] / "references/retired-model-ladder.csv"
PRUNE_DIRS = {"worktrees", "wt", "worktree", ".git", "node_modules", "__pycache__"}
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_DEPTH = 8
GRADES = ("accepted", "rework", "rejected")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")
SAFE_WORD = re.compile(r"^[a-z][a-z_-]{0,23}$")
TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_tokens", "total_tokens")
COST_KEYS = ("cost_usd", "cost")
UNMAPPED = "unmapped"


def read_json(path, limit=MAX_JSON_BYTES):
    """Read a JSON file read-only; return None when missing, huge or invalid."""
    try:
        if os.path.getsize(path) > limit:
            return None
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def load_ladder(path):
    """Return (pair -> sorted levels, level -> primary pair)."""
    pairs, primary = {}, {}
    with open(path, "r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            level = int(row["level"])
            for side in ("primary", "fallback"):
                key = (row[f"{side}_model"], row[f"{side}_effort"])
                pairs.setdefault(key, set()).add(level)
                if side == "primary":
                    primary[key] = level
    return {key: sorted(levels) for key, levels in pairs.items()}, primary


def map_level(ladder, model, effort, recorded=None):
    pairs, primary = ladder
    if type(recorded) is int and 1 <= recorded <= 8:
        return recorded
    candidates = pairs.get((model, effort), [])
    if not candidates:
        return UNMAPPED
    if (model, effort) in primary:
        return primary[(model, effort)]
    if len(candidates) == 1:
        return candidates[0]
    return UNMAPPED


def cohort_matches(name, cohort):
    if any(ch in cohort for ch in "*?["):
        return fnmatch.fnmatch(name, cohort)
    return name == cohort or name.startswith(cohort + "-")


def walk_files(root, wanted, max_depth=MAX_DEPTH):
    """Yield (dirpath, filename) for wanted names, never following symlinks."""
    root = str(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
        dirnames[:] = [d for d in dirnames
                       if d not in PRUNE_DIRS and not os.path.islink(os.path.join(dirpath, d))]
        if depth >= max_depth:
            dirnames[:] = []
        for name in filenames:
            if name in wanted:
                yield dirpath, name


def cohort_roots(runs_root, cohort):
    roots = []
    try:
        names = sorted(os.listdir(runs_root))
    except OSError:
        return roots
    for name in names:
        full = os.path.join(runs_root, name)
        if os.path.islink(full) or not os.path.isdir(full):
            continue
        if cohort_matches(name, cohort):
            roots.append(full)
    return roots


def is_managed_state(state):
    jobs = state.get("jobs") if isinstance(state, dict) else None
    if not isinstance(jobs, list) or not jobs:
        return False
    for job in jobs:
        spec = job.get("spec") if isinstance(job, dict) else None
        if not isinstance(spec, dict) or not isinstance(job.get("attempt_id"), str) \
                or not isinstance(spec.get("job_id"), str):
            return False
    return True


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def usage_fields(telemetry):
    """Sum token and cost fields only where the telemetry carries them."""
    found = {}
    sources = [telemetry]
    for key in ("usage", "tokens", "cost"):
        if isinstance(telemetry.get(key), dict):
            sources.append(telemetry[key])
    for source in sources:
        for key in TOKEN_KEYS + COST_KEYS:
            value = number(source.get(key))
            if value is not None:
                found[key] = value
    return found


def safe_id(value, index):
    return value if isinstance(value, str) and SAFE_ID.match(value) else f"task#{index}"


def job_effort(spec):
    route = spec.get("model_route")
    if isinstance(route, dict) and isinstance(route.get("effort"), str):
        return route["effort"]
    override = spec.get("override")
    if isinstance(override, dict) and isinstance(override.get("effort"), str):
        return override["effort"]
    return None


def job_level_hint(spec):
    route = spec.get("model_route")
    if isinstance(route, dict) and type(route.get("level")) is int:
        return route["level"]
    return None


def menu_choice(route, spec):
    """Return the menu entry this attempt used, or None for older routes."""
    selected = spec.get("model_route") if isinstance(spec.get("model_route"), dict) else {}
    for record in (route, selected):
        choice = record.get("choice")
        if record.get("lane") == "model_menu" and isinstance(choice, str) and SAFE_ID.match(choice):
            return choice
    return None


def attempt_state(grade, collection_outcome, current):
    if not current:
        return "failed"  # superseded by a later attempt of the same job
    if grade in GRADES:
        return grade
    if collection_outcome in ("failed", "blocked", "error"):
        return "failed"
    return "ungraded"


def serving_status(state_dir, job_id, attempt_id, model):
    """Join coordinator observations only by exact job and attempt. Never publish IDs."""
    unknown = ("unknown", False)
    if not re.fullmatch(r"[0-9a-f]{32}", attempt_id):
        return unknown
    folder = Path(state_dir) / "model-observations"
    path = folder / f"{attempt_id}.json"
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        return unknown
    record = read_json(path, limit=8192)
    if (not isinstance(record, dict) or record.get("attempt_id") != attempt_id
            or record.get("job_id") != job_id
            or record.get("source") not in ("provider", "harness")
            or type(record.get("fallback_observed")) is not bool):
        return unknown
    observed = record.get("serving_models")
    if not isinstance(observed, list) or not all(isinstance(m, str) and m.strip() for m in observed):
        return unknown
    status = "unknown"
    if observed and isinstance(model, str) and model:
        status = "matches_route" if all(m == model for m in observed) else "differs_from_route"
    return status, record["fallback_observed"]


def collect_session(state_path, ladder):
    """Return the session's attempt records for one managed state.json."""
    state = read_json(state_path)
    if not is_managed_state(state):
        return None
    state_dir = os.path.dirname(state_path)
    grades_doc = read_json(os.path.join(state_dir, "coordinator-grades.json"))
    grades = grades_doc.get("grades") if isinstance(grades_doc, dict) else None
    grades = grades if isinstance(grades, dict) else {}
    jobs = state["jobs"]
    attempts = []
    for index, job in enumerate(jobs):
        spec = job["spec"]
        job_id = spec["job_id"]
        grade_record = grades.get(job_id)
        current_grade = None
        if isinstance(grade_record, dict) and grade_record.get("attempt_id") == job["attempt_id"]:
            current_grade = grade_record.get("grade")
        collection = job.get("collection") if isinstance(job.get("collection"), dict) else {}
        attempt_ids = [job["attempt_id"]]
        worker_dir = os.path.join(state_dir, "workers", job_id)
        if SAFE_ID.match(job_id) and os.path.isdir(worker_dir) and not os.path.islink(worker_dir):
            for entry in sorted(os.listdir(worker_dir)):
                if re.fullmatch(r"[0-9a-f]{32}", entry) and entry not in attempt_ids \
                        and os.path.isdir(os.path.join(worker_dir, entry)):
                    attempt_ids.append(entry)
        for attempt_id in attempt_ids:
            current = attempt_id == job["attempt_id"]
            telemetry = None
            if SAFE_ID.match(job_id):
                telemetry = read_json(os.path.join(worker_dir, attempt_id, "telemetry.json"))
            telemetry = telemetry if isinstance(telemetry, dict) else None
            route = telemetry.get("route") if telemetry and isinstance(telemetry.get("route"), dict) else {}
            model = route.get("model") or job.get("resolved_model") or spec.get("model")
            effort = route.get("effort") or job_effort(spec)
            recorded = route.get("level") if type(route.get("level")) is int else job_level_hint(spec)
            minutes = None
            if telemetry:
                start, end = parse_time(telemetry.get("started_at")), parse_time(telemetry.get("ended_at"))
                if start and end and (start.tzinfo is None) == (end.tzinfo is None) and end >= start:
                    minutes = (end - start).total_seconds() / 60.0
            provider = job.get("provider") if isinstance(job.get("provider"), str) else None
            serving, fallback = serving_status(state_dir, job_id, attempt_id, model)
            attempts.append({
                "serving": serving, "provider_fallback_observed": fallback,
                "coordinator_fallback": route.get("choice") == "fallback",
                "job_id": job_id, "index": index, "attempt_id": attempt_id, "current": current,
                "level": menu_choice(route, spec) or map_level(ladder, model, effort, recorded),
                "provider": provider if provider and SAFE_WORD.match(provider) else "unknown",
                "outcome": attempt_state(current_grade, collection.get("outcome"), current),
                "minutes": minutes,
                "usage": usage_fields(telemetry) if telemetry else {},
                "has_telemetry": telemetry is not None,
                "continuations": telemetry.get("continuation_count") if telemetry
                and type(telemetry.get("continuation_count")) is int else None,
                "worker_disposition": job.get("worker_disposition") if current else None,
            })
    return {"fan_out": len(jobs) > 1, "job_count": len(jobs), "attempts": attempts}


def collect_dispositions(root):
    found = {}
    for dirpath, name in walk_files(root, {"disposition.json"}):
        doc = read_json(os.path.join(dirpath, name))
        if not isinstance(doc, dict) or not isinstance(doc.get("task_id"), str):
            continue
        value = doc.get("disposition") if isinstance(doc.get("disposition"), str) else doc.get("status")
        word = value if isinstance(value, str) and SAFE_WORD.match(value) else "other"
        found.setdefault(doc["task_id"], word)
    return found


def empty_level():
    return {"attempts": 0, "accepted": 0, "rework": 0, "rejected": 0, "failed": 0, "ungraded": 0,
            "minutes": 0.0, "attempts_with_duration": 0, "continuations": 0,
            "tokens": {key: 0 for key in TOKEN_KEYS}, "attempts_with_tokens": 0,
            "cost": {key: 0 for key in COST_KEYS}, "attempts_with_cost": 0,
            "dispositions": {}}


def level_sort(level):
    if level == UNMAPPED:
        return (2, 0)
    return (1, level) if isinstance(level, int) else (0, level)


def per_accepted(total, accepted):
    return round(total / accepted, 2) if accepted else None


def mode_summary(records):
    summary = {"attempts": len(records), "accepted": 0, "minutes": 0.0, "attempts_with_duration": 0}
    for record in records:
        summary["accepted"] += record["outcome"] == "accepted"
        if record["minutes"] is not None:
            summary["minutes"] += record["minutes"]
            summary["attempts_with_duration"] += 1
    summary["minutes"] = round(summary["minutes"], 2)
    return summary


def build_report(runs_root, cohort, ladder_path):
    ladder = load_ladder(ladder_path)
    roots = cohort_roots(runs_root, cohort)
    sessions, dispositions = [], {}
    for root in roots:
        for dirpath, name in walk_files(root, {"state.json"}):
            session = collect_session(os.path.join(dirpath, name), ladder)
            if session:
                sessions.append(session)
        dispositions.update(collect_dispositions(root))
    levels = {}
    by_mode = {}
    totals = empty_level()
    all_attempts = [a for s in sessions for a in s["attempts"]]
    for session in sessions:
        for record in session["attempts"]:
            mode = "fan_out" if session["fan_out"] else "single"
            by_mode.setdefault(record["job_id"], {"single": [], "fan_out": []})[mode].append(record)
            for bucket in (levels.setdefault(record["level"], empty_level()), totals):
                bucket["attempts"] += 1
                bucket[record["outcome"]] += 1
                if record["minutes"] is not None:
                    bucket["minutes"] += record["minutes"]
                    bucket["attempts_with_duration"] += 1
                if record["continuations"]:
                    bucket["continuations"] += record["continuations"]
                tokens = [k for k in TOKEN_KEYS if k in record["usage"]]
                if tokens:
                    bucket["attempts_with_tokens"] += 1
                    for key in tokens:
                        bucket["tokens"][key] += record["usage"][key]
                costs = [k for k in COST_KEYS if k in record["usage"]]
                if costs:
                    bucket["attempts_with_cost"] += 1
                    for key in costs:
                        bucket["cost"][key] += record["usage"][key]
                if record["current"] and record["job_id"] in dispositions:
                    word = dispositions[record["job_id"]]
                    bucket["dispositions"][word] = bucket["dispositions"].get(word, 0) + 1
    level_rows = []
    for level in sorted(levels, key=level_sort):
        row = levels[level]
        level_rows.append({
            "level": level, **{k: row[k] for k in ("attempts", "accepted", "rework", "rejected",
                                                     "failed", "ungraded")},
            "attempts_with_duration": row["attempts_with_duration"],
            "duration_complete": row["attempts_with_duration"] == row["attempts"],
            "wall_clock_minutes": round(row["minutes"], 2),
            "wall_clock_minutes_per_accepted": per_accepted(row["minutes"], row["accepted"]),
            "attempts_per_accepted": per_accepted(row["attempts"], row["accepted"]),
            "continuations": row["continuations"],
            "tokens": row["tokens"] if row["attempts_with_tokens"] else None,
            "tokens_per_accepted": (per_accepted(row["tokens"]["total_tokens"], row["accepted"])
                                    if row["attempts_with_tokens"] and row["tokens"]["total_tokens"]
                                    else None),
            "cost": row["cost"] if row["attempts_with_cost"] else None,
            "cost_per_accepted": (per_accepted(row["cost"]["cost_usd"] or row["cost"]["cost"],
                                               row["accepted"]) if row["attempts_with_cost"] else None),
            "dispositions": row["dispositions"],
        })
    matched = []
    for index, (job_id, modes) in enumerate(sorted(by_mode.items())):
        if modes["single"] and modes["fan_out"]:
            matched.append({"task": safe_id(job_id, index), "single": mode_summary(modes["single"]),
                            "fan_out": mode_summary(modes["fan_out"])})
    return {
        "cohort": cohort if re.fullmatch(r"[A-Za-z0-9._*?\[\]-]{1,64}", cohort) else "cohort",
        "cohort_directories": len(roots),
        "managed_sessions": len(sessions),
        "fan_out_sessions": sum(1 for s in sessions if s["fan_out"]),
        "jobs": sum(s["job_count"] for s in sessions),
        "attempts": len(all_attempts),
        "attempts_with_telemetry": sum(1 for a in all_attempts if a["has_telemetry"]),
        "serving_observations": {
            **{key: sum(a["serving"] == key for a in all_attempts)
               for key in ("matches_route", "differs_from_route", "unknown")},
            "provider_fallback_observed": sum(a["provider_fallback_observed"] for a in all_attempts),
            "coordinator_fallback": sum(a["coordinator_fallback"] for a in all_attempts),
        },
        "graded_attempts": sum(1 for a in all_attempts if a["outcome"] in GRADES),
        "dispositions_found": len(dispositions),
        "levels": level_rows,
        "matched_tasks": matched,
        "not_recorded": not_recorded(totals, all_attempts),
    }


def not_recorded(totals, attempts):
    missing = ["operator minutes (no launcher or journal record exists)"]
    if not totals["attempts_with_tokens"]:
        missing.append("tokens (no telemetry.json carries token fields)")
    if not totals["attempts_with_cost"]:
        missing.append("money cost (no telemetry.json carries cost fields)")
    if totals["attempts_with_duration"] < len(attempts):
        missing.append(f"wall-clock duration for {len(attempts) - totals['attempts_with_duration']} "
                       f"of {len(attempts)} attempts")
    return missing


def fmt(value):
    return "n/a" if value is None else f"{value:g}"


def render_markdown(report):
    out = [f"# Route telemetry: cohort {report['cohort']}", "",
           "Sanitized counts only. Read-only join of herdr-jobs state.json, coordinator-grades.json, "
           "per-attempt telemetry.json, serving observations and disposition.json files.", "",
           f"- cohort directories: {report['cohort_directories']}",
           f"- managed sessions: {report['managed_sessions']} (fan-out sessions: {report['fan_out_sessions']})",
           f"- jobs: {report['jobs']}; attempts: {report['attempts']}; "
           f"with telemetry: {report['attempts_with_telemetry']}; graded: {report['graded_attempts']}",
           f"- disposition.json files found: {report['dispositions_found']}", ""]
    obs = report["serving_observations"]
    out += [
        "## Serving model evidence", "",
        f"- Observed IDs match the route on {obs['matches_route']} attempts and differ on "
        f"{obs['differs_from_route']}. Unknown on {obs['unknown']}.",
        f"- Provider fallbacks observed on {obs['provider_fallback_observed']} attempts. "
        f"Coordinator fallback routes on {obs['coordinator_fallback']}. Counts may overlap.",
        "- Missing observations cannot rule out a one-turn substitution.", "",
        "## Per menu choice (numbers are retired ladder levels)", ""]
    if report["levels"]:
        out += ["| choice | attempts | accepted | rework | rejected | failed | ungraded | wall-clock min "
                "| min per accepted | attempts per accepted |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for row in report["levels"]:
            out.append("| {level} | {attempts} | {accepted} | {rework} | {rejected} | {failed} | {ungraded} "
                       "| {minutes} | {per} | {apa} |".format(
                           minutes=fmt(row["wall_clock_minutes"]),
                           per=fmt(row["wall_clock_minutes_per_accepted"])
                           + ("" if row["duration_complete"] else "*"), apa=fmt(row["attempts_per_accepted"]), **row))
        out += ["", "Definitions: failed = a superseded earlier attempt, or a current attempt whose collection "
                "outcome is failed/blocked with no grade; ungraded = current attempt with no coordinator "
                "grade. Minutes per accepted counts every attempt in the row (accepted, rework, rejected, "
                "failed) in the numerator; n/a means no accepted result in that row. Wall-clock minutes "
                "are agent run time, not tokens or money. A * marks a row where some attempts have no recorded "
                "duration, so its minutes are a lower bound."]
        token_rows = [r for r in report["levels"] if r["tokens"] or r["cost"]]
        if token_rows:
            out += ["", "### Recorded tokens and cost", "", "| choice | tokens | tokens per accepted | cost | cost per accepted |",
                    "|---|---|---|---|---|"]
            for row in token_rows:
                out.append(f"| {row['level']} | {row['tokens'] or 'not recorded'} | {fmt(row['tokens_per_accepted'])} "
                           f"| {row['cost'] or 'not recorded'} | {fmt(row['cost_per_accepted'])} |")
        dispo = [r for r in report["levels"] if r["dispositions"]]
        if dispo:
            out += ["", "### Dispositions joined by task id (counts)", ""]
            out += [f"- {r['level']}: {r['dispositions']}" for r in dispo]
    else:
        out.append("No managed attempts found for this cohort.")
    out += ["", "## Single worker versus fan-out", ""]
    if report["matched_tasks"]:
        out += ["| task | single attempts | single accepted | single min | fan-out attempts | fan-out accepted | fan-out min |",
                "|---|---|---|---|---|---|---|"]
        for item in report["matched_tasks"]:
            s, f = item["single"], item["fan_out"]
            out.append(f"| {item['task']} | {s['attempts']} | {s['accepted']} | {s['minutes']:g} "
                       f"| {f['attempts']} | {f['accepted']} | {f['minutes']:g} |")
    else:
        out.append("No matched tasks: no task id was attempted both as a single-job session and in a "
                   "multi-job (fan-out) session in this cohort, so no comparison is made.")
    out += ["", "## Not recorded", ""] + [f"- {item}" for item in report["not_recorded"]]
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    parser.add_argument("--cohort", required=True, help="date or glob matched against top-level run directories")
    parser.add_argument("--ladder", default=str(DEFAULT_LADDER))
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--out", help="output file; stdout when omitted")
    args = parser.parse_args(argv)
    report = build_report(args.runs_root, args.cohort, args.ladder)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n" if args.format == "json" \
        else render_markdown(report)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
