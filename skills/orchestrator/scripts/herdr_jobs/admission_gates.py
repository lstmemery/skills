"""Admission policy for new launches; no provider credentials are refreshed."""

from datetime import datetime
import hashlib
import hmac
import json
import math
import re
import subprocess

from .records import JobError, fields, load_json, parse_json, text, version


def check_codex_quota():
    try:
        result = subprocess.run(
            ["quota-axi", "--provider", "codex", "--json", "--no-credential-refresh"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            raise ValueError("quota command failed")
        payload = parse_json(result.stdout)
        providers = [item for item in payload["providers"] if item["provider"] == "codex"]
        if len(providers) != 1:
            raise ValueError("missing or duplicate Codex reading")
        provider = providers[0]
        if provider["state"]["stale"] is not False or provider.get("error"):
            raise ValueError("stale or failed reading")
        values = [window["percentRemaining"] for window in provider["windows"]]
        if not values or any(type(value) not in (int, float) or not math.isfinite(value)
                             or not 0 <= value <= 100 for value in values):
            raise ValueError("invalid quota windows")
    except (OSError, UnicodeError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, OverflowError, JobError):
        raise JobError("decision_needed", "Codex quota reading is stale or unreadable; launch refused") from None
    if min(values) <= 10:
        raise JobError("decision_needed", "Codex quota has 10% or less remaining in a window; launch refused")


def launch_tuple(model, context):
    """Resolve explicit effort, including the preflight-verified jail adapter."""
    model = model.casefold().rsplit("/", 1)[-1]
    route = context.get("route", {})
    jailed = route.get("mode") == "jail"
    effort = (context.get("override") or {}).get("effort")
    if effort is None:
        effort = (context.get("model_route") or {}).get("effort", context.get("effort"))
    # NativeTransport.preflight only admits this attested default jail tuple.
    if jailed and model == "default" and route.get("runtime") == "codex":
        model, effort = "gpt-6-astra", effort or "xhigh"
    return model, effort, jailed


def approval_token(provider, model, request_id, context):
    spec = {key: value for key, value in context.items() if key != "approval_token"}
    model, effort, _ = launch_tuple(model, spec)
    identity = {"gate": "host-astra-v1", "provider": provider, "model": model,
                "effort": effort, "request_id": request_id, "spec": spec}
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def override_rules(path, now):
    try:
        record = load_json(path, 65536)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, JobError):
        raise JobError("decision_needed", "admission override file is unreadable") from None
    try:
        fields(record, ["schema_version", "issued_at", "expires_at", "reason", "rules"],
               label="admission override")
        version(record["schema_version"])
        text(record["reason"], "override reason", 2000)
        timestamps = []
        for key in ("issued_at", "expires_at"):
            stamp = datetime.fromisoformat(text(record[key], key, 128).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("override dates need a timezone")
            timestamps.append(stamp.timestamp())
        issued, expires = timestamps
        if expires <= issued:
            raise ValueError("override expiry must follow issue date")
        rules = fields(record["rules"], [], ["codex_only", "suspend_codex_quota_floor"],
                       label="admission override rules")
        if not rules or any(type(value) is not bool for value in rules.values()):
            raise ValueError("override rules must be booleans")
    except (JobError, ValueError, TypeError, OverflowError):
        raise JobError("decision_needed", "admission override file is invalid") from None
    return rules if issued <= now < expires else {}


def check_launch(provider, model, request_id, context, override_path, now):
    native_model, effort, jailed = launch_tuple(model, context)
    if native_model == "default" and not jailed:
        raise JobError("decision_needed", "host launches require an explicit resolved model")
    if native_model == "gpt-6-astra" and not jailed:
        supplied = context.get("approval_token")
        expected = approval_token(provider, model, request_id, context)
        if (not isinstance(supplied, str) or re.fullmatch(r"[0-9a-f]{64}", supplied) is None
                or not hmac.compare_digest(supplied, expected)):
            raise JobError("decision_needed", "host Astra requires the matching dry-run approval token")
    if (native_model == "gpt-6-astra" or native_model == "opus"
            or native_model.startswith("claude-opus")) and effort not in (
                "off", "minimal", "low", "medium", "high", "xhigh"):
        raise JobError("decision_needed", "Astra and Claude Opus require explicit effort at or below xhigh")
    rules = override_rules(override_path, now)
    if rules.get("codex_only") and not jailed and provider != "codex":
        raise JobError("decision_needed", "dated Codex-only override refuses this host provider")
    uses_codex = provider == "codex" or context.get("route", {}).get("runtime") == "codex"
    if (uses_codex and not (jailed and native_model == "gpt-6-astra")
            and not rules.get("suspend_codex_quota_floor")):
        check_codex_quota()
