"""Local settings fixtures; never reads or writes the real user's settings."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from control_forge.picker_settings import PickerSettings, SettingsError, clean_settings, default_settings_path, recommended_workspace, recommended_chrome_profile, _settings_write_lock


class PickerSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='picker-settings-')
        self.base=Path(self.temporary.name)
        self.store=PickerSettings(self.base/'app-data'/'settings.json')

    def tearDown(self):self.temporary.cleanup()

    def settings(self):
        return {'schemaVersion':1,'workspaceDir':str(self.base/'learning'),'zcodeCli':'zcode-cli',
                'chromeExe':'C:/Program Files/Chrome/chrome.exe','desktopBridgeFile':'',
                'modelSelection':{'providerId':'configured-provider','modelId':'configured-model'}}

    def test_paths_and_model_ids_survive_reload_without_credentials_or_catalog_metadata(self):
        saved=self.settings()
        self.store.save(saved)
        self.assertEqual(PickerSettings(self.store.path).load(),saved)
        payload=json.loads(self.store.path.read_text(encoding='utf-8'))
        self.assertEqual(set(payload),{'schemaVersion','workspaceDir','zcodeCli','chromeExe','desktopBridgeFile','modelSelection'})
        self.assertEqual(set(payload['modelSelection']),{'providerId','modelId'})
        self.assertFalse((self.base/'learning').exists(),'Saving paths is not moving or creating a workspace')

    def test_workspace_precedence_preserves_explicit_saved_and_existing_legacy_data(self):
        explicit=self.base/'explicit';saved=self.base/'saved';legacy=self.base/'legacy';docs=self.base/'redirected-documents'
        legacy.mkdir()
        with patch('control_forge.picker_settings.documents_directory',return_value=docs):
            self.assertEqual(PickerSettings.choose_workspace(explicit,str(saved),legacy),explicit.resolve())
            self.assertEqual(PickerSettings.choose_workspace(None,str(saved),legacy),saved.resolve())
            self.assertEqual(PickerSettings.choose_workspace(None,None,legacy),legacy.resolve())
            self.assertEqual(PickerSettings.choose_workspace(None,None,self.base/'missing'),docs/'CDP-Picker-Learning')
            self.assertEqual(recommended_workspace(),docs/'CDP-Picker-Learning')
        self.assertEqual(list(legacy.iterdir()),[])

    def test_per_user_config_location_is_stable_across_executable_locations(self):
        with patch.dict(os.environ,{'LOCALAPPDATA':str(self.base)}):
            self.assertEqual(default_settings_path(),self.base/'CDP-Control-Picker'/'settings.json')

    def test_alternate_loopback_cdp_address_survives_reload(self):
        self.store.save({**self.settings(), 'cdpEndpoint': 'http://localhost:9223/'})
        self.assertEqual(self.store.load()['cdpEndpoint'], 'http://127.0.0.1:9223')
        with self.assertRaises(SettingsError):
            self.store.save({**self.settings(), 'cdpEndpoint': 'http://example.test:9223'})

    def test_source_profile_follows_checkout_without_creating_or_moving_data(self):
        checkout = self.base / 'other-checkout'
        expected = checkout / '.local' / 'CDP-Chrome-Profile'
        with (patch('control_forge.paths.SOURCE_ROOT', checkout),
              patch.object(sys, 'frozen', False, create=True),
              patch.object(Path, 'cwd', return_value=self.base / 'unrelated-cwd')):
            self.assertEqual(recommended_chrome_profile(), expected)
            self.assertEqual(PickerSettings.choose_chrome_profile(''), expected)
            self.assertFalse(expected.exists())
            expected.mkdir(parents=True)
            self.assertEqual(PickerSettings.choose_chrome_profile(), expected)
            self.assertEqual(list(expected.iterdir()), [])

    def test_frozen_profile_follows_moved_executable_unless_absolute_setting_is_saved(self):
        local = self.base / 'per-user'
        old_profile = local / 'CDP-Control-Picker' / 'Chrome-User-Data'
        self.store.patch_browser({'chromeProfileDir': str(old_profile)})
        with (patch.dict(os.environ, {'LOCALAPPDATA': str(local)}),
              patch.object(sys, 'frozen', True, create=True),
              patch.object(Path, 'cwd', return_value=self.base / 'unrelated-cwd')):
            for moved in ('first-install', 'new-release'):
                with patch.object(sys, 'executable', str(self.base / moved / 'Picker.exe')):
                    expected = self.base / moved / 'CDP-Chrome-Profile'
                    self.assertEqual(recommended_chrome_profile(), expected)
                    self.assertEqual(PickerSettings.choose_chrome_profile(), expected)
                    self.assertEqual(PickerSettings.choose_chrome_profile(self.store.load()['chromeProfileDir']), old_profile)
                    self.assertFalse(expected.exists())
        self.assertFalse(old_profile.exists())

    def test_profile_setting_survives_workspace_change_without_creating_browser_data(self):
        profile=self.base/'fixed-browser-data'
        self.store.save({**self.settings(),'chromeProfileDir':str(profile)})
        updated=self.store.load()
        self.assertEqual(updated['chromeProfileDir'],str(profile))
        updated['workspaceDir']=str(self.base/'another-learning-workspace')
        self.store.save(updated)
        self.assertEqual(self.store.load()['chromeProfileDir'],str(profile))
        self.assertFalse(profile.exists())

    def test_legacy_config_without_profile_stays_unchanged_when_loaded(self):
        self.store.save(self.settings());before=self.store.path.read_bytes()
        self.assertNotIn('chromeProfileDir',self.store.load())
        self.assertEqual(self.store.path.read_bytes(),before)

    def test_browser_patch_is_validated_and_keeps_other_saved_fields(self):
        original = self.store.save(self.settings())
        profile = str(self.base / 'fixed-browser-data')
        result = self.store.patch_browser({'chromeProfileDir': profile, 'cdpEndpoint': 'http://localhost:9224/'})
        self.assertEqual(result, {**original, 'chromeProfileDir': profile, 'cdpEndpoint': 'http://127.0.0.1:9224'})
        for patch_value in ({'modelSelection': None}, {'cdpEndpoint': 'http://10.0.0.1:9222'}):
            with self.assertRaises(SettingsError):
                self.store.patch_browser(patch_value)
            self.assertEqual(self.store.load(), result)
        self.store.path.write_text('{invalid', encoding='utf-8')
        with self.assertRaises(SettingsError):
            self.store.patch_browser({'cdpEndpoint': 'http://localhost:9223'})
        self.assertEqual(self.store.path.read_text(encoding='utf-8'), '{invalid')

    def test_stale_gui_preserves_cli_browser_changes_or_reports_conflict(self):
        opened = self.store.save(self.settings())
        baseline = self.store.browser_values(opened)
        visible = {**opened, 'chromeProfileDir': str(self.base / 'resolved-legacy-profile'),
                   'cdpEndpoint': 'http://127.0.0.1:9222'}
        original_browser = self.store.browser_values(visible)
        incoming = self.store.patch_browser({'cdpEndpoint': 'http://127.0.0.1:9224',
                                            'chromeProfileDir': str(self.base / 'cli-profile')})
        changed_workspace = str(self.base / 'new-workspace')
        result = self.store.save({**visible, 'workspaceDir': changed_workspace},
                                 browser_baseline=baseline, browser_original=original_browser)
        self.assertEqual(result, {**incoming, 'workspaceDir': changed_workspace})
        with self.assertRaisesRegex(SettingsError, '配置已被其他进程修改'):
            self.store.save({**visible, 'cdpEndpoint': 'http://127.0.0.1:9225'},
                            browser_baseline=baseline, browser_original=original_browser)
        self.assertEqual(self.store.load(), result)

    def test_browser_patch_waits_for_existing_writer_to_release_its_lock(self):
        original = self.store.save(self.settings())
        with _settings_write_lock(self.store.path.with_name('settings.json.lock')):
            with self.assertRaisesRegex(SettingsError, '另一进程正在保存'):
                PickerSettings(self.store.path).patch_browser({'cdpEndpoint': 'http://localhost:9224'})
            self.assertEqual(self.store.load(), original)
        result = self.store.patch_browser({'cdpEndpoint': 'http://localhost:9224'})
        self.assertEqual(result['cdpEndpoint'], 'http://127.0.0.1:9224')

    def test_invalid_or_daily_profile_paths_do_not_replace_existing_settings(self):
        self.store.save(self.settings());before=self.store.path.read_bytes()
        local=self.base/'per-user'
        daily=local/'Google'/'Chrome'/'User Data'
        with patch.dict(os.environ,{'LOCALAPPDATA':str(local)}):
            for profile in ('relative-profile',str(Path(self.base.anchor)),str(daily),str(daily/'Default'),'C:/bad\nprofile'):
                with self.subTest(profile=profile),self.assertRaises(SettingsError):
                    self.store.save({**self.settings(),'chromeProfileDir':profile})
                self.assertEqual(self.store.path.read_bytes(),before)

    def test_unknown_keys_secrets_and_invalid_models_never_replace_existing_config(self):
        self.store.save(self.settings());before=self.store.path.read_bytes()
        invalid=[{**self.settings(),'apiKey':'must-not-persist'},
                 {**self.settings(),'modelSelection':{'providerId':'p','modelId':'m','apiKey':'secret'}},
                 {**self.settings(),'modelSelection':{'providerId':'','modelId':'m'}},
                 {**self.settings(),'zcodeCli':'zcode-cli\n--api-key=secret'},
                 {**self.settings(),'workspaceDir':str(Path(self.base.anchor))}]
        for value in invalid:
            with self.subTest(value=list(value)),self.assertRaises(SettingsError):self.store.save(value)
            self.assertEqual(self.store.path.read_bytes(),before)

    def test_corrupt_or_unknown_schema_fails_without_rewriting_or_creating_directories(self):
        self.store.path.parent.mkdir()
        for value in ('{not-json}',json.dumps({'schemaVersion':99,'apiKey':'private'})):
            self.store.path.write_text(value,encoding='utf-8')
            before=self.store.path.read_bytes()
            with self.assertRaises(SettingsError):self.store.load()
            self.assertEqual(self.store.path.read_bytes(),before)
        self.assertFalse((self.base/'learning').exists())


if __name__=='__main__':unittest.main()
