"""预处理：三层去重 → 时间衰减与跨源热度评分 → 分类过滤 → Top N。"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from difflib import SequenceMatcher

from src.processor.classifier import classify_items


def parse_time(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def time_decay(published: str | None, now=None, half_life_hours: float = 24.0) -> float:
    """时间衰减，24 小时半衰期；时间缺失时取中间值 0.5。"""
    dt = parse_time(published)
    if dt is None:
        return 0.5
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    age_hours = max((now - dt).total_seconds() / 3600, 0)
    return math.pow(0.5, age_hours / half_life_hours)


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    # 长度差异超过 40% 时不可能是同一条新闻，跳过昂贵的序列比对
    if abs(len(a) - len(b)) / max(len(a), len(b)) > 0.4:
        return 0.0
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def _merge(kept_item: dict, new_item: dict) -> None:
    """合并同源重复条目，保留跨源数量用于热度评分。"""
    kept_item.setdefault("related_sources", []).append({
        "source": new_item.get("source"),
        "url": new_item.get("url"),
    })
    if new_item.get("score", 0) > kept_item.get("score", 0):
        for key in ("title", "summary", "url", "published"):
            if new_item.get(key):
                kept_item[key] = new_item[key]


def dedup(items: list[dict], title_threshold: float = 0.65,
          summary_threshold: float = 0.8) -> list[dict]:
    """三层去重：URL 精确 → 标题相似 → 摘要相似。"""
    kept: list[dict] = []
    seen_urls: set[str] = set()

    for item in items:
        url = item.get("url", "")
        merged = False

        if url and url in seen_urls:
            for existing in kept:
                if existing.get("url") == url:
                    _merge(existing, item)
                    merged = True
                    break
            if merged:
                continue

        if item.get("title"):
            for existing in kept:
                if similarity(item["title"], existing.get("title", "")) >= title_threshold:
                    _merge(existing, item)
                    merged = True
                    break
        if merged:
            continue

        summary = item.get("summary", "")
        if summary:
            for existing in kept:
                if similarity(summary, existing.get("summary", "")) >= summary_threshold:
                    _merge(existing, item)
                    merged = True
                    break
        if merged:
            continue

        if url:
            seen_urls.add(url)
        kept.append(dict(item))

    return kept


def score_items(items: list[dict], now=None) -> list[dict]:
    """score = 15 × 时间衰减 × 源权重 × (1 + log2 跨源数)。"""
    for item in items:
        decay = time_decay(item.get("published"), now)
        weight = float(item.get("weight", 1.0))
        source_count = max(int(item.get("source_count", 1)), 1)
        item["score"] = round(15 * decay * weight * (1 + math.log2(source_count)), 2)
    return items


def preprocess(items: list[dict], settings: dict, classifier=None, now=None):
    """完整流水线，返回 (入选条目, 统计信息, 全量排序条目)。"""
    original_count = len(items)
    deduped = dedup(items)

    for item in deduped:
        item["source_count"] = 1 + len(item.get("related_sources", []))

    scored = score_items(deduped, now)

    classifier_cfg = settings.get("classifier", {})
    kept, entertainment_blocked = classify_items(
        scored,
        classifier=classifier,
        block_entertainment=classifier_cfg.get("block_entertainment", True),
    )

    min_score = float(settings.get("min_score", 2))
    after_entertainment = len(kept)
    filtered = [i for i in kept if i["score"] >= min_score]
    filtered.sort(key=lambda x: (-x["score"], x.get("published") or ""))

    max_per_source = int(settings.get("max_per_source", 0) or 0)
    before_diversity = len(filtered)
    if max_per_source > 0:
        counts: dict[str, int] = {}
        diversified = []
        for entry in filtered:
            source_name = entry.get("source") or "未知信源"
            if counts.get(source_name, 0) >= max_per_source:
                continue
            counts[source_name] = counts.get(source_name, 0) + 1
            diversified.append(entry)
        filtered = diversified

    top_n = int(settings.get("top_n", 20))
    domestic_quota = min(int(settings.get("domestic_count", 10)), top_n)
    international_quota = min(int(settings.get("international_count", 10)),
                              top_n - domestic_quota)

    selected: list[dict] = []
    counts = {"国内": 0, "国际": 0}
    for entry in filtered:
        region = entry.get("region", "国际")
        if counts.get(region, 0) < (domestic_quota if region == "国内"
                                    else international_quota):
            selected.append(entry)
            counts[region] += 1

    # 某一组数量不足时，用另一组剩余条目补足总条数，不虚增条目。
    chosen = {id(entry) for entry in selected}
    for entry in filtered:
        if len(selected) >= top_n:
            break
        if id(entry) not in chosen:
            selected.append(entry)
            chosen.add(id(entry))

    # 国内在前、国际在后；组内保持热度排序。
    region_order = {"国内": 0, "国际": 1}
    selected.sort(key=lambda x: region_order.get(x.get("region", "国际"), 1))

    stats = {
        "original": original_count,
        "after_dedup": len(deduped),
        "entertainment_blocked": entertainment_blocked,
        "low_score_filtered": after_entertainment - before_diversity,
        "diversity_filtered": before_diversity - len(filtered),
        "selected": len(selected),
        "domestic_selected": sum(1 for i in selected if i.get("region") == "国内"),
        "international_selected": sum(1 for i in selected if i.get("region") == "国际"),
    }
    return selected, stats, filtered
