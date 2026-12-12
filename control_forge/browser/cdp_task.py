"""Bounded JSON jobs against a selected page or an isolated research tab."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import unquote, urlsplit

from control_forge.browser.cdp_client import CDPClient, CDPError, CDPProtocolError, validate_endpoint
from control_forge.browser.cdp_network import NetworkJobError, navigation_url_hash, observe_network, prepare_query, query_expression
from control_forge.workspace import atomic_write, page_identity, restorable_page_url, safe_url, sanitize_text
from control_forge.zcode.zcode_handoff import HandoffError, workspace_lock


SCRIPT = Path(__file__).with_suffix('.js')
_HASH = re.compile(r'[a-f0-9]{64}\Z')
_ACTIONS = {'read', 'click', 'fill', 'select', 'check'}
_OPERATIONS = {'ensure-page', 'preflight', 'inspect', 'discover-controls', 'read-page', 'act', 'observe-network', 'query-json'}
_PREFLIGHT_LIMIT = 12
_PREFLIGHT_ANNOTATION_KEYS = {'name', 'description', 'preconditions', 'expectedResult', 'postconditions'}
_RESEARCH_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,47}\Z')
_REGION_SELECTOR_LIMIT = 512
_LIVE_PAGE = '(() => ({url: location.href, title: document.title, ready: document.readyState}))()'
_URL_SECRET = re.compile(r'(?:token|password|passwd|cookie|authorization|secret|credential|assertion|session|oauth|api[-_]?key|signature|(?:^|[?&#])code)[^&#?=]*=', re.I)


class TaskBlocked(ValueError):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def _read_object(path, limit):
    try:
        data = path.read_bytes()
        if len(data) > limit:
            raise TaskBlocked('input-too-large', '任务或页面包超过允许大小。')
        value = json.loads(data.decode('utf-8-sig'))
    except (OSError, UnicodeError, ValueError) as error:
        if isinstance(error, TaskBlocked):
            raise
        raise TaskBlocked('invalid-input', '任务或页面包不是可读取的 JSON 对象。') from None
    if not isinstance(value, dict):
        raise TaskBlocked('invalid-input', '任务或页面包需要 JSON 对象。')
    return value


def _inside(path, root):
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_relative_to(root):
        raise TaskBlocked('outside-learning-directory', '任务和结果必须位于本页面包的 learning 目录内。')
    return resolved


def _clean(value):
    if isinstance(value, str):
        text = sanitize_text(value, 6000)
        return re.sub(r'https?://[^\s"\'<>]+', lambda match: safe_url(match.group()), text)
    if isinstance(value, list):
        return [_clean(item) for item in value[:256]]
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()
                if key not in {'value', 'inputValue', 'currentValue', 'cookie', 'token', 'html', 'outerHTML'}}
    return value


def _eval(client, expression, timeout=15):
    response = client.call('Runtime.evaluate', {'expression': expression,
                           'returnByValue': True, 'awaitPromise': True}, timeout=timeout)
    if not isinstance(response, dict) or response.get('exceptionDetails'):
        raise TaskBlocked('page-script-failed', '页面检查未返回有效结果，未自动重试。')
    value = (response.get('result') or {}).get('value')
    if not isinstance(value, dict):
        raise TaskBlocked('invalid-page-result', '页面未返回结构化检查结果。')
    return value


def _fingerprint(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


def _preflight_probe(client, expression, reopened):
    outcome = _eval(client, expression)
    if not reopened:
        return outcome
    # A newly opened page can have a ready document before its controls settle.
    deadline = time.monotonic() + 1.5
    while (remaining := deadline - time.monotonic()) > 0 and outcome.get('status') == 'completed':
        if not any(control.get('status') in {'not-found', 'unavailable'} for control in outcome.get('controls', [])):
            break
        time.sleep(min(0.15, remaining))
        outcome = _eval(client, expression, timeout=1)
    return outcome


def _include_preflight_goal(observed, captures, page_note):
    if observed.get('status') != 'completed':
        return
    annotations = {item['captureId']: item['capture'].get('annotation') for item in captures}
    for control in observed.get('controls', []):
        annotation = annotations.get(control.get('captureId'))
        if isinstance(annotation, dict):
            control['annotation'] = {key: annotation[key] for key in annotation if key in _PREFLIGHT_ANNOTATION_KEYS}
    if isinstance(page_note, str) and page_note:
        observed['evidence']['preflight']['pageNote'] = page_note


def _readback_options(job):
    if 'readback' not in job:
        return None
    spec = job['readback']
    if (job['operation'] != 'act' or job.get('action') == 'read' or not isinstance(spec, dict)
            or spec.keys() - {'containsText', 'timeoutMs'}):
        raise TaskBlocked('invalid-readback', '结果检查只用于带明确文字判据的操作。')
    phrase = spec.get('containsText')
    timeout = spec.get('timeoutMs', 1500)
    if (not isinstance(phrase, str) or not 1 <= len(phrase) <= 240 or not phrase.strip()
            or any(ord(character) < 32 or ord(character) == 127 or 0xD800 <= ord(character) <= 0xDFFF for character in phrase)
            or type(timeout) is not int or not 100 <= timeout <= 5000):
        raise TaskBlocked('invalid-readback', '结果文字需要 1 至 240 字符，检查时限为 100 至 5000 毫秒。')
    return ' '.join(phrase.split()), timeout


def _check_readback(client, script, live_url, options, observed):
    evidence = observed.get('evidence')
    baseline = evidence.pop('_readbackBaseline', None) if isinstance(evidence, dict) else None
    if observed.get('status') != 'completed' or not evidence or not evidence.get('actionDispatched'):
        return 'action-not-dispatched'
    if not isinstance(baseline, dict) or type(baseline.get('matched')) is not bool:
        return 'baseline-unavailable'
    if baseline['matched']:
        return 'present-before-action'
    if baseline.get('truncated') is not False:
        return 'baseline-unavailable'
    if observed.get('_pageLocation', {}).get('url') != live_url:
        return 'route-changed'
    expected_text, timeout = options
    parameters = {'operation': 'match-visible-text', 'expectedLiveUrl': live_url, 'expectedText': expected_text}
    expression = '(' + script + ')(' + json.dumps(parameters, ensure_ascii=True) + ')'
    deadline = time.monotonic() + timeout / 1000
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            check = _eval(client, expression, timeout=max(0.1, min(remaining, 1)))
        except (TaskBlocked, CDPError, TimeoutError):
            return 'readback-unavailable'
        if check.get('_pageLocation', {}).get('url') != live_url:
            return 'route-changed'
        if check.get('status') != 'completed':
            return 'readback-unavailable'
        if (check.get('evidence') or {}).get('matched') is True:
            return 'verified'
        time.sleep(max(0, min(0.1, deadline - time.monotonic())))
    return 'not-observed'


def _act_with_observation(client, live_url, dispatch):
    action_result = None

    def on_ready():
        nonlocal action_result
        action_result = dispatch()

    try:
        traffic = observe_network(client, live_url, 3000, on_ready, include_response_schema=True)
    except (CDPError, NetworkJobError):
        if action_result is None:
            raise
        return action_result, {'status': 'unavailable'}
    return action_result, {'status': traffic['status'], **traffic['evidence']}


def _page_target(client, binding_path, binding, target_id, expected_hash):
    pages = client.list_pages()
    matches = [page for page in pages if page.get('id') == target_id]
    if matches or not binding_path.exists():
        return matches, expected_hash, False
    saved = _read_object(binding_path, 16384)
    if (saved.get('binding') != binding or not isinstance(saved.get('targetId'), str)
            or not isinstance(saved.get('urlSha256'), str) or not _HASH.fullmatch(saved['urlSha256'])):
        raise TaskBlocked('invalid-page-binding', '恢复页签与当前学习包的绑定不一致。')
    matches = [page for page in pages if page.get('id') == saved['targetId']]
    return matches, saved['urlSha256'], bool(matches)


def _known_web_page(url):
    if not isinstance(url, str) or len(url) > 4000 or re.search(r'[\x00-\x20\x7f\\]', url):
        raise TaskBlocked('unsafe-reopen-url', '恢复地址必须是已知、无凭证的 HTTP(S) 页面网址。')
    try:
        parsed = urlsplit(url)
        if (parsed.scheme in {'http', 'https'} and parsed.username is None and parsed.password is None
                and not _URL_SECRET.search(unquote('?' + parsed.query + '#' + parsed.fragment))):
            return page_identity(url)
    except ValueError:
        pass
    raise TaskBlocked('unsafe-reopen-url', '网址必须是已知、无凭证的 HTTP(S) 页面网址。')


def _validate_recovery(connection, expected_page, initial_hash):
    if 'recovery' not in connection:
        return None  # Previous bundles keep their established recovery contract.
    recovery = connection['recovery']
    if recovery == {'mode': 'live-tab-only'}:
        return recovery
    if isinstance(recovery, dict) and set(recovery) == {'mode', 'url', 'urlSha256'}:
        url = restorable_page_url(recovery['url'])
        if (recovery['mode'] == 'exact-url' and url is not None and recovery['urlSha256'] == initial_hash
                and _fingerprint(url) == initial_hash and page_identity(url) == expected_page):
            return recovery
    raise TaskBlocked('invalid-page-recovery', '学习包的原始恢复地址与所选页面身份不一致，请重新复制交接。')


def _reopen_address(job, expected_page, initial_hash, recovery=None):
    if recovery is not None:
        if 'reopenUrl' in job:
            url = restorable_page_url(job['reopenUrl'])
            if url is None or page_identity(url) != expected_page:
                raise TaskBlocked('unsafe-reopen-url', '恢复地址超出原页面范围，或无法确认它不含凭证。')
            if _fingerprint(url) != initial_hash:
                raise TaskBlocked('reopen-url-needed', '提供的地址与原始结果地址不一致。保留原查询和片段，或回原浏览器重新准备页面。')
            return url
        if recovery['mode'] == 'exact-url':
            return recovery['url']
        raise TaskBlocked('reopen-url-needed', '学习包没有可安全重开的原始结果地址。请在原浏览器恢复结果状态后重新选页交接。')
    url = job.get('reopenUrl', expected_page['url'])
    if _known_web_page(url) != expected_page:
        raise TaskBlocked('unsafe-reopen-url', '恢复地址超出原页面范围，或包含凭证相关参数。')
    if _fingerprint(url) != initial_hash and ('reopenUrl' not in job or url != expected_page['url']):
        raise TaskBlocked('reopen-url-needed', '学习包未保存完整路由。请用已验证的入口地址或原无凭证网址恢复。')
    return url


def _research_scope(job, binding_path, original):
    """A research ID owns one route and one target, independent of the capture tab."""
    operation = job['operation']
    address = job.get('researchUrl')
    if operation == 'ensure-page':
        if address is None:
            raise TaskBlocked('research-url-needed', '准备研究页签时请给出已知的 researchUrl。')
        page = _known_web_page(address)
        url_hash = _fingerprint(address)
        binding = {'source': original, 'researchId': job['researchId'],
                   'researchPage': page, 'researchUrlSha256': url_hash}
    else:
        if 'researchUrl' in job:
            raise TaskBlocked('unexpected-research-url', '研究地址仅用于 ensure-page；后续操作使用 researchId。')
        if not binding_path.exists():
            raise TaskBlocked('research-not-ready', '请先为这个 researchId 准备研究页签。')
        binding = _read_object(binding_path, 16384).get('binding')
        if (not isinstance(binding, dict) or binding.get('source') != original
                or binding.get('researchId') != job['researchId']):
            raise TaskBlocked('invalid-page-binding', '研究页签与当前学习包的绑定不一致。')
        page, url_hash = binding.get('researchPage'), binding.get('researchUrlSha256')
    if (not isinstance(page, dict) or page.get('origin') != original['page']['origin']
            or not isinstance(url_hash, str) or not _HASH.fullmatch(url_hash)):
        raise TaskBlocked('research-origin-mismatch', '研究页签只接受本学习包同源的已知网址。')
    if binding_path.exists() and _read_object(binding_path, 16384).get('binding') != binding:
        raise TaskBlocked('research-scope-changed', '该研究编号已绑定其他网址。为新网址使用新的 researchId。')
    return page, url_hash, binding, address


def _ensure_page(client, job, binding_path, binding, target_id, expected_page, initial_hash, open_url=None, *, recovery=None):
    try:
        with workspace_lock(binding_path.with_suffix('.lock')):
            matches, expected_hash, previously_reopened = _page_target(
                client, binding_path, binding, target_id, job.get('expectedUrlHash', initial_hash))
            if len(matches) > 1:
                raise TaskBlocked('target-not-found', '原页签身份不唯一，无法恢复。')
            created = not matches
            if created:
                url = open_url if open_url is not None else _reopen_address(job, expected_page, initial_hash, recovery)
                expected_hash = _fingerprint(url)
                target = client.create_blank_page()
            else:
                target = matches[0]
                if previously_reopened:
                    expected_hash = job.get('expectedUrlHash', expected_hash)
            try:
                client.connect(target)
                if created:
                    navigation = client.call('Page.navigate', {'url': url}, timeout=10)
                    if navigation.get('errorText') or navigation.get('isDownload'):
                        raise TaskBlocked('page-navigation-failed', '该网址未能加载为网页。')
                deadline = time.monotonic() + 10
                ready_states = {'complete'} if created else {'interactive', 'complete'}
                while True:
                    try:
                        live = _eval(client, _LIVE_PAGE, timeout=2)
                    except CDPProtocolError:
                        # During navigation Chrome can replace the execution context.
                        live = {}
                    url = live.get('url', '')
                    if url and url != 'about:blank' and live.get('ready') in ready_states:
                        if _fingerprint(url) != expected_hash:
                            raise TaskBlocked('page-changed', '实际地址与预期入口不同，可能进入了首页或登录页。请核对原始结果地址。')
                        if created:
                            atomic_write(binding_path, json.dumps({
                                'binding': binding, 'targetId': target['id'], 'urlSha256': expected_hash,
                            }) + '\n')
                        return live, target['id'], created
                    if time.monotonic() >= deadline:
                        raise TaskBlocked('page-not-ready', '页签尚未就绪，请检查该页签及站点响应。')
                    time.sleep(0.15)
            except Exception:
                if created:
                    try:
                        client.call('Page.close', {}, timeout=2)
                    except Exception:
                        pass  # Only the tab created for this failed recovery is eligible for cleanup.
                raise
    except HandoffError:
        raise TaskBlocked('page-recovery-busy', '另一个请求正在恢复此学习页签，稍后再检查。') from None


def _claim_action(source, job, learning, action_policy=None):
    directory = _inside(learning / '.executions', learning)
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(os.path.normcase(str(source)).encode('utf-8')).hexdigest()
    # Preserve old claim hashes for legacy bundles. A new policy cannot reuse
    # an old action receipt at the same job path or bypass an uncertain action.
    identity = job if action_policy is None else {'job': job, 'actionPolicy': action_policy}
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode('utf-8')).hexdigest()
    claim = directory / (key + '.claim')
    state_path = directory / (key + '.json')
    try:
        descriptor = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            state = _read_object(state_path, 8 * 1024 * 1024)
        except TaskBlocked:
            state = {}
        if state.get('jobSha256') and state['jobSha256'] != digest:
            raise TaskBlocked('job-was-modified', '同一步骤文件的内容已经改变；未再次执行，请为明确的新步骤使用独立任务。')
        previous = state.get('result')
        if state.get('phase') in {'completed', 'blocked', 'failed-before-action'} and isinstance(previous, dict):
            return None, {**previous, 'duplicate': True, 'executedNow': False}
        return None, {'schemaVersion': 1, 'status': 'unknown', 'operation': 'act',
                      'actionAttempted': True, 'duplicate': True,
                      'executedNow': False, 'error': {'code': 'previous-action-unconfirmed',
                      'message': '原步骤仍在执行或结果不明；请先核对现有页面与执行记录，不会自动重试。'}}
    else:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps({'jobSha256': digest}))
        state = {'schemaVersion': 1, 'jobSha256': digest,
                 'phase': 'prepared', 'actionAttempted': False}
        atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2) + '\n')
        return (state_path, state), None


def _save_execution(execution, phase, attempted, result=None):
    path, state = execution
    state.update(phase=phase, actionAttempted=attempted)
    if result is not None:
        state['result'] = result
    atomic_write(path, json.dumps(state, ensure_ascii=False, indent=2) + '\n')


def run_task(input_path, output_path, client_factory=CDPClient):
    """Run exactly one job and atomically write a bounded, credential-free result.

    Invalid destinations are never written. An interrupted act remains attempted
    and must not be retried automatically; successful dispatch is not business
    success. Read-only jobs may recover a closed learning tab, but actions may
    only use a tab that is already present.
    """
    result = {'schemaVersion': 1, 'status': 'blocked', 'operation': None,
              'actionAttempted': False}
    destination = None
    client = None
    execution = None
    try:
        source = Path(input_path).expanduser().resolve()
        job = _read_object(source, 1024 * 1024)
        operation = job.get('operation')
        result['operation'] = operation if isinstance(operation, str) else None
        bundle_value = job.get('bundlePath')
        if not isinstance(bundle_value, str) or not Path(bundle_value).is_absolute():
            raise TaskBlocked('invalid-bundle-path', 'bundlePath 必须是当前页面包的绝对路径。')
        bundle_path = Path(bundle_value).expanduser().resolve()
        learning = (bundle_path.parent / 'learning').resolve()
        if not learning.is_relative_to(bundle_path.parent):
            raise TaskBlocked('outside-learning-directory', 'learning 目录不能链接到本页面包之外。')
        binding_path = _inside(learning / '.page-recovery.json', learning)
        lock_path = _inside(binding_path.with_suffix('.lock'), learning)
        reserved_files = {binding_path, lock_path}
        research_directory = _inside(learning / '.research', learning)
        _inside(source, learning)
        destination = _inside(output_path, learning)
        if (destination in {source, bundle_path, binding_path, lock_path}
                or destination.is_relative_to(research_directory) or destination.suffix.lower() != '.json'):
            destination = None
            raise TaskBlocked('invalid-output-path', '结果需要独立 JSON 文件，不能覆盖任务或来源。')
        if source in {binding_path, lock_path} or source.is_relative_to(research_directory):
            raise TaskBlocked('invalid-input', '页签恢复记录不能用作任务。')
        if type(job.get('schemaVersion')) is not int or job['schemaVersion'] != 1 or operation not in _OPERATIONS:
            raise TaskBlocked('unsupported-job', '只支持 schemaVersion=1 及运行协议中列出的任务。')
        bundle = _read_object(bundle_path, 8 * 1024 * 1024)
        intent = bundle.get('taskIntent') or {}
        if (bundle.get('kind') != 'annotated-controls-page-bundle' or not isinstance(intent, dict)
                or intent.get('mode') != 'learn-and-verify' or type(intent.get('contractVersion')) is not int
                or intent['contractVersion'] != 1):
            raise TaskBlocked('unsupported-intent', '此页面包未启用本版学习与验证任务。')
        action_policy = intent.get('actionPolicy')
        if 'actionPolicy' in intent and action_policy != 'infer-from-purpose':
            raise TaskBlocked('unsupported-action-policy', '页面动作策略无效，未降级为旧策略或执行动作。')
        if action_policy is not None:
            result['actionPolicy'] = action_policy
        captures = bundle.get('captures')
        if (not isinstance(captures, list) or not captures or len(captures) > 256
                or any(not isinstance(item, dict) or not isinstance(item.get('captureId'), str)
                       or not isinstance(item.get('capture'), dict) for item in captures)
                or len({item['captureId'] for item in captures}) != len(captures)):
            raise TaskBlocked('invalid-captures', '页面包控件资料无效或重复。')
        preflight_truncated = False
        if operation == 'preflight':
            if any(key in job for key in ('captureId', 'researchId', 'researchUrl')):
                raise TaskBlocked('invalid-preflight-scope', '预检仅使用原学习页签和 captureIds 范围。')
            if 'captureIds' in job:
                requested = job['captureIds']
                by_id = {item['captureId']: item for item in captures}
                if (not isinstance(requested, list) or not 1 <= len(requested) <= _PREFLIGHT_LIMIT
                        or any(not isinstance(key, str) or key not in by_id for key in requested)
                        or len(set(requested)) != len(requested)):
                    raise TaskBlocked('invalid-preflight-scope', '预检只接受本包内 1 至 12 个互异的控件编号。')
                captures = [by_id[key] for key in requested]
            else:
                preflight_truncated = len(captures) > _PREFLIGHT_LIMIT
                captures = captures[:_PREFLIGHT_LIMIT]
        sample_discovery = operation == 'discover-controls' and any(key in job for key in ('captureId', 'regionSelector', 'peerSelector'))
        sample_capture = None
        region_selector = None
        peer_selector = None
        if sample_discovery:
            if ('captureId' not in job or 'regionSelector' not in job
                    or 'researchId' in job or 'researchUrl' in job):
                raise TaskBlocked('invalid-discovery-scope', '样本探索需要 captureId 与 regionSelector 成对提供，不能混用研究页签。')
            region_selector = job['regionSelector']
            if (not isinstance(region_selector, str) or not region_selector.strip()
                    or len(region_selector.strip()) > _REGION_SELECTOR_LIMIT
                    or any(ord(character) < 32 or ord(character) == 127 or 0xD800 <= ord(character) <= 0xDFFF
                           for character in region_selector)):
                raise TaskBlocked('invalid-discovery-scope', 'regionSelector 需要 1 至 512 字符、不含控制字符的 CSS 区域定位。')
            region_selector = region_selector.strip()
            if 'peerSelector' in job:
                peer_selector = job['peerSelector']
                if (not isinstance(peer_selector, str) or not peer_selector.strip()
                        or len(peer_selector.strip()) > _REGION_SELECTOR_LIMIT
                        or any(ord(character) < 32 or ord(character) == 127 or 0xD800 <= ord(character) <= 0xDFFF
                               for character in peer_selector)):
                    raise TaskBlocked('invalid-discovery-scope', 'peerSelector 需要 1 至 512 字符、不含控制字符的 CSS 同类筛选。')
                peer_selector = peer_selector.strip()
            capture_id = job['captureId']
            if not isinstance(capture_id, str) or not capture_id or len(capture_id) > 80:
                raise TaskBlocked('capture-not-found', '样本需要当前页面包中的有效 captureId。')
            sample_capture = next((item for item in captures if item['captureId'] == capture_id), None)
            if sample_capture is None:
                raise TaskBlocked('capture-not-found', '样本不在当前页面包中，未探索其他控件。')
        connection = bundle.get('connection')
        if not isinstance(connection, dict):
            raise TaskBlocked('missing-connection', '页面包缺少实际 CDP 连接信息。')
        try:
            endpoint = validate_endpoint(connection.get('endpoint'))
            expected_page = page_identity(connection.get('page'))
        except (ValueError, TypeError):
            raise TaskBlocked('invalid-connection', 'CDP 连接必须是有效的本地端点及明确页面身份。') from None
        if page_identity(bundle.get('page')) != expected_page:
            raise TaskBlocked('page-scope-mismatch', '连接页面身份与标注页面不一致。')
        target_id = connection.get('targetId')
        initial_hash = connection.get('initialUrlSha256')
        expected_hash = job.get('expectedUrlHash', initial_hash)
        if not isinstance(target_id, str) or not target_id.strip():
            raise TaskBlocked('missing-target', '缺少当前选中的页签 ID，请回采集器重新选页。')
        if any(not isinstance(digest, str) or not _HASH.fullmatch(digest)
               for digest in (initial_hash, expected_hash)):
            raise TaskBlocked('missing-url-fingerprint', '缺少有效的当前路由指纹，不能猜测页面。')
        recovery = _validate_recovery(connection, expected_page, initial_hash)
        binding = {'endpoint': endpoint, 'sourceTargetId': target_id,
                   'page': expected_page, 'initialUrlSha256': initial_hash}
        research_id = job.get('researchId')
        research_url = None
        if 'researchId' in job:
            if not isinstance(research_id, str) or not _RESEARCH_ID.fullmatch(research_id):
                raise TaskBlocked('invalid-research-id', 'researchId 需要 1 至 48 个小写字母、数字、下划线或连字符，且以字母或数字开头。')
            result['researchId'] = research_id
            binding_path = _inside(research_directory / ('tab-' + research_id + '.json'), research_directory)
            _inside(binding_path.with_suffix('.lock'), research_directory)
            research_page, research_hash, binding, research_url = _research_scope(job, binding_path, binding)
            if operation in {'inspect', 'act'} and research_hash != initial_hash:
                raise TaskBlocked('research-page-needs-capture', '此研究页使用不同路由，请先查看候选控件，再为该页面单独采集后执行。')
            expected_page, initial_hash = research_page, research_hash
            expected_hash = job.get('expectedUrlHash', initial_hash)
            target_id = None
        elif (operation == 'discover-controls' and not sample_discovery) or 'researchUrl' in job:
            raise TaskBlocked('research-id-needed', '查看新控件或指定研究地址需要独立的 researchId。')
        ready_path = None
        if operation in {'observe-network', 'query-json'} and not expected_page['origin'].startswith(('http://', 'https://')):
            raise TaskBlocked('network-page-required', '接口观察和查询需要选中 HTTP(S) 页面。')
        if operation == 'observe-network':
            duration_ms = job.get('durationMs', 8000)
            if type(duration_ms) is not int or not 250 <= duration_ms <= 20000:
                raise TaskBlocked('invalid-observation-window', '网络观察时长应为 250 至 20000 毫秒。')
            include_response_schema = job.get('includeResponseSchema', False)
            if type(include_response_schema) is not bool:
                raise TaskBlocked('invalid-observation-schema-option', 'includeResponseSchema 应明确为 true 或 false。')
            include_document = job.get('includeDocument', False)
            if type(include_document) is not bool:
                raise TaskBlocked('invalid-document-observation-option', 'includeDocument 应明确为 true 或 false。')
            if 'readyPath' in job:
                ready_value = job['readyPath']
                if not isinstance(ready_value, str) or not Path(ready_value).is_absolute():
                    raise TaskBlocked('invalid-ready-path', '监听就绪文件需要独立绝对路径。')
                ready_path = _inside(ready_value, learning)
                if (ready_path in {destination, source} | reserved_files or ready_path.is_relative_to(research_directory)
                        or ready_path.suffix.lower() != '.json' or ready_path.exists()):
                    raise TaskBlocked('invalid-ready-path', '监听就绪文件需要不存在的独立 JSON 文件。')
        if operation == 'query-json':
            query = prepare_query(job)
        selected_capture = None
        readback = _readback_options(job)
        observe_act = job.get('observeNetwork', False)
        if 'observeNetwork' in job and (operation != 'act' or type(observe_act) is not bool
                or observe_act and (not readback or job.get('purposeScope') != 'read-only'
                                     or not expected_page['origin'].startswith(('http://', 'https://')))):
            raise TaskBlocked('invalid-action-observation', '单次动作监听仅用于带前端回读的 HTTP(S) 只读操作。')
        if operation == 'act':
            if job.get('purposeScope') not in {'read-only', 'reversible'}:
                raise TaskBlocked('purpose-not-authorized', '本入口不执行业务写入；请先明确只读或可逆操作范围。')
            action = job.get('action')
            selected_capture = next((item for item in captures if item['captureId'] == job.get('captureId')), None)
            if selected_capture is None or action not in _ACTIONS:
                raise TaskBlocked('invalid-action', '动作需要有效的已标注控件编号和支持的动作。')
            annotation = selected_capture['capture'].get('annotation')
            allowed = annotation.get('allowedActions') if isinstance(annotation, dict) else None
            if action_policy is None and (not isinstance(allowed, list) or action not in allowed):
                raise TaskBlocked('action-not-allowed', '该动作未包含在本控件标注允许的动作中。')
            value = job.get('value')
            if action in {'fill', 'select'} and (not isinstance(value, str) or len(value) > 4000):
                raise TaskBlocked('missing-action-value', '填写或选择需要明确的字符串参数，不能猜测。')
            if action == 'check' and not isinstance(value, bool):
                raise TaskBlocked('missing-action-value', '勾选需要明确 true 或 false，不能盲目切换。')
            execution, duplicate = _claim_action(source, job, learning, action_policy)
            if duplicate is not None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(destination, json.dumps(duplicate, ensure_ascii=False, indent=2) + '\n')
                return duplicate
        client = client_factory(endpoint)
        if operation in {'ensure-page', 'preflight'}:
            live, target_id, reopened = _ensure_page(client, job, binding_path, binding,
                                                     target_id, expected_page, initial_hash, research_url,
                                                     recovery=recovery if research_id is None else None)
            expected_hash = _fingerprint(live['url'])
        else:
            matches, bound_hash, _ = _page_target(client, binding_path, binding, target_id, initial_hash)
            if (not matches and research_id is None and operation in {'inspect', 'read-page', 'query-json'}
                    and action_policy == 'infer-from-purpose' and expected_hash == initial_hash
                    and expected_page['origin'].startswith(('http://', 'https://'))):
                live, recovered_id, reopened = _ensure_page(client, job, binding_path, binding,
                                                            target_id, expected_page, initial_hash, recovery=recovery)
                expected_hash = _fingerprint(live['url'])
                result.update(targetId=recovered_id, reopened=reopened)
            elif len(matches) != 1:
                raise TaskBlocked('target-not-found', '目标页签不存在或身份不唯一。页签已关闭时先用 ensure-page。')
            else:
                expected_hash = job.get('expectedUrlHash', bound_hash)
                client.connect(matches[0])
                live = _eval(client, _LIVE_PAGE)
                if research_id is not None:
                    result['targetId'] = matches[0]['id']
        live_url = live.get('url')
        if not isinstance(live_url, str):
            raise TaskBlocked('missing-page-url', '页面没有返回当前地址。')
        actual_page = page_identity(live_url)
        actual_hash = _fingerprint(live_url)
        result['page'] = {**actual_page, 'title': _clean(live.get('title', '')), 'urlSha256': actual_hash}
        if actual_page != expected_page or actual_hash != expected_hash:
            raise TaskBlocked('page-changed', '当前地址或页面路由已经变化；未操作控件，请重新核对页面。')
        if operation == 'ensure-page':
            observed = {'status': 'completed', 'targetId': target_id, 'reopened': reopened}
            if recovery is not None and research_id is None:
                observed['initialState'] = 'inspect-required'
        elif operation == 'observe-network':
            def mark_ready():
                if ready_path is not None:
                    ready_path.parent.mkdir(parents=True, exist_ok=True)
                    with ready_path.open('x', encoding='utf-8') as stream:
                        json.dump({'status': 'listening', 'windowMs': duration_ms}, stream)
            observed = observe_network(client, live_url, duration_ms, mark_ready,
                                       include_response_schema=include_response_schema,
                                       include_document=include_document)
            after_observation = _eval(client, ('(() => ({url: location.href, title: document.title, ready: document.readyState}))()'
                                              if include_document else '(() => ({url: location.href}))()'))
            end_url = after_observation.get('url')
            if include_document:
                if not isinstance(end_url, str) or after_observation.get('ready') != 'complete':
                    raise TaskBlocked('document-navigation-unverified', '监听结束时的文档尚未稳定，未登记导航证据。')
                end_page = page_identity(end_url)
                if end_page['origin'] != expected_page['origin']:
                    raise TaskBlocked('document-origin-mismatch', '顶层文档进入了其他来源，本次不登记导航证据。')
                documents = [item for item in observed.get('evidence', {}).get('requests', [])
                             if item.get('type') == 'Document']
                if (any(item.get('finished') is not True for item in documents)
                        or (documents and documents[-1].get('navigationUrlSha256') != navigation_url_hash(end_url))
                        or (not documents and end_url != live_url)):
                    raise TaskBlocked('document-navigation-unverified', '终页未能对应本轮完成的同源顶层 GET，未放宽原页面校验。')
                actual_hash = _fingerprint(end_url)
                observed['evidence']['navigation'] = {
                    'start': {'url': actual_page['url'], 'urlSha256': _fingerprint(live_url)},
                    'end': {'url': end_page['url'], 'urlSha256': actual_hash},
                    'changed': end_url != live_url, 'sameOrigin': True, 'topFrameVerified': True}
                actual_page = end_page
                live['title'] = after_observation.get('title', live.get('title', ''))
            elif end_url != live_url:
                raise TaskBlocked('page-changed', '监听期间起始页已变化，本次不登记接口证据。')
        elif operation == 'query-json':
            observed = _eval(client, query_expression(query, live_url))
            result['businessSuccessVerified'] = False
        else:
            if sample_discovery:
                parameters = {'operation': operation, 'expectedLiveUrl': live_url,
                              'captures': [sample_capture], 'captureId': sample_capture['captureId'],
                              'regionSelector': region_selector}
                if peer_selector is not None:
                    parameters['peerSelector'] = peer_selector
            else:
                parameters = {'operation': operation, 'expectedLiveUrl': live_url,
                              'captures': captures,
                              'action': job.get('action'), 'value': job.get('value')}
                if 'captureId' in job:
                    parameters['captureId'] = job['captureId']
            if action_policy is not None:
                parameters['actionPolicy'] = action_policy
            if intent.get('learningPlan') == 'frontend-then-backend-v2':
                parameters['workflowVersion'] = intent['learningPlan']
            if operation == 'preflight':
                parameters['truncated'] = preflight_truncated
            if readback:
                parameters['expectedText'] = readback[0]
            script = SCRIPT.read_text(encoding='utf-8')
            expression = '(' + script + ')(' + json.dumps(parameters, ensure_ascii=True) + ')'
            if operation == 'preflight':
                observed = _preflight_probe(client, expression, reopened)
                observed.update(targetId=target_id, reopened=reopened)
                if 'captureIds' in job:
                    _include_preflight_goal(observed, captures, bundle.get('pageNote'))
            elif operation == 'act':
                def dispatch():
                    # Once submitted, a transport interruption is uncertain.
                    _save_execution(execution, 'executing', True)
                    result['actionAttempted'] = True
                    return _eval(client, expression, timeout=5 if observe_act else 15)
                if observe_act:
                    observed, traffic = _act_with_observation(client, live_url, dispatch)
                else:
                    observed = dispatch()
            else:
                observed = _eval(client, expression)
            if readback:
                outcome = _check_readback(client, script, live_url, readback, observed)
                observed['readback'] = {'outcome': outcome}
                observed['businessSuccessVerified'] = outcome == 'verified'
                if observe_act:
                    observed.setdefault('evidence', {})['network'] = (traffic if outcome == 'verified'
                                                                      else {'status': 'waiting-frontend'})
        if observed.get('status') not in {'completed', 'blocked', 'failed'}:
            raise TaskBlocked('invalid-page-result', '页面操作没有返回可确认的结果。')
        after = observed.pop('_pageLocation', None)
        if isinstance(after, dict) and isinstance(after.get('url'), str):
            actual_page = page_identity(after['url'])
            actual_hash = hashlib.sha256(after['url'].encode('utf-8')).hexdigest()
            live['title'] = after.get('title', live.get('title', ''))
        result.update(_clean(observed))
        if operation == 'query-json' and observed['status'] == 'completed':
            projected = observed.get('evidence', {}).get('fields', {})
            if not isinstance(projected, dict) or projected.keys() != query['fields'].keys():
                raise TaskBlocked('invalid-query-result', '接口投影与请求字段不一致。')
            result['evidence']['fields'] = {key: _clean(value) for key, value in projected.items()}
        result['operation'] = operation
        result['schemaVersion'] = 1
        result['page'] = {**actual_page, 'title': _clean(live.get('title', '')), 'urlSha256': actual_hash}
        if operation == 'act':
            result.setdefault('businessSuccessVerified', False)
    except TaskBlocked as error:
        result.update(status='unknown' if result['actionAttempted'] else 'blocked', error={'code': error.code, 'message': error.message})
    except NetworkJobError as error:
        result.update(status='blocked', error={'code': error.code, 'message': str(error)})
    except Exception as error:
        result.update(status='unknown' if result['actionAttempted'] else 'failed', error={'code': 'runtime-failure',
                      'message': 'CDP 连接或执行中断，未自动重试。', 'type': type(error).__name__})
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    if execution:
        if result.get('actionAttempted') and result.get('status') == 'failed':
            result['status'] = 'unknown'
        phase = (result['status'] if result['status'] in {'completed', 'blocked'}
                 else 'failed-before-action' if not result.get('actionAttempted') else 'unknown')
        try:
            _save_execution(execution, phase, result.get('actionAttempted', False), result)
        except OSError:
            if result.get('actionAttempted'):
                result.update(status='unknown', error={'code': 'execution-journal-write-failed',
                              'message': '动作回执无法持久保存；不会自动重试，请核对当前页面。'})
    if destination is not None:
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(destination, json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        except OSError:
            result.update(status='failed', error={'code': 'result-write-failed',
                          'message': '结果文件无法保存；已尝试的动作不会自动重试。'})
    return result
