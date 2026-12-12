"""Browser-only picker commands and bounded newline JSON over local stdio."""
from __future__ import annotations

import argparse
import json
import re
import sys
from urllib.parse import urlsplit

from control_forge.browser.browser_launcher import BrowserLaunchError, DEFAULT_CDP_ENDPOINT, launch_or_reuse, normalize_cdp_endpoint
from control_forge.browser.cdp_client import CDPClient, CDPError
from control_forge.picker_settings import PickerSettings, SettingsError
from control_forge.workspace import safe_url, sanitize_text


MAX_REQUEST_BYTES = 65536
MAX_RESPONSE_BYTES = 262144
MAX_TABS = 100
_BROWSER_FIELDS = {'chromeExe', 'chromeProfileDir', 'cdpEndpoint'}


class _RequestError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _error(request_id, code, message, details=None):
    result = {'id': request_id, 'ok': False, 'error': {'code': code, 'message': message}}
    if details:
        result['error']['details'] = details
    return result


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _valid_id(value):
    return (value is None or type(value) is int and abs(value) <= 9007199254740991
            or isinstance(value, str) and len(value) <= 80
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def _config(saved):
    profile = PickerSettings.choose_chrome_profile(saved.get('chromeProfileDir'))
    return {'chromeExe': saved.get('chromeExe', ''),
            'chromeProfileDir': saved.get('chromeProfileDir', ''),
            'effectiveChromeProfileDir': str(profile),
            'cdpEndpoint': normalize_cdp_endpoint(saved.get('cdpEndpoint', DEFAULT_CDP_ENDPOINT))}


def _title(value):
    text = sanitize_text(value, 600)
    return re.sub(r'https?://[^\s"\'<>]+', lambda match: safe_url(match.group()), text)


def _browser_status(value):
    """Expose launcher receipts, not native handles or future arbitrary fields."""
    result = {}
    for key in ('status', 'endpoint', 'chromePath', 'profilePath', 'visibilityStatus', 'message'):
        item = value.get(key)
        if item is None or isinstance(item, str):
            result[key] = sanitize_text(item, 4096) if item is not None else None
    if type(value.get('pid')) is int or value.get('pid') is None:
        result['pid'] = value.get('pid')
    result['visible'] = value.get('visible') is True
    result['foreground'] = result['visible'] and value.get('foreground') is True
    if isinstance(value.get('notes'), list):
        result['notes'] = [_title(note) for note in value['notes'][:10] if isinstance(note, str)]
    return result


def dispatch(request, settings):
    """Return one JSON response; never launches a model or performs page actions.

    settings is a PickerSettings instance (or an equivalent test store).
    Browser paths are selected without moving data. Starting reuses the existing
    endpoint through the same launcher used by the GUI.
    """
    request_id = None
    try:
        if not isinstance(request, dict) or set(request) - {'id', 'method', 'params'}:
            raise _RequestError('invalid-request', '请求需要 id、method 与 params 对象。')
        if not _valid_id(request.get('id')):
            raise _RequestError('invalid-request', '请求 id 需要有界字符串、整数或 null。')
        request_id = request.get('id')
        try:
            size = len(_json(request).encode('utf-8'))
        except (TypeError, ValueError, RecursionError, UnicodeError):
            raise _RequestError('invalid-request', '请求必须是有界的 JSON 对象。') from None
        if size > MAX_REQUEST_BYTES:
            raise _RequestError('request-too-large', '请求超过 64 KiB 上限。')
        method = request.get('method')
        if not isinstance(method, str):
            raise _RequestError('invalid-request', 'method 需要受支持的方法名称。')
        if method not in {'config.get', 'config.set', 'browser.start', 'browser.tabs'}:
            raise _RequestError('method-not-found', '仅支持浏览器配置、启动与页签列表。')
        params = request.get('params', {})
        if not isinstance(params, dict):
            raise _RequestError('invalid-params', 'params 必须是对象。')
        if method == 'config.set':
            if not params or set(params) - _BROWSER_FIELDS:
                raise _RequestError('invalid-params', '仅可修改 chromeExe、chromeProfileDir 与 cdpEndpoint。')
            if any(not isinstance(value, str) or len(value) > 4096
                   or any(ord(c) < 32 for c in value) for value in params.values()):
                raise _RequestError('invalid-params', '浏览器配置需要不含控制字符的路径或本机端点。')
            saved = settings.patch_browser(params)
        else:
            if params:
                raise _RequestError('invalid-params', '此方法不接受额外参数。')
            saved = settings.load()
        config = _config(saved)
        if method in {'config.get', 'config.set'}:
            result = config
        elif method == 'browser.start':
            result = _browser_status(launch_or_reuse(config['cdpEndpoint'],
                config['effectiveChromeProfileDir'], config['chromeExe'] or None))
        else:
            client = CDPClient(config['cdpEndpoint'])
            try:
                pages = client.list_pages()
            finally:
                client.close()
            if not isinstance(pages, list):
                raise _RequestError('invalid-cdp-response', 'CDP 没有返回有效的页签列表。')
            tabs = []
            eligible = 0
            for page in pages[:4096]:
                if not isinstance(page, dict) or not isinstance(page.get('id'), str):
                    continue
                url = safe_url(page.get('url', ''))
                identity = urlsplit(url)
                if (identity.scheme not in {'http', 'https', 'file'}
                        or identity.scheme in {'http', 'https'} and not identity.hostname
                        or identity.username is not None or identity.password is not None):
                    continue
                eligible += 1
                if len(tabs) < MAX_TABS:
                    tabs.append({'id': sanitize_text(page['id'], 256),
                                 'title': _title(page.get('title', '')), 'url': url})
            result = {'endpoint': config['cdpEndpoint'], 'tabs': tabs,
                      'truncated': eligible > MAX_TABS or len(pages) > 4096}
        response = {'id': request_id, 'ok': True, 'result': result}
        if len(_json(response).encode('utf-8')) > MAX_RESPONSE_BYTES:
            return _error(request_id, 'response-too-large', '结果超过输出上限；请减少打开的页签。')
        return response
    except _RequestError as error:
        return _error(request_id, error.code, str(error))
    except SettingsError as error:
        return _error(request_id, 'settings-error', _title(error))
    except BrowserLaunchError as error:
        status = error.details.get('status')
        code = {'occupied': 'endpoint-occupied', 'started_unconfirmed': 'browser-start-unconfirmed'}.get(status, 'browser-launch-failed')
        return _error(request_id, code, _title(error),
                      _browser_status(error.details) if error.details else None)
    except CDPError:
        return _error(request_id, 'cdp-unavailable', '无法读取指定本机 CDP 端点；未启动、重启或切换浏览器。')
    except Exception:
        # Native/transport errors may contain private URLs or raw protocol data.
        return _error(request_id, 'internal-error', '本机浏览器命令未完成；未自动重试。')


def _parse_json(line):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result

    def no_constant(value):
        raise ValueError('non-finite JSON number')

    return json.loads(line, object_pairs_hook=unique, parse_constant=no_constant)


def parse_request(data):
    """Parse one bounded UTF-8 request for stdio and frozen file adapters."""
    try:
        if not isinstance(data, (str, bytes)):
            raise ValueError('request must be UTF-8 JSON')
        if len(data if isinstance(data, bytes) else data.encode('utf-8')) > MAX_REQUEST_BYTES:
            raise _RequestError('request-too-large', '请求超过 64 KiB 上限。')
        text = data.decode('utf-8-sig') if isinstance(data, bytes) else data.removeprefix('\ufeff')
        return _parse_json(text)
    except _RequestError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise _RequestError('invalid-json', '每次需要一个有效 UTF-8 JSON 请求。') from None


def _write(response):
    text = _json(response) + '\n'
    stream = getattr(sys.stdout, 'buffer', None)
    if stream is not None:
        stream.write(text.encode('utf-8'))
        stream.flush()
        return
    sys.stdout.write(text)
    sys.stdout.flush()


def _serve(settings):
    stream = getattr(sys.stdin, 'buffer', sys.stdin)
    while True:
        line = stream.readline(MAX_REQUEST_BYTES + 1)
        if not line:
            return 0
        newline = b'\n' if isinstance(line, bytes) else '\n'
        if len(line) > MAX_REQUEST_BYTES:
            while not line.endswith(newline):
                line = stream.readline(MAX_REQUEST_BYTES + 1)
                if not line:
                    break
            _write(_error(None, 'request-too-large', '请求超过 64 KiB 上限。'))
            continue
        try:
            request = parse_request(line)
        except _RequestError as error:
            _write(_error(None, error.code, str(error)))
            continue
        _write(dispatch(request, settings))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _RequestError('invalid-command', '命令或参数无效；使用 --help 查看支持的命令。')


def main(argv=None):
    parser = _Parser(description='采集器浏览器配置、启动和页签列表；serve 使用本机标准输入输出。')
    parser.add_argument('--settings', metavar='PATH', help='使用独立设置文件，须放在子命令之前')
    commands = parser.add_subparsers(dest='command', required=True)
    config = commands.add_parser('config').add_subparsers(dest='config_command', required=True)
    config.add_parser('show')
    set_config = config.add_parser('set')
    set_config.add_argument('--chrome', dest='chromeExe')
    set_config.add_argument('--profile', dest='chromeProfileDir', help='专用资料目录的绝对路径；传空字符串恢复自动位置')
    set_config.add_argument('--endpoint', dest='cdpEndpoint')
    browser = commands.add_parser('browser').add_subparsers(dest='browser_command', required=True)
    browser.add_parser('start')
    browser.add_parser('tabs')
    commands.add_parser('serve')
    try:
        args = parser.parse_args(argv)
        settings = PickerSettings(args.settings)
        if args.command == 'serve':
            return _serve(settings)
        if args.command == 'config':
            method = 'config.get' if args.config_command == 'show' else 'config.set'
            params = {key: getattr(args, key) for key in _BROWSER_FIELDS if getattr(args, key, None) is not None}
        else:
            method = 'browser.' + args.browser_command
            params = {}
        response = dispatch({'id': None, 'method': method, 'params': params}, settings)
        _write(response)
        return 0 if response['ok'] else 1
    except _RequestError as error:
        _write(_error(None, error.code, str(error)))
        return 2
    except (OSError, ValueError):
        _write(_error(None, 'settings-error', '无法使用指定本机配置路径。'))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
