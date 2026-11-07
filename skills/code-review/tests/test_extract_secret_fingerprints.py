"""Tests for extract_secret_fingerprints using invented fixtures in temp dirs only.

Every secret below is obviously fake (FAKE/NOTREAL) and avoids real provider
prefixes. Nothing here reads the real keys directory or the real denylist:
XDG_CONFIG_HOME is pointed at a temp dir for the whole module.
"""
import contextlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import extract_secret_fingerprints as extractor  # noqa: E402
from capture_common import digest  # noqa: E402


def fingerprint(value):
    return digest(value.encode())[:16]


# Single token, quoted/exported assignment, JSON, WireGuard, rclone, prose.
SINGLE = 'FAKE-single-token-NOTREAL-0001'
LOW_ENTROPY_SINGLE = 'notarealsinglevalue'
ASSIGNED = 'FAKE-assigned-NOTREAL-0002'
EXPORTED = 'FAKE exported with spaces NOTREAL'
JSON_PASSWORD = 'plainfakejsonpass'
JSON_BLOB = 'RkFLRS1maXh0dXJlLU5PVFJFQUwtYmxvYjAwMDM9'
JSON_TOKEN_NESTED = 'fakenestedtoken'
WG_PRIVATE = 'FAKEfixtureNOTREALwgPrivate0004000000='
WG_PRESHARED = 'FAKEfixtureNOTREALwgPreshared005000='
WG_PUBLIC = 'FAKEfixtureNOTREALwgPublic00060000000='
RCLONE_KEY = 'FAKE-rclone-key-NOTREAL-0007'
RCLONE_ACCESS = 'FAKErcloneAccessNOTREAL0008'
PROSE_PASSWORD = 'fakeprosepw'
PROSE_APP = 'Fk4e1-Nt9rL-aB2cD-eF3gH-iJ5kM'
PROSE_ENTROPY = 'Zq7-FAKE-NOTREAL-4kd9Wm2xPv'
PROSE_SPACES = 'two words fake'
URL_PASSWORD = 'FAKEurlpass-NOTREAL-0010'
ORDINARY_SECRET_LABELS = 'password'  # a value that must not be fingerprinted
README_VALUE = '-'.join(['README', 'FAKE', 'NOTREAL', '9999'])  # assembled at runtime


def text_lines(*lines):
    """Join fixture lines so no 'Label: value\\nNext:' run sits in this source file."""
    return '\n'.join(lines) + '\n'

ALL_SECRETS = [SINGLE, LOW_ENTROPY_SINGLE, ASSIGNED, EXPORTED, JSON_PASSWORD, JSON_BLOB,
               JSON_TOKEN_NESTED, WG_PRIVATE, WG_PRESHARED, RCLONE_KEY, RCLONE_ACCESS,
               PROSE_PASSWORD, PROSE_APP, PROSE_ENTROPY, URL_PASSWORD]
NEVER_TAKEN = [WG_PUBLIC, 'alice', 'alice@example.invalid', 'files.example.invalid',
               'https://files.example.invalid/remote.php', '2026-09-09', '192.0.2.10',
               ORDINARY_SECRET_LABELS, 'PASSWORD', 'ssh-ed25519 AAAAFAKE fixture',
               'ab:cd:ef:01:23:45:67:89:ab:cd', PROSE_SPACES]


def write(root, relative, content, mode=None):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if mode is not None:
        path.chmod(mode)
    return path


