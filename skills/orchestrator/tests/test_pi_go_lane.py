"""Temporary Go routing is opt-in and stays separate from the primary ladder."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / 'scripts'))

from herdr_jobs.records import JobError, prepare
from herdr_jobs.routing_decision import validate_decision
import test_transport


class PiGoLaneTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'task.md').write_text('Summarize the supplied notes.')
        self.job = {'job_id': 'summary', 'name': 'Summary', 'task_kind': 'ordinary',
                    'task_file': 'task.md', 'cwd': str(self.root),
                    'output_expectation': 'Summary', 'writes_repository': False}
        self.policy = self.root / 'policy.json'
        config = json.loads((PACKAGE / 'launch-policy.json').read_text())
        config['model_ladder']['csv'] = str(PACKAGE / 'model-ladder.csv')
        config['pi_lane']['enabled'] = True
        self.policy.write_text(json.dumps(config))
        self.assessment = {'task_class': 'summary',
                           'difficulty_evidence': {'source': 'task.md', 'summary': 'Bounded synthesis'},
                           'sufficiency_reason': 'Use the approved temporary Go capacity for this task.'}

    def request(self, **values):
        manifest = self.root / 'request.json'
        manifest.write_text(json.dumps({'schema_version': 1, 'request_id': 'pi-go',
                                        'jobs': [{**self.job, **values}]}))
        return prepare(manifest, self.policy)

    def test_six_opted_in_levels_preserve_identity_and_assessment(self):
        expected = [('gpt-6-luna', 'low'), ('claude-haiku-5-5', 'low'),
                    ('claude-haiku-5-5', 'high'), ('claude-haiku-5-5', 'max'),
                    ('kimi-k3.1-pro', 'high'), ('gemini-4-argon', 'high')]
        for level, (model, effort) in enumerate(expected, 1):
            with self.subTest(level=level):
                request = self.request(pi_lane=True, model_level=level,
                                       routing_assessment=self.assessment)
                job = request['jobs'][0]
                decision = validate_decision(job, request['policy'])
                self.assertEqual(decision['resolved'], {'runtime': 'pi', 'provider': 'opencode-go',
                                                        'model': model, 'effort': effort})
                self.assertEqual(decision['lane'], 'pi_go')
                self.assertEqual(decision['level'], level)
                self.assertEqual(decision['pins'], {})
                self.assertEqual(decision['escalation_steps'], 0)
                self.assertEqual(len(decision['lane_sha256']), 64)
                self.assertIsNone(decision['fallback'])
        ordinary = self.request()['jobs'][0]
        self.assertEqual(ordinary['model'], 'gpt-6-luna')
        self.assertEqual(ordinary['provider'], 'codex')
        self.assertNotIn('lane', ordinary['route_decision'])


    def test_lane_holds_instead_of_substituting_or_crossing_boundaries(self):
        for values in (
            {}, {'model_level': 7}, {'model_level': 8}, {'model_level': 1, 'local_lane': True},
            {'model_level': 1, 'task_kind': 'deep_research'},
            {'model_level': 1, 'model_fallback': {'reason': 'unavailable', 'evidence': 'missing'}},
            {'model_level': 1, 'override': {'instruction': 'Use Codex', 'runtime': 'codex'}},
            {'model_level': 1, 'pi_lane': 'true'},
        ):
            with self.subTest(values=values), self.assertRaises(JobError):
                self.request(**{'pi_lane': True, 'routing_assessment': self.assessment, **values})
        self.policy = PACKAGE / 'launch-policy.json'
        with self.assertRaisesRegex(JobError, 'disabled'):
            self.request(pi_lane=True, model_level=1)
        self.assertEqual(self.request()['jobs'][0]['provider'], 'codex')

    def test_lane_policy_changes_invalidate_the_retained_decision(self):
        request = self.request(pi_lane=True, model_level=1)
        request['policy']['pi_lane']['levels']['1']['effort'] = 'medium'
        with self.assertRaisesRegex(JobError, 'changed coordinator route decision'):
            validate_decision(request['jobs'][0], request['policy'])


    def test_exact_pi_discovery_and_native_arguments_preserve_selected_tuple(self):
        for level in range(1, 7):
            with self.subTest(level=level):
                request = self.request(pi_lane=True, model_level=level,
                                       routing_assessment=self.assessment)
                spec = request['jobs'][0]
                fixture = test_transport.TransportTest()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                fixture.available = ['pi']
                fixture.adapter.binding['supported_kinds'] = ['pi']
                model = spec['model']
                effort = spec['override']['effort']
                fixture.adapter.read_terminal = lambda argv: (
                    'provider model context max-out thinking images\n'
                    f'opencode-go {model} 1M 128K yes yes\n')
                fixture.adapter.pi_model_efforts = lambda provider, model: [effort]
                with patch('herdr_jobs.transport._codex_config', return_value={}):
                    capabilities = fixture.adapter.preflight({'jobs': [spec]})
                fixture.job.update(spec=spec, resolved_model=capabilities['models'][spec['job_id']])
                fake = test_transport.FakeHerdr()
                with patch('herdr_jobs.transport.command', fake.command):
                    fixture.adapter.effect('start', fixture.job, 'Supplied task')
                argv = fake.calls[0]
                pairs = list(zip(argv, argv[1:]))
                self.assertIn(('--provider', 'opencode-go'), pairs)
                self.assertIn(('--model', model), pairs)
                self.assertIn(('--thinking', effort), pairs)
                fixture.adapter.pi_model_efforts = lambda provider, model: []
                with patch('herdr_jobs.transport._codex_config', return_value={}):
                    with self.assertRaisesRegex(JobError, 'would clamp'):
                        fixture.adapter.preflight({'jobs': [spec]})


if __name__ == '__main__':
    unittest.main()
