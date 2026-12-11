"""主流水线：采集 → 去重分类排序 → 天气 → 三段式脚本 → 可选音频。"""

from __future__ import annotations

import json
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()

from src.audio.tts import synthesize
from src.collectors.article import enrich_summaries
from src.collectors.rss import collect_rss
from src.config import OUTPUT_DIR, enabled_sources, load_settings, resolve_env
from src.podcast.script import build_script, save_script, scheduled_opening_clock, validate_script
from src.processor.classifier import LLMClassifier
from src.processor.preprocessor import preprocess
from src.processor.sovereignty import normalize_sovereignty
from src.processor.translator import localize_items
from src.sample_data import sample_items
from src.weather.weather import get_weather, unavailable_weather


def build_classifier(settings: dict):
    """按配置构造 LLM 分类器；未配置时返回 None，走关键词规则。"""
    cfg = settings.get("classifier", {}).get("llm", {})
    if not cfg.get("enabled", False):
        return None
    api_key = resolve_env(cfg.get("api_key_env", "LLM_API_KEY"))
    base_url = cfg.get("base_url", "")
    if not (api_key and base_url):
        print("  LLM 分类缺少 base_url 或 Key，回退关键词规则")
        return None
    return LLMClassifier(base_url, api_key, cfg.get("model", "moonshot-v1-8k"),
                         int(cfg.get("timeout", 20)))


def _normalized_dump(payload):
    """归档文件里的新闻文本统一为带中国归属的文档格式，URL 原样保留。"""
    if isinstance(payload, dict):
        result = {}
        for key, value in payload.items():
            if key in ("title", "summary") and isinstance(value, str):
                result[key] = normalize_sovereignty(value)
            else:
                result[key] = _normalized_dump(value)
        return result
    if isinstance(payload, list):
        return [_normalized_dump(value) for value in payload]
    return payload


def _dump(name: str, date_str: str, payload) -> str:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"{name}-{date_str}.json"
    path.write_text(json.dumps(_normalized_dump(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def _resolve_audio_enabled(settings: dict, audio: bool | None) -> bool:
    """None 沿用运行参数配置；显式布尔值只覆盖本次运行，不改配置文件。"""
    if audio is None:
        return bool(settings.get("audio", {}).get("enabled", False))
    return bool(audio)


def run(hours: int = 24, demo: bool = False, use_llm: bool = False,
        city: str | None = None, audio: bool | None = None, top_n: int | None = None,
        translate: bool = True, tag: str = "") -> dict:
    settings = load_settings()
    if city:
        settings.setdefault("weather", {})["mode"] = "fixed"
        settings["weather"]["fixed_city"] = city
    if use_llm:
        settings.setdefault("classifier", {}).setdefault("llm", {})["enabled"] = True
    settings.setdefault("audio", {})["enabled"] = _resolve_audio_enabled(settings, audio)
    if top_n:
        settings["top_n"] = top_n
    if not translate:
        settings.setdefault("translator", {})["enabled"] = False

    date_str = datetime.now().strftime("%Y-%m-%d")
    if tag:
        date_str = f"{date_str}-{tag}"
    now = datetime.now()
    print(f"=== 每日热点新闻 {date_str} ===\n")

    if demo:
        items = sample_items(now=now)
        health = [{"id": "demo", "name": "内置样例", "status": "demo",
                   "count": len(items), "error": ""}]
    else:
        print(f"[1/6] 采集 {len(enabled_sources())} 家已勾选信源，时间窗 {hours} 小时")
        items, health = collect_rss(hours=hours)
        ok = sum(1 for h in health if h["status"] == "ok")
        fb = sum(1 for h in health if h["status"] == "fallback")
        failed = sum(1 for h in health if h["status"] == "failed")
        print(f"  官方源正常 {ok} / 兜底 {fb} / 失败 {failed}，共 {len(items)} 条")
        print(f"  原始条目已保存：{_dump('raw', date_str, items)}")
        print(f"  信源健康检查：{_dump('health', date_str, health)}")

    if not items:
        print("未采集到任何条目，流程终止。")
        return {"selected": 0, "script_path": None, "audio_path": None}

    print("[2/6] 去重、评分分类、排序")
    selected, stats, ranked = preprocess(items, settings, classifier=build_classifier(settings), now=now)
    print(f"  原始 {stats['original']} → 去重后 {stats['after_dedup']} "
          f"→ 屏蔽娱乐 {stats['entertainment_blocked']} → 低分过滤 {stats['low_score_filtered']} "
          f"→ 多样性过滤 {stats['diversity_filtered']} → 入选 {stats['selected']} "
          f"（国内 {stats['domestic_selected']} / 国际 {stats['international_selected']}，国内在前）")
    selected, enrich_stats = enrich_summaries(selected, settings)
    if enrich_stats["attempted"]:
        print(f"  原文摘要补全 {enrich_stats['enriched']} / {enrich_stats['attempted']} 条")
    if settings.get("translator", {}).get("enabled", True):
        print("[3/6] 英文标题与摘要中文化")
        selected, translation_stats = localize_items(selected, settings)
        print(f"  已翻译 {translation_stats['translated']} 处 / 翻译失败 "
              f"{translation_stats['failed']} 处 / 原本中文 {translation_stats['unchanged']} 处")
    else:
        print("[3/6] 中文化已禁用，保留原文")
    _dump("selected", date_str, selected)

    print("[4/6] 获取天气")
    if demo:
        # demo 用内置样例验证流程，不依赖外网天气，离线也能秒级跑完
        weather = unavailable_weather(city or "北京")
        print("  demo 模式跳过外网天气查询")
    else:
        try:
            weather = get_weather(settings)
        except Exception as exc:
            print(f"  天气模块异常（{exc}），输出不可用提示而不编造数据")
            weather = unavailable_weather(city or "北京")
    print(f"  {weather.city} {weather.condition} {weather.temp_min:.0f}~{weather.temp_max:.0f}℃ "
          f"[_provider={weather.provider}]")

    print("[5/6] 生成三段式脚本")
    podcast_cfg = settings.get("podcast", {})
    script = build_script(
        selected, weather, now=now,
        min_chars=int(podcast_cfg.get("min_chars", 200)),
        max_chars=int(podcast_cfg.get("max_chars", 4000)),
        clock=scheduled_opening_clock(settings, now),
    )
    passed, length = validate_script(
        script,
        int(podcast_cfg.get("min_chars", 200)),
        int(podcast_cfg.get("max_chars", 4000)),
    )
    script_path = save_script(script, date_str)
    print(f"  脚本已保存：{script_path}（中文字符 {length}，校验 {'通过' if passed else '未通过'}）")

    print("[6/6] 可选语音合成")
    audio_path = synthesize(script, date_str, settings)
    print(f"  音频：{audio_path or '未启用或合成失败'}")

    return {
        "selected": len(selected),
        "stats": stats,
        "health": health,
        "script_path": script_path,
        "audio_path": audio_path,
        "script_valid": passed,
        "script_chars": length,
    }
