"""Observe request metadata and run a bounded same-origin JSON query."""
from __future__ import annotations

import json
import base64
import hashlib
import re
import threading
import time
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit


_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}\Z')
_PATH_SEGMENT = re.compile(r'[A-Za-z0-9_.~-]{1,80}\Z')
_SECRET = re.compile(
    r'passw|passwd|secret|credential|cookie|bearer|token|authorization|apikey|csrf|xsrf|'
    r'privatekey|sessionid|sessionkey|oauth|signature|otp|^auth$|^sid$|^codeverifier$',
    re.I,
)
_OPAQUE = re.compile(r'^\d+$|[0-9a-f]{8}-[0-9a-f-]{20,}|^[a-z0-9_-]{20,}$|^eyJ', re.I)
_POST_LIMIT = 16384
_RESPONSE_LIMIT = 65536
_JSON_MIME = re.compile(r'^application/(?:[a-z0-9.+-]+\+)?json(?:\s*;|$)', re.I)


class NetworkJobError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _public_name(name):
    return (isinstance(name, str) and bool(_NAME.fullmatch(name))
            and not _SECRET.search(re.sub(r'[-_]', '', name))
            and name not in {'__proto__', 'prototype', 'constructor'})


def prepare_query(job):
    if job.get('purposeScope') != 'read-only':
        raise NetworkJobError('query-not-read-only', '同源查询需要已确认的只读 GET 接口。')
    request = job.get('request')
    if not isinstance(request, dict) or set(request) != {'path', 'query', 'fields'}:
        raise NetworkJobError('invalid-query', '查询需要 path、query 和 fields，使用浏览器会话。')
    path = request['path']
    if (not isinstance(path, str) or not path.startswith('/') or len(path) > 400
            or any(not _PATH_SEGMENT.fullmatch(s) or s in {'.', '..'} or s.startswith('eyJ')
                   for s in path[1:].rstrip('/').split('/'))):
        raise NetworkJobError('invalid-query-path', '查询只接受同源的接口路径，例如 /api/orders。')
    query = request['query']
    if (not isinstance(query, dict) or len(query) > 15
            or any(not _public_name(k) or not isinstance(v, str) or len(v) > 300
                   or any(ord(c) < 32 for c in v) or re.search(r'\bBearer\s|eyJ[A-Za-z0-9_-]{8,}\.', v, re.I)
                   for k, v in query.items())):
        raise NetworkJobError('invalid-query-parameters', '查询参数应为业务名称与业务值，请使用当前浏览器会话。')
    fields = request['fields']
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 20:
        raise NetworkJobError('invalid-query-fields', '请明确列出结果需要的 1 至 20 个字段。')
    projections = {}
    for alias, value in fields.items():
        parts = value.split('.') if isinstance(value, str) else []
        if (not _public_name(alias) or not 1 <= len(parts) <= 7 or parts.count('*') > 1
                or any(not (_public_name(piece) or piece == '*' or (piece.isascii() and piece.isdigit() and len(piece) <= 2))
                       for piece in parts)):
            raise NetworkJobError('invalid-query-fields', '返回字段应是业务数据路径，例如 items.*.status。')
        projections[alias] = parts
    return {'path': path, 'query': query, 'fields': projections}


def query_expression(request, live_url):
    return '(' + _QUERY + ')(' + json.dumps({**request, 'expectedLiveUrl': live_url}, ensure_ascii=True) + ')'


def _origin(url):
    parts = urlsplit(url)
    if (parts.scheme not in {'http', 'https'} or not parts.hostname
            or parts.username is not None or parts.password is not None):
        raise ValueError('origin needs HTTP(S)')
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def _path_template(path):
    pieces = []
    for piece in path.split('/')[:12]:
        decoded = unquote(piece)
        public = not decoded or (_PATH_SEGMENT.fullmatch(decoded) and not _OPAQUE.search(decoded)
                                 and not _SECRET.search(re.sub(r'[-_]', '', decoded)))
        pieces.append(decoded if public else '{id}')
    return '/'.join(pieces) or '/'


