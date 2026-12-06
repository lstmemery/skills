"""Read-only effort discovery follows Pi's installed release, without running Pi."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / 'scripts'))

from herdr_jobs.records import JobError
from herdr_jobs.transport import NativeTransport


@unittest.skipUnless(shutil.which('node'), 'Node is needed for native effort metadata')
class ManagedPiDiscoveryTest(unittest.TestCase):
    def test_managed_launcher_resolves_current_release_without_executing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = Path(directory)
            launcher = agent / 'bin/pi'
            launcher.parent.mkdir()
            launcher.write_text('#!/bin/sh\nexit 99\n')
            launcher.chmod(0o755)
            release = agent / 'install/releases/1.5.2'
            executable = release / 'node_modules/.bin/pi'
            executable.parent.mkdir(parents=True)
            executable.write_text('#!/bin/sh\nexit 99\n')
            executable.chmod(0o755)
            version = agent / 'install/current-version'
            version.write_text('1.5.2\n')
            sdk = release / 'node_modules/@earendil-works/pi-ai'
            (sdk / 'dist').mkdir(parents=True)
            (sdk / 'package.json').write_text('{"type":"module"}')
            (sdk / 'dist/compat.js').write_text(
                'export function getModel(provider,id){return {provider,id};}\n'
                'export function getSupportedThinkingLevels(){return ["low","max"]; }\n')
            probe = object.__new__(NativeTransport)
            calls = []

            def read(argv):
                calls.append(argv)
                return json.loads(subprocess.check_output(argv, text=True, timeout=5))

            probe.read = read
            node = shutil.which('node')
            with patch('herdr_jobs.transport.shutil.which', side_effect=lambda name: str(launcher) if name == 'pi' else node), \
                    patch.dict(os.environ, {'PI_CODING_AGENT_DIR': str(agent)}):
                self.assertEqual(probe.pi_model_efforts('opencode-go', 'claude-haiku-5-5'), ['low', 'max'])
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], 'node')
                version.write_text('../outside\n')
                with self.assertRaisesRegex(JobError, 'managed Pi version'):
                    probe.pi_model_efforts('opencode-go', 'claude-haiku-5-5')
                self.assertEqual(len(calls), 1)


@unittest.skipUnless(shutil.which('node'), 'Node is needed for native effort metadata')
class PersistedCatalogFallbackTest(unittest.TestCase):
    """Models known only to Pi's persisted remote catalog resolve read-only."""

    SDK = (
        'const bundled = {"known-model": {provider: "opencode-go", id: "known-model", reasoning: true}};\n'
        'export function getModel(provider, id) { return provider === "opencode-go" ? bundled[id] : undefined; }\n'
        'export function getSupportedThinkingLevels(model) {\n'
        '  if (!model.reasoning) return ["off"];\n'
        '  return model.thinkingLevelMap ? Object.keys(model.thinkingLevelMap) : ["low", "high"];\n'
        '}\n')

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.agent = Path(self.directory.name)
        self.launcher = self.agent / 'bin/pi'
        self.launcher.parent.mkdir()
        self.launcher.write_text('#!/bin/sh\nexit 99\n')
        self.launcher.chmod(0o755)
        release = self.agent / 'install/releases/1.8.0'
        executable = release / 'node_modules/.bin/pi'
        executable.parent.mkdir(parents=True)
        executable.write_text('#!/bin/sh\nexit 99\n')
        executable.chmod(0o755)
        (self.agent / 'install/current-version').write_text('1.8.0\n')
        sdk = release / 'node_modules/@earendil-works/pi-ai'
        (sdk / 'dist').mkdir(parents=True)
        (sdk / 'package.json').write_text('{"type":"module"}')
        (sdk / 'dist/compat.js').write_text(self.SDK)
        self.store = self.agent / 'models-store.json'
        self.calls = []

    def efforts(self, model, provider='opencode-go'):
        probe = object.__new__(NativeTransport)

        def read(argv):
            self.calls.append(argv)
            done = subprocess.run(argv, text=True, capture_output=True, timeout=10)
            if done.returncode:
                raise JobError('unavailable_capability', done.stderr)
            return json.loads(done.stdout)

        probe.read = read
        node = shutil.which('node')
        with patch('herdr_jobs.transport.shutil.which',
                   side_effect=lambda name: str(self.launcher) if name == 'pi' else node), \
                patch.dict(os.environ, {'PI_CODING_AGENT_DIR': str(self.agent)}):
            return probe.pi_model_efforts(provider, model)

    def write_store(self, models, provider='opencode-go'):
        self.store.write_text(json.dumps({provider: {'models': models, 'etag': '"x"'}}))
        self.store.chmod(0o600)

    def test_model_only_in_store_resolves_exact_efforts(self):
        self.write_store([
            {'provider': 'opencode-go', 'id': 'store-only', 'reasoning': True,
             'baseUrl': 'https://example.invalid/secret'},
            {'provider': 'opencode-go', 'id': 'store-only-2', 'reasoning': False}])
        before = self.store.read_bytes()
        mtime = self.store.stat().st_mtime_ns
        self.assertEqual(self.efforts('store-only'), ['low', 'high'])
        self.assertEqual(self.efforts('store-only-2'), ['off'])
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.store.stat().st_mtime_ns, mtime)
        self.assertEqual(sorted(path.name for path in self.agent.iterdir()),
                         ['bin', 'install', 'models-store.json'])
        self.assertIn(f'--models-store={self.store}', self.calls[0])

    def test_store_thinking_level_map_drives_efforts(self):
        self.write_store([{'provider': 'opencode-go', 'id': 'mapped', 'reasoning': True,
                           'thinkingLevelMap': {'low': 'low', 'max': 'max'}}])
        self.assertEqual(self.efforts('mapped'), ['low', 'max'])

    def test_model_absent_everywhere_fails_closed(self):
        self.write_store([{'provider': 'opencode-go', 'id': 'other', 'reasoning': True}])
        with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
            self.efforts('absent')
        # Exact id only: no prefix, case or alias matching.
        for near in ('Other', 'other-2', 'oth'):
            with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
                self.efforts(near)

    def test_other_provider_entry_does_not_match(self):
        self.write_store([{'provider': 'opencode-go', 'id': 'store-only', 'reasoning': True}],
                         provider='openrouter')
        with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
            self.efforts('store-only')

    def test_entry_whose_provider_field_differs_does_not_match(self):
        self.write_store([{'provider': 'openrouter', 'id': 'store-only', 'reasoning': True}])
        with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
            self.efforts('store-only')

    def test_missing_store_fails_closed_and_is_not_created(self):
        with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
            self.efforts('store-only')
        self.assertFalse(self.store.exists())

    def test_malformed_store_fails_closed(self):
        for content in ('{not json', '[]', 'null', '{"opencode-go": {"models": "x"}}',
                        '{"opencode-go": null}'):
            self.store.write_text(content)
            with self.assertRaisesRegex(JobError, 'missing from installed metadata'):
                self.efforts('store-only')

    def test_unsupported_stored_shape_fails_closed_without_echoing_store(self):
        self.write_store([{'provider': 'opencode-go', 'id': 'store-only',
                           'baseUrl': 'https://example.invalid/secret'}])
        with self.assertRaises(JobError) as caught:
            self.efforts('store-only')
        self.assertIn('unsupported shape', str(caught.exception))
        self.assertNotIn('example.invalid', str(caught.exception))

    def test_bundled_model_wins_over_store(self):
        self.write_store([{'provider': 'opencode-go', 'id': 'known-model', 'reasoning': False}])
        self.assertEqual(self.efforts('known-model'), ['low', 'high'])


if __name__ == '__main__':
    unittest.main()
