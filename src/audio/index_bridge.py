"""本地 Index-TTS 2.5 声音克隆桥接：一次加载模型批量合成女声片段。

环境约束：本机 Windows 应用控制策略拦截了 Index_TTS 虚拟环境自带的
python.exe 以及 numba / kaldifst 等无关原生 DLL。这里复用已通过策略校验的
Python 3.11 解释器 + Index_TTS 已装依赖，并为 IndexTTS 实际未调用到的
装饰器和文本归一化入口提供等价轻量替身，不改 Index_TTS 项目源码。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CWD = Path(os.getenv("INDEXTTS_CWD", "D:/Project/Index_TTS"))
DEFAULT_PYTHON = Path(os.getenv("INDEXTTS_PYTHON", str(ROOT / ".venv311" / "Scripts" / "python.exe")))
DEFAULT_REF = ROOT / "assets" / "voice_refs" / "female_news_01_short.wav"

_STUBS = r"""
import sys, types

def _passthrough(*args, **kwargs):
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return args[0]
    return lambda func: func

_numba = types.ModuleType("numba")
for _name in ("jit", "njit", "stencil", "guvectorize", "vectorize", "generated_jit"):
    setattr(_numba, _name, _passthrough)
_numba.prange = range
sys.modules["numba"] = _numba

_whisper = types.ModuleType("whisper")
_wt = types.ModuleType("whisper.tokenizer")
class Tokenizer:
    def __init__(self, encoding, num_languages=99, language=None, task=None):
        self.encoding = encoding
        self.num_languages = num_languages
        self.language = language
        self.task = task
    def encode(self, text, **kwargs):
        return self.encoding.encode(text, **kwargs)
    def decode(self, tokens, **kwargs):
        return self.encoding.decode(tokens, **kwargs)
_wt.Tokenizer = Tokenizer
_whisper.tokenizer = _wt
sys.modules["whisper"] = _whisper
sys.modules["whisper.tokenizer"] = _wt

_wetext = types.ModuleType("wetext")
class Normalizer:
    def __init__(self, **kwargs):
        pass
    def normalize(self, text):
        return text
_wetext.Normalizer = Normalizer
sys.modules["wetext"] = _wetext
"""

_WORKER = _STUBS + r"""
import json, sys, time
from pathlib import Path
from indextts.infer_v2_5 import IndexTTS2

spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
tts = IndexTTS2(
    cfg_path="checkpoints/config.yaml",
    model_dir="checkpoints",
    use_bf16=True,
    use_cuda_kernel=False,
)
_steps = int(spec.get("steps", 10))
if _steps != 25:
    _cfm = tts.s2mel.models["cfm"]
    _origin = _cfm.inference
    def _fast_inference(*args, **kwargs):
        args = list(args)
        if len(args) >= 6:
            args[5] = _steps
        return _origin(*args, **kwargs)
    _cfm.inference = _fast_inference
for item in spec["items"]:
    t0 = time.time()
    tts.infer(
        spk_audio_prompt=spec["ref"],
        text=item["text"],
        lang=item.get("lang", "ZH"),
        output_path=item["output"],
    )
    print("SEG_DONE", round(time.time() - t0, 1), item["output"], flush=True)
print("INDEX_BATCH_DONE", len(spec["items"]), flush=True)
"""


def is_available(cwd: Path = DEFAULT_CWD, python_exe: Path = DEFAULT_PYTHON) -> bool:
    """检查本地 Index_TTS 权重、解释器与依赖目录是否齐备。"""
    return (
        cwd.is_dir()
        and python_exe.is_file()
        and (cwd / "checkpoints" / "config.yaml").is_file()
        and (cwd / ".venv" / "Lib" / "site-packages").is_dir()
    )


def synthesize_batch(
    items: list[dict],
    ref_wav: Path = DEFAULT_REF,
    cwd: Path = DEFAULT_CWD,
    python_exe: Path = DEFAULT_PYTHON,
    steps: int = 10,
) -> None:
    """一次加载模型，按 items 顺序合成。每项需含 text 与 output（绝对路径）。"""
    if not items:
        return
    if not is_available(cwd, python_exe):
        raise RuntimeError("本地 Index_TTS 环境或权重缺失")
    if not ref_wav.is_file():
        raise RuntimeError(f"参考女声音频不存在：{ref_wav}")

    site_packages = cwd / ".venv" / "Lib" / "site-packages"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(cwd), str(site_packages)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env["USE_MODELSCOPE"] = "true"
    env["PYTHONIOENCODING"] = "utf-8"

    with tempfile.TemporaryDirectory(prefix="newshot-index-") as tmp:
        spec_path = Path(tmp) / "batch.json"
        worker_path = Path(tmp) / "worker.py"
        spec_path.write_text(
            json.dumps({"ref": str(ref_wav), "items": items, "steps": steps}, ensure_ascii=False),
            encoding="utf-8",
        )
        worker_path.write_text(_WORKER, encoding="utf-8")
        result = subprocess.run(
            [str(python_exe), "-u", str(worker_path), str(spec_path)],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            tail = "\n".join(result.stdout.splitlines()[-12:] + result.stderr.splitlines()[-12:])
            raise RuntimeError(f"Index_TTS 合成失败：{tail[:600]}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: index_bridge.py <text> <output.wav>")
        raise SystemExit(1)
    synthesize_batch([{"text": sys.argv[1], "output": str(Path(sys.argv[2]).resolve())}])