def _shape(value):
    """Keep bounded public field paths and types, never sample values."""
    fields = {}
    truncated = False

    def visit(item, path, depth):
        nonlocal truncated
        kind = ('null' if item is None else 'boolean' if isinstance(item, bool)
                else 'object' if isinstance(item, dict) else 'array' if isinstance(item, list)
                else 'number' if isinstance(item, (int, float)) else 'string')
        if path:
            if path not in fields and len(fields) >= 40:
                truncated = True
                return
            fields[path] = kind if path not in fields or fields[path] == kind else 'mixed'
        if depth >= 5:
            truncated |= isinstance(item, (dict, list)) and bool(item)
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if _public_name(key) and not _OPAQUE.search(key):
                    visit(child, path + '.' + key if path else key, depth + 1)
                else:
                    truncated = True
        elif isinstance(item, list):
            # One response proves observed structure, not an exhaustive schema.
            truncated |= len(item) > 3
            for child in item[:3]:
                visit(child, path + '.*' if path else '*', depth + 1)

    visit(value, '', 0)
    return {'fields': [{'path': path, 'type': kind} for path, kind in fields.items()],
            'required': 'unknown', 'truncated': truncated}


def _request_body(request):
    body = request.get('postData')
    headers = request.get('headers', {})
    mime = next((str(value).split(';', 1)[0].strip().lower() for key, value in headers.items()
                 if str(key).lower() == 'content-type'), '') if isinstance(headers, dict) else ''
    if not isinstance(body, str):
        # Current CDP may use base64 postDataEntries instead of deprecated postData.
        entries = request.get('postDataEntries')
        if ((_JSON_MIME.match(mime) or mime == 'application/x-www-form-urlencoded')
                and isinstance(entries, list) and 1 <= len(entries) <= 8):
            try:
                chunks = [entry.get('bytes') for entry in entries if isinstance(entry, dict)]
                if len(chunks) != len(entries) or any(not isinstance(chunk, str) for chunk in chunks):
                    raise ValueError('unavailable')
                if sum(map(len, chunks)) > _POST_LIMIT * 2:
                    return {'status': 'size-limit', 'required': 'unknown'}
                data = b''.join(base64.b64decode(chunk, validate=True) for chunk in chunks)
                if len(data) > _POST_LIMIT:
                    return {'status': 'size-limit', 'required': 'unknown'}
                body = data.decode('utf-8')
            except (ValueError, UnicodeError):
                return {'status': 'unavailable', 'required': 'unknown'}
        else:
            return {'status': 'unavailable', 'required': 'unknown'} if request.get('hasPostData') or entries else None
    if len(body.encode('utf-8')) > _POST_LIMIT:
        return {'status': 'size-limit', 'required': 'unknown'}
    try:
        if _JSON_MIME.match(mime):
            return {'status': 'observed', 'encoding': 'json', **_shape(json.loads(body))}
        if mime == 'application/x-www-form-urlencoded':
            keys = sorted({key for key, _ in parse_qsl(body, max_num_fields=60) if _public_name(key)})
            return {'status': 'observed', 'encoding': 'form', 'fields': [{'path': key, 'type': 'string'} for key in keys[:40]],
                    'required': 'unknown', 'truncated': len(keys) > 40}
    except (ValueError, RecursionError):
        return {'status': 'unavailable', 'required': 'unknown'}
    # Multipart/file uploads and unknown encodings remain uninspected.
    return {'status': 'unsupported-encoding', 'required': 'unknown'}


def _credential_kinds(headers):
    kinds = set()
    if not isinstance(headers, dict):
        return []
    for key in headers:
        name = re.sub(r'[-_]', '', str(key)).lower()
        if name == 'cookie':
            kinds.add('cookie')
        elif name in {'authorization', 'proxyauthorization'}:
            kinds.add('authorization')
        elif 'csrf' in name or 'xsrf' in name:
            kinds.add('csrf')
        elif 'apikey' in name:
            kinds.add('api-key')
    return sorted(kinds)


