"""Structured preflight and action readback through the actual runner protocol."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge.browser.cdp_task import SCRIPT, run_task
from control_forge.workspace import page_identity


URL = 'http://127.0.0.1:19877/catalog?q=fixture#results'


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='picker-workflow-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.bundle = root / 'page-bundle.json'
        self.job = root / 'learning' / 'job.json'
        self.job.parent.mkdir()
        self.output = self.job.with_name('out.json')
        self.captures = [{'captureId': f'cap-{i}', 'capture': {'control': {},
            'annotation': {'name': f'控件 {i}', 'description': '说明', 'preconditions': '从已有结果开始',
                           'allowedActions': ['click']}}} for i in range(14)]
        self.page_calls = []
        self.connects = []
        self.baseline = {'matched': False, 'truncated': False}
        self.after_url = URL

    def execute(self, operation, **fields):
        page = page_identity(URL)
        digest = hashlib.sha256(URL.encode()).hexdigest()
        self.bundle.write_text(json.dumps({'kind': 'annotated-controls-page-bundle', 'page': page,
            'taskIntent': {'mode': 'learn-and-verify', 'contractVersion': 1, 'actionPolicy': 'infer-from-purpose',
                           'learningPlan': 'frontend-then-backend-v2'}, 'captures': self.captures, 'pageNote': '这一页只做只读验证',
            'connection': {'endpoint': 'http://127.0.0.1:9227', 'page': page, 'targetId': 'known',
                           'initialUrlSha256': digest,
                           'recovery': {'mode': 'exact-url', 'url': URL, 'urlSha256': digest}}}), encoding='utf-8')
        self.job.write_text(json.dumps({'schemaVersion': 1, 'operation': operation,
                                        'bundlePath': str(self.bundle), **fields}), encoding='utf-8')
        workflow = self
        prefix = '(' + SCRIPT.read_text(encoding='utf-8') + ')('

        class Client:
            def __init__(self, endpoint):
                if endpoint != 'http://127.0.0.1:9227':
                    raise AssertionError('Unexpected fixture endpoint')

            def list_pages(self):
                return [{'id': 'known', 'url': URL}, {'id': 'another', 'url': URL}]

            def connect(self, target):
                workflow.connects.append(target['id'])

            def close(self):
                pass

            def call(self, method, params, timeout=10):
                expression = params['expression']
                if not expression.startswith(prefix):
                    reply = {'url': URL, 'ready': 'complete', 'title': 'Fixture search'}
                else:
                    parameters = json.loads(expression[len(prefix):-1])
                    workflow.page_calls.append(parameters)
                    reply = {'status': 'completed', '_pageLocation': {'url': URL}}
                    if parameters['operation'] == 'act':
                        reply.update(actionAttempted=True, evidence={'actionDispatched': True,
                                     '_readbackBaseline': workflow.baseline})
                    elif parameters['operation'] == 'match-visible-text':
                        reply.update(evidence={'matched': True}, _pageLocation={'url': workflow.after_url})
                    else:
                        reply['evidence'] = {'preflight': {'truncated': parameters['truncated']}}
                        reply['controls'] = [{'captureId': item['captureId'], 'status': 'ready'}
                                             for item in parameters['captures']]
                return {'result': {'value': reply}}

        return run_task(self.job, self.output, client_factory=Client)

    def test_preflight_uses_one_page_probe_and_limits_default_set(self):
        result = self.execute('preflight')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['targetId'], 'known')
        self.assertEqual(self.connects, ['known'])
        self.assertEqual(len(self.page_calls), 1)
        self.assertEqual(len(self.page_calls[0]['captures']), 12)
        self.assertTrue(result['evidence']['preflight']['truncated'])
        self.assertNotIn('pageNote', result['evidence']['preflight'])
        self.assertNotIn('annotation', result['controls'][0])
        result = self.execute('preflight', captureIds=['cap-13'])
        self.assertFalse(result['evidence']['preflight']['truncated'])
        self.assertEqual(self.page_calls[-1]['captures'], self.captures[-1:])
        self.assertEqual(result['evidence']['preflight']['pageNote'], '这一页只做只读验证')
        self.assertEqual(result['controls'][0]['annotation'], {'name': '控件 13', 'description': '说明',
                                                               'preconditions': '从已有结果开始'})

    def test_preflight_does_not_adopt_unknown_ids_or_research_scope(self):
        for fields in ({'captureIds': ['missing']}, {'captureIds': ['cap-0', 'cap-0']}, {'researchId': 'another'}):
            with self.subTest(fields=fields):
                self.assertEqual(self.execute('preflight', **fields)['error']['code'], 'invalid-preflight-scope')
        self.assertEqual(self.connects, [])

    def test_readback_polls_once_and_does_not_dispatch_duplicate(self):
        fields = {'action': 'click', 'captureId': 'cap-0', 'purposeScope': 'read-only',
                  'readback': {'containsText': '结果  已准备', 'timeoutMs': 250}}
        result = self.execute('act', **fields)
        self.assertTrue(result['businessSuccessVerified'])
        self.assertEqual(result['readback']['outcome'], 'verified')
        self.assertNotIn('_readbackBaseline', result['evidence'])
        self.assertEqual([call['operation'] for call in self.page_calls], ['act', 'match-visible-text'])
        self.assertEqual(self.page_calls[1]['expectedText'], '结果 已准备')
        self.assertTrue(self.execute('act', **fields)['duplicate'])
        self.assertEqual(len(self.page_calls), 2)

    def test_existing_or_truncated_baseline_cannot_claim_success(self):
        for baseline, expected in (({'matched': True, 'truncated': False}, 'present-before-action'),
                                   ({'matched': False, 'truncated': True}, 'baseline-unavailable')):
            with self.subTest(expected=expected):
                self.baseline = baseline
                self.job = self.job.with_name(expected + '.json')
                result = self.execute('act', action='click', captureId='cap-0', purposeScope='read-only',
                                      readback={'containsText': '已有结果'})
                self.assertEqual(result['readback']['outcome'], expected)
                self.assertFalse(result['businessSuccessVerified'])
        self.assertEqual([call['operation'] for call in self.page_calls], ['act', 'act'])

    def test_route_change_during_readback_does_not_claim_success_or_redispatch(self):
        self.after_url = URL.replace('fixture', 'different')
        result = self.execute('act', action='click', captureId='cap-0', purposeScope='read-only',
                              readback={'containsText': '另一个页面也有的结果'})
        self.assertEqual(result['readback']['outcome'], 'route-changed')
        self.assertTrue(result['actionAttempted'])
        self.assertFalse(result['businessSuccessVerified'])
        self.assertEqual(len(self.page_calls), 2)

    def test_network_schema_is_collected_with_one_dispatch_and_released_after_frontend(self):
        def observe(client, url, duration_ms, on_ready, **options):
            self.assertEqual(self.page_calls, [])
            self.assertEqual(url, URL)
            self.assertEqual(duration_ms, 3000)
            self.assertEqual(options, {'include_response_schema': True})
            on_ready()
            self.assertEqual([call['operation'] for call in self.page_calls], ['act'])
            return {'status': 'completed', 'evidence': {'requests': [{'method': 'GET', 'pathTemplate': '/api/catalog'}]}}

        fields = {'action': 'click', 'captureId': 'cap-0', 'purposeScope': 'read-only',
                  'readback': {'containsText': '目标出现'}, 'observeNetwork': True}
        with patch('control_forge.browser.cdp_task.observe_network', side_effect=observe):
            result = self.execute('act', **fields)
            self.assertTrue(result['businessSuccessVerified'])
            self.assertEqual(result['evidence']['network']['requests'][0]['method'], 'GET')
            self.after_url = URL.split('?')[0]
            self.page_calls.clear()
            self.job = self.job.with_name('second-action.json')
            unverified = self.execute('act', **fields)
        self.assertFalse(unverified['businessSuccessVerified'])
        self.assertEqual(unverified['evidence']['network'], {'status': 'waiting-frontend'})
        self.assertEqual([call['operation'] for call in self.page_calls], ['act', 'match-visible-text'])

    def test_combined_observer_does_not_arm_unsupported_requests(self):
        for fields in ({'observeNetwork': True}, {'observeNetwork': True, 'purposeScope': 'reversible',
                                                  'readback': {'containsText': '目标出现'}}):
            self.assertEqual(self.execute('act', action='click', captureId='cap-0', **fields)['error']['code'],
                             'invalid-action-observation')
        self.assertEqual(self.connects, [])
