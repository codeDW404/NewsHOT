"""对只有标题的条目抓取原文 description，补足可播报摘要。"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import re
from html import unescape
from urllib.parse import urlparse

import requests

from src.collectors.rss import strip_html

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
META_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
DESC_ATTR_RE = re.compile(
    r"""(?:name|property)\s*=\s*["'](?:description|og:description)["']""",
    re.IGNORECASE,
)
CONTENT_ATTR_RE = re.compile(r"""content\s*=\s*["']([^"']*)["']""", re.IGNORECASE)


def is_public_http_url(url: str) -> bool:
    """只允许公网 http(s) 地址，避免抓取内网地址。"""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        address = ipaddress.ip_address(parsed.hostname)
        return address.is_global
    except ValueError:
        return True


def fetch_article_summary(url: str, timeout: int = 8) -> str:
    """从原文页面提取 description；取不到时返回空串，不编造内容。"""
    if not is_public_http_url(url):
        return ""
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    html = resp.text[:400_000]
    for tag in META_RE.findall(html):
        if not DESC_ATTR_RE.search(tag):
            continue
        matched = CONTENT_ATTR_RE.search(tag)
        if not matched:
            continue
        text = strip_html(unescape(matched.group(1)))
        if len(text) >= 20:
            return text[:1200]
    return ""


def needs_enrichment(item: dict) -> bool:
    return len((item.get("summary") or "").strip()) < 20


def enrich_summaries(items: list[dict], settings: dict) -> tuple[list[dict], dict]:
    """并发补全 Selected 条目；失败项保留原样。"""
    cfg = settings.get("article_fetch", {})
    if not cfg.get("enabled", True):
        return items, {"attempted": 0, "enriched": 0}

    timeout = int(cfg.get("timeout", 8))
    max_items = int(cfg.get("max_items", 10))
    targets = [item for item in items if needs_enrichment(item)][:max_items]
    if not targets:
        return items, {"attempted": 0, "enriched": 0}

    enriched = 0
    workers = min(4, len(targets))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(fetch_article_summary, item.get("url", ""), timeout): item
            for item in targets
        }
        for future in concurrent.futures.as_completed(futures):
            try:
                summary = future.result()
            except Exception:
                summary = ""
            if summary:
                futures[future]["summary"] = summary
                enriched += 1

    return items, {"attempted": len(targets), "enriched": enriched}
