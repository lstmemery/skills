#!/usr/bin/env python3
"""Feed the commit gate's fingerprint denylist from a directory of secret files.

    extract_secret_fingerprints.py --keys-dir DIR [--file DENYLIST] [--dry-run]

Reads the files under DIR, classifies each line, and hands the secret values to
build_fingerprint_denylist.add_fingerprints in-process. Only 16-hex sha256
prefixes are stored. Values are never printed, logged, or put in an exception
message: the report names files, counts, and line numbers only.

Selection rules (when in doubt a line is skipped and counted, never guessed):

* Walked recursively; symlinks, non-regular files, binary files (NUL bytes or
  invalid UTF-8), files over 1 MiB and README.md are skipped.
* JSON file (starts with '{', or parses as a JSON array): every string leaf
  whose key is secret-like, or whose value is high-entropy.
* A file with one non-blank line and no whitespace: the whole line (unless it
  is KEY=value, an ordinary kind such as an email, or a credential URL).
* ``KEY=value``, ``export KEY=value``, ``Key = value`` (WireGuard PrivateKey /
  PresharedKey, rclone, TOML-ish) and ``label: value`` prose lines: the value
  when the label is secret-like, or the value alone is high-entropy. An rclone
  ``token = {...}`` JSON value is walked like a JSON file. Unquoted values
  containing whitespace are skipped.
* A bare token line: taken when it is a credential URL or high-entropy.
* URLs with embedded credentials: the password part only.

Never taken: usernames, plain URLs, hostnames/IPs, emails, dates, key
fingerprints, public keys (``ssh-*``, ``age1``, PEM PUBLIC blocks, labels such
as PublicKey), comments, section headers, values under 8 characters, and
placeholder words (``password``, ``none``, ``true`` ...).

Secret-like label: after dropping parenthesised text and splitting on
punctuation/camelCase, a token is pass, password, passwd, pwd, passphrase,
secret, token, key, credential(s), psk (trailing digits ignored), or ends in
key/token/secret/password/passphrase (apikey, client_secret). A label whose
last word is a descriptor (id, name, user, url, host, email, hint, path, ...) or
which has a word starting with "pub" is never secret-like.

High-entropy: length >= 16, no whitespace, and either all hex digits with at
least one digit and one letter, or at least three of the four classes
lowercase / uppercase / digit / other symbol.

Exit 0 on success (even with skipped lines), 2 when no value was found or the
input is invalid, 3 when a directory could not be listed (everything readable is
still processed, a warning goes to stderr and the directory is listed with
``[unreadable directory]``), 1 on an internal error. With --dry-run everything is computed
and nothing is written.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_fingerprint_denylist import MIN_VALUE_LENGTH, add_fingerprints  # noqa: E402
from commit_gate import default_denylist_path  # noqa: E402

MAX_FILE_BYTES = 1024 * 1024
UNREADABLE_DIRECTORY = 'unreadable directory'
SKIPPED_NAMES = {'readme.md'}

SECRET_WORDS = {'pass', 'password', 'passwd', 'pwd', 'passphrase', 'secret', 'token',
                'key', 'credential', 'credentials', 'psk'}
SECRET_SUFFIXES = ('key', 'token', 'secret', 'password', 'passphrase')
DESCRIPTOR_WORDS = {'id', 'name', 'user', 'username', 'url', 'uri', 'host', 'hostname',
                    'email', 'mail', 'address', 'date', 'path', 'file', 'type', 'hint',
                    'comment', 'note', 'notes', 'expiry', 'expires', 'created', 'modified',
                    'fingerprint', 'endpoint', 'port', 'version', 'size', 'length',
                    'count', 'label', 'title', 'description', 'kdf', 'login', 'holder', 'manager',
                    'policy', 'rotation', 'account', 'owner', 'handle', 'status'}
CONNECTORS = {'for', 'of', 'is'}
PLACEHOLDERS = {'true', 'false', 'yes', 'no', 'none', 'null', 'nil', 'empty', 'na', 'n/a',
                'tbd', 'todo', 'redacted', 'unset', 'undefined', 'example', 'changeme',
                'unchanged', 'unknown', 'same', 'hidden', 'masked', 'blank', 'obscured'} | SECRET_WORDS

ASSIGNMENT = re.compile(r'^(?:export\s+)?([A-Za-z_][\w.\- ]{0,39}?)\s*=\s*(.*)$')
LABELLED = re.compile(r'^([A-Za-z][\w.\-/ ()]{0,39}?)\s*:\s*(.*)$')
CREDENTIAL_URL = re.compile(r'^[A-Za-z][A-Za-z0-9+.\-]*://[^/:@\s]*:([^/@\s]+)@')
PLAIN_URL = re.compile(r'^[A-Za-z][A-Za-z0-9+.\-]*://')
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$')
HOSTNAME = re.compile(r'^[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+(:\d+)?$')
IPV6 = re.compile(r'^[0-9A-Fa-f:]+(/\d+)?$')
DATE = re.compile(r'^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$')
COLON_HEX = re.compile(r'^([0-9A-Fa-f]{2}:){7,}[0-9A-Fa-f]{2}$')
PUBLIC_KEY = re.compile(r'^(ssh-|ecdsa-|sk-ssh|sk-ecdsa|age1)')
HEX = re.compile(r'^[0-9A-Fa-f]+$')
PEM = re.compile(r'^-----(BEGIN|END) ([A-Z0-9 ]+)-----$')
COMMENT = re.compile(r'^(#|;|//|--+\s*$|==+\s*$|\*\*+\s*$)')
SECTION = re.compile(r'^\[[^\[\]]*\]$')


class FileResult:
    def __init__(self, name):
        self.name = name
        self.values = []
        self.skipped = []
        self.status = 'ok'

    def take(self, value):
        self.values.append(value)

    def skip(self, line_number):
        if line_number not in self.skipped:
            self.skipped.append(line_number)


def label_tokens(label):
    label = re.sub(r'\([^)]*\)', ' ', label)
    label = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', label)
    tokens = [token.rstrip('0123456789')
              for token in re.split(r'[^A-Za-z0-9]+', label.lower()) if token]
    return [token for token in tokens if token]


def label_head(tokens):
    """Words before 'for'/'of'/'is': 'password for router' is about the password."""
    for index, token in enumerate(tokens):
        if index and token in CONNECTORS:
            return tokens[:index]
    return tokens


def is_secret_label(label):
    tokens = label_tokens(label)
    if not tokens or any(token.startswith('pub') for token in tokens):
        return False
    head = label_head(tokens)
    last = head[-1]
    # The label must END in a secret word: 'key rotation' or 'password policy' are about
    # something else, and the value after them is ordinary prose.
    return last in SECRET_WORDS or last.endswith(SECRET_SUFFIXES)


def is_public_label(label):
    tokens = label_tokens(label)
    return bool(tokens) and (any(t.startswith('pub') for t in tokens) or tokens[-1] in DESCRIPTOR_WORDS)


def is_high_entropy(value):
    if len(value) < 16 or re.search(r'\s', value):
        return False
    if HEX.match(value):
        return bool(re.search(r'\d', value)) and bool(re.search(r'[A-Fa-f]', value))
    segments = [part for part in re.split(r'[^A-Za-z0-9]+', value) if part]
    if len(segments) > 1 and all(part.isalpha() or part.isdigit() for part in segments):
        return False  # words and numbers joined by separators (user_name_01), not random
    classes = (bool(re.search(r'[a-z]', value)), bool(re.search(r'[A-Z]', value)),
               bool(re.search(r'\d', value)), bool(re.search(r'[^A-Za-z0-9]', value)))
    return sum(classes) >= 3


def strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
        return value[1:-1], True
    return value, False


def is_ordinary(value):
    lowered = value.lower()
    if lowered in PLACEHOLDERS:
        return True
    if (PLAIN_URL.match(value) or EMAIL.match(value) or DATE.match(value) or COLON_HEX.match(value)
            or PUBLIC_KEY.match(value) or value.startswith(('/', './', '../', '~/'))):
        return True
    if HOSTNAME.match(value) and not is_high_entropy(value.split(':')[0]):
        return True
    if ':' in value and IPV6.match(value) and not HEX.match(value):
        return True
    return False


def candidate(raw):
    """Classify one raw value: ('take', text) or (reason, None)."""
    value, quoted = strip_quotes(raw)
    if not value:
        return 'empty', None
    url = CREDENTIAL_URL.match(value)
    if url:
        password = url.group(1)
        return ('take', password) if len(password) >= MIN_VALUE_LENGTH else ('short', None)
    if is_ordinary(value):
        return 'ordinary', None
    if not quoted and re.search(r'\s', value):
        return 'spaces', None
    if len(value) < MIN_VALUE_LENGTH:
        return 'short', None
    return 'take', value


def handle_labelled(result, line_number, label, raw):
    """A label/value pair: take it if the label is secret-like or the value is high-entropy."""
    if raw.lstrip().startswith('{'):
        try:
            leaves = json.loads(raw)
        except ValueError:
            result.skip(line_number)
            return
        walk_json(result, leaves, label, None)
        return
    reason, text = candidate(raw)
    if reason == 'empty':
        return
    if is_secret_label(label):
        if text is None:
            result.skip(line_number)
        else:
            result.take(text)
    elif text is not None and not is_public_label(label) and is_high_entropy(strip_quotes(raw)[0]):
        result.take(text)
    elif text is not None and CREDENTIAL_URL.match(strip_quotes(raw)[0]):
        result.take(text)


def locate(lines, key, used):
    needle = re.compile(re.escape(json.dumps(key)) + r'\s*:')
    for index, line in enumerate(lines, 1):
        if index not in used and needle.search(line):
            used.add(index)
            return index
    return 1


def walk_json(result, node, key, lines, used=None):
    """Visit string leaves; ``lines`` (raw text lines) only locates skips."""
    used = set() if used is None else used
    if isinstance(node, dict):
        for child_key, child in node.items():
            walk_json(result, child, str(child_key), lines, used)
    elif isinstance(node, list):
        for child in node:
            walk_json(result, child, key, lines, used)
    elif isinstance(node, str):
        reason, text = candidate(node)
        if reason == 'empty':
            return
        secret_label = is_secret_label(key)
        if text is not None and (secret_label or (not is_public_label(key) and is_high_entropy(node))):
            result.take(text)
        elif secret_label and lines is not None:
            result.skip(locate(lines, key, used))


def classify_json(result, text, lines):
    try:
        document = json.loads(text)
    except ValueError as error:
        line = getattr(error, 'lineno', 1)
        result.status = f'json parse error at line {line}'
        for number, content in enumerate(lines, 1):
            if content.strip():
                result.skip(number)
        return False
    walk_json(result, document, '', lines)
    return True


def classify_lines(result, lines):
    in_public_pem = False
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if not text:
            continue
        pem = PEM.match(text)
        if pem:
            in_public_pem = pem.group(1) == 'BEGIN' and 'PUBLIC' in pem.group(2)
            continue
        if in_public_pem or COMMENT.match(text) or SECTION.match(text):
            continue
        assignment = ASSIGNMENT.match(text)
        if assignment and assignment.group(2).strip('= \t'):
            handle_labelled(result, number, assignment.group(1).strip(), assignment.group(2))
            continue
        labelled = LABELLED.match(text)
        if labelled and not labelled.group(2).startswith('//'):
            handle_labelled(result, number, labelled.group(1).strip(), labelled.group(2))
            continue
        if not re.search(r'\s', text):
            reason, value = candidate(text)
            if value is not None and (CREDENTIAL_URL.match(text) or is_high_entropy(text)):
                result.take(value)
            elif reason == 'ordinary':
                continue
            else:
                result.skip(number)
            continue
        result.skip(number)


def classify_text(result, text):
    lines = [line.rstrip('\r') for line in text.split('\n')]
    nonblank = [(number, line) for number, line in enumerate(lines, 1) if line.strip()]
    if not nonblank:
        result.status = 'empty'
        return
    stripped = text.strip()
    if stripped.startswith('{'):
        classify_json(result, stripped, lines)
        return
    if stripped.startswith('['):
        try:
            json.loads(stripped)
        except ValueError:
            pass
        else:
            classify_json(result, stripped, lines)
            return
    if len(nonblank) == 1 and not re.search(r'\s', nonblank[0][1].strip()):
        number, line = nonblank[0]
        assignment = ASSIGNMENT.match(line.strip())
        if assignment and assignment.group(2).strip('= \t'):
            classify_lines(result, lines)
            return
        reason, value = candidate(line)
        if value is None or is_public_label(Path(result.name).stem):
            result.skip(number)  # e.g. username.txt: a descriptor, not a secret
        else:
            result.take(value)
        return
    classify_lines(result, lines)


def read_text(path):
    """Return the decoded text, or a status string when the file is not text."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None, 'unreadable'
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            return None, 'not a regular file'
        if info.st_size > MAX_FILE_BYTES:
            return None, 'too large'
        with os.fdopen(descriptor, 'rb', closefd=False) as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None, 'unreadable'
    finally:
        os.close(descriptor)
    if b'\x00' in data:
        return None, 'binary'
    try:
        return data.decode('utf-8-sig'), None
    except UnicodeDecodeError:
        return None, 'binary'


