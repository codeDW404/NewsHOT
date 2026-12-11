"""核心规则与流水线的确定性单元测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.audio.tts import (
    DEFAULT_VOICE_EN_FEMALE, DEFAULT_VOICE_EN_MALE,
    DEFAULT_VOICE_FEMALE, DEFAULT_VOICE_MALE, VOICE_STYLE, HARDEN_FILTER,
    _edge_tts_dual, _index_tts, parse_script_turns, split_language_segments,
)
from src.collectors.article import enrich_summaries, fetch_article_summary, is_public_http_url
from src.collectors.rss import entries_to_items, strip_html
from src.config import load_settings, load_sources
from src.podcast.script import (
    HOST_FEMALE, HOST_MALE, broadcast_summary, build_script, count_cjk,
    format_news_turn, format_opening, is_live_report, normalize_title, save_script,
    scheduled_opening_clock, validate_script,
)
from src.processor.classifier import classify_by_rule, classify_items, classify_region
from src.processor.preprocessor import dedup, preprocess, score_items, similarity, time_decay
from src.processor.translator import clean_text, localize_items, needs_translation, reset_cache
from src.sample_data import sample_items
from src.weather.weather import (
    WeatherInfo, fetch_wttr, format_weather_zh, resolve_location,
    travel_advice, unavailable_weather, wmo_to_text, wind_level, wind_level_number,
    wttr_to_text,
)

NOW = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)


def item(title, source, **kwargs):
    base = {
        "title": title,
        "url": kwargs.get("url", f"https://example.invalid/{source}/{title}"),
        "summary": kwargs.get("summary", "相关方面表示将继续推进该项工作。"),
        "source": source,
        "published": kwargs.get("published", NOW.isoformat()),
        "weight": kwargs.get("weight", 1.0),
    }
    return base


class TestConfiguration(unittest.TestCase):
    def test_17_sources_enabled(self):
        sources = load_sources()
        self.assertEqual(len(sources), 17)
        self.assertTrue(all(s.get("enabled") for s in sources))
        self.assertTrue(all(s.get("channels") for s in sources))
        self.assertTrue(all(s.get("fallback") for s in sources))

    def test_settings_bounds(self):
        settings = load_settings()
        self.assertEqual(settings["lookback_hours"], 24)
        self.assertGreaterEqual(settings["top_n"], 10)
        self.assertLessEqual(settings["top_n"], 20)
        self.assertEqual(settings["domestic_count"], 10)
        self.assertEqual(settings["international_count"], 10)


class TestPreprocessor(unittest.TestCase):
    def test_similarity_skips_length_mismatch(self):
        self.assertEqual(similarity("短标题", "这是一条长度完全不相干的新闻摘要内容"), 0.0)

    def test_time_decay_half_life(self):
        self.assertAlmostEqual(time_decay((NOW - timedelta(hours=24)).isoformat(), NOW), 0.5)
        self.assertAlmostEqual(time_decay(NOW.isoformat(), NOW), 1.0)
        self.assertEqual(time_decay(None, NOW), 0.5)

    def test_dedup_by_url(self):
        first = item("同一条新闻", "新华社", url="https://example.invalid/a")
        second = item("同一条新闻", "路透社", url="https://example.invalid/a")
        result = dedup([first, second])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_count"] if "source_count" in result[0] else 1, 1)
        self.assertEqual(len(result[0]["related_sources"]), 1)

    def test_dedup_by_title_similarity(self):
        first = item("央行宣布维持基准利率不变", "新华社")
        second = item("央行宣布维持基准利率不变。", "路透社")
        result = dedup([first, second])
        self.assertEqual(len(result), 1)

    def test_cross_source_raises_score(self):
        first = item("国际气候融资磋商取得进展", "新华社")
        second = item("国际气候融资磋商取得进展", "路透社")
        merged = dedup([first, second])
        for entry in merged:
            entry["source_count"] = 1 + len(entry.get("related_sources", []))
        scored = score_items(merged, NOW)
        single = score_items([item("另一条独立新闻", "BBC")], NOW)
        self.assertEqual(scored[0]["source_count"], 2)
        self.assertGreater(scored[0]["score"], single[0]["score"])

    def test_entertainment_blocked(self):
        news = [
            item("某明星主演电影票房创纪录", "娱乐频道"),
            item("央行维持基准利率不变", "新华社"),
        ]
        kept, blocked = classify_items(news)
        self.assertEqual(blocked, 1)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["category"], "财经")

    def test_preprocess_selects_top_n(self):
        settings = load_settings()
        settings["top_n"] = 10
        selected, stats, ranked = preprocess(sample_items(now=NOW), settings, now=NOW)
        self.assertEqual(len(selected), 10)
        self.assertEqual(stats["original"], 20)
        self.assertEqual(stats["domestic_selected"], 10)
        self.assertGreaterEqual(len(ranked), 10)
        self.assertTrue(all(i["score"] >= j["score"] for i, j in zip(ranked, ranked[1:])))

    def test_region_split_puts_domestic_first(self):
        settings = load_settings()
        settings["top_n"] = 4
        settings["domestic_count"] = 2
        settings["international_count"] = 2
        selected, stats, _ = preprocess(sample_items(now=NOW), settings, now=NOW)
        self.assertEqual([i["region"] for i in selected],
                         ["国内", "国内", "国际", "国际"])
        self.assertEqual(stats["domestic_selected"], 2)
        self.assertEqual(stats["international_selected"], 2)

    def test_region_classification(self):
        self.assertEqual(classify_region({"title": "国务院部署冬季民生保障"}), "国内")
        self.assertEqual(classify_region({"title": "以色列举行联合政府谈判"}), "国际")

    def test_source_diversity_cap(self):
        settings = load_settings()
        settings["top_n"] = 10
        settings["domestic_count"] = 0
        settings["international_count"] = 2
        settings["max_per_source"] = 2
        topics = ["央行加息", "芯片出口管制", "联合国气候谈判", "股市大幅波动",
                  "无人机交付", "跨境铁路通车", "粮食安全评估", "海上安全倡议"]
        many = [item(topic, "塔斯社", summary=f"{topic}的后续安排由主管部门另行公布。")
                for topic in topics]
        selected, stats, _ = preprocess(many, settings, now=NOW)
        self.assertEqual(len(selected), 2)
        self.assertEqual(stats["diversity_filtered"], 5)


class TestTranslator(unittest.TestCase):
    def setUp(self):
        reset_cache()

    def tearDown(self):
        reset_cache()

    @staticmethod
    def fake_translation(text="乌克兰袭击导致库尔斯克地区三人死亡"):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "responseStatus": 200,
            "responseData": {"translatedText": text},
        }
        return response

    def test_needs_translation(self):
        self.assertTrue(needs_translation("Ukrainian attack kills three people"))
        self.assertFalse(needs_translation("乌克兰袭击导致三人死亡"))
        self.assertFalse(needs_translation(""))

    def test_clean_text_removes_annotations_and_transliterates_names(self):
        cleaned = clean_text("🔴 加迪·艾森科特（Gadi Eisenkot）与Noga Tarnopolsky会面")
        self.assertNotIn("🔴", cleaned)
        self.assertNotIn("（Gadi Eisenkot）", cleaned)
        self.assertIn("诺加·塔尔诺波尔斯基", cleaned)

    def test_localize_title_source_and_keep_original(self):
        settings = load_settings()
        items = [{"title": "Ukrainian attack kills three people", "summary": "",
                  "source": "France 24"}]
        with patch("src.processor.translator.requests.get",
                   return_value=self.fake_translation()), \
             patch("src.processor.translator._save_cache"):
            localized, stats = localize_items(items, settings)
        self.assertEqual(localized[0]["title"], "乌克兰袭击导致库尔斯克地区三人死亡")
        self.assertEqual(localized[0]["title_original"], "Ukrainian attack kills three people")
        self.assertEqual(localized[0]["source"], "法国24台")
        self.assertEqual(stats["translated"], 1)

    def test_cache_hit_skips_second_request(self):
        settings = load_settings()
        text = "Houthis claim five attacks on Saudi targets"
        with patch("src.processor.translator.requests.get",
                   return_value=self.fake_translation("胡塞武装声称发动五次袭击")), \
             patch("src.processor.translator._save_cache"):
            localize_items([{"title": text, "summary": "", "source": "CGTN"}], settings)
        with patch("src.processor.translator.requests.get",
                   side_effect=AssertionError("缓存命中时不应再次请求")):
            localized, _ = localize_items([{"title": text, "summary": "", "source": "CGTN"}],
                                          settings)
        self.assertEqual(localized[0]["title"], "胡塞武装声称发动五次袭击")

    def test_disabled_translator_keeps_original(self):
        settings = load_settings()
        settings["translator"]["enabled"] = False
        with patch("src.processor.translator.requests.get",
                   side_effect=AssertionError("禁用时不应请求翻译接口")):
            localized, _ = localize_items(
                [{"title": "Global markets steady", "summary": "", "source": "BBC"}], settings)
        self.assertEqual(localized[0]["title"], "Global markets steady")
        self.assertEqual(localized[0]["source"], "英国广播公司")


class TestCollectionWindow(unittest.TestCase):
    def test_entries_without_pubdate_are_rejected(self):
        source = {"id": "test", "name": "测试源", "weight": 1.0}
        entries = [
            {"title": "无发布时间", "link": "https://example.invalid/no-date"},
            {"title": "25 小时前", "link": "https://example.invalid/old",
             "published_parsed": (NOW - timedelta(hours=25)).timetuple()[:6]},
            {"title": "2 小时前", "link": "https://example.invalid/new",
             "published_parsed": (NOW - timedelta(hours=2)).timetuple()[:6]},
        ]
        items = entries_to_items(entries, source, NOW - timedelta(hours=24), now=NOW)
        self.assertEqual([i["title"] for i in items], ["2 小时前"])

    def test_future_pubdate_is_rejected(self):
        source = {"id": "test", "name": "测试源", "weight": 1.0}
        entries = [{"title": "未来时间", "link": "https://example.invalid/future",
                    "published_parsed": (NOW + timedelta(days=1)).timetuple()[:6]}]
        self.assertEqual(entries_to_items(entries, source, NOW - timedelta(hours=24), now=NOW), [])

    def test_script_and_style_are_stripped(self):
        self.assertEqual(strip_html("<p>标题</p><script>alert(1)</script>"), "标题")
        self.assertEqual(strip_html("<style>a{}</style>正文"), "正文")

    def test_non_http_link_is_discarded(self):
        source = {"id": "test", "name": "测试源", "weight": 1.0}
        entries = [{"title": "新闻", "link": "javascript:alert(1)",
                    "published_parsed": NOW.timetuple()[:6]}]
        items = entries_to_items(entries, source, NOW - timedelta(hours=24), now=NOW)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "")

    def test_index_tts_passes_text_via_argv(self):
        secret_text = "不该写进代码的播报文本"
        with patch("src.audio.tts.subprocess.run") as mocked:
            _index_tts(secret_text, "out.wav", "python", "D:/Project/Index_TTS", "voice.wav")
        command = mocked.call_args.args[0]
        self.assertIn("sys.argv[2]", command[2])
        self.assertNotIn(secret_text, command[2])
        self.assertEqual(command[3], "voice.wav")


class TestArticleEnrichment(unittest.TestCase):
    def test_public_http_url_rejects_private_address(self):
        self.assertTrue(is_public_http_url("https://example.com/news"))
        self.assertFalse(is_public_http_url("http://127.0.0.1/admin"))
        self.assertFalse(is_public_http_url("javascript:alert(1)"))

    def test_fetch_article_summary_reads_meta_description(self):
        html = (
            '<html><head><meta name="description" '
            'content="诺贝尔奖获得者介绍了帕金森病干预措施的最新研究进展和相关临床考虑。">'
            '</head></html>'
        )
        with patch("src.collectors.article.requests.get") as mocked:
            mocked.return_value.text = html
            summary = fetch_article_summary("https://example.com/news")
        self.assertIn("帕金森病干预措施", summary)

    def test_enrich_summaries_only_touches_short_items(self):
        settings = {"article_fetch": {"enabled": True, "timeout": 8, "max_items": 2}}
        items = [
            {"title": "只有标题", "summary": "", "url": "https://example.com/a"},
            {"title": "已有摘要", "summary": "这是一段已经足够完整的中文新闻报道摘要内容。",
             "url": "https://example.com/b"},
        ]
        with patch("src.collectors.article.fetch_article_summary",
                   return_value="这是从原文页面补全的新闻报道摘要内容。"):
            enriched_items, stats = enrich_summaries(items, settings)
        self.assertEqual(stats["attempted"], 1)
        self.assertEqual(stats["enriched"], 1)
        self.assertIn("原文页面", enriched_items[0]["summary"])
        self.assertIn("已经足够完整", enriched_items[1]["summary"])


class TestLocation(unittest.TestCase):
    def test_auto_mode_requests_chinese_city(self):
        payload = {"success": True, "city": "昆明", "latitude": 25.0, "longitude": 102.7}
        with patch("src.weather.weather.requests.get") as mocked:
            mocked.return_value.json.return_value = payload
            city, lat, lon = resolve_location({"mode": "auto"})
        self.assertEqual((city, lat, lon), ("昆明", 25.0, 102.7))
        self.assertEqual(mocked.call_args.kwargs.get("params"), {"lang": "zh-CN"})

    def test_pinyin_city_is_translated(self):
        payload = {"success": True, "city": "Kunming", "latitude": 25.0, "longitude": 102.7}
        with patch("src.weather.weather.requests.get") as mocked:
            mocked.return_value.json.return_value = payload
            city, _, _ = resolve_location({"mode": "auto"})
        self.assertEqual(city, "昆明")

    def test_fixed_mode_does_not_call_network(self):
        with patch("src.weather.weather.requests.get") as mocked:
            city, _, _ = resolve_location({"mode": "fixed", "fixed_city": "上海"})
        mocked.assert_not_called()
        self.assertEqual(city, "上海")

    def test_wttr_fallback_provider(self):
        payload = {
            "current_condition": [{"weatherDesc": [{"value": "Clear"}],
                                   "temp_C": "11", "windspeedKmph": "6"}],
            "weather": [{"mintempC": "4", "maxtempC": "17"}],
        }
        with patch("src.weather.weather.requests.get") as mocked:
            mocked.return_value.json.return_value = payload
            info = fetch_wttr("昆明", 25.03, 102.71)
        self.assertEqual(info.provider, "wttr.in")
        self.assertEqual(info.condition, "晴")
        self.assertEqual((info.temp_min, info.temp_max), (4.0, 17.0))

    def test_unavailable_weather_does_not_invent_numbers(self):
        text = format_weather_zh(unavailable_weather("昆明"))
        self.assertIn("昆明", text)
        self.assertNotIn("摄氏度", text)
        self.assertIn("暂不可用", text)


class TestWeather(unittest.TestCase):
    def test_wmo_codes(self):
        self.assertEqual(wmo_to_text(0), "晴")
        self.assertEqual(wmo_to_text(61), "小雨")
        self.assertEqual(wmo_to_text(95), "雷暴")

    def test_wttr_descriptions(self):
        self.assertEqual(wttr_to_text("Clear"), "晴")
        self.assertEqual(wttr_to_text("Light rain"), "小雨")
        self.assertEqual(wttr_to_text("Thunderstorm"), "雷暴")

    def test_wind_levels(self):
        self.assertEqual(wind_level(0), "无风")
        self.assertEqual(wind_level(8), "轻风")
        self.assertEqual(wind_level(15), "微风")
        self.assertEqual(wind_level(45), "强风")

    def test_wind_level_number(self):
        self.assertEqual(wind_level_number(3), 1)
        self.assertEqual(wind_level(3), "软风")

    def test_weather_broadcast_uses_wind_label_only(self):
        info = WeatherInfo("昆明", "晴", 1, 18, 3, "软风", "天气适宜，适合出行", "test")
        text = format_weather_zh(info)
        self.assertEqual(text, "今天，昆明晴，气温 1 到 18 摄氏度，软风，天气适宜，适合出行。")
        self.assertNotIn("级", text)

    def test_travel_advice_rules(self):
        self.assertIn("雨具", travel_advice("小雨", 10, 20, 5))
        self.assertIn("防雷", travel_advice("雷暴", 10, 20, 5))
        self.assertIn("防暑", travel_advice("晴", 20, 35, 5))
        self.assertIn("适合出行", travel_advice("晴", 15, 25, 5))


class TestScript(unittest.TestCase):
    def test_opening_format(self):
        opening = format_opening(datetime(2026, 11, 29, 18, 5))
        self.assertIn("Hello，大家好！今天是 2026 年 11 月 29 日，星期日，现在时间：18:05", opening)

    def test_scheduled_opening_clock_adds_three_minutes(self):
        now = datetime(2026, 12, 1, 17, 10)
        settings = {"scheduler": {"time": "17:15"}}
        self.assertEqual(scheduled_opening_clock(settings, now), "17:18")

    def test_scheduled_opening_clock_wraps_midnight(self):
        now = datetime(2026, 12, 1, 23, 50)
        settings = {"scheduler": {"time": "23:58"}}
        self.assertEqual(scheduled_opening_clock(settings, now), "00:01")

    def test_scheduled_opening_clock_falls_back_to_now(self):
        now = datetime(2026, 12, 1, 9, 42)
        self.assertEqual(scheduled_opening_clock({}, now), "09:42")
        self.assertEqual(scheduled_opening_clock({"scheduler": {"time": "bad"}}, now), "09:42")

    def test_opening_uses_computed_clock(self):
        opening = format_opening(datetime(2026, 12, 1, 17, 10), "17:18")
        self.assertIn("现在时间：17:18", opening)

    def test_script_structure_and_length(self):
        weather = WeatherInfo("北京", "晴", 18, 26, 8, "微风", "天气适宜，适合出行", "test")
        script = build_script(sample_items(now=NOW)[:12], weather,
                              now=datetime(2026, 11, 29, 18, 0),
                              min_chars=200, max_chars=4000)
        passed, length = validate_script(script, 200, 4000)
        self.assertTrue(passed, f"脚本校验未通过，中文字符数={length}")
        self.assertIn(f"{HOST_MALE}：", script)
        self.assertIn(f"{HOST_FEMALE}：", script)
        self.assertNotIn("主播甲", script)
        self.assertNotIn("主播乙", script)
        self.assertIn("今天，北京晴", script)
        self.assertTrue(script.rstrip().endswith("感谢各位的收听，我们明天见！"))
        self.assertEqual(count_cjk(script), length)

    def test_no_commentary_or_filler(self):
        weather = WeatherInfo("北京", "晴", 18, 26, 8, "微风", "天气适宜，适合出行", "test")
        script = build_script(sample_items(now=NOW)[:12], weather,
                              now=datetime(2026, 11, 29, 18, 0))
        for phrase in (
            "通常涉及多方立场", "值得持续关注", "本节目只整理", "后续节目中补充",
            "第 1 条", "我是主播", "交叉比对", "继续跟进",
        ):
            self.assertNotIn(phrase, script)

    def test_empty_or_duplicate_summary_is_not_broadcast(self):
        title = "以色列艾森科特结束与内塔尼亚胡的谈判"
        self.assertEqual(broadcast_summary({"title": title, "summary": ""}), "")
        self.assertEqual(broadcast_summary({"title": title, "summary": title}), "")
        turn = format_news_turn({"title": title, "summary": ""}, 1)
        self.assertEqual(turn.count(title), 1)
        self.assertNotIn(f"{HOST_FEMALE}：", turn)

    def test_governor_prefix_is_expanded(self):
        self.assertEqual(
            normalize_title("州长：乌克兰袭击造成库尔斯克州三人死亡"),
            "库尔斯克州州长：乌克兰袭击造成库尔斯克州三人死亡",
        )

    def test_live_report_fragment_is_dropped(self):
        self.assertTrue(is_live_report("诺加·塔尔诺波尔斯基正在耶路撒冷进行现场报道。"))
        self.assertEqual(broadcast_summary({
            "title": "联合政府谈判已结束",
            "summary": "诺加·塔尔诺波尔斯基正在耶路撒冷进行现场报道。",
        }), "")

    def test_script_links_and_region_headings(self):
        weather = WeatherInfo("北京", "晴", 18, 26, 8, "微风", "天气适宜，适合出行", "test")
        items = sample_items(now=NOW)[:4]
        for index, item in enumerate(items):
            item["region"] = "国内" if index < 2 else "国际"
        script = build_script(items, weather, now=datetime(2026, 11, 29, 18, 0))
        self.assertIn("## 国内新闻", script)
        self.assertIn("## 国际新闻", script)
        self.assertIn("[国家统计局发布前三季度经济数据](https://example.invalid/demo/1)", script)
        spoken = " ".join(text for _, text in parse_script_turns(script))
        self.assertNotIn("http", spoken)
        self.assertNotIn("](", spoken)
        self.assertNotIn("##", spoken)

    def test_distinct_summary_is_read_by_female_host(self):
        turn = format_news_turn({
            "title": "西班牙大选投票开始",
            "summary": "极右翼政党有望进入政府。",
        }, 2)
        self.assertIn(f"{HOST_MALE}：西班牙大选投票开始。", turn)
        self.assertIn(f"{HOST_FEMALE}：极右翼政党有望进入政府。", turn)

    def test_parse_script_turns_strips_role_labels(self):
        script = (f"## 国内新闻\n{HOST_MALE}：[标题](https://example.invalid/a)。\n"
                  f"{HOST_FEMALE}：摘要。\n开场白。")
        turns = parse_script_turns(script)
        self.assertEqual(turns, [
            (HOST_MALE, "标题。"), (HOST_FEMALE, "摘要。"), (HOST_MALE, "开场白。")
        ])
        self.assertTrue(all(HOST_MALE not in text and HOST_FEMALE not in text
                            for _, text in turns))

    def test_english_items_get_no_filler(self):
        weather = WeatherInfo("北京", "晴", 18, 26, 8, "微风", "天气适宜，适合出行", "test")
        english = [
            {
                "title": f"Global markets steady as central banks weigh policy paths {i}",
                "summary": "Officials said the decision would be announced later.",
                "source": "Reuters", "category": "财经", "published": NOW.isoformat(),
            }
            for i in range(12)
        ]
        script = build_script(english, weather, now=datetime(2026, 11, 29, 18, 0))
        self.assertIn(f"{HOST_MALE}：", script)
        self.assertNotIn("主播甲", script)
        for phrase in ("通常涉及", "本节目只整理", "后续节目中补充", "交叉比对"):
            self.assertNotIn(phrase, script)


class TestDelivery(unittest.TestCase):
    def test_news_category_female_voice_and_male_volume(self):
        settings = load_settings()
        self.assertEqual(settings["audio"]["edge_voice_a"], DEFAULT_VOICE_MALE)
        self.assertEqual(settings["audio"]["edge_voice_b"], DEFAULT_VOICE_FEMALE)
        self.assertEqual(DEFAULT_VOICE_MALE, "zh-CN-YunyangNeural")
        # XiaoxiaoNeural 是 Edge TTS 唯一标注 News 类别的大陆女声；
        # XiaoyiNeural 属 Cartoon/Novel，是甜感来源，不得用作新闻播报。
        self.assertEqual(DEFAULT_VOICE_FEMALE, "zh-CN-XiaoxiaoNeural")
        self.assertTrue(DEFAULT_VOICE_FEMALE.startswith("zh-CN-"))
        self.assertEqual(VOICE_STYLE[HOST_MALE][2], "+15%")
        # 李梓萌式刚强：语速偏快、音调压在中低音区防止回甜、音量提上来补力度
        self.assertEqual(VOICE_STYLE[HOST_FEMALE][0], "+2%")
        self.assertEqual(VOICE_STYLE[HOST_FEMALE][1], "-8Hz")
        self.assertEqual(VOICE_STYLE[HOST_FEMALE][2], "+8%")
        for role in (HOST_MALE, HOST_FEMALE):
            self.assertEqual(len(VOICE_STYLE[role]), 3)

    def test_harden_filter_cuts_sweet_highs_and_normalizes_loudness(self):
        for token in ("acompressor", "equalizer", "highshelf", "loudnorm", "-14"):
            self.assertIn(token, HARDEN_FILTER)
        # 3.2kHz 甜脆频段必须衰减而非提升，否则是在放大甜感
        self.assertIn("f=3200:t=q:w=1.0:g=-4", HARDEN_FILTER)
        # 1.5kHz 中频清晰度 + 更强压缩，构成刚强坚硬的播报骨架
        self.assertIn("f=1500:t=q:w=1.0:g=2", HARDEN_FILTER)
        self.assertIn("threshold=-20dB:ratio=6", HARDEN_FILTER)

    def test_dual_tts_uses_matching_voice_and_style(self):
        calls = []

        async def fake_edge_tts(text, output, voice, rate="+0%", pitch="+0Hz",
                                volume="+0%"):
            calls.append((text, voice, rate, pitch, volume))
            Path(output).write_bytes(b"mp3")

        with patch("src.audio.tts._edge_tts", side_effect=fake_edge_tts), \
             patch("src.audio.tts._concat_mp3"):
            _edge_tts_dual(
                [(HOST_MALE, "标题"), (HOST_FEMALE, "摘要")],
                "out.mp3", DEFAULT_VOICE_MALE, DEFAULT_VOICE_FEMALE,
            )
        self.assertEqual(calls, [
            ("标题", DEFAULT_VOICE_MALE, "-3%", "+0Hz", "+15%"),
            ("摘要", DEFAULT_VOICE_FEMALE, "+2%", "-8Hz", "+8%"),
        ])

    def test_split_language_segments_by_english_words(self):
        self.assertEqual(
            split_language_segments("Hello，大家好！今天是 2026 年。"),
            [("en", "Hello"), ("zh", "，大家好！今天是 2026 年。")],
        )
        self.assertEqual(
            split_language_segments("Nvidia的首席律师与Apple Watch测试"),
            [("en", "Nvidia"), ("zh", "的首席律师与"),
             ("en", "Apple Watch"), ("zh", "测试")],
        )
        self.assertEqual(split_language_segments("今天气温 4~18℃"),
                         [("zh", "今天气温 4~18℃")])
        self.assertEqual(split_language_segments(""), [])

    def test_english_segments_use_native_voice(self):
        calls = []

        async def fake_edge_tts(text, output, voice, rate="+0%", pitch="+0Hz",
                                volume="+0%"):
            calls.append((text, voice))
            Path(output).write_bytes(b"mp3")

        with patch("src.audio.tts._edge_tts", side_effect=fake_edge_tts), \
             patch("src.audio.tts._concat_mp3"):
            _edge_tts_dual(
                [(HOST_MALE, "Nvidia与CPC"), (HOST_FEMALE, "Apple Watch上市")],
                "out.mp3", DEFAULT_VOICE_MALE, DEFAULT_VOICE_FEMALE,
            )
        self.assertEqual(calls, [
            ("Nvidia", DEFAULT_VOICE_EN_MALE),
            ("与", DEFAULT_VOICE_MALE),
            ("CPC", DEFAULT_VOICE_EN_MALE),
            ("Apple Watch", DEFAULT_VOICE_EN_FEMALE),
            ("上市", DEFAULT_VOICE_FEMALE),
        ])
        self.assertTrue(DEFAULT_VOICE_EN_MALE.startswith("en-"))
        self.assertTrue(DEFAULT_VOICE_EN_FEMALE.startswith("en-"))

    def test_script_is_saved_under_output_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("src.podcast.script.OUTPUT_DIR", Path(tmp)):
                path = save_script("正文", "2026-11-30")
            self.assertEqual(Path(path), Path(tmp) / "script-2026-11-30.md")
            self.assertEqual(Path(path).read_text(encoding="utf-8"), "正文")


if __name__ == "__main__":
    unittest.main()
