"""Zero-dependency Windows background control inspection & non-focus-stealing driver.

Provides two complementary background-safe layers using pure Python ctypes:
1. Win32BackgroundDriver: Direct Win32 messages (WM_GETTEXT / WM_SETTEXT /
   BM_SETCHECK / WM_COMMAND BN_CLICKED / PostMessage) — never calls SetFocus,
   SetForegroundWindow, or SendInput.
2. UIABackgroundDriver: Windows UI Automation with client-side automatic focus
   disabled. Standard Win32 button controls use native messages when their UIA
   providers would activate the window themselves.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import time
import uuid


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
oleaut32 = ctypes.WinDLL("oleaut32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VK_F8 = 0x77

# ---- Win32 constants ----
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_COMMAND = 0x0111
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
BN_CLICKED = 0
BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
BST_UNCHECKED = 0
BST_CHECKED = 1
BST_INDETERMINATE = 2
GWL_STYLE = -16
BS_TYPEMASK = 0x000F
BS_3STATE = 0x0005
BS_AUTO3STATE = 0x0006
SMTO_ABORTIFHUNG = 0x0002

# ---- COM / UIA constants ----
COINIT_APARTMENTTHREADED = 0x2
COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106

TreeScope_Subtree = 0x7

UIA_InvokePatternId = 10000
UIA_ValuePatternId = 10002
UIA_TogglePatternId = 10015

CONTROL_TYPE_NAMES = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "GUID":
        u = uuid.UUID(text)
        g = cls()
        g.Data1 = u.time_low
        g.Data2 = u.time_mid
        g.Data3 = u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g


CLSID_CUIAutomation8 = GUID.from_str("e22ad333-b25f-460c-83d0-0581107395c9")
IID_IUIAutomation2 = GUID.from_str("34723aff-0c9d-49d0-9896-7ab52df8cd8a")
UIA_PUT_AUTO_SET_FOCUS = 59  # IUIAutomation2::put_AutoSetFocus in UIAutomationClient.h
UIA_PUT_CONNECTION_TIMEOUT = 61
UIA_PUT_TRANSACTION_TIMEOUT = 63
UIA_PREVIEW_PROPERTIES = (30001, 30002, 30003, 30005, 30020, 30022)  # Rectangle, process, type, name, handle, offscreen.
UIA_CAPTURE_PROPERTIES = (*UIA_PREVIEW_PROPERTIES, 30010, 30011, 30012, 30019)  # Enabled, ID, class, password.
UIA_CACHED_PROPERTY_OFFSET = 32
PICKABLE_UIA_TYPES = {"Button", "CheckBox", "ComboBox", "Edit", "Hyperlink", "ListItem",
                      "MenuItem", "RadioButton", "Slider", "Spinner", "TabItem", "TreeItem",
                      "DataItem", "SplitButton", "HeaderItem"}
PICK_SNAPSHOT_SECONDS = 0.35
MAX_PICK_ELEMENTS = 1500
IID_IUIAutomationInvokePattern = GUID.from_str("fb377fbe-8ea6-46d5-9c73-6499642d3059")
IID_IUIAutomationValuePattern = GUID.from_str("a94cd8b1-0844-4cd6-9d2d-640537ab39e9")
IID_IUIAutomationTogglePattern = GUID.from_str("94cf8058-9b8d-4ab9-8bfd-4cd0a33c8c70")
UIA_PATTERNS = (
    ("Invoke", UIA_InvokePatternId, IID_IUIAutomationInvokePattern),
    ("Value", UIA_ValuePatternId, IID_IUIAutomationValuePattern),
    ("Toggle", UIA_TogglePatternId, IID_IUIAutomationTogglePattern),
)

# ---- Win32 function prototypes ----
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
user32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
user32.IsChild.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
user32.GetDlgCtrlID.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
]
user32.SendMessageTimeoutW.restype = ctypes.c_size_t
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
user32.EnumChildWindows.restype = wintypes.BOOL

ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
ole32.CoInitializeEx.restype = ctypes.c_long
ole32.CoUninitialize.argtypes = []
ole32.CoUninitialize.restype = None
ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
]
ole32.CoCreateInstance.restype = ctypes.c_long
oleaut32.SysAllocString.argtypes = [wintypes.LPCWSTR]
oleaut32.SysAllocString.restype = ctypes.c_void_p
oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
oleaut32.SysFreeString.restype = None


def capture_focus_cursor_state() -> dict:
    """Snapshot current foreground window handle and mouse cursor coordinates."""
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return {
        "foregroundHwnd": int(user32.GetForegroundWindow() or 0),
        "cursorPos": (int(pt.x), int(pt.y)),
    }


def run_without_stealing_focus(fn):
    """Execute a background action and report whether foreground focus or mouse cursor moved."""
    before = capture_focus_cursor_state()
    result = fn()
    after = capture_focus_cursor_state()
    return {
        "result": result,
        "focusStolen": before["foregroundHwnd"] != after["foregroundHwnd"],
        "mouseMoved": before["cursorPos"] != after["cursorPos"],
        "before": before,
        "after": after,
    }


def _send_msg(hwnd: int, msg: int, wparam: int = 0, lparam: int = 0, timeout_ms: int = 2000) -> int:
    res = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(hwnd, msg, wparam, lparam, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(res))
    if not ok:
        raise OSError(f"SendMessageTimeoutW failed for hwnd={hwnd:#x}, msg={msg:#x}, err={ctypes.get_last_error()}")
    return int(res.value)


def _get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClassNameW(hwnd, buf, 256)
    return buf.value[:n] if n > 0 else ""


def _native_child_button(hwnd: int, info: dict) -> int:
    native = info["nativeHwnd"]
    if (info["isEnabled"] and native and user32.IsChild(hwnd, native)
            and _get_class_name(native).casefold() == "button"):
        return native
    return 0


def _get_window_rect(hwnd: int) -> dict:
    r = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
                "width": r.right - r.left, "height": r.bottom - r.top}
    return {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}


def get_process_name(pid: int) -> str:
    if not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            path = buf.value
            return path.rsplit("\\", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(handle)


def is_key_pressed(vk_code: int = VK_F8) -> bool:
    return bool(user32.GetAsyncKeyState(vk_code) & 0x8000)


def win_target_url(win_info: dict) -> str:
    """Build a stable canonical http://winapp.local/... URL compatible with Workspace page_identity."""
    proc = re.sub(r"[^a-z0-9._-]+", "-", (win_info.get("processName") or "app").lower()).strip("-") or "app"
    cls = re.sub(r"[^a-z0-9._-]+", "-", (win_info.get("className") or "window").lower()).strip("-") or "window"
    return f"http://winapp.local/{proc}/{cls}"