def process_file(path, name):
    result = FileResult(name)
    text, status = read_text(path)
    if text is None:
        result.status = status
        return result
    try:
        classify_text(result, text)
    except Exception as error:  # report the class only: messages may echo content
        result.values = []
        result.status = f'error: {type(error).__name__}'
    return result


def walk(keys_dir):
    results = []

    def unreadable(error):  # class and path only: never the OS message
        result = FileResult(str(Path(error.filename).relative_to(keys_dir)) if error.filename else '.')
        result.status = UNREADABLE_DIRECTORY
        results.append(result)

    for directory, subdirs, files in os.walk(keys_dir, followlinks=False, onerror=unreadable):
        subdirs.sort()
        for subdir in subdirs:
            if (Path(directory) / subdir).is_symlink():
                result = FileResult(str((Path(directory) / subdir).relative_to(keys_dir)))
                result.status = 'symlink skipped'
                results.append(result)
        for filename in sorted(files):
            path = Path(directory) / filename
            name = str(path.relative_to(keys_dir))
            if filename.lower() in SKIPPED_NAMES:
                continue
            if path.is_symlink():
                result = FileResult(name)
                result.status = 'symlink skipped'
                results.append(result)
                continue
            results.append(process_file(path, name))
    return results


def format_result(result):
    skipped = ','.join(map(str, sorted(result.skipped))) or '-'
    note = '' if result.status == 'ok' else f' [{result.status}]'
    return (f'{result.name}: extracted={len(result.values)} '
            f'skipped={len(result.skipped)} skipped_lines={skipped}{note}')


