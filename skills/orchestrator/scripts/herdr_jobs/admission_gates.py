"""Admission policy for new launches; no provider credentials are refreshed."""

from datetime import datetime
import hashlib
import hmac
import json
import math
import re
import subprocess

from .model_ladder import billing_pool
from .records import JobError, fields, load_json, parse_json, text, version


# The only jail tuple NativeTransport.preflight admits without a model selector.
JAIL_DEFAULT_MODEL = "gpt-6.2-astra"
JAIL_DEFAULT_EFFORT = "xhigh"
CAPPED_EFFORTS = ("off", "minimal", "low", "medium", "high", "xhigh")
ASTRA_ID = re.compile(r"gpt-\d+(?:\.\d+)*-astra")


class LaunchRefused(JobError):
    """A policy refusal made before any lease or host effect."""

    def __init__(self, message):
        super().__init__("decision_needed", message)


def check_codex_quota():
    try:
        result = subprocess.run(
            ["quota-axi", "--provider", "codex", "--json", "--no-credential-refresh"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            raise ValueError("quota command failed")
        payload = parse_json(result.stdout)
        providers = [item for item in payload["providers"] if item["provider"] == "codex"]
        if len(providers) != 1:
            raise ValueError("missing or duplicate Codex reading")
        provider = providers[0]
        state = provider["state"]
        if (state["stale"] is not False or state["status"] != "fresh"
                or state.get("error") or provider.get("error")):
            raise ValueError("stale or failed reading")
        values = [window["percentRemaining"] for window in provider["windows"]]
        if not values or any(type(value) not in (int, float) or not math.isfinite(value)
                             or not 0 <= value <= 100 for value in values):
            raise ValueError("invalid quota windows")
    except (OSError, UnicodeError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, OverflowError, JobError):
        raise LaunchRefused("Codex quota reading is stale or unreadable; launch refused") from None
    if min(values) <= 10:
        raise LaunchRefused("Codex quota has 10% or less remaining in a window; launch refused")


def native_model(value):
    """Canonical model name: no provider prefix, display-name spacing or case."""
    return re.sub(r"[\s_]+", "-", value.strip().casefold().rsplit("/", 1)[-1])


def model_names(model, context):
    """Every name this launch carries, so an alias cannot hide the family."""
    requested = [context.get("model")]
    requested += [(context.get(key) or {}).get("model")
                  for key in ("override", "requested_override", "model_route")]
    return {model, *(native_model(name) for name in requested if isinstance(name, str))}


def launch_tuple(model, context):
    """Resolve explicit effort, including the preflight-verified jail adapter."""
    model = native_model(model)
    route = context.get("route", {})
    jailed = route.get("mode") == "jail"
    effort = (context.get("override") or {}).get("effort")
    if effort is None:
        effort = (context.get("model_route") or {}).get("effort", context.get("effort"))
    if jailed and model == "default" and route.get("runtime") == "codex":
        model = JAIL_DEFAULT_MODEL
        effort = JAIL_DEFAULT_EFFORT if effort is None else effort
    return model, effort, jailed


def approval_token(provider, model, request_id, context):
    spec = {key: value for key, value in context.items() if key != "approval_token"}
    model, effort, _ = launch_tuple(model, spec)
    identity = {"gate": "host-astra-v1", "provider": provider, "model": model,
                "effort": effort, "request_id": request_id, "spec": spec}
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def preview_token(provider, model, request_id, context):
    """Offer a token only for a host launch that names an exact Astra version."""
    native, _, jailed = launch_tuple(model, context)
    if jailed or ASTRA_ID.match(native) is None:
        return None
    return approval_token(provider, model, request_id, context)


def override_rules(path, now):
    try:
        record = load_json(path, 65536)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, JobError):
        raise LaunchRefused("admission override file is unreadable") from None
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
        raise LaunchRefused("admission override file is invalid") from None
    return rules if issued <= now < expires else {}


def check_assignment(provider, model, request_id, context):
    """Gates fixed by the assignment itself; waiting cannot satisfy them."""
    native, effort, jailed = launch_tuple(model, context)
    if native == "default" and not jailed:
        raise LaunchRefused("host launches require an explicit resolved model")
    names = model_names(native, context)
    astra = any("astra" in name for name in names)
    if astra and not jailed:
        if ASTRA_ID.match(native) is None:
            raise LaunchRefused("host Astra requires an approval token for an exact version ID; aliases are refused")
        supplied = context.get("approval_token")
        expected = approval_token(provider, model, request_id, context)
        if (not isinstance(supplied, str) or re.fullmatch(r"[0-9a-f]{64}", supplied) is None
                or not hmac.compare_digest(supplied, expected)):
            raise LaunchRefused("host Astra requires the matching dry-run approval token")
    if (astra or any("opus" in name for name in names)) and effort not in CAPPED_EFFORTS:
        raise LaunchRefused("Astra and Claude Opus require explicit effort at or below xhigh")


def check_launch(provider, model, request_id, context, override_path, now):
    check_assignment(provider, model, request_id, context)
    native, _, jailed = launch_tuple(model, context)
    rules = override_rules(override_path, now)
    if rules.get("codex_only") and not jailed and provider != "codex":
        raise LaunchRefused("dated Codex-only override refuses this host provider")
    # `openai` is Codex's own native name for the pool; a Pi `openai` provider
    # is separate API billing, so it counts only as a runtime.
    runtime = context.get("route", {}).get("runtime")
    uses_codex = (provider == "codex" or runtime in ("codex", "openai")
                  or ("/" in model and billing_pool(model.split("/", 1)[0]) == "codex"))
    exempt = jailed and ASTRA_ID.fullmatch(native) is not None
    if uses_codex and not exempt and not rules.get("suspend_codex_quota_floor"):
        check_codex_quota()