def win_jev_classify(info: dict) -> dict:
    """Fast local Windows UIA rule classifier (Win-JEV)."""
    ctype = info.get("controlTypeName") or ""
    name = info.get("name") or ""
    aid = info.get("automationId") or ""
    haystack = f"{name} {aid}".strip()
    if info.get("isPassword") or (ctype in {"Edit", "Document"} and re.search(r"password|passwd|pwd|passcode|otp|密码|口令|验证码", haystack, re.I)):
        return {
            "kind": "password_input",
            "label": "密码/凭据输入框",
            "risk": "sensitive",
            "purpose": "输入登录密码、验证码或安全凭据（本地 Win-JEV 识别）",
            "expectedResult": "写入密码或凭据字段",
        }
    if re.search(r"删除|清空|移除|注销|支付|下单|付款|转账|提交订单|\bdelete\b|\bremove\b|\bpay\b|\bcheckout\b", haystack, re.I):
        return {
            "kind": "dangerous_write",
            "label": "⚠️ 疑似写操作",
            "risk": "write_guard",
            "purpose": "疑似修改或删除业务数据（请人工确认操作范围）",
            "expectedResult": "需人工确认后执行",
        }
    if ctype in {"Edit", "Document"} and re.search(r"search|query|keyword|搜索|查询|检索|查找", haystack, re.I):
        return {
            "kind": "search_input",
            "label": "搜索输入框",
            "risk": "readonly",
            "purpose": "输入搜索关键词",
            "expectedResult": "写入关键词并触发查询",
        }
    if ctype in {"Button", "SplitButton"} and re.search(r"搜索|查询|检索|提交|确定|发送|查找|\bsearch\b|\bsubmit\b|\bsend\b|\bok\b", haystack, re.I):
        return {
            "kind": "submit_action",
            "label": "提交/查询按钮",
            "risk": "readonly",
            "purpose": "提交当前输入或触发查询",
            "expectedResult": "窗口状态或结果列表更新",
        }
    if ctype in {"Edit", "Document"}:
        return {
            "kind": "text_input",
            "label": "文本输入框",
            "risk": "readonly",
            "purpose": "填写文本或参数内容",
            "expectedResult": "输入框保留写入内容",
        }
    if ctype in {"CheckBox", "RadioButton"}:
        return {
            "kind": "toggle_control",
            "label": "复选/单选控件",
            "risk": "readonly",
            "purpose": "切换勾选或选项状态",
            "expectedResult": "选项状态切换",
        }
    if ctype in {"ComboBox", "TabItem", "MenuItem"}:
        return {
            "kind": "filter_control",
            "label": "筛选/菜单/页签",
            "risk": "readonly",
            "purpose": "切换筛选条件、菜单或页签视图",
            "expectedResult": "界面切换至目标视图或筛选结果",
        }
    if ctype in {"Button", "SplitButton", "Hyperlink"}:
        return {
            "kind": "button_action",
            "label": "交互按钮",
            "risk": "readonly",
            "purpose": "点击触发应用交互动作",
            "expectedResult": "应用界面按预期响应",
        }
    if ctype in {"DataGrid", "DataItem", "List", "ListItem", "Tree", "TreeItem", "Table"}:
        return {
            "kind": "list_or_grid",
            "label": "列表/表格控件",
            "risk": "readback",
            "purpose": "读取或选择列表/表格中的业务条目",
            "expectedResult": "可稳定读取或定位目标条目",
        }
    return {
        "kind": "content_region",
        "label": "内容/文本区",
        "risk": "readback",
        "purpose": "读取窗口展示的业务文本或状态",
        "expectedResult": "可稳定读回显示内容",
    }


