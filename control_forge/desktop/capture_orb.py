"""Shared floating capture controls for CDP and Windows UIA."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import tkinter as tk
from tkinter import ttk


class CaptureOrb:
    _GREEN = "#183b31"

    def __init__(self, root, scale, *, toggle_capture, toggle_highlight, select_mode,
                 launch_browser, open_settings, edit_annotation, submit, open_session, quit_app,
                 open_freecall=None):
        self._size = scale(46)
        self._gap = scale(10)
        self._panel_width = scale(264)
        self._drag = None
        self._moved = False
        self._state = None
        self._records = ()
        self._edit_allowed = False

        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.title("ControlForge 悬浮球")
        self.window.protocol("WM_DELETE_WINDOW", quit_app)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        canvas = tk.Canvas(self.window, bg=self._GREEN,
                           width=self._size, height=self._size, highlightthickness=0,
                           borderwidth=0, cursor="hand2", takefocus=True)
        canvas.pack()
        pointer = [(17, 13), (31, 22), (24, 23), (21, 30)]
        canvas.create_polygon(*(scale(value) for point in pointer for value in point),
                              fill="", outline="#f0fbf5", width=scale(2))
        self._lamp = canvas.create_oval(scale(33), scale(33), scale(42), scale(42),
                                       fill="#86a39a", outline=self._GREEN, width=scale(2))
        self._canvas = canvas
        canvas.bind("<ButtonPress-1>", self._press)
        canvas.bind("<B1-Motion>", self._move)
        canvas.bind("<ButtonRelease-1>", self._release)
        canvas.bind("<Return>", lambda _event: self.toggle())
        canvas.bind("<space>", lambda _event: self.toggle())
        menu = tk.Menu(canvas, tearoff=False)
        menu.add_command(label="退出 ControlForge", command=quit_app)
        canvas.bind("<Button-3>", lambda event: menu.tk_popup(event.x_root, event.y_root))

        self.panel = tk.Toplevel(root)
        self.panel.withdraw()
        self.panel.title("ControlForge 采集控制")
        self.panel.overrideredirect(True)
        self.panel.attributes("-topmost", True)
        self.panel.bind("<Escape>", lambda _event: self.hide_panel())
        body = ttk.Frame(self.panel, padding=scale(12), relief="solid", borderwidth=1)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text="ControlForge", font=("Segoe UI", 11, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Button(body, text="设置", style="Quiet.TButton", command=open_settings).grid(row=0, column=1, sticky="e")
        style = ttk.Style(self.panel)
        style.configure("OrbToggle.TButton", padding=(scale(6), scale(5)),
                        relief="raised", borderwidth=1, background="#ffffff",
                        foreground="#34445a", bordercolor="#c9d4e0")
        style.map("OrbToggle.TButton",
                  background=[("disabled", "#eef2f6"), ("pressed", "#bacfe4"),
                              ("selected", "active", "#c6f0df"), ("selected", "#d9f3e7"),
                              ("active", "#eaf2fb")],
                  foreground=[("disabled", "#6b798b"), ("selected", "#16583d")],
                  bordercolor=[("disabled", "#d8e0e9"), ("pressed", "#4d759f"),
                               ("selected", "#51a880"), ("active", "#769cbd")],
                  relief=[("pressed", "sunken")])
        self._highlight_on = True
        modes = ttk.Frame(body)
        modes.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(scale(7), 0))
        modes.columnconfigure((0, 1), weight=1, uniform="mode")
        self._mode_buttons = {}
        for column,(mode,title) in enumerate((('web','CDP'), ('win','Win'))):
            button = ttk.Button(modes, style="OrbToggle.TButton", command=lambda choice=mode: select_mode(choice))
            button.grid(row=0, column=column, sticky="ew", padx=(0, scale(4)) if not column else 0)
            self._mode_buttons[mode] = (button,title)

        self._web_target = ttk.Frame(body)
        self._web_target.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(scale(6), 0))
        ttk.Label(self._web_target, text="Chrome 跨页采集", foreground="#526780").grid(row=0,column=0,sticky="w")
        self._launch = ttk.Button(self._web_target, text="打开或复用 Chrome", style="Small.TButton", command=launch_browser)
        self._launch.grid(row=2, column=0, columnspan=2, sticky="w", pady=(scale(4),0))
        self._launch.grid_remove()
        self._win_target = ttk.Label(body, text="所有应用 · 悬停拾取", foreground="#526780")
        self._win_target.grid(row=2, column=0, columnspan=2, sticky="w", pady=(scale(6),0))
        self._win_target.grid_remove()

        switches = ttk.Frame(body)
        switches.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(scale(6), 0))
        switches.columnconfigure((0, 1), weight=1, uniform="switch")
        self._capture = ttk.Button(switches, command=toggle_capture, style="OrbToggle.TButton")
        self._capture.grid(row=0, column=0, sticky="ew", padx=(0, scale(4)))
        self._highlight = ttk.Button(switches, style="OrbToggle.TButton",
                                     command=lambda: toggle_highlight(not self._highlight_on))
        self._highlight.grid(row=0, column=1, sticky="ew")
        ttk.Separator(body).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(scale(7), 0))
        self._details = ttk.Button(body, text="展开标注", command=self._toggle_annotations)
        self._details.grid(row=5, column=0, sticky="w", pady=(scale(5), 0))
        self._submit = ttk.Button(body, text="提交 ZCode", command=submit, style="Primary.TButton")
        self._submit.grid(row=5, column=1, sticky="e", pady=(scale(5), 0))
        self._freecall = ttk.Button(body, text="微信观察", command=open_freecall, style="Primary.TButton")
        self._freecall.grid(row=5, column=1, sticky="e", pady=(scale(5), 0))
        self._freecall.grid_remove()
        self._submit_action = submit
        self._open_session = open_session
        self._status = tk.StringVar(master=root, value="Alt＋右键标注")
        ttk.Label(body, textvariable=self._status, foreground="#526780",
                  wraplength=self._panel_width-scale(26)).grid(row=6, column=0,columnspan=2, sticky="w", pady=(scale(5),0))
        self._receipt = tk.StringVar(master=root)
        self._receipt_label = ttk.Label(body, textvariable=self._receipt, foreground="#15614e",
                                        wraplength=self._panel_width-scale(26))
        self._receipt_label.grid(row=7, column=0, columnspan=2, sticky="w", pady=(scale(3),0))
        self._receipt_label.grid_remove()

        self._drawer = ttk.Frame(body)
        self._drawer.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(scale(6),0))
        self._drawer.columnconfigure(0, weight=1)
        self._annotations = tk.Listbox(self._drawer, height=5, width=1, selectmode='browse', exportselection=False,
                                       relief="flat", highlightthickness=1, highlightbackground="#d8e6df",
                                       foreground="#213932", background="#f5fbf8")
        self._annotations.grid(row=0, column=0, sticky="ew")
        self._annotation_scroll = ttk.Scrollbar(self._drawer, orient="vertical", command=self._annotations.yview)
        self._annotation_scroll.grid(row=0, column=1, sticky="ns")
        self._annotations.configure(yscrollcommand=self._annotation_scroll.set)
        self._edit = ttk.Button(self._drawer, text="编辑标注", style="Quiet.TButton", state="disabled",
                                command=lambda: self._edit_selected(edit_annotation))
        self._edit.grid(row=1, column=0, sticky="w")
        self._annotations.bind("<<ListboxSelect>>", lambda _event: self._update_selection())
        self._annotations.bind("<Double-Button-1>", lambda _event: self._edit.invoke())
        self._drawer.grid_remove()
        self.window.update_idletasks()
        self._place(self.window.winfo_screenwidth() - self._size - scale(28), scale(110))
        self._set_no_activate(self.window)
        self._set_no_activate(self.panel)
        self.window.deiconify()
        self.window.update_idletasks()
        if os.name == "nt":
            self._clip_to_circle()

    @staticmethod
    def _set_no_activate(window):
        if os.name != "nt":
            return
        user = ctypes.windll.user32
        user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetWindowLongW.restype = wintypes.LONG
        user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        user.SetWindowLongW.restype = wintypes.LONG
        hwnd = int(window.tk.call("wm", "frame", window._w), 0)
        exstyle = user.GetWindowLongW(hwnd,-20)
        user.SetWindowLongW(hwnd,-20,exstyle | 0x08000000)  # WS_EX_NOACTIVATE

    def _clip_to_circle(self):
        user = ctypes.windll.user32
        gdi = ctypes.windll.gdi32
        user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetAncestor.restype = wintypes.HWND
        gdi.CreateEllipticRgn.argtypes = [ctypes.c_int] * 4
        gdi.CreateEllipticRgn.restype = wintypes.HRGN
        gdi.DeleteObject.argtypes = [wintypes.HANDLE]
        user.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        handle = user.GetAncestor(self.window.winfo_id(), 2)
        region = gdi.CreateEllipticRgn(0, 0, self._size, self._size)
        if region and (not handle or not user.SetWindowRgn(handle, region, True)):
            gdi.DeleteObject(region)

    def set_state(self, *, active, busy, highlight, mode='web', needs_browser=False,
                  launching=False, can_submit=False, can_open_session=False, status='',
                  receipt='', annotations=()):
        state = (active, busy, highlight, mode, needs_browser, launching,
                 can_submit, can_open_session, status, receipt, annotations)
        if state == self._state:
            return
        self._state = state
        self._highlight_on = highlight
        for name,(button,title) in self._mode_buttons.items():
            button.configure(text=('✓ ' if name == mode else '') + title)
            button.state(['selected' if name == mode else '!selected', 'disabled' if busy or active else '!disabled'])
        if mode == 'web':
            self._win_target.grid_remove()
            self._web_target.grid()
            if not active:
                self._launch.grid()
                self._launch.configure(text="正在打开 Chrome…" if launching else "打开或复用 Chrome",
                                       state="disabled" if launching or busy else "normal")
            else:
                self._launch.grid_remove()
        else:
            self._web_target.grid_remove()
            self._win_target.grid()
        self._capture.configure(text='停止采集' if active else '开始采集')
        self._capture.state(['selected' if active else '!selected', 'disabled' if busy else '!disabled'])
        self._highlight.configure(text='✓ 高亮开' if highlight else '高亮关')
        self._highlight.state(['selected' if highlight else '!selected'])
        show_session = not can_submit and can_open_session
        self._submit.configure(text='查看 ZCode' if show_session else '提交 ZCode',
                               command=self._open_session if show_session else self._submit_action,
                               state='normal' if show_session or can_submit and not busy else 'disabled')
        if mode == 'web':
            self._freecall.grid_remove()
            self._submit.grid()
        else:
            self._submit.grid_remove()
            self._freecall.grid()
            self._freecall.state(['disabled' if busy else '!disabled'])
        self._status.set(status or 'Alt＋右键标注')
        self._receipt.set(receipt)
        if receipt and mode == 'web':
            self._receipt_label.grid()
        else:
            self._receipt_label.grid_remove()
        self._edit_allowed = not busy
        self._set_annotations(annotations)
        color = "#e9b565" if busy else ("#53d7a3" if active else "#86a39a")
        self._canvas.itemconfigure(self._lamp, fill=color)
        if self.panel.state() == "normal":
            self._place_panel()

    def _set_annotations(self, annotations):
        if annotations != self._records or not self._annotations.size():
            selection = self._annotations.curselection()
            selected = self._records[selection[0]][0] if selection and self._records else None
            self._records = annotations
            self._annotations.delete(0, 'end')
            self._annotations.insert('end', *(tuple(label for _key,label in annotations) or ('本次还没有已保存的标注',)))
            self._annotations.configure(height=min(max(len(annotations),1),5))
            if len(annotations) > 5:
                self._annotation_scroll.grid()
            else:
                self._annotation_scroll.grid_remove()
            index = next((i for i,(key,_label) in enumerate(annotations) if key == selected),None)
            if index is not None:
                self._annotations.selection_set(index)
        self._update_selection()
        self._details.configure(text='收起标注' if self._drawer.winfo_manager() else f'展开标注 ({len(annotations)})')

    def _update_selection(self):
        self._edit.configure(state="normal" if self._edit_allowed and self._records and self._annotations.curselection() else "disabled")

    def _edit_selected(self, callback):
        selection = self._annotations.curselection()
        if self._edit_allowed and selection and self._records:
            callback(self._records[selection[0]][0])

    def _toggle_annotations(self):
        if self._drawer.winfo_manager():
            self._drawer.grid_remove()
        else:
            self._drawer.grid()
        self._set_annotations(self._records)
        self._place_panel()

    def _press(self, event):
        self._drag = (event.x_root, event.y_root, self.window.winfo_x(), self.window.winfo_y())
        self._moved = False

    def _move(self, event):
        if self._drag is None:
            return
        px, py, x, y = self._drag
        dx, dy = event.x_root - px, event.y_root - py
        if not self._moved and max(abs(dx), abs(dy)) < 5:
            return
        self._moved = True
        self._place(x + dx, y + dy)
        if self.panel.state() == "normal":
            self._place_panel()

    def _release(self, _event):
        self._drag = None
        if not self._moved:
            self.toggle()

    def _place(self, x, y):
        x = min(max(0, x), self.window.winfo_screenwidth() - self._size)
        y = min(max(0, y), self.window.winfo_screenheight() - self._size)
        self.window.geometry(f"{self._size}x{self._size}+{x}+{y}")

    def _place_panel(self):
        self.panel.update_idletasks()
        self.place_at_side(self.panel, self._panel_width, self.panel.winfo_reqheight())

    def place_at_side(self, window, width, height):
        x, y = self.window.winfo_x(), self.window.winfo_y()
        right = x + self._size + self._gap
        x = right if right + width <= self.window.winfo_screenwidth() else x-self._gap-width
        y = min(y, max(0,self.window.winfo_screenheight()-height))
        window.geometry(f"{width}x{height}+{max(0, x)}+{y}")

    def toggle(self):
        if self.panel.state() == "normal":
            self.hide_panel()
            return
        self._place_panel()
        self._set_no_activate(self.panel)
        self.panel.deiconify()
        self.panel.lift()

    def hide_panel(self):
        self.panel.withdraw()
