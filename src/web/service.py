"""Web 层配置读写：白名单字段、原子落盘、保留 YAML 注释。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from src.config import CONFIG_DIR, DATA_DIR, OUTPUT_DIR
from src.processor.sovereignty import normalize_sovereignty

FEEDS_PATH = CONFIG_DIR / "feeds.yaml"
SETTINGS_PATH = CONFIG_DIR / "settings.yaml"

# 允许界面修改的字段：顶层键 -> 类型；嵌套键用 "section.key" 表示。
SETTING_FIELDS: dict[str, type] = {
    "lookback_hours": int,
    "top_n": int,
    "domestic_count": int,
    "international_count": int,
    "translator.enabled": bool,
    "weather.mode": str,
    "weather.fixed_city": str,
    "audio.enabled": bool,
    "audio.auto_play": bool,
    "scheduler.enabled": bool,
    "scheduler.time": str,
}

TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
NEWS_FILE_RE = re.compile(r"^selected-(\d{4}-\d{2}-\d{2})(?:-[a-z0-9\-]+)?\.json$")


class _MergingLoader(yaml.SafeLoader):
    """合并重复的顶层映射段；同名字段以后者为准，避免重复 section 吞掉字段。"""


def _construct_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    mapping: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        value = loader.construct_object(value_node, deep=deep)
        if key in mapping and isinstance(mapping[key], dict) and isinstance(value, dict):
            mapping[key].update(value)
        else:
            mapping[key] = value
    return mapping


_MergingLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _fmt(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _section_bounds(lines: list[str], section: str) -> tuple[int | None, int]:
    """返回 section 的 (起始行, 结束行)；结束行为下一个顶层键的行号。"""
    start = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if line.startswith((" ", "\t")) or not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(section + ":"):
            start = index
            continue
        if start is not None:
            return start, index
    return start, len(lines)


def _replace_scalar(text: str, section: str | None, key: str, value) -> str:
    """按缩进定位 section.key 并替换标量行，保留其余注释与顺序。"""
    lines = text.splitlines(keepends=True)
    pattern = re.compile(rf"^(\s*){re.escape(key)}\s*:(.*)$")
    if section is None:
        for index, line in enumerate(lines):
            matched = pattern.match(line)
            if matched:
                comment = ""
                if "#" in matched.group(2):
                    comment = "  #" + matched.group(2).split("#", 1)[1].rstrip("\r\n")
                lines[index] = f"{matched.group(1)}{key}: {_fmt(value)}{comment}\n"
                return "".join(lines)
        raise KeyError(f"配置字段不存在：{key}")

    start, end = _section_bounds(lines, section)
    if start is None:
        # section 不存在时整段追加（如首次启用定时）
        block = f"\n{section}:\n  {key}: {_fmt(value)}\n"
        return text.rstrip() + "\n" + block
    for index in range(start + 1, end):
        matched = pattern.match(lines[index])
        if matched:
            comment = ""
            if "#" in matched.group(2):
                comment = "  #" + matched.group(2).split("#", 1)[1].rstrip("\r\n")
            lines[index] = f"{matched.group(1)}{key}: {_fmt(value)}{comment}\n"
            return "".join(lines)
    # 字段缺失时插入已有 section 末尾，避免产生重复顶层段
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, f"  {key}: {_fmt(value)}\n")
    return "".join(lines)


def list_sources() -> list[dict]:
    with open(FEEDS_PATH, encoding="utf-8") as f:
        sources = yaml.safe_load(f).get("sources", [])
    return [
        {
            "id": s["id"],
            "name": s.get("name", s["id"]),
            "enabled": bool(s.get("enabled", False)),
            "channels": s.get("channels", []),
            "weight": s.get("weight", 1.0),
        }
        for s in sources
    ]


def set_source_enabled(source_id: str, enabled: bool) -> bool:
    text = FEEDS_PATH.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        if re.match(rf"^\s*- id:\s*{re.escape(source_id)}\s*$", line):
            start = index
            continue
        if start is not None and index > start and re.match(r"^\s*- id:\s*\S+\s*$", line):
            end = index
            break
    if start is None:
        return False
    for index in range(start, end):
        if re.match(r"^\s+enabled\s*:", lines[index]):
            indent = re.match(r"^(\s*)", lines[index]).group(1)
            lines[index] = f"{indent}enabled: {_fmt(enabled)}\n"
            _atomic_write(FEEDS_PATH, "".join(lines))
            return True
    return False


def read_settings() -> dict:
    with open(SETTINGS_PATH, encoding="utf-8") as f:
        data = yaml.load(f, Loader=_MergingLoader) or {}

    def get(path: str, default):
        value = data
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
            if value is None:
                return default
        return value

    return {
        "lookback_hours": int(get("lookback_hours", 24)),
        "top_n": int(get("top_n", 20)),
        "domestic_count": int(get("domestic_count", 10)),
        "international_count": int(get("international_count", 10)),
        "translator.enabled": bool(get("translator.enabled", True)),
        "weather.mode": get("weather.mode", "auto"),
        "weather.fixed_city": get("weather.fixed_city", "北京"),
        "audio.enabled": bool(get("audio.enabled", False)),
        "audio.auto_play": bool(get("audio.auto_play", True)),
        "scheduler.enabled": bool(get("scheduler.enabled", False)),
        "scheduler.time": get("scheduler.time", "07:00"),
    }


def update_settings(patch: dict) -> dict:
    """只接受白名单字段，类型不符直接拒绝，避免配置文件被写坏。"""
    unknown = set(patch) - set(SETTING_FIELDS)
    if unknown:
        raise ValueError(f"不支持的配置字段：{', '.join(sorted(unknown))}")
    text = SETTINGS_PATH.read_text(encoding="utf-8")
    for key, raw in patch.items():
        expected = SETTING_FIELDS[key]
        if expected is bool:
            if not isinstance(raw, bool):
                raise ValueError(f"{key} 必须是布尔值")
            value = raw
        elif expected is int:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError(f"{key} 必须是整数")
            value = max(1, min(raw, 100))
        else:
            if not isinstance(raw, str):
                raise ValueError(f"{key} 必须是字符串")
            value = raw.strip()[:100]
            if key == "weather.mode" and value not in ("auto", "fixed"):
                raise ValueError("weather.mode 只能是 auto 或 fixed")
            if key == "scheduler.time" and not TIME_RE.match(value):
                raise ValueError("scheduler.time 需为 HH:MM 格式")
        if "." in key:
            section, _, field = key.partition(".")
        else:
            section, field = "", key
        text = _replace_scalar(text, section or None, field, value)
    _atomic_write(SETTINGS_PATH, text)
    return read_settings()


def _clean_news_text(value) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]+>", "", value)
    return normalize_sovereignty(" ".join(text.split())[:600])


def latest_news() -> dict:
    """读取最近一期入选新闻，供界面在浏览器内预览。"""
    candidates: list[tuple[str, Path]] = []
    for directory in (OUTPUT_DIR, DATA_DIR):
        if not directory.is_dir():
            continue
        for path in directory.glob("selected-*.json"):
            matched = NEWS_FILE_RE.match(path.name)
            if matched:
                candidates.append((matched.group(1), path))
    if not candidates:
        return {"date": "", "count": 0, "items": []}
    date_str, path = max(candidates, key=lambda pair: (pair[0], pair[1].stat().st_mtime))
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"date": "", "count": 0, "items": []}

    items = []
    for raw in payload if isinstance(payload, list) else []:
        if not isinstance(raw, dict):
            continue
        url = raw.get("url")
        region = raw.get("region")
        items.append({
            "title": _clean_news_text(raw.get("title")),
            "summary": _clean_news_text(raw.get("summary")),
            "source": _clean_news_text(raw.get("source")),
            "region": region if region in ("国内", "国际") else "",
            "category": _clean_news_text(raw.get("category")),
            "url": url if isinstance(url, str) and url.startswith(("http://", "https://")) else "",
            "published": str(raw.get("published") or ""),
        })
    return {"date": date_str, "count": len(items), "items": items}
