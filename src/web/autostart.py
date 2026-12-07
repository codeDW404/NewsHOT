"""Windows 开机自启动：通过 HKCU Run 键注册 pythonw 静默启动。

仅操作当前用户的 Run 键，不需要管理员权限；非 Windows 平台返回不支持。
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "NewsHOT"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SERVICE_FLAG = "--service"


def supported() -> bool:
    """只有 Windows 提供开机自启动能力。"""
    return sys.platform == "win32"


def _open_key(write: bool = False):
    import winreg
    access = winreg.KEY_WRITE if write else winreg.KEY_READ
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)


def _query_value(key):
    import winreg
    return winreg.QueryValueEx(key, APP_NAME)[0]


def _set_value(key, command: str) -> None:
    import winreg
    winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)


def _delete_value(key) -> None:
    import winreg
    winreg.DeleteValue(key, APP_NAME)


def _command() -> str:
    """读取已注册的命令；没有注册项或读取失败时返回空串。"""
    if not supported():
        return ""
    try:
        with _open_key() as key:
            return str(_query_value(key))
    except OSError:
        return ""


def is_enabled() -> bool:
    """只有指向本项目的静默启动命令才算已开启，避免同名条目误判。"""
    command = _command()
    return "run_app.py" in command and SERVICE_FLAG in command


def status() -> dict:
    return {"supported": supported(), "enabled": is_enabled()}


def build_command() -> str:
    """生成静默启动命令；缺少 pythonw 时明确报错，不偷偷降级成有窗口启动。"""
    interpreter = Path(sys.executable).resolve()
    pythonw = interpreter.with_name("pythonw.exe")
    if not pythonw.exists():
        raise RuntimeError(f"未找到静默启动器：{pythonw}")
    runner = (Path(__file__).resolve().parents[2] / "run_app.py").resolve()
    return f'"{pythonw}" "{runner}" {SERVICE_FLAG}'


def set_enabled(enabled: bool) -> dict:
    """开启或关闭开机自启动，返回最新状态。"""
    if not supported():
        raise RuntimeError("仅 Windows 支持开机自启动")
    if enabled:
        with _open_key(write=True) as key:
            _set_value(key, build_command())
    elif _command():
        with _open_key(write=True) as key:
            _delete_value(key)
    return status()
