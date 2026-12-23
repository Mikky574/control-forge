"""Small local diagnostics and installation window for the ZCode plugin."""
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import ttk

from .freecall import install_plugin, observe, summarize


class FreecallPanel:
    def __init__(self, root, scale, orb, cli_path):
        self.orb, self.cli_path = orb, cli_path
        self.window = win = tk.Toplevel(root)
        win.withdraw()
        win.title("Freecall · 微信观察")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        win.attributes("-topmost", True)
        win.resizable(False, False)
        self.width = scale(338)
        self.events = Queue()
        self.installing = False
        self.cancel = None
        body = ttk.Frame(win, padding=scale(14))
        body.pack(fill="both", expand=True)
        body.columnconfigure((0, 1), weight=1, uniform="pair")
        ttk.Label(body, text="微信控件", font=("Microsoft YaHei UI", 12, "bold")).grid(
            row=0, column=0, sticky="w")
        ttk.Label(body, text="本机只读", foreground="#167154").grid(row=0, column=1, sticky="e")
        self.values = []
        for i, name in enumerate(("可见会话", "可读气泡", "输入框", "发送按钮")):
            value = tk.StringVar(win, "—")
            self.values.append(value)
            ttk.Label(body, text=name).grid(row=i+1, column=0, sticky="w", pady=scale(3))
            ttk.Label(body, textvariable=value).grid(row=i+1, column=1, sticky="e")
        self.single = ttk.Button(body, text="读取一次", command=lambda: self.start(0))
        self.watch = ttk.Button(body, text="观察 90 秒", command=lambda: self.start(90),
                                style="Primary.TButton")
        self.single.grid(row=5, column=0, sticky="ew", pady=scale(9), padx=(0, scale(5)))
        self.watch.grid(row=5, column=1, sticky="ew", pady=scale(9))
        self.notice = tk.StringVar(win, "打开微信对话后读取。只显示数量和状态。")
        ttk.Label(body, textvariable=self.notice, wraplength=scale(298), foreground="#36536b",
                  anchor="nw").grid(row=6, column=0, columnspan=2, sticky="ew")
        ttk.Separator(body).grid(row=7, column=0, columnspan=2, sticky="ew", pady=scale(10))
        self.install = ttk.Button(body, text="安装或更新 ZCode 插件", command=self.install_zcode)
        self.install.grid(row=8, column=0, columnspan=2, sticky="ew")
        ttk.Label(body, text="已安装？点击 ZCode 输入栏的「Freecall」打开观察面板。",
                  foreground="#526780", wraplength=scale(298)).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(scale(5), 0))
        self.job = win.after(100, self.poll)

    def show(self):
        win = self.window
        win.update_idletasks()
        self.orb.place_at_side(win, max(self.width, win.winfo_reqwidth()), win.winfo_reqheight())
        self.orb._set_no_activate(win)
        win.deiconify()
        win.lift()

    def close(self):
        if self.installing or not self.window.winfo_exists():
            return
        if self.cancel:
            self.cancel.set()
        self.window.after_cancel(self.job)
        self.window.destroy()

    def install_zcode(self):
        if self.cancel or self.installing:
            return
        cli = self.cli_path.get().strip()
        self.installing = True
        self.notice.set("正在安装插件，完成前请不要退出。")
        self.run(lambda: install_plugin(cli))

    def start(self, seconds):
        if self.installing:
            return
        if self.cancel:
            self.cancel.set()
            self.watch.configure(state="disabled")
            self.notice.set("正在停止…")
            return
        self.cancel = threading.Event()
        for value in self.values:
            value.set("—")
        self.notice.set("正在读取微信控件…")
        self.run(lambda: observe(seconds, self.cancel, self.events.put))

    def run(self, action):
        self.single.configure(state="disabled")
        self.install.configure(state="disabled")
        self.watch.configure(text="停止" if self.cancel else "观察 90 秒",
                             state="disabled" if self.installing else "normal")

        def worker():
            try:
                action()
            except Exception as exc:
                hint = "请检查 ZCode 安装路径和插件状态。" if self.installing else "读取失败，请检查微信窗口。"
                self.events.put({"kind": "error", "hint": str(exc) if type(exc) is ValueError else hint})
            finally:
                self.events.put({"kind": "finished"})

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event["kind"]
                if kind == "finished":
                    if self.cancel and self.cancel.is_set():
                        self.notice.set("观察已停止。")
                    elif self.installing:
                        self.notice.set("已安装。请在 ZCode 命令中心重新加载扩展。")
                    self.cancel = None
                    self.installing = False
                    self.single.configure(state="normal")
                    self.watch.configure(text="观察 90 秒", state="normal")
                    self.install.configure(state="normal")
                elif kind == "error":
                    self.notice.set(event["hint"])
                    self.installing = False
                elif kind == "end":
                    self.notice.set(f"观察完成，读取 {event['reads']} 次，状态变化 {event['changes']} 次。")
                else:
                    fields, label = summarize(event)
                    for value, text in zip(self.values, fields):
                        value.set(text)
                    self.notice.set(label)
                self.window.update_idletasks()
                self.window.geometry(f"{max(self.width, self.window.winfo_reqwidth())}x{self.window.winfo_reqheight()}")
        except Empty:
            self.job = self.window.after(100, self.poll)
