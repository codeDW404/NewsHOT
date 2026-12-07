"""RSS 采集：官方频道优先，失效源用 Google News 站内订阅兜底。"""

from __future__ import annotations

import concurrent.futures
import re
from datetime import datetime, timedelta, timezone
from html import unescape

import feedparser
import requests

from src.config import enabled_sources

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def strip_html(text: str) -> str:
    """去除 HTML 标签与实体，供标题和摘要使用。"""
    if not text:
        return ""
    cleaned = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", text,
                     flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", unescape(cleaned)).strip()


def parse_entry_date(entry: dict):
    """从 feedparser 条目取 UTC 发布时间。"""
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime(*parsed[:6], tzinfo=timezone.utc)
    return None


def entries_to_items(entries, source: dict, cutoff: datetime, via: str = "official",
                     require_pubdate: bool = True, now: datetime | None = None) -> list[dict]:
    """把 feed 条目转为标准条目；无发布时间的条目不得绕过 24 小时窗口。"""
    items = []
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    for entry in entries:
        published = parse_entry_date(entry)
        if published is None and require_pubdate:
            continue
        if published and (published < cutoff or published > now + timedelta(minutes=10)):
            continue
        title = strip_html(entry.get("title", ""))
        if via == "fallback":
            title = re.sub(r"\s-\s[^-]{1,40}$", "", title)
        summary = strip_html(entry.get("summary") or entry.get("description") or "")
        if not summary:
            contents = entry.get("content") or []
            if contents and isinstance(contents, list):
                summary = strip_html(contents[0].get("value") or "")
        summary = summary[:1200]
        link = str(entry.get("link") or "")
        if not link.lower().startswith(("http://", "https://")):
            link = ""
        items.append({
            "title": title,
            "url": link,
            "summary": summary,
            "source": source["name"],
            "source_id": source["id"],
            "source_type": "rss",
            "via": via,
            "weight": float(source.get("weight", 1.0)),
            "channels": source.get("channels", []),
            "published": published.isoformat() if published else None,
        })
    return items


def fetch_feed(url: str, timeout: int):
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return feedparser.parse(resp.content)


def collect_source(source: dict, hours: int, timeout: int = 15) -> tuple[list[dict], dict]:
    """采集单个信源，返回条目与健康状态。"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    items: list[dict] = []
    error = ""

    for url in source.get("urls", []):
        try:
            feed = fetch_feed(url, timeout)
            got = entries_to_items(feed.entries, source, cutoff, now=now)
            if got:
                items.extend(got)
            elif feed.entries:
                error = f"{url}: {len(feed.entries)} 条均无 24h 内有效发布时间"
        except Exception as exc:
            error = f"{url}: {exc}"

    via = "official"
    if not items and source.get("fallback"):
        via = "fallback"
        try:
            feed = fetch_feed(source["fallback"], timeout)
            got = entries_to_items(feed.entries, source, cutoff, via=via, now=now)
            items.extend(got)
        except Exception as exc:
            error = f"fallback: {exc}"

    if items:
        status = "ok" if via == "official" else "fallback"
    else:
        status = "failed"

    health = {
        "id": source.get("id"),
        "name": source.get("name"),
        "status": status,
        "count": len(items),
        "error": error[:200],
    }
    return items, health


def collect_rss(hours: int = 24, sources: list[dict] | None = None, max_workers: int = 6):
    """并发采集所有已勾选信源。"""
    sources = sources if sources is not None else enabled_sources()
    all_items: list[dict] = []
    health: list[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(collect_source, s, hours) for s in sources]
        for future in futures:
            items, report = future.result()
            all_items.extend(items)
            health.append(report)

    return all_items, health
