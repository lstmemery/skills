"""Managed Pi jail command and its narrow launcher allowlist."""

import re

from .admission_gates import JAIL_DEFAULT_EFFORT, JAIL_DEFAULT_MODEL
from .records import JobError, text


LAUNCHER = "codex-jail-agent"
PI_JAIL_PREFIX = (LAUNCHER, "--harness", "pi", "-p", "--model", JAIL_DEFAULT_MODEL,
                  "--thinking", JAIL_DEFAULT_EFFORT, "--http-idle-timeout-ms")


def validate_pi_jail_argv(argv):
    prefix_len = len(PI_JAIL_PREFIX)
    if (len(argv) != prefix_len + 3 or tuple(argv[:prefix_len]) != PI_JAIL_PREFIX
            or argv[-2] != "--"):
        raise JobError("invalid_input", "launcher request must use the supported Pi jail command")
    timeout = argv[prefix_len]
    if (not isinstance(timeout, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", timeout)
            or int(timeout) > 2**31 - 1):
        raise JobError("invalid_input", "Pi jail HTTP idle timeout must be a positive millisecond value")
    prompt = text(argv[-1], "task")
    # Pi treats @file as an attachment after --, and its bootstrap scans for --offline.
    if prompt.startswith("@") or prompt == "--offline":
        raise JobError("invalid_input", "Pi jail prompt must be literal text, not a file or startup flag")


def pi_jail_argv(timeout_ms, prompt):
    argv = [*PI_JAIL_PREFIX, str(timeout_ms), "--", prompt]
    validate_pi_jail_argv(argv)
    return argv