def build_fixtures(keys):
    write(keys, 'actual-server-password.txt', SINGLE + '\n')
    write(keys, 'low-entropy-token', LOW_ENTROPY_SINGLE + '\n')
    write(keys, 'b2-nas-cloudsync.txt',
          f'# fixture comment with spaces\nB2_ACCOUNT=acct0001\nB2_APP_KEY="{ASSIGNED}"\n')
    write(keys, 'vikunja-delegated.env',
          '# comment line one\n# comment line two\n'
          f"export VIKUNJA_TOKEN='{EXPORTED}'\nVIKUNJA_URL=https://files.example.invalid/api\n"
          'VIKUNJA_USER=alice\n')
    write(keys, 'ntfy-nas-identity.json',
          '{\n  "user": "alice",\n  "password": "%s",\n  "url": "https://files.example.invalid",\n'
          '  "nested": {"auth_token": "%s"},\n  "created": "2026-09-09T10:00:00Z"\n}\n'
          % (JSON_PASSWORD, JSON_TOKEN_NESTED))
    write(keys, 'pbs-key.json',
          '{"kdf":null,"created":"2026-09-09T10:00:00+00:00","data":"%s",'
          '"fingerprint":"ab:cd:ef:01:23:45:67:89:ab:cd"}\n' % JSON_BLOB)
    write(keys, 'pi3-wireguard/wg0.conf',
          '[Interface]\nPrivateKey = %s\nAddress = 192.0.2.10/32\nDNS = 192.0.2.1\n\n'
          '[Peer]\nPublicKey = %s\nPresharedKey = %s\nEndpoint = files.example.invalid:51820\n'
          'AllowedIPs = 0.0.0.0/0\n' % (WG_PRIVATE, WG_PUBLIC, WG_PRESHARED))
    write(keys, 'b2-rclone.conf',
          '[remote]\ntype = b2\naccount = alice\nkey = %s\n'
          'token = {"access_token":"%s","expiry":"2026-09-09T10:00:00Z"}\n' % (RCLONE_KEY, RCLONE_ACCESS))
    write(keys, 'nextcloud-creds.txt', text_lines(
        'Nextcloud login', 'Username: alice', 'Email: alice@example.invalid',
        'Password: ' + PROSE_PASSWORD, 'Server: files.example.invalid', 'Created: 2026-09-09',
        'Login URL: https://alice:' + URL_PASSWORD + '@files.example.invalid/',
        'Public key: ssh-ed25519 AAAAFAKE fixture',
        'Fingerprint: ab:cd:ef:01:23:45:67:89:ab:cd', 'Phone: ' + PROSE_APP,
        'Laptop token: ' + PROSE_ENTROPY, 'Password hint: password', 'Password: password',
        'Password: ' + PROSE_SPACES, 'free prose that cannot be classified'))
    write(keys, 'README.md', text_lines('Password: ' + README_VALUE))


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = extractor.main(argv)
    return code, out.getvalue(), err.getvalue()


class ExtractorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.keys = self.tmp / 'keys'
        self.keys.mkdir()
        self.denylist = self.tmp / 'out' / 'fingerprints'
        guard = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.tmp / 'xdg')})
        guard.start()
        self.addCleanup(guard.stop)

    def run_extract(self, *extra):
        return run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist), *extra])

    def stored(self):
        return set(self.denylist.read_text().split())

    def test_every_format_is_extracted_and_ordinary_words_are_not(self):
        build_fixtures(self.keys)
        code, out, err = self.run_extract()
        self.assertEqual(code, 0, err)
        stored = self.stored()
        for secret in ALL_SECRETS:
            self.assertIn(fingerprint(secret), stored, 'a fixture secret was missed')
        for ordinary in NEVER_TAKEN + [README_VALUE]:
            self.assertNotIn(fingerprint(ordinary), stored, 'an ordinary value was fingerprinted')
        self.assertEqual(len(stored), len(set(ALL_SECRETS)))

    def test_per_file_counts_and_skipped_line_numbers(self):
        build_fixtures(self.keys)
        _, out, _ = self.run_extract()
        by_name = {line.split(':')[0]: line for line in out.splitlines() if ': extracted=' in line}
        self.assertIn('extracted=1 skipped=0 skipped_lines=-', by_name['actual-server-password.txt'])
        self.assertIn('extracted=2 skipped=0', by_name['pi3-wireguard/wg0.conf'])
        self.assertIn('extracted=2 skipped=0', by_name['b2-rclone.conf'])
        # Free prose, a placeholder value, a spaced value and more prose are skipped, never guessed.
        self.assertRegex(by_name['nextcloud-creds.txt'], r'skipped=4 skipped_lines=1,13,14,15\b')
        self.assertNotIn('README.md', out)
        self.assertRegex(out, r'total: files=\d+ extracted=\d+ skipped=4')

    def test_label_word_is_not_a_value(self):
        write(self.keys, 'prose.txt', text_lines('password: password', 'Secret: none', 'Token: TOKEN'))
        write(self.keys, 'real.txt', text_lines('password: ' + 'fakerealpw1'))
        code, out, _ = self.run_extract()
        self.assertEqual(code, 0)
        self.assertEqual(self.stored(), {fingerprint('fakerealpw1')})
        self.assertIn('prose.txt: extracted=0 skipped=3', out)

    def test_credential_url_takes_only_the_password(self):
        write(self.keys, 'urls.txt', f'Login: https://alice:{URL_PASSWORD}@files.example.invalid/x\n'
                                     'Docs: https://files.example.invalid/\n')
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint(URL_PASSWORD)})

    def test_public_pem_block_ignored(self):
        write(self.keys, 'pub.pem', '-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEfake\n'
                                    '-----END PUBLIC KEY-----\nPassword: fakepempw1\n')
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint('fakepempw1')})

    def test_zero_values_exits_2_and_writes_nothing(self):
        write(self.keys, 'ordinary.txt', 'Username: alice\nServer: files.example.invalid\n')
        code, _, err = self.run_extract()
        self.assertEqual(code, 2)
        self.assertIn('no secret values', err)
        self.assertFalse(self.denylist.exists())

    def test_missing_keys_dir_is_refused(self):
        code, _, err = run_main(['--keys-dir', str(self.tmp / 'absent'), '--file', str(self.denylist)])
        self.assertEqual(code, 2)
        self.assertIn('does not exist', err)
        self.assertFalse(self.denylist.exists())
        self.assertFalse((self.tmp / 'xdg').exists())

    def test_keys_dir_is_required(self):
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            extractor.main(['--file', str(self.denylist)])
        self.assertEqual(raised.exception.code, 2)

    def test_dry_run_writes_nothing_but_reports_the_same_counts(self):
        build_fixtures(self.keys)
        _, dry_out, _ = self.run_extract('--dry-run')
        self.assertFalse(self.denylist.exists())
        self.assertFalse(self.denylist.parent.exists())
        self.assertIn('nothing written', dry_out)
        _, real_out, _ = self.run_extract()
        total = lambda text: next(l for l in text.splitlines() if l.startswith('total:'))  # noqa: E731
        self.assertEqual(total(dry_out), total(real_out))
        self.assertIn(f'{len(self.stored())} new fingerprint(s) would be added', dry_out)

    def test_dry_run_leaves_an_existing_denylist_untouched(self):
        build_fixtures(self.keys)
        self.denylist.parent.mkdir(parents=True)
        self.denylist.write_text('0123456789abcdef\n')
        self.denylist.chmod(0o600)
        before = (self.denylist.read_bytes(), self.denylist.stat().st_mtime_ns)
        self.run_extract('--dry-run')
        self.assertEqual((self.denylist.read_bytes(), self.denylist.stat().st_mtime_ns), before)

    def test_rerun_is_idempotent(self):
        build_fixtures(self.keys)
        self.run_extract()
        first = self.denylist.read_bytes()
        code, out, _ = self.run_extract()
        self.assertEqual(code, 0)
        self.assertIn('0 new fingerprint(s) added', out)
        self.assertEqual(self.denylist.read_bytes(), first)

    def test_denylist_mode_is_600_created_and_tightened(self):
        build_fixtures(self.keys)
        self.run_extract()
        self.assertEqual(stat.S_IMODE(self.denylist.stat().st_mode), 0o600)
        self.denylist.chmod(0o644)
        write(self.keys, 'extra.txt', 'FAKE-extra-token-NOTREAL-0011\n')
        self.run_extract()
        self.assertEqual(stat.S_IMODE(self.denylist.stat().st_mode), 0o600)

    def test_stores_fingerprints_only(self):
        build_fixtures(self.keys)
        self.run_extract()
        text = self.denylist.read_text()
        for secret in ALL_SECRETS:
            self.assertNotIn(secret, text)
        for line in text.split():
            self.assertRegex(line, r'^[0-9a-f]{16}$')

    def test_symlinks_are_skipped_and_not_followed(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        write(outside, 'linked.txt', 'FAKE-linked-NOTREAL-0012\n')
        write(self.keys, 'real.txt', 'FAKE-real-token-NOTREAL-0013\n')
        (self.keys / 'link.txt').symlink_to(outside / 'linked.txt')
        (self.keys / 'linkdir').symlink_to(outside, target_is_directory=True)
        _, out, _ = self.run_extract()
        self.assertEqual(self.stored(), {fingerprint('FAKE-real-token-NOTREAL-0013')})
        self.assertIn('link.txt: extracted=0 skipped=0 skipped_lines=- [symlink skipped]', out)
        self.assertIn('linkdir: extracted=0 skipped=0 skipped_lines=- [symlink skipped]', out)

    @unittest.skipIf(os.geteuid() == 0, 'root can list mode 000 directories')
    def test_unreadable_directory_is_reported_and_fails_the_run_visibly(self):
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0030\n')
        hidden_secret = 'FAKE-hidden-dir-NOTREAL-0031'
        write(self.keys, 'noaccess/inner.txt', hidden_secret + '\n')
        write(self.keys, 'outer/noaccess2/inner.txt', hidden_secret + '2\n')
        for relative in ('noaccess', 'outer/noaccess2'):
            (self.keys / relative).chmod(0)
            self.addCleanup((self.keys / relative).chmod, 0o700)
        for extra in ((), ('--dry-run',)):
            code, out, err = self.run_extract(*extra)
            self.assertEqual(code, 3, err)
            self.assertIn('noaccess: extracted=0 skipped=0 skipped_lines=- [unreadable directory]', out)
            self.assertIn('outer/noaccess2: extracted=0 skipped=0 skipped_lines=- [unreadable directory]', out)
            self.assertIn('warning: 2 unreadable director', err)
            self.assertNotIn(hidden_secret, out + err)
        # The readable part is still fingerprinted (the first, non-dry run wrote it).
        self.assertEqual(self.stored(), {fingerprint('FAKE-ok-token-NOTREAL-0030')})

    @unittest.skipIf(os.geteuid() == 0, 'root can list mode 000 directories')
    def test_unreadable_keys_dir_itself_fails(self):
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0032\n')
        self.keys.chmod(0)
        self.addCleanup(self.keys.chmod, 0o700)
        code, out, err = self.run_extract('--dry-run')
        self.assertNotEqual(code, 0)
        self.assertIn('[unreadable directory]', out)
        self.assertIn('warning:', err)

    def test_ordinary_words_are_not_taken_and_real_secrets_still_are(self):
        real = 'FAKE-real-prose-NOTREAL-0033'
        write(self.keys, 'notes.txt', text_lines(
            'Key rotation: quarterly-review', 'Password policy: unchanged',
            'Password manager: bitwarden', 'Token holder: matthewemery',
            'Login: matthew_emery_01', 'Password: unchanged', 'Laptop token: ' + real))
        write(self.keys, 'username.txt', 'matthewemery\n')
        code, out, err = self.run_extract()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stored(), {fingerprint(real)})
        self.assertIn('username.txt: extracted=0 skipped=1', out)
        for word in ('quarterly-review', 'unchanged', 'bitwarden', 'matthewemery', 'matthew_emery_01'):
            self.assertNotIn(word, out + err)

    def test_real_secrets_under_looser_labels_are_still_taken(self):
        values = ['FAKE-for-router-NOTREAL-0034', 'FAKE-numbered-NOTREAL-0035', 'fakeplainpassword']
        write(self.keys, 'labels.txt',
              'Password for router: %s\nKey 1: %s\nPassword 2 (old): %s\n' % tuple(values))
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint(v) for v in values})

    def test_secret_word_after_a_connector_is_still_taken(self):
        # P1: base extracted all four; the connector cut must not drop three of them.
        values = ['fakebackuppw01', 'fakecopykey0002', 'fakeremindertk03', 'fakerouterpw004']
        write(self.keys, 'labels.txt', text_lines(
            'Backup of password: ' + values[0], 'Copy of key: ' + values[1],
            'Reminder for token: ' + values[2], 'Router password: ' + values[3]))
        code, out, err = self.run_extract()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stored(), {fingerprint(v) for v in values})
        self.assertIn('labels.txt: extracted=4 skipped=0', out)

    def test_secret_word_after_a_connector_in_json_and_assignments(self):
        values = ['fakejsonbackup01', 'fakeassignedcopy2']
        write(self.keys, 'a.json', '{"backup of password": "%s"}\n' % values[0])
        write(self.keys, 'b.env', text_lines('COPY_OF_KEY=' + values[1]))
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint(v) for v in values})

    def test_descriptor_named_single_token_files_with_secret_words_are_taken(self):
        # P2: a whole-file key named like api_key_file.txt is exactly the single-token shape.
        key_value = '-'.join(['FAKE', 'file', 'key', 'NOTREAL', '0101'])
        account_value = ''.join(['Gm4il', '-Fk3-', 'NotReal', '9z!Qx'])
        write(self.keys, 'api_key_file.txt', key_value + '\n')
        write(self.keys, 'gmail_account.txt', account_value + '\n')
        write(self.keys, 'username.txt', 'matthewemery\n')
        code, out, err = self.run_extract()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stored(), {fingerprint(key_value), fingerprint(account_value)})
        self.assertIn('username.txt: extracted=0 skipped=1', out)

    def test_low_entropy_value_in_descriptor_file_without_secret_word_is_skipped_and_counted(self):
        write(self.keys, 'gmail_account.txt', 'matthewemery\n')
        write(self.keys, 'real.txt', 'FAKE-real-token-NOTREAL-0102\n')
        _, out, _ = self.run_extract()
        self.assertIn('gmail_account.txt: extracted=0 skipped=1', out)

    def test_human_style_password_is_taken_under_a_neutral_label(self):
        # P3: separator-joined words plus a symbol; these were taken before the tightening.
        human = '-'.join(['Summer', 'Winter', '2024']) + '!x'
        write(self.keys, 'neutral.json', '{"misc": "%s"}\n' % human)
        write(self.keys, 'neutral.txt', text_lines('Remember: ' + human))
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint(human)})

    def test_plain_words_joined_by_separators_stay_ordinary(self):
        write(self.keys, 'names.txt', text_lines('Login: matthew_emery_01', 'Misc: Matthew-Emery-2026'))
        code, _, _ = self.run_extract()
        self.assertEqual(code, 2)  # nothing extracted

    @unittest.skipIf(os.geteuid() == 0, 'root can read mode 000 files')
    def test_unreadable_file_fails_the_run_visibly(self):
        # S2: a file we could not read may hold secrets that are NOT in the denylist.
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0103\n')
        locked = write(self.keys, 'locked.txt', 'FAKE-locked-NOTREAL-0104\n', 0)
        self.addCleanup(locked.chmod, 0o600)
        code, out, err = self.run_extract('--dry-run')
        self.assertEqual(code, 3, err)
        self.assertIn('locked.txt: extracted=0 skipped=0 skipped_lines=- [unreadable]', out)
        self.assertIn('warning: 1 file(s) could not be read', err)
        self.assertNotIn('FAKE-locked', out + err)

    def test_file_that_errors_in_the_classifier_fails_the_run_visibly(self):
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0105\n')
        real = extractor.classify_text

        def exploding(result, text):
            if result.name == 'bad.txt':
                raise ValueError('echo ' + text)
            real(result, text)

        write(self.keys, 'bad.txt', 'FAKE-bad-NOTREAL-0106\n')
        with patch.object(extractor, 'classify_text', exploding):
            code, out, err = self.run_extract('--dry-run')
        self.assertEqual(code, 3, err)
        self.assertIn('[error: ValueError]', out)
        self.assertIn('warning: 1 file(s) could not be read', err)
        self.assertNotIn('FAKE-bad', out + err)

    def test_documented_skips_do_not_fail_the_run(self):
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0107\n')
        (self.keys / 'blob.bin').write_bytes(b'\x00\x01')
        (self.keys / 'link.txt').symlink_to(self.keys / 'ok.txt')
        code, _, err = self.run_extract('--dry-run')
        self.assertEqual(code, 0, err)

    def test_symlink_records_come_from_one_helper(self):
        # S3: file and directory symlinks share a single record builder.
        record = extractor.symlink_result('some/link')
        self.assertEqual((record.name, record.status, record.values, record.skipped),
                         ('some/link', 'symlink skipped', [], []))

    def test_fixtures_in_this_file_pass_the_commit_secrets_gate_rules(self):
        # The gate refused the previous fixtures; keep this file clean without touching the gate.
        from capture_secrets import rule_findings
        for path in (Path(__file__), SCRIPTS / 'extract_secret_fingerprints.py',
                     Path(__file__).resolve().parents[1] / 'CAPTURE.md'):
            found = [(row['line'], row['rule']) for row in rule_findings(path.name, path.read_text())]
            self.assertEqual(found, [], path.name)

    def test_binary_and_oversized_files_are_skipped(self):
        write(self.keys, 'ok.txt', 'FAKE-ok-token-NOTREAL-0014\n')
        (self.keys / 'blob.bin').write_bytes(b'\x00\x01FAKE-binary-NOTREAL-0015\n')
        (self.keys / 'latin.txt').write_bytes(b'Password: ' + b'caf\xe9' + b'-FAKE-NOTREAL\n')
        (self.keys / 'big.txt').write_text('Password: ' + 'x' * (extractor.MAX_FILE_BYTES + 1) + '\n')
        _, out, _ = self.run_extract()
        self.assertIn('[binary]', out)
        self.assertIn('[too large]', out)

    def test_recurses_into_subdirectories(self):
        write(self.keys, 'a/b/c/deep.txt', 'FAKE-deep-token-NOTREAL-0017\n')
        self.run_extract()
        self.assertEqual(self.stored(), {fingerprint('FAKE-deep-token-NOTREAL-0017')})

    def test_default_denylist_path_is_used_when_file_omitted(self):
        write(self.keys, 'one.txt', 'FAKE-default-NOTREAL-0018\n')
        code, _, _ = run_main(['--keys-dir', str(self.keys)])
        default = self.tmp / 'xdg' / 'code-review' / 'secret-fingerprints'
        self.assertEqual(code, 0)
        self.assertTrue(default.is_file())


class NoValueLeakTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.keys = self.tmp / 'keys'
        self.keys.mkdir()
        self.denylist = self.tmp / 'out' / 'fingerprints'
        guard = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.tmp / 'xdg')})
        guard.start()
        self.addCleanup(guard.stop)
        self.malformed_secret = 'FAKE-malformed-json-NOTREAL-0020'
        self.unreadable_secret = 'FAKE-unreadable-NOTREAL-0021'
        build_fixtures(self.keys)
        write(self.keys, 'broken.json',
              '{\n  "password": "%s",\n  "oops": \n}\n' % self.malformed_secret)
        self.unreadable = write(self.keys, 'locked.txt', 'Password: %s\n' % self.unreadable_secret, 0o000)
        self.addCleanup(self.unreadable.chmod, 0o600)
        self.secrets = ALL_SECRETS + [self.malformed_secret, self.unreadable_secret, PROSE_SPACES]

    def assert_clean(self, *streams):
        for stream in streams:
            for secret in self.secrets:
                self.assertNotIn(secret, stream)

    def test_stdout_and_stderr_contain_no_values_in_process(self):
        code, out, err = run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist)])
        self.assertEqual(code, 3)  # locked.txt could not be read
        self.assert_clean(out, err)
        self.assertRegex(out, r'broken\.json: extracted=0 skipped=\d+ skipped_lines=[\d,]+ \[json parse error at line \d+\]')
        self.assertIn('locked.txt', out)

    def test_stdout_and_stderr_contain_no_values_as_subprocess(self):
        env = dict(os.environ, XDG_CONFIG_HOME=str(self.tmp / 'xdg'))
        proc = subprocess.run([sys.executable, str(SCRIPTS / 'extract_secret_fingerprints.py'),
                               '--keys-dir', str(self.keys), '--file', str(self.denylist), '--dry-run'],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 3, proc.stderr)  # locked.txt could not be read
        self.assert_clean(proc.stdout, proc.stderr)

    @unittest.skipIf(os.geteuid() == 0, 'root can read mode 000 files')
    def test_unreadable_file_is_reported_by_name_only(self):
        _, out, _ = run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist), '--dry-run'])
        self.assertIn('locked.txt: extracted=0 skipped=0 skipped_lines=- [unreadable]', out)
        self.assertNotIn(fingerprint(self.unreadable_secret), self.denylist.read_text()
                         if self.denylist.exists() else '')

    def test_oserror_text_is_never_echoed(self):
        real_open = os.open

        def failing(path, *args, **kwargs):
            if str(path).endswith('actual-server-password.txt'):
                raise PermissionError(13, 'denied ' + SINGLE)
            return real_open(path, *args, **kwargs)

        with patch('extract_secret_fingerprints.os.open', failing):
            code, out, err = run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist)])
        self.assertEqual(code, 3)  # an unreadable file fails the run visibly
        self.assertIn('actual-server-password.txt: extracted=0 skipped=0 skipped_lines=- [unreadable]', out)
        self.assert_clean(out, err)

    def test_classifier_exception_never_leaks_content(self):
        def exploding(result, text):
            raise ValueError('bad line: ' + text)

        with patch.object(extractor, 'classify_text', exploding):
            code, out, err = run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist)])
        self.assertEqual(code, 2)  # every file errored, so zero values
        self.assertIn('[error: ValueError]', out)
        self.assert_clean(out, err)
        self.assertNotIn('bad line', out + err)

    def test_internal_failure_reports_class_name_only(self):
        def exploding(values, target, dry_run=False):
            raise RuntimeError('writing ' + values[0])

        with patch.object(extractor, 'add_fingerprints', exploding):
            code, out, err = run_main(['--keys-dir', str(self.keys), '--file', str(self.denylist)])
        self.assertEqual(code, 1)
        self.assertEqual(err.strip().splitlines()[-1], 'error: internal failure (RuntimeError)')
        self.assert_clean(out, err)

    def test_no_mode_prints_values(self):
        source = (SCRIPTS / 'extract_secret_fingerprints.py').read_text()
        self.assertNotIn('--print', source)
        self.assertNotIn('--show', source)
        help_text = io.StringIO()
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(help_text):
            extractor.main(['--help'])
        self.assertEqual({'--keys-dir', '--file', '--dry-run', '--help'},
                         {w.strip(',') for w in help_text.getvalue().split() if w.startswith('--')})


