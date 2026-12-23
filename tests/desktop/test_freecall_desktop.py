import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if os.name == "nt":
    from control_forge.freecall import bridge
    from control_forge.freecall.capture import web_step, public
    from control_forge.freecall.runtime import Agent, Desktop


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestDesktop(unittest.TestCase):
    def setUp(self):
        self.step = dict(name="Export", source="CDP", action="点击", role="button",
                         selector="#export", frame=False, _tab=(9222, "test", "SECRET"))
        with patch("control_forge.freecall.runtime.preferences", return_value={"port": 9222, "project": ""}):
            self.app = Desktop(0, lambda _: None)
        self.app.phase = "review"
        self.app.steps = [self.step]
        self.app.session = "current"

    def test_explicit_handoff_isolated_by_connection(self):
        a, b = Agent("demo"), Agent("demo")
        for peer in a, b:
            self.app.dispatch("join", peer)
        self.assertIn("error", a.handle(self.app, "freecall_capture", {}))
        self.app.action(dict(op="share", agent=a.label, purpose="Test export"))
        self.assertNotIn("SECRET", str(self.app.state()))
        self.assertEqual(a.handle(self.app, "freecall_capture", {})["steps"], [public(self.step)])
        self.assertIn("error", b.handle(self.app, "freecall_capture", {}))
        self.assertIn("error", a.handle(self.app, "freecall_verify", {"capture": "stale", "index": 1}))
        self.app.action(dict(op="cancel"))
        self.assertEqual(len(a.shared["steps"]), 1)
        self.app.dispatch("leave", a)
        self.assertNotIn(a.label, self.app.agents)

    def test_no_consent_or_input_tools(self):
        for name in ["confirm", "consent", "approve", "prepare", "delete", "click", "start", "read"]:
            with self.assertRaises(KeyError):
                bridge.validate(name, {})
        with self.assertRaises(ValueError):
            bridge.validate("consult_gpt", {"question": "Test", "confirm": True})
        with self.assertRaises(ValueError):
            bridge.validate("freecall_verify", {"capture": "a", "index": True})
        with self.assertRaises(ValueError):
            bridge.validate("consult_gpt", {"provider": "X", "question": "test"})

    def test_local_save_cannot_restore_live_access(self):
        with tempfile.TemporaryDirectory() as folder, patch(
                "control_forge.freecall.runtime.LIBRARY", Path(folder)):
            self.app.action(dict(op="save", purpose="export"))
            saved = next(Path(folder).glob("*.json"))
            self.assertNotIn("SECRET", saved.read_text(encoding="utf8"))
            self.app.action(dict(op="cancel"))
            self.app.action(dict(op="load", file=str(saved)))
            self.assertEqual(self.app.purpose, "export")
            self.assertEqual(self.app.steps, [public(self.step)])

    def test_web_input_policy(self):
        card = dict(control=dict(tagName="button", name="Demo", value="SECRET",
                                nameSource="jev-auto-capture", jev={"trigger": "left-click"}),
                    ephemeral={"elementToken": "test"}, page={"url": "SECRET"})
        self.assertIsNone(web_step(json.dumps(card), False, None))
        self.assertNotIn("SECRET", str(web_step(json.dumps(card), True, None)))
        card["control"]["type"] = "password"
        self.assertIsNone(web_step(json.dumps(card), True, None))
        card["control"].update(type="text", jev={"trigger": "parameter-input"})
        self.assertIsNone(web_step(json.dumps(card), True, None))

    def test_cancel_and_drain(self):
        job = self.app.job = SimpleNamespace(multi=True)
        self.app.phase = "closing"
        self.app.captured(job, "step", self.step)
        self.app.captured(job, "finished", None)
        self.app.captured(job, "step", self.step)
        self.assertEqual(len(self.app.steps), 2)
        self.assertEqual(self.app.phase, "review")
        self.app.job = job
        self.app.phase = "discard"
        self.app.captured(job, "finished", None)
        self.assertEqual(self.app.steps, [])

    def test_consult_result_is_scoped(self):
        a, b = Agent("a"), Agent("b")
        with patch.object(self.app.consult, "call", return_value={"request_id": "test"}) as call:
            a.handle(self.app, "consult_gpt", {"provider": "gemini", "question": "demo"})
            self.assertIn("error", b.handle(self.app, "consult_result", {"request_id": "test"}))
            self.assertEqual(call.call_count, 1)
            a.handle(self.app, "consult_result", {"request_id": "test"})
            self.assertEqual(call.call_args.args[2], {"request_id": "test", "wait_seconds": 0})