class Win32BackgroundDriver:
    """Pure Win32 message-based background controller (zero focus steal, zero mouse movement)."""

    @staticmethod
    def list_windows(*, visible_only: bool = True, exclude_pids: set[int] | None = None) -> list[dict]:
        rows: list[dict] = []
        excluded = exclude_pids or set()

        @WNDENUMPROC
        def cb(hwnd, _lparam):
            if visible_only and not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pid_val = int(pid.value)
            if pid_val in excluded:
                return True
            rect = _get_window_rect(hwnd)
            if visible_only and (rect["width"] < 60 or rect["height"] < 40):
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            cls = _get_class_name(hwnd)
            if cls in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
                return True
            proc_name = get_process_name(pid_val)
            info = {
                "hwnd": int(hwnd),
                "id": f"hwnd-{int(hwnd)}",
                "pid": pid_val,
                "processName": proc_name,
                "title": title,
                "className": cls,
                "rect": rect,
            }
            info["url"] = win_target_url(info)
            rows.append(info)
            return True

        user32.EnumWindows(cb, 0)
        return rows

    @staticmethod
    def list_child_controls(parent_hwnd: int) -> list[dict]:
        rows: list[dict] = []

        @WNDENUMPROC
        def cb(hwnd, _lparam):
            rows.append({
                "hwnd": int(hwnd),
                "controlId": int(user32.GetDlgCtrlID(hwnd)),
                "className": _get_class_name(hwnd),
                "text": Win32BackgroundDriver.get_text(hwnd),
                "rect": _get_window_rect(hwnd),
            })
            return True

        user32.EnumChildWindows(parent_hwnd, cb, 0)
        return rows

    @staticmethod
    def get_text(hwnd: int) -> str:
        length = _send_msg(hwnd, WM_GETTEXTLENGTH)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        _send_msg(hwnd, WM_GETTEXT, length + 1, ctypes.addressof(buf))
        return buf.value
    @staticmethod
    def set_text(hwnd: int, text: str) -> None:
        buf = ctypes.create_unicode_buffer(text)
        _send_msg(hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))

    @staticmethod
    def get_checkbox(hwnd: int) -> bool:
        return _send_msg(hwnd, BM_GETCHECK) == BST_CHECKED

    @staticmethod
    def set_checkbox(hwnd: int, checked: bool) -> None:
        Win32BackgroundDriver._set_check_state(hwnd, BST_CHECKED if checked else BST_UNCHECKED)

    @staticmethod
    def _set_check_state(hwnd: int, state: int) -> None:
        _send_msg(hwnd, BM_SETCHECK, state)
        parent = user32.GetParent(hwnd)
        ctrl_id = user32.GetDlgCtrlID(hwnd)
        if parent and ctrl_id > 0:
            wparam = (BN_CLICKED << 16) | (ctrl_id & 0xFFFF)
            user32.PostMessageW(parent, WM_COMMAND, wparam, hwnd)

    @staticmethod
    def click_button(hwnd: int) -> str:
        """Trigger a button click in the background without activating the window or moving the mouse."""
        parent = user32.GetParent(hwnd)
        ctrl_id = user32.GetDlgCtrlID(hwnd)
        if parent and ctrl_id > 0:
            wparam = (BN_CLICKED << 16) | (ctrl_id & 0xFFFF)
            if not user32.PostMessageW(parent, WM_COMMAND, wparam, hwnd):
                raise OSError(f"PostMessageW WM_COMMAND failed, err={ctypes.get_last_error()}")
            return "wm_command"
        # Fallback: direct client-area mouse messages to the control HWND
        lparam = (5 << 16) | 5
        user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
        user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
        return "post_mouse_msg"


