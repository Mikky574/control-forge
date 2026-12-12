"""Self-tests & regression guards for browser-level cross-tab event recording."""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control_forge.browser.cross_tab_session import BrowserTargetWatcher, CrossTabSession, is_ordinary_http_url
from control_forge import app as picker_app


def _ws_send_text(conn: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    header = bytearray([0x81])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    conn.sendall(bytes(header) + payload)


def _ws_recv_frame(conn: socket.socket, timeout: float = 3.0) -> str:
    conn.settimeout(timeout)
    head = conn.recv(2)
    if len(head) < 2:
        raise EOFError("closed")
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", conn.recv(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", conn.recv(8))[0]
    mask = conn.recv(4) if masked else b""
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            break
        data.extend(chunk)
    if masked:
        data = bytearray(b ^ mask[i % 4] for i, b in enumerate(data))
    return data.decode("utf-8", errors="replace")


class _MockBrowserCDPServer:
    """Loopback HTTP discovery and WebSocket upgrade served on one endpoint."""

    def __init__(self):
        self.received_commands: list[dict] = []
        self._ws_conn: socket.socket | None = None
        self._cmd_ready = threading.Event()
        self._stop = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                if handler.path == "/json/version":
                    # Forwarded Chrome can advertise a different port.
                    body = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/browser/test"}).encode("utf-8")
                    handler.send_response(200)
                    handler.send_header("Content-Type", "application/json")
                    handler.send_header("Content-Length", str(len(body)))
                    handler.end_headers()
                    handler.wfile.write(body)
                elif handler.path == "/devtools/browser/test":
                    key = handler.headers["Sec-WebSocket-Key"]
                    accept = base64.b64encode(hashlib.sha1(
                        (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                    ).digest()).decode("ascii")
                    handler.send_response(101)
                    handler.send_header("Upgrade", "websocket")
                    handler.send_header("Connection", "Upgrade")
                    handler.send_header("Sec-WebSocket-Accept", accept)
                    handler.end_headers()
                    self._serve_ws(handler.connection)
                else:
                    handler.send_error(404)

            def log_message(handler, *_):
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self._http.server_address[1]}"
        self._http_thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._http_thread.start()

    def _serve_ws(self, conn):
        self._ws_conn = conn
        msg = json.loads(_ws_recv_frame(conn))
        self.received_commands.append(msg)
        _ws_send_text(conn, json.dumps({"id": msg["id"], "result": {}}))
        self._cmd_ready.set()
        self._stop.wait(5.0)

    def push_event(self, method: str, params: dict) -> None:
        assert self._cmd_ready.wait(3.0), "Watcher did not send Target.setDiscoverTargets in time"
        assert self._ws_conn is not None
        _ws_send_text(self._ws_conn, json.dumps({"method": method, "params": params}))

    def close(self) -> None:
        self._stop.set()
        self._http.shutdown()
        self._http.server_close()


