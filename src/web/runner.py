"""后台运行管理：单并发执行、日志落库、每日定时触发。"""

from __future__ import annotations

import re
import sys
import threading
import traceback
from contextlib import redirect_stdout
from datetime import datetime

from src import handler
from src.audio import player
from src.web import service, store


class _LogWriter:
    """把 stdout 实时写入当前运行记录，供界面轮询。"""

    def __init__(self, run_id: int):
        self.run_id = run_id
        self.buffer = ""

    def write(self, text: str) -> int:
        self.buffer += text
        if "\n" in self.buffer:
            lines = self.buffer.split("\n")
            self.buffer = lines.pop()
            store.append_log(self.run_id, "\n".join(lines) + "\n")
        return len(text)

    def flush(self) -> None:
        if self.buffer:
            store.append_log(self.run_id, self.buffer)
            self.buffer = ""


class RunManager:
    """同一时刻只允许一个生成任务，避免数据文件互相覆盖。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current_id: int | None = None

    @property
    def current_id(self) -> int | None:
        return self._current_id

    def is_running(self) -> bool:
        if self._current_id is None:
            return False
        run = store.get_run(self._current_id)
        return bool(run and run["status"] == "running")

    def start(self, params: dict, trigger: str = "manual") -> int | None:
        clean = self._clean_params(params)
        with self._lock:
            if self.is_running():
                return None
            run_id = store.create_run(clean, trigger=trigger)
            self._current_id = run_id
        threading.Thread(target=self._execute, args=(run_id, clean), daemon=True).start()
        return run_id

    @staticmethod
    def _clean_params(params: dict) -> dict:
        allowed = {
            "hours": int, "demo": bool, "city": str, "audio": bool,
            "top_n": int, "translate": bool, "tag": str,
        }
        clean: dict = {}
        for key, expected in allowed.items():
            if key not in params:
                continue
            value = params[key]
            if expected is bool:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} 必须是布尔值")
            elif expected is int:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"{key} 必须是整数")
                value = max(1, min(value, 168))
            else:
                if not isinstance(value, str):
                    raise ValueError(f"{key} 必须是字符串")
                value = value.strip()[:60]
                if key == "tag" and value and not re.fullmatch(r"[a-z0-9\-]+", value):
                    raise ValueError("tag 只能包含小写字母、数字和连字符")
            clean[key] = value
        return clean

    @staticmethod
    def _auto_play(result, writer: _LogWriter) -> None:
        """生成完成后按配置在本机播放 MP3；失败只写日志，不影响任务结果。"""
        if not isinstance(result, dict) or not result.get("audio_path"):
            return
        try:
            if not service.read_settings().get("audio.auto_play", True):
                writer.write("\n自动播放已在运行参数中关闭。\n")
            elif player.play_audio(result["audio_path"]):
                writer.write("\n音频已生成，已调用本机默认播放器自动播放。\n")
            else:
                writer.write("\n音频文件不可用，未能自动播放。\n")
        except Exception as exc:
            writer.write(f"\n自动播放失败：{exc}\n")
        writer.flush()

    def _execute(self, run_id: int, params: dict) -> None:
        writer = _LogWriter(run_id)
        try:
            with redirect_stdout(writer):
                result = handler.run(**params)
            writer.flush()
            # 先完成自动播放等收尾，再标记终态：确保状态变为非 running 时线程已结束，
            # 否则测试或调用方看到成功后立即清理目录，仍会有后台写入（Linux 上报错）。
            self._auto_play(result, writer)
            store.finish_run(run_id, "success", result)
        except Exception:
            with redirect_stdout(writer):
                traceback.print_exc()
            writer.flush()
            store.finish_run(run_id, "failed", {"error": "运行异常，详见日志"})
        finally:
            with self._lock:
                self._current_id = None


class Scheduler:
    """按本地时间每日触发；以「日期@时刻」为去重键，重启不重复。

    同一天改到更晚的时刻会重新触发一次（满足用户调整定时时间的需求）；
    改到更早的时刻不当天补跑；同一时刻重复检查只触发一次。
    超过定时时刻 CATCH_UP_HOURS 小时（如深夜才开机）视为错过，不补跑，
    避免在深夜突然播放本应早上播报的节目。
    """

    CATCH_UP_HOURS = 6

    def __init__(self, manager: RunManager, interval: float = 30.0):
        self.manager = manager
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="newshot-scheduler")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check()
            except Exception:
                traceback.print_exc(file=sys.stderr)
            self._stop.wait(self.interval)

    def check(self, now: datetime | None = None) -> int | None:
        now = now or datetime.now()
        config = service.read_settings()
        if not config["scheduler.enabled"]:
            return None
        fire_time = config["scheduler.time"]
        matched = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", fire_time or "")
        if not matched:
            return None
        # 用时间差判断而非纯字符串比较，避免深夜启动时误触发当日晨间定时
        fire_dt = now.replace(hour=int(matched.group(1)), minute=int(matched.group(2)),
                              second=0, microsecond=0)
        delayed_minutes = (now - fire_dt).total_seconds() / 60
        if delayed_minutes < 0:
            return None  # 还没到今天的定时点
        if delayed_minutes > self.CATCH_UP_HOURS * 60:
            return None  # 错过太久（如深夜才开机），跳过当天而不补跑

        today = now.strftime("%Y-%m-%d")
        last_key = store.get_meta("scheduler.last_fire_key", "")
        last_day, _, last_time = last_key.partition("@")
        if last_day == today and fire_time <= last_time:
            # 今天已在此时刻或更晚时刻触发过，不重复
            return None
        settings = service.read_settings()
        fixed_city = settings["weather.fixed_city"] if settings["weather.mode"] == "fixed" else ""
        params = {
            "hours": settings["lookback_hours"],
            "audio": settings["audio.enabled"],
            "translate": settings["translator.enabled"],
        }
        if fixed_city:
            params["city"] = fixed_city
        run_id = self.manager.start(params, trigger="schedule")
        if run_id is None:
            # 已有任务在跑：本次没有真正触发，不能写去重键，否则这次调度被永久吃掉
            return None
        store.set_meta("scheduler.last_fire_key", f"{today}@{fire_time}")
        return run_id
