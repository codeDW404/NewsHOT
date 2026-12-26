"""视频女声克隆接入测试：分段路由、参考音频解析、后处理链。"""

import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src.audio import index_bridge, tts
from src.config import ROOT
from src.podcast.script import HOST_FEMALE, HOST_MALE


class TestVoiceCloneRouting(unittest.TestCase):
    def test_hybrid_dual_sends_only_female_chinese_to_clone(self):
        turns = [
            (HOST_MALE, "本台消息。"),
            (HOST_FEMALE, "国务院常务会议审议通过政策，涉及 Apple Watch 等议题。"),
        ]
        clone_calls = []
        edge_calls = []

        def fake_batch(items, **kwargs):
            clone_calls.append((items, kwargs))
            for item in items:
                Path(item["output"]).write_bytes(b"RIFF0000")

        async def fake_edge(text, output, voice, rate, pitch, volume):
            edge_calls.append((text, voice))
            Path(output).write_bytes(b"ID3")

        def fake_run(args, **kwargs):
            Path(args[-1]).write_bytes(b"ID3")
            return type("R", (), {"returncode": 0, "stderr": b""})()

        with patch("src.audio.index_bridge.synthesize_batch", side_effect=fake_batch), \
             patch("src.audio.tts._edge_tts", side_effect=fake_edge), \
             patch("src.audio.tts._concat_mp3") as mocked_concat, \
             patch("src.audio.tts.subprocess.run", side_effect=fake_run), \
             patch("src.audio.tts._ffmpeg_exe", return_value="ffmpeg"):
            tts._hybrid_dual(turns, "out.mp3")

        self.assertEqual(len(clone_calls), 1)
        items, kwargs = clone_calls[0]
        # 女声中文被英文单词切为前后两段，均交给克隆；英文段不走克隆
        self.assertEqual(len(items), 2)
        self.assertTrue(all(item["lang"] == "ZH" for item in items))
        self.assertIn("国务院常务会议审议通过政策", items[0]["text"])
        self.assertNotIn("Apple Watch", "".join(item["text"] for item in items))
        self.assertEqual(kwargs["steps"], 25)

        # 男声中文 + 男女英文片段走 Edge
        voices = [voice for _, voice in edge_calls]
        self.assertIn(tts.DEFAULT_VOICE_MALE, voices)
        self.assertIn(tts.DEFAULT_VOICE_EN_FEMALE, voices)
        self.assertTrue(any("Apple Watch" in text for text, _ in edge_calls))

        slots = mocked_concat.call_args.args[0]
        self.assertEqual(len(slots), 4)

    def test_clone_filter_does_not_cut_sweet_highs(self):
        self.assertNotIn("f=3200:t=q:w=1.0:g=-4", tts.CLONE_HARDEN_FILTER)
        self.assertIn("loudnorm", tts.CLONE_HARDEN_FILTER)

    def test_clone_filter_suppresses_diffusion_noise(self):
        for token in ("highpass", "afftdn", "deesser", "highshelf=f=6000:g=-3"):
            self.assertIn(token, tts.CLONE_HARDEN_FILTER)

    def test_default_clone_steps_is_official_quality_setting(self):
        self.assertEqual(tts._hybrid_dual.__defaults__[-1], 25)
        self.assertEqual(index_bridge.synthesize_batch.__defaults__[-1], 25)

    def test_synthesize_hybrid_resolves_relative_ref(self):
        settings = {
            "audio": {
                "enabled": True, "engine": "hybrid",
                "clone_ref": "assets/voice_refs/female_news_01_short.wav",
                "clone_steps": 8,
            }
        }
        with patch("src.audio.tts._hybrid_dual") as mocked:
            result = tts.synthesize("男声：测试\n女声：播报", "2026-12-26", settings)
        self.assertIsNotNone(result)
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["ref_wav"], ROOT / "assets/voice_refs/female_news_01_short.wav")
        self.assertEqual(kwargs["steps"], 8)

    def test_default_ref_exists(self):
        self.assertTrue(index_bridge.DEFAULT_REF.is_file())


if __name__ == "__main__":
    unittest.main()
