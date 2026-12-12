"""Per-user picker paths and session model IDs; never stores credentials."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import uuid

from control_forge.workspace import atomic_write
from control_forge.paths import installation_dir
from control_forge.browser.browser_launcher import DEFAULT_CDP_ENDPOINT, BrowserLaunchError, normalize_cdp_endpoint


class SettingsError(ValueError):
    pass


_BROWSER_DEFAULTS = {'chromeExe': '', 'chromeProfileDir': '', 'cdpEndpoint': DEFAULT_CDP_ENDPOINT}


@contextmanager
def _settings_write_lock(path):
    """Serialize read/merge/write across the GUI and local CLI processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if not handle.tell():
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise SettingsError('另一进程正在保存采集器配置，请重试。') from error
        # Closing the descriptor releases the lock, including on process exit.
        yield


def _local_app_data():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')


def default_settings_path():
    return _local_app_data() / 'CDP-Control-Picker' / 'settings.json'


def documents_directory():
    if os.name == 'nt':
        class GUID(ctypes.Structure):
            _fields_ = [('data1', wintypes.DWORD), ('data2', wintypes.WORD),
                        ('data3', wintypes.WORD), ('data4', ctypes.c_ubyte * 8)]
        value = GUID.from_buffer_copy(uuid.UUID('FDD39AD0-238F-46AF-ADB4-6C85480369C7').bytes_le)
        try:
            shell = ctypes.WinDLL('shell32', use_last_error=True)
            shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD,
                                                  wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
            shell.SHGetKnownFolderPath.restype = ctypes.c_long
            ole = ctypes.WinDLL('ole32')
            ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole.CoTaskMemFree.restype = None
            pointer = ctypes.c_void_p()
            if shell.SHGetKnownFolderPath(ctypes.byref(value), 0, None, ctypes.byref(pointer)) == 0:
                try:return Path(ctypes.wstring_at(pointer))
                finally:ole.CoTaskMemFree(pointer)
        except (OSError, ValueError):
            pass
    return Path.home() / 'Documents'


def recommended_workspace():
    return documents_directory() / 'CDP-Picker-Learning'


def recommended_chrome_profile():
    """Choose the portable profile alongside this source checkout or executable."""
    parent = installation_dir()
    if not getattr(sys, 'frozen', False):
        parent /= '.local'
    return parent / 'CDP-Chrome-Profile'


def validate_model(selection):
    if selection is None:return None
    if not isinstance(selection, dict) or set(selection) != {'providerId', 'modelId'}:
        raise SettingsError('模型设置仅接受 providerId 和 modelId，不保存密钥或配置正文。')
    result = {}
    for key in ('providerId', 'modelId'):
        value = selection[key]
        if not isinstance(value, str) or not value.strip() or len(value) > 500 or any(ord(c) < 32 for c in value):
            raise SettingsError('模型编号无效。')
        result[key] = value.strip()
    return result