def run(argv):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--keys-dir', type=Path, required=True)
    parser.add_argument('--file', type=Path, default=None)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if not args.keys_dir.is_dir():
        print(f'error: keys directory does not exist: {args.keys_dir}', file=sys.stderr)
        return 2
    target = args.file or default_denylist_path()
    results = walk(args.keys_dir)
    for result in results:
        print(format_result(result))
    blocked = [result for result in results if result.status == UNREADABLE_DIRECTORY]
    if blocked:
        print(f'warning: {len(blocked)} unreadable directory(ies) not scanned; secrets inside '
              'them are NOT in the denylist', file=sys.stderr)
    values = [value for result in results for value in result.values]
    skipped = sum(len(result.skipped) for result in results)
    print(f'total: files={len(results)} extracted={len(values)} skipped={skipped}')
    if not values:
        print('error: no secret values found; denylist not touched', file=sys.stderr)
        return 2
    added = add_fingerprints(values, target, dry_run=args.dry_run)
    if args.dry_run:
        print(f'dry run: {added} new fingerprint(s) would be added to {target}; nothing written')
    else:
        print(f'{added} new fingerprint(s) added to {target}')
    return 3 if blocked else 0


def main(argv=None):
    try:
        return run(argv)
    except SystemExit:
        raise
    except Exception as error:  # class name only: messages and tracebacks may echo content
        print(f'error: internal failure ({type(error).__name__})', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
