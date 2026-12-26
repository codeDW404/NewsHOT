"""语音合成：Edge TTS 男女双声、本地 Index-TTS 克隆女声混合双声、或单音色 Index_TTS。"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from src.config import DATA_DIR, OUTPUT_DIR, ROOT
from src.podcast.script import HOST_FEMALE, HOST_MALE
from src.processor.sovereignty import normalize_sovereignty

ROLE_RE = re.compile(rf"^({HOST_MALE}|{HOST_FEMALE})[：:]\s*(.*)$")
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
# 英文片段：以字母开头，允许内部空格/连字符/点/缩写点，如 Apple Watch、en-US、U.S.
LATIN_RUN_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*(?:[ .][A-Za-z0-9'\-]+)*")


def split_language_segments(text: str) -> list[tuple[str, str]]:
    """按英文词边界切分播报文本，供不同语种音色分别合成。

    连续英文词（含内部空格与缩写点）归为 "en"，其余归为 "zh"；
    纯数字、中文标点与中文量词保留在中文片段，由中文音色朗读。
    """
    segments: list[tuple[str, str]] = []
    pos = 0
    for match in LATIN_RUN_RE.finditer(text or ""):
        if match.start() > pos:
            segments.append(("zh", text[pos:match.start()]))
        segments.append(("en", match.group()))
        pos = match.end()
    if pos < len(text or ""):
        segments.append(("zh", text[pos:]))
    return [(lang, part) for lang, part in segments if part.strip()]

# 播报音色：男声专业沉稳（News 类别）；女声用 XiaoxiaoNeural——它是 Edge TTS
# 里唯一标注 News（新闻播报）类别的大陆女声，XiaoyiNeural 属 Cartoon/Novel
# 才是「甜」的来源。目标听感参考央视新闻播音腔：中低音、克制、字正腔圆。
# 甜感靠后处理压掉（削高频、压音调、压缩维持力度），不再靠换音色。
DEFAULT_VOICE_MALE = "zh-CN-YunyangNeural"    # Professional / Reliable / News
DEFAULT_VOICE_FEMALE = "zh-CN-XiaoxiaoNeural"  # Warm，但唯一大陆 News 女声
# 英文片段单独用英文母语音色，避免中文音色念英文单词时带中文腔
DEFAULT_VOICE_EN_MALE = "en-US-GuyNeural"
DEFAULT_VOICE_EN_FEMALE = "en-US-JennyNeural"
# 每项为 (语速, 音调, 音量)。目标听感参考央视《新闻联播》女主播李梓萌：
# 语速偏快、吐字干脆、声音清亮有力、无甜感。Edge TTS 无李梓萌音色，只能用
# XiaoxiaoNeural（唯一大陆 News 女声）配合后处理向「刚强坚硬」靠拢。
# 女声：语速由 -5% 提到 +2%（李梓萌节奏快）；音调保持 -8Hz 压在中低音区，
# 防止回到甜妹高音；音量由 +0% 提到 +8%，补上力度与穿透力。
VOICE_STYLE = {
    HOST_MALE: ("-3%", "+0Hz", "+15%"),
    HOST_FEMALE: ("+2%", "-8Hz", "+8%"),
}

# 向李梓萌式「刚强坚硬」靠拢的后处理链（仅对合并成片处理一次）：
#   acompressor  ratio 4→6、threshold -24→-20、attack 更快：字字饱满持续、字头有力；
#   equalizer 200Hz +4dB：保留胸腔厚度，避免发飘；
#   equalizer 1500Hz +2dB：新增中频清晰度，构成「字正腔圆」的骨架；
#   equalizer 3200Hz -4dB：保持衰减，该频段是「甜脆/发嗲」峰值，不能放大；
#   highshelf 6000Hz -3→-1dB：略恢复空气感与金属清脆感（配合低音调不会甜）；
#   loudnorm I=-16→-14、LRA 11→7：整体更响亮、动态更紧，贴近播报风格。
HARDEN_FILTER = (
    "acompressor=threshold=-20dB:ratio=6:attack=5:release=120,"
    "equalizer=f=200:t=q:w=1.0:g=4,"
    "equalizer=f=1500:t=q:w=1.0:g=2,"
    "equalizer=f=3200:t=q:w=1.0:g=-4,"
    "highshelf=f=6000:g=-1,"
    "loudnorm=I=-14:LRA=7:TP=-1.5"
)

# 克隆女声来自真实新闻播报人声，无需再针对 Edge TTS 的甜感做反向削频。
# 但 Index-TTS 扩散合成会残留高频毛刺；先高通去低频轰鸣、FFT 降噪、去嘶声、
# 压 6kHz 以上毛刺频段，再做轻度动态控制与响度归一化，保留原声清亮质感。
# 实测该链将 25 步克隆的相邻采样差分毛刺指标从 17.21% 降至 10.26%（原声 12.55%）。
CLONE_HARDEN_FILTER = (
    "highpass=f=80,"
    "afftdn=nf=-20,"
    "deesser,"
    "highshelf=f=6000:g=-3,"
    "acompressor=threshold=-20dB:ratio=3:attack=10:release=150,"
    "equalizer=f=200:t=q:w=1.0:g=2,"
    "equalizer=f=1500:t=q:w=1.0:g=1.5,"
    "loudnorm=I=-14:LRA=9:TP=-1.5"
)


async def _edge_tts(text: str, output: str, voice: str,
                    rate: str = "+0%", pitch: str = "+0Hz",
                    volume: str = "+0%") -> None:
    """单段合成；Edge 服务偶发返回空音频时有限重试。"""
    import edge_tts
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            communicate = edge_tts.Communicate(
                text, voice, rate=rate, pitch=pitch, volume=volume
            )
            await communicate.save(output)
            if Path(output).stat().st_size > 0:
                return
            last_error = RuntimeError("Edge TTS 返回空音频")
        except Exception as exc:
            last_error = exc
        if attempt < 2:
            await asyncio.sleep(1 + attempt)
    raise last_error or RuntimeError("Edge TTS 合成失败")


def parse_script_turns(script_text: str) -> list[tuple[str, str]]:
    """把脚本切成 (角色, 纯播报文本)，角色标签不进入语音文本。"""
    turns: list[tuple[str, str]] = []
    for raw in script_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        matched = ROLE_RE.match(line)
        if matched:
            role, text = matched.group(1), matched.group(2).strip()
        else:
            role, text = HOST_MALE, line
        # 链接只留在 Markdown 文件里供查看，不进入语音文本
        text = MARKDOWN_LINK_RE.sub(r"\1", text).strip()
        text = normalize_sovereignty(text, spoken=True).strip()
        if text:
            turns.append((role, text))
    return turns


def _ffmpeg_exe() -> str | None:
    """优先用 imageio-ffmpeg 自带二进制，其次用系统 PATH。"""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def _concat_mp3(paths: list[Path], output: str, af: str = HARDEN_FILTER) -> None:
    """合并男女双声片段，并对成片做一次「硬气」后处理。

    后处理失败时降级为原始合并音频，保证不会因滤镜参数问题丢掉播客。
    """
    exe = _ffmpeg_exe()
    if not exe:
        raise RuntimeError("未找到 ffmpeg，无法合并男女双声片段")

    with tempfile.TemporaryDirectory() as tmp:
        list_path = Path(tmp) / "concat.txt"
        merged = str(Path(tmp) / "merged.mp3")
        lines = []
        for path in paths:
            escaped = str(path.as_posix()).replace("'", "'\\''")
            lines.append(f"file '{escaped}'\n")
        list_path.write_text("".join(lines), encoding="utf-8")
        result = subprocess.run(
            [exe, "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
             "-c", "copy", merged],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            raise RuntimeError(f"音频合并失败：{result.stderr.decode('utf-8', 'replace')[:200]}")

        hardened = subprocess.run(
            [exe, "-y", "-i", merged, "-af", af,
             "-c:a", "libmp3lame", "-b:a", "160k", output],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        if hardened.returncode != 0 or not Path(output).is_file() \
                or Path(output).stat().st_size == 0:
            # 降级：直接复用原始合并音频
            subprocess.run([exe, "-y", "-i", merged, "-c", "copy", output],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _edge_tts_dual(turns: list[tuple[str, str]], output: str,
                   voice_male: str, voice_female: str,
                   voice_en_male: str = DEFAULT_VOICE_EN_MALE,
                   voice_en_female: str = DEFAULT_VOICE_EN_FEMALE) -> None:
    voices = {
        (HOST_MALE, "zh"): voice_male,
        (HOST_FEMALE, "zh"): voice_female,
        (HOST_MALE, "en"): voice_en_male,
        (HOST_FEMALE, "en"): voice_en_female,
    }
    with tempfile.TemporaryDirectory() as tmp:
        paths: list[Path] = []
        counter = 0
        for role, text in turns:
            rate, pitch, volume = VOICE_STYLE[role]
            for lang, part in split_language_segments(text):
                segment = Path(tmp) / f"segment-{counter:04d}.mp3"
                asyncio.run(_edge_tts(part, str(segment), voices[(role, lang)],
                                      rate, pitch, volume))
                paths.append(segment)
                counter += 1
        if not paths:
            raise RuntimeError("没有可合成的播报片段")
        _concat_mp3(paths, output)


def _hybrid_dual(turns: list[tuple[str, str]], output: str,
                 voice_male: str = DEFAULT_VOICE_MALE,
                 voice_en_male: str = DEFAULT_VOICE_EN_MALE,
                 voice_en_female: str = DEFAULT_VOICE_EN_FEMALE,
                 ref_wav: Path | None = None, steps: int = 25) -> None:
    """男声 Edge TTS + 女声中文用本地 Index-TTS 克隆指定人声，按脚本顺序拼接。"""
    from src.audio import index_bridge

    exe = _ffmpeg_exe()
    if not exe:
        raise RuntimeError("未找到 ffmpeg，无法合并片段")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        slots: list[Path] = []
        clone_jobs: list[tuple[str, Path, Path]] = []
        for role, text in turns:
            rate, pitch, volume = VOICE_STYLE[role]
            for lang, part in split_language_segments(text):
                idx = len(slots)
                if role == HOST_FEMALE and lang == "zh":
                    wav_path = tmp_dir / f"clone-{idx:04d}.wav"
                    mp3_path = tmp_dir / f"segment-{idx:04d}.mp3"
                    clone_jobs.append((part, wav_path, mp3_path))
                    slots.append(mp3_path)
                else:
                    voice = voice_male if lang == "zh" else (
                        voice_en_male if role == HOST_MALE else voice_en_female
                    )
                    seg_path = tmp_dir / f"segment-{idx:04d}.mp3"
                    asyncio.run(_edge_tts(part, str(seg_path), voice, rate, pitch, volume))
                    slots.append(seg_path)

        if not slots:
            raise RuntimeError("没有可合成的播报片段")

        if clone_jobs:
            kwargs = {"steps": steps}
            if ref_wav is not None:
                kwargs["ref_wav"] = ref_wav
            index_bridge.synthesize_batch(
                [{"text": part, "output": str(wav), "lang": "ZH"}
                 for part, wav, _ in clone_jobs],
                **kwargs,
            )
            for _, wav_path, mp3_path in clone_jobs:
                if not wav_path.is_file() or wav_path.stat().st_size == 0:
                    raise RuntimeError("克隆女声片段为空")
                conv = subprocess.run(
                    [exe, "-y", "-i", str(wav_path), "-ar", "24000", "-ac", "1",
                     "-c:a", "libmp3lame", "-b:a", "160k", str(mp3_path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )
                if conv.returncode != 0:
                    raise RuntimeError(f"克隆片段转码失败：{conv.stderr.decode('utf-8', 'replace')[:200]}")

        _concat_mp3(slots, output, af=CLONE_HARDEN_FILTER)


def _index_tts(text: str, output: str, python_exe: str, cwd: str, voice: str) -> None:
    """调用本地 Index_TTS；需事先在环境变量中给出解释器与项目目录。"""
    input_path = DATA_DIR / "tts-input.txt"
    # data/ 被 .gitignore 排除，CI 或新机器首次运行时目录不存在，需先创建
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_text(text, encoding="utf-8")
    # 所有外部可控值经 argv 传入，避免拼进被执行的 Python 源码
    code = (
        "import sys\n"
        "from indextts.infer_v2_5 import IndexTTS2\n"
        "tts = IndexTTS2(cfg_path='checkpoints/config.yaml', model_dir='checkpoints', "
        "use_bf16=True, use_cuda_kernel=False)\n"
        "tts.infer(spk_audio_prompt=sys.argv[1], "
        "text=open(sys.argv[2], encoding='utf-8').read(), "
        "lang='ZH', output_path=sys.argv[3])\n"
    )
    subprocess.run([python_exe, "-c", code, voice, str(input_path), output],
                   cwd=cwd, check=True)


def synthesize(script_text: str, date_str: str, settings: dict) -> str | None:
    """按配置生成 MP3；失败时返回 None，不影响脚本交付。"""
    cfg = settings.get("audio", {})
    if not cfg.get("enabled", False):
        return None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output = str(OUTPUT_DIR / f"podcast-{date_str}.mp3")
    engine = cfg.get("engine", "edge")
    turns = parse_script_turns(script_text)

    try:
        if engine == "edge":
            if not turns:
                raise RuntimeError("脚本为空，无可播报内容")
            _edge_tts_dual(
                turns, output,
                cfg.get("edge_voice_a", DEFAULT_VOICE_MALE),
                cfg.get("edge_voice_b", DEFAULT_VOICE_FEMALE),
                cfg.get("edge_voice_en_a", DEFAULT_VOICE_EN_MALE),
                cfg.get("edge_voice_en_b", DEFAULT_VOICE_EN_FEMALE),
            )
        elif engine == "hybrid":
            ref = cfg.get("clone_ref", "")
            ref_path = None
            if ref:
                ref_path = Path(ref)
                if not ref_path.is_absolute():
                    ref_path = ROOT / ref_path
            _hybrid_dual(
                turns, output,
                cfg.get("edge_voice_a", DEFAULT_VOICE_MALE),
                cfg.get("edge_voice_en_a", DEFAULT_VOICE_EN_MALE),
                cfg.get("edge_voice_en_b", DEFAULT_VOICE_EN_FEMALE),
                ref_wav=ref_path,
                steps=int(cfg.get("clone_steps", 25)),
            )
        elif engine == "indextts":
            python_exe = os.getenv("INDEXTTS_PYTHON", "")
            cwd = os.getenv("INDEXTTS_CWD", "")
            voice = os.getenv("INDEXTTS_VOICE", "examples/voice_01.wav")
            if not (python_exe and cwd):
                print("  Index_TTS 未配置 INDEXTTS_PYTHON / INDEXTTS_CWD，跳过音频")
                return None
            # 本地引擎只有单一音色，至少不把角色标签读出来
            plain_text = "\n".join(text for _, text in turns)
            _index_tts(plain_text, output, python_exe, cwd, voice)
        else:
            print(f"  未知语音引擎：{engine}，跳过音频")
            return None
    except Exception as exc:
        print(f"  语音合成失败：{exc}")
        return None

    return output
