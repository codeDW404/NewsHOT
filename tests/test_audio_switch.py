"""「生成 MP3 音频」临时开关必须决定本次运行是否合成，不勾选就不生成。"""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src import handler
from src.weather.weather import unavailable_weather


class AudioSwitchTest(unittest.TestCase):
    def test_resolve_audio_enabled(self):
        self.assertTrue(handler._resolve_audio_enabled({"audio": {"enabled": True}}, None))
        self.assertFalse(handler._resolve_audio_enabled({"audio": {"enabled": True}}, False))
        self.assertTrue(handler._resolve_audio_enabled({"audio": {"enabled": False}}, True))
        self.assertFalse(handler._resolve_audio_enabled({}, None))

    def _run_with_spy(self, audio):
        """跑一次 demo 流水线，记录传给语音层的本次开关值。"""
        captured = []

        def spy(_script, _date_str, settings):
            captured.append(settings["audio"]["enabled"])
            return None

        settings = handler.load_settings()
        settings["audio"]["enabled"] = True
        with patch.object(handler, "load_settings", return_value=settings), \
             patch.object(handler, "get_weather", return_value=unavailable_weather("北京")), \
             patch.object(handler, "localize_items", side_effect=lambda items, cfg: (
                 items, {"translated": 0, "failed": 0, "unchanged": len(items)})), \
             patch.object(handler, "enrich_summaries", side_effect=lambda items, cfg: (
                 items, {"attempted": 0, "enriched": 0})), \
             patch.object(handler, "save_script", return_value="fake.md"), \
             patch.object(handler, "_dump", return_value="fake.json"), \
             patch.object(handler, "synthesize", side_effect=spy):
            handler.run(demo=True, audio=audio)
        return captured

    def test_unchecked_switch_disables_this_run(self):
        self.assertEqual(self._run_with_spy(False), [False])

    def test_checked_switch_enables_this_run(self):
        self.assertEqual(self._run_with_spy(True), [True])

    def test_missing_switch_follows_configuration(self):
        self.assertEqual(self._run_with_spy(None), [True])


if __name__ == "__main__":
    unittest.main()
