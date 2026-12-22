"""Focused regression for the WireGuard recipe in references/redaction.md (#1263).

Runs the documented config filter against synthetic configs and checks that a
small detector flags the unfiltered output (positive control) and passes the
filtered output. No live WireGuard state, config, or key is read.

Two oracles are kept apart. The runtime grammar mirrors wg(8): config_read_line
in upstream wireguard-tools src/config.c cuts a line at '#', drops the ASCII
whitespace bytes char_is_space accepts (src/ctype.h: 9-13 and 32), and get_value
matches key names with strncasecmp. Output redaction is stricter: a key
assignment that wg ignores because it is commented out still prints a key
value, so the credential oracle also flags assignments beginning after any
character outside ASCII letters and digits.
"""

import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

REFERENCE = Path(__file__).resolve().parents[1] / "references" / "redaction.md"

SYNTHETIC_PRIVATE = "SYNTHETIC_wg_private_AAAAAAAAAAAAAAAAAAAAAAAA="
SYNTHETIC_PSK_A = "SYNTHETIC_wg_psk_a_BBBBBBBBBBBBBBBBBBBBBBBBBB="
SYNTHETIC_PSK_B = "SYNTHETIC_wg_psk_b_CCCCCCCCCCCCCCCCCCCCCCCCCC="
SYNTHETIC_PUBLIC = "SYNTHETIC_wg_public_DDDDDDDDDDDDDDDDDDDDDDDDD="
SECRET_VALUES = (SYNTHETIC_PRIVATE, SYNTHETIC_PSK_A, SYNTHETIC_PSK_B)

# Spacing variants a hand-edited or wg-quick generated config commonly uses.
COMMON_CONFIG = f"""\
[Interface]
Address = 10.0.0.1/24
ListenPort = 51820
PrivateKey = {SYNTHETIC_PRIVATE}

[Peer]
PublicKey = {SYNTHETIC_PUBLIC}
PresharedKey={SYNTHETIC_PSK_A}
AllowedIPs = 10.0.0.2/32
Endpoint = 192.0.2.10:51820

[Peer]
PublicKey = {SYNTHETIC_PUBLIC}
\tPresharedKey\t=  {SYNTHETIC_PSK_B}
AllowedIPs = 10.0.0.3/32
PersistentKeepalive = 25
"""

# Key-name spellings wg(8) accepts: any case, whitespace anywhere in the line.
CASE_AND_SPACING_VARIANTS = f"""\
[interface]
address = 10.0.0.1/24
privatekey = {SYNTHETIC_PRIVATE}
# PrivateKey is kept in a root-only file; no value is assigned here.
PostUp = wg set %i private-key /etc/wireguard/wg0.key

[PEER]
publickey = {SYNTHETIC_PUBLIC}
PRESHAREDKEY={SYNTHETIC_PSK_A}
  presharedKey  =  {SYNTHETIC_PSK_B}
Private Key = {SYNTHETIC_PRIVATE}
pReShArEdKeY\t=\t{SYNTHETIC_PSK_A}\r
AllowedIPs = 10.0.0.2/32
"""

# Commented-out, disabled and trailing-comment assignments; wg ignores or
# rejects them, but each line still carries a key value.
COMMENTED_KEY_VARIANTS = f"""\
[Interface]
# PrivateKey = {SYNTHETIC_PRIVATE}
#PresharedKey={SYNTHETIC_PSK_A}
  ##  privatekey  =  {SYNTHETIC_PRIVATE}
#\tPRESHAREDKEY\t=\t{SYNTHETIC_PSK_B}\r
# Private Key = {SYNTHETIC_PRIVATE}
Address = 10.0.0.1/24 # PresharedKey = {SYNTHETIC_PSK_A}
; PrivateKey = {SYNTHETIC_PRIVATE}
// presharedkey = {SYNTHETIC_PSK_B}
"""

# Whitespace separates an exact key name from preceding comment words.
WORD_PREFIXED_COMMENT_VARIANTS = f"""\
# old PrivateKey = {SYNTHETIC_PRIVATE}
#backup PrivateKey={SYNTHETIC_PRIVATE}
# peer2 PresharedKey = {SYNTHETIC_PSK_A}
Address = 10.0.0.1/24 # was PrivateKey = {SYNTHETIC_PRIVATE}
; saved\tpReShArEd\tKeY\f = {SYNTHETIC_PSK_B}
// inactive\tpRiVaTe\vKeY\t= {SYNTHETIC_PRIVATE}\r
"""

