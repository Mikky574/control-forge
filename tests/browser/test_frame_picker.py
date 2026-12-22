import unittest
from unittest.mock import Mock

from control_forge.browser.frame_picker import FRAME_BINDING, WORLD, FramePicker


class FramePickerTests(unittest.TestCase):
    def setUp(self):
        def respond(method, params=None, *, timeout, session_id=None):
            if method == 'Page.getFrameTree':
                frame = {
                    None: {'id':'top', 'url':'https://host.test/share'},
                    'outer-session': {'id':'outer', 'parentId':'top', 'url':'https://office.test/view?wopi=private'},
                    'inner-session': {'id':'inner', 'parentId':'outer', 'url':'https://sheet.test/calc?token=fixture-secret'},
                }[session_id]
                return {'frameTree':{'frame':frame}}
            if method == 'Page.addScriptToEvaluateOnNewDocument':
                self.assertEqual(params['worldName'], WORLD)
                return {'identifier':session_id or 'root-script'}
            if method == 'DOM.getFrameOwner':
                return {'backendNodeId':{'outer':1, 'inner':2}[params['frameId']]}
            if method == 'DOM.resolveNode':
                return {'object':{'objectId':str(params['backendNodeId'])}}
            if method == 'Runtime.callFunctionOn':
                return {'result':{'value':{'selector':'iframe#f' + params['objectId'], 'source':'id'}}}
            return {}

        self.client = Mock()
        self.client.call.side_effect = respond
        self.frames = FramePicker(self.client)
        self.frames.start('top', 'https://host.test', '// picker script', {})

    def send(self, method, params, owner=None):
        return self.frames.forward({'method':method, 'params':params, 'sessionId':owner})

    def attach(self, frame, owner=None):
        return self.send('Target.attachedToTarget', {
            'targetInfo':{'type':'iframe', 'targetId':frame},
            'sessionId':frame + '-session',
        }, owner)

    def test_resolves_nested_frames_in_their_own_parent_sessions(self):
        self.attach('outer')
        self.attach('inner', 'outer-session')
        binding = {'name':FRAME_BINDING, 'executionContextId':7, 'payload':'{"frameId":"forged"}'}
        self.send('Runtime.executionContextCreated', {
            'context':{'id':7, 'name':'', 'auxData':{'frameId':'inner'}},
        }, 'inner-session')
        self.assertIsNone(self.send('Runtime.bindingCalled', binding, 'inner-session'))
        self.send('Runtime.executionContextCreated', {
            'context':{'id':7, 'name':WORLD, 'auxData':{'frameId':'inner'}},
        }, 'inner-session')
        self.assertIsNone(self.send('Runtime.bindingCalled', binding, 'outer-session'))
        event = self.send('Runtime.bindingCalled', binding, 'inner-session')
        self.assertEqual(event['params']['name'], '__cdpControlPickerSave')
        context = event['_pickerFrame']
        self.assertEqual(context.root_url, 'https://host.test/share')
        self.assertEqual(self.frames.describe(context), [
            {'origin':'https://office.test', 'path':'/view', 'selector':'iframe#f1', 'source':'id'},
            {'origin':'https://sheet.test', 'path':'/calc', 'selector':'iframe#f2', 'source':'id'},
        ])
        self.client.call.assert_any_call('DOM.getFrameOwner', {'frameId':'inner'}, timeout=2.5,
                                         session_id='outer-session')
        self.client.call.assert_any_call('DOM.getFrameOwner', {'frameId':'outer'}, timeout=2.5)
        self.send('Target.detachedFromTarget', {'sessionId':'inner-session'}, 'outer-session')
        self.assertIsNone(self.send('Runtime.bindingCalled', binding, 'inner-session'))

    def test_stopping_cleans_up_same_process_frames_without_disabling_root_events(self):
        self.send('Page.frameAttached', {'frameId':'same', 'parentFrameId':'top'})
        self.send('Page.frameNavigated', {'frame':{'id':'same', 'parentId':'top', 'url':'https://host.test/inside'}})
        self.send('Runtime.executionContextCreated', {
            'context':{'id':11, 'name':WORLD, 'auxData':{'frameId':'same'}},
        })
        binding = {'name':FRAME_BINDING, 'executionContextId':11}
        self.assertEqual(self.send('Runtime.bindingCalled', binding)['_pickerFrame'].frame_id, 'same')
        self.frames.stop('disable()')
        self.client.call.assert_any_call('Runtime.evaluate', {'expression':'disable()', 'contextId':11}, timeout=2.5)
        self.assertIsNone(self.send('Runtime.bindingCalled', binding))
        self.assertEqual(self.send('Page.frameNavigated', {'frame':{'id':'top'}})['method'], 'Page.frameNavigated')
