"""Web 应用层确定性测试：配置写入、存储、调度、API。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web import autostart, service, store
from src.web.runner import RunManager, Scheduler


class TempMixin:
    def setUp(self):
        # Linux 上 daemon 线程可能仍在写库，清理时目录非空；ignore 避免跨平台 CI 偶发失败
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp.name) / "web.sqlite3"
        self.feeds_path = Path(self.tmp.name) / "feeds.yaml"
        self.settings_path = Path(self.tmp.name) / "settings.yaml"
        self.output_path = Path(self.tmp.name) / "output"
        self.output_path.mkdir()
        self.feeds_path.write_text(
            "# 说明\nsources:\n  - id: xinhua\n    name: 新华社\n    enabled: true\n"
            "  - id: ap\n    name: 美联社\n    enabled: false\n", encoding="utf-8")
        self.settings_path.write_text(
            "# MVP 参数\nlookback_hours: 24\ntranslator:\n  enabled: true\n"
            "scheduler:\n  enabled: false\n  time: \"07:00\"\n", encoding="utf-8")
        self.patches = [
            patch.object(store, "DB_PATH", self.db_path),
            patch.object(service, "FEEDS_PATH", self.feeds_path),
            patch.object(service, "SETTINGS_PATH", self.settings_path),
            patch.object(service, "OUTPUT_DIR", self.output_path),
            patch.object(web_app, "OUTPUT_DIR", self.output_path),
            patch.object(web_app, "DATA_DIR", Path(self.tmp.name) / "data"),
        ]
        for item in self.patches:
            item.start()
        store.init_db(self.db_path)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()


class TestStore(TempMixin, unittest.TestCase):
    def test_run_lifecycle(self):
        run_id = store.create_run({"hours": 24}, trigger="manual")
        self.assertEqual(store.get_run(run_id)["status"], "running")
        store.append_log(run_id, "第一行\n")
        store.finish_run(run_id, "success", {"selected": 10})
        run = store.get_run(run_id)
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["params"], {"hours": 24})
        self.assertEqual(run["result"], {"selected": 10})
        self.assertIn("第一行", run["log"])
        self.assertEqual(store.list_runs()[0]["id"], run_id)

    def test_meta_upsert(self):
        store.set_meta("scheduler.last_date", "2026-11-30")
        self.assertEqual(store.get_meta("scheduler.last_date"), "2026-11-30")
        store.set_meta("scheduler.last_date", "2026-12-01")
        self.assertEqual(store.get_meta("scheduler.last_date"), "2026-12-01")
        self.assertEqual(store.get_meta("missing", "默认"), "默认")

    def test_recover_stale_runs(self):
        stale = store.create_run({"hours": 24}, trigger="manual")
        done = store.create_run({"hours": 24}, trigger="manual")
        store.finish_run(done, "success", {})
        self.assertEqual(store.recover_stale_runs(), 1)
        self.assertEqual(store.get_run(stale)["status"], "failed")
        self.assertEqual(store.get_run(done)["status"], "success")
        self.assertEqual(store.recover_stale_runs(), 0)


class TestConfigService(TempMixin, unittest.TestCase):
    def test_toggle_source(self):
        self.assertTrue(service.set_source_enabled("ap", True))
        sources = {s["id"]: s for s in service.list_sources()}
        self.assertTrue(sources["ap"]["enabled"])
        self.assertTrue(sources["xinhua"]["enabled"])
        self.assertIn("# 说明", self.feeds_path.read_text(encoding="utf-8"))
        self.assertFalse(service.set_source_enabled("not-exist", True))

    def test_update_settings_whitelist_and_types(self):
        result = service.update_settings({
            "lookback_hours": 12,
            "weather.mode": "fixed",
            "weather.fixed_city": "上海",
            "scheduler.enabled": True,
            "scheduler.time": "06:30",
        })
        self.assertEqual(result["lookback_hours"], 12)
        self.assertEqual(result["weather.fixed_city"], "上海")
        self.assertTrue(result["scheduler.enabled"])
        self.assertEqual(result["scheduler.time"], "06:30")
        self.assertIn("# MVP 参数", self.settings_path.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            service.update_settings({"not_allowed": 1})
        with self.assertRaises(ValueError):
            service.update_settings({"scheduler.time": "25:00"})
        with self.assertRaises(ValueError):
            service.update_settings({"lookback_hours": "12"})

    def test_no_temp_files_left(self):
        service.update_settings({"lookback_hours": 8})
        self.assertEqual(list(self.tmp.name and Path(self.tmp.name).glob(".*.tmp")), [])

    def test_auto_play_setting_defaults_on_and_can_be_saved(self):
        self.assertTrue(service.read_settings()["audio.auto_play"])
        result = service.update_settings({"audio.auto_play": False})
        self.assertFalse(result["audio.auto_play"])
        self.assertFalse(service.read_settings()["audio.auto_play"])

    def test_duplicate_section_merged_on_read(self):
        self.settings_path.write_text(
            'lookback_hours: 24\nscheduler:\n  time: "21:53"\n\n'
            'scheduler:\n  enabled: false\n', encoding="utf-8")
        settings = service.read_settings()
        self.assertEqual(settings["scheduler.time"], "21:53")
        self.assertFalse(settings["scheduler.enabled"])

    def test_writing_missing_field_into_existing_section(self):
        self.settings_path.write_text(
            'lookback_hours: 24\nscheduler:\n  enabled: false\n', encoding="utf-8")
        result = service.update_settings({"scheduler.time": "08:15"})
        self.assertEqual(result["scheduler.time"], "08:15")
        text = self.settings_path.read_text(encoding="utf-8")
        self.assertEqual(text.count("scheduler:"), 1)
        self.assertIn('  time: "08:15"', text)


class TestNewsPreview(TempMixin, unittest.TestCase):
    def test_latest_news_is_sanitized(self):
        payload = [
            {"title": "国内新闻标题", "summary": "摘要内容", "source": "新华社",
             "region": "国内", "category": "时政", "published": "2026-11-30T21:00:00",
             "url": "https://example.com/a"},
            {"title": "危险链接", "summary": "<b>HTML</b>", "source": "测试源",
             "region": "国际", "category": "", "published": "",
             "url": "javascript:alert(1)"},
        ]
        (self.output_path / "selected-2026-11-30.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        data = service.latest_news()
        self.assertEqual(data["date"], "2026-11-30")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["items"][0]["title"], "国内新闻标题")
        self.assertEqual(data["items"][0]["url"], "https://example.com/a")
        self.assertEqual(data["items"][1]["url"], "")
        self.assertEqual(data["items"][1]["summary"], "HTML")

    def test_no_selected_file_returns_empty(self):
        self.assertEqual(service.latest_news(), {"date": "", "count": 0, "items": []})


class TestRunner(TempMixin, unittest.TestCase):
    def test_parameter_cleaning(self):
        clean = RunManager._clean_params({"hours": 24, "demo": True, "tag": "demo-v1"})
        self.assertEqual(clean, {"hours": 24, "demo": True, "tag": "demo-v1"})
        with self.assertRaises(ValueError):
            RunManager._clean_params({"tag": "../bad"})
        with self.assertRaises(ValueError):
            RunManager._clean_params({"demo": "yes"})

    def test_background_run_records_log(self):
        manager = RunManager()
        with patch("src.web.runner.handler.run", return_value={"selected": 3}) as mocked:
            run_id = manager.start({"demo": True, "hours": 24})
            for _ in range(50):
                if store.get_run(run_id)["status"] != "running":
                    break
                time.sleep(0.02)
        run = store.get_run(run_id)
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["result"], {"selected": 3})
        mocked.assert_called_once_with(demo=True, hours=24)

    def test_auto_play_after_audio_is_generated(self):
        manager = RunManager()
        result = {"audio_path": str(self.output_path / "podcast-2026-11-30.mp3")}
        with patch("src.web.runner.handler.run", return_value=result), \
             patch("src.web.runner.player.play_audio", return_value=True) as mocked_play, \
             patch.object(service, "read_settings", return_value={"audio.auto_play": True}):
            run_id = manager.start({"demo": True})
            for _ in range(50):
                if store.get_run(run_id)["status"] != "running":
                    break
                time.sleep(0.02)
        self.assertEqual(store.get_run(run_id)["status"], "success")
        mocked_play.assert_called_once_with(result["audio_path"])
        self.assertIn("自动播放", store.get_run(run_id)["log"])

    def test_auto_play_can_be_disabled(self):
        manager = RunManager()
        result = {"audio_path": str(self.output_path / "podcast-2026-11-30.mp3")}
        with patch("src.web.runner.handler.run", return_value=result), \
             patch("src.web.runner.player.play_audio") as mocked_play, \
             patch.object(service, "read_settings", return_value={"audio.auto_play": False}):
            run_id = manager.start({"demo": True})
            for _ in range(50):
                if store.get_run(run_id)["status"] != "running":
                    break
                time.sleep(0.02)
        mocked_play.assert_not_called()

    def test_single_concurrency(self):
        manager = RunManager()
        with patch("src.web.runner.handler.run", side_effect=lambda **kwargs: time.sleep(0.2)):
            first = manager.start({"demo": True})
            self.assertIsNone(manager.start({"demo": True}))
            for _ in range(50):
                if store.get_run(first)["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(store.get_run(first)["status"], "success")


class TestScheduler(TempMixin, unittest.TestCase):
    def test_fires_once_per_day(self):
        config = {
            "scheduler.enabled": True, "scheduler.time": "07:00",
            "lookback_hours": 24, "audio.enabled": False,
            "translator.enabled": True, "weather.mode": "auto",
            "weather.fixed_city": "北京",
        }
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start", return_value=1) as mocked:
            scheduler = Scheduler(manager)
            now = datetime(2026, 11, 30, 7, 5)
            self.assertEqual(scheduler.check(now), 1)
            self.assertIsNone(scheduler.check(now))
            self.assertEqual(mocked.call_count, 1)
        self.assertEqual(store.get_meta("scheduler.last_fire_key"), "2026-11-30@07:00")

    def test_re_fires_when_time_changed_to_later(self):
        """同一天把定时从 16:03 改到 16:55，到新时刻应重新触发。"""
        config = {
            "scheduler.enabled": True, "scheduler.time": "16:55",
            "lookback_hours": 24, "audio.enabled": True,
            "translator.enabled": True, "weather.mode": "auto",
            "weather.fixed_city": "",
        }
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start", return_value=3) as mocked:
            scheduler = Scheduler(manager)
            store.set_meta("scheduler.last_fire_key", "2026-12-01@16:03")
            now = datetime(2026, 12, 1, 16, 56)
            self.assertEqual(scheduler.check(now), 3)  # 新时刻应触发
            self.assertIsNone(scheduler.check(now))    # 同一时刻不重复
            self.assertEqual(mocked.call_count, 1)
        self.assertEqual(store.get_meta("scheduler.last_fire_key"), "2026-12-01@16:55")

    def test_does_not_re_fire_when_time_changed_to_earlier(self):
        """改到更早的时刻不应在当天立即补跑。"""
        config = {"scheduler.enabled": True, "scheduler.time": "07:00"}
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start") as mocked:
            store.set_meta("scheduler.last_fire_key", "2026-12-01@16:03")
            self.assertIsNone(Scheduler(manager).check(datetime(2026, 12, 1, 16, 56)))
            mocked.assert_not_called()

    def test_scheduled_run_requests_audio_for_automatic_playback(self):
        config = {
            "scheduler.enabled": True, "scheduler.time": "07:00",
            "lookback_hours": 24, "audio.enabled": True,
            "translator.enabled": True, "weather.mode": "auto",
            "weather.fixed_city": "北京",
        }
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start", return_value=2) as mocked:
            Scheduler(manager).check(datetime(2026, 11, 30, 7, 1))
        params = mocked.call_args.args[0]
        self.assertTrue(params["audio"])
        self.assertEqual(mocked.call_args.kwargs["trigger"], "schedule")

    def test_does_not_fire_before_time(self):
        config = {"scheduler.enabled": True, "scheduler.time": "07:00"}
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start") as mocked:
            self.assertIsNone(Scheduler(manager).check(datetime(2026, 11, 30, 6, 59)))
            mocked.assert_not_called()

    def test_does_not_catch_up_late_at_night(self):
        """深夜开机不补跑当天晨间定时，避免突然播放错时节目。"""
        config = {
            "scheduler.enabled": True, "scheduler.time": "07:00",
            "lookback_hours": 24, "audio.enabled": True,
            "translator.enabled": True, "weather.mode": "auto",
            "weather.fixed_city": "北京",
        }
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start") as mocked:
            self.assertIsNone(Scheduler(manager).check(datetime(2026, 12, 11, 23, 59)))
            mocked.assert_not_called()
        self.assertEqual(store.get_meta("scheduler.last_fire_key"), "")

    def test_no_dedup_key_when_task_already_running(self):
        """已有任务在跑时不写去重键，否则本次调度被永久吃掉。"""
        config = {
            "scheduler.enabled": True, "scheduler.time": "07:00",
            "lookback_hours": 24, "audio.enabled": False,
            "translator.enabled": True, "weather.mode": "auto",
            "weather.fixed_city": "",
        }
        manager = RunManager()
        with patch.object(service, "read_settings", return_value=config), \
             patch.object(manager, "start", return_value=None) as mocked:
            scheduler = Scheduler(manager)
            self.assertIsNone(scheduler.check(datetime(2026, 12, 11, 7, 5)))
            self.assertEqual(mocked.call_count, 1)
        self.assertEqual(store.get_meta("scheduler.last_fire_key"), "")


class TestAPI(TempMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.manager = RunManager()
        self.fake_scheduler = type("FakeScheduler", (), {"start": lambda self: None,
                                                         "stop": lambda self: None})()
        self.client = TestClient(web_app.app)
        self.patches.extend([
            patch.object(web_app, "manager", self.manager),
            patch.object(web_app, "scheduler", self.fake_scheduler),
        ])
        self.patches[-2].start()
        self.patches[-1].start()

    def test_state_and_csrf(self):
        with self.client:
            state = self.client.get("/api/state").json()
            self.assertEqual(len(state["sources"]), 2)
            self.assertFalse(state["sources"][1]["enabled"])
            denied = self.client.put("/api/sources/ap", json={"enabled": True})
            self.assertEqual(denied.status_code, 403)
            ok = self.client.put("/api/sources/ap", json={"enabled": True},
                                 headers={"X-CSRF-Token": state["csrf_token"]})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(self.client.get("/api/state").json()["sources"][1]["enabled"])

    def test_autostart_endpoint_and_state(self):
        with patch.object(autostart, "status",
                          return_value={"supported": True, "enabled": False}):
            state = self.client.get("/api/state").json()
        self.assertEqual(state["autostart"], {"supported": True, "enabled": False})
        token = state["csrf_token"]
        denied = self.client.put("/api/autostart", json={"enabled": True})
        self.assertEqual(denied.status_code, 403)
        bad = self.client.put("/api/autostart", json={"enabled": "yes"},
                              headers={"X-CSRF-Token": token})
        self.assertEqual(bad.status_code, 400)
        with patch.object(autostart, "set_enabled",
                          return_value={"supported": True, "enabled": True}) as mocked:
            ok = self.client.put("/api/autostart", json={"enabled": True},
                                 headers={"X-CSRF-Token": token})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["enabled"])
        mocked.assert_called_once_with(True)

    def test_settings_validation(self):
        with self.client:
            token = self.client.get("/api/state").json()["csrf_token"]
            bad = self.client.put("/api/settings", json={"scheduler.time": "99:99"},
                                  headers={"X-CSRF-Token": token})
            self.assertEqual(bad.status_code, 400)
            good = self.client.put("/api/settings", json={"lookback_hours": 6},
                                   headers={"X-CSRF-Token": token})
            self.assertEqual(good.json()["lookback_hours"], 6)

    def test_news_endpoint_and_output_files(self):
        (self.output_path / "selected-2026-11-30.json").write_text(
            json.dumps([{"title": "浏览器内预览", "url": "https://example.com/a",
                         "region": "国内", "source": "新华社"}], ensure_ascii=False),
            encoding="utf-8")
        (self.output_path / "script-2026-11-30.md").write_text("# 脚本", encoding="utf-8")
        with self.client:
            news = self.client.get("/api/news").json()
            self.assertEqual(news["count"], 1)
            self.assertEqual(news["items"][0]["title"], "浏览器内预览")
            state = self.client.get("/api/state").json()
            self.assertIn("script-2026-11-30.md", state["files"])
            self.assertEqual(self.client.get(
                "/api/files/script-2026-11-30.md").status_code, 200)

    def test_run_idempotency_and_file_validation(self):
        with self.client:
            token = self.client.get("/api/state").json()["csrf_token"]
            headers = {"X-CSRF-Token": token, "Idempotency-Key": "unit-test-1"}
            with patch.object(self.manager, "start", return_value=7) as mocked:
                first = self.client.post("/api/run", json={"demo": True}, headers=headers)
                second = self.client.post("/api/run", json={"demo": True}, headers=headers)
            self.assertEqual(first.status_code, 202)
            self.assertEqual(second.json()["run_id"], 7)
            self.assertTrue(second.json()["replayed"])
            self.assertEqual(mocked.call_count, 1)
            bad_file = self.client.get("/api/files/..%2Fsettings.yaml")
            self.assertIn(bad_file.status_code, (400, 404))
            self.assertEqual(self.client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