class CrossTabSessionTests(unittest.TestCase):
    def test_is_ordinary_http_url(self):
        self.assertTrue(is_ordinary_http_url("https://example.com/orders"))
        self.assertTrue(is_ordinary_http_url("http://127.0.0.1:8080/"))
        self.assertFalse(is_ordinary_http_url("about:blank"))
        self.assertFalse(is_ordinary_http_url("chrome://settings"))
        self.assertFalse(is_ordinary_http_url("devtools://devtools/bundled/inspector.html"))
        self.assertFalse(is_ordinary_http_url(""))
        self.assertFalse(is_ordinary_http_url(None))

    def test_immediate_http_popup_follow_and_jev_propagation(self):
        session = CrossTabSession("T1", "https://shop.example/list", "List", jev_capture=True)
        action = session.on_target_created({
            "targetId": "T2",
            "type": "page",
            "openerId": "T1",
            "url": "https://shop.example/detail/42",
            "title": "Detail 42",
        })
        self.assertIsNotNone(action)
        self.assertEqual(action["action"], "attach")
        self.assertEqual(action["reason"], "popup-opened")
        self.assertEqual(action["fromTargetId"], "T1")
        self.assertEqual(action["toTargetId"], "T2")
        self.assertTrue(action["preserveJevCapture"])
        self.assertEqual(session.active_target_id, "T2")

    def test_delayed_about_blank_popup_follows_on_navigation(self):
        session = CrossTabSession("T1", "https://shop.example/list", "List")
        session.set_jev_capture(True)
        # Initial targetCreated is about:blank -> wait for real URL
        self.assertIsNone(session.on_target_created({
            "targetId": "T2",
            "type": "page",
            "openerId": "T1",
            "url": "about:blank",
            "title": "",
        }))
        self.assertEqual(session.active_target_id, "T1")

        # Still non-HTTP -> ignore
        self.assertIsNone(session.on_target_info_changed({
            "targetId": "T2",
            "type": "page",
            "url": "chrome://newtab",
            "title": "New Tab",
        }))

        # Navigates to real HTTPS page -> emit follow
        action = session.on_target_info_changed({
            "targetId": "T2",
            "type": "page",
            "url": "https://shop.example/checkout",
            "title": "Checkout",
        })
        self.assertIsNotNone(action)
        self.assertEqual(action["toTargetId"], "T2")
        self.assertEqual(action["reason"], "popup-opened")
        self.assertTrue(action["preserveJevCapture"])
        self.assertEqual(session.active_target_id, "T2")

    def test_unrelated_tabs_and_non_page_targets_ignored(self):
        session = CrossTabSession("T1", "https://shop.example/list", "List")
        self.assertIsNone(session.on_target_created({
            "targetId": "T_OTHER",
            "type": "page",
            "openerId": "T_UNRELATED",
            "url": "https://other.example/",
        }))
        self.assertIsNone(session.on_target_created({
            "targetId": "T_NO_OPENER",
            "type": "page",
            "url": "https://other.example/",
        }))
        self.assertIsNone(session.on_target_created({
            "targetId": "SW1",
            "type": "service_worker",
            "openerId": "T1",
            "url": "https://shop.example/sw.js",
        }))
        self.assertEqual(session.active_target_id, "T1")
        self.assertEqual(list(session.tracked_targets.keys()), ["T1"])

    def test_multihop_chain_and_grandparent_fallback_on_close(self):
        session = CrossTabSession("A", "https://app.example/a", "A", jev_capture=True)
        # A -> B -> C
        act_b = session.on_target_created({"targetId": "B", "type": "page", "openerId": "A", "url": "https://app.example/b", "title": "B"})
        self.assertEqual(act_b["toTargetId"], "B")
        act_c = session.on_target_created({"targetId": "C", "type": "page", "openerId": "B", "url": "https://app.example/c", "title": "C"})
        self.assertEqual(act_c["toTargetId"], "C")
        self.assertEqual(session.active_target_id, "C")

        # Closing inactive B while C is active should not switch away from C
        self.assertIsNone(session.on_target_destroyed("B"))
        self.assertEqual(session.active_target_id, "C")

        # Closing active C should skip dead B and fall back to alive A
        ret = session.on_target_destroyed("C")
        self.assertIsNotNone(ret)
        self.assertEqual(ret["reason"], "popup-closed-return")
        self.assertEqual(ret["fromTargetId"], "C")
        self.assertEqual(ret["toTargetId"], "A")
        self.assertTrue(ret["preserveJevCapture"])
        self.assertEqual(session.active_target_id, "A")

    def test_record_capture_and_snapshot_timeline(self):
        session = CrossTabSession("A", "https://app.example/a", "A")
        session.record_capture("A", "cap-1", jev_kind="navigation_link", trigger="left-click")
        session.on_target_created({"targetId": "B", "type": "page", "openerId": "A", "url": "https://app.example/b", "title": "B"})
        session.record_capture("B", "cap-2", jev_kind="search_input", trigger="input+enter")
        snap = session.snapshot()
        self.assertEqual(snap["schemaVersion"], 1)
        self.assertEqual(snap["rootTargetId"], "A")
        self.assertEqual(snap["activeTargetId"], "B")
        types = [e["type"] for e in snap["events"]]
        self.assertEqual(types, ["session-started", "capture-recorded", "tab-transition", "capture-recorded"])
        # Must be strictly JSON-serializable
        encoded = json.dumps(snap, ensure_ascii=False)
        self.assertIn("cap-2", encoded)


