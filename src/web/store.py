"""运行历史与调度状态的 SQLite 存储（单进程本地应用）。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from src.config import DATA_DIR

DB_PATH = DATA_DIR / "web.sqlite3"


def _connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    db_path = db_path or DB_PATH
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str | None = None) -> None:
    with closing(_connect(db_path)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                trigger TEXT NOT NULL,
                params TEXT NOT NULL,
                log TEXT NOT NULL DEFAULT '',
                result TEXT NOT NULL DEFAULT '{}'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.commit()


def create_run(params: dict, trigger: str = "manual",
               db_path: Path | str | None = None) -> int:
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "INSERT INTO runs (started_at, status, trigger, params) VALUES (?, ?, ?, ?)",
            (datetime.now().isoformat(timespec="seconds"), "running", trigger,
             json.dumps(params, ensure_ascii=False)),
        )
        conn.commit()
        return int(cur.lastrowid)


def append_log(run_id: int, text: str, db_path: Path | str | None = None) -> None:
    if not text:
        return
    with closing(_connect(db_path)) as conn:
        conn.execute("UPDATE runs SET log = log || ? WHERE id = ?", (text, run_id))
        conn.commit()


def finish_run(run_id: int, status: str, result: dict | None = None,
               db_path: Path | str | None = None) -> None:
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "UPDATE runs SET status = ?, finished_at = ?, result = ? WHERE id = ?",
            (status, datetime.now().isoformat(timespec="seconds"),
             json.dumps(result or {}, ensure_ascii=False), run_id),
        )
        conn.commit()


def recover_stale_runs(db_path: Path | str | None = None) -> int:
    """进程重启时把上次遗留的 running 记录标记为失败，避免界面永久禁用生成。

    单进程本地应用中，重启意味着所有 running 任务的线程已随进程终止。
    """
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', finished_at = ?, result = ? "
            "WHERE status = 'running'",
            (datetime.now().isoformat(timespec="seconds"),
             json.dumps({"error": "服务重启，任务已中断"}, ensure_ascii=False)),
        )
        conn.commit()
        return cur.rowcount


def get_run(run_id: int, db_path: Path | str | None = None) -> dict | None:
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return _decode(row) if row else None


def list_runs(limit: int = 20, db_path: Path | str | None = None) -> list[dict]:
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_decode(row) for row in rows]


def get_meta(key: str, default: str = "", db_path: Path | str | None = None) -> str:
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(key: str, value: str, db_path: Path | str | None = None) -> None:
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()


def _decode(row: sqlite3.Row) -> dict:
    data = dict(row)
    for field in ("params", "result"):
        try:
            data[field] = json.loads(data[field] or "{}")
        except (ValueError, TypeError):
            data[field] = {}
    return data
