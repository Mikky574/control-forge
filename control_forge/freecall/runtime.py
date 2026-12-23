"""One desktop owner. All capture transitions are serialized on the event queue."""
import json
import os
from pathlib import Path
from queue import Queue
import secrets
import shutil
import subprocess
import sys
import threading
import time

from control_forge.paths import RESOURCE_ROOT
from . import bridge
from .bridge import HOME, dump, worker
from .capture import Capture, LIMIT, public, verify, clean

SETTINGS = HOME / "preferences.json"
LIBRARY = HOME / "captures"


def preferences():
    if SETTINGS.exists():
        return json.loads(SETTINGS.read_text(encoding="utf8"))
    binding = Path.home() / ".zcode/cli/plugins/data/gpt-consult@zcode-consult-local/project.json"
    try:
        project = json.loads(binding.read_text(encoding="utf8"))["root"]
    except (KeyError, ValueError, OSError):
        project = ""
    try:
        prev = HOME.parent / "CDP-Control-Picker/settings.json"
        from urllib.parse import urlsplit
        url = json.loads(prev.read_text(encoding="utf8"))["cdpEndpoint"]
        port = urlsplit(url).port or 9222
    except (OSError, ValueError, KeyError):
        port = 9222
    return {"project": project, "port": port}


class Consult:
    def __init__(self, notify):
        self.notify = notify
        self.lock = threading.Lock()
        self.pending = {}
        self.proc = None

    def start(self, project):
        root = Path(project)
        node = shutil.which("node.exe")
        if not node or not root.is_absolute() or not (root / "gpt-consult/consult.mjs").is_file():
            raise ValueError()
        script = RESOURCE_ROOT / "control_forge/freecall/consult-host.mjs"
        self.proc = subprocess.Popen([node, str(script), str(root), str(HOME / "consult")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        worker(self.reader, self.proc)

    def reader(self, proc):
        try:
            for line in proc.stdout:
                event = json.loads(line)
                if event.get("seq"):
                    with self.lock:
                        reply = self.pending.get(event["seq"])
                    if reply:
                        reply.put(event.get("result") or {"error": event.get("error")})
                else:
                    self.notify(event)
        finally:
            with self.lock:
                for reply in self.pending.values():
                    reply.put({"error": "咨询服务已中断，请检查原任务。"})
            self.notify({"error": "咨询服务已退出，请检查项目路径和 Node.js。"})

    def send(self, project, event):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                self.start(project)
            self.proc.stdin.write((dump(event) + "\n").encode())
            self.proc.stdin.flush()

    def call(self, project, name, args, *, agent):
        seq, result = secrets.token_hex(10), Queue()
        with self.lock:
            self.pending[seq] = result
        try:
            self.send(project, dict(seq=seq, op="call", name=name, args=args, agent=agent))
            return result.get(timeout=32)
        finally:
            with self.lock:
                self.pending.pop(seq, None)

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Agent:
    def __init__(self, label):
        self.label = clean(label, 24) + " · " + secrets.token_hex(3)
        self.shared = None
        self.requests = set()

    def handle(self, host, name, args):
        bridge.validate(name, args)
        shared = self.shared
        if name == "freecall_status":
            return {"connection": self.label, "capture": shared["id"] if shared else None}
        if name in ("freecall_capture", "freecall_verify"):
            if not shared:
                return {"error": "尚无交接，请用户在 Freecall 选择这个连接。"}
            if name == "freecall_capture":
                return {**shared, "steps": [public(s) for s in shared["steps"]]}
            if args["capture"] != shared["id"] or args["index"] > len(shared["steps"]):
                return {"error": "采集编号或步骤不匹配。"}
            try:
                result = verify(shared["steps"][args["index"]-1])
            except Exception:
                result = "unavailable"
            return {"location": result}
        if name != "consult_gpt" and args["request_id"] not in self.requests:
            return {"error": "不是本连接的咨询。"}
        if name == "consult_result":
            args = {**args, "wait_seconds": 0}
        if name == "consult_followup":
            args = {"kind": "clarify", **args}
        result = host.consult.call(host.prefs["project"], name, args, agent=self.label)
        if result.get("request_id"):
            self.requests.add(result["request_id"])
        return result


class Desktop:
    def __init__(self, pid, output):
        self.pid, self.output = pid, output
        self.events = Queue()
        self.prefs = preferences()
        self.agents = {}
        self.job = None
        self.steps = []
        self.purpose = ""
        self.session = None
        self.phase = "idle"
        self.task = {}
        self.notice = "长按图标选择标控件或录步骤。"
        self.consult = Consult(lambda msg: self.events.put(("consult", msg)))

    def handle(self, conn):
        with conn:
            try:
                agent = Agent(bridge.read(conn)["label"])
                self.events.put(("join", agent))
                try:
                    while True:
                        msg = bridge.read(conn)
                        try:
                            data = agent.handle(self, msg["name"], msg["args"])
                        except Exception:
                            data = {"error": "请求未完成，检查 Freecall 设置及原任务，勿自动重发。"}
                        bridge.write(conn, data)
                finally:
                    self.events.put(("leave", agent))
            except (ValueError, OSError, EOFError, KeyError):
                pass

    @staticmethod
    def describe(index, step):
        fields = public(step)
        label = fields.get("name") or "未命名"
        title = f"{index:02}    {fields['action']}   ·   {label}"
        info = "   /   ".join(filter(None, (fields["source"], fields.get("app"), fields["role"],
                                         "子框架" if fields.get("frame") else "")))
        return "\n".join(filter(None, (title, info, fields.get("selector"), fields.get("automationId"),
                                         fields.get("purpose"))))

    def state(self):
        return dict(phase=self.phase, notice=self.notice, agents=list(self.agents), purpose=self.purpose,
                    rows=[self.describe(i, step) for i, step in enumerate(self.steps, 1)], task=self.task,
                    **self.prefs)

    def begin(self, multi):
        if self.phase != "idle":
            return
        self.session = secrets.token_hex(8)
        self.purpose = ""
        self.steps = []
        self.job = Capture(self.prefs["port"], multi, self.pid,
                           lambda *args: self.events.put(("capture", args)))
        self.phase = "starting"
        self.notice = "正在连接本机控件…"
        self.output(self.state())
        try:
            browser = self.job.start()
        except Exception:
            self.job.finish()
            self.job = None
            self.phase = "idle"
            self.notice = "录制需要已连接的 Chrome。请检查设置中的端口。" if multi else "无法启动控件拾取。"
            return
        self.phase = "record" if multi else "pick"
        self.deadline = time.monotonic() + (300 if multi else 90)
        if multi:
            self.notice = "已连接的网页 · 正常点击，轻点图标停止"
        else:
            self.notice = "Alt ＋ 右键标注 · " + ("桌面或网页" if browser else "仅桌面，浏览器未连接")

    def stop(self, discard=False):
        if self.job and self.phase not in ("closing", "discard"):
            self.phase = "discard" if discard else "closing"
            self.notice = "正在结束采集…"
            try:
                self.job.finish()
            finally:
                # Drain events delivered during the CDP shutdown barrier first.
                self.events.put(("capture", (self.job, "finished", None)))
        elif not self.job and discard:
            self.phase, self.steps = "idle", []
            self.notice = "已关闭本次采集。"

    def captured(self, job, kind, step):
        if job is not self.job:
            return
        if kind == "finished":
            if self.phase == "discard":
                self.steps.clear()
            self.job = None
            self.phase = "review" if self.steps else "idle"
            self.notice = "请检查全部字段，再保存或交接。" if self.steps else "已停止，没有保留控件。"
        elif kind == "step" and len(self.steps) < (LIMIT if job.multi else 1):
            self.steps.append(step)
            if not job.multi or len(self.steps) == LIMIT:
                self.stop()
        elif kind == "lost" and job.multi:
            self.stop()
        elif kind in ("warning", "lost", "miss"):
            self.notice = "部分控件无法读取，请检查目标或连接。"

    def load(self, file):
        path = Path(file).resolve()
        if path.parent != LIBRARY.resolve() or path.suffix != ".json" or path.stat().st_size > 256 * 1024:
            raise ValueError()
        bundle = json.loads(path.read_text(encoding="utf8"))
        rows = bundle["steps"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= LIMIT:
            raise ValueError()
        steps = []
        for item in rows:
            if item["source"] not in ("CDP", "Win") or item["action"] not in ("点击", "标注"):
                raise ValueError()
            step = {key: clean(item[key], 200) for key in
                    ("action", "source", "role", "app", "name", "selector", "automationId", "purpose")
                    if key in item}
            if not step.get("role"):
                raise ValueError()
            if step["source"] == "CDP":
                step["frame"] = item.get("frame") is True
            steps.append(step)
        self.purpose = clean(bundle.get("purpose"), 500)
        self.session = secrets.token_hex(8)
        self.steps, self.phase = steps, "review"
        self.notice = "这是本机记录，未保留窗口和网页连接。检查后可再次交接。"

    def action(self, event):
        op = event["op"]
        if op in ("single", "multi"):
            self.begin(op == "multi")
        elif op == "load" and self.phase == "idle":
            self.load(event["file"])
        elif op in ("stop", "cancel"):
            self.stop(op == "cancel")
        elif op in ("save", "share", "delete") and self.phase == "review":
            if op == "delete":
                index = event["index"]
                if 0 <= index < len(self.steps):
                    self.steps.pop(index)
                    self.session = secrets.token_hex(8)
                if not self.steps:
                    self.stop(True)
                return
            bundle = dict(id=self.session, purpose=clean(event.get("purpose"), 500),
                          steps=self.steps.copy(), status="unverified")
            if op == "share":
                agent = self.agents.get(event["agent"])
                if not agent:
                    self.notice = "请先连接并选择一个 Agent。"
                    return
                agent.shared = bundle
                self.notice = "已交给 " + agent.label + "，等待 Agent 读取。"
            else:
                LIBRARY.mkdir(parents=True, exist_ok=True)
                path = LIBRARY / (time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3) + ".json")
                with path.open("x", encoding="utf8") as output:
                    output.write(dump({**bundle, "steps": [public(s) for s in self.steps]}))
                self.notice = "已保存至本机。右键图标可打开记录目录。"
        elif op == "settings":
            port = int(event["port"])
            project = event["project"].strip()
            if not 1 <= port <= 65535 or project and not (
                    Path(project).is_absolute() and (Path(project) / "gpt-consult/consult.mjs").is_file()):
                raise ValueError()
            if project != self.prefs["project"] and self.consult.proc and self.consult.proc.poll() is None:
                self.notice = "咨询核心已加载，请退出重开后再修改项目路径。"
                return
            self.prefs = dict(port=port, project=project)
            SETTINGS.write_text(dump(self.prefs), encoding="utf8")
            self.notice = "设置已保存，下次采集生效。"
        elif op in ("prepare", "deny", "confirm"):
            self.consult.send(self.prefs["project"], dict(op=op, id=event["id"], revision=event["revision"]))

    def dispatch(self, kind, arg):
        if kind == "action":
            self.action(arg)
        elif kind == "capture":
            self.captured(*arg)
        elif kind == "join":
            self.agents[arg.label] = arg
        elif kind == "leave":
            self.agents.pop(arg.label, None)
        elif kind == "consult":
            if arg.get("kind") == "task":
                self.task = arg
            elif arg.get("error"):
                self.notice = arg["error"]

    def run(self):
        from queue import Empty
        HOME.mkdir(parents=True, exist_ok=True)
        LIBRARY.mkdir(exist_ok=True)
        ready = threading.Event()
        worker(bridge.serve, self.handle, ready)
        if not ready.wait(4):
            raise RuntimeError("IPC unavailable")

        def listen():
            try:
                for raw in sys.stdin.buffer:
                    self.events.put(("action", json.loads(raw)))
            finally:
                self.events.put(("exit", None))
        worker(listen)
        try:
            self.output(self.state())
            while True:
                try:
                    kind, arg = self.events.get(timeout=.25)
                except Empty:
                    if self.phase in ("pick", "record") and time.monotonic() >= self.deadline:
                        kind, arg = "action", {"op": "stop"}
                    else:
                        continue
                if kind == "exit":
                    break
                try:
                    self.dispatch(kind, arg)
                except Exception:
                    self.notice = "操作未完成，请检查本机设置或目标窗口。"
                self.output(self.state())
        finally:
            if self.job:
                self.job.finish()
            self.consult.close()
            bridge.FILE.unlink(missing_ok=True)
