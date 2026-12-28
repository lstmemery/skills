#!/usr/bin/env python3
"""List the model menu, or preview one choice as native argv; launches and writes nothing."""

import argparse
from pathlib import Path

from herdr_jobs.model_ladder import native_arguments
from herdr_jobs.model_menu import choose, load_menu
from herdr_jobs.records import JobError, encoded, load_json, policy_record, read_regular


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path,
                        default=Path(__file__).resolve().parents[1] / "launch-policy.json")
    parser.add_argument("--choice", help="menu name; omit to list the menu with its default first")
    args = parser.parse_args()
    try:
        config = policy_record(load_json(args.policy)).get("model_menu")
        if config is None:
            raise JobError("invalid_input", "policy has no model_menu")
        menu = load_menu(read_regular(args.policy.absolute().parent / config["csv"], 65536),
                         config["default"])
        if args.choice is None:
            for entry in menu:
                print(f"{entry['name']}: {entry['model']} {entry['effort']} ({entry['provider']}). {entry['use']}")
            return 0
        selection = choose(menu, args.choice)
        print(encoded({**selection, "native_argv": native_arguments(selection),
                       "capabilities": "unverified; validate installed runtime/model/provider before any effect"}).decode())
        return 0
    except JobError as error:
        print(encoded({"error": error.kind, "message": str(error)}).decode())
        return 4 if error.kind == "unavailable_capability" else 2
    except (OSError, UnicodeError) as error:
        print(encoded({"error": "io_error", "message": str(error)}).decode())
        return 7


if __name__ == "__main__":
    raise SystemExit(main())
