#!/usr/bin/env python3
"""Add live secret values to the fingerprint denylist used by the commit gate.

Reads one secret value per line from stdin (never from argv, so values stay out
of shell history and process listings) and appends the first 16 hex characters
of each value's sha256 to the denylist file. Only fingerprints are stored. The
file defaults to the commit gate's durable path and is created with mode 600.

    some-secret-lister | python3 build_fingerprint_denylist.py [--file PATH]
"""
import argparse
import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from capture_common import digest
from commit_gate import default_denylist_path

PREFIX_LENGTH = 16
MIN_VALUE_LENGTH = 8


def add_fingerprints(values, target, dry_run=False):
    """Add the fingerprints of ``values`` to the denylist at ``target``.

    Values shorter than MIN_VALUE_LENGTH are ignored. Only 16-hex sha256
    prefixes are stored; the file is created with mode 600 and any looser
    existing mode is tightened to 600 when something is written. Returns the
    number of fingerprints that were (or, with ``dry_run``, would be) added.
    Nothing is written on a dry run.
    """
    target = Path(target)
    values = [value.strip() for value in values]
    existing = set()
    if target.is_file():
        existing = {line.strip() for line in target.read_text().splitlines()}
    new = sorted({digest(value.encode('latin-1', 'replace'))[:PREFIX_LENGTH]
                  for value in values if len(value) >= MIN_VALUE_LENGTH} - existing)
    if dry_run or not new:
        return len(new)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, 'a') as handle:
        if stat.S_IMODE(os.fstat(handle.fileno()).st_mode) & 0o077:
            os.fchmod(handle.fileno(), 0o600)
        needs_newline = handle.tell() > 0 and target.read_bytes()[-1:] != b'\n'
        handle.write(('\n' if needs_newline else '') + ''.join(f'{prefix}\n' for prefix in new))
    return len(new)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--file', type=Path, default=None)
    args = parser.parse_args(argv)
    target = args.file or default_denylist_path()
    added = add_fingerprints(sys.stdin.read().splitlines(), target)
    print(f'{added} fingerprint(s) added to {target}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
