"""启动 NewsHOT 本地 Web 应用（只监听回环地址）。"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _enable_service_log() -> None:
    """开机静默启动时没有控制台，把标准输出重定向到日志文件。"""
    log = Path(__file__).resolve().parent / "data" / "autostart.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log, "a", encoding="utf-8")
    sys.stdout = handle
    sys.stderr = handle


def _already_running(base_url: str) -> bool:
    """已有实例在提供服务时返回 True，避免重复绑定同一端口。"""
    try:
        with urllib.request.urlopen(base_url + "api/health", timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8")).get("status") == "ok"
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="启动 NewsHOT 本地界面")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--service", action="store_true",
                        help="开机静默启动：不弹浏览器，日志写入 data/autostart.log")
    args = parser.parse_args()

    if args.service:
        _enable_service_log()

    base_url = f"http://{args.host}:{args.port}/"
    if _already_running(base_url):
        print("NewsHOT 已经在运行，直接打开浏览器即可。")
        if not args.no_browser and not args.service:
            _open_browser(base_url)
        return

    if not args.no_browser and not args.service:
        _open_browser(base_url)
    uvicorn.run("src.web.app:app", host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
