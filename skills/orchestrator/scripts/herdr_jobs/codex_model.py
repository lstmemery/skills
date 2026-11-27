"""Check the exact model in the rollout for a managed Codex startup probe."""

import json
import os
from pathlib import Path
import re

from .records import JobError, bounded_file
from .security import ANSI_ESCAPE


# The managed launch selects these two Codex status-line items in this order.
STATUS_LINE_OVERRIDE = 'tui.status_line=["session-id","model-name"]'
SESSION_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
STATUS_LINE = re.compile(rf"({SESSION_ID})\s+·\s+(.+)")


def codex_model_pin(job):
    spec = job.get("spec") or {}
    if spec.get("route") != {"mode": "agent", "runtime": "codex"}:
        return None
    decision = spec.get("route_decision") or {}
    return (decision.get("pins") or {}).get("model")


def startup_probe(job):
    return f"Reply only with `model-check-{job['attempt_id']}`. Do not use tools or inspect files."


def _rollout_model(raw, session_id, cwd, probe, *, startup_only):
    user_messages = []
    contexts = []
    completed_turns = set()
    for index, line in enumerate(raw.splitlines()):
        entry = json.loads(line)
        kind, payload = entry["type"], entry["payload"]
        if index == 0:
            if kind != "session_meta" or payload.get("id") != session_id or payload.get("cwd") != cwd:
                return None
        if kind == "turn_context":
            turn_id, model = payload["turn_id"], payload["model"]
            if not isinstance(turn_id, str) or not isinstance(model, str):
                return None
            contexts.append((turn_id, model))
        if kind != "event_msg":
            continue
        event = payload["type"]
        if event == "user_message":
            user_messages.append(payload["message"])
        elif event == "item_completed" and payload["item"]["type"] == "UserMessage":
            # Paginated rollout history records accepted user input as a turn item.
            content = payload["item"]["content"]
            message = content[0]["text"] if len(content) == 1 and content[0]["type"] == "text" else None
            user_messages.append(message)
        elif event in ("task_complete", "turn_complete") and payload.get("error") is None:
            completed_turns.add(payload["turn_id"])
    if (not user_messages or user_messages[0] != probe or not contexts
            or contexts[0][0] not in completed_turns):
        return None
    if startup_only and (len(user_messages) != 1 or len(set(contexts)) != 1):
        return None
    return contexts[-1][1]


def runtime_model_evidence(job, output, deadline):
    """Read only the rollout for the session displayed beneath the live composer."""
    pinned = codex_model_pin(job)
    lines = [line.strip() for line in ANSI_ESCAPE.sub("", output).splitlines() if line.strip()]
    footer = ""
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith("›"):
            if index + 1 < len(lines):
                footer = lines[index + 1]
            break
    current = STATUS_LINE.fullmatch(footer)
    if current is None:
        return None, f"Codex model {pinned} is unverified: the owned pane did not show a current session and model"
    session_id, displayed_model = current.groups()
    # The right-aligned warning counter can share the status row.
    displayed_model = re.split(r" {2,}⚠", displayed_model, maxsplit=1)[0]
    # Codex uses a display name in the footer and the exact native ID in the rollout.
    display_id = "-".join(displayed_model.casefold().replace("‑", "-").split())
    if display_id != pinned.casefold():
        return None, f"Codex model {pinned} is unverified: the current pane model differs from the pin"

    sessions = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
    match = None
    try:
        for path in sessions.glob(f"*/*/*/rollout-*-{session_id}.jsonl"):
            deadline.check()
            if match is not None:
                return None, f"Codex model {pinned} is unverified: more than one rollout matches the current session"
            match = path
        if match is not None:
            raw = bounded_file(sessions, match.relative_to(sessions).as_posix(), 8 * 1024 * 1024)
            actual = _rollout_model(raw, session_id, str(Path(job["spec"]["cwd"]).resolve()),
                                    startup_probe(job), startup_only=job.get("phase") != "submitted")
            if isinstance(actual, str) and actual == pinned:
                return {"model": actual, "session_id": session_id, "attempt_id": job["attempt_id"],
                        "pane_id": job["pane_id"], "source": "codex_rollout"}, None
            if isinstance(actual, str):
                return None, f"Codex model {pinned} is unverified: the current rollout model differs from the pin"
    except (OSError, JobError, ValueError, KeyError, AttributeError, TypeError):
        # The rollout may still be getting written. Retry only the read on a later observation.
        pass
    return None, f"Codex model {pinned} is unverified: no usable rollout model for the current attempt"


def verified_model(job, evidence):
    """Bind runtime evidence to this job's exact pin and current attempt."""
    pin = codex_model_pin(job)
    return (pin is not None and isinstance(evidence, dict)
            and evidence.get("model") == pin
            and evidence.get("source") == "codex_rollout"
            and isinstance(evidence.get("session_id"), str)
            and re.fullmatch(SESSION_ID, evidence["session_id"]) is not None
            and evidence.get("attempt_id") == job.get("attempt_id")
            and evidence.get("pane_id") == job.get("pane_id"))


def ready_for_prompt(job, observation):
    if observation.get("identity_verified") is not True:
        return False
    if codex_model_pin(job) is None:
        return observation.get("state") == "idle"
    return (observation.get("state") in ("idle", "done")
            and verified_model(job, observation.get("model_evidence")))
