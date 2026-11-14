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


if __name__ == '__main__':
    unittest.main()