def _initiator(params, origin):
    initiator = params.get('initiator', {})
    if not isinstance(initiator, dict) or initiator.get('type') not in {'script', 'parser', 'preload', 'other'}:
        return None
    result = {'type': initiator['type']}
    stack = initiator.get('stack', {})
    frames = stack.get('callFrames', []) if isinstance(stack, dict) else []
    sources = [initiator] + (frames[:5] if isinstance(frames, list) else [])
    for source in sources:
        try:
            url = source.get('url', '')
            if isinstance(url, str) and len(url) <= 4096 and _origin(url) == origin:
                result['sourcePathTemplate'] = _path_template(urlsplit(url).path)
                line = source.get('lineNumber')
                if type(line) is int and 0 <= line < 10000000:
                    result['lineNumber'] = line
                break
        except (AttributeError, TypeError, ValueError):
            continue
    return result


def navigation_url_hash(url):
    """Document requests omit fragments; compare URLs without persisting values."""
    parts = urlsplit(url)
    return hashlib.sha256(urlunsplit((*parts[:4], '')).encode('utf-8')).hexdigest()


def observe_network(client, live_url, duration_ms, mark_ready, *, include_response_schema=False,
                    include_document=False):
    origin = _origin(live_url)
    frame_id = client.call('Page.getFrameTree')['frameTree']['frame']['id']
    requests = {}
    lock = threading.Lock()
    disconnected = threading.Event()
    responses = []
    response_count = 0
    response_sizes = {}
    navigation_error = None

    def on_event(event):
        nonlocal navigation_error
        method = event.get('method')
        params = event.get('params', {})
        if method == 'CDP.disconnected':
            disconnected.set()
            return
        request_id = params.get('requestId')
        if not isinstance(request_id, str):
            return
        with lock:
            if method == 'Network.requestWillBeSent':
                requests.pop(request_id, None)
                response_sizes.pop(request_id, None)
                resource_type = params.get('type')
                if params.get('frameId') != frame_id or resource_type not in ({'XHR', 'Fetch', 'Document'} if include_document else {'XHR', 'Fetch'}):
                    return
                document = resource_type == 'Document'
                if len(requests) >= 100:
                    if document:
                        navigation_error = ('document-navigation-unverified', '请求数量超过观察上限，无法确认本次文档导航。')
                    return
                request = params.get('request', {})
                url = request.get('url', '')
                verb = request.get('method', '')
                try:
                    if _origin(url) != origin:
                        if document:
                            navigation_error = ('document-origin-mismatch', '顶层文档进入了其他来源，本次不登记导航证据。')
                        return
                    if document and verb != 'GET':
                        navigation_error = ('document-navigation-unverified', '文档观察仅接受同源顶层 GET，未重放请求。')
                        return
                    if len(url) > 4096 or verb not in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD'}:
                        if document:
                            navigation_error = ('document-navigation-unverified', '文档地址超出可确认的观察范围。')
                        return
                    parts = urlsplit(url)
                    keys = sorted({k for k, _ in parse_qsl(parts.query, max_num_fields=60) if _public_name(k)})
                except (TypeError, ValueError):
                    if document:
                        navigation_error = ('document-navigation-unverified', '无法确认顶层文档的来源或请求结构。')
                    return
                record = {'method': verb, 'pathTemplate': _path_template(parts.path),
                          'queryKeys': keys, 'type': params['type'],
                          'startedMs': max(0, int((time.monotonic() - observation_started) * 1000))}
                if document:
                    record['navigationUrlSha256'] = navigation_url_hash(url)
                body = _request_body(request) if not document else None
                if body is not None:
                    record['requestBody'] = body
                credentials = _credential_kinds(request.get('headers'))
                if credentials:
                    record['credentialKindsObserved'] = credentials
                initiator = _initiator(params, origin)
                if initiator is not None:
                    record['initiator'] = initiator
                requests[request_id] = record
            elif request_id in requests and method == 'Network.dataReceived':
                length = params.get('dataLength')
                if isinstance(length, (int, float)) and length >= 0:
                    response_sizes[request_id] = response_sizes.get(request_id, 0) + length
            elif request_id in requests and method == 'Network.responseReceived':
                response = params.get('response', {})
                try:
                    if _origin(response.get('url', '')) != origin:
                        if requests[request_id]['type'] == 'Document':
                            navigation_error = ('document-origin-mismatch', '顶层文档响应来自其他来源，本次不登记导航证据。')
                        requests.pop(request_id, None)
                        return
                except (TypeError, ValueError):
                    if requests[request_id]['type'] == 'Document':
                        navigation_error = ('document-navigation-unverified', '无法确认顶层文档响应的来源。')
                    return
                status = response.get('status')
                mime = response.get('mimeType')
                if isinstance(status, (int, float)):
                    requests[request_id]['httpStatus'] = status
                if isinstance(mime, str) and re.fullmatch(r'[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+', mime):
                    requests[request_id]['mimeType'] = mime[:80]
                    if include_response_schema and requests[request_id]['type'] != 'Document' and _JSON_MIME.match(mime):
                        requests[request_id]['responseSchemaStatus'] = 'not-finished'
            elif request_id in requests and method in {'Network.loadingFinished', 'Network.loadingFailed'}:
                record = requests[request_id]
                record['finished'] = method == 'Network.loadingFinished'
                size = params.get('encodedDataLength')
                if (include_response_schema and record['type'] != 'Document' and record['finished'] and _JSON_MIME.match(record.get('mimeType', ''))
                        and isinstance(size, (int, float)) and 0 <= size <= _RESPONSE_LIMIT
                        and response_sizes.get(request_id, 0) <= _RESPONSE_LIMIT and len(responses) < 20):
                    responses.append((request_id, record))
                    record['responseSchemaStatus'] = 'unavailable'
                elif include_response_schema and record['type'] != 'Document' and record['finished'] and _JSON_MIME.match(record.get('mimeType', '')):
                    record['responseSchemaStatus'] = 'size-or-count-limit'

    def summarize_responses():
        nonlocal response_count
        while response_count < 20 and time.monotonic() < deadline:
            with lock:
                if not responses:
                    return
                request_id, record = responses.pop(0)
            response_count += 1
            try:
                response = client.call('Network.getResponseBody', {'requestId': request_id},
                                       timeout=min(2, max(.01, deadline - time.monotonic())))
                body = response.get('body') if isinstance(response, dict) else None
                if not isinstance(body, str) or len(body) > _RESPONSE_LIMIT * 2:
                    continue
                data = base64.b64decode(body, validate=True) if response.get('base64Encoded') else body.encode('utf-8')
                if len(data) <= _RESPONSE_LIMIT:
                    schema = _shape(json.loads(data))
                    with lock:
                        if requests.get(request_id) is record:
                            record['responseSchema'] = schema
                            record['responseSchemaStatus'] = 'observed'
            except Exception:
                # Missing/evicted/large/non-JSON bodies are not contract evidence.
                # CDP errors may contain raw material and must never be reported.
                continue

    previous = client.on_event
    observation_started = time.monotonic()
    client.on_event = on_event
    enabled = False
    try:
        client.call('Network.enable', {'maxPostDataSize': _POST_LIMIT})
        enabled = True
        deadline = time.monotonic() + duration_ms / 1000
        mark_ready()
        while True:
            summarize_responses()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if disconnected.wait(min(remaining, .05)):
                raise NetworkJobError('network-disconnected', '监听期间页签断开，请先核对页签。')
        summarize_responses()
    finally:
        client.on_event = previous
        if enabled and not disconnected.is_set():
            client.call('Network.disable')
    with lock:
        records = list(requests.values())
        error = navigation_error
    if include_document:
        if error is not None:
            raise NetworkJobError(*error)
        try:
            final_frame = client.call('Page.getFrameTree')['frameTree']['frame']
        except Exception:
            raise NetworkJobError('document-navigation-unverified', '无法确认监听结束时的顶层页面。') from None
        if not isinstance(frame_id, str) or final_frame.get('id') != frame_id:
            raise NetworkJobError('document-navigation-unverified', '监听期间顶层 frame 身份变化，未复用其他页面。')
    return {'status': 'completed', 'evidence': {'requests': records,
                                                'windowMs': duration_ms, 'sameOriginOnly': True,
                                                'responseSchemaRequested': include_response_schema,
                                                **({'documentObservationRequested': True} if include_document else {}),
                                                'actionAssociation': 'unverified'}}


