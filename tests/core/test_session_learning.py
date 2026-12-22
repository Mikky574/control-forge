import json
from pathlib import Path
import tempfile
import unittest

from control_forge.browser.cross_tab_session import CrossTabSession
from control_forge.session_learning import export_session_bundle, portable_session
from control_forge.workspace import Workspace
from control_forge.zcode.zcode_handoff import HandoffError, _HandoffFiles


class SessionLearningTests(unittest.TestCase):
    def test_exports_cross_page_events_and_latest_annotations_with_stable_identity(self):
        endpoint = 'http://127.0.0.1:9222'
        first = 'https://example.test/search'
        second = 'https://example.test/results?token=credential-fixture#References'
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            recording = CrossTabSession('root', first, 'Search demo')

            def save(capture_id, url, trigger):
                ws.save_capture({
                    'captureId':capture_id, 'page':{'url':url, 'targetId':'root'},
                    'control':{'tagName':'button', 'jev':{'trigger':trigger}},
                    'annotation':{'name':'Search fixture', 'description':'Search by a public topic'},
                })
                recording.record_capture('root',capture_id,trigger=trigger,url=url)

            save('cap-start',first,'parameter-input')
            recording.record_navigation('root',second)
            save('cap-result',second,'left-click')
            portable = portable_session(recording.snapshot(),endpoint)
            bundle = export_session_bundle(ws,portable,endpoint)
            duplicate = export_session_bundle(ws,portable,endpoint)
            payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
            self.assertEqual([row['type'] for row in payload['timeline']],
                             ['session-started','capture-recorded','tab-navigated','capture-recorded'])
            self.assertEqual([row['capture']['page']['path'] for row in payload['captures']], ['/search','/results'])
            self.assertEqual(payload['timeline'][1]['trigger'],'parameter-input')
            self.assertEqual(payload['timeline'][2]['toUrl'],'https://example.test/results#References')
            self.assertFalse(payload['recording']['workflowExecutionValidated'])
            self.assertNotIn('credential-fixture',json.dumps(payload))
            files = _HandoffFiles(ws)
            fingerprint = files._bundle(bundle,transport='desktop-native-bridge')[-1]
            self.assertEqual(files._bundle(duplicate,transport='desktop-native-bridge')[-1],fingerprint)
            with self.assertRaisesRegex(HandoffError,'原生桌面'):
                files._bundle(bundle,transport='cli-app-server')
            payload['timeline'][1]['captureId']='cap-missing'
            Path(bundle['bundlePath']).write_text(json.dumps(payload),encoding='utf-8')
            with self.assertRaisesRegex(HandoffError,'无法关联'):
                files._bundle(bundle,transport='desktop-native-bridge')

    def test_credentials_in_initial_url_keep_recovery_live_only(self):
        recording=CrossTabSession('root','https://example.test/start?token=secret-value')
        snapshot=portable_session(recording.snapshot(),'http://127.0.0.1:9222')
        self.assertEqual(snapshot['events'][0]['url'],'https://example.test/start')
        self.assertFalse(snapshot['events'][0]['startUrlRestorable'])
        self.assertNotIn('secret-value',json.dumps(snapshot))

    def test_session_export_keeps_frame_chain_and_orders_controls_by_capture_time(self):
        endpoint = 'http://127.0.0.1:9222'
        url = 'https://example.test/workbook'
        scope = [{'origin':'https://office.test', 'path':'/viewer', 'selector':'iframe#wacframe', 'source':'id'}]
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            recording = CrossTabSession('selected', url)
            for label in ('View', 'Home'):
                capture_id = 'cap-' + label.lower()
                ws.save_capture({
                    'captureId':capture_id, 'page':{'url':url, 'targetId':'selected'},
                    'control':{'tagName':'button', 'frameChain':scope,
                               'jev':{'kind':'tab_select', 'trigger':'left-click'}},
                    'annotation':{'name':label, 'description':'Select the recorded workbook tab'},
                })
                recording.record_capture('selected', capture_id, jev_kind='tab_select', trigger='left-click', url=url)
            exported = export_session_bundle(ws, portable_session(recording.snapshot(), endpoint), endpoint)
            bundle = json.loads(Path(exported['bundlePath']).read_text(encoding='utf-8'))
            self.assertEqual([row['captureId'] for row in bundle['timeline'][1:]], ['cap-view', 'cap-home'])
            self.assertEqual([item['capture']['control']['frameChain'] for item in bundle['captures']], [scope, scope])
            self.assertFalse(ws.list_page_captures(url))
