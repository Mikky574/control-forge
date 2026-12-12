import json
import base64
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge.browser.cdp_network import NetworkJobError, navigation_url_hash, observe_network, prepare_query, _request_body


class NetworkTests(unittest.TestCase):
    def test_query_rejects_external_paths_credentials_and_unbounded_projections(self):
        valid = {'purposeScope': 'read-only', 'request': {'path': '/api/orders/detail',
                 'query': {'tenantId': 'test-team', 'orderNo': 'DEMO-1042'},
                 'fields': {'order': 'data.orderNo', 'statuses': 'items.*.status'}}}
        self.assertEqual(prepare_query(valid)['fields']['statuses'], ['items', '*', 'status'])
        for field, value in [
            ('path', '//evil.test/api'), ('path', '/api/../admin'), ('path', '/api?token=x'),
            ('query', {'access_token': 'opaque'}), ('fields', {'status': 'details.accessToken'}),
            ('fields', {'status': 'items.*.orders.*.status'}),
        ]:
            with self.subTest(field=field, value=value), self.assertRaises(NetworkJobError):
                prepare_query({**valid, 'request': {**valid['request'], field: value}})

    def test_observer_reports_only_top_frame_same_origin_and_no_raw_material(self):
        class Client:
            on_event = None
            calls = []

            def call(self, method, params=None):
                self.calls.append(method)
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'root'}}}

        client = Client()
        def trigger():
            for key, frame, url in (
                ('expected', 'root', 'https://example.test/api/orders/1042?orderNo=PRIVATE_ID&token=PRIVATE_TOKEN'),
                ('child', 'child', 'https://example.test/api/child'),
                ('external', 'root', 'https://other.test/api/third-party'),
            ):
                client.on_event({'method': 'Network.requestWillBeSent', 'params': {
                    'requestId': key, 'frameId': frame, 'type': 'Fetch',
                    'request': {'url': url, 'method': 'GET', 'headers': {'Cookie': 'PRIVATE_COOKIE'}}}})
            client.on_event({'method': 'Network.responseReceived', 'params': {
                'requestId': 'expected', 'response': {'url': 'https://example.test/api/orders/1042',
                'status': 200, 'mimeType': 'application/json', 'headers': {'Set-Cookie': 'PRIVATE_RESPONSE'}}}})
            client.on_event({'method': 'Network.loadingFinished', 'params': {'requestId': 'expected'}})

        result = observe_network(client, 'https://example.test/orders', 1, trigger)
        self.assertGreaterEqual(result['evidence']['requests'][0].pop('startedMs'), 0)
        self.assertEqual(result['evidence']['requests'], [
            {'method': 'GET', 'pathTemplate': '/api/orders/{id}', 'queryKeys': ['orderNo'],
             'type': 'Fetch', 'credentialKindsObserved': ['cookie'],
             'httpStatus': 200, 'mimeType': 'application/json', 'finished': True}])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(client.calls, ['Page.getFrameTree', 'Network.enable', 'Network.disable'])
        self.assertIsNone(client.on_event)

    def test_request_schema_keeps_types_and_current_cdp_entries_without_values(self):
        payload = json.dumps({'filters': {'status': 'PRIVATE_FILTER', 'accessToken': 'PRIVATE_TOKEN'},
                              'page': 3, 'enabled': True, 'items': [{'orderNo': 'PRIVATE_ORDER'}]})
        request = {'headers': {'Content-Type': 'application/json'}, 'hasPostData': True,
                   'postDataEntries': [{'bytes': base64.b64encode(payload.encode()).decode()}]}
        body = _request_body(request)
        self.assertEqual(body['status'], 'observed')
        self.assertEqual(body['required'], 'unknown')
        fields = {field['path']: field['type'] for field in body['fields']}
        self.assertEqual(fields['filters.status'], 'string')
        self.assertEqual(fields['enabled'], 'boolean')
        self.assertEqual(fields['page'], 'number')
        self.assertEqual(fields['items.*.orderNo'], 'string')
        self.assertNotIn('accessToken', json.dumps(body))
        self.assertNotIn('PRIVATE', json.dumps(body))
        unavailable = _request_body({'hasPostData': True})
        self.assertEqual(unavailable['status'], 'unavailable')
        multipart = _request_body({'postData': 'PRIVATE_FILE',
                                  'headers': {'Content-Type': 'multipart/form-data; boundary=PRIVATE'}})
        self.assertEqual(multipart['status'], 'unsupported-encoding')
        self.assertNotIn('PRIVATE', json.dumps(multipart))
        large = _request_body({**request, 'postData': 'PRIVATE' * 10000})
        self.assertEqual(large['status'], 'size-limit')

    def test_optional_response_schema_is_bounded_and_does_not_claim_action_or_required_fields(self):
        class Client:
            on_event = None

            def __init__(self):
                self.calls = []

            def call(self, method, params=None, timeout=10):
                self.calls.append(method)
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'root'}}}
                if method == 'Network.getResponseBody':
                    payload = json.dumps({'items': [{'status': 'PRIVATE_STATUS', 'token': 'PRIVATE_TOKEN'}],
                                          'total': 1, 'sessionKey': 'PRIVATE_SESSION'})
                    return {'body': base64.b64encode(payload.encode()).decode(), 'base64Encoded': True}

        for include_schema in (False, True):
            client = Client()

            def trigger():
                client.on_event({'method': 'Network.requestWillBeSent', 'params': {
                    'requestId': 'expected', 'frameId': 'root', 'type': 'Fetch',
                    'initiator': {'type': 'script', 'stack': {'callFrames': [{
                        'url': 'https://example.test/assets/query.js?token=PRIVATE_SCRIPT', 'lineNumber': 8}]}},
                    'request': {'url': 'https://example.test/api/query?tenant=PRIVATE_TENANT', 'method': 'POST',
                                'headers': {'Content-Type': 'application/json', 'X-CSRF-Token': 'PRIVATE_CSRF'},
                                'postData': '{"status":"PRIVATE_INPUT","password":"PRIVATE_PASSWORD"}'}}})
                client.on_event({'method': 'Network.responseReceived', 'params': {
                    'requestId': 'expected', 'response': {'url': 'https://example.test/api/query',
                    'status': 200, 'mimeType': 'application/json'}}})
                client.on_event({'method': 'Network.loadingFinished', 'params': {
                    'requestId': 'expected', 'encodedDataLength': 240}})

            result = observe_network(client, 'https://example.test/orders', 25, trigger,
                                     include_response_schema=include_schema)
            record = result['evidence']['requests'][0]
            self.assertEqual(record['requestBody']['fields'], [{'path': 'status', 'type': 'string'}])
            self.assertEqual(record['initiator'], {'type': 'script', 'sourcePathTemplate': '/assets/query.js',
                                                   'lineNumber': 8})
            self.assertEqual(record['credentialKindsObserved'], ['csrf'])
            self.assertEqual(result['evidence']['actionAssociation'], 'unverified')
            self.assertNotIn('PRIVATE', json.dumps(result))
            if include_schema:
                self.assertEqual(record['responseSchema']['required'], 'unknown')
                self.assertIn({'path': 'items.*.status', 'type': 'string'}, record['responseSchema']['fields'])
                self.assertNotIn('sessionKey', json.dumps(result))
                self.assertEqual(record['responseSchemaStatus'], 'observed')
                self.assertIn('Network.getResponseBody', client.calls)
            else:
                self.assertNotIn('responseSchema', record)
                self.assertNotIn('Network.getResponseBody', client.calls)

    def test_query_requires_explicit_read_only_purpose_even_for_get(self):
        for scope in (None, 'same-origin', 'reversible'):
            with self.subTest(scope=scope), self.assertRaises(NetworkJobError) as caught:
                prepare_query({'purposeScope': scope, 'request': {'path': '/api/status',
                               'query': {}, 'fields': {'status': 'status'}}})
            self.assertEqual(caught.exception.code, 'query-not-read-only')

    def test_response_limits_and_raw_cdp_errors_do_not_become_contract_evidence(self):
        class Client:
            on_event = None

            def __init__(self):
                self.body_reads = 0

            def call(self, method, params=None, timeout=10):
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'root'}}}
                if method == 'Network.getResponseBody':
                    self.body_reads += 1
                    raise RuntimeError('PRIVATE_RESPONSE_CONTENT_IN_PROTOCOL_ERROR')

        for decoded_size, expected_reads in ((120000, 0), (100, 1)):
            client = Client()

            def trigger():
                for method, params in (
                    ('Network.requestWillBeSent', {'frameId': 'root', 'type': 'Fetch',
                     'request': {'url': 'https://example.test/api/query', 'method': 'GET'}}),
                    ('Network.responseReceived', {'response': {'url': 'https://example.test/api/query',
                     'status': 200, 'mimeType': 'application/json'}}),
                    ('Network.dataReceived', {'dataLength': decoded_size, 'encodedDataLength': 100}),
                    ('Network.loadingFinished', {'encodedDataLength': 100}),
                ):
                    client.on_event({'method': method, 'params': {'requestId': 'fixture', **params}})

            result = observe_network(client, 'https://example.test/orders', 25, trigger,
                                     include_response_schema=True)
            record = result['evidence']['requests'][0]
            self.assertEqual(client.body_reads, expected_reads)
            self.assertNotIn('responseSchema', record)
            self.assertNotEqual(record['responseSchemaStatus'], 'observed')
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_document_opt_in_observes_only_top_frame_get_metadata_and_never_reads_document_body(self):
        class Client:
            on_event = None

            def __init__(self):
                self.calls = []

            def call(self, method, params=None, timeout=10):
                self.calls.append(method)
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'root'}}}
                if method == 'Network.getResponseBody':
                    raise AssertionError('Document body must never be read')

        end = 'https://example.test/scholar?q=PRIVATE_QUERY&start=10'
        for include_document in (False, True):
            client = Client()

            def trigger():
                for request_id, frame in (('top', 'root'), ('child', 'child')):
                    client.on_event({'method': 'Network.requestWillBeSent', 'params': {
                        'requestId': request_id, 'frameId': frame, 'type': 'Document',
                        'request': {'method': 'GET', 'url': end, 'headers': {'Cookie': 'PRIVATE_COOKIE'}}}})
                    client.on_event({'method': 'Network.responseReceived', 'params': {
                        'requestId': request_id, 'response': {'url': end, 'status': 200,
                        'mimeType': 'application/json'}}})
                    client.on_event({'method': 'Network.loadingFinished', 'params': {
                        'requestId': request_id, 'encodedDataLength': 100}})

            result = observe_network(client, 'https://example.test/', 25, trigger,
                                     include_document=include_document, include_response_schema=True)
            requests = result['evidence']['requests']
            self.assertNotIn('Network.getResponseBody', client.calls)
            if include_document:
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0]['type'], 'Document')
                self.assertEqual(requests[0]['method'], 'GET')
                self.assertEqual(requests[0]['queryKeys'], ['q', 'start'])
                self.assertEqual(requests[0]['navigationUrlSha256'], navigation_url_hash(end))
                self.assertNotIn('responseSchema', requests[0])
                self.assertEqual(client.calls.count('Page.getFrameTree'), 2)
            else:
                self.assertEqual(requests, [])
                self.assertEqual(client.calls.count('Page.getFrameTree'), 1)
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_document_opt_in_rejects_cross_origin_post_and_changed_top_frame(self):
        class Client:
            on_event = None

            def __init__(self, change_frame=False):
                self.frame_reads = 0
                self.change_frame = change_frame

            def call(self, method, params=None, timeout=10):
                if method == 'Page.getFrameTree':
                    self.frame_reads += 1
                    return {'frameTree': {'frame': {'id': 'other' if self.change_frame and self.frame_reads > 1 else 'root'}}}

        for url, verb, change_frame, code in (
                ('https://other.test/sorry?private=PRIVATE_URL', 'GET', False, 'document-origin-mismatch'),
                ('https://example.test/scholar', 'POST', False, 'document-navigation-unverified'),
                ('https://example.test/scholar', 'GET', True, 'document-navigation-unverified')):
            client = Client(change_frame)

            def trigger():
                client.on_event({'method': 'Network.requestWillBeSent', 'params': {
                    'requestId': 'top', 'frameId': 'root', 'type': 'Document',
                    'request': {'method': verb, 'url': url}}})

            with self.subTest(code=code, verb=verb), self.assertRaises(NetworkJobError) as caught:
                observe_network(client, 'https://example.test/', 25, trigger, include_document=True)
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn('PRIVATE_URL', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
