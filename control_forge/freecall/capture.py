"""Short, explicitly armed captures. Only reviewable fields leave the machine."""
import json
import threading
from control_forge.browser.cdp_client import CDPClient

from control_forge.browser.browser_recording import BrowserRecording
from control_forge.desktop.win_bg_driver import UIABackgroundDriver, win_jev_classify, get_process_name
from control_forge.desktop.win_picker_input import WinAltRightClick, element_at_hit, hit_at
from control_forge.paths import RESOURCE_ROOT

SCRIPT = RESOURCE_ROOT / "control_forge/browser/page_picker.js"
LIMIT = 50


def clean(value, size=80):
    return " ".join(value.split())[:size] if isinstance(value, str) else ""


def web_step(raw, multi, frame):
    obj = json.loads(raw)
    ctrl = obj.get("control") or {}
    auto = ctrl.get("nameSource") == "jev-auto-capture"
    if auto and (not multi or ctrl.get("jev", {}).get("trigger") != "left-click"):
        return
    if ctrl.get("type") == "password" or not obj.get("ephemeral", {}).get("elementToken"):
        return
    tag = clean(ctrl.get("tagName"), 24)
    name = clean(ctrl.get("name")) if tag not in ("input", "textarea") else ""
    locators = ctrl.get("locatorCandidates") or []
    selector = next((c["value"] for c in locators if c.get("strategy") == "css"
                     and c.get("matchCount") == 1 and isinstance(c.get("value"), str)
                     and len(c["value"]) <= 180), "")
    return {"source": "CDP", "action": "点击" if auto else "标注", "role": tag,
            "name": name, "selector": selector, "frame": bool(frame),
            "purpose": "" if auto else clean(obj.get("annotation", {}).get("description"), 200)}


def win_step(hit):
    if hit_at(hit.x, hit.y) != hit:
        return
    with UIABackgroundDriver(point_timeout_ms=900) as driver:
        info = element_at_hit(driver, hit)
    if not info or info.get("isPassword") or win_jev_classify(info)["kind"] == "password_input":
        return
    role = clean(info.get("controlTypeName"))
    name = clean(info.get("name")) if role in {
        "Button", "MenuItem", "CheckBox", "RadioButton", "TabItem", "Hyperlink"
    } else ""
    return {"source": "Win", "action": "标注", "app": get_process_name(hit.pid), "_hit": hit,
            "role": role, "name": name, "automationId": clean(info.get("automationId"))}


class Capture:
    def __init__(self, port, multi, ui_pid, emit):
        self.port, self.multi, self.ui_pid, self.emit = port, multi, ui_pid, emit
        self.mouse = self.browser = None
        self.closed = False
        self.limit = threading.Lock()

    def pick(self, hit):
        if hit.pid == self.ui_pid or self.closed or not self.limit.acquire(False):
            return False

        def worker():
            try:
                result = win_step(hit)
                self.emit(self, "step" if result else "miss", result)
            except Exception:
                self.emit(self, "miss", None)
            finally:
                self.limit.release()
        threading.Thread(target=worker, daemon=True).start()
        return True

    def start(self):
        if not self.multi:
            self.mouse = WinAltRightClick(self.pick, lambda: not self.closed)
        options = {"__CDP_PICKER_" + key + "__": val for key, val in {
            "AUTO_ENABLE": True, "AUTO_JEV": self.multi, "JEV_CLICKS_ONLY": True,
            "RECORD_INPUT_INTENT": False, "HIDE_BANNER": True, "HOVER_HIGHLIGHT": True,
            "BLOCK_SENSITIVE": True}.items()}

        def save(raw, context, client, target, session, frame):
            step = web_step(raw, self.multi, frame)
            if step:
                step["_tab"] = (self.port, target["id"], target["url"])
                self.emit(self, "step", step)

        recorder = BrowserRecording("http://127.0.0.1:" + str(self.port),
                                    SCRIPT.read_text(encoding="utf8"), options,
                                    save=save, changed=lambda: None,
                                    error=lambda msg, disconnected=False: self.emit(
                                        self, "lost" if disconnected else "warning", None))
        try:
            recorder.start()
            self.browser = recorder
        except Exception:
            if self.multi:
                raise
        return bool(self.browser)

    def finish(self):
        self.closed = True
        if self.mouse:
            self.mouse.close()
        if self.browser:
            self.browser.finish()


def public(step):
    return {k: v for k, v in step.items() if not k.startswith("_")}


def verify(step):
    """Only report a match, never return new desktop contents to an agent."""
    if "_hit" in step:
        if not step.get("name") and not step.get("automationId"):
            return "unsupported"
        return "match" if win_step(step["_hit"]) == step else "changed"
    if not step.get("_tab") or step["frame"] or not step["selector"]:
        return "unsupported"
    port, identity, url = step["_tab"]
    with CDPClient("http://127.0.0.1:" + str(port)) as client:
        client.connect(identity)
        def current():
            return client.call("Page.getFrameTree")["frameTree"]["frame"]
        frame = current()
        if frame.get("url") != url:
            return "changed"
        root = client.call("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
        matches = client.call("DOM.querySelectorAll", {"nodeId": root, "selector": step["selector"]})
        valid = len(matches["nodeIds"]) == 1 and current().get("loaderId") == frame.get("loaderId")
        return "match" if valid else "changed"
