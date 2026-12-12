"""Publish explicitly listed, inert service artifacts to a fixed local library.

This module uses only the standard library. Publishing never installs packages,
imports candidate code, starts a process, or makes a network request.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit


_FIELDS = {'schemaVersion', 'id', 'version', 'runtime', 'entrypoint', 'skill',
           'requirements', 'baseUrl', 'healthPath', 'files'}
_PATH_FIELDS = ('directory', 'manifest', 'entrypoint', 'skill', 'requirements')
_EXTENSIONS = {'.py', '.js', '.mjs', '.cjs', '.md', '.txt', '.json'}
_MAX_MANIFEST = 65536
_MAX_PUBLISHED = 256 * 1024
_MAX_FILE = 2 * 1024 * 1024
_MAX_TOTAL = 16 * 1024 * 1024
_MAX_FILES = 128
_MAX_REGISTRY = 2 * 1024 * 1024
_BLOCKED_DIRS = {'.git', '.local', '.ssh', '.aws', '.venv', 'venv', 'node_modules',
                 '__pycache__', 'captures', 'page-bundles', 'evidence', 'profiles',
                 'profile', 'logs', '.logs', '.handoffs', '.executions', 'sessions',
                 'chrome-user-data', 'cdp-chrome-profile', 'chrome-profile', 'user data'}
_BLOCKED_FILES = {'local state', 'login data', 'web data', 'history', 'cookies',
                  'credentials.json', 'credential.json', 'cookies.json', 'cookie.json',
                  'cookies.txt', 'cookie.txt', 'tokens.json', 'token.json', 'secrets.json',
                  'secret.json', 'passwords.txt', 'passwords.json'}
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)),
             *(f'lpt{i}' for i in range(1, 10))}


class ServiceLibraryError(ValueError):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def _fail(code, message):
    raise ServiceLibraryError(code, message)


def default_library_root():
    return Path.home() / 'Documents' / 'CDP-Service-Library'


def _no_links(path):
    for item in reversed([path, *path.parents]):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
            _fail('unsafe-path', '路径包含符号链接或重解析点，未读取或发布。')


def _root(value):
    path = default_library_root() if value is None else Path(value).expanduser()
    if not path.is_absolute() or str(path).startswith(('\\\\', '//')):
        _fail('invalid-root', '服务仓库需要本机绝对目录。')
    # Do not resolve first: that would erase evidence of a symbolic link.
    path = Path(os.path.abspath(path))
    _no_links(path)
    if path.exists() and not path.is_dir():
        _fail('invalid-root', '服务仓库位置不是目录。')
    return path


def _identifier(value, *, version=False):
    pattern = r'[a-z0-9][a-z0-9._+-]{0,63}\Z' if version else r'[a-z0-9][a-z0-9._-]{0,63}\Z'
    if (not isinstance(value, str) or not re.fullmatch(pattern, value)
            or value.endswith('.') or value.split('.')[0] in _RESERVED):
        _fail('invalid-manifest', '服务编号和版本需要安全的小写字母、数字及短标点。')
    return value


def _relative(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or re.search(r'[\x00-\x1f\x7f\\:<>"|?*]', value)
            or PureWindowsPath(value).drive or PurePosixPath(value).is_absolute()):
        _fail('unsafe-path', '文件清单只接受明确的相对文件路径。')
    parts = value.split('/')
    for part in parts:
        if (not part or part in {'.', '..'} or part.endswith(('.', ' '))
                or part.split('.')[0].lower() in _RESERVED):
            _fail('unsafe-path', '文件路径含不安全或跨平台不一致的片段。')
        low = part.lower()
        if (low in _BLOCKED_DIRS or low in _BLOCKED_FILES or low == '.env' or low.startswith('.env.')
                or re.search(r'(?:^|[-_.])(?:evidence|credentials|cookies|profiles?)(?:$|[-_.])', low)):
            _fail('sensitive-path', '清单包含浏览器资料、凭据或测试证据路径。')
    if parts[-1].lower() == 'service.json':
        _fail('invalid-manifest', 'service.json 由发布器生成，不应列入 files。')
    if PurePosixPath(value).suffix.lower() not in _EXTENSIONS:
        _fail('unsupported-file', '清单只支持 Python/Node 脚本及 UTF-8 Markdown、文本、JSON 配套文件。')
    return value


def _read_file(path, limit):
    _no_links(path)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            _fail('unsafe-path', '清单中的每一项都必须是普通文件，不能使用目录。')
        if before.st_size > limit:
            _fail('file-too-large', '服务文件超过大小限制。')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                _fail('unsafe-path', '读取期间文件身份发生变化。')
            data = handle.read(limit + 1)
        _no_links(path)
    except ServiceLibraryError:
        raise
    except OSError:
        _fail('unreadable-file', '无法读取清单或列出的普通文件。')
    if len(data) > limit:
        _fail('file-too-large', '服务文件超过大小限制。')
    return data


def _json_object(data, *, code):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate')
            result[key] = value
        return result
    try:
        value = json.loads(data.decode('utf-8-sig'), object_pairs_hook=pairs,
                           parse_constant=lambda value: (_ for _ in ()).throw(ValueError('constant')))
    except (ValueError, UnicodeError, RecursionError):
        _fail(code, '清单或登记文件不是有效的唯一键 JSON 对象。')
    if not isinstance(value, dict):
        _fail(code, '清单或登记文件需要 JSON 对象。')
    return value


def _manifest(raw):
    if (set(raw) - (_FIELDS | {'integrity'}) or not _FIELDS.issubset(raw)
            or type(raw.get('schemaVersion')) is not int or raw['schemaVersion'] != 1):
        _fail('invalid-manifest', '候选清单需要完整的 schemaVersion 1 服务字段。')
    result = {key: raw[key] for key in _FIELDS}
    for key in ('id', 'version'):
        result[key] = _identifier(result[key], version=key == 'version')
    runtime = result['runtime']
    if not isinstance(runtime, str) or runtime not in {'python', 'node'}:
        _fail('invalid-manifest', 'runtime 仅支持 python 或 node。')
    for key in ('entrypoint', 'skill', 'requirements'):
        result[key] = _relative(result[key])
    if PurePosixPath(result['entrypoint']).suffix not in ({'.py'} if runtime == 'python' else {'.js', '.mjs', '.cjs'}):
        _fail('invalid-manifest', '入口文件类型与声明的 runtime 不一致。')
    if PurePosixPath(result['skill']).name != 'SKILL.md':
        _fail('invalid-manifest', 'skill 必须明确指向 SKILL.md。')
    if PurePosixPath(result['requirements']).name != ('requirements.txt' if runtime == 'python' else 'package.json'):
        _fail('invalid-manifest', '依赖清单需要 requirements.txt 或对应 Node 的 package.json。')
    files = result['files']
    if not isinstance(files, list) or not 1 <= len(files) <= _MAX_FILES:
        _fail('invalid-manifest', 'files 需要列出 1 至 128 个明确文件。')
    files = [_relative(value) for value in files]
    if len(set(value.casefold() for value in files)) != len(files):
        _fail('invalid-manifest', 'files 含重复或大小写冲突路径。')
    if not all(result[key] in files for key in ('entrypoint', 'skill', 'requirements')):
        _fail('invalid-manifest', 'files 必须包含入口、Skill 和依赖清单。')
    result['files'] = sorted(files)
    try:
        url = urlsplit(result['baseUrl'])
        loopback = url.hostname == 'localhost' or ipaddress.ip_address(url.hostname).is_loopback
        valid = (url.scheme in {'http', 'https'} and loopback and url.port is not None and url.port > 0
                 and url.username is None and url.password is None and url.path in {'', '/'} and not url.query and not url.fragment)
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        _fail('invalid-manifest', 'baseUrl 必须是带端口且不含凭据的本机 HTTP(S) 地址。')
    if not isinstance(result['healthPath'], str) or not re.fullmatch(r'/[a-zA-Z0-9/_-]*', result['healthPath']):
        _fail('invalid-manifest', 'healthPath 必须是无参数的绝对 URL 路径。')
    return result


def _canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def _entry(root, manifest):
    directory = root / 'services' / manifest['id'] / manifest['version']
    return {'id': manifest['id'], 'version': manifest['version'], 'runtime': manifest['runtime'],
            'directory': str(directory), 'manifest': str(directory / 'service.json'),
            **{key: str(directory / manifest[key]) for key in ('entrypoint', 'skill', 'requirements')},
            'baseUrl': manifest['baseUrl'], 'healthPath': manifest['healthPath'],
            'contentSha256': manifest['integrity']['contentSha256']}


def _registry(root):
    path = root / 'registry.json'
    if not path.exists():
        _no_links(path)
        return {'schemaVersion': 1, 'services': []}
    raw = _json_object(_read_file(path, _MAX_REGISTRY), code='invalid-registry')
    if set(raw) != {'schemaVersion', 'services'} or type(raw['schemaVersion']) is not int or raw['schemaVersion'] != 1 or not isinstance(raw['services'], list) or len(raw['services']) > 512:
        _fail('invalid-registry', '既有服务登记格式无效，未覆盖。')
    identities = set()
    for item in raw['services']:
        if not isinstance(item, dict):
            _fail('invalid-registry', '既有服务登记项无效，未覆盖。')
        try:
            expected = _entry(root, {**_manifest({
                'schemaVersion': 1, **{key: item[key] for key in ('id', 'version', 'runtime', 'baseUrl', 'healthPath')},
                **{key: Path(item[key]).relative_to(Path(item['directory'])).as_posix() for key in ('entrypoint', 'skill', 'requirements')},
                'files': [Path(item[key]).relative_to(Path(item['directory'])).as_posix() for key in ('entrypoint', 'skill', 'requirements')],
            }), 'integrity': {'contentSha256': item['contentSha256']}})
        except (KeyError, TypeError, ValueError):
            _fail('invalid-registry', '既有服务登记路径或身份无效，未覆盖。')
        if item != expected or not isinstance(item['contentSha256'], str) or not _DIGEST.fullmatch(item['contentSha256']):
            _fail('invalid-registry', '既有服务登记路径或摘要无效，未覆盖。')
        for key in _PATH_FIELDS:
            _no_links(Path(item[key]))
        identity = item['id'], item['version']
        if identity in identities:
            _fail('invalid-registry', '既有服务登记包含重复版本，未覆盖。')
        identities.add(identity)
    return raw


@contextmanager
def _library_lock(root):
    path = root / '.registry.lock'
    _no_links(path)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'r+b') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            _fail('unsafe-path', '服务仓库锁不是普通文件。')
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b'\0'); handle.flush()
        deadline = time.monotonic() + 3
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() >= deadline:
                    _fail('library-busy', '服务仓库正在发布，请稍后重试。')
                time.sleep(0.02)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_new(path, data):
    with path.open('xb') as handle:
        handle.write(data); handle.flush(); os.fsync(handle.fileno())


def _atomic_registry(root, registry):
    descriptor, temporary = tempfile.mkstemp(prefix='.registry-', suffix='.tmp', dir=root)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(_canonical(registry)); handle.flush(); os.fsync(handle.fileno())
        for attempt, delay in enumerate((0, 0.005, 0.01, 0.02, 0.04, 0.08)):
            if delay:
                time.sleep(delay)
            try:
                _no_links(root / 'registry.json')
                os.replace(temporary, root / 'registry.json')
                break
            except PermissionError:
                if attempt == 5:
                    raise
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _remove_staging(path, root):
    # Only this call's random staging directory can be recursively removed.
    if path.name.startswith('.staging-') and path.is_absolute() and path.resolve().is_relative_to((root / 'services').resolve()):
        _no_links(path)
        shutil.rmtree(path)


def publish_service(candidate_path, *, root=None):
    try:
        source = Path(os.path.abspath(Path(candidate_path).expanduser()))
        _no_links(source)
        manifest = _manifest(_json_object(_read_file(source, _MAX_MANIFEST), code='invalid-manifest'))
        contents = {}
        total = 0
        for name in manifest['files']:
            path = source.parent / name
            if path == source:
                _fail('invalid-manifest', '候选清单由发布器生成，不能当作服务代码复制。')
            data = _read_file(path, _MAX_FILE)
            try:
                if '\0' in data.decode('utf-8-sig'):
                    raise ValueError('binary')
            except (ValueError, UnicodeError):
                _fail('unsupported-file', '服务配套文件需要 UTF-8 文本，不能包含二进制资料。')
            total += len(data)
            if total > _MAX_TOTAL:
                _fail('file-too-large', '服务文件总大小超过 16 MiB 限制。')
            contents[name] = data
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
        digest = hashlib.sha256(_canonical({'manifest': manifest, 'files': hashes})).hexdigest()
        manifest['integrity'] = {'algorithm': 'sha256', 'contentSha256': digest, 'files': hashes}
        library = _root(root)
        library.mkdir(parents=True, exist_ok=True)
        _no_links(library)
        with _library_lock(library):
            registry = _registry(library)
            entry = _entry(library, manifest)
            destination = Path(entry['directory'])
            _no_links(destination)
            reused = destination.exists()
            existing_record = next((item for item in registry['services'] if (item['id'], item['version']) == (manifest['id'], manifest['version'])), None)
            if existing_record is not None and existing_record != entry:
                _fail('version-conflict', '该服务版本已经登记了不同内容；请发布新版本。')
            if existing_record is None and len(registry['services']) >= 512:
                _fail('registry-full', '服务登记已达到 512 项上限。')
            if reused:
                if not destination.is_dir():
                    _fail('version-conflict', '该服务版本的位置已被其他内容占用。')
                try:
                    old = _json_object(_read_file(destination / 'service.json', _MAX_PUBLISHED), code='version-conflict')
                    same = old == manifest and all(hashlib.sha256(_read_file(destination / name, _MAX_FILE)).hexdigest() == hashes[name] for name in contents)
                except ServiceLibraryError:
                    _fail('version-conflict', '既有服务版本不完整或已修改，未覆盖。')
                if not same:
                    _fail('version-conflict', '该服务版本已存在不同内容；请发布新版本。')
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                _no_links(destination.parent)
                staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=destination.parent))
                try:
                    for name, data in contents.items():
                        target = staging / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        _write_new(target, data)
                    _write_new(staging / 'service.json', _canonical(manifest))
                    _no_links(destination)
                    if destination.exists():
                        _fail('version-conflict', '该服务版本的位置已被其他内容占用。')
                    os.rename(staging, destination)
                finally:
                    if staging.exists():
                        _remove_staging(staging, library)
            if existing_record is None:
                registry['services'].append(entry)
                registry['services'].sort(key=lambda item: (item['id'], item['version']))
                try:
                    _atomic_registry(library, registry)
                except OSError:
                    if not reused:
                        # Roll back only this call's newly installed directory,
                        # after verifying both absolute paths remain in its own
                        # service namespace. Existing versions are never moved.
                        _no_links(destination)
                        if (destination.is_absolute() and destination.resolve().is_relative_to((library / 'services').resolve())
                                and not staging.exists()):
                            os.rename(destination, staging)
                            _remove_staging(staging, library)
                    raise
        return {'ok': True, 'root': str(library), 'registry': str(library / 'registry.json'), 'service': entry, 'reused': reused}
    except ServiceLibraryError:
        raise
    except (OSError, TypeError, ValueError, UnicodeError):
        _fail('library-io-error', '服务仓库读取或原子写入失败；未覆盖既有服务版本。')


def list_services(*, root=None):
    try:
        library = _root(root)
        registry = _registry(library)
        return {'ok': True, 'root': str(library), 'registry': str(library / 'registry.json'), 'services': registry['services']}
    except ServiceLibraryError:
        raise
    except (OSError, TypeError, ValueError):
        _fail('library-io-error', '无法读取服务仓库登记，未修改文件。')


def _output_path(value, library):
    path = Path(value).expanduser()
    if not path.is_absolute():
        _fail('invalid-output', '--output 需要绝对 JSON 文件路径。')
    path = Path(os.path.abspath(path))
    _no_links(path)
    if (library is not None and path.is_relative_to(library)) or path.suffix.lower() != '.json':
        _fail('invalid-output', '--output 必须位于服务仓库之外，且使用 .json 文件。')
    if path.exists():
        _fail('output-exists', '--output 文件已存在，未覆盖，也未执行发布。')
    if not path.parent.is_dir():
        _fail('invalid-output', '--output 的父目录必须已经存在。')
    return path


def _write_output(path, result):
    descriptor, temporary = tempfile.mkstemp(prefix='.service-result-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(_canonical(result)); handle.flush(); os.fsync(handle.fileno())
        _no_links(path)
        # Creating an exclusive hard link atomically installs the complete file
        # without replacing an existing path on either Windows or POSIX.
        os.link(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description='发布或列出固定位置的本机服务；不会运行服务。')
    commands = parser.add_subparsers(dest='command', required=True)
    publish = commands.add_parser('publish')
    publish.add_argument('--candidate', required=True)
    publish.add_argument('--root')
    publish.add_argument('--output')
    listing = commands.add_parser('list')
    listing.add_argument('--root')
    listing.add_argument('--output')
    args = parser.parse_args(argv)
    output_path = None
    try:
        if args.output:
            requested = _output_path(args.output, None)
            try:
                selected_root = _root(args.root)
            except ServiceLibraryError:
                output_path = requested  # Report even invalid-root failures without a console.
                raise
            output_path = _output_path(args.output, selected_root)
        result = publish_service(args.candidate, root=args.root) if args.command == 'publish' else list_services(root=args.root)
        status = 0
    except ServiceLibraryError as error:
        result = {'ok': False, 'error': {'code': error.code, 'message': error.message}}
        status = 2
    except OSError:
        result = {'ok': False, 'error': {'code': 'invalid-output', 'message': '无法核对结果文件位置，未执行发布。'}}
        status = 2
    if output_path is not None:
        try:
            _write_output(output_path, result)
        except (OSError, ServiceLibraryError):
            result = {'ok': False, 'error': {'code': 'output-write-failed', 'message': '结果文件未能独占写入；请用 list 核对操作状态。'},
                      'operationResult': result}
            status = 2
    output = json.dumps(result, ensure_ascii=False) + '\n'
    if hasattr(sys.stdout, 'buffer'):
        sys.stdout.buffer.write(output.encode('utf-8')); sys.stdout.buffer.flush()
    elif sys.stdout is not None:
        sys.stdout.write(output)
    return status


if __name__ == '__main__':
    raise SystemExit(main())