class BrowserTargetWatcherTests(unittest.TestCase):
    def test_watcher_receives_cdp_target_lifecycle_events_with_proxy_enabled(self):
        server = _MockBrowserCDPServer()
        self.addCleanup(server.close)

        session = CrossTabSession("T_ROOT", "https://demo.example/home", "Home", jev_capture=True)
        actions: list[dict] = []
        done = threading.Event()

        def on_action(action: dict):
            actions.append(action)
            if len(actions) >= 2:
                done.set()

        def on_event(event: dict):
            action = session.on_browser_event(event)
            if action:
                on_action(action)

        watcher = BrowserTargetWatcher(server.endpoint, on_event)
        self.addCleanup(watcher.close)
        with patch.dict(os.environ, {
            "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": "",
        }):
            watcher.start()

        # Push about:blank -> navigate -> destroy
        server.push_event("Target.detachedFromTarget", {"sessionId": "child-session"})
        server.push_event("Target.targetCreated", {
            "targetInfo": {"targetId": "T_POP", "type": "page", "openerId": "T_ROOT", "url": "about:blank", "title": ""}
        })
        server.push_event("Target.targetInfoChanged", {
            "targetInfo": {"targetId": "T_POP", "type": "page", "url": "https://demo.example/popup", "title": "Popup"}
        })
        server.push_event("Target.targetDestroyed", {"targetId": "T_POP"})

        self.assertTrue(done.wait(4.0), f"Expected 2 actions, got {actions}")
        self.assertEqual(server.received_commands[0]["method"], "Target.setDiscoverTargets")
        self.assertEqual(server.received_commands[0]["params"], {"discover": True})
        self.assertEqual(actions[0]["reason"], "popup-opened")
        self.assertEqual(actions[0]["toTargetId"], "T_POP")
        self.assertTrue(actions[0]["preserveJevCapture"])
        self.assertEqual(actions[1]["reason"], "popup-closed-return")
        self.assertEqual(actions[1]["toTargetId"], "T_ROOT")


