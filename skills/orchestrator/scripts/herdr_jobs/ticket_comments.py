"""Deliver one verified receipt update per managed job attempt."""

from html import escape
from http.client import HTTPException
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .records import JobError, digest, encoded, fields, load_json, parse_json, read_regular, run_lock, save
from .security import ANSI_ESCAPE, contains_secret_material, safe_cli_text
from .worker_records import CANDIDATE_FIELDS, WorkerIdentity, validate_result_record


EXTRA_CREDENTIAL = re.compile(
    r"(?i)\b(?:cookie|private[_ -]?key|preshared[_ -]?key|signature)\s*[:=]"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)


class TrackerUnavailable(Exception):
    """A tracker operation failed without an actionable response."""


class CommentRejected(TrackerUnavailable):
    """The tracker explicitly rejected creation before applying it."""


class TrackerScopeMismatch(TrackerUnavailable):
    """The bound task is outside the coordinator's configured project."""


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class VikunjaTracker:
    """Read task comments and make a single PUT for comment creation."""

    def __init__(self, api_url, project_id, token, deadline):
        self.api_url = api_url
        self.project_id = project_id
        self.token = token
        self.deadline = deadline
        self.destination = digest(encoded([api_url, project_id]))
        self.opener = build_opener(NoRedirects())

    @classmethod
    def from_environment(cls, env, deadline):
        url = env.get("VIKUNJA_URL", "").rstrip("/")
        env_file = env.get("ORCHESTRATOR_VIKUNJA_ENV_FILE")
        vault_key = env.get("ORCHESTRATOR_VIKUNJA_VAULT_KEY")
        project = env.get("VIKUNJA_PROJECT_ID", "")
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or port == 0 or parts.query or parts.fragment or re.search(r"[\s\x00-\x1f\x7f]", url)
                or not (vault_key or env_file) or not re.fullmatch(r"[1-9][0-9]{0,18}", project)
                or int(project) > 2**63 - 1):
            return None
        token = _read_vault_token(vault_key, deadline) if vault_key else _read_configured_token(env_file)
        if token is None:
            return None
        api_url = url if url.endswith("/api/v1") else url + "/api/v1"
        return cls(api_url, int(project), token, deadline)

    def request(self, method, path, body=None):
        timeout = min(self.deadline.remaining(), 4)
        if timeout <= 0:
            if method == "PUT":
                raise CommentRejected
            raise TrackerUnavailable
        request = Request(self.api_url + path, data=body, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json",
        })
        try:
            with self.opener.open(request, timeout=timeout) as response:
                data = response.read(1048577)
            if not data and method == "GET":
                return None
            if len(data) <= 1048576:
                return parse_json(data)
        except HTTPError as error:
            error.close()
            if method == "PUT" and error.code in (400, 401, 403, 404, 405, 422, 429):
                raise CommentRejected from None
        except (OSError, ValueError, JobError, HTTPException):
            pass
        raise TrackerUnavailable

    def find_comments(self, ticket_id, marker):
        task = self.request("GET", f"/tasks/{ticket_id}")
        if (not isinstance(task, dict) or not valid_positive_id(task.get("id"))
                or not valid_positive_id(task.get("project_id"))):
            raise TrackerUnavailable
        if (task["id"], task["project_id"]) != (ticket_id, self.project_id):
            raise TrackerScopeMismatch
        matches = []
        seen = set()
        for page in range(1, 101):
            comments = self.request("GET", f"/tasks/{ticket_id}/comments?page={page}")
            if comments is None or comments == []:
                return matches
            if not isinstance(comments, list):
                raise TrackerUnavailable
            prior_count = len(seen)
            for comment in comments:
                if (not isinstance(comment, dict) or not valid_positive_id(comment.get("id"))
                        or not isinstance(comment.get("comment"), str)):
                    raise TrackerUnavailable
                comment_id = comment["id"]
                if comment_id in seen:
                    continue
                seen.add(comment_id)
                if has_marker(comment["comment"], marker):
                    matches.append(comment_id)
            if len(seen) == prior_count:
                raise TrackerUnavailable
        raise TrackerUnavailable

    def add_comment(self, ticket_id, body, marker):
        comment = self.request("PUT", f"/tasks/{ticket_id}/comments", encoded({"comment": body}))
        if (isinstance(comment, dict) and valid_positive_id(comment.get("id"))
                and isinstance(comment.get("comment"), str) and has_marker(comment["comment"], marker)):
            return comment["id"]
        raise TrackerUnavailable


