"""本地 Web 服务：单端口托管界面、配置、运行与结果文件。"""

from __future__ import annotations

import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.config import DATA_DIR, OUTPUT_DIR, ROOT
from src.web import autostart, service, store
from src.web.runner import RunManager, Scheduler

WEB_DIR = ROOT / "web"
CSRF_TOKEN = secrets.token_urlsafe(24)
FILE_RE = re.compile(
    r"^(script|podcast|raw|selected|health|tts-input)-\d{4}-\d{2}-\d{2}"
    r"(-[a-z0-9\-]+)?\.(md|mp3|json|txt)$"
)

manager = RunManager()
scheduler = Scheduler(manager)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init_db()
    store.recover_stale_runs()
    scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(title="NewsHOT", version="1.0.0", lifespan=lifespan)


def _check_csrf(token: str | None) -> None:
    if token != CSRF_TOKEN:
        raise HTTPException(status_code=403, detail="无效的操作令牌，请刷新页面")


def _public_file(name: str) -> Path:
    if not FILE_RE.match(name or ""):
        raise HTTPException(status_code=400, detail="文件名不合法")
    for directory in (OUTPUT_DIR, DATA_DIR):
        path = (directory / name).resolve()
        if path.parent == directory.resolve() and path.is_file():
            return path
    raise HTTPException(status_code=404, detail="文件不存在")


def _public_files() -> list[str]:
    names = set()
    for directory in (OUTPUT_DIR, DATA_DIR):
        if directory.is_dir():
            names.update(p.name for p in directory.iterdir()
                         if p.is_file() and FILE_RE.match(p.name))
    return sorted(names)


@app.get("/api/state")
def state():
    return {
        "csrf_token": CSRF_TOKEN,
        "sources": service.list_sources(),
        "settings": service.read_settings(),
        "runs": store.list_runs(20),
        "current_run_id": manager.current_id,
        "files": _public_files(),
        "autostart": autostart.status(),
    }


@app.get("/api/health")
def health():
    return {"status": "ok", "running": manager.is_running()}


@app.put("/api/sources/{source_id}")
def toggle_source(source_id: str, payload: dict = Body(...),
                  csrf_token: str | None = Header(default=None, alias="X-CSRF-Token")):
    _check_csrf(csrf_token)
    if not isinstance(payload.get("enabled"), bool):
        raise HTTPException(status_code=400, detail="enabled 必须是布尔值")
    if not service.set_source_enabled(source_id, payload["enabled"]):
        raise HTTPException(status_code=404, detail="信源不存在")
    return {"id": source_id, "enabled": payload["enabled"]}


@app.put("/api/settings")
def update_settings(payload: dict = Body(...),
                    csrf_token: str | None = Header(default=None, alias="X-CSRF-Token")):
    _check_csrf(csrf_token)
    try:
        return service.update_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/autostart")
def set_autostart(payload: dict = Body(...),
                  csrf_token: str | None = Header(default=None, alias="X-CSRF-Token")):
    _check_csrf(csrf_token)
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled 必须是布尔值")
    try:
        return autostart.set_enabled(enabled)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"设置开机自启动失败：{exc}") from exc


@app.post("/api/run", status_code=202)
def start_run(payload: dict = Body(default={}),
              csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
              idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    _check_csrf(csrf_token)
    if idempotency_key:
        key = f"idem:{idempotency_key}"
        previous = store.get_meta(key)
        if previous and previous.isdigit():
            return {"run_id": int(previous), "replayed": True}
    try:
        params = manager._clean_params(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    run_id = manager.start(params, trigger="manual")
    if run_id is None:
        raise HTTPException(status_code=409, detail="已有生成任务在运行")
    if idempotency_key:
        store.set_meta(f"idem:{idempotency_key}", str(run_id))
    return {"run_id": run_id, "replayed": False}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    return run


@app.get("/api/news")
def news():
    return service.latest_news()


@app.get("/api/files/{name}")
def get_file(name: str):
    path = _public_file(name)
    media = "audio/mpeg" if path.suffix == ".mp3" else "text/markdown; charset=utf-8"
    return FileResponse(path, media_type=media, filename=name)


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(WEB_DIR / "favicon.svg", media_type="image/svg+xml")