class PickerAppCrossTabWiringTests(unittest.TestCase):
    def test_jev_state_binding_syncs_cross_tab_session_and_persists_on_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = object.__new__(picker_app.PickerApp)
            stub._cross_tab_session = CrossTabSession("T1", "https://example.com/a", "A")
            stub._target_watcher = None
            stub._cross_tab_following = False
            stub.workspace_value = tmp

            # Simulate page_picker.js toggling JEV ON via Runtime.bindingCalled
            stub._handle_cdp({
                "method": "Runtime.bindingCalled",
                "params": {
                    "name": picker_app.JEV_STATE_BINDING,
                    "payload": json.dumps({"schemaVersion": 1, "jevCapture": True}),
                },
            })
            self.assertTrue(stub._cross_tab_session.jev_capture)

            # Simulate popup transition so snapshot has a transition worth persisting
            action = stub._cross_tab_session.on_target_created({
                "targetId": "T2", "type": "page", "openerId": "T1", "url": "https://example.com/b", "title": "B"
            })
            self.assertTrue(action["preserveJevCapture"])

            # Stopping watcher persists .handoffs/cross-tab-latest.json and clears state
            stub._stop_cross_tab_watcher(persist=True)
            self.assertIsNone(stub._cross_tab_session)
            saved = Path(tmp) / ".handoffs" / "cross-tab-latest.json"
            self.assertTrue(saved.is_file())
            data = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(data["activeTargetId"], "T2")
            self.assertTrue(data["jevCapture"])

    def test_handle_cross_tab_follow_guards_stale_or_inactive_state(self):
        stub = object.__new__(picker_app.PickerApp)
        session = CrossTabSession("T1", "https://example.com/a", "A")
        stub._cross_tab_session = session
        stub.capture_enabled = False
        stub.closing = False
        stub.closed = False
        stub.connecting = False
        stub._cross_tab_following = False
        stub._page_stop_pending = False
        stub.current_target = {"id": "T1"}
        stub.client = Mock(connected=True)
        stub.connection_generation = 1
        called = []
        stub._background = lambda fn: called.append(fn)

        # Capture disabled -> ignored
        stub._handle_cross_tab_follow({"sessionId": session.session_id, "toTargetId": "T2"})
        self.assertEqual(called, [])

        # Wrong sessionId -> ignored
        stub.capture_enabled = True
        stub._handle_cross_tab_follow({"sessionId": "xtab-other", "toTargetId": "T2"})
        self.assertEqual(called, [])

        # Same target -> ignored
        stub._handle_cross_tab_follow({"sessionId": session.session_id, "toTargetId": "T1"})
        self.assertEqual(called, [])

    def test_page_socket_closes_before_browser_destroy_event(self):
        stub = object.__new__(picker_app.PickerApp)
        session = CrossTabSession("T1", "https://example.com/a", jev_capture=True)
        session.on_target_created({
            "targetId": "T2", "type": "page", "openerId": "T1", "url": "https://example.com/b",
        })
        stub._cross_tab_session = session
        stub._page_stop_pending = stub.closing = False
        stub._log = Mock()
        stub._reset_connection = Mock()
        stub._handle_cross_tab_follow = Mock(return_value=True)

        stub._handle_cdp({"method": "CDP.disconnected", "params": {"reason": "target_closed", "targetId": "T2"}})

        stub._reset_connection.assert_not_called()
        action = stub._handle_cross_tab_follow.call_args.args[0]
        self.assertEqual(action["toTargetId"], "T1")
        self.assertTrue(action["preserveJevCapture"])
        self.assertIsNone(session.on_browser_event({
            "method": "Target.targetDestroyed", "params": {"targetId": "T2"},
        }))

    def test_popup_closing_while_save_is_pending_does_not_cancel_opener_capture(self):
        stub = object.__new__(picker_app.PickerApp)
        session = CrossTabSession("T1", "https://example.com/a")
        stub._cross_tab_session = session
        stub._page_stop_pending = stub.closing = stub.closed = stub.connecting = False
        stub.capture_enabled = True
        stub.current_target = {"id": "T1"}
        stub.client = Mock(connected=True)
        stub._save_lock = threading.RLock()
        stub._pending_saves = {"save": 1}
        stub._background = Mock()

        opened = session.on_target_created({
            "targetId": "T2", "type": "page", "openerId": "T1", "url": "https://example.com/b",
        })
        self.assertTrue(stub._handle_cross_tab_follow(opened))
        self.assertEqual(stub._pending_cross_tab_follow, opened)
        stub._handle_cross_tab_follow(session.on_target_destroyed("T2"))
        stub._pending_saves.clear()

        self.assertFalse(stub._resume_cross_tab_follow())
        stub._background.assert_not_called()

    def test_security_setting_block_sensitive_capture_validation(self):
        from control_forge.picker_settings import SettingsError, clean_settings
        cleaned_true = clean_settings({"schemaVersion": 1, "blockSensitiveCapture": True})
        self.assertIs(cleaned_true["blockSensitiveCapture"], True)
        cleaned_false = clean_settings({"schemaVersion": 1, "blockSensitiveCapture": False})
        self.assertIs(cleaned_false["blockSensitiveCapture"], False)
        with self.assertRaises(SettingsError):
            clean_settings({"schemaVersion": 1, "blockSensitiveCapture": "yes"})


if __name__ == "__main__":
    unittest.main()
