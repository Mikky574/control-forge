"""Persistent user-facing handoff receipts, separate from browser status.

This is UI state only. The backend's content identity and workspace lock remain
the authority for preventing a second model submission.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import time

from control_forge.workspace import atomic_write, sanitize_text


class SendFeedback:
    def __init__(self, clock=time.monotonic, receipt_path=None):
        self.clock = clock
        self.receipt_path = Path(receipt_path) if receipt_path else None
        self.receipts = {}
        self._active_runs = {}
        self.active = False
        self.revision = self.current_revision = None
        self.started = None
        self.phase = 'idle'
        self.message = '发送后，进度和结果会一直显示在这里。'
        self.result = {}
        self.completed_at = None
        self.elapsed_finished = 0
        self._native_persisted_session = None
        self._persisted_native_sessions = {}
        self._load()

    def _load(self):
        if not self.receipt_path or not self.receipt_path.is_file():
            return
        try:
            if self.receipt_path.stat().st_size > 262144:
                return
            payload = json.loads(self.receipt_path.read_text(encoding='utf-8'))
            if payload.get('schemaVersion') != 1 or not isinstance(payload.get('receipts'), dict):
                return
            for revision, receipt in payload['receipts'].items():
                if (isinstance(revision, str) and re.fullmatch(r'[a-f0-9]{64}', revision)
                        and isinstance(receipt, dict) and isinstance(receipt.get('result'), dict)
                        and isinstance(receipt.get('message'), str)
                        and isinstance(receipt.get('elapsed', 0), int) and receipt.get('elapsed', 0) >= 0
                        and (receipt.get('completedAt') is None or isinstance(receipt.get('completedAt'), str))
                        and receipt.get('phase') in {'registered', 'duplicate', 'unknown', 'index_failed', 'native-processing', 'native-completed', 'native-failed'}):
                    result = receipt['result']
                    if receipt['phase'] in {'registered', 'duplicate'} and not self._registered(result):
                        continue
                    if receipt['phase'] == 'native-processing' and not self._native_accepted(result):
                        continue
                    if receipt['phase'] == 'native-completed' and not self._native_completed(result):
                        continue
                    if receipt['phase'] == 'native-failed' and not (self._native_accepted(result) and result.get('nativeTerminal') is True):
                        continue
                    self.receipts[revision] = receipt
                    if self._native_accepted(result):
                        self._persisted_native_sessions[revision] = result['sessionId']
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # The backend still checks its original journal before send.

    def _persist(self):
        if not self.receipt_path:
            return
        self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
        recent = dict(list(self.receipts.items())[-80:])
        atomic_write(self.receipt_path, json.dumps({'schemaVersion': 1, 'receipts': recent},
                                                   ensure_ascii=False, indent=2) + '\n')

    def _run_detached(self, run):
        result = run['result']
        return (self._native_accepted(result)
                and run.get('persistedSession') == result['sessionId'])

    def _blocking_run(self):
        for run in self._active_runs.values():
            if not self._run_detached(run):
                return run
        return None

    def has_blocking_active(self):
        return self._blocking_run() is not None

    def _resolve_run(self, revision=None):
        if revision is not None:
            return self._active_runs.get(revision)
        if self.revision in self._active_runs:
            return self._active_runs[self.revision]
        blocking = self._blocking_run()
        if blocking is not None:
            return blocking
        if len(self._active_runs) == 1:
            return next(iter(self._active_runs.values()))
        return None

    def _sync_view_fields(self):
        """Project the selected (or blocking) run/receipt onto legacy fields."""
        blocking = self._blocking_run()
        run = blocking if blocking is not None else self._active_runs.get(self.current_revision)
        self.active = bool(self._active_runs)
        if run is not None:
            self.revision = run['revision']
            self.phase = run['phase']
            self.message = run['message']
            self.result = run['result']
            self.started = run['started']
            self.completed_at = None
            self.elapsed_finished = 0
            self._native_persisted_session = run.get('persistedSession')
            return
        receipt = self.receipts.get(self.current_revision)
        if receipt:
            self.revision = self.current_revision
            self.phase = receipt['phase']
            self.message = receipt['message']
            self.result = receipt['result']
            self.completed_at = receipt.get('completedAt')
            self.elapsed_finished = max(0, int(receipt.get('elapsed') or 0))
            self.started = None
            if self._native_accepted(self.result) and self._persisted_native_sessions.get(self.current_revision) == self.result['sessionId']:
                self._native_persisted_session = self.result['sessionId']
            else:
                self._native_persisted_session = None
        elif self.current_revision != self.revision:
            self.phase, self.message, self.result = 'idle', '本页标注尚未发送。', {}
            self.completed_at = self.started = None
            self.elapsed_finished = 0
            self._native_persisted_session = None

    def select(self, revision):
        self.current_revision = revision
        if self._blocking_run() is not None:
            return
        self._sync_view_fields()

    def can_send(self, revision):
        if revision is None or self.has_blocking_active() or revision in self._active_runs:
            return False
        receipt = self.receipts.get(revision)
        return not receipt or receipt['phase'] not in {'registered', 'duplicate', 'unknown', 'native-processing', 'native-completed', 'native-failed'}

    def begin(self, revision):
        if self.has_blocking_active() or revision in self._active_runs:
            return False
        self.select(revision)
        if not self.can_send(revision):
            return False
        run = {
            'revision': revision,
            'phase': 'preparing',
            'message': '正在合并控件资料，请稍候。',
            'started': self.clock(),
            'result': {},
            'persistedSession': None,
        }
        self._active_runs[revision] = run
        self.revision = revision
        self._sync_view_fields()
        return True

    def use_verified_revision(self, revision, *, old_revision=None):
        run = self._resolve_run(old_revision)
        if run is not None:
            if run['phase'] == 'preparing' and revision is not None:
                prev = run['revision']
                if prev != revision:
                    self._active_runs.pop(prev, None)
                    run['revision'] = revision
                    self._active_runs[revision] = run
                if self.current_revision == prev:
                    self.current_revision = revision
                self._sync_view_fields()
        else:
            self.select(revision)

    def progress(self, phase, message, details=None, *, revision=None):
        run = self._resolve_run(revision)
        if run is None:
            return
        run['phase'] = str(phase or 'running')
        run['message'] = sanitize_text(message or 'ZCode 正在处理，请等待。', 240)
        if isinstance(details, dict) and self._native_accepted(details):
            allowed = ('transport', 'nativeAccepted', 'sessionId', 'uiOpened', 'conversationTitle', 'requestId', 'operationId', 'captureCount', 'planStatus')
            run['result'].update({key: details[key] for key in allowed if key in details})
        if self._native_accepted(run['result']):
            run['phase'] = 'native-processing'
            prefix = '已在 ZCode 打开，可切过去继续；' if run['result'].get('uiOpened') is True else '已投递到 ZCode，尚未确认打开；'
            run['message'] = prefix + run['message']
            rev = run['revision']
            if rev is not None:
                elapsed = max(0, int(self.clock() - run['started'])) if run['started'] is not None else 0
                self.receipts[rev] = {'phase': 'native-processing', 'message': run['message'],
                                      'completedAt': None, 'elapsed': elapsed, 'result': dict(run['result'])}
                try:
                    self._persist()
                    if self.receipt_path is not None:
                        run['persistedSession'] = run['result']['sessionId']
                        self._persisted_native_sessions[rev] = run['result']['sessionId']
                except OSError:
                    run['message'] += ' 显示回执未保存；后台仍防止重复投递。'
        self._sync_view_fields()

    def can_detach_native(self, revision=None):
        if revision is not None:
            run = self._active_runs.get(revision)
            if run is not None:
                return self._run_detached(run)
            receipt = self.receipts.get(revision)
            return bool(receipt and self._native_accepted(receipt['result'])
                        and self._persisted_native_sessions.get(revision) == receipt['result']['sessionId'])
        if self._active_runs:
            return all(self._run_detached(run) for run in self._active_runs.values())
        return (self._native_accepted(self.result)
                and self._native_persisted_session == self.result['sessionId'])

    @staticmethod
    def _native_accepted(result):
        return (result.get('transport') == 'desktop-native-bridge' and result.get('nativeAccepted') is True
                and isinstance(result.get('sessionId'), str) and bool(result['sessionId'].strip()))

    @classmethod
    def _native_completed(cls, result):
        return (cls._native_accepted(result) and result.get('status') == 'completed'
                and result.get('nativeCompleted') is True and result.get('uiOpened') is True)

    @staticmethod
    def _registered(result):
        return (result.get('status') == 'registered' and result.get('indexRegistered') is True
                and result.get('transport') != 'desktop-native-bridge'
                and isinstance(result.get('sessionId'), str) and bool(result['sessionId'].strip()))

    def complete(self, result, *, revision=None):
        result = result if isinstance(result, dict) else {}
        run = self._resolve_run(revision)
        rev = run['revision'] if run is not None else (revision if revision is not None else self.revision)
        prior_result = run['result'] if run is not None else self.result
        started = run['started'] if run is not None else self.started
        previous_native = self._native_accepted(prior_result)
        if previous_native:
            result = {**prior_result, **result}
        registered = self._registered(result)
        elapsed_finished = max(0, int(self.clock() - started)) if started is not None else 0
        if run is not None:
            self._active_runs.pop(run['revision'], None)
        completed_at = datetime.now().astimezone().isoformat(timespec='seconds')
        allowed = ('status', 'indexRegistered', 'sessionId', 'requestId', 'journalPath',
                   'conversationTitle', 'captureCount', 'duplicate', 'responseSummary', 'submissionAttempted',
                   'transport', 'nativeAccepted', 'nativeCompleted', 'nativeTerminal', 'nativeOutcome', 'uiOpened', 'operationId', 'planStatus')
        clean_result = {key: result[key] for key in allowed if key in result}
        if self._native_completed(result):
            phase = 'native-completed'
            message = (('这份标注已在原 ZCode 对话处理，本次没有重新投递。' if result.get('duplicate') is True else
                        'ZCode 已完成本轮处理。')
                       + (' 可在已打开的对话继续。' if result.get('uiOpened') is True else ' 尚未确认打开，请切到原对话查看。'))
        elif self._native_accepted(result) and result.get('status') == 'failed' and result.get('nativeTerminal') is True:
            phase = 'native-failed'
            message = sanitize_text(result.get('message') or 'ZCode 本轮处理未完成，请查看原对话；这份标注不会重复发送。', 240)
        elif registered:
            duplicate = result.get('duplicate') is True
            phase = 'duplicate' if duplicate else 'registered'
            message = ('这份标注已经发送过，本次没有重复提交。请到原 ZCode 对话继续。' if duplicate else
                       'ZCode 已接收并回复，对话已登记。你可以到 ZCode 继续沟通。')
        elif result.get('status') == 'index_failed':
            phase = 'index_failed'
            message = 'ZCode 已处理，桌面对话登记待完成；再次点击只补登记，不重复发给模型。'
        elif result.get('status') == 'failed' and result.get('submissionAttempted') is not True and not previous_native and not self._native_accepted(result):
            phase = 'failed'
            message = sanitize_text(result.get('message') or '尚未提交成功，可以重试。', 240)
        else:
            phase = 'unknown'
            message = sanitize_text(result.get('message') or '发送结果尚未确认，请先检查原对话；这份内容不会再次提交。', 240)
        if rev is not None and phase != 'failed':
            self.receipts.pop(rev, None)
            self.receipts[rev] = {'phase': phase, 'message': message,
                                  'completedAt': completed_at, 'elapsed': elapsed_finished, 'result': clean_result}
            try:
                self._persist()
                if self.receipt_path is not None and self._native_accepted(clean_result):
                    self._persisted_native_sessions[rev] = clean_result['sessionId']
            except OSError:
                message += ' 本地显示回执未能保存；后台仍会检查重复内容。'
        if rev == self.current_revision or self.current_revision is None:
            self.revision = rev
            self.phase = phase
            self.message = message
            self.result = clean_result
            self.completed_at = completed_at
            self.elapsed_finished = elapsed_finished
            self.started = None
            self.active = bool(self._active_runs)
            if self._native_accepted(clean_result) and self._persisted_native_sessions.get(rev) == clean_result['sessionId']:
                self._native_persisted_session = clean_result['sessionId']
            else:
                self._native_persisted_session = None
        else:
            self._sync_view_fields()

    def fail(self, message, uncertain=False, *, revision=None):
        self.complete({'status': 'unknown' if uncertain else 'failed',
                       'submissionAttempted': bool(uncertain), 'message': sanitize_text(message, 240)},
                      revision=revision)

    def view(self):
        blocking = self._blocking_run()
        active_run = blocking if blocking is not None else self._active_runs.get(self.current_revision)
        view_active = active_run is not None
        if view_active:
            phase = active_run['phase']
            message = active_run['message']
            result = active_run['result']
            started = active_run['started']
            elapsed = max(0, int(self.clock() - started)) if started is not None else 0
            completed_at = None
        else:
            phase = self.phase
            message = self.message
            result = self.result
            elapsed = self.elapsed_finished
            completed_at = self.completed_at
        titles = {'idle': '等待发送', 'preparing': '准备发送', 'registered': '发送完成',
                  'duplicate': '已经发送过', 'failed': '发送未完成', 'unknown': '结果待确认',
                  'index_failed': '等待补登记', 'native-processing': 'ZCode 正在处理' if view_active else '已投递，进度待核对',
                  'native-completed': 'ZCode 本轮已完成', 'native-failed': 'ZCode 本轮未完成'}
        title = titles.get(phase, 'ZCode 处理中' if view_active else '发送状态')
        blocked = not self.can_send(self.current_revision)
        current_receipt = self.receipts.get(self.current_revision, {})
        current_phase = current_receipt.get('phase')
        button = ('正在处理…' if view_active and self._native_accepted(result) else
                  '正在发送…' if view_active else
                  '已交给 ZCode' if current_phase in {'native-processing', 'native-completed', 'native-failed'} else
                  '本页已发送' if current_phase in {'registered', 'duplicate'} else
                  '结果待确认' if current_phase == 'unknown' else
                  '补登记对话' if current_phase == 'index_failed' else '发给 ZCode')
        if not view_active and phase == 'native-processing':
            message = '上次已投递到 ZCode；请查看原对话的当前进度，这份标注不会重复发送。'
        plan = ''
        if self._native_accepted(result):
            plan = {'pending': '正在核对执行计划', 'observed': '已确认执行计划',
                    'unconfirmed': '执行计划未确认'}.get(result.get('planStatus'), '')
        other_active = sum(1 for rev in self._active_runs if rev != self.current_revision)
        return {'phase': phase, 'title': title, 'message': message, 'elapsed': elapsed,
                'active': view_active, 'blocked': blocked, 'buttonText': button,
                'plan': plan, 'backgroundActiveCount': other_active,
                'summary': sanitize_text(result.get('responseSummary') or '', 500),
                'completedAt': completed_at, 'result': result}
