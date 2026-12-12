"""Isolated CDP jobs and a fixed JavaScript DOM fixture; no browser or model."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge.browser.cdp_task import run_task, SCRIPT
from control_forge.browser.cdp_network import navigation_url_hash
from control_forge.workspace import page_identity


PAGE = 'https://example.test/orders?access_token=DO_NOT_PERSIST_THIS_QUERY#list'


class FakeCDP:
    def __init__(self, owner):
        self.owner = owner
        self.calls = []
        self.connected = None
        self.closed = False

    def list_pages(self):
        return copy.deepcopy(self.owner.pages)

    def connect(self, target):
        self.connected = target

    def create_blank_page(self):
        sequence = len(self.owner.new_urls)
        target = {'id': 'picker-created' if not sequence else f'picker-created-{sequence + 1}',
                  'type': 'page', 'url': 'about:blank'}
        self.owner.pages.append(target)
        self.owner.new_urls[target['id']] = target['url']
        return target

    def call(self, method, params, timeout=10):
        self.calls.append((method, params))
        if method == 'Page.navigate':
            self.owner.new_urls[self.connected['id']] = self.owner.redirect_to or params['url']
            return {'frameId': 'fixture'}
        if method == 'Page.close':
            self.owner.pages = [page for page in self.owner.pages if page['id'] != self.connected['id']]
            return {}
        if 'document.readyState' in params.get('expression', '') and 'expectedLiveUrl' not in params['expression']:
            url = self.owner.new_urls.get(self.connected['id'], self.owner.live_url)
            return {'result': {'value': {'url': url, 'title': 'Fixture orders', 'ready': 'complete'}}}
        if self.owner.failure:
            raise ConnectionError('RAW_PRIVATE_TRANSPORT_DETAIL')
        return {'result': {'value': copy.deepcopy(self.owner.observed)}}

    def close(self):
        self.closed = True


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='picker-cdp-task-')
        self.root = Path(self.temporary.name)
        self.directory = self.root / 'page-fixture'
        self.learning = self.directory / 'learning'
        self.learning.mkdir(parents=True)
        self.bundle_path = self.directory / 'page-bundle.json'
        self.job_path = self.learning / 'step.json'
        self.output = self.learning / 'step-result.json'
        self.live_url = PAGE
        self.pages = [{'id': 'wrong-same-url', 'type': 'page', 'url': PAGE},
                      {'id': 'selected-target', 'type': 'page', 'url': PAGE}]
        self.clients = []
        self.new_urls = {}
        self.redirect_to = None
        self.failure = False
        self.bundle = {'schemaVersion': 1, 'kind': 'annotated-controls-page-bundle',
                       'taskIntent': {'mode': 'learn-and-verify', 'contractVersion': 1},
                       'page': page_identity(PAGE), 'captures': [
                           {'captureId': 'cap-input', 'capture': {
                               'control': {'tagName': 'input', 'selectors': [{'strategy': 'css', 'value': '#query'}]},
                               'annotation': {'allowedActions': ['read', 'fill']}}},
                           {'captureId': 'cap-query', 'capture': {
                               'control': {'tagName': 'button', 'selectors': [{'strategy': 'css', 'value': '#search'}]},
                               'annotation': {'allowedActions': ['read', 'click']}}}],
                       'connection': {'endpoint': 'http://127.0.0.1:9222', 'targetId': 'selected-target',
                           'page': page_identity(PAGE), 'initialUrlSha256': self.digest(PAGE)}}
        self.job = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), 'operation': 'inspect'}
        self.observed = {'status': 'completed', 'actionAttempted': False, 'controls': [
            {'captureId': 'cap-input', 'status': 'located', 'matchCount': 1,
             'visible': True, 'enabled': True, 'hasValue': True}]}

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode('utf-8')).hexdigest()

    def factory(self, endpoint):
        self.assertEqual(endpoint, 'http://127.0.0.1:9222')
        client = FakeCDP(self)
        self.clients.append(client)
        return client

    def execute(self):
        self.bundle_path.write_text(json.dumps(self.bundle), encoding='utf-8')
        self.job_path.write_text(json.dumps(self.job), encoding='utf-8')
        return run_task(self.job_path, self.output, client_factory=self.factory)

    def execute_with_javascript(self):
        """Evaluate the Python-generated Runtime expression in the fixed Node DOM."""
        owner = self
        prefix = '(' + SCRIPT.read_text(encoding='utf-8') + ')('
        owner.javascript_events = []

        class ExecutingCDP(FakeCDP):
            def call(self, method, params, timeout=10):
                expression = params.get('expression', '')
                if method != 'Runtime.evaluate' or not expression.startswith(prefix):
                    return super().call(method, params, timeout=timeout)
                self.calls.append((method, params))
                owner.javascript_parameters = json.loads(expression[len(prefix):-1])
                fixture = {'expression': expression,
                           'url': owner.new_urls.get(self.connected['id'], owner.live_url),
                           'elements': [{'tagName': 'INPUT', 'attributes': {'id': 'query', 'type': 'search'}},
                                        {'tagName': 'BUTTON', 'attributes': {'id': 'search'}, 'textContent': 'Search'}]}
                process = subprocess.run([shutil.which('node'), '-e', NODE_FIXTURE, str(SCRIPT)],
                                         input=json.dumps(fixture), text=True, capture_output=True, timeout=10)
                owner.assertEqual(process.returncode, 0, process.stderr)
                answer = json.loads(process.stdout)
                owner.javascript_events.extend(answer['events'])
                return {'result': {'value': answer['result']}}

        def factory(endpoint):
            self.assertEqual(endpoint, 'http://127.0.0.1:9222')
            client = ExecutingCDP(owner)
            owner.clients.append(client)
            return client

        self.bundle_path.write_text(json.dumps(self.bundle), encoding='utf-8')
        self.job_path.write_text(json.dumps(self.job), encoding='utf-8')
        return run_task(self.job_path, self.output, client_factory=factory)

    def action(self, action='click', capture='cap-query', **extra):
        self.job.update(operation='act', captureId=capture, action=action, purposeScope='read-only', **extra)
        self.observed = {'status': 'completed', 'actionAttempted': True,
                         'evidence': {'action': action, 'actionDispatched': True}}

    def test_exact_target_and_file_result_do_not_expose_private_url(self):
        result = self.execute()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.clients[0].connected['id'], 'selected-target')
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(result['page']['url'], 'https://example.test/orders')
        self.assertEqual(result['page']['urlSha256'], self.digest(PAGE))
        self.assertNotIn('DO_NOT_PERSIST', self.output.read_text(encoding='utf-8'))

    def test_network_schema_option_is_explicit_boolean_and_forwarded(self):
        self.job.update(operation='observe-network', includeResponseSchema='yes')
        self.assertEqual(self.execute()['error']['code'], 'invalid-observation-schema-option')
        self.assertEqual(self.clients, [])
        self.job['includeResponseSchema'] = True
        self.observed = {'url': PAGE}
        with patch('control_forge.browser.cdp_task.observe_network', return_value={'status': 'completed', 'evidence': {
                'requests': [], 'actionAssociation': 'unverified'}}) as observer:
            result = self.execute()
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(observer.call_args.kwargs, {'include_response_schema': True, 'include_document': False})
        self.assertFalse(result['actionAttempted'])

    def test_document_observation_requires_explicit_boolean_before_connecting(self):
        self.job.update(operation='observe-network', includeDocument='true')
        self.assertEqual(self.execute()['error']['code'], 'invalid-document-observation-option')
        self.assertEqual(self.clients, [])

    def test_opt_in_document_observation_accepts_proven_same_origin_navigation_without_url_values(self):
        start = self.live_url
        end = 'https://example.test/scholar?q=PRIVATE_NAV_QUERY&start=10#results'
        self.job.update(operation='observe-network', includeDocument=True)

        def observer(*args, **kwargs):
            self.assertEqual(args[1], start)
            self.assertTrue(kwargs['include_document'])
            self.live_url = end
            return {'status': 'completed', 'evidence': {'requests': [{
                'method': 'GET', 'type': 'Document', 'pathTemplate': '/scholar', 'queryKeys': ['q', 'start'],
                'navigationUrlSha256': navigation_url_hash(end), 'httpStatus': 200, 'finished': True}],
                'documentObservationRequested': True, 'actionAssociation': 'unverified'}}

        with patch('control_forge.browser.cdp_task.observe_network', side_effect=observer):
            result = self.execute()
        self.assertEqual(result['status'], 'completed', result)
        self.assertFalse(result['actionAttempted'])
        self.assertEqual(result['page']['url'], 'https://example.test/scholar')
        self.assertEqual(result['page']['urlSha256'], self.digest(end))
        navigation = result['evidence']['navigation']
        self.assertEqual(navigation['start'], {'url': 'https://example.test/orders', 'urlSha256': self.digest(start)})
        self.assertEqual(navigation['end'], {'url': 'https://example.test/scholar', 'urlSha256': self.digest(end)})
        self.assertTrue(navigation['changed'])
        self.assertTrue(navigation['sameOrigin'])
        self.assertTrue(navigation['topFrameVerified'])
        self.assertNotIn('PRIVATE_NAV', self.output.read_text(encoding='utf-8'))
        self.assertNotIn('DO_NOT_PERSIST', self.output.read_text(encoding='utf-8'))

    def test_document_observation_rejects_foreign_unobserved_unfinished_or_mismatched_navigation(self):
        start = self.live_url
        good_end = 'https://example.test/scholar?q=PRIVATE_QUERY'
        cases = [
            ('https://other.test/scholar?q=PRIVATE_QUERY', True, True, None, 'document-origin-mismatch'),
            (good_end, False, True, None, 'document-navigation-unverified'),
            (good_end, True, False, None, 'document-navigation-unverified'),
            (good_end, True, True, 'https://example.test/different', 'document-navigation-unverified'),
            (start + '-only-hash-change', False, True, None, 'document-navigation-unverified'),
        ]
        for end, has_document, finished, request_url, code in cases:
            with self.subTest(code=code, end=end):
                self.live_url = start
                self.job.update(operation='observe-network', includeDocument=True)
                documents = ([{'method': 'GET', 'type': 'Document', 'finished': finished,
                               'navigationUrlSha256': navigation_url_hash(request_url or end)}] if has_document else [])

                def observer(*args, **kwargs):
                    self.live_url = end
                    return {'status': 'completed', 'evidence': {'requests': documents}}

                with patch('control_forge.browser.cdp_task.observe_network', side_effect=observer):
                    result = self.execute()
                self.assertEqual(result['status'], 'blocked', result)
                self.assertEqual(result['error']['code'], code)
                self.assertNotIn('evidence', result)
                self.assertFalse(result['actionAttempted'])
                self.assertNotIn('PRIVATE_QUERY', json.dumps(result))

    def test_document_opt_in_does_not_relax_initial_url_or_default_no_navigation_policy(self):
        self.job.update(operation='observe-network', includeDocument=True)
        self.live_url = 'https://example.test/other-before-start'
        with patch('control_forge.browser.cdp_task.observe_network') as observer:
            result = self.execute()
        self.assertEqual(result['error']['code'], 'page-changed')
        observer.assert_not_called()
        self.live_url = PAGE
        self.job.pop('includeDocument')
        self.observed = {'url': 'https://example.test/scholar?q=PRIVATE_QUERY'}
        with patch('control_forge.browser.cdp_task.observe_network', return_value={'status': 'completed', 'evidence': {'requests': []}}):
            result = self.execute()
        self.assertEqual(result['error']['code'], 'page-changed')
        self.assertNotIn('evidence', result)

    def test_ensure_reopens_known_address_and_reuses_only_its_binding(self):
        url = self.bundle['page']['url']
        self.bundle['connection']['initialUrlSha256'] = self.digest(url)
        self.pages = self.pages[:1]
        self.job['operation'] = 'ensure-page'
        restored = self.execute()
        self.assertEqual(restored['status'], 'completed', restored)
        self.assertEqual((restored['targetId'], restored['reopened']), ('picker-created', True))
        self.assertIn(('Page.navigate', {'url': url}), self.clients[-1].calls)
        repeated = self.execute()
        self.assertEqual((repeated['targetId'], repeated['reopened']), ('picker-created', False))
        self.assertEqual(len(self.pages), 2)
        self.job.update(operation='inspect', expectedUrlHash=restored['page']['urlSha256'])
        self.assertEqual(self.execute()['status'], 'completed')
        self.assertEqual(self.clients[-1].connected['id'], 'picker-created')

    def test_ensure_requires_known_clean_route_without_copying_original_private_parameters(self):
        self.pages = self.pages[:1]
        self.job['operation'] = 'ensure-page'
        self.assertEqual(self.execute()['error']['code'], 'reopen-url-needed')
        for address in (PAGE, 'https://other.test/orders'):
            with self.subTest(address=address):
                self.job['reopenUrl'] = address
                self.assertEqual(self.execute()['error']['code'], 'unsafe-reopen-url')
        self.assertEqual(len(self.pages), 1)
        self.job['reopenUrl'] = self.bundle['page']['url']
        self.assertTrue(self.execute()['reopened'])

    def result_recovery(self, address):
        digest = self.digest(address)
        self.bundle['connection'].update(initialUrlSha256=digest, recovery={
            'mode': 'exact-url', 'url': address, 'urlSha256': digest})
        self.pages = [page for page in self.pages if page['id'] != 'selected-target']
        self.job['operation'] = 'ensure-page'
        return digest

    def test_ensure_reopens_full_question_and_fragment_but_still_requires_control_inspection(self):
        url = ('https://example.test/orders?q=REPLAY_QUESTION%20words&view=grid&sort=date&year_from=2020&'
               'language=zh-CN&page_size=20&tab=results&q=space+and%2Bplus&filter=%E6%A0%87%E7%AD%BE'
               '&novelField=opaque#/results?question=another')
        digest = self.result_recovery(url)
        result = self.execute()
        self.assertEqual(result['status'], 'completed', result)
        self.assertTrue(result['reopened'])
        self.assertEqual(result['initialState'], 'inspect-required')
        self.assertEqual(result['page']['urlSha256'], digest)
        self.assertNotIn('REPLAY_QUESTION', self.output.read_text(encoding='utf-8'))
        self.assertIn(('Page.navigate', {'url': url}), self.clients[-1].calls)
        self.assertNotIn('REPLAY_QUESTION', (self.learning / '.page-recovery.json').read_text(encoding='utf-8'))

    def test_new_recovery_rejects_stripped_or_different_question_before_creating_a_tab(self):
        self.result_recovery('https://example.test/orders?question=ORIGINAL_QUESTION#results')
        for address in ('https://example.test/orders', 'https://example.test/orders?question=OTHER#results'):
            with self.subTest(address=address):
                self.job['reopenUrl'] = address
                self.assertEqual(self.execute()['error']['code'], 'reopen-url-needed')
        self.assertFalse(self.new_urls)
        self.assertFalse((self.learning / '.page-recovery.json').exists())

    def test_new_recovery_closes_only_failed_reopen_when_results_redirect_to_stripped_page(self):
        self.result_recovery('https://example.test/orders?query=original#list')
        self.redirect_to = self.bundle['page']['url']
        result = self.execute()
        self.assertEqual(result['error']['code'], 'page-changed')
        self.assertEqual([page['id'] for page in self.pages], ['wrong-same-url'])
        self.assertIn(('Page.close', {}), self.clients[-1].calls)
        self.assertFalse((self.learning / '.page-recovery.json').exists())

    def test_new_recovery_does_not_navigate_an_existing_tab_that_lost_the_question(self):
        self.result_recovery('https://example.test/orders?query=original#list')
        self.live_url = self.bundle['page']['url']
        self.pages.append({'id': 'selected-target', 'type': 'page', 'url': self.live_url})
        self.assertEqual(self.execute()['error']['code'], 'page-changed')
        self.assertEqual([page['id'] for page in self.pages], ['wrong-same-url', 'selected-target'])
        self.assertFalse(self.new_urls)
        self.assertFalse((self.learning / '.page-recovery.json').exists())

    def test_new_recovery_validates_metadata_before_browser_connection(self):
        for url in ('https://example.test/orders?q=Bearer+PRIVATE_SENTINEL',
                    'https://example.test/orders?q=%7B%22token%22%3A%22PRIVATE_SENTINEL%22%7D',
                    'https://example.test/orders?question=ordinary&access_token=PRIVATE_SENTINEL',
                    'https://example.test/orders#access_token=PRIVATE_SENTINEL',
                    'https://example.test/orders?oauth_code=PRIVATE_SENTINEL'):
            with self.subTest(url=url):
                self.result_recovery(url)
                self.assertEqual(self.execute()['error']['code'], 'invalid-page-recovery')
                self.assertNotIn('PRIVATE_SENTINEL', self.output.read_text(encoding='utf-8'))
        self.assertFalse(self.clients)

    def test_interleaved_research_ids_isolate_routes_and_leave_capture_target_untouched(self):
        for research_id in ('history', 'details'):
            self.job.update(operation='ensure-page', researchId=research_id,
                            researchUrl=f'https://example.test/{research_id}')
            opened = self.execute()
            self.assertEqual(opened['status'], 'completed', opened)
            self.assertTrue(opened['reopened'])
            self.assertEqual(opened['researchId'], research_id)
            same = self.execute()
            self.assertFalse(same['reopened'])
            self.assertEqual(same['targetId'], opened['targetId'])
        self.job.pop('researchUrl')
        self.job.update(operation='discover-controls', researchId='history')
        first = self.execute()
        self.job['researchId'] = 'details'
        second = self.execute()
        self.assertEqual(first['page']['path'], '/history')
        self.assertEqual(second['page']['path'], '/details')
        self.assertNotEqual(first['targetId'], second['targetId'])
        self.job.pop('researchId')
        self.job['operation'] = 'inspect'
        self.assertEqual(self.execute()['status'], 'completed')
        self.assertEqual(self.clients[-1].connected['id'], 'selected-target')

    def test_research_refuses_foreign_urls_rebinding_and_unrelated_capture_actions(self):
        self.job.update(operation='ensure-page', researchId='history', researchUrl='https://foreign.test/history')
        self.assertEqual(self.execute()['error']['code'], 'research-origin-mismatch')
        self.assertFalse(self.new_urls)
        self.job['researchUrl'] = 'https://example.test/history'
        self.assertEqual(self.execute()['status'], 'completed')
        self.job['researchUrl'] = 'https://example.test/details'
        self.assertEqual(self.execute()['error']['code'], 'research-scope-changed')
        self.assertEqual(len(self.new_urls), 1)
        self.job.pop('researchUrl')
        self.action()
        result = self.execute()
        self.assertFalse(result['actionAttempted'])
        self.assertEqual(result['error']['code'], 'research-page-needs-capture')

    def test_missing_or_duplicate_target_never_uses_same_url_fallback(self):
        for pages in ([self.pages[0]], [self.pages[1], self.pages[1]]):
            with self.subTest(pages=pages):
                self.pages = pages
                result = self.execute()
                self.assertEqual(result['error']['code'], 'target-not-found')
                self.assertIsNone(self.clients[-1].connected)
                self.assertEqual(self.clients[-1].calls, [])
                self.assertTrue(self.clients[-1].closed)

    def test_sample_discovery_uses_existing_exact_target_and_forwards_only_selected_sample_and_region(self):
        self.bundle['captures'][0]['capture']['annotation']['description'] = 'OTHER_CAPTURE_PRIVATE_DATA'
        self.job.update(operation='discover-controls', captureId='cap-query', regionSelector='  #results  ',
                        action='click', value='DO_NOT_FORWARD_ACTION_VALUE', expression='DO_NOT_FORWARD_SCRIPT')
        self.observed = {'status': 'completed', 'actionAttempted': False, 'controls': [],
                         'sampleCaptureId': 'cap-query', 'regionSelector': '#results', 'truncated': False}
        result = self.execute()
        self.assertEqual(result['status'], 'completed', result)
        self.assertFalse(result['actionAttempted'])
        self.assertEqual(self.clients[0].connected['id'], 'selected-target')
        expression = self.clients[0].calls[-1][1]['expression']
        parameters = json.loads(expression[expression.rfind(')(') + 2:-1])
        self.assertEqual(set(parameters), {'operation', 'expectedLiveUrl', 'captures', 'captureId', 'regionSelector'})
        self.assertEqual(parameters['captures'], [self.bundle['captures'][1]])
        self.assertEqual(parameters['captureId'], 'cap-query')
        self.assertEqual(parameters['regionSelector'], '#results')
        self.assertNotIn('OTHER_CAPTURE_PRIVATE_DATA', expression)
        self.assertNotIn('DO_NOT_FORWARD', expression)
        self.assertFalse((self.learning / '.executions').exists())
        self.assertFalse((self.learning / '.research').exists())
        self.assertEqual(self.new_urls, {})
        self.assertTrue(self.clients[0].closed)

    def test_sample_discovery_rejects_partial_invalid_or_mixed_scope_before_connecting(self):
        base = {'operation': 'discover-controls', 'captureId': 'cap-query', 'regionSelector': '#results'}
        cases = [({'regionSelector': None}, 'invalid-discovery-scope'),
                 ({'regionSelector': []}, 'invalid-discovery-scope'),
                 ({'regionSelector': ''}, 'invalid-discovery-scope'),
                 ({'regionSelector': ' \t '}, 'invalid-discovery-scope'),
                 ({'regionSelector': '#results\nbutton'}, 'invalid-discovery-scope'),
                 ({'regionSelector': '#' + 'x' * 512}, 'invalid-discovery-scope'),
                 ({'regionSelector': '\ud800'}, 'invalid-discovery-scope'),
                 ({'captureId': None}, 'capture-not-found'),
                 ({'captureId': []}, 'capture-not-found'),
                 ({'captureId': 'cap-missing'}, 'capture-not-found'),
                 ({'captureId': 'x' * 81}, 'capture-not-found'),
                 ({'researchId': 'same-page'}, 'invalid-discovery-scope'),
                 ({'researchUrl': 'https://example.test/orders'}, 'invalid-discovery-scope')]
        for changes, code in cases:
            with self.subTest(code=code, keys=list(changes)):
                self.job = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), **base, **changes}
                result = self.execute()
                self.assertEqual(result['status'], 'blocked', result)
                self.assertEqual(result['error']['code'], code)
                self.assertFalse(result['actionAttempted'])
                self.assertEqual(self.clients, [])
        for only in ({'captureId': 'cap-query'}, {'regionSelector': '#results'}):
            self.job = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), 'operation': 'discover-controls', **only}
            self.assertEqual(self.execute()['error']['code'], 'invalid-discovery-scope')
            self.assertEqual(self.clients, [])
        self.job = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), 'operation': 'discover-controls'}
        self.assertEqual(self.execute()['error']['code'], 'research-id-needed')
        self.assertEqual(self.clients, [])

    def test_sample_discovery_forwards_optional_trimmed_peer_selector_only_in_sample_mode(self):
        self.job.update(operation='discover-controls', captureId='cap-query', regionSelector='#results',
                        peerSelector='  h3 a.result-title  ')
        result = self.execute()
        self.assertEqual(result['status'], 'completed', result)
        self.assertFalse(result['actionAttempted'])
        expression = self.clients[-1].calls[-1][1]['expression']
        parameters = json.loads(expression[expression.rfind(')(') + 2:-1])
        self.assertEqual(parameters['peerSelector'], 'h3 a.result-title')
        self.assertEqual(parameters['regionSelector'], '#results')
        self.assertEqual(parameters['captures'], [self.bundle['captures'][1]])
        self.assertFalse((self.learning / '.executions').exists())
        self.assertEqual(self.new_urls, {})

    def test_sample_peer_selector_rejects_invalid_values_and_missing_sample_scope_before_connecting(self):
        base = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), 'operation': 'discover-controls'}
        for peer in (None, [], True, '', ' ', 'h3\na', 'h3 a\x7f', '#' + 'x' * 512, '\ud800'):
            with self.subTest(peer_type=type(peer).__name__):
                self.job = {**base, 'captureId': 'cap-query', 'regionSelector': '#results', 'peerSelector': peer}
                result = self.execute()
                self.assertEqual(result['error']['code'], 'invalid-discovery-scope')
                self.assertFalse(result['actionAttempted'])
                self.assertEqual(self.clients, [])
        for missing in ({}, {'captureId': 'cap-query'}, {'regionSelector': '#results'}, {'researchId': 'existing'}):
            with self.subTest(missing=missing):
                self.job = {**base, **missing, 'peerSelector': 'h3 a'}
                self.assertEqual(self.execute()['error']['code'], 'invalid-discovery-scope')
                self.assertEqual(self.clients, [])

    def test_sample_discovery_keeps_url_hash_and_path_guards_and_does_not_restore_missing_tab(self):
        self.job.update(operation='discover-controls', captureId='cap-query', regionSelector='#results')
        self.live_url = PAGE + '-changed'
        self.assertEqual(self.execute()['error']['code'], 'page-changed')
        self.assertEqual(len(self.clients[-1].calls), 1)
        self.job['expectedUrlHash'] = self.digest(self.live_url)
        self.assertEqual(self.execute()['status'], 'completed')
        self.live_url = 'https://example.test/another-path?q=fixture'
        self.job['expectedUrlHash'] = self.digest(self.live_url)
        self.assertEqual(self.execute()['error']['code'], 'page-changed')
        self.assertEqual(len(self.clients[-1].calls), 1)
        self.live_url = PAGE
        self.job.pop('expectedUrlHash')
        self.bundle['taskIntent']['actionPolicy'] = 'infer-from-purpose'
        self.pages = [self.pages[0]]
        result = self.execute()
        self.assertEqual(result['error']['code'], 'target-not-found')
        self.assertEqual(self.clients[-1].calls, [])
        self.assertEqual(self.new_urls, {})

    def test_sample_discovery_propagates_scope_failures_without_action_attempts_or_journal(self):
        self.job.update(operation='discover-controls', captureId='cap-query', regionSelector='#results')
        for code in ('discovery-region-not-unique', 'sample-not-located', 'sample-outside-region'):
            with self.subTest(code=code):
                self.observed = {'status': 'blocked', 'actionAttempted': False,
                                 'error': {'code': code, 'message': 'Fixture scope failure'}}
                result = self.execute()
                self.assertEqual(result['error']['code'], code)
                self.assertFalse(result['actionAttempted'])
                self.assertFalse((self.learning / '.executions').exists())
                self.assertEqual(self.new_urls, {})

    def test_url_route_change_blocks_action_and_explicit_fingerprint_allows_read(self):
        self.live_url = PAGE.replace('#list', '#another')
        result = self.execute()
        self.assertEqual(result['error']['code'], 'page-changed')
        self.assertEqual(len(self.clients[-1].calls), 1)
        self.job['expectedUrlHash'] = self.digest(self.live_url)
        result = self.execute()
        self.assertEqual(result['status'], 'completed')

    def test_external_endpoint_and_boolean_versions_are_rejected_before_client(self):
        for change in ('endpoint', 'job-version', 'intent-version'):
            with self.subTest(change=change):
                original_bundle, original_job = copy.deepcopy(self.bundle), copy.deepcopy(self.job)
                if change == 'endpoint':self.bundle['connection']['endpoint'] = 'https://external.example.test:9222'
                elif change == 'job-version':self.job['schemaVersion'] = True
                else:self.bundle['taskIntent']['contractVersion'] = True
                self.assertEqual(self.execute()['status'], 'blocked')
                self.assertEqual(self.clients, [])
                self.bundle, self.job = original_bundle, original_job

    def test_action_scope_allowed_action_and_typed_parameter_guard(self):
        cases = [({'purposeScope': 'business-write'}, 'purpose-not-authorized'),
                 ({'action': 'fill'}, 'action-not-allowed'),
                 ({'captureId': 'cap-input', 'action': 'fill'}, 'missing-action-value'),
                 ({'captureId': 'cap-missing'}, 'invalid-action')]
        for updates, code in cases:
            with self.subTest(code=code):
                self.action()
                self.job.update(updates)
                self.assertEqual(self.execute()['error']['code'], code)
                self.assertEqual(self.clients, [])

    def test_inferred_policy_uses_bundle_policy_and_keeps_legacy_annotations_unchanged(self):
        self.bundle['taskIntent']['actionPolicy'] = 'infer-from-purpose'
        for index, (action, capture, annotation) in enumerate((
                ('click', 'cap-query', {'allowedActions': ['read']}),
                ('fill', 'cap-input', {}))):
            with self.subTest(action=action):
                self.job_path = self.learning / f'inferred-{index}.json'
                selected = next(item for item in self.bundle['captures'] if item['captureId'] == capture)
                selected['capture']['annotation'] = annotation
                before = copy.deepcopy(annotation)
                self.action(action, capture, **({'value': 'explicit fixture value'} if action == 'fill' else {}))
                result = self.execute()
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['actionPolicy'], 'infer-from-purpose')
                self.assertIn('"actionPolicy": "infer-from-purpose"', self.clients[-1].calls[-1][1]['expression'])
                self.assertEqual(selected['capture']['annotation'], before)
                self.assertEqual(json.loads(self.bundle_path.read_text(encoding='utf-8'))['captures'], self.bundle['captures'])

    def test_job_cannot_override_legacy_policy_and_unknown_bundle_policy_never_connects(self):
        self.action('fill', 'cap-query', value='fixture')
        self.job['actionPolicy'] = 'infer-from-purpose'
        self.assertEqual(self.execute()['error']['code'], 'action-not-allowed')
        self.assertEqual(self.clients, [])
        for policy in (None, True, [], 'allow-everything'):
            with self.subTest(policy=policy):
                self.bundle['taskIntent']['actionPolicy'] = policy
                self.assertEqual(self.execute()['error']['code'], 'unsupported-action-policy')
                self.assertEqual(self.clients, [])

    def test_inferred_policy_retains_scope_parameter_and_capture_guards(self):
        self.bundle['taskIntent']['actionPolicy'] = 'infer-from-purpose'
        for changes, code in (({'purposeScope': 'business-write'}, 'purpose-not-authorized'),
                              ({'action': 'fill'}, 'missing-action-value'),
                              ({'action': 'check', 'value': 'yes'}, 'missing-action-value'),
                              ({'captureId': 'cap-other'}, 'invalid-action')):
            with self.subTest(code=code):
                self.job = {'schemaVersion': 1, 'bundlePath': str(self.bundle_path), 'operation': 'inspect'}
                self.action()
                self.job.update(changes)
                self.assertEqual(self.execute()['error']['code'], code)
                self.assertEqual(self.clients, [])

    def test_policy_change_cannot_reuse_an_old_action_receipt(self):
        self.action()
        self.assertEqual(self.execute()['status'], 'completed')
        self.bundle['taskIntent']['actionPolicy'] = 'infer-from-purpose'
        result = self.execute()
        self.assertEqual(result['error']['code'], 'job-was-modified')
        self.assertEqual(len(self.clients), 1)

    def test_inferred_action_remains_once_only_after_uncertain_submission(self):
        self.bundle['taskIntent']['actionPolicy'] = 'infer-from-purpose'
        self.action()
        self.failure = True
        self.assertEqual(self.execute()['status'], 'unknown')
        second = self.execute()
        self.assertEqual(second['status'], 'unknown')
        self.assertTrue(second['duplicate'])
        self.assertEqual(len(self.clients), 1)

    def test_same_action_job_is_executed_once_and_values_are_not_journaled(self):
        secret = 'VALUE_ONLY_IN_EXPLICIT_JOB_NOT_IN_ANY_RESULT'
        self.action('fill', 'cap-input', value=secret)
        self.observed['evidence']['valueMatchesRequested'] = True
        first = self.execute()
        second = self.execute()
        self.assertEqual(first['status'], 'completed')
        self.assertFalse(first['businessSuccessVerified'])
        self.assertTrue(second['duplicate'])
        self.assertEqual(len(self.clients), 1)
        for path in (self.learning / '.executions').iterdir():
            self.assertNotIn(secret, path.read_text(encoding='utf-8'))
        self.assertNotIn(secret, self.output.read_text(encoding='utf-8'))

    def test_changed_content_same_action_file_is_blocked(self):
        self.action()
        self.execute()
        self.job['purposeScope'] = 'reversible'
        result = self.execute()
        self.assertEqual(result['error']['code'], 'job-was-modified')
        self.assertEqual(len(self.clients), 1)

    def test_disconnect_after_submission_is_unknown_and_never_submitted_again(self):
        self.action()
        self.failure = True
        first = self.execute()
        second = self.execute()
        self.assertEqual(first['status'], 'unknown')
        self.assertTrue(first['actionAttempted'])
        self.assertEqual(second['status'], 'unknown')
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(len(self.clients[0].calls), 2)
        self.assertNotIn('RAW_PRIVATE', self.output.read_text(encoding='utf-8'))

    def test_pending_exclusive_claim_blocks_a_subsequent_invocation(self):
        self.action()
        self.execute()
        journal = next((self.learning / '.executions').glob('*.json'))
        state = json.loads(journal.read_text(encoding='utf-8'))
        state.update(phase='executing', result=None, actionAttempted=True)
        journal.write_text(json.dumps(state), encoding='utf-8')
        result = self.execute()
        self.assertEqual(result['status'], 'unknown')
        self.assertTrue(result['duplicate'])
        self.assertEqual(len(self.clients), 1)

    def test_two_processes_submit_the_same_action_job_only_once(self):
        self.action()
        self.bundle_path.write_text(json.dumps(self.bundle), encoding='utf-8')
        self.job_path.write_text(json.dumps(self.job), encoding='utf-8')
        marker = self.learning / 'fake-dispatches.txt'
        code = '''import json,sys,time
from control_forge.browser.cdp_task import run_task
class Client:
 def __init__(self, endpoint):self.count=0
 def list_pages(self):return [{"id":"selected-target","type":"page","url":sys.argv[4]}]
 def connect(self, target):pass
 def close(self):pass
 def call(self, method, params, timeout=10):
  self.count+=1
  if self.count==1:return {"result":{"value":{"url":sys.argv[4],"title":"Fixture"}}}
  with open(sys.argv[3],"a",encoding="utf-8") as stream:stream.write("dispatch\\n")
  time.sleep(.2)
  return {"result":{"value":{"status":"completed","actionAttempted":True,"evidence":{"actionDispatched":True}}}}
print(json.dumps(run_task(sys.argv[1],sys.argv[2],client_factory=Client)))
'''
        processes = [subprocess.Popen([sys.executable, '-c', code, str(self.job_path),
                      str(self.learning / (str(index) + '-result.json')), str(marker), PAGE],
                      cwd=Path(__file__).resolve().parents[2], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for index in range(2)]
        outcomes = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stderr)
            outcomes.append(json.loads(stdout))
        self.assertTrue(marker.is_file(), outcomes)
        self.assertEqual(marker.read_text(encoding='utf-8').splitlines(), ['dispatch'])
        self.assertEqual(sum(result.get('duplicate') is True for result in outcomes), 1)
        self.assertTrue(all(result['status'] in {'completed', 'unknown'} for result in outcomes))

    def test_inspect_can_be_repeated_without_action_journal(self):
        self.execute();self.execute()
        self.assertEqual(len(self.clients), 2)
        self.assertFalse((self.learning / '.executions').exists())

    @unittest.skipUnless(shutil.which('node'), 'Local Node runtime unavailable for wrapper integration fixture')
    def test_python_wrapper_without_capture_id_inspects_all_cards_in_actual_javascript(self):
        result = self.execute_with_javascript()
        self.assertEqual(result['status'], 'completed', result)
        self.assertNotIn('captureId', self.javascript_parameters)
        self.assertEqual([item['captureId'] for item in result['controls']], ['cap-input', 'cap-query'])
        self.assertTrue(all(item['status'] == 'located' for item in result['controls']))
        self.assertFalse(result['actionAttempted'])
        self.assertEqual(self.javascript_events, [])
        self.assertFalse((self.learning / '.executions').exists())

    @unittest.skipUnless(shutil.which('node'), 'Local Node runtime unavailable for wrapper integration fixture')
    def test_python_wrapper_without_capture_id_keeps_legacy_research_discovery(self):
        self.job.update(operation='ensure-page', researchId='results', researchUrl='https://example.test/results')
        self.assertEqual(self.execute()['status'], 'completed')
        created = dict(self.new_urls)
        self.job.pop('researchUrl')
        self.job['operation'] = 'discover-controls'
        result = self.execute_with_javascript()
        self.assertEqual(result['status'], 'completed', result)
        self.assertNotIn('captureId', self.javascript_parameters)
        self.assertNotIn('sampleCaptureId', result)
        self.assertEqual(len(result['controls']), 2)
        self.assertEqual(result['researchId'], 'results')
        self.assertEqual(result['page']['path'], '/results')
        self.assertEqual(self.new_urls, created)
        self.assertFalse(result['actionAttempted'])
        self.assertEqual(self.javascript_events, [])

    @unittest.skipUnless(shutil.which('node'), 'Local Node runtime unavailable for wrapper integration fixture')
    def test_python_wrapper_preserves_explicit_invalid_capture_id_errors_and_valid_single_inspect(self):
        for capture_id in (None, '', 'cap-missing'):
            with self.subTest(capture_id=capture_id):
                self.job['captureId'] = capture_id
                result = self.execute_with_javascript()
                self.assertEqual(result['status'], 'blocked', result)
                self.assertEqual(result['error']['code'], 'capture-not-found')
                self.assertIn('captureId', self.javascript_parameters)
                self.assertEqual(self.javascript_parameters['captureId'], capture_id)
                self.assertFalse(result['actionAttempted'])
                self.assertEqual(self.javascript_events, [])
        self.job['captureId'] = 'cap-query'
        result = self.execute_with_javascript()
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual([item['captureId'] for item in result['controls']], ['cap-query'])
        self.assertEqual(self.javascript_events, [])

    def test_invalid_locator_or_multi_match_receipts_remain_blocked_no_attempt(self):
        self.action()
        self.observed = {'status': 'blocked', 'actionAttempted': False,
                         'error': {'code': 'control-not-located', 'message': 'fixture'},
                         'controls': [{'captureId': 'cap-query', 'status': 'ambiguous', 'matchCount': 2}]}
        result = self.execute()
        self.assertEqual(result['status'], 'blocked')
        self.assertFalse(result['actionAttempted'])

    def test_output_and_input_are_confined_to_learning(self):
        self.bundle_path.write_text(json.dumps(self.bundle), encoding='utf-8')
        self.job_path.write_text(json.dumps(self.job), encoding='utf-8')
        outside = self.root / 'outside.json'
        result = run_task(self.job_path, outside, client_factory=self.factory)
        self.assertEqual(result['status'], 'blocked')
        self.assertFalse(outside.exists())
        original = self.job_path.read_bytes()
        result = run_task(self.job_path, self.job_path, client_factory=self.factory)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(self.job_path.read_bytes(), original)
        outside.write_text(json.dumps(self.job), encoding='utf-8')
        result = run_task(outside, self.output, client_factory=self.factory)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(self.clients, [])

    def test_post_action_location_is_returned_as_hash_without_literal_query(self):
        self.action()
        after = PAGE.replace('#list', '#results')
        self.observed['_pageLocation'] = {'url': after, 'title': 'Results'}
        result = self.execute()
        self.assertEqual(result['page']['urlSha256'], self.digest(after))
        self.assertNotIn('_pageLocation', result)
        self.assertNotIn('DO_NOT_PERSIST', json.dumps(result))


NODE_FIXTURE = r'''
const fs = require('fs'), vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const events = [];
class Base {
 constructor(spec) { Object.assign(this, {labels:[],readOnly:false,checked:false,textContent:'Query'}, spec); this.tagName=this.tagName||'BUTTON';this.attributes=this.attributes||{};this.type=this.attributes.type||'text';this._value=this.initialValue||'';this.parentElement=spec.parent?new Base(spec.parent):null; }
 getAttribute(key){return this.attributes[key]||null;} hasAttribute(key){return key in this.attributes;}
 getBoundingClientRect(){return {width:this.hidden?0:100,height:20};}
 closest(selector){if(selector==='form')return null;const attribute=selector.match(/^\[([\w-]+)="([^"\\]*)"\]$/);if(attribute){for(let element=this;element;element=element.parentElement)if(element.getAttribute(attribute[1])===attribute[2])return element;return null;}return selector.split(',').some(part=>part.toLowerCase()===this.tagName.toLowerCase()||part==='[hidden]'&&this.hidden)?this:null;}
 matches(selector){return selector.split(',').some(part=>part===':disabled'?Boolean(this.disabled):part==='[contenteditable]'?false:part==='input[type="checkbox"]'?this.tagName==='INPUT'&&this.type==='checkbox':part==='input[type="radio"]'?this.tagName==='INPUT'&&this.type==='radio':part.toLowerCase()===this.tagName.toLowerCase());}
 dispatchEvent(event){events.push(event.type);return true;}
 click(){events.push('click');if(this.type==='checkbox')this.checked=!this.checked;}
}
class Input extends Base {} Object.defineProperty(Input.prototype,'value',{get(){return this._value},set(value){this._value=value}});
class Area extends Input {} Object.defineProperty(Area.prototype,'value',Object.getOwnPropertyDescriptor(Input.prototype,'value'));
class Select extends Input {} Object.defineProperty(Select.prototype,'value',Object.getOwnPropertyDescriptor(Input.prototype,'value'));
const specs=input.elements||[{tagName:'BUTTON',attributes:{id:'query'}}];
const elements=specs.map(spec=>new ({INPUT:Input,TEXTAREA:Area,SELECT:Select}[spec.tagName]||Base)(spec));
const document={title:'Fixture',body:{},getElementById(id){return elements.find(element=>element.attributes.id===id)||null;},querySelectorAll(selector){if(selector==='[[')throw Error('invalid css');if(input.selectorMatches&&Object.hasOwn(input.selectorMatches,selector))return input.selectorMatches[selector].map(index=>elements[index]);if(selector==='button,a,input,textarea,select,[role]')return elements;if(selector[0]==='#')return elements.filter(element=>element.attributes.id===selector.slice(1));if(/^[a-z]+$/.test(selector))return elements.filter(element=>element.tagName.toLowerCase()===selector);return [];},createTreeWalker(){const nodes=(input.textNodes||[]).map(spec=>({textContent:spec.text,parentElement:new Base({tagName:spec.tagName||'P',hidden:spec.hidden,attributes:{}})}));let index=-1;return{currentNode:null,nextNode(){this.currentNode=nodes[++index];return Boolean(this.currentNode)}};}};
const location={href:input.url||'https://example.test/orders'};
const context={document,location,NodeFilter:{SHOW_TEXT:4},HTMLInputElement:Input,HTMLTextAreaElement:Area,HTMLSelectElement:Select,Event:class{constructor(type){this.type=type;}},getComputedStyle(){return{display:'block',visibility:'visible',opacity:'1'}}};
const result=vm.runInNewContext(input.expression||'('+fs.readFileSync(process.argv[1],'utf8')+')('+JSON.stringify(input.task)+')',context);
delete result._pageLocation;
process.stdout.write(JSON.stringify({result,events}));
'''


@unittest.skipUnless(shutil.which('node'), 'Local Node runtime unavailable for fixed DOM fixture')
class ScriptTests(unittest.TestCase):
    def execute(self, action=None, elements=None, selectors=None, text_nodes=None, annotation=None, control=None, selector_matches=None, **extra):
        task = {'operation': 'act' if action else 'inspect', 'expectedLiveUrl': 'https://example.test/orders',
                'captureId': 'cap-query', 'action': action,
                'captures': [{'captureId': 'cap-query', 'capture': {
                    'control': {'locatorCandidates': [], 'selectors': selectors or [{'strategy': 'css', 'value': '#query'}], **(control or {})},
                    'annotation': ({'allowedActions': ['read', 'click', 'fill', 'select', 'check']}
                                   if annotation is None else annotation)}}], **extra}
        fixture = {'task': task}
        if elements is not None:fixture['elements'] = elements
        if text_nodes is not None:fixture['textNodes'] = text_nodes
        if selector_matches is not None:fixture['selectorMatches'] = selector_matches
        run = subprocess.run([shutil.which('node'), '-e', NODE_FIXTURE, str(SCRIPT)],
                             input=json.dumps(fixture), text=True, capture_output=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_fixed_template_uses_nonempty_selectors_and_returns_locator_counts(self):
        receipt = self.execute()
        self.assertEqual(receipt['result']['controls'][0]['status'], 'located')
        self.assertEqual(receipt['result']['controls'][0]['matchCount'], 1)
        self.assertEqual(receipt['events'], [])

    def test_bad_ambiguous_hidden_disabled_and_sensitive_controls_do_not_click(self):
        cases = [({}, [{'strategy': 'css', 'value': '[['}], 'invalid-locator'),
                 ({'elements': [{'tagName': 'BUTTON', 'attributes': {'id': 'query'}}]*2}, None, 'ambiguous'),
                 ({'elements': [{'tagName': 'BUTTON', 'hidden': True, 'attributes': {'id': 'query'}}]}, None, None),
                 ({'elements': [{'tagName': 'BUTTON', 'disabled': True, 'attributes': {'id': 'query'}}]}, None, None),
                 ({'elements': [{'tagName': 'INPUT', 'attributes': {'id': 'query', 'type': 'password'}}]}, None, 'sensitive')]
        for fixture, selectors, status in cases:
            with self.subTest(status=status, fixture=fixture):
                receipt = self.execute('click', selectors=selectors, **fixture)
                self.assertEqual(receipt['result']['status'], 'blocked')
                self.assertFalse(receipt['result']['actionAttempted'])
                self.assertEqual(receipt['events'], [])
                if status:self.assertEqual(receipt['result']['controls'][0]['status'], status)

    def test_fill_displays_only_matching_boolean_and_standard_frontend_events(self):
        receipt = self.execute('fill', elements=[{'tagName': 'INPUT', 'initialValue': 'OLD_PRIVATE_VALUE',
                                                 'attributes': {'id': 'query'}}], value='NEW_PRIVATE_VALUE')
        self.assertEqual(receipt['result']['status'], 'completed')
        self.assertTrue(receipt['result']['evidence']['valueMatchesRequested'])
        self.assertEqual(receipt['events'], ['input', 'change'])
        self.assertNotIn('PRIVATE_VALUE', json.dumps(receipt))

    def test_inferred_actions_do_not_require_legacy_allowed_actions(self):
        input_element = [{'tagName': 'INPUT', 'attributes': {'id': 'query'}}]
        old = self.execute('fill', elements=input_element, value='fixture', annotation={'allowedActions': ['read']})
        self.assertEqual(old['result']['error']['code'], 'action-not-allowed')
        self.assertEqual(old['events'], [])
        cases = [('click', None, {}, ['click']),
                 ('fill', input_element, {'value': 'fixture'}, ['input', 'change']),
                 ('check', [{'tagName': 'INPUT', 'attributes': {'id': 'query', 'type': 'checkbox'}}],
                  {'value': True}, ['click']),
                 ('select', [{'tagName': 'SELECT', 'attributes': {'id': 'query'},
                              'options': [{'value': 'fixture', 'disabled': False}]}],
                  {'value': 'fixture'}, ['input', 'change'])]
        for action, elements, extra, events in cases:
            with self.subTest(action=action):
                receipt = self.execute(action, elements=elements, annotation={},
                                       actionPolicy='infer-from-purpose', **extra)
                self.assertEqual(receipt['result']['status'], 'completed')
                self.assertEqual(receipt['events'], events)

    def test_inferred_policy_does_not_bypass_dom_route_or_parameter_checks(self):
        cases = [('fill', {}, 'invalid-fill'),
                 ('click', {'expectedLiveUrl': 'https://example.test/wrong'}, 'page-changed'),
                 ('click', {'elements': [{'tagName': 'BUTTON', 'disabled': True, 'attributes': {'id': 'query'}}]}, 'control-unavailable'),
                 ('click', {'elements': [{'tagName': 'INPUT', 'attributes': {'id': 'query', 'type': 'password'}}]}, 'control-not-located')]
        for action, extra, code in cases:
            with self.subTest(action=action, code=code):
                receipt = self.execute(action, annotation={}, actionPolicy='infer-from-purpose', **extra)
                self.assertEqual(receipt['result']['error']['code'], code)
                self.assertFalse(receipt['result']['actionAttempted'])
                self.assertEqual(receipt['events'], [])
        for policy in (None, 'allow-everything'):
            receipt = self.execute('click', actionPolicy=policy)
            self.assertEqual(receipt['result']['error']['code'], 'unsupported-action-policy')
            self.assertEqual(receipt['events'], [])

    def test_click_occurs_once_and_does_not_claim_business_success(self):
        receipt = self.execute('click')
        self.assertEqual(receipt['events'], ['click'])
        self.assertTrue(receipt['result']['actionAttempted'])
        self.assertFalse(receipt['result']['businessSuccessVerified'])

    def test_check_requires_explicit_state_and_does_not_toggle_matching_state(self):
        elements = [{'tagName': 'INPUT', 'checked': True, 'attributes': {'id': 'query', 'type': 'checkbox'}}]
        receipt = self.execute('check', elements=elements, value=True)
        self.assertEqual(receipt['events'], [])
        self.assertTrue(receipt['result']['evidence']['checkedMatchesRequested'])
        receipt = self.execute('check', elements=elements, value=False)
        self.assertEqual(receipt['events'], ['click'])
        self.assertTrue(receipt['result']['evidence']['checkedMatchesRequested'])

    def test_id_and_role_name_candidates_use_actual_matching(self):
        for locator in ({'strategy': 'id', 'value': 'query'},
                        {'strategy': 'role', 'role': 'button', 'name': 'Query'}):
            with self.subTest(locator=locator):
                receipt = self.execute(selectors=[locator])
                self.assertEqual(receipt['result']['controls'][0]['status'], 'located')
                self.assertEqual(receipt['events'], [])

    def test_inspect_with_capture_id_returns_only_that_card_and_rejects_unknown_id(self):
        captures=[{'captureId':capture_id,'capture':{'control':{'selectors':[{'strategy':'css','value':'#query'}]}}}
                  for capture_id in ('cap-first','cap-next')]
        receipt=self.execute(captures=captures,captureId='cap-next')
        self.assertEqual([item['captureId'] for item in receipt['result']['controls']],['cap-next'])
        receipt=self.execute(captures=captures,captureId='cap-missing')
        self.assertEqual(receipt['result']['error']['code'],'capture-not-found')
        self.assertFalse(receipt['result']['actionAttempted'])

    def test_missing_strong_locator_cannot_degrade_to_a_now_unique_tag(self):
        receipt=self.execute('click',elements=[{'tagName':'BUTTON','attributes':{'id':'another'}}],
            control={'tagName':'button'},selectors=[{'strategy':'css','value':'#query'},
                                                    {'strategy':'css','value':'button'}])
        self.assertEqual(receipt['result']['status'],'blocked')
        self.assertEqual(receipt['result']['controls'][0]['status'],'identity-mismatch')
        self.assertEqual(receipt['events'],[])

    def test_role_scope_is_a_target_range_and_never_searches_other_regions(self):
        locator={'strategy':'role','role':'link','name':'2','scope':'#pages a'}
        elements=[{'tagName':'A','textContent':'3','attributes':{'href':'/page3'}},
                  {'tagName':'A','textContent':'2','attributes':{'href':'/unrelated'}}]
        receipt=self.execute('click',elements=elements,selectors=[locator],control={'tagName':'a'},
            selector_matches={'#pages a':[0]})
        self.assertEqual(receipt['result']['status'],'blocked')
        self.assertEqual(receipt['events'],[])
        receipt=self.execute(elements=elements,selectors=[locator],control={'tagName':'a'},
            selector_matches={'#pages a':[1]})
        self.assertEqual(receipt['result']['controls'][0]['status'],'located')
        self.assertEqual(receipt['result']['controls'][0]['locator'],locator)
        for invalid in ('','[[',None,42):
            with self.subTest(scope=invalid):
                receipt=self.execute('click',elements=elements,selectors=[{**locator,'scope':invalid}])
                self.assertEqual(receipt['result']['status'],'blocked')
                self.assertEqual(receipt['events'],[])

    def test_legacy_region_range_uses_captured_dom_name_not_human_annotation(self):
        selector='ul[id="filters"] a'
        elements=[{'tagName':'A','textContent':'2025以来','attributes':{'href':'/search?year=2025'}},
                  {'tagName':'A','textContent':'2026以来','attributes':{'href':'/search?year=2026'}}]
        receipt=self.execute('click',elements=elements,control={'tagName':'a','domNameHint':'2026以来','name':'人写名称'},
            annotation={'name':'2025以来','allowedActions':['click']},
            selectors=[{'strategy':'css','value':selector},{'strategy':'css','value':'a'}],
            selector_matches={selector:[0,1]})
        self.assertEqual(receipt['result']['status'],'completed')
        self.assertEqual(receipt['result']['evidence']['control']['locator'],
            {'strategy':'role','role':'link','name':'2026以来','scope':selector})
        self.assertEqual(receipt['events'],['click'])
        for name in ('不存在','重复'):
            with self.subTest(name=name):
                fixture=[{**item,'textContent':'重复'} for item in elements]
                receipt=self.execute('click',elements=fixture,control={'tagName':'a','domNameHint':name},
                    selectors=[{'strategy':'css','value':selector}],selector_matches={selector:[0,1]})
                self.assertEqual(receipt['result']['status'],'blocked')
                self.assertEqual(receipt['events'],[])

    def test_link_identity_rejects_changed_text_even_in_a_reused_id_slot(self):
        receipt=self.execute('click',elements=[{'tagName':'A','textContent':'结果B','attributes':{'id':'query','href':'/b'}}],
            control={'tagName':'a','domNameHint':'结果A','name':'结果B'},annotation={'name':'结果B','allowedActions':['click']})
        self.assertEqual(receipt['result']['status'],'blocked')
        self.assertEqual(receipt['result']['controls'][0]['status'],'identity-mismatch')
        self.assertEqual(receipt['events'],[])

    def test_business_scope_cannot_be_lost_even_when_another_strong_locator_matches(self):
        selector='[data-record-id="A"] a';other='a[data-action="details"]'
        elements=[{'tagName':'A','textContent':'详情','attributes':{'data-action':'details','href':'/b'},
                   'parent':{'tagName':'DIV','attributes':{'data-record-id':'B'}}}]
        receipt=self.execute('click',elements=elements,control={'tagName':'a','domNameHint':'详情'},
            selectors=[{'strategy':'css','value':selector},{'strategy':'css','value':other}],
            selector_matches={selector:[],other:[0]})
        self.assertEqual(receipt['result']['status'],'blocked')
        self.assertEqual(receipt['events'],[])

    def test_stable_button_and_business_key_allow_changing_display_text(self):
        receipt=self.execute('click',elements=[{'tagName':'BUTTON','textContent':'查询（12）','attributes':{'id':'query'}}],
            control={'tagName':'button','domNameHint':'查询（11）'})
        self.assertEqual(receipt['result']['status'],'completed')
        elements=[{'tagName':'A','textContent':'新标题','attributes':{'id':'query','href':'/new'},
                   'parent':{'tagName':'DIV','attributes':{'data-record-id':'A'}}}]
        receipt=self.execute('click',elements=elements,control={'tagName':'a','domNameHint':'旧标题',
            'ancestors':[{'tagName':'div','attributes':{'data-record-id':'A'}}]})
        self.assertEqual(receipt['result']['status'],'completed')
        self.assertEqual(receipt['events'],['click'])

    def test_stable_link_name_allows_changed_navigation_path_or_query(self):
        receipt=self.execute('click',elements=[{'tagName':'A','textContent':'下一页','attributes':{'id':'query','href':'/page3?offset=20'}}],
            control={'tagName':'a','domNameHint':'下一页','attributes':{'href':'https://example.test/page2'}})
        self.assertEqual(receipt['result']['status'],'completed')
        self.assertEqual(receipt['events'],['click'])

    def test_read_page_is_bounded_and_excludes_input_and_hidden_text(self):
        receipt = self.execute(operation='read-page', text_nodes=[
            {'tagName': 'INPUT', 'text': 'ORIGINAL_INPUT_SECRET'},
            {'tagName': 'TEXTAREA', 'text': 'ORIGINAL_TEXTAREA_SECRET'},
            {'tagName': 'SCRIPT', 'text': 'INTERNAL_SCRIPT_SECRET'},
            {'tagName': 'P', 'hidden': True, 'text': 'HIDDEN_SECRET'},
            {'tagName': 'P', 'text': 'Readable output ' + 'X' * 4000}])
        evidence = receipt['result']['evidence']
        self.assertTrue(evidence['truncated'])
        self.assertLessEqual(len(evidence['text']), 3000)
        self.assertNotIn('SECRET', evidence['text'])
        self.assertEqual(receipt['events'], [])

    def test_select_requires_existing_enabled_option_and_does_not_echo_value(self):
        elements = [{'tagName': 'SELECT', 'attributes': {'id': 'query'},
                     'options': [{'value': 'PARAMETER_ONLY', 'disabled': False}]}]
        receipt = self.execute('select', elements=elements, value='PARAMETER_ONLY')
        self.assertTrue(receipt['result']['evidence']['selectionMatchesRequested'])
        self.assertNotIn('PARAMETER_ONLY', json.dumps(receipt))
        self.assertEqual(receipt['events'], ['input', 'change'])
        receipt = self.execute('select', elements=elements, value='MISSING')
        self.assertEqual(receipt['result']['status'], 'blocked')
        self.assertEqual(receipt['events'], [])

    def test_route_changes_inside_the_action_call_prevent_dispatch(self):
        receipt = self.execute('click', expectedLiveUrl='https://example.test/wrong')
        self.assertEqual(receipt['result']['status'], 'blocked')
        self.assertFalse(receipt['result']['actionAttempted'])
        self.assertEqual(receipt['events'], [])


if __name__ == '__main__':
    unittest.main()
