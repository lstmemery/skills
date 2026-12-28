"""Admission policy for new launches; no provider credentials are refreshed."""

from datetime import datetime
import hashlib
import hmac
import json
import math
import re
import subprocess

from .model_ladder import billing_pool
from .records import JAIL_RUNTIMES, JobError, fields, load_json, parse_json, text, version


# The only model and effort pair NativeTransport.preflight admits for managed jail routes.
JAIL_DEFAULT_MODEL = "gpt-6.3-astra"
JAIL_DEFAULT_EFFORT = "xhigh"
CAPPED_EFFORTS = ("off", "none", "minimal", "low", "medium", "high", "xhigh")
# A family is a whole word anywhere in a name; only an exact version, optionally
# dated, can be approved or exempted.
ASTRA = re.compile(r"(?<![a-z])astra(?![a-z])")
CAPPED_FAMILY = re.compile(r"(?<![a-z])(?:astra|sol|opus(?:plan)?)(?![a-z])")
OVER_CAP_SUFFIX = re.compile(r"(?<![a-z])(?:max|ultra)(?![a-z])")
ASTRA_ID = re.compile(r"gpt-[0-9]+(?:\.[0-9]+)*-astra(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?")
PROBE_SECONDS = 10


class LaunchRefused(JobError):
    """A policy refusal made before any lease or host effect.

    `assignment` refusals cannot be cured by waiting; the others can.
    """

    def __init__(self, message, refusal="policy"):
        super().__init__("decision_needed", message)
        self.refusal = refusal


class QuotaProbe:
    """Read Codex quota at most once, within half of the caller's remaining time."""

    def __init__(self, deadline=None):
        self.deadline = deadline
        self.refusal = None
        self.done = False

    def expire(self):
        """Forget a healthy reading once a provider limit contradicts it."""
        if self.refusal is None:
            self.done = False

    def __call__(self):
        if not self.done:
            # The other half is left for independent jobs in the same pass.
            timeout = (PROBE_SECONDS if self.deadline is None
                       else min(PROBE_SECONDS, self.deadline.remaining() / 2))
            try:
                check_codex_quota(timeout)
            except LaunchRefused as error:
                self.refusal = str(error)
            self.done = True
        if self.refusal is not None:
            raise LaunchRefused(self.refusal)


def check_codex_quota(timeout=PROBE_SECONDS):
    try:
        result = subprocess.run(
            ["quota-axi", "--provider", "codex", "--json", "--no-credential-refresh"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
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


def launch_context(spec, run_dir):
    """The assignment as an approval sees it: one job in one run directory."""
    return {**spec, "run_dir": str(run_dir)}


def model_names(model, context):
    """Every full name this launch carries, so an alias cannot hide the family."""
    requested = [context.get("model")]
    requested += [(context.get(key) or {}).get("model")
                  for key in ("override", "requested_override", "model_route")]
    return {name.casefold() for name in (model, *requested) if isinstance(name, str)}


def launch_tuple(model, context):
    """Resolve explicit effort, including the preflight-verified jail adapter."""
    model = native_model(model)
    route = context.get("route", {})
    jailed = route.get("mode") == "jail"
    effort = (context.get("override") or {}).get("effort")
    if effort is None:
        effort = (context.get("model_route") or {}).get("effort", context.get("effort"))
    if jailed and model == "default" and route.get("runtime") in JAIL_RUNTIMES:
        model = JAIL_DEFAULT_MODEL
        effort = JAIL_DEFAULT_EFFORT if effort is None else effort
    return model, effort, jailed


def approval_token(provider, model, request_id, context):
    spec = {key: value for key, value in context.items() if key != "astra_approval"}
    model, effort, _ = launch_tuple(model, spec)
    identity = {"gate": "host-astra-v1", "provider": provider, "model": model,
                "effort": effort, "request_id": request_id, "spec": spec}
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def preview_token(provider, model, request_id, context):
    """Offer a token only for a host launch that names an exact Astra version."""
    native, _, jailed = launch_tuple(model, context)
    if jailed or ASTRA_ID.fullmatch(native) is None:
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


def check_effort(names, effort):
    """Cap Astra, Sol and Opus at xhigh, inside and outside the jail."""
    # Only what follows the family word is an effort suffix; a provider prefix is not.
    suffixes = [name[[*CAPPED_FAMILY.finditer(name)][-1].end():] for name in names
                if CAPPED_FAMILY.search(name)]
    if suffixes and (effort not in CAPPED_EFFORTS
                     or any(OVER_CAP_SUFFIX.search(suffix) for suffix in suffixes)):
        raise LaunchRefused("Astra, Sol and Claude Opus require explicit effort at or below xhigh", "assignment")


def check_assignment(provider, model, request_id, context):
    """Gates fixed by the assignment itself; waiting cannot satisfy them."""
    native, effort, jailed = launch_tuple(model, context)
    if native == "default" and not jailed:
        raise LaunchRefused("host launches require an explicit resolved model", "assignment")
    names = model_names(model, context) | {native}
    if not jailed and any(ASTRA.search(name) for name in names):
        if ASTRA_ID.fullmatch(native) is None:
            raise LaunchRefused("host Astra requires an approval token for an exact version ID; aliases are refused",
                                "assignment")
        supplied = context.get("astra_approval")
        expected = approval_token(provider, model, request_id, context)
        if (not isinstance(supplied, str) or re.fullmatch(r"[0-9a-f]{64}", supplied) is None
                or not hmac.compare_digest(supplied, expected)):
            raise LaunchRefused("host Astra requires the matching dry-run approval token", "assignment")
    check_effort(names, effort)


def check_launch(provider, model, request_id, context, override_path, now, quota_probe=None):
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
        (quota_probe or QuotaProbe())()
