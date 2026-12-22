"""Native desktop hit testing and Alt+right-click for the active Windows picker."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import os
import threading
from typing import NamedTuple

from control_forge.desktop.win_bg_driver import GWL_STYLE, WNDENUMPROC, _get_class_name, _get_window_rect, get_process_name, is_key_pressed, kernel32, user32, win_target_url


GA_PARENT = 1
GA_ROOT = 2
WEB_RENDERERS = {"Chrome_RenderWidgetHostHWND", "Internet Explorer_Server"}
BROWSER_PROCESSES = {"chrome.exe", "chromium.exe", "msedge.exe", "brave.exe",
                     "vivaldi.exe", "opera.exe", "opera_gx.exe", "arc.exe", "iexplore.exe"}
WH_MOUSE_LL = 14
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_QUIT = 0x0012
VK_MENU = 0x12
ES_PASSWORD = 0x0020
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HANDLE
user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.GetPhysicalCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetPhysicalCursorPos.restype = wintypes.BOOL
user32.WindowFromPhysicalPoint.argtypes = [wintypes.POINT]
user32.WindowFromPhysicalPoint.restype = wintypes.HWND
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


@contextmanager
def physical_coordinates():
    previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-monitor aware V2.
    try:
        yield
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)


class DesktopHit(NamedTuple):
    x: int
    y: int
    hwnd: int
    root: int
    pid: int


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _is_web_surface(hwnd, root, pid, x, y):
    # The window class is shared by standalone browsers and desktop apps built
    # with Electron or WebView. Only standalone browser content belongs to CDP.
    root_class = _get_class_name(root)
    if (not root_class.startswith("Chrome_WidgetWin_") and
            root_class != "IEFrame" and _get_class_name(hwnd) not in WEB_RENDERERS):
        return False
    if get_process_name(pid).casefold() not in BROWSER_PROCESSES:
        return False

    window = hwnd
    while window:
        if _get_class_name(window) in WEB_RENDERERS:
            return True
        if window == root:
            break
        window = user32.GetAncestor(window, GA_PARENT)

    if not root_class.startswith("Chrome_WidgetWin_"):
        return False

    # Chromium sometimes gives WindowFromPhysicalPoint its frame rather than
    # the renderer. Compare physical renderer bounds and leave unknown areas alone.
    renderer_found = False
    renderer_hit = False

    @WNDENUMPROC
    def check_renderer(child, _data):
        nonlocal renderer_found, renderer_hit
        if _get_class_name(child) not in WEB_RENDERERS or not user32.IsWindowVisible(child):
            return True
        rect = _get_window_rect(child)
        if rect["left"] < rect["right"] and rect["top"] < rect["bottom"]:
            renderer_found = True
            renderer_hit = rect["left"] <= x < rect["right"] and rect["top"] <= y < rect["bottom"]
        return not renderer_hit

    with physical_coordinates():
        user32.EnumChildWindows(root, check_renderer, 0)
    return renderer_hit or not renderer_found


def hit_at(x, y):
    hwnd = user32.WindowFromPhysicalPoint(wintypes.POINT(x, y))
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    pid = window_pid(root)
    if not pid or pid == os.getpid() or _is_web_surface(hwnd, root, pid, x, y):
        return None
    return DesktopHit(x, y, hwnd, root, pid)


def cursor_position():
    point = wintypes.POINT()
    if user32.GetPhysicalCursorPos(ctypes.byref(point)):
        return point.x, point.y
    return None


def cursor_hit():
    point = cursor_position()
    return hit_at(*point) if point is not None else None


def target_for_hit(hit):
    length = user32.GetWindowTextLengthW(hit.root)
    title = ctypes.create_unicode_buffer(min(length, 500) + 1)
    user32.GetWindowTextW(hit.root, title, len(title))
    target = {
        "hwnd": hit.root, "pid": hit.pid, "id": f"hwnd-{hit.root}",
        "processName": get_process_name(hit.pid), "title": title.value,
        "className": _get_class_name(hit.root),
    }
    target["url"] = win_target_url(target)
    return target


def element_at_hit(uia, hit, *, preview=False):
    def refine(rect):
        try:
            return uia.element_in_window_at_point(hit.root, hit.x, hit.y, rect, preview=preview)
        except OSError:
            return None

    try:
        info = uia.element_from_point(hit.x, hit.y, preview=preview)
    except OSError:
        info = None
    if info:
        rect = info["rect"]
        native = info["nativeHwnd"]
        in_window = not native or user32.GetAncestor(native, GA_ROOT) == hit.root
        if (info["pid"] != os.getpid() and in_window and not info.get("offscreen")
                and rect["left"] <= hit.x < rect["right"]
                and rect["top"] <= hit.y < rect["bottom"]):
            if info["controlTypeName"] in {"Window", "Pane", "Document", "Group", "Custom"}:
                return refine(rect) or info
            return info

    # Some applications expose only their Win32 window or child HWND.
    with physical_coordinates():
        rect = _get_window_rect(hit.hwnd)
    if not (rect["left"] <= hit.x < rect["right"] and rect["top"] <= hit.y < rect["bottom"]):
        return None
    if found := refine(rect):
        return found
    class_name = _get_class_name(hit.hwnd)
    edit = class_name.lower() == "edit" or class_name.lower().startswith("richedit")
    return {
        "pid": hit.pid, "name": "", "className": class_name,
        "nativeHwnd": hit.hwnd, "rect": rect,
        "isPassword": not preview and edit and bool(user32.GetWindowLongW(hit.hwnd, GWL_STYLE) & ES_PASSWORD),
        "controlTypeName": "Window" if hit.hwnd == hit.root else "Control",
        "hitSource": "win32-window",
    }


class WinAltRightClick:
    """Reserve only Alt+right-click while the picker is active."""

    def __init__(self, on_pick, can_pick):
        self._callback = HOOKPROC(self._receive)
        self._on_pick = on_pick
        self._can_pick = can_pick
        self._consume_up = False
        self._handle = None
        self._thread_id = None
        self._ready = threading.Event()
        self._closing = threading.Event()
        self._error = None
        thread = threading.Thread(target=self._run, name="win-picker-mouse", daemon=True)
        thread.start()
        if not self._ready.wait(1):
            self.close()
            raise OSError("桌面鼠标监听启动超时。")
        if self._error is not None:
            raise self._error

    def _run(self):
        # Low-level hooks execute on the installing thread. Keep Tk redraws and
        # native menu loops out of the system input dispatch path.
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            self._handle = user32.SetWindowsHookExW(WH_MOUSE_LL, self._callback, kernel32.GetModuleHandleW(None), 0)
            if not self._handle:
                self._error = ctypes.WinError(ctypes.get_last_error())
                return
            self._ready.set()
            while not self._closing.is_set() and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            if self._handle:
                user32.UnhookWindowsHookEx(self._handle)
                self._handle = None
            self._ready.set()

    def _receive(self, code, message, data):
        if code == 0:
            if message == WM_RBUTTONUP and self._consume_up:
                self._consume_up = False
                return 1
            if message == WM_RBUTTONDOWN and self._can_pick() and is_key_pressed(VK_MENU):
                # POINT is the first member of MSLLHOOKSTRUCT.
                point = ctypes.cast(data, ctypes.POINTER(wintypes.POINT)).contents
                hit = hit_at(point.x, point.y)
                if hit and self._on_pick(hit):
                    self._consume_up = True
                    return 1
        return user32.CallNextHookEx(self._handle, code, message, data)

    def close(self):
        self._closing.set()
        if self._thread_id is not None:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
