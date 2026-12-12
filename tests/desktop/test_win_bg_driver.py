"""Live Windows non-focus-stealing / non-mouse-moving background automation tests.

Spawns a real native Win32 window with SW_SHOWNOACTIVATE (unfocused, never steals
foreground focus) containing genuine Edit, Password Edit, CheckBox, Button, and
Static controls, then verifies both Win32BackgroundDriver and UIABackgroundDriver
can read, write, toggle, and click controls in the background with:
  - focusStolen == False (GetForegroundWindow() unchanged)
  - mouseMoved  == False (GetCursorPos() unchanged)
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import threading
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control_forge.desktop.win_bg_driver import (
    UIABackgroundDriver,
    Win32BackgroundDriver,
    run_without_stealing_focus,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_BORDER = 0x00800000
ES_AUTOHSCROLL = 0x0080
ES_PASSWORD = 0x0020
BS_PUSHBUTTON = 0x0000
BS_AUTOCHECKBOX = 0x0003
SW_SHOWNOACTIVATE = 4
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_QUIT = 0x0012
BN_CLICKED = 0

ID_EDIT = 101
ID_CHECK = 102
ID_BUTTON = 103
ID_STATUS = 104
ID_PASSWORD = 105


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class _UnfocusedWin32Fixture:
    """Real Win32 window created with SW_SHOWNOACTIVATE so it stays in the background."""

    def __init__(self):
        self.class_name = f"CdpBgTestWin_{uuid.uuid4().hex[:8]}"
        self.title = f"BG-Test-Target-{uuid.uuid4().hex[:6]}"
        self.hwnd = 0
        self.controls: dict[str, int] = {}
        self.click_count = 0
        self.last_status = ""
        self.button_handled = threading.Event()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._wndproc = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(5.0), "Win32 fixture window did not start"
        assert self.hwnd, "Failed to create Win32 fixture window"
        time.sleep(0.15)  # Allow Windows UIA tree to settle

    def close(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        self._done.wait(3.0)

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_COMMAND:
                ctrl_id = wparam & 0xFFFF
                notify = (wparam >> 16) & 0xFFFF
                if ctrl_id == ID_BUTTON and notify == BN_CLICKED:
                    self.click_count += 1
                    txt = Win32BackgroundDriver.get_text(self.controls["edit"])
                    chk = 1 if Win32BackgroundDriver.get_checkbox(self.controls["check"]) else 0
                    self.last_status = f"DONE:{txt}:checked={chk}:clicks={self.click_count}"
                    Win32BackgroundDriver.set_text(self.controls["status"], self.last_status)
                    self.button_handled.set()
                    return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.class_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, self.class_name, self.title, WS_OVERLAPPEDWINDOW,
            80, 80, 360, 240, 0, 0, hinst, None,
        )
        self.hwnd = int(hwnd)
        self.controls["edit"] = int(user32.CreateWindowExW(
            0, "EDIT", "initial", WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
            16, 16, 220, 26, hwnd, ID_EDIT, hinst, None,
        ))
        self.controls["check"] = int(user32.CreateWindowExW(
            0, "BUTTON", "启用后台模式", WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX,
            16, 52, 180, 24, hwnd, ID_CHECK, hinst, None,
        ))
        self.controls["button"] = int(user32.CreateWindowExW(
            0, "BUTTON", "执行查询", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
            16, 86, 120, 28, hwnd, ID_BUTTON, hinst, None,
        ))
        self.controls["status"] = int(user32.CreateWindowExW(
            0, "STATIC", "READY", WS_CHILD | WS_VISIBLE,
            16, 124, 300, 24, hwnd, ID_STATUS, hinst, None,
        ))
        self.controls["password"] = int(user32.CreateWindowExW(
            0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_BORDER | ES_PASSWORD,
            16, 156, 220, 26, hwnd, ID_PASSWORD, hinst, None,
        ))

        # Show WITHOUT activating -> stays unfocused in background!
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterClassW(self.class_name, hinst)
        self._done.set()


class WindowsBackgroundDriverTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _UnfocusedWin32Fixture()
        self.fixture.start()
        self.addCleanup(self.fixture.close)

    def test_win32_background_read_write_toggle_click_never_steals_focus_or_mouse(self):
        # Confirm target window is NOT the foreground window
        fg = int(user32.GetForegroundWindow() or 0)
        self.assertNotEqual(fg, self.fixture.hwnd, "Fixture should start unfocused")

        # 1. Enumerate child controls
        children = Win32BackgroundDriver.list_child_controls(self.fixture.hwnd)
        self.assertGreaterEqual(len(children), 5)

        # 2. Background set_text + read_text
        op_write = run_without_stealing_focus(
            lambda: Win32BackgroundDriver.set_text(self.fixture.controls["edit"], "Order-9527")
        )
        self.assertFalse(op_write["focusStolen"], f"set_text stole focus: {op_write}")
        self.assertFalse(op_write["mouseMoved"], f"set_text moved mouse: {op_write}")
        self.assertEqual(Win32BackgroundDriver.get_text(self.fixture.controls["edit"]), "Order-9527")

        # 3. Background checkbox toggle
        op_check = run_without_stealing_focus(
            lambda: Win32BackgroundDriver.set_checkbox(self.fixture.controls["check"], True)
        )
        self.assertFalse(op_check["focusStolen"], f"set_checkbox stole focus: {op_check}")
        self.assertFalse(op_check["mouseMoved"], f"set_checkbox moved mouse: {op_check}")
        self.assertTrue(Win32BackgroundDriver.get_checkbox(self.fixture.controls["check"]))

        # 4. Background button click
        op_click = run_without_stealing_focus(
            lambda: Win32BackgroundDriver.click_button(self.fixture.controls["button"])
        )
        self.assertFalse(op_click["focusStolen"], f"click_button stole focus: {op_click}")
        self.assertFalse(op_click["mouseMoved"], f"click_button moved mouse: {op_click}")
        self.assertTrue(self.fixture.button_handled.wait(2), "Window did not finish the button callback")
        self.assertEqual(self.fixture.click_count, 1)
        self.assertEqual(self.fixture.last_status, "DONE:Order-9527:checked=1:clicks=1")
        self.assertEqual(Win32BackgroundDriver.get_text(self.fixture.controls["status"]), "DONE:Order-9527:checked=1:clicks=1")

    def test_uia_pattern_background_inspect_write_toggle_invoke_never_steals_focus_or_mouse(self):
        with UIABackgroundDriver() as uia:
            # 1. Inspect controls & verify patterns + isPassword detection
            controls = uia.inspect_window(self.fixture.hwnd)
            by_aid = {c["automationId"]: c for c in controls if c["automationId"]}
            self.assertIn(str(ID_EDIT), by_aid)
            self.assertIn("Value", by_aid[str(ID_EDIT)]["supportedPatterns"])
            self.assertIn("Toggle", by_aid[str(ID_CHECK)]["supportedPatterns"])
            self.assertIn("Invoke", by_aid[str(ID_BUTTON)]["supportedPatterns"])
            self.assertTrue(by_aid[str(ID_PASSWORD)]["isPassword"])

            # 2. UIA ValuePattern.SetValue & CurrentValue (background)
            op_val = run_without_stealing_focus(
                lambda: uia.set_value(self.fixture.hwnd, "UIA-2026", automation_id=str(ID_EDIT))
            )
            self.assertFalse(op_val["focusStolen"], f"UIA set_value stole focus: {op_val}")
            self.assertFalse(op_val["mouseMoved"], f"UIA set_value moved mouse: {op_val}")
            self.assertEqual(uia.get_value(self.fixture.hwnd, automation_id=str(ID_EDIT)), "UIA-2026")

            # 3. UIA TogglePattern.Toggle (background)
            op_toggle = run_without_stealing_focus(
                lambda: uia.toggle(self.fixture.hwnd, name="启用后台模式", control_type="CheckBox")
            )
            self.assertFalse(op_toggle["focusStolen"], f"UIA toggle stole focus: {op_toggle}")
            self.assertFalse(op_toggle["mouseMoved"], f"UIA toggle moved mouse: {op_toggle}")
            self.assertEqual(op_toggle["result"], 1)  # ToggleState_On

            # 4. UIA InvokePattern.Invoke (background click)
            op_invoke = run_without_stealing_focus(
                lambda: uia.invoke(self.fixture.hwnd, name="执行查询", control_type="Button")
            )
            self.assertFalse(op_invoke["focusStolen"], f"UIA invoke stole focus: {op_invoke}")
            self.assertFalse(op_invoke["mouseMoved"], f"UIA invoke moved mouse: {op_invoke}")
            self.assertTrue(self.fixture.button_handled.wait(2), "Window did not finish the button callback")
            self.assertEqual(self.fixture.click_count, 1)
            self.assertEqual(self.fixture.last_status, "DONE:UIA-2026:checked=1:clicks=1")

    def test_win_jev_classify_and_workspace_capture_card_roundtrip(self):
        import tempfile
        from control_forge.workspace import Workspace
        from control_forge.desktop.win_bg_driver import win_jev_classify, win_target_url
        from control_forge.desktop.win_picker_ui import build_win_capture_card

        self.assertEqual(win_jev_classify({"controlTypeName": "Edit", "isPassword": True})["kind"], "password_input")
        self.assertEqual(win_jev_classify({"controlTypeName": "Button", "name": "删除订单"})["kind"], "dangerous_write")
        self.assertEqual(win_jev_classify({"controlTypeName": "Button", "name": "执行查询"})["kind"], "submit_action")
        self.assertEqual(win_jev_classify({"controlTypeName": "CheckBox", "name": "启用后台模式"})["kind"], "toggle_control")

        win_target = {
            "hwnd": self.fixture.hwnd,
            "id": f"hwnd-{self.fixture.hwnd}",
            "pid": 1234,
            "processName": "demo.exe",
            "title": self.fixture.title,
            "className": self.fixture.class_name,
        }
        win_target["url"] = win_target_url(win_target)
        self.assertTrue(win_target["url"].startswith("http://winapp.local/demo.exe/"))

        with UIABackgroundDriver() as uia:
            controls = uia.inspect_window(self.fixture.hwnd)
        btn = next(c for c in controls if c["automationId"] == str(ID_BUTTON))
        card = build_win_capture_card(win_target, btn, {"name": "执行查询按钮", "description": "触发后台查询", "expectedResult": "状态栏更新"})

        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            saved = ws.save_capture(card)
            self.assertEqual(saved["control"]["mode"], "win-uia")
            self.assertIn("Invoke", saved["control"]["uia"]["supportedPatterns"])
            self.assertTrue(saved["control"]["uia"]["backgroundCapable"])
            listed = ws.list_page_captures(saved["page"])
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["captureId"], saved["captureId"])


if __name__ == "__main__":
    unittest.main()
