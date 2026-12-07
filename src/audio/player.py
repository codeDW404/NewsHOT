"""在本机默认播放器中打开生成的播客 MP3。

仅处理本地已生成的文件；不做网络请求，也不拼接 shell 命令。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def play_audio(path: str | Path) -> bool:
    """用系统默认播放器播放音频，成功返回 True。"""
    audio = Path(path).resolve()
    if not audio.is_file() or audio.suffix.lower() != ".mp3":
        return False
    if sys.platform == "win32":
        os.startfile(str(audio))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(audio)])
    else:
        subprocess.Popen(["xdg-open", str(audio)])
    return True
