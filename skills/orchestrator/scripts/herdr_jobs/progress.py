"""Track visible activity without treating silence as worker termination."""

from datetime import datetime, timezone
import math
import re

PROGRESS_TIMEOUT_SECONDS = 300
TIMEOUT_ISSUE = "progress timeout: no visible worker output change for 300 seconds; inspect the owned pane"


def track_progress(job, observation):
    if (job.get("phase") != "submitted" or observation.get("state") != "working"
            or observation.get("identity_verified") is not True):
        return False
    fingerprint = observation.get("progress_fingerprint")
    timestamp = observation.get("observed_at")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        return False
    try:
        if type(timestamp) in (int, float) and math.isfinite(timestamp):
            current = datetime.fromtimestamp(timestamp, timezone.utc)
        else:
            current = datetime.fromisoformat(timestamp)
        if current.tzinfo is None:
            return False
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    history = job.setdefault("history", [])
    attempt = job.get("attempt_id")
    previous = next((entry for entry in reversed(history)
                     if entry.get("action") == "progress" and entry.get("attempt_id") == attempt), None)
    if previous is None or previous.get("fingerprint") != fingerprint:
        if previous is None:
            history.append({"action": "progress", "attempt_id": attempt,
                            "fingerprint": fingerprint, "observed_at": timestamp})
        else:
            previous.update(fingerprint=fingerprint, observed_at=timestamp)
        if job.get("issue") == TIMEOUT_ISSUE:
            job["issue"] = None
        return False
    try:
        previous_time = previous["observed_at"]
        if type(previous_time) in (int, float) and math.isfinite(previous_time):
            previous_time = datetime.fromtimestamp(previous_time, timezone.utc)
        else:
            previous_time = datetime.fromisoformat(previous_time)
        elapsed = (current - previous_time).total_seconds()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False
    if elapsed >= PROGRESS_TIMEOUT_SECONDS:
        job["issue"] = TIMEOUT_ISSUE
        return True
    return False
