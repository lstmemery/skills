"""The short model menu a coordinator picks from, without launching workers."""

import csv
import io

from .model_ladder import (HARNESS_ALIASES, SUPPORTED_PAIRS, VENDOR_CLIS, billing_pool,
                           validate_provider_harness)
from .records import JobError, identifier, invalid, text, validate_effort


MENU_FIELDS = ["name", "model", "effort", "harness", "provider", "use"]


def is_astra(model):
    return "astra" in model.casefold()


def load_menu(data, default):
    """Return the entries in file order, with the default first."""
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8")), strict=True)
        if reader.fieldnames != MENU_FIELDS:
            invalid("model menu CSV must have the exact ordered header: " + ",".join(MENU_FIELDS))
        entries = {}
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                invalid("model menu CSV has an extra or missing column")
            for key, value in row.items():
                if text(value, f"model menu {key}", 200) != value.strip():
                    invalid("model menu values must not have surrounding whitespace")
            name = identifier(row["name"], "model menu name")
            if name in entries:
                invalid(f"duplicate model menu name: {name}")
            runtime = HARNESS_ALIASES.get(row["harness"], row["harness"])
            provider = billing_pool(row["provider"])
            validate_provider_harness(runtime, provider)
            if (runtime, provider) not in SUPPORTED_PAIRS:
                invalid(f"model menu entry {name}: unsupported {runtime}/{provider} pair")
            validate_effort(runtime, row["effort"])
            entries[name] = {**row, "runtime": runtime, "provider": provider}
    except (csv.Error, UnicodeError) as error:
        invalid(f"malformed model menu CSV: {error}")
    if default not in entries:
        invalid(f"model menu default is not on the menu: {default}")
    if is_astra(entries[default]["model"]):
        invalid("the model menu default cannot be an Astra model; each host launch needs approval")
    return [entries.pop(default), *entries.values()]


def choose(menu, name=None, pins=None):
    """Pick a named entry, or the first one that satisfies the user's pins.

    An effort pin replaces the entry's effort. A pin on the vendor CLI keeps the
    entry's model. Astra is never picked unless it was named.
    """
    pins = dict(pins or {})
    if "runtime" in pins:
        pins["runtime"] = HARNESS_ALIASES.get(pins["runtime"], pins["runtime"])
    if "provider" in pins:
        pins["provider"] = billing_pool(pins["provider"])
    names = [entry["name"] for entry in menu]
    if name is not None and name not in names:
        invalid(f"model_choice {name!r} is not on the menu: {', '.join(names)}")
    for entry in menu:
        if name is not None and entry["name"] != name:
            continue
        if name is None and "model" not in pins and is_astra(entry["model"]):
            continue
        runtime = entry["runtime"]
        if pins.get("runtime") == VENDOR_CLIS.get(entry["provider"]):
            runtime = pins["runtime"]
        chosen = {"runtime": runtime, "provider": entry["provider"], "model": entry["model"],
                  "effort": pins.get("effort", entry["effort"])}
        if any(chosen[key] != value for key, value in pins.items()):
            continue
        validate_effort(runtime, chosen["effort"])
        return {"lane": "model_menu", "level": None, "choice": entry["name"], "use": entry["use"],
                "requested": {key: entry[key] for key in ("model", "effort", "harness", "provider")},
                **chosen, "fallback": None}
    if name is not None:
        raise JobError("conflict", f"model_choice {name} conflicts with the user's pins in override")
    raise JobError("unavailable_capability",
                   "no model menu entry satisfies the explicit pins; choose from the menu "
                   f"({', '.join(names)}) or pin runtime, provider, model and effort together")
