"""Browser control commands against isolated settings and fake CDP/launcher."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge import picker_cli as cli
from control_forge.browser.browser_launcher import BrowserLaunchError
from control_forge.browser.cdp_client import CDPDisconnectedError
from control_forge.picker_settings import PickerSettings


class PickerCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='picker-cli-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.settings = PickerSettings(self.base / 'settings.json')
        self.saved = self.settings.save({'schemaVersion': 1, 'workspaceDir': str(self.base / 'learning'),
            'chromeExe': '', 'desktopBridgeFile': str(self.base / 'discovery.json'), 'zcodeCli': 'fixture-cli',
            'modelSelection': {'providerId': 'fixture-provider', 'modelId': 'fixture-model'}})

    def dispatch(self, method='config.get', params=None, **extra):
        return cli.dispatch({'id': 'fixture', 'method': method, 'params': {} if params is None else params,
                             **extra}, self.settings)

    def main(self, args, stdin=None):
        output = io.StringIO()
        with patch.object(sys, 'stdout', output), patch.object(sys, 'stdin', stdin or io.StringIO()):
            code = cli.main(['--settings', str(self.settings.path), *args])
        return code, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_get_reports_only_browser_fields_and_never_creates_or_migrates_profile(self):
        picked = self.base / 'portable-install'
        with (patch.object(sys, 'frozen', True, create=True),
              patch.object(sys, 'executable', str(picked / 'Picker.exe'))):
            result = self.dispatch()['result']
        self.assertEqual(set(result), {'chromeExe', 'chromeProfileDir', 'effectiveChromeProfileDir', 'cdpEndpoint'})
        self.assertEqual(result['chromeProfileDir'], '')
        self.assertEqual(result['effectiveChromeProfileDir'], str(picked / 'CDP-Chrome-Profile'))
        self.assertEqual(result['cdpEndpoint'], 'http://127.0.0.1:9222')
        self.assertNotIn('fixture-provider', json.dumps(result))
        self.assertNotIn('discovery.json', json.dumps(result))
        self.assertFalse(picked.exists())
        self.assertFalse((self.base / 'learning').exists())

    def test_cli_empty_profile_resets_override_and_tracks_executable_location(self):
        fixed = self.base / 'old-fixed-profile'
        self.settings.patch_browser({'chromeProfileDir': str(fixed)})
        first_install = self.base / 'original-install'
        with (patch.object(sys, 'frozen', True, create=True),
              patch.object(sys, 'executable', str(first_install / 'Picker.exe'))):
            self.assertEqual(self.dispatch()['result']['effectiveChromeProfileDir'], str(fixed))
            code, rows = self.main(['config', 'set', '--profile', ''])
            self.assertEqual(code, 0)
            self.assertEqual(rows[0]['result']['chromeProfileDir'], '')
            self.assertEqual(rows[0]['result']['effectiveChromeProfileDir'], str(first_install / 'CDP-Chrome-Profile'))
        moved = self.base / 'moved-install'
        with (patch.object(sys, 'frozen', True, create=True),
              patch.object(sys, 'executable', str(moved / 'Picker.exe'))):
            self.assertEqual(self.dispatch()['result']['effectiveChromeProfileDir'], str(moved / 'CDP-Chrome-Profile'))
        self.assertEqual(self.settings.load()['chromeProfileDir'], '')
        self.assertFalse(first_install.exists())
        self.assertFalse(moved.exists())

    def test_set_preserves_unrelated_settings_and_rejects_corrupt_file_without_overwrite(self):
        profile = self.base / 'new persistent profile'
        result = self.dispatch('config.set', {'chromeProfileDir': str(profile),
                                            'cdpEndpoint': 'http://localhost:9224/'})
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['result']['cdpEndpoint'], 'http://127.0.0.1:9224')
        saved = self.settings.load()
        for key in ('workspaceDir', 'modelSelection', 'desktopBridgeFile', 'zcodeCli'):
            self.assertEqual(saved[key], self.saved[key])
        self.assertFalse(profile.exists())
        self.settings.path.write_text('{broken-config}', encoding='utf-8')
        before = self.settings.path.read_bytes()
        result = self.dispatch('config.set', {'chromeProfileDir': str(profile)})
        self.assertEqual(result['error']['code'], 'settings-error')
        self.assertEqual(self.settings.path.read_bytes(), before)

    def test_invalid_methods_parameters_credentials_and_external_endpoints_do_not_launch(self):
        before = self.settings.path.read_bytes()
        cases = [('Runtime.evaluate', {'expression': 'PRIVATE_SCRIPT'}, 'method-not-found'),
                 ([], {}, 'invalid-request'),
                 ('config.set', {'modelSelection': {}}, 'invalid-params'),
                 ('config.set', {'authorization': 'PRIVATE_CREDENTIAL'}, 'invalid-params'),
                 ('config.set', {'cdpEndpoint': 'https://external.test:9222'}, 'settings-error'),
                 ('config.set', {'cdpEndpoint': 'http://user:PRIVATE_CREDENTIAL@127.0.0.1:9222'}, 'settings-error'),
                 ('browser.start', {'args': ['--proxy-server=other']}, 'invalid-params'),
                 ('browser.tabs', {'endpoint': 'http://external.test'}, 'invalid-params')]
        with patch.object(cli, 'launch_or_reuse') as launch, patch.object(cli, 'CDPClient') as client:
            for method, params, code in cases:
                with self.subTest(method=method, code=code):
                    response = self.dispatch(method, params)
                    self.assertFalse(response['ok'])
                    self.assertEqual(response['error']['code'], code)
                    self.assertNotIn('PRIVATE', json.dumps(response))
        launch.assert_not_called()
        client.assert_not_called()
        self.assertEqual(self.settings.path.read_bytes(), before)

    def test_start_uses_selected_profile_and_preserves_reuse_visibility_receipt(self):
        profile = self.base / 'fixed profile'
        self.settings.patch_browser({'chromeExe': str(self.base / 'chrome.exe'),
                                    'chromeProfileDir': str(profile), 'cdpEndpoint': 'http://127.0.0.1:9224'})
        receipt = {'status': 'reused', 'endpoint': 'http://127.0.0.1:9224', 'chromePath': None,
                   'profilePath': None, 'pid': None, 'visible': True, 'foreground': False,
                   'visibilityStatus': 'visible', 'notes': ['Existing profile has not been verified'],
                   'hwnd': 12345, 'unexpected': 'PRIVATE_PROTOCOL_FIELD'}
        with patch.object(cli, 'launch_or_reuse', return_value=receipt) as launch:
            response = self.dispatch('browser.start')
        launch.assert_called_once_with('http://127.0.0.1:9224', str(profile.resolve()), str(self.base / 'chrome.exe'))
        self.assertTrue(response['ok'])
        self.assertEqual(response['result']['status'], 'reused')
        self.assertIsNone(response['result']['profilePath'])
        self.assertTrue(response['result']['visible'])
        self.assertFalse(response['result']['foreground'])
        self.assertNotIn('hwnd', response['result'])
        self.assertNotIn('PRIVATE', json.dumps(response))
        self.assertFalse(profile.exists())

    def test_start_errors_preserve_uncertain_receipt_and_never_retry(self):
        for status, code in [('occupied', 'endpoint-occupied'), ('started_unconfirmed', 'browser-start-unconfirmed')]:
            with self.subTest(status=status), patch.object(cli, 'launch_or_reuse', side_effect=BrowserLaunchError(
                    '未确认浏览器状态', {'status': status, 'endpoint': 'http://127.0.0.1:9224', 'pid': 88})) as launch:
                result = self.dispatch('browser.start')
                self.assertEqual(result['error']['code'], code)
                self.assertEqual(result['error']['details']['status'], status)
                self.assertFalse(result['error']['details']['foreground'])
                launch.assert_called_once()

    def test_tabs_strip_private_urls_filter_internal_targets_and_close_transport(self):
        client = Mock()
        client.list_pages.return_value = [
            {'id': 'web', 'url': 'https://user:PRIVATE_AUTH@example.test/work?token=PRIVATE_QUERY#PRIVATE_HASH',
             'title': 'Work https://example.test/?session=PRIVATE_TITLE', 'webSocketDebuggerUrl': 'PRIVATE_WEBSOCKET'},
            {'id': 'file', 'url': 'file:///C:/fixture/page.html?private=PRIVATE_FILE#PRIVATE_HASH', 'title': '本地示例'},
            {'id': 'internal', 'url': 'chrome://settings', 'title': 'Settings'},
            {'id': 'empty', 'url': 'about:blank'},
            {'id': 'script', 'url': 'javascript:PRIVATE_SCRIPT'},
            {'id': 'invalid', 'url': 'https:///missing-host'},
            {'id': 'file-auth', 'url': 'file://user:PRIVATE_AUTH@host/share'}]
        with patch.object(cli, 'CDPClient', return_value=client) as constructor:
            response = self.dispatch('browser.tabs')
        constructor.assert_called_once_with('http://127.0.0.1:9222')
        client.close.assert_called_once_with()
        client.connect.assert_not_called()
        client.call.assert_not_called()
        self.assertEqual([tab['id'] for tab in response['result']['tabs']], ['web', 'file'])
        self.assertEqual(response['result']['tabs'][0]['url'], 'https://example.test/work')
        self.assertEqual(response['result']['tabs'][0]['title'], 'Work https://example.test/')
        self.assertNotIn('PRIVATE', json.dumps(response))

    def test_tabs_are_bounded_and_transport_failures_do_not_expose_raw_messages(self):
        client = Mock()
        client.list_pages.return_value = [{'id': str(index), 'url': 'https://example.test/', 'title': 'Fixture'}
                                         for index in range(cli.MAX_TABS + 5)]
        with patch.object(cli, 'CDPClient', return_value=client):
            result = self.dispatch('browser.tabs')['result']
        self.assertEqual(len(result['tabs']), cli.MAX_TABS)
        self.assertTrue(result['truncated'])
        client.list_pages.side_effect = CDPDisconnectedError('PRIVATE_RAW_PROTOCOL_URL?token=PRIVATE_VALUE')
        with patch.object(cli, 'CDPClient', return_value=client):
            failed = self.dispatch('browser.tabs')
        self.assertEqual(failed['error']['code'], 'cdp-unavailable')
        self.assertNotIn('PRIVATE', json.dumps(failed))
        self.assertEqual(client.close.call_count, 2)

    def test_cli_commands_and_invalid_arguments_emit_json_with_exit_status(self):
        code, rows = self.main(['config', 'set', '--profile', str(self.base / '命令行资料'),
                                '--endpoint', 'http://localhost:9224'])
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]['result']['chromeProfileDir'], str(self.base / '命令行资料'))
        code, rows = self.main(['config', 'show'])
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]['result']['cdpEndpoint'], 'http://127.0.0.1:9224')
        code, rows = self.main(['config', 'set'])
        self.assertEqual(code, 1)
        self.assertEqual(rows[0]['error']['code'], 'invalid-params')
        code, rows = self.main(['browser', 'tabs', '--token', 'PRIVATE_ARGUMENT'])
        self.assertEqual(code, 2)
        self.assertEqual(rows[0]['error']['code'], 'invalid-command')
        self.assertNotIn('PRIVATE', json.dumps(rows))

    def test_stdio_recovers_after_invalid_large_or_duplicate_requests(self):
        requests = [b'{not-json}\n',
                    b'{"id":1,"method":"config.get","method":"browser.start"}\n',
                    b'X' * (cli.MAX_REQUEST_BYTES + 10) + b'\n',
                    b'{"id":"last","method":"config.get","params":{}}\n']
        stdin = io.TextIOWrapper(io.BytesIO(b''.join(requests)), encoding='utf-8')
        with patch.object(cli, 'launch_or_reuse') as launch:
            code, rows = self.main(['serve'], stdin)
        self.assertEqual(code, 0)
        self.assertEqual([row['error']['code'] for row in rows[:3]],
                         ['invalid-json', 'invalid-json', 'request-too-large'])
        self.assertTrue(rows[-1]['ok'])
        self.assertEqual(rows[-1]['id'], 'last')
        launch.assert_not_called()

    def test_invalid_envelopes_and_utf8_are_structured_errors(self):
        for request in (None, [], {'id': {}, 'method': 'config.get'},
                        {'id': '\ud800', 'method': 'config.get'},
                        {'method': 'config.get', 'extra': 'PRIVATE_ARGUMENT'},
                        {'method': 'config.get', 'params': ['PRIVATE_ARGUMENT']}):
            result = cli.dispatch(request, self.settings)
            self.assertFalse(result['ok'])
            self.assertNotIn('PRIVATE', json.dumps(result))
        for data in (b'\xff', b'{"id":NaN,"method":"config.get"}', b'[' * 2000):
            with self.assertRaises(ValueError):
                cli.parse_request(data)

    def test_subprocess_stdout_is_utf8_even_when_windows_locale_encoding_is_requested(self):
        import os
        environment = dict(os.environ, PYTHONIOENCODING='ascii')
        entrypoint = Path(__file__).resolve().parents[2] / 'app.py'
        command = [sys.executable, str(entrypoint), '--cli', '--settings', str(self.settings.path),
                   'config', 'set', '--profile', str(self.base / '独立资料')]
        run = subprocess.run(command, capture_output=True, timeout=10, env=environment)
        self.assertEqual(run.returncode, 0, run.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(run.stdout.decode('utf-8'))['result']['chromeProfileDir'], str(self.base / '独立资料'))
        self.assertEqual(run.stderr, b'')


if __name__ == '__main__':
    unittest.main()