def _read_vault_token(name, deadline):
    try:
        done = subprocess.run(
            ["vault-run", "--unmasked", "--env", f"K={name}", "--", "/usr/bin/printenv", "K"],
            capture_output=True, text=True, timeout=min(deadline.remaining(), 15))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    token = done.stdout.strip()
    return token if done.returncode == 0 and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token) else None


def _read_configured_token(env_file):
    # Read the existing Vikunja MCP env-file format without exporting or sourcing it.
    path = Path(env_file).expanduser()
    if not path.is_absolute():
        return None
    try:
        path = path.resolve(strict=True)
        metadata = path.stat()
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077:
            return None
        source = read_regular(path, 16384).decode()
        tokens = []
        for line in source.splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in ("VIKUNJA_TOKEN", "export VIKUNJA_TOKEN"):
                values = shlex.split(value, comments=True)
                if len(values) != 1:
                    return None
                tokens.append(values[0])
    except (OSError, JobError, UnicodeError, ValueError, RuntimeError):
        return None
    if len(tokens) == 1 and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", tokens[0]):
        return tokens[0]
    return None


def valid_positive_id(value):
    return type(value) is int and value > 0


def has_marker(body, marker):
    return body.startswith(f"<p>{marker}</p>")


def comment_text(value):
    value = ANSI_ESCAPE.sub("", value.encode("utf-8", errors="replace").decode())
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
    if "PRIVATE KEY-----" in value or contains_secret_material(value) or EXTRA_CREDENTIAL.search(value):
        return "[redacted]"
    return escape(safe_cli_text(value, maximum=300))


def comment_body(marker, spec, receipt, payloads):
    candidate = None
    checks = None
    unresolved = list(receipt["unresolved"])
    worker = spec.get("worker_result")
    if worker is not None:
        raw = payloads.get("result.json")
        if raw is None or len(raw) > 1048576:
            raise JobError("invalid_input", "result.json is missing or exceeds its size limit")
        result = parse_json(raw)
        identity = WorkerIdentity(worker["task_id"], worker["assignment_revision"])
        validate_result_record(result, identity, repository_changes=spec["writes_repository"])
        expected_outcome = "complete" if result["outcome"] == "ready" else result["outcome"]
        if (receipt["outcome"] != expected_outcome
                or any(item["path"] not in payloads for item in result["artifacts"])):
            raise JobError("invalid_input", "result.json outcome or artifacts differ from the verified receipt")
        candidate = result.get("candidate")
        checks = result["checks"]
        unresolved.extend(result["unresolved"])

    paragraphs = [f"<p>{marker}</p>",
                  f"<p>Worker receipt collected for {comment_text(spec['job_id'])}. "
                  f"Worker outcome: {receipt['outcome']}. Coordinator acceptance is pending.</p>"]
    if candidate is None:
        paragraphs.append("<p>Candidate: unavailable in the worker report.</p>")
    else:
        values = [f"{key}: {comment_text(candidate[key])}" for key in CANDIDATE_FIELDS]
        paragraphs.append("<p>Worker-reported candidate: " + "<br>".join(values) + "</p>")
    if checks:
        values = [f"{comment_text(check['name'])}: {check['status']}" for check in checks[:8]]
        if len(checks) > 8:
            values.append(f"{len(checks) - 8} further checks in the collected result.")
        paragraphs.append("<p>Worker-reported checks: " + "<br>".join(values) + "</p>")
    else:
        detail = "unavailable in the worker report" if checks is None else "none reported"
        paragraphs.append(f"<p>Checks: {detail}.</p>")
    outstanding = list(dict.fromkeys(comment_text(item) for item in unresolved if item.strip()))
    if outstanding:
        values = outstanding[:8]
        if len(outstanding) > 8:
            values.append(f"{len(outstanding) - 8} further items in the collected report.")
        paragraphs.append("<p>Outstanding work: " + "<br>".join(values) + "</p>")
    else:
        paragraphs.append("<p>Outstanding work: none reported.</p>")
    return "\n".join(paragraphs)