NON_ASCII_PREFIX_VARIANTS = f"""\
#éPrivateKey = {SYNTHETIC_PRIVATE}
;ΩpReShArEdKey={SYNTHETIC_PSK_B}
"""

# Comments that mention key names without assigning a value must survive.
BENIGN_COMMENTS = f"""\
[Interface]
# PrivateKey is kept in a root-only file
# rotate the PresharedKey yearly; see the runbook
# plain comment
ListenPort = 51820 # default port
[Peer]
# peer PublicKey = {SYNTHETIC_PUBLIC}
PublicKey = {SYNTHETIC_PUBLIC}
"""

BENIGN_PREFIXED_LINES = """\
# old NotPrivateKey = example label
# peer2 PresharedKeyId = sample
# éPrivateKey stays in the vault
# Private\u2003Key = heading
# PrİvateKey = heading
ListenPort = 51820 # peer2 PresharedKey rotation note\r
"""

# The pre-#1263-round-1 recipe; kept as a mutant the detector must catch.
SUPERSEDED_CASE_SENSITIVE_RECIPE = (
    r"/^[[:space:]]*\(PrivateKey\|PresharedKey\)[[:space:]]*=/d")

# The #1263 round-1 recipe: wg grammar only, so it keeps commented key values.
SUPERSEDED_ACTIVE_ONLY_RECIPE = (
    r"h;s/[[:space:]]//g;/^\(privatekey\|presharedkey\)=/Id;g")

# The #1263 round-2 recipe: compaction erases boundaries after comment words.
SUPERSEDED_COMPACT_RECIPE = (
    r"h;s/[[:space:]]//g;/\(^\|[^[:alnum:]]\)\(privatekey\|presharedkey\)=/Id;g")

# Exactly the subcommands redaction.md documents; adding one is a reviewed edit.
KEY_FREE_SUBCOMMANDS = {
    "listen-port", "peers", "allowed-ips", "latest-handshakes", "endpoints",
}


# char_is_space in upstream src/ctype.h; Python's \s also matches Unicode spaces.
WG_SPACE = r"[\t\n\v\f\r ]"
KEY_ASSIGNMENT = r"(privatekey|presharedkey)="
ASCII_CASELESS = re.ASCII | re.I


def wg_parses_as_key_line(line):
    """Runtime grammar of wg(8): cut at '#', drop ASCII space, match caselessly."""
    compact = re.sub(WG_SPACE, "", line.split("#", 1)[0])
    return re.match(KEY_ASSIGNMENT, compact, ASCII_CASELESS) is not None


def exposes_key_assignment(line):
    """Credential oracle: an active, commented-out or disabled key assignment."""
    for candidate in re.finditer(r"(?<![A-Za-z0-9])p", line, ASCII_CASELESS):
        compact = re.sub(WG_SPACE, "", line[candidate.start():])
        if re.match(KEY_ASSIGNMENT, compact, ASCII_CASELESS):
            return True
    return False


def wireguard_leaks(text):
    """Return rule IDs for WireGuard secrets in text; never the matched values."""
    rules = []
    if any(exposes_key_assignment(line) for line in text.split("\n")):
        rules.append("wg-key-assignment")
    if any(value in text for value in SECRET_VALUES):
        rules.append("wg-synthetic-secret-value")
    return rules


