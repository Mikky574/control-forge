"""Event recording for the pages of one configured CDP browser."""
from __future__ import annotations

import json
import threading

from control_forge.browser.cdp_client import CDPClient, CDPError
from control_forge.browser.cross_tab_session import CrossTabSession, is_ordinary_http_url
from control_forge.browser.frame_picker import FramePicker, WORLD
from control_forge.workspace import safe_url


_PAGE_ATTACH = {"autoAttach":True,"waitForDebuggerOnStart":False,"flatten":True,
                "filter":[{"type":"page"},{"exclude":True}]}
_DISABLE = ("window.__cdpControlForgePresenceStop?.(); window.__CDP_PICKER_AUTO_ENABLE__ = false; "
            "window.__cdpControlPicker?.disable();")


class _Page:
    """Adapt one flattened page target (and its iframes) to FramePicker."""
    def __init__(self, client, session_id, target):
        self.client = client
        self.session_id = session_id
        self.target = dict(target)
        self.frames = FramePicker(self)
        self.root_id = None
        self.foreground = False

    def call(self, method, params=None, timeout=2.5, *, session_id=None):
        return self.client.call(method,params,timeout,session_id=session_id or self.session_id)

    @property
    def frame_picker(self):
        return self.frames


class BrowserRecording:
    def __init__(self, endpoint, picker_script, options, *, save, changed, error):
        self.endpoint = endpoint
        self._picker_script = picker_script
        self._options = dict(options)
        self._save = save
        self._changed = changed
        self._error = error
        self._client = CDPClient(endpoint,self._event)
        self._lock = threading.RLock()
        self._routes = {}
        self._pages = {}
        self._timeline = None
        self._settings_changed = False
        self._accepting = True

    def start(self):
        try:
            self._client.connect_browser()
            self._client.call("Target.setDiscoverTargets",{"discover":True},timeout=4)
            self._client.call("Target.setAutoAttach",_PAGE_ATTACH,timeout=4)
            self._client.call("Browser.getVersion",timeout=4)
            if not self._client.drain_events(timeout=18):
                raise CDPError("浏览器事件监听启动超时。")
        except Exception:
            self.finish()
            raise

    def snapshot(self):
        session = self._timeline
        return session.snapshot() if session is not None else None

    def set_preview(self, enabled):
        self._update_option("__CDP_PICKER_HOVER_HIGHLIGHT__",enabled)

    def set_sensitive_policy(self, enabled):
        self._update_option("__CDP_PICKER_BLOCK_SENSITIVE__",enabled)

    @staticmethod
    def _options_expression(highlight, block):
        return (f"window.__cdpControlPicker?.setHoverHighlight({json.dumps(highlight)}); "
                f'window.__cdpControlPicker?.setSecurityPolicy({json.dumps({"blockSensitive":block})});')

    def _update_option(self, name, enabled):
        with self._lock:
            if not self._accepting:
                return
            self._options[name] = bool(enabled)
            self._settings_changed = True
            pages = tuple(self._pages.values())
            expression = self._options_expression(self._options["__CDP_PICKER_HOVER_HIGHLIGHT__"],
                                                  self._options["__CDP_PICKER_BLOCK_SENSITIVE__"])
        for page in pages:
            page.frames.evaluate(expression)

    def _event(self, event):
        with self._lock:
            try:
                self._handle(event)
            except (RuntimeError,ValueError,KeyError,TypeError,OSError) as error:
                self._error("部分浏览器事件未能记录（" + type(error).__name__ + "）。")

    def _handle(self, event):
        method, params, owner = event["method"],event.get("params",{}),event.get("sessionId")
        if method == "CDP.disconnected":
            if self._accepting and not params.get("intentional"):
                self._error("Chrome 连接已断开。已保存的事件可以交接。", disconnected=True)
            return
        if method == "Target.attachedToTarget":
            if not self._accepting:
                return
            if owner is None:
                info,session_id = params.get("targetInfo",{}),params.get("sessionId")
                if info.get("type")=="page" and session_id and info.get("targetId") not in self._pages:
                    self._attach(session_id,info)
                return
            page = self._routes.get(owner)
            if page is not None and params.get("targetInfo",{}).get("type")=="iframe":
                self._routes[params["sessionId"]] = page
        if method == "Target.detachedFromTarget":
            page = self._routes.pop(params.get("sessionId"),None)
            if owner is None and page:
                self._close_page(page.target["targetId"])
                return
        if owner is None:
            if method == "Target.targetDestroyed":
                self._close_page(params.get("targetId"))
            elif method == "Target.targetInfoChanged":
                info = params.get("targetInfo",{})
                page = self._pages.get(info.get("targetId"))
                if page is not None:
                    page.target.update(info)
            return
        page = self._routes.get(owner)
        if page is None:
            return
        is_root = owner == page.session_id
        local_event = {key:value for key,value in event.items() if key!="sessionId"} if is_root else event
        forwarded = page.frames.forward(local_event)
        if forwarded is None:
            if self._settings_changed and method=="Runtime.executionContextCreated":
                self._apply_current_settings(page,owner,params.get("context",{}))
            return
        context = forwarded.get("_pickerContext")
        if context is not None:
            self._binding(page,context,forwarded.get("_pickerFrame"),forwarded["params"])
        elif is_root and method in {"Page.frameNavigated","Page.navigatedWithinDocument"}:
            self._navigate(page,method,params)
        elif self._settings_changed and method=="Runtime.executionContextCreated":
            self._apply_current_settings(page,owner,params.get("context",{}))

    def _attach(self, session_id, target):
        if not target.get("targetId"):
            return
        page = _Page(self._client,session_id,target)
        self._pages[target["targetId"]] = page
        self._routes[session_id] = page
        try:
            page.call("Page.enable")
            page.call("Runtime.enable")
            root = page.call("Page.getFrameTree")["frameTree"]["frame"]
            page.root_id = root["id"]
            page.target["url"] = root.get("url",page.target.get("url",""))
            page.frames.start_browser_page(page.root_id,self._picker_script,self._options)
        except CDPError:
            # Navigation or tab close can invalidate a session during attachment.
            if is_ordinary_http_url(page.target.get("url")):
                self._error("有 Chrome 页签在打开时尚未就绪。其余页签仍可采集。")

    def _apply_current_settings(self,page,owner,context):
        if context.get("name") != WORLD or not self._accepting:
            return
        expression = self._options_expression(self._options["__CDP_PICKER_HOVER_HIGHLIGHT__"],
                                              self._options["__CDP_PICKER_BLOCK_SENSITIVE__"])
        try:
            page.call("Runtime.evaluate",{"contextId":context["id"],"expression":expression},session_id=owner)
        except CDPError:
            pass

    def _close_page(self,target_id):
        page = self._pages.pop(target_id,None)
        if page:
            for key in [key for key,value in self._routes.items() if value is page]:
                self._routes.pop(key,None)
            if self._timeline:
                self._timeline.close_observed_tab(target_id)
                self._changed()

    def _navigate(self,page,method,params):
        frame = params.get("frame",params)
        if (frame.get("id") or frame.get("frameId")) != page.root_id:
            return
        url = frame.get("url")
        if not isinstance(url,str):
            return
        fragment=frame.get("urlFragment")
        page.target["url"] = url+fragment if isinstance(fragment,str) and "#" not in url else url
        if page.foreground and is_ordinary_http_url(url):
            self._observe(page,page.target["url"])

    def _observe(self, page, url):
        target=page.target
        target_id=target["targetId"]
        if self._timeline is None:
            self._timeline=CrossTabSession(target_id,url,target.get("title",""),jev_capture=True)
        else:
            previous=self._pages.get(self._timeline.active_target_id)
            if previous is not None and previous is not page:
                previous.foreground=False
            self._timeline.observe_tab(target_id,url,target.get("title",""),target.get("openerId"))
        page.foreground=True

    def _binding(self,page,context,frame,params):
        raw = params.get("payload")
        if not isinstance(raw,str) or len(raw)>100000 or not is_ordinary_http_url(context.root_url):
            return
        message = json.loads(raw)
        if not isinstance(message,dict):
            return
        current = page.target.get("url","")
        url = current if safe_url(current)==context.root_url else context.root_url
        if frame is None and isinstance(message.get("_pickerForeground"),bool):
            page.foreground=message["_pickerForeground"]
            if page.foreground:
                self._observe(page,url)
                self._changed()
        elif message.get("schemaVersion")==1:
            self._observe(page,url)
            target={"id":page.target["targetId"],"title":page.target.get("title",""),"url":url}
            self._save(raw,context.context_id,page,target,self._timeline,frame)

    def finish(self):
        """Disarm documents, then process already-received interactions before releasing CDP."""
        with self._lock:
            self._accepting = False
            pages=tuple(self._pages.values())
        try:
            for page in pages:
                page.frames.quiesce(_DISABLE)
            if self._client.connected:
                self._client.call("Browser.getVersion",timeout=4)
                if not self._client.drain_events():
                    self._error("Chrome 已停止采集，部分事件尚未确认。")
        except CDPError:
            pass
        finally:
            self._client.close()
        return self.snapshot()
