#!/usr/bin/env python3
"""Read-only report of a Proxmox CT's lock, snapstate, and cgroup freeze state.

Runs one fixed read-only command over ssh (`pct config ID` and a read of the
cgroup.freeze file). Only the lock, snapstate, and freeze values are printed;
other config lines are never echoed.
If the pct query fails, state is "unknown" and the exit code is 3; stuck is true
when the freeze read still shows 1, otherwise null. Nothing is unlocked, unfrozen, or changed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
FREEZE_PATH = "/sys/fs/cgroup/lxc/{ct}/ns/cgroup.freeze"
SNAPSTATE_VALUE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def remote_command(ct: int) -> str:
    return (
        f"pct config {ct}; echo \"--pct-exit=$?\"; echo '--freeze--'; "
        f"cat {FREEZE_PATH.format(ct=ct)} 2>/dev/null || echo unavailable"
    )


def parse(output: str) -> dict:
    config, _, freeze = output.partition("--freeze--")
    config, marker, status = config.rpartition("--pct-exit=")
    if not marker:
        config, status = status, ""
    pct_ok = status.strip() == "0"
    lock = None
    snapstates = []
    section = None
    for line in config.splitlines():
        header = re.match(r"^\[(.+)\]\s*$", line)
        if header:
            section = header.group(1)
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "lock" and section is None and SNAPSTATE_VALUE.match(value):
            lock = value
        elif key == "snapstate" and SNAPSTATE_VALUE.match(value):
            snapstates.append({"snapshot": section or "current", "snapstate": value})
    freeze_value = freeze.strip().splitlines()[0].strip() if freeze.strip() else "unavailable"
    if freeze_value not in {"0", "1"}:
        freeze_value = "unavailable"
    return {
        "pct_ok": pct_ok,
        "lock": lock,
        "snapstates": snapstates,
        "freeze": freeze_value,
        "frozen": freeze_value == "1",
    }


def ssh_runner(host: str, command: str) -> str:
    done = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, command],
        capture_output=True, text=True, check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"ssh exited {done.returncode}")
    return done.stdout


def report(host: str, ct: int, runner=ssh_runner) -> dict:
    if not HOST_RE.match(host):
        raise ValueError("invalid host")
    if ct <= 0:
        raise ValueError("invalid CT id")
    result = parse(runner(host, remote_command(ct)))
    result.update(host=host, ct=ct)
    if result["pct_ok"]:
        result["state"] = "known"
        result["stuck"] = bool(result["lock"] or result["snapstates"] or result["frozen"])
    else:
        # The pct query failed or gave no exit status: never report a clean CT.
        result["state"] = "unknown"
        # A positive freeze signal is still evidence of a stuck CT; absence is not.
        result["stuck"] = True if result["frozen"] else None
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("ct", type=int)
    args = parser.parse_args(argv)
    try:
        result = report(args.host, args.ct, ssh_runner)
        print(json.dumps(result, indent=2, sort_keys=True))
        if result["state"] != "known":
            print("error: pct query failed; lock state is unknown, not clear", file=sys.stderr)
            return 3
    except (ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