# ---- Low-level COM helpers for UIAutomationCore.dll ----
def _vtable_call(ptr: ctypes.c_void_p, index: int, restype, argtypes, *args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    fn = fn_type(vtable[index])
    return fn(ptr, *args)


def _com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            _vtable_call(ptr, 2, ctypes.c_ulong, ())
        except Exception:
            pass


def _com_qi(ptr: ctypes.c_void_p, iid: GUID) -> ctypes.c_void_p | None:
    out = ctypes.c_void_p()
    hr = _vtable_call(
        ptr, 0, ctypes.c_long,
        (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)),
        ctypes.byref(iid), ctypes.byref(out),
    )
    return out if hr >= 0 and out.value else None


def _bstr_to_str(bstr_ptr: ctypes.c_void_p) -> str:
    if not bstr_ptr or not bstr_ptr.value:
        return ""
    try:
        return ctypes.wstring_at(bstr_ptr.value)
    finally:
        oleaut32.SysFreeString(bstr_ptr)


class UIABackgroundDriver:
    """UI Automation control patterns with explicit background handling for native buttons."""

    def __init__(self, *, point_timeout_ms: int | None = None):
        apartment = COINIT_MULTITHREADED if point_timeout_ms is not None else COINIT_APARTMENTTHREADED
        hr = ole32.CoInitializeEx(None, apartment)
        if hr < 0 and hr != RPC_E_CHANGED_MODE:
            raise OSError(f"CoInitializeEx failed: hr={hr:#x}")
        self._com_initialized = hr >= 0
        self._uia = ctypes.c_void_p()
        self._preview_cache = None
        self._capture_cache = None
        self._pick_snapshot = None
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(CLSID_CUIAutomation8),
                None,
                CLSCTX_INPROC_SERVER,
                ctypes.byref(IID_IUIAutomation2),
                ctypes.byref(self._uia),
            )
            if hr < 0 or not self._uia.value:
                raise OSError(f"CoCreateInstance(CUIAutomation8) failed: hr={hr:#x}")
            # UIA otherwise focuses targets before performing actions such as SetValue.
            hr = _vtable_call(self._uia, UIA_PUT_AUTO_SET_FOCUS, ctypes.c_long, (wintypes.BOOL,), False)
            if hr < 0:
                raise OSError(f"IUIAutomation2::put_AutoSetFocus failed: hr={hr:#x}")
            if point_timeout_ms is not None:
                for setter in (UIA_PUT_CONNECTION_TIMEOUT, UIA_PUT_TRANSACTION_TIMEOUT):
                    hr = _vtable_call(self._uia, setter, ctypes.c_long, (wintypes.DWORD,), point_timeout_ms)
                    if hr < 0:
                        raise OSError(f"IUIAutomation2 timeout configuration failed: hr={hr:#x}")
                self._preview_cache = self._create_point_cache(UIA_PREVIEW_PROPERTIES)
                self._capture_cache = self._create_point_cache(UIA_CAPTURE_PROPERTIES, include_patterns=True)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        _com_release(self._preview_cache)
        _com_release(self._capture_cache)
        self._preview_cache = self._capture_cache = None
        _com_release(self._uia)
        self._uia = ctypes.c_void_p()
        if self._com_initialized:
            self._com_initialized = False
            ole32.CoUninitialize()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _element_from_handle(self, hwnd: int) -> ctypes.c_void_p:
        el = ctypes.c_void_p()
        hr = _vtable_call(
            self._uia, 6, ctypes.c_long,
            (wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)),
            hwnd, ctypes.byref(el),
        )
        if hr < 0 or not el.value:
            raise OSError(f"IUIAutomation::ElementFromHandle({hwnd:#x}) failed: hr={hr:#x}")
        return el

    def _create_true_condition(self) -> ctypes.c_void_p:
        cond = ctypes.c_void_p()
        hr = _vtable_call(
            self._uia, 21, ctypes.c_long,
            (ctypes.POINTER(ctypes.c_void_p),),
            ctypes.byref(cond),
        )
        if hr < 0 or not cond.value:
            raise OSError(f"IUIAutomation::CreateTrueCondition failed: hr={hr:#x}")
        return cond

    def _create_point_cache(self, properties, *, include_patterns=False):
        cache = ctypes.c_void_p()
        hr = _vtable_call(self._uia, 20, ctypes.c_long, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(cache))
        if hr < 0 or not cache.value:
            raise OSError(f"IUIAutomation::CreateCacheRequest failed: hr={hr:#x}")
        try:
            for property_id in properties:
                hr = _vtable_call(cache, 3, ctypes.c_long, (ctypes.c_int,), property_id)
                if hr < 0:
                    raise OSError(f"IUIAutomationCacheRequest::AddProperty failed: hr={hr:#x}")
            if include_patterns:
                for _, pattern_id, _ in UIA_PATTERNS:
                    hr = _vtable_call(cache, 4, ctypes.c_long, (ctypes.c_int,), pattern_id)
                    if hr < 0:
                        raise OSError(f"IUIAutomationCacheRequest::AddPattern failed: hr={hr:#x}")
        except Exception:
            _com_release(cache)
            raise
        return cache

    def _get_pattern(self, el: ctypes.c_void_p, pattern_id: int, iid: GUID, *, cached=False) -> ctypes.c_void_p | None:
        unk = ctypes.c_void_p()
        hr = _vtable_call(
            el, 17 if cached else 16, ctypes.c_long,
            (ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
            pattern_id, ctypes.byref(unk),
        )
        if hr < 0 or not unk.value:
            return None
        try:
            return _com_qi(unk, iid)
        finally:
            _com_release(unk)

    def _read_element_info(self, el: ctypes.c_void_p, *, cached=False, preview=False) -> dict:
        offset = UIA_CACHED_PROPERTY_OFFSET if cached else 0

        def read(slot, data_type):
            result = data_type()
            _vtable_call(el, slot + offset, ctypes.c_long, (ctypes.POINTER(data_type),), ctypes.byref(result))
            return result

        ctype = read(21, ctypes.c_int).value
        rect = read(43, wintypes.RECT)
        info = {
            "pid": read(20, ctypes.c_int).value,
            "name": _bstr_to_str(read(23, ctypes.c_void_p)),
            "controlType": ctype,
            "controlTypeName": CONTROL_TYPE_NAMES.get(ctype, str(ctype)),
            "nativeHwnd": int(read(36, wintypes.HWND).value or 0),
            "offscreen": bool(read(38, wintypes.BOOL).value),
            "rect": {
                "left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom,
                "width": rect.right - rect.left, "height": rect.bottom - rect.top,
            },
        }
        if preview:
            return info
        patterns = []
        for name, pattern_id, iid in UIA_PATTERNS:
            pattern = self._get_pattern(el, pattern_id, iid, cached=cached)
            if pattern is not None:
                patterns.append(name)
                _com_release(pattern)
        info.update(
            automationId=_bstr_to_str(read(29, ctypes.c_void_p)),
            className=_bstr_to_str(read(30, ctypes.c_void_p)),
            isEnabled=bool(read(28, wintypes.BOOL).value),
            isPassword=bool(read(35, wintypes.BOOL).value),
            supportedPatterns=patterns,
            backgroundCapable=bool(patterns),
        )
        return info

    def element_from_point(self, x: int, y: int, *, preview=False) -> dict | None:
        """Read UIA metadata for the control under screen coordinates (x, y) without focusing it."""
        pt = wintypes.POINT(int(x), int(y))
        el = ctypes.c_void_p()
        cache = self._preview_cache if preview else self._capture_cache
        if cache:
            hr = _vtable_call(self._uia, 11, ctypes.c_long,
                              (wintypes.POINT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                              pt, cache, ctypes.byref(el))
        else:
            hr = _vtable_call(self._uia, 7, ctypes.c_long, (wintypes.POINT, ctypes.POINTER(ctypes.c_void_p)),
                              pt, ctypes.byref(el))
        if hr < 0 or not el.value:
            return None
        try:
            return self._read_element_info(el, cached=bool(cache), preview=preview)
        finally:
            _com_release(el)

    @staticmethod
    def _array_element(array, index):
        element = ctypes.c_void_p()
        hr = _vtable_call(array, 4, ctypes.c_long,
                          (ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)), index, ctypes.byref(element))
        return element if hr >= 0 and element.value else None

    def _pick_array(self, hwnd):
        root = self._element_from_handle(hwnd)
        condition = None
        array = ctypes.c_void_p()
        try:
            condition = self._create_true_condition()
            hr = _vtable_call(
                root, 8, ctypes.c_long,  # IUIAutomationElement::FindAllBuildCache
                (ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                TreeScope_Subtree, condition, self._preview_cache, ctypes.byref(array),
            )
            if hr >= 0 and array.value:
                return array
            _com_release(array)
            return None
        finally:
            _com_release(condition)
            _com_release(root)

    def _pick_candidates(self, array):
        length = ctypes.c_int()
        hr = _vtable_call(array, 3, ctypes.c_long, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(length))
        if hr < 0 or length.value > MAX_PICK_ELEMENTS:
            return []
        candidates = []
        for index in range(length.value):
            element = self._array_element(array, index)
            if element is None:
                continue
            try:
                info = self._read_element_info(element, cached=True, preview=True)
                if (not info["offscreen"] and info["controlTypeName"] in PICKABLE_UIA_TYPES
                        and info["rect"]["width"] > 2 and info["rect"]["height"] > 2):
                    candidates.append((index, info))
            finally:
                _com_release(element)
        return candidates

    @staticmethod
    def _narrowest_hit(candidates, x, y, container):
        def contains(outer, inner):
            return (outer["left"] <= inner["left"] and outer["top"] <= inner["top"]
                    and inner["right"] <= outer["right"] and inner["bottom"] <= outer["bottom"])

        hits = [(index, info) for index, info in candidates if contains(container, info["rect"])
                and info["rect"]["left"] <= x < info["rect"]["right"]
                and info["rect"]["top"] <= y < info["rect"]["bottom"]]
        if not hits:
            return None
        index, info = min(hits, key=lambda hit: hit[1]["rect"]["width"] * hit[1]["rect"]["height"])
        rect = info["rect"]
        if any(other_index != index and (other["rect"] == rect or not contains(other["rect"], rect))
               for other_index, other in hits):
            return None
        return index, info

    def element_in_window_at_point(self, hwnd, x, y, container, *, preview=False):
        """Refine a provider's container-only hit to an unambiguous, visible descendant."""
        if not self._preview_cache:
            return None
        now = time.monotonic()
        snapshot = self._pick_snapshot
        if preview and snapshot and snapshot[0] == hwnd and now < snapshot[1]:
            hit = self._narrowest_hit(snapshot[2], x, y, container)
            return hit[1] if hit else None
        array = self._pick_array(hwnd)
        if array is None:
            return None
        try:
            candidates = self._pick_candidates(array)
            self._pick_snapshot = hwnd, time.monotonic() + PICK_SNAPSHOT_SECONDS, candidates
            hit = self._narrowest_hit(candidates, x, y, container)
            if preview or hit is None:
                return hit[1] if hit else None
            element = self._array_element(array, hit[0])
            if element is None:
                return None
            try:
                info = self._read_element_info(element)
                before = hit[1]
                if not info["offscreen"] and all(info[key] == before[key] for key in ("name", "controlType", "rect")):
                    return info
            finally:
                _com_release(element)
        finally:
            _com_release(array)

    def _iter_elements(self, hwnd: int):
        root = self._element_from_handle(hwnd)
        cond = self._create_true_condition()
        arr = ctypes.c_void_p()
        try:
            hr = _vtable_call(
                root, 6, ctypes.c_long,
                (ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                TreeScope_Subtree, cond, ctypes.byref(arr),
            )
            if hr < 0 or not arr.value:
                return
            length = ctypes.c_int(0)
            _vtable_call(arr, 3, ctypes.c_long, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(length))
            for idx in range(length.value):
                el = self._array_element(arr, idx)
                if el is not None:
                    try:
                        yield el
                    finally:
                        _com_release(el)
        finally:
            _com_release(arr)
            _com_release(cond)
            _com_release(root)

    def inspect_window(self, hwnd: int) -> list[dict]:
        """Return UIA metadata and supported background patterns for all controls in a window."""
        return [self._read_element_info(el) for el in self._iter_elements(hwnd)]

    def _find_matching_element(self, hwnd: int, *, name: str | None = None,
                               automation_id: str | None = None,
                               control_type: str | None = None,
                               class_name: str | None = None):
        for el in self._iter_elements(hwnd):
            info = self._read_element_info(el)
            if name is not None and info["name"] != name:
                continue
            if automation_id is not None and info["automationId"] != automation_id:
                continue
            if control_type is not None and info["controlTypeName"] != control_type:
                continue
            if class_name is not None and info["className"] != class_name:
                continue
            return el, info
        return None, None

    def invoke(self, hwnd: int, **selector) -> dict:
        """Invoke a button/control in the background via UIA InvokePattern (no focus steal)."""
        for el in self._iter_elements(hwnd):
            info = self._read_element_info(el)
            if not _matches(info, selector):
                continue
            pat = self._get_pattern(el, UIA_InvokePatternId, IID_IUIAutomationInvokePattern)
            if pat is None:
                raise RuntimeError(f"Control {info['name']!r} does not support InvokePattern")
            try:
                native = _native_child_button(hwnd, info)
                if native and info["controlTypeName"] == "Button" and user32.GetDlgCtrlID(native) > 0:
                    Win32BackgroundDriver.click_button(native)
                    return info
                hr = _vtable_call(pat, 3, ctypes.c_long, ())
                if hr < 0:
                    raise OSError(f"InvokePattern::Invoke failed: hr={hr:#x}")
                return info
            finally:
                _com_release(pat)
        raise LookupError(f"No UIA control matched {selector!r}")

    def set_value(self, hwnd: int, value: str, **selector) -> dict:
        """Set text/value in the background via UIA ValuePattern (no focus steal)."""
        for el in self._iter_elements(hwnd):
            info = self._read_element_info(el)
            if not _matches(info, selector):
                continue
            pat = self._get_pattern(el, UIA_ValuePatternId, IID_IUIAutomationValuePattern)
            if pat is None:
                raise RuntimeError(f"Control {info['name']!r} does not support ValuePattern")
            bstr = oleaut32.SysAllocString(value)
            try:
                hr = _vtable_call(pat, 3, ctypes.c_long, (ctypes.c_void_p,), bstr)
                if hr < 0:
                    raise OSError(f"ValuePattern::SetValue failed: hr={hr:#x}")
                return info
            finally:
                oleaut32.SysFreeString(bstr)
                _com_release(pat)
        raise LookupError(f"No UIA control matched {selector!r}")

    def get_value(self, hwnd: int, **selector) -> str:
        """Read text/value in the background via UIA ValuePattern."""
        for el in self._iter_elements(hwnd):
            info = self._read_element_info(el)
            if not _matches(info, selector):
                continue
            pat = self._get_pattern(el, UIA_ValuePatternId, IID_IUIAutomationValuePattern)
            if pat is None:
                raise RuntimeError(f"Control {info['name']!r} does not support ValuePattern")
            try:
                bstr = ctypes.c_void_p()
                hr = _vtable_call(pat, 4, ctypes.c_long, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(bstr))
                if hr < 0:
                    raise OSError(f"ValuePattern::CurrentValue failed: hr={hr:#x}")
                return _bstr_to_str(bstr)
            finally:
                _com_release(pat)
        raise LookupError(f"No UIA control matched {selector!r}")

    def toggle(self, hwnd: int, **selector) -> int:
        """Toggle a CheckBox/switch in the background via UIA TogglePattern (no focus steal)."""
        for el in self._iter_elements(hwnd):
            info = self._read_element_info(el)
            if not _matches(info, selector):
                continue
            pat = self._get_pattern(el, UIA_TogglePatternId, IID_IUIAutomationTogglePattern)
            if pat is None:
                raise RuntimeError(f"Control {info['name']!r} does not support TogglePattern")
            try:
                native = _native_child_button(hwnd, info)
                if native and info["controlTypeName"] == "CheckBox":
                    # The native Button provider can still activate its own window during Toggle.
                    kind = user32.GetWindowLongW(native, GWL_STYLE) & BS_TYPEMASK
                    last = BST_INDETERMINATE if kind in {BS_3STATE, BS_AUTO3STATE} else BST_CHECKED
                    state = (_send_msg(native, BM_GETCHECK) + 1) % (last + 1)
                    Win32BackgroundDriver._set_check_state(native, state)
                    return _send_msg(native, BM_GETCHECK)
                hr = _vtable_call(pat, 3, ctypes.c_long, ())
                if hr < 0:
                    raise OSError(f"TogglePattern::Toggle failed: hr={hr:#x}")
                state = ctypes.c_int(0)
                _vtable_call(pat, 4, ctypes.c_long, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(state))
                return int(state.value)
            finally:
                _com_release(pat)
        raise LookupError(f"No UIA control matched {selector!r}")


def _matches(info: dict, selector: dict) -> bool:
    if "name" in selector and selector["name"] is not None and info["name"] != selector["name"]:
        return False
    if "automation_id" in selector and selector["automation_id"] is not None and info["automationId"] != selector["automation_id"]:
        return False
    if "control_type" in selector and selector["control_type"] is not None and info["controlTypeName"] != selector["control_type"]:
        return False
    if "class_name" in selector and selector["class_name"] is not None and info["className"] != selector["class_name"]:
        return False
    return True
