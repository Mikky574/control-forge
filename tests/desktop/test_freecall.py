import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from control_forge.desktop import freecall


class FreecallTests(unittest.TestCase):
    def test_only_public_fields_reach_dashboard(self):
        item = dict(kind="change", view=dict(sessionRows=4, readable=6, value="private"),
                    controls=dict(input="Edit", sendMatches=2, name="private"),
                    diff=dict(chatChanged=True, appendCandidates=2))
        values, event = freecall.summarize(item)
        self.assertEqual(values, ("4", "6", "已找到", "多个匹配"))
        self.assertEqual(event, "已切换对话")
        item["diff"]["chatChanged"] = False
        self.assertIn("候选", freecall.summarize(item)[1])

    def test_only_plugin_assets_are_staged(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            binary = base / "sample"
            binary.write_bytes(b"fixture")
            market = freecall.stage_market(base, binary)
            root = market / "wechat-study"
            self.assertEqual(market, freecall.stage_market(base, binary))
            config = json.loads((root / ".zcode-plugin/plugin.json").read_text(encoding="utf8"))
            self.assertEqual(config["extension"]["grants"], ["sessions.read"])
            self.assertEqual(config["extension"]["contributes"]["views"][0]["id"], "freecall")
            self.assertEqual((root / "Observer.exe").read_bytes(), b"fixture")
            self.assertFalse((root / "verify.mjs").exists())
            self.assertFalse((root / "wechat-session.json").exists())
            local = root / "dashboard.html"
            local.write_text("edited", encoding="utf8")
            with self.assertRaises(ValueError):
                freecall.stage_market(base, binary)
            self.assertEqual(local.read_text(), "edited")

    @patch("control_forge.desktop.freecall.subprocess.run")
    def test_does_not_infer_installation_from_exit_code(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "not plugin data"
        with self.assertRaises(ValueError):
            freecall.installed_plugin(["fake"])

    def test_invalid_duration_cannot_launch(self):
        with self.assertRaises(ValueError):
            freecall.observe(999, None, None)