def wireguard_section():
    text = REFERENCE.read_text()
    match = re.search(r"^## WireGuard \(`wg0`\)\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if match is None:
        raise AssertionError("redaction.md has no WireGuard (`wg0`) section")
    return match.group(1)


def fenced_commands(section):
    lines = []
    for block in re.findall(r"^```sh\n(.*?)^```", section, re.M | re.S):
        lines.extend(line for line in block.splitlines() if line.strip())
    return lines


def config_recipe():
    """Return the documented sed invocation; require sed itself to read wg0.conf."""
    candidates = [line for line in fenced_commands(wireguard_section())
                  if "wg0.conf" in line]
    if len(candidates) != 1:
        raise AssertionError(f"expected one config recipe, found {len(candidates)}")
    lexer = shlex.shlex(candidates[0], posix=True, punctuation_chars="|")
    tokens = list(lexer)
    reader = tokens[:tokens.index("|")] if "|" in tokens else tokens
    env = None
    if reader and reader[0].startswith("LC_ALL="):
        locale = reader.pop(0).split("=", 1)[1]
        env = dict(os.environ, LC_ALL=locale)
    if reader[:-2] not in (["sed"], ["sed", "-E"]) or reader[-1:] != ["wg0.conf"]:
        raise AssertionError(f"config recipe must have sed read wg0.conf: {reader}")
    return reader[:-1], env


def run_recipe(config_text, script=None):
    argv, env = config_recipe() if script is None else (["sed", script], None)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "wg0.conf"
        path.write_bytes(config_text.encode("utf-8"))
        result = subprocess.run([*argv, str(path)], env=env,
                                capture_output=True, check=True)
    return result.stdout.decode("utf-8")


class WireGuardDetectorControlTests(unittest.TestCase):
    def test_detector_flags_unfiltered_common_config(self):
        self.assertEqual(wireguard_leaks(COMMON_CONFIG),
                         ["wg-key-assignment", "wg-synthetic-secret-value"])

    def test_detector_flags_dump_shaped_output(self):
        dump = (f"{SYNTHETIC_PRIVATE}\t{SYNTHETIC_PUBLIC}\t51820\toff\n"
                f"{SYNTHETIC_PUBLIC}\t{SYNTHETIC_PSK_A}\t192.0.2.10:51820\t"
                "10.0.0.2/32\t0\t0\t0\toff\n")
        self.assertIn("wg-synthetic-secret-value", wireguard_leaks(dump))

    def test_detector_passes_key_free_output(self):
        benign = f"peer: {SYNTHETIC_PUBLIC}\n  endpoint: 192.0.2.10:51820\n"
        self.assertEqual(wireguard_leaks(benign), [])

    def test_detector_flags_every_case_and_spacing_variant(self):
        key_lines = [line for line in CASE_AND_SPACING_VARIANTS.splitlines()
                     if any(value in line for value in SECRET_VALUES)]
        self.assertEqual(len(key_lines), 5)
        for line in key_lines:
            with self.subTest(line=line.split("=")[0]):
                self.assertEqual(wireguard_leaks(line), ["wg-key-assignment",
                                                         "wg-synthetic-secret-value"])

    def test_detector_ignores_comments_and_private_key_paths(self):
        benign = BENIGN_COMMENTS + (
            "PostUp = wg set %i private-key /etc/wireguard/wg0.key\n")
        self.assertEqual(wireguard_leaks(benign), [])

    def test_detector_flags_every_commented_key_assignment(self):
        key_lines = [line for line in COMMENTED_KEY_VARIANTS.splitlines()
                     if any(value in line for value in SECRET_VALUES)]
        self.assertEqual(len(key_lines), 8)
        for line in key_lines:
            with self.subTest(line=line.split("=")[0]):
                self.assertFalse(wg_parses_as_key_line(line))
                self.assertEqual(wireguard_leaks(line), ["wg-key-assignment",
                                                         "wg-synthetic-secret-value"])

    def test_detector_flags_active_only_recipe_on_commented_keys(self):
        # Mutant control: the round-1 recipe follows wg grammar and leaks these.
        leaked = run_recipe(COMMENTED_KEY_VARIANTS,
                            script=SUPERSEDED_ACTIVE_ONLY_RECIPE)
        self.assertEqual(wireguard_leaks(leaked), ["wg-key-assignment",
                                                   "wg-synthetic-secret-value"])

    def test_detector_flags_compact_recipe_on_word_prefixed_assignments(self):
        for line in WORD_PREFIXED_COMMENT_VARIANTS.split("\n")[:-1]:
            with self.subTest(prefix=line.rsplit("=", 2)[0]):
                leaked = run_recipe(line + "\n", script=SUPERSEDED_COMPACT_RECIPE)
                self.assertEqual(leaked, line + "\n")
                self.assertEqual(wireguard_leaks(leaked), ["wg-key-assignment",
                                                           "wg-synthetic-secret-value"])

    def test_detector_flags_superseded_recipe_on_variants(self):
        # Mutant control: the old case-sensitive recipe leaks these variants.
        leaked = run_recipe(CASE_AND_SPACING_VARIANTS,
                            script=SUPERSEDED_CASE_SENSITIVE_RECIPE)
        self.assertEqual(wireguard_leaks(leaked), ["wg-key-assignment",
                                                   "wg-synthetic-secret-value"])


class WireGuardConfigRecipeTests(unittest.TestCase):
    def test_recipe_removes_every_key_line_from_common_config(self):
        self.assertEqual(wireguard_leaks(run_recipe(COMMON_CONFIG)), [])

    def test_recipe_keeps_non_secret_lines(self):
        filtered = run_recipe(COMMON_CONFIG)
        expected = [line for line in COMMON_CONFIG.splitlines()
                    if "PrivateKey" not in line and "PresharedKey" not in line]
        self.assertEqual(filtered.splitlines(), expected)

    def test_recipe_removes_lowercase_key_names(self):
        config = f"[Interface]\nprivatekey = {SYNTHETIC_PRIVATE}\n"
        self.assertEqual(wireguard_leaks(run_recipe(config)), [])

    def test_recipe_removes_every_case_and_spacing_variant(self):
        self.assertEqual(wireguard_leaks(run_recipe(CASE_AND_SPACING_VARIANTS)), [])

    def test_recipe_keeps_non_secret_variant_lines_unchanged(self):
        filtered = run_recipe(CASE_AND_SPACING_VARIANTS)
        expected = [line for line in CASE_AND_SPACING_VARIANTS.split("\n")
                    if not exposes_key_assignment(line)]
        self.assertEqual(filtered.split("\n"), expected)

    def test_recipe_removes_commented_key_assignments(self):
        filtered = run_recipe(COMMENTED_KEY_VARIANTS)
        self.assertEqual(wireguard_leaks(filtered), [])
        self.assertEqual(filtered, "[Interface]\n")

    def test_recipe_removes_word_prefixed_comment_assignments(self):
        self.assertEqual(run_recipe(WORD_PREFIXED_COMMENT_VARIANTS), "")

    def test_recipe_removes_assignments_after_non_ascii_prefixes(self):
        self.assertEqual(run_recipe(NON_ASCII_PREFIX_VARIANTS), "")

    def test_recipe_keeps_benign_prefixed_lines_unchanged(self):
        self.assertEqual(run_recipe(BENIGN_PREFIXED_LINES), BENIGN_PREFIXED_LINES)

    def test_recipe_keeps_benign_comments_unchanged(self):
        self.assertEqual(run_recipe(BENIGN_COMMENTS), BENIGN_COMMENTS)


class WireGuardOracleTests(unittest.TestCase):
    def test_grammar_oracle_uses_wg_ascii_whitespace(self):
        self.assertTrue(wg_parses_as_key_line("Private\vKey\f=\tx"))
        self.assertFalse(wg_parses_as_key_line("Private\u00a0Key = x"))
        self.assertFalse(wg_parses_as_key_line("Private\u2003Key = x"))

    def test_grammar_oracle_ignores_comments(self):
        self.assertFalse(wg_parses_as_key_line("# PrivateKey = x"))
        self.assertFalse(wg_parses_as_key_line("Address = 10.0.0.1 # PrivateKey = x"))

    def test_credential_oracle_recognizes_prefixed_assignments_by_name(self):
        fixtures = WORD_PREFIXED_COMMENT_VARIANTS + NON_ASCII_PREFIX_VARIANTS
        for line in fixtures.split("\n")[:-1]:
            assignment = line.rsplit("=", 2)[0] + "= x"
            with self.subTest(assignment=assignment):
                self.assertFalse(wg_parses_as_key_line(assignment))
                self.assertEqual(wireguard_leaks(assignment), ["wg-key-assignment"])

    def test_credential_oracle_ignores_benign_prefixed_lines(self):
        self.assertEqual(wireguard_leaks(BENIGN_PREFIXED_LINES), [])

    def test_credential_oracle_covers_every_wg_key_line(self):
        fixtures = (COMMON_CONFIG + CASE_AND_SPACING_VARIANTS
                    + COMMENTED_KEY_VARIANTS + BENIGN_COMMENTS)
        for line in fixtures.split("\n"):
            if wg_parses_as_key_line(line):
                with self.subTest(line=line.split("=")[0]):
                    self.assertTrue(exposes_key_assignment(line))


class WireGuardSubcommandTests(unittest.TestCase):
    def test_documented_show_subcommands_are_key_free(self):
        commands = [shlex.split(line) for line in fenced_commands(wireguard_section())
                    if line.startswith("wg ")]
        self.assertTrue(commands)
        for argv in commands:
            with self.subTest(argv=argv):
                self.assertEqual(argv[:3], ["wg", "show", "wg0"])
                self.assertEqual(len(argv), 4)
                self.assertIn(argv[3], KEY_FREE_SUBCOMMANDS)

    def test_no_fenced_command_dumps_raw_config(self):
        for line in fenced_commands(wireguard_section()):
            with self.subTest(line=line):
                self.assertNotRegex(line, r"\bwg\s+showconf\b|\bcat\b")


if __name__ == "__main__":
    unittest.main()
