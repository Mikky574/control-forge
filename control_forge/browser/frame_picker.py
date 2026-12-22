"""Route frame-picker events within the selected page's CDP connection."""
from __future__ import annotations

from dataclasses import dataclass
import json
import threading
from urllib.parse import urlsplit

from control_forge.browser.cdp_client import CDPError
from control_forge.workspace import safe_url


WORLD = 'control-forge-frame-picker'
FRAME_BINDING = '__controlForgeFrameSave'
_AUTO_ATTACH = {'autoAttach':True, 'waitForDebuggerOnStart':False, 'flatten':True,
                'filter':[{'type':'iframe'}, {'exclude':True}]}
_OWNER_SELECTOR = """function () {
    const tag = this.localName;
    if (tag !== 'iframe' && tag !== 'frame') return null;
    const inDocument = selector => {
        const matches = this.ownerDocument.querySelectorAll(selector);
        return matches.length === 1 && matches[0] === this;
    };
    if (this.id) {
        const selector = tag + '#' + CSS.escape(this.id);
        if (inDocument(selector)) return {selector, source:'id'};
    }
    for (const name of ['data-testid', 'name', 'title']) {
        const value = this.getAttribute(name);
        if (!value || value.length > 120) continue;
        const selector = tag + '[' + name + '=' + CSS.escape(value) + ']';
        if (inDocument(selector)) return {selector, source:name};
    }
    return inDocument(tag) ? {selector:tag, source:'unique-tag'} : null;
}"""


@dataclass(frozen=True)
class FrameContext:
    session_id: str | None
    context_id: int
    frame_id: str
    url: str
    root_url: str


