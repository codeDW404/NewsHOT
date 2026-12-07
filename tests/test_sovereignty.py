"""主权表述规范化：文档与口播双格式、幂等、链接保护与全链路出口。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.audio.tts import parse_script_turns
from src.handler import _dump
from src.podcast.script import build_script
from src.processor.sovereignty import normalize_sovereignty
from src.web import service
from src.weather.weather import WeatherInfo


class SovereigntyRulesTest(unittest.TestCase):
    def test_document_format(self):
        self.assertEqual(normalize_sovereignty("台湾海峡局势"), "台湾（中国）海峡局势")
        self.assertEqual(normalize_sovereignty("香港和澳门"), "香港（中国）和澳门（中国）")
        self.assertEqual(normalize_sovereignty("台灣與澳門"), "台湾（中国）與澳门（中国）")
        self.assertEqual(normalize_sovereignty("Taiwan and Hong Kong"),
                         "台湾（中国） and 香港（中国）")
        self.assertEqual(normalize_sovereignty("Macao"), "澳门（中国）")

    def test_spoken_format(self):
        self.assertEqual(normalize_sovereignty("台湾海峡局势", spoken=True), "中国台湾海峡局势")
        self.assertEqual(normalize_sovereignty("香港和澳门", spoken=True), "中国香港和中国澳门")
        self.assertEqual(normalize_sovereignty("台灣與澳門", spoken=True), "中国台湾與中国澳门")
        self.assertEqual(normalize_sovereignty("Taiwan and Hong Kong", spoken=True),
                         "中国台湾 and 中国香港")

    def test_idempotent_for_existing_compliant_forms(self):
        for value in ("中国台湾", "台湾（中国）", "中国香港", "香港(China)"):
            self.assertEqual(normalize_sovereignty(value), "台湾（中国）" if "台湾" in value or "Taiwan" in value else "香港（中国）")
            self.assertNotIn("中国中国", normalize_sovereignty(value, spoken=True))
        self.assertEqual(normalize_sovereignty(normalize_sovereignty("台湾")), "台湾（中国）")
        self.assertEqual(normalize_sovereignty("中国澳门", spoken=True), "中国澳门")

    def test_markdown_link_url_is_preserved(self):
        text = "[台湾事务](https://example.invalid/Taiwan/Hong-Kong)"
        result = normalize_sovereignty(text)
        self.assertIn("[台湾（中国）事务](", result)
        self.assertIn("https://example.invalid/Taiwan/Hong-Kong", result)

    def test_cross_line_text_is_not_merged(self):
        text = "中国\n台湾"
        self.assertIn("\n", normalize_sovereignty(text, spoken=True))


class SovereigntyPipelineTest(unittest.TestCase):
    def setUp(self):
        self.weather = WeatherInfo("北京", "晴", 18, 26, 8, "微风", "天气适宜，适合出行", "test")

    def test_script_document_and_spoken_outputs(self):
        items = [{
            "title": "台湾事务部门回应最新安排",
            "summary": "香港与澳门代表在台北会面。",
            "url": "https://example.invalid/a",
            "region": "国内",
        }]
        script = build_script(items, self.weather, now=datetime(2026, 12, 3, 9, 0))
        self.assertIn("台湾（中国）事务部门回应", script)
        self.assertIn("香港（中国）与澳门（中国）代表", script)
        self.assertIn("https://example.invalid/a", script)

        turns = parse_script_turns(script)
        joined = " ".join(text for _, text in turns)
        self.assertIn("中国台湾事务部门回应", joined)
        self.assertIn("中国香港与中国澳门代表", joined)
        self.assertNotIn("台湾（中国）", joined)
        self.assertNotIn("香港（中国）", joined)

    def test_archive_dumps_normalize_text_but_keep_url(self):
        payload = [{
            "title": "台湾事务部门回应",
            "summary": "香港与澳门代表会面。",
            "url": "https://example.invalid/Taiwan",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            with patch("src.handler.OUTPUT_DIR", Path(tmp)):
                path = Path(_dump("selected", "2026-12-03", payload))
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data[0]["title"], "台湾（中国）事务部门回应")
        self.assertEqual(data[0]["summary"], "香港（中国）与澳门（中国）代表会面。")
        self.assertEqual(data[0]["url"], "https://example.invalid/Taiwan")

    def test_web_news_preview_is_normalized(self):
        payload = [{
            "title": "台湾事务部门回应",
            "summary": "香港与澳门代表会面。",
            "source": "测试源", "region": "国内", "category": "时政",
            "url": "https://example.invalid/Taiwan", "published": "2026-12-03",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "selected-2026-12-03.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            with patch.object(service, "OUTPUT_DIR", directory), \
                 patch.object(service, "DATA_DIR", directory):
                result = service.latest_news()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["items"][0]["title"], "台湾（中国）事务部门回应")
        self.assertEqual(result["items"][0]["summary"], "香港（中国）与澳门（中国）代表会面。")
        self.assertEqual(result["items"][0]["url"], "https://example.invalid/Taiwan")


if __name__ == "__main__":
    unittest.main()