class TicketComments:
    """Keep resume and ambiguous delivery state outside mutable worker output."""

    def __init__(self, root, deadline, tracker):
        self.root = Path(root) / "ticket-comments"
        self.deadline = deadline
        self.tracker = tracker
        self.checked = set()
        self.journal_errors = set()

    def _journal(self, job):
        return self.root / job["attempt_id"] / "delivery.json"

    def _identity(self, request_id, job):
        return [request_id, job["spec"]["job_id"], job["attempt_id"], job["spec"]["ticket_id"]]

    def _read(self, path, identity):
        try:
            record = fields(load_json(path, 65536),
                            ["identity", "receipt_revision", "status", "issue", "body", "destination",
                             "comment_id"], label="ticket comment delivery")
        except FileNotFoundError:
            return None
        if (record["identity"] != identity or record["status"] not in (
                "report_unverified", "pending", "uncertain", "posted")
                or (record["status"] == "posted" and not valid_positive_id(record["comment_id"]))
                or not isinstance(record["body"], str)):
            raise JobError("conflict", "ticket comment delivery checkpoint is invalid")
        return record

    def status(self, request_id, job):
        identity = self._identity(request_id, job)
        try:
            record = self._read(self._journal(job), identity)
        except (JobError, OSError):
            record = None
            self.journal_errors.add(job["attempt_id"])
        if job["attempt_id"] in self.journal_errors:
            return {"ticket_id": identity[-1], "status": "journal_error",
                    "issue": "Ticket comment delivery checkpoint could not be accessed."}
        if record is None:
            return {"ticket_id": identity[-1], "status": "awaiting_receipt"}
        return {"ticket_id": identity[-1], **{
            key: record[key] for key in ("status", "receipt_revision", "comment_id", "issue")
        }}

    def deliver(self, request_id, job, *, receipt=None, payloads=()):
        spec = job["spec"]
        if "ticket_id" not in spec or job["attempt_id"] in self.checked:
            return
        identity = self._identity(request_id, job)
        path = self._journal(job)
        try:
            if receipt is None and not path.exists():
                return
            with run_lock(path.parent, self.deadline):
                self._deliver_locked(path, identity, job, receipt, payloads)
        except (JobError, OSError, UnicodeError):
            self.journal_errors.add(job["attempt_id"])
        else:
            self.journal_errors.discard(job["attempt_id"])

    def _deliver_locked(self, path, identity, job, receipt, payloads):
        record = self._read(path, identity)
        marker = f"Orchestrator receipt {digest(encoded(identity))}"
        if record is None or record["status"] == "report_unverified":
            if receipt is None:
                return
            revision = job["collection"]["revision"]
            if record is not None and record["receipt_revision"] == revision:
                return
            record = {"identity": identity, "receipt_revision": revision,
                      "status": "pending", "issue": None, "body": "", "destination": None,
                      "comment_id": None}
            try:
                record["body"] = comment_body(marker, job["spec"], receipt, dict(payloads))
            except (JobError, UnicodeError):
                record.update(status="report_unverified",
                              issue="Collected result.json did not verify against the receipt and assignment.")
            save(path, record)
            if record["status"] == "report_unverified":
                return
        self.checked.add(job["attempt_id"])
        if record["status"] == "posted":
            return

        tracker = self.tracker
        if tracker is None or record["destination"] not in (None, tracker.destination):
            issue = ("Tracker unavailable." if tracker is None else
                     "Configured tracker differs from this attempt's recorded destination.")
            save(path, {**record, "issue": issue})
            return
        ticket_id = identity[-1]
        try:
            matches = tracker.find_comments(ticket_id, marker)
        except TrackerScopeMismatch:
            save(path, {**record, "issue": "Ticket is outside the configured tracker project."})
            return
        except TrackerUnavailable:
            save(path, {**record, "issue": "Tracker comments could not be read."})
            return
        if len(matches) == 1 and valid_positive_id(matches[0]):
            save(path, {**record, "status": "posted", "issue": None, "comment_id": matches[0]})
            return
        if matches:
            save(path, {**record, "status": "uncertain", "destination": tracker.destination,
                        "issue": "Tracker returned conflicting comment matches."})
            return
        if record["status"] == "uncertain":
            save(path, {**record, "issue": "Delivery is unverified and the marker is absent. Inspect the "
                        "ticket before attempting manual recovery."})
            return

        record.update(status="uncertain", destination=tracker.destination,
                      issue="Comment delivery was started and has no verified response.")
        save(path, record)
        try:
            comment_id = tracker.add_comment(ticket_id, record["body"], marker)
        except CommentRejected:
            save(path, {**record, "status": "pending", "issue": "Tracker rejected comment creation."})
            return
        except TrackerUnavailable:
            return
        if valid_positive_id(comment_id):
            save(path, {**record, "status": "posted", "issue": None, "comment_id": comment_id})