class ClassifierUnitTest(unittest.TestCase):
    def test_secret_labels(self):
        for label in ['password', 'Password2', 'app password', 'App Password', 'API_KEY', 'apikey',
                      'PrivateKey', 'PresharedKey', 'client_secret', 'access_token', 'passphrase',
                      'Admin user password', 'key', 'Laptop token', 'password (old)']:
            self.assertTrue(extractor.is_secret_label(label), label)
        for label in ['Password for router', 'Password 2', 'Key 1', 'Password (admin)']:
            self.assertTrue(extractor.is_secret_label(label), label)
        # P1: the secret word may come AFTER a connector; such labels must never be dropped.
        for label in ['Backup of password', 'Copy of key', 'Reminder for token', 'Router password',
                      'Copy of key for router', 'Note is token', 'Admin of the wifi password']:
            self.assertTrue(extractor.is_secret_label(label), label)
        for label in ['PublicKey', 'public_key', 'username', 'user', 'password hint', 'key id',
                      'token url', 'fingerprint', 'Email', 'Server', 'Note',
                      'Key rotation', 'Password policy', 'Password manager', 'Token holder', 'Login']:
            self.assertFalse(extractor.is_secret_label(label), label)

    def test_high_entropy_rule(self):
        self.assertTrue(extractor.is_high_entropy('0123456789abcdef0123'))
        self.assertTrue(extractor.is_high_entropy('Abcdefghij-klmnop1'))
        # P3: human-style passwords with other symbols are still high-entropy.
        for human in ['Summer-Winter-2024!x', 'Summer-Winter-2024!', 'Winter!Summer2024x', 'Spring_Rain-2024#a']:
            self.assertTrue(extractor.is_high_entropy(human), human)
        for ordinary in ['matthew_emery_01', 'Matthew-Emery-2026', 'short1A-', 'abcdefghijklmnopqrstuvwxyz', 'ALLUPPERCASELETTERS', '1234567890123456',
                         'has spaces in Mixed 12345 case', 'abcdefghijklmnopqrstuvwxyz12']:
            self.assertFalse(extractor.is_high_entropy(ordinary), ordinary)


if __name__ == '__main__':
    unittest.main()
