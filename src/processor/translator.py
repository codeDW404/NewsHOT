"""英文条目中文化：免费接口优先、本地 Ollama 兜底、磁盘缓存防止重复消耗配额。"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re

import requests

from src.config import DATA_DIR

SOURCE_ZH = {
    "France 24": "法国24台", "BBC": "英国广播公司", "CGTN": "中国国际电视台",
    "CNN": "美国有线电视新闻网", "RT": "今日俄罗斯", "NHK": "日本广播协会",
    "KBS": "韩国广播公司", "AP": "美联社", "Reuters": "路透社", "AFP": "法新社",
    "TASS": "塔斯社", "Al Jazeera": "半岛电视台", "Yonhap": "韩联社",
    "Kyodo": "共同社", "SPA": "沙特通讯社", "QNA": "卡塔尔通讯社",
}

NAME_ZH = {
    "Alexander Potapov": "亚历山大·波塔波夫",
    "Noga Tarnopolsky": "诺加·塔尔诺波尔斯基",
    "Gadi Eisenkot": "加迪·艾森科特",
    "Benjamin Netanyahu": "本雅明·内塔尼亚胡",
    "Netanyahu": "内塔尼亚胡", "Eisenkot": "艾森科特", "Gadi": "加迪",
    "Likud": "利库德集团", "Potapov": "波塔波夫",
    "Vladimir Putin": "弗拉基米尔·普京", "Putin": "普京",
    "Volodymyr Zelensky": "弗拉基米尔·泽连斯基", "Zelensky": "泽连斯基",
}

CACHE_LIMIT = 2000
_CACHE: dict[str, str] | None = None


def reset_cache() -> None:
    global _CACHE
    _CACHE = None


def _cache_path():
    return DATA_DIR / "translation-cache.json"


def _load_cache() -> dict[str, str]:
    global _CACHE
    if _CACHE is None:
        path = _cache_path()
        if path.exists():
            try:
                _CACHE = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                _CACHE = {}
        else:
            _CACHE = {}
    return _CACHE


def _save_cache(cache: dict[str, str]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if len(cache) > CACHE_LIMIT:
        items = list(cache.items())[-CACHE_LIMIT:]
        cache.clear()
        cache.update(items)
    _cache_path().write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def clean_text(text: str) -> str:
    """清除图标与英文括注，并把常见人名按字典音译成中文。"""
    cleaned = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", text or "")
    cleaned = re.sub(r"[（(][A-Za-z][A-Za-z\s.\-·']*[)）]", "", cleaned)
    for name, chinese in sorted(NAME_ZH.items(), key=lambda pair: -len(pair[0])):
        cleaned = cleaned.replace(name, chinese)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def needs_translation(text: str) -> bool:
    """无中文且含连续拉丁字母的文本需要翻译。"""
    if not text:
        return False
    if re.search(r"[\u4e00-\u9fff]", text):
        return False
    return bool(re.search(r"[A-Za-z]{2}", text))


def _chunks(text: str, limit: int = 420) -> list[str]:
    """按句子边界切分，控制单次请求长度。"""
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for sentence in re.split(r"(?<=[.!?。！？])\s+", text):
        if len(current) + len(sentence) + 1 <= limit:
            current = f"{current} {sentence}".strip()
        else:
            if current:
                parts.append(current)
            current = sentence
    if current:
        parts.append(current)
    return parts


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def translate_mymemory(text: str, source: str, target: str, timeout: int) -> str:
    response = requests.get(
        "https://api.mymemory.translated.net/get",
        params={"q": text, "langpair": f"{source}|{target}"},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    translated = str(payload.get("responseData", {}).get("translatedText", "")).strip()
    if int(payload.get("responseStatus", 0)) != 200 or not _has_cjk(translated):
        raise ValueError("免费翻译接口未返回有效中文")
    if "MYMEMORY WARNING" in translated.upper():
        raise ValueError("免费翻译接口配额已用尽")
    return translated


def translate_ollama(text: str, base_url: str, model: str, timeout: int) -> str:
    response = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        json={
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": "你是新闻翻译。把用户输入翻译成简体中文，只输出译文，不加解释。"},
                {"role": "user", "content": text},
            ],
        },
        timeout=timeout,
    )
    response.raise_for_status()
    translated = response.json()["choices"][0]["message"]["content"].strip()
    if not _has_cjk(translated):
        raise ValueError("本地翻译模型未返回有效中文")
    return translated


def translate_text(text: str, settings: dict, defer_save: bool = False) -> str:
    """返回中文译文；未启用、无需翻译或全部失败时返回原文。"""
    config = settings.get("translator", {})
    if not config.get("enabled", True) or not needs_translation(text):
        return text

    source = config.get("source_lang", "en")
    target = config.get("target_lang", "zh-CN")
    timeout = int(config.get("timeout", 20))
    base_url = config.get("ollama_base_url", "http://127.0.0.1:11434/v1")
    model = config.get("ollama_model", "index-translate-9b")
    provider = config.get("provider", "mymemory")

    cache = _load_cache()
    key = hashlib.md5(f"{source}|{target}|{text}".encode("utf-8")).hexdigest()
    if key in cache:
        return cache[key]

    def translate_piece(piece: str) -> str:
        piece_key = hashlib.md5(f"{source}|{target}|{piece}".encode("utf-8")).hexdigest()
        if piece_key in cache:
            return cache[piece_key]
        result = ""
        providers = (["ollama", "mymemory"] if provider == "ollama"
                     else ["mymemory", "ollama"])
        for name in providers:
            try:
                if name == "mymemory":
                    result = translate_mymemory(piece, source, target, timeout)
                else:
                    result = translate_ollama(piece, base_url, model, timeout)
                break
            except Exception:
                continue
        if result:
            cache[piece_key] = result
        return result or piece

    translated = " ".join(translate_piece(piece) for piece in _chunks(text))
    if translated == text:
        return text

    cache[key] = translated
    if not defer_save:
        _save_cache(cache)
    return translated


def _localize_one(entry: dict, settings: dict) -> tuple[dict, dict]:
    item = dict(entry)
    stats = {"translated": 0, "failed": 0, "unchanged": 0}
    for field in ("title", "summary"):
        original = item.get(field) or ""
        if not needs_translation(original):
            item[field] = clean_text(original)
            stats["unchanged"] += 1
            continue
        result = clean_text(translate_text(original, settings, defer_save=True))
        if result != original:
            item[f"{field}_original"] = original
            item[field] = result
            stats["translated"] += 1
        else:
            stats["failed"] += 1
    source_name = item.get("source") or ""
    item["source"] = SOURCE_ZH.get(source_name, source_name)
    return item, stats


def localize_items(items: list[dict], settings: dict) -> tuple[list[dict], dict]:
    """并发中文化标题、摘要与媒体名，缓存只在结束时批量落盘。"""
    totals = {"translated": 0, "failed": 0, "unchanged": 0}
    if not items:
        return [], totals
    workers = min(4, len(items))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda entry: _localize_one(entry, settings), items))
    _save_cache(_load_cache())
    localized = []
    for item, stats in results:
        localized.append(item)
        for key in totals:
            totals[key] += stats[key]
    return localized, totals