def clean_settings(value):
    allowed = {'schemaVersion', 'workspaceDir', 'zcodeCli', 'chromeExe', 'chromeProfileDir', 'cdpEndpoint', 'desktopBridgeFile', 'modelSelection', 'blockSensitiveCapture'}
    if not isinstance(value, dict) or set(value) - allowed or type(value.get('schemaVersion')) is not int or value['schemaVersion'] != 1:
        raise SettingsError('本机配置格式无效；不会覆盖未知配置，请在设置中另行确认。')
    result = {'schemaVersion': 1}
    for key in ('workspaceDir', 'zcodeCli', 'chromeExe', 'desktopBridgeFile', 'chromeProfileDir'):
        if key == 'chromeProfileDir' and key not in value:
            continue  # Preserve old configuration shape until an explicit save.
        text = value.get(key, '')
        if not isinstance(text, str) or len(text) > 4096 or any(ord(c) < 32 for c in text):
            raise SettingsError('本机路径设置无效：' + key)
        result[key] = text.strip()
    if result['workspaceDir']:
        directory = Path(result['workspaceDir']).expanduser()
        if not directory.is_absolute() or directory.parent == directory:
            raise SettingsError('学习工作区必须是明确的绝对目录，不能使用磁盘根。')
    if result['desktopBridgeFile'] and not Path(result['desktopBridgeFile']).expanduser().is_absolute():
        raise SettingsError('桌面连接文件需要绝对路径，避免迁移后选错实例。')
    if result.get('chromeProfileDir'):
        profile = Path(result['chromeProfileDir']).expanduser()
        if not profile.is_absolute() or profile.parent == profile:
            raise SettingsError('Chrome 资料目录必须是专用目录的绝对路径，不能使用磁盘根。')
        default_data = (_local_app_data() / 'Google' / 'Chrome' / 'User Data').resolve()
        if profile.resolve().is_relative_to(default_data):
            raise SettingsError('请使用专用 Chrome 资料目录，不要选择日常 Chrome 的 User Data 或其中的 profile。')
    if 'cdpEndpoint' in value:
        try:
            result['cdpEndpoint'] = normalize_cdp_endpoint(value['cdpEndpoint'])
        except BrowserLaunchError as error:
            raise SettingsError(str(error)) from None
    result['modelSelection'] = validate_model(value.get('modelSelection'))
    if 'blockSensitiveCapture' in value:
        if not isinstance(value['blockSensitiveCapture'], bool):
            raise SettingsError('安全设定格式无效。')
        result['blockSensitiveCapture'] = value['blockSensitiveCapture']
    return result


class PickerSettings:
    def __init__(self, path=None):
        self.path = Path(path if path is not None else default_settings_path()).expanduser().resolve()
        self._lock_path = self.path.with_name(self.path.name + '.lock')

    def load(self):
        if not self.path.exists():return {'schemaVersion': 1, 'workspaceDir': '', 'zcodeCli': '', 'chromeExe': '', 'desktopBridgeFile': '', 'modelSelection': None}
        try:
            if self.path.stat().st_size > 32768:raise SettingsError('本机配置过大，拒绝读取。')
            return clean_settings(json.loads(self.path.read_text(encoding='utf-8-sig')))
        except (OSError, ValueError) as error:
            if isinstance(error, SettingsError):raise
            raise SettingsError('无法读取本机配置；原文件未改动。') from error

    @staticmethod
    def browser_values(value):
        return {key: value.get(key, default) for key, default in _BROWSER_DEFAULTS.items()}

    def _write(self, settings):
        atomic_write(self.path, json.dumps(settings, ensure_ascii=False, indent=2) + '\n')
        return settings

    def save(self, value, *, browser_baseline=None, browser_original=None):
        settings = clean_settings(value)
        with _settings_write_lock(self._lock_path):
            if browser_baseline is not None:
                disk = self.load()
                latest = self.browser_values(disk)
                if latest != browser_baseline:
                    desired = self.browser_values(settings)
                    if desired != browser_original and desired != latest:
                        raise SettingsError('浏览器配置已被其他进程修改；请重新打开设置后再保存。')
                    for key in _BROWSER_DEFAULTS:
                        if key in disk:
                            settings[key] = disk[key]
                        else:
                            settings.pop(key, None)
            return self._write(settings)

    def patch_browser(self, changes):
        """Update only browser fields; malformed existing settings are preserved."""
        if not isinstance(changes, dict) or not changes or not changes.keys() <= _BROWSER_DEFAULTS.keys():
            raise SettingsError('只可修改 chromeExe、chromeProfileDir 和 cdpEndpoint。')
        with _settings_write_lock(self._lock_path):
            updated = clean_settings({**self.load(), **changes})
            return self._write(updated)

    @staticmethod
    def choose_workspace(explicit=None, saved=None, legacy=None):
        if explicit is not None and str(explicit).strip():return Path(explicit).expanduser().resolve()
        if saved:return Path(saved).expanduser().resolve()
        if legacy is not None and Path(legacy).is_dir():return Path(legacy).resolve()
        return recommended_workspace().resolve()

    @staticmethod
    def choose_chrome_profile(saved=None):
        if saved and str(saved).strip():return Path(saved).expanduser().resolve()
        return recommended_chrome_profile().resolve()