class FramePicker:
    def __init__(self, client):
        self.client = client
        self._lock = threading.RLock()
        self._source = None
        self._root = None
        self._include_root = False
        self._children = {}
        self._frames = {}
        self._contexts = {}
        self._scripts = {}

    def _call(self, method, params=None, session=None):
        if session is None:
            return self.client.call(method, params, timeout=2.5)
        return self.client.call(method, params, timeout=2.5, session_id=session)

    def _track_frame(self, frame, session, parent=None):
        frame_id = frame.get('id')
        if not frame_id:
            return
        previous = self._frames.get(frame_id, {})
        primary = not (session is None and previous.get('session') is not None)
        self._frames[frame_id] = {
            'parent':frame.get('parentId') or parent or previous.get('parent'),
            'session':session if primary else previous['session'],
            'url':safe_url(frame.get('url')) if primary else previous['url'],
        }

    def _read_tree(self, session):
        data = self._call('Page.getFrameTree', session=session).get('frameTree', {})
        def record(node, parent=None):
            frame = node.get('frame', {})
            self._track_frame(frame, session, parent)
            for child in node.get('childFrames', ()):
                record(child, frame.get('id'))
        with self._lock:
            record(data)

    def _register(self, session):
        with self._lock:
            if self._source is None or session in self._scripts:
                return
            self._call('Runtime.addBinding', {'name':FRAME_BINDING, 'executionContextName':WORLD}, session)
            result = self._call('Page.addScriptToEvaluateOnNewDocument', {
                'source':self._source, 'worldName':WORLD, 'runImmediately':True,
            }, session)
            self._scripts[session] = result['identifier']
            self._call('Target.setAutoAttach', _AUTO_ATTACH, session)

    def start(self, root_id, origin, picker_script, options):
        # Origin matching prevents preload from arming a different top-level site's embeds.
        if not root_id or not origin.startswith(('https://', 'http://')):
            return
        setup = '\n'.join(f'window.{key} = {json.dumps(value, ensure_ascii=False)};' for key,value in options.items())
        source = (
            '(() => { const owners = location.ancestorOrigins; '
            'if (window === top || !["http:","https:"].includes(location.protocol) || '
            f'owners[owners.length - 1] !== {json.dumps(origin)} || typeof window.{FRAME_BINDING} !== "function") return;\n'
            f'window.__CDP_PICKER_FRAME__ = true; window.__cdpControlPickerSave = window.{FRAME_BINDING};\n'
            + setup + '\n' + picker_script + '\n})()'
        )
        self._arm(root_id, source)

    def start_browser_page(self, root_id, picker_script, options):
        """Install in HTTP(S) documents of an authorized browser-wide recording."""
        setup = '\n'.join(f'window.{key} = {json.dumps(value, ensure_ascii=False)};' for key,value in options.items())
        source = f'''(() => {{
            const primary = window === top;
            const owners = location.ancestorOrigins;
            if (!["http:","https:"].includes(location.protocol) ||
                (!primary && !/^https?:\\/\\//.test(owners[owners.length - 1] || "")) ||
                typeof window.{FRAME_BINDING} !== "function") return;
            window.__CDP_PICKER_FRAME__ = !primary;
            window.__CDP_PICKER_BROWSER_EVENTS__ = true;
            window.__cdpControlPickerSave = window.{FRAME_BINDING};
            {setup}
            {picker_script}
            if (primary && !window.__cdpControlForgePresenceStop) {{
                const signal = () => window.{FRAME_BINDING}(JSON.stringify({{
                    _pickerForeground: document.visibilityState === "visible" && document.hasFocus()
                }}));
                document.addEventListener("visibilitychange", signal, true);
                window.addEventListener("focus", signal);
                window.addEventListener("blur", signal);
                window.__cdpControlForgePresenceStop = () => {{
                    document.removeEventListener("visibilitychange", signal, true);
                    window.removeEventListener("focus", signal);
                    window.removeEventListener("blur", signal);
                    delete window.__cdpControlForgePresenceStop;
                }};
                signal();
            }}
        }})()'''
        self._arm(root_id, source, include_root=True)

    def _arm(self, root_id, source, *, include_root=False):
        with self._lock:
            self._root = root_id
            self._source = source
            self._include_root = include_root
        self._read_tree(None)
        self._register(None)

    def forward(self, event):
        """Return a root event, an authenticated frame save, or None."""
        method, params, owner = event['method'], event.get('params',{}), event.get('sessionId')
        if method == 'Target.attachedToTarget':
            with self._lock:
                info, child = params.get('targetInfo',{}), params.get('sessionId')
                if (not self._source or info.get('type') != 'iframe' or not child or
                        (owner is not None and owner not in self._children)):
                    return None
                self._children[child] = owner
                self._track_frame({'id':info.get('targetId'),'url':info.get('url')}, child)
            try:
                self._call('Page.enable', session=child)
                self._call('Runtime.enable', session=child)
                self._read_tree(child)
                self._register(child)
            except CDPError:
                pass  # A short-lived child may detach during setup.
            return None

        with self._lock:
            if owner is not None and owner not in self._children:
                return None
            if method == 'Target.detachedFromTarget':
                child = params.get('sessionId')
                if child in self._children:
                    self._children.pop(child)
                    self._scripts.pop(child, None)
                    for key in tuple(self._contexts):
                        if key[0] == child:
                            self._contexts.pop(key)
                    return None
            if method == 'Page.frameAttached':
                data = self._frames.setdefault(params.get('frameId'), {})
                data.setdefault('parent', params.get('parentFrameId'))
                data.setdefault('session', owner)
                data.setdefault('url', '')
            elif method == 'Page.frameNavigated':
                self._track_frame(params.get('frame',{}), owner)
            elif method == 'Page.navigatedWithinDocument':
                frame_id=params.get('frameId')
                if frame_id in self._frames:
                    self._track_frame({'id':frame_id,'url':params.get('url')},owner)
            elif method == 'Page.frameDetached' and params.get('reason') != 'swap':
                frame_id = params.get('frameId')
                self._frames.pop(frame_id, None)
                for key, value in tuple(self._contexts.items()):
                    if value == frame_id:
                        self._contexts.pop(key)
            elif method == 'Runtime.executionContextCreated':
                context = params.get('context',{})
                frame = context.get('auxData',{}).get('frameId')
                if self._source and context.get('name') == WORLD and frame and (self._include_root or frame != self._root):
                    self._contexts[(owner, context['id'])] = frame
            elif method == 'Runtime.executionContextDestroyed':
                self._contexts.pop((owner, params.get('executionContextId')), None)
            elif method == 'Runtime.executionContextsCleared':
                for key in tuple(self._contexts):
                    if key[0] == owner:
                        self._contexts.pop(key)
            elif method == 'Runtime.bindingCalled' and params.get('name') == FRAME_BINDING:
                context_id = params.get('executionContextId')
                frame_id = self._contexts.get((owner,context_id))
                if not self._source or not frame_id:
                    return None
                # Chrome supplies the world identity. Payload fields cannot select a frame.
                ref = FrameContext(owner,context_id,frame_id,self._frames.get(frame_id,{}).get('url',''),
                                   self._frames.get(self._root,{}).get('url',''))
                return {**event,'_pickerContext':ref,'_pickerFrame':None if frame_id == self._root else ref,
                        'params':{**params,'name':'__cdpControlPickerSave'}}
        return event if owner is None else None

    def describe(self, ref):
        with self._lock:
            frames = {key:dict(value) for key,value in self._frames.items()}
            root = self._root
        frame_id = ref.frame_id
        chain = []
        while frame_id != root and len(chain) < 12:
            current = frames.get(frame_id,{})
            parent_id = current.get('parent')
            parent = frames.get(parent_id)
            url = ref.url if frame_id == ref.frame_id and ref.url else current.get('url','')
            origin = urlsplit(url)
            if parent is None or origin.scheme not in {'http','https'} or not origin.hostname:
                raise ValueError('无法确认 iframe 所属页面与来源，请在加载完成后重新标注。')
            descriptor = {'origin':f'{origin.scheme}://{origin.netloc}', 'path':origin.path or '/'}
            sid = parent.get('session')
            try:
                node = self._call('DOM.getFrameOwner',{'frameId':frame_id},sid)
                obj = self._call('DOM.resolveNode',{'backendNodeId':node['backendNodeId']},sid)['object']['objectId']
                try:
                    result = self._call('Runtime.callFunctionOn',{
                        'objectId':obj, 'functionDeclaration':_OWNER_SELECTOR, 'returnByValue':True,
                    },sid)
                    candidate = result.get('result',{}).get('value')
                    if candidate:
                        descriptor.update(candidate)
                finally:
                    self._call('Runtime.releaseObject',{'objectId':obj},sid)
            except (CDPError,KeyError):
                pass  # Preserve the observed scope, without inventing a stable locator.
            chain.append(descriptor)
            frame_id = parent_id
        if frame_id != root or not chain:
            raise ValueError('iframe 的父层级无法确认。')
        return list(reversed(chain))

    def evaluate(self, expression):
        with self._lock:
            contexts = tuple(self._contexts)
        for session, context in contexts:
            try:
                self._call('Runtime.evaluate',{'expression':expression,'contextId':context},session)
            except CDPError:
                pass

    def quiesce(self, disable):
        """Remove preloads and disable handlers while queued binding events still resolve."""
        with self._lock:
            scripts = self._scripts.copy()
            self._scripts.clear()
        for session, script in scripts.items():
            try:
                self._call('Page.removeScriptToEvaluateOnNewDocument',{'identifier':script},session)
            except CDPError:
                pass
        self.evaluate(disable)

    def stop(self, disable):
        with self._lock:
            self._source = None
            scripts = tuple(self._scripts)
        self.quiesce(disable)
        for session in reversed(scripts):
            try:
                self._call('Target.setAutoAttach',{'autoAttach':False,'waitForDebuggerOnStart':False,'flatten':True},session)
            except CDPError:
                pass
        with self._lock:
            self._contexts.clear()
            self._children.clear()
            self._frames.clear()