_QUERY = r"""async task => {
  const fail = (code, message, httpStatus) => ({status: 'blocked', error: {code, message},
                                                ...(httpStatus === undefined ? {} : {evidence: {httpStatus}})});
  if (location.href !== task.expectedLiveUrl) return fail('page-changed', '查询起始页已变化。');
  const url = new URL(task.path, location.origin);
  if (url.origin !== location.origin || url.pathname !== task.path) {
    return fail('origin-mismatch', '查询地址与当前业务页不同源。');
  }
  for (const [name, value] of Object.entries(task.query)) url.searchParams.append(name, value);
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 8000);
  try {
    const response = await fetch(url, {
      method: 'GET', mode: 'same-origin', credentials: 'same-origin', redirect: 'manual',
      cache: 'no-store', headers: {'Accept': 'application/json'}, signal: abort.signal
    });
    if (response.type === 'opaqueredirect') return fail('query-redirect', '接口发生跳转，请检查登录或路由。');
    if (!response.ok) return fail('query-http-error', '接口返回错误，请核对会话和接口契约。', response.status);
    if (!/^application\/(?:[a-z0-9.+-]+\+)?json(?:\s*;|$)/i.test(response.headers.get('Content-Type') || '')) {
      return fail('query-not-json', '接口未返回 JSON，请核对会话和接口契约。', response.status);
    }
    if (!response.body) return fail('query-empty', '接口未返回结果。', response.status);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let size = 0;
    let text = '';
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 262144) {
        void reader.cancel();
        return fail('query-result-too-large', '接口结果超过读取上限，请缩小查询范围。', response.status);
      }
      text += decoder.decode(value, {stream: true});
    }
    const payload = JSON.parse(text + decoder.decode());
    const missing = Symbol('missing');
    const select = (value, path, depth = 0) => {
      if (depth === path.length) {
        if (typeof value === 'string') {
          return /\b(?:bearer\s+|eyJ[a-z0-9_-]{8,}\.|sk-[a-z0-9_-]{12,})/i.test(value) ? missing : value.slice(0, 600);
        }
        return value === null || typeof value === 'number' || typeof value === 'boolean' ? value : missing;
      }
      const key = path[depth];
      if (key === '*' && Array.isArray(value)) {
        if (value.length > 50) return missing;
        const selected = value.map(item => select(item, path, depth + 1));
        return selected.includes(missing) ? missing : selected;
      }
      return value && typeof value === 'object' && Object.hasOwn(value, key)
        ? select(value[key], path, depth + 1) : missing;
    };
    const selected = Object.entries(task.fields).map(([name, path]) => [name, select(payload, path)]);
    if (selected.some(([, value]) => value === missing)) {
      return fail('query-result-shape', '接口结果缺少所需字段或字段类型已变化。', response.status);
    }
    if (location.href !== task.expectedLiveUrl) return fail('page-changed', '查询期间已切换业务页面。');
    return {status: 'completed', evidence: {httpStatus: response.status, fields: Object.fromEntries(selected)}};
  } catch (_) {
    return fail('query-unavailable', '同源查询未完成，请先核对会话和接口。');
  } finally {
    clearTimeout(timer);
  }
}"""
