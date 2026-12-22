"""Windows UIA visual highlight overlay, hover picker, tree explorer, and background runner."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import queue
import threading
import time
import tkinter as tk
from tkinter import simpledialog, ttk
from urllib.parse import urlsplit
import uuid

from control_forge.desktop.win_bg_driver import (
    UIABackgroundDriver,
    run_without_stealing_focus,
    win_jev_classify,
    win_target_url,
)
from control_forge.desktop.win_picker_input import WinAltRightClick, cursor_position, element_at_hit, hit_at, physical_coordinates, target_for_hit

user32 = ctypes.WinDLL("user32", use_last_error=True)
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
NO_ACTIVATE = 0x0010
SHOW_WINDOW = 0x0040
HOVER_POLL_SECONDS = 0.025
STATIONARY_REFRESH_SECONDS = 0.5
POINT_TIMEOUT_MS = 250
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
user32.SetWindowLongW.restype = wintypes.LONG
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL


class WinHighlightOverlay:
    """Click-through, non-focus-stealing green highlight border drawn over any Windows UIA control."""

    def __init__(self, master: tk.Misc):
        self._win = tk.Toplevel(master)
        self._win.withdraw()
        self._win.overrideredirect(True)
        self._win.attributes("-topmost", True)
        self._chroma = "#ff00ff"
        self._win.configure(bg=self._chroma)
        self._win.attributes("-transparentcolor", self._chroma)
        self._canvas = tk.Canvas(self._win, bg=self._chroma, highlightthickness=0, bd=0)
        self._canvas.pack(fill="both", expand=True)
        self._rect_id = self._canvas.create_rectangle(1, 1, 2, 2, outline="#10b981", width=3)
        self._canvas.bind("<Configure>", lambda event: self._canvas.coords(
            self._rect_id, 2, 2, event.width - 2, event.height - 2))
        self._win.update_idletasks()
        self._hwnd = int(self._win.tk.call("wm", "frame", self._win._w), 0)
        flags = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        style = user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(self._hwnd, GWL_EXSTYLE, style | flags)
        if user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE) & flags != flags:
            self._win.destroy()
            raise OSError("无法启用鼠标穿透的高亮边框。")
        self._position = None

    def show_rect(self, rect: dict | None):
        if not rect or rect.get("width", 0) <= 2 or rect.get("height", 0) <= 2:
            self.hide()
            return
        w = max(6, int(rect["width"]))
        h = max(6, int(rect["height"]))
        x = int(rect["left"])
        y = int(rect["top"])
        position = (x, y, w, h)
        if position != self._position:
            if self._position is None:
                self._win.deiconify()
                self._win.update_idletasks()
            with physical_coordinates():
                moved = user32.SetWindowPos(self._hwnd, ctypes.c_void_p(-1), *position, NO_ACTIVATE | SHOW_WINDOW)
            if moved:
                self._position = position
            else:
                self._win.withdraw()
                self._position = None

    def hide(self):
        if self._position is None:
            return
        self._position = None
        try:
            if self._win.winfo_exists():
                self._win.withdraw()
        except tk.TclError:
            pass

    def destroy(self):
        try:
            if self._win.winfo_exists():
                self._win.destroy()
        except tk.TclError:
            pass


def build_win_capture_card(win_target: dict, uia_info: dict, annotation: dict) -> dict:
    """Build a Workspace-compatible capture card for a Windows UIA control."""
    url = win_target.get("url") or win_target_url(win_target)
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or "/"
    jev = win_jev_classify(uia_info)
    ctype = uia_info.get("controlTypeName") or "Control"
    name = uia_info.get("name") or ""
    aid = uia_info.get("automationId") or ""
    cls = uia_info.get("className") or ""

    candidates = []
    if aid:
        candidates.append({"strategy": "uia", "value": f"automationId={aid}"})
    if name:
        candidates.append({"strategy": "uia", "value": f"controlType={ctype} & name={name}"})
    if cls:
        candidates.append({"strategy": "uia", "value": f"className={cls}"})
    if not candidates:
        candidates.append({"strategy": "uia", "value": f"controlType={ctype}"})

    rect = uia_info.get("rect") or {}
    now = datetime.now(timezone.utc).isoformat()
    return {
        "schemaVersion": 1,
        "captureId": f"cap-{uuid.uuid4().hex[:16]}",
        "createdAt": now,
        "page": {
            "url": url,
            "origin": origin,
            "path": path,
            "title": f"[{win_target.get('processName') or 'WinApp'}] {win_target.get('title') or ''}".strip(),
            "targetId": win_target.get("id") or f"hwnd-{win_target.get('hwnd', 0)}",
            "frameChain": [],
        },
        "control": {
            "mode": "win-uia",
            "tagName": ctype.lower(),
            "role": {"value": ctype, "source": uia_info.get("hitSource") or "windows-uia"},
            "name": annotation.get("name") or name or aid or ctype,
            "domNameHint": name,
            "nameSource": "win-uia-picker",
            "selectors": candidates,
            "locatorCandidates": candidates,
            "bounds": {
                "x": rect.get("left", 0),
                "y": rect.get("top", 0),
                "width": rect.get("width", 0),
                "height": rect.get("height", 0),
            },
            "window": {
                "hwnd": win_target.get("hwnd", 0),
                "pid": win_target.get("pid", 0),
                "processName": win_target.get("processName", ""),
                "title": win_target.get("title", ""),
                "className": win_target.get("className", ""),
            },
            "uia": {
                "name": name,
                "automationId": aid,
                "className": cls,
                "controlType": uia_info.get("controlType", 0),
                "controlTypeName": ctype,
                "isEnabled": bool(uia_info.get("isEnabled", True)),
                "sensitiveField": bool(uia_info.get("isPassword", False)),
                "nativeHwnd": int(uia_info.get("nativeHwnd", 0)),
                "supportedPatterns": list(uia_info.get("supportedPatterns") or []),
                "backgroundCapable": bool(uia_info.get("backgroundCapable", False)),
            },
            "jev": jev,
        },
        "annotation": {
            "name": (annotation.get("name") or name or aid or ctype)[:120],
            "description": (annotation.get("description") or jev["purpose"])[:1500],
            "expectedResult": (annotation.get("expectedResult") or jev["expectedResult"])[:500],
        },
        "validation": {
            "status": "draft",
            "runtimeValidation": "unvalidated",
            "capturedAt": now,
            "uniqueCandidateCount": 0,
            "note": "由 Windows UIA 采集器记录（支持后台 Pattern 探测与 Win-JEV 分类）。",
        },
    }


class WinCaptureWindow:
    """Desktop-wide hover and annotation with an optional control tree for one window."""

    def __init__(self, master: tk.Misc, target: dict | None, *,
                 on_save, on_close, get_block_sensitive, on_status):
        self.master = master
        self.target = dict(target) if target else None
        self.on_save = on_save
        self.on_close_cb = on_close
        self.get_block_sensitive = get_block_sensitive
        self.on_status = on_status
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._pick_inflight = threading.Event()
        self._pick_requests = queue.Queue(maxsize=1)
        self._events: queue.Queue = queue.Queue()
        self._controls: list[dict] = []
        self._filtered: list[dict] = []
        self._preview: dict | None = None
        self._hovered: dict | None = None
        self._hover_enabled = tk.BooleanVar(value=True)
        self._show_hover_highlight = True
        self._bg_only = tk.BooleanVar(value=False)
        self._filter_text = tk.StringVar(value="")
        self._live_var = tk.StringVar(value="将鼠标移到其他应用的控件上，按 Alt＋右键标注。")
        self._test_status = tk.StringVar(value="选中列表中的控件可点「后台试跑」，实测不抢焦点、不移动鼠标。")
        self._closed = False
        self._dialog = None

        self.overlay = WinHighlightOverlay(master)
        self.win = tk.Toplevel(master)
        self.win.withdraw()
        proc = (self.target or {}).get("processName") or "Windows 应用"
        title = (self.target or {}).get("title") or ""
        self.win.title(f"Windows UIA 采集 · [{proc}] {title[:36]}")
        self.win.geometry("720x500")
        self.win.minsize(620, 420)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build_ui()

        try:
            self._mouse = WinAltRightClick(self._request_pick, self._can_pick)
        except OSError:
            self.overlay.destroy()
            self.win.destroy()
            raise
        self._poll_thread = threading.Thread(target=self._hover_worker, name="win-uia-hover", daemon=True)
        self._poll_thread.start()
        self._drain_job = self.win.after(25, self._drain)
        if self.target:
            self.win.deiconify()
            self.scan_controls()

    def _build_ui(self):
        body = ttk.Frame(self.win, padding=10)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)

        top = ttk.Frame(body)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Checkbutton(top, text="跟随鼠标拾取", variable=self._hover_enabled, command=self._toggle_hover).pack(side="left")
        ttk.Button(top, text="扫描窗口控件树", command=self.scan_controls).pack(side="left", padx=(10, 0))
        ttk.Checkbutton(top, text="仅看支持后台 Pattern", variable=self._bg_only, command=self._apply_filter).pack(side="left", padx=(10, 0))
        ttk.Label(top, text="筛选").pack(side="left", padx=(12, 4))
        ent = ttk.Entry(top, textvariable=self._filter_text, width=18)
        ent.pack(side="left", fill="x", expand=True)
        self._filter_text.trace_add("write", lambda *_: self._apply_filter())

        live_box = ttk.Label(body, textvariable=self._live_var, foreground="#087b6b", wraplength=680, justify="left")
        live_box.grid(row=1, column=0, sticky="ew", pady=(6, 6))

        tree_frame = ttk.Frame(body)
        tree_frame.grid(row=2, column=0, sticky="nsew")
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)

        cols = ("type", "name", "aid", "jev", "bg")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("type", text="控件类型")
        self.tree.heading("name", text="名称")
        self.tree.heading("aid", text="AutomationId")
        self.tree.heading("jev", text="Win-JEV 分类")
        self.tree.heading("bg", text="后台可执行能力")
        self.tree.column("type", width=95, anchor="w")
        self.tree.column("name", width=180, anchor="w")
        self.tree.column("aid", width=115, anchor="w")
        self.tree.column("jev", width=120, anchor="w")
        self.tree.column("bg", width=165, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")

        ysb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        ysb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_select())
        self.tree.bind("<Double-1>", lambda _e: self.annotate_selected())

        status_lbl = ttk.Label(body, textvariable=self._test_status, foreground="#526780", wraplength=680, justify="left")
        status_lbl.grid(row=3, column=0, sticky="ew", pady=(6, 6))

        actions = ttk.Frame(body)
        actions.grid(row=4, column=0, sticky="ew")
        ttk.Button(actions, text="标注并保存选中控件", style="Primary.TButton", command=self.annotate_selected).pack(side="left")
        ttk.Button(actions, text="后台试跑（不抢焦点）", command=self.test_selected_background).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="关闭 Windows 采集", command=self.close).pack(side="right")

    def _toggle_hover(self):
        if self._hover_enabled.get():
            self._paused.clear()
        else:
            self._paused.set()
        self.overlay.hide()

    def set_hover_highlight(self, enabled):
        self._show_hover_highlight = enabled
        if not enabled:
            self.overlay.hide()

    def _can_pick(self):
        return not (self._stop.is_set() or self._pick_inflight.is_set())

    def _request_pick(self, hit):
        if not self._can_pick():
            return False
        self._pick_inflight.set()
        self._pick_requests.put_nowait(hit)
        return True

    def _hover_worker(self):
        try:
            with UIABackgroundDriver(point_timeout_ms=POINT_TIMEOUT_MS) as uia:
                last_point = None
                last_root = None
                refresh_at = 0.0
                while not self._stop.is_set():
                    try:
                        hit = self._pick_requests.get(timeout=HOVER_POLL_SECONDS)
                    except queue.Empty:
                        hit = None
                    if hit is not None and not self._stop.is_set():
                        current = hit_at(hit.x, hit.y)
                        item = element_at_hit(uia, hit) if current == hit else None
                        self._events.put(("picked", (target_for_hit(hit), item) if item else None))
                    point = cursor_position() if self._can_pick() and not self._paused.is_set() else None
                    now = time.monotonic()
                    if point is None:
                        self._preview = last_point = last_root = None
                        continue
                    if point == last_point and now < refresh_at:
                        continue
                    last_point = point
                    refresh_at = now + STATIONARY_REFRESH_SECONDS
                    cursor = hit_at(*point)
                    root = cursor.root if cursor else None
                    if root != last_root:
                        self._preview = None
                        last_root = root
                    candidate = element_at_hit(uia, cursor, preview=True) if cursor else None
                    live_point = cursor_position() if self._can_pick() and not self._paused.is_set() else None
                    rect = candidate["rect"] if candidate else None
                    if (live_point and rect and rect["left"] <= live_point[0] < rect["right"]
                            and rect["top"] <= live_point[1] < rect["bottom"]):
                        self._preview = candidate
                    else:
                        self._preview = None
        except Exception as error:
            self._events.put(("input-error", f"桌面拾取已停止：{error}"))

    def scan_controls(self):
        self._test_status.set("正在后台扫描目标窗口的 UIA 控件树（不抢焦点）…")
        hwnd = int(self.target.get("hwnd", 0))

        def work():
            try:
                with UIABackgroundDriver() as uia:
                    audit = run_without_stealing_focus(lambda: uia.inspect_window(hwnd))
                self._events.put(("scan-result", audit))
            except Exception as err:
                self._events.put(("error", f"扫描控件树失败：{err}"))

        threading.Thread(target=work, daemon=True).start()

    def _apply_filter(self):
        kw = self._filter_text.get().strip().lower()
        bg_only = self._bg_only.get()
        self._filtered = []
        for item in self._controls:
            if bg_only and not item.get("backgroundCapable"):
                continue
            jev = win_jev_classify(item)
            hay = f"{item.get('controlTypeName','')} {item.get('name','')} {item.get('automationId','')} {jev['label']}".lower()
            if kw and kw not in hay:
                continue
            self._filtered.append(item)
        self.tree.delete(*self.tree.get_children())
        for idx, item in enumerate(self._filtered):
            jev = win_jev_classify(item)
            pats = "/".join(item.get("supportedPatterns") or [])
            bg_text = f"✅ 后台:{pats}" if pats else "仅只读/前台"
            self.tree.insert("", "end", iid=str(idx), values=(
                item.get("controlTypeName", ""),
                (item.get("name") or "")[:40],
                (item.get("automationId") or "")[:28],
                jev["label"],
                bg_text,
            ))

    def _selected_item(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            return None
        idx = int(sel[0])
        return self._filtered[idx] if 0 <= idx < len(self._filtered) else None

    def _on_tree_select(self):
        item = self._selected_item()
        if item and self._show_hover_highlight and not self._hover_enabled.get():
            self.overlay.show_rect(item.get("rect"))

    def annotate_selected(self):
        item = self._selected_item()
        if not item:
            self._test_status.set("请先选中列表里的控件，或悬停在控件上按 Alt＋右键。")
            return
        if not self._pick_inflight.is_set():
            self._pick_inflight.set()
            self._open_annotate_dialog(self.target, item)

    def _open_annotate_dialog(self, target: dict, item: dict):
        jev = win_jev_classify(item)
        if self.get_block_sensitive() and (item.get("isPassword") or jev["kind"] == "password_input"):
            self._pick_inflight.clear()
            self.on_status("已跳过密码或凭据输入框。")
            return

        self.overlay.hide()
        dlg = tk.Toplevel(self.master)
        self._dialog = dlg
        dlg.title("标注 Windows 控件")
        dlg.resizable(False, False)
        dlg.attributes("-topmost", True)
        body = ttk.Frame(dlg, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)

        summary = f"{target.get('processName') or 'Windows 应用'} · [{item.get('controlTypeName')}] {item.get('name') or '(无名称)'}"
        ttk.Label(body, text=summary, foreground="#087b6b", wraplength=420, justify="left").grid(row=0, column=0, sticky="ew", pady=(0, 8))

        name_var = tk.StringVar(value=(item.get("name") or item.get("automationId") or item.get("controlTypeName") or "控件")[:120])
        ttk.Label(body, text="控件名称").grid(row=1, column=0, sticky="w")
        ttk.Entry(body, textvariable=name_var, width=50).grid(row=2, column=0, sticky="ew", pady=(2, 6))

        ttk.Label(body, text="这个控件是做什么的？（已预填 Win-JEV 建议，可直接修改）").grid(row=3, column=0, sticky="w")
        desc = tk.Text(body, height=3, width=50, wrap="word")
        desc.insert("1.0", jev["purpose"])
        desc.grid(row=4, column=0, sticky="ew", pady=(2, 6))

        res_var = tk.StringVar(value=jev["expectedResult"])
        ttk.Label(body, text="预期结果").grid(row=5, column=0, sticky="w")
        ttk.Entry(body, textvariable=res_var, width=50).grid(row=6, column=0, sticky="ew", pady=(2, 8))

        footer = ttk.Frame(body)
        footer.grid(row=7, column=0, sticky="ew")
        error_var = tk.StringVar()
        ttk.Label(body, textvariable=error_var, foreground="#b42318", wraplength=420).grid(row=8, column=0, sticky="w")
        saving = False
        capture_id = None

        def cancel(_event=None):
            if not saving:
                dlg.destroy()
            return "break"

        def closed(event):
            if event.widget is dlg:
                self._dialog = None
                self._pick_inflight.clear()

        def saved(error):
            nonlocal saving
            if self._dialog is not dlg:
                return
            saving = False
            if error:
                error_var.set(error)
                save_button.configure(state="normal")
                cancel_button.configure(state="normal")
            else:
                dlg.destroy()

        def save():
            nonlocal saving, capture_id
            if saving:
                return
            description = desc.get("1.0", "end-1c").strip()
            if not description:
                error_var.set("请填写控件用途。")
                return
            card = build_win_capture_card(target, item, {
                "name": name_var.get().strip(),
                "description": description,
                "expectedResult": res_var.get().strip(),
            })
            capture_id = capture_id or card["captureId"]
            card["captureId"] = capture_id
            saving = True
            error_var.set("")
            save_button.configure(state="disabled")
            cancel_button.configure(state="disabled")
            self.on_save(card, saved)

        cancel_button = ttk.Button(footer, text="取消", command=cancel)
        cancel_button.pack(side="right")
        save_button = ttk.Button(footer, text="保存控件卡", style="Primary.TButton", command=save)
        save_button.pack(side="right", padx=(0, 6))
        dlg.protocol("WM_DELETE_WINDOW", cancel)
        dlg.bind("<Escape>", cancel)
        dlg.bind("<Destroy>", closed)
        dlg.grab_set()
        desc.focus_force()

    def test_selected_background(self):
        item = self._selected_item()
        if not item:
            self._test_status.set("请先在控件树中选中一个支持后台 Pattern 的控件。")
            return
        pats = item.get("supportedPatterns") or []
        if not pats:
            self._test_status.set("该控件未暴露 Invoke/Value/Toggle Pattern，不支持纯后台写操作（仅支持读取属性）。")
            return
        hwnd = int(self.target.get("hwnd", 0))
        selector = {}
        if item.get("automationId"):
            selector["automation_id"] = item["automationId"]
        elif item.get("name"):
            selector["name"] = item["name"]
            selector["control_type"] = item["controlTypeName"]
        else:
            self._test_status.set("该控件缺少 AutomationId 和 Name，无法精确定位试跑。")
            return

        write_text = None
        if "Value" in pats:
            write_text = simpledialog.askstring(
                "后台试跑 · ValuePattern",
                "留空则仅执行【后台读取】；输入文本则执行【后台写入】（不抢焦点）：",
                parent=self.win,
            )
            if write_text is None:
                return

        self._test_status.set("正在后台执行（不抢焦点）…")

        def run():
            try:
                with UIABackgroundDriver() as uia:
                    if "Value" in pats:
                        if write_text == "":
                            audit = run_without_stealing_focus(lambda: uia.get_value(hwnd, **selector))
                            msg = f"后台读取 Value={audit['result']!r}"
                        else:
                            audit = run_without_stealing_focus(lambda: uia.set_value(hwnd, write_text, **selector))
                            msg = f"后台写入 Value={write_text!r}"
                    elif "Toggle" in pats:
                        audit = run_without_stealing_focus(lambda: uia.toggle(hwnd, **selector))
                        msg = f"后台切换 ToggleState={audit['result']}"
                    else:
                        audit = run_without_stealing_focus(lambda: uia.invoke(hwnd, **selector))
                        msg = f"后台触发 Invoke({item.get('name') or item.get('automationId')})"
                guard = "未抢焦点 · 未移动鼠标" if (not audit["focusStolen"] and not audit["mouseMoved"]) else f"注意：focusStolen={audit['focusStolen']}, mouseMoved={audit['mouseMoved']}"
                self._events.put(("bg-test", f"✅ {msg}（{guard}）"))
            except Exception as err:
                self._events.put(("error", f"后台试跑失败：{err}"))

        threading.Thread(target=run, daemon=True).start()

    def _drain(self):
        self._drain_job = None
        if self._closed:
            return
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "picked":
                if payload:
                    self._open_annotate_dialog(*payload)
                else:
                    self._pick_inflight.clear()
                    self.on_status("按下时的控件已不可用，请重新悬停后标注。")
            elif kind == "scan-result":
                self._controls = payload["result"]
                bg_cnt = sum(1 for c in self._controls if c.get("backgroundCapable"))
                guard = "未抢焦点" if not payload["focusStolen"] else "焦点变化"
                self._test_status.set(f"扫描完成：共 {len(self._controls)} 个 UIA 控件，其中 {bg_cnt} 个支持后台 Pattern（{guard}）。")
                self._apply_filter()
            elif kind == "bg-test":
                self._test_status.set(payload)
            elif kind == "error":
                self._test_status.set(payload)
            elif kind == "input-error":
                self.close()
                self.on_status(payload)
                return
        if not self._paused.is_set():
            preview = self._preview if self._can_pick() else None
            if preview and self._show_hover_highlight:
                self.overlay.show_rect(preview["rect"])
                if self.target and preview != self._hovered:
                    self._live_var.set(
                        f"悬停：[{preview.get('controlTypeName')}] {preview.get('name') or '(无名)'} · Alt＋右键标注"
                    )
            else:
                self.overlay.hide()
            self._hovered = preview
        self._drain_job = self.win.after(25, self._drain)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        self._mouse.close()
        if self._drain_job is not None:
            self.win.after_cancel(self._drain_job)
            self._drain_job = None
        if self._dialog is not None:
            self._dialog.destroy()
        self.overlay.destroy()
        try:
            if self.win.winfo_exists():
                self.win.destroy()
        except tk.TclError:
            pass
        if self.on_close_cb:
            self.on_close_cb()
