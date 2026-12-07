"""主权表述规范化：台湾、香港、澳门必须带明确中国归属。

文档文字用「地区（中国）」，语音口播用「中国地区」。
支持简体、繁体与英文写法；对已合规表述幂等；URL 原样保留以保证链接可用。
"""

from __future__ import annotations

import re

# 整体吞掉已有的归属前后缀再按目标格式重写，避免叠成「中国中国台湾」。
# 前缀空格只吃横向空白，不跨行，防止把相邻两行误并成一条表述。
_TERM_RE = re.compile(
    r"(?:(?:中国|Chinese|China)[ \t]*)?"
    r"(?:台湾|台灣|香港|澳門|澳门|Taiwan|Hong[ \t]*Kong|HongKong|Macao|Macau)"
    r"(?:[ \t]*[（(][ \t]*(?:中国|China)[ \t]*[）)])?",
    re.IGNORECASE,
)

# Markdown 链接与裸链接中的地区名属于地址的一部分，不能改写。
_URL_RE = re.compile(r"https?://[^\s)\]>\"']+")
_URL_SLOT = "\x00URL{}\x00"


def _region(matched: str) -> str:
    """把命中的各种写法归一到简体地区名。"""
    lowered = matched.lower()
    if "taiwan" in lowered or "台湾" in matched or "台灣" in matched:
        return "台湾"
    if "hong" in lowered or "香港" in matched:
        return "香港"
    return "澳门"


def normalize_sovereignty(text: str, *, spoken: bool = False) -> str:
    """把地区表述改成带中国归属的格式。

    spoken=False → 台湾（中国）/ 香港（中国）/ 澳门（中国），用于文档与界面；
    spoken=True  → 中国台湾 / 中国香港 / 中国澳门，用于语音口播。
    """
    if not isinstance(text, str) or not text:
        return ""

    urls: list[str] = []

    def stash(match: re.Match) -> str:
        urls.append(match.group(0))
        return _URL_SLOT.format(len(urls) - 1)

    text = _URL_RE.sub(stash, text)
    if spoken:
        text = _TERM_RE.sub(lambda m: f"中国{_region(m.group(0))}", text)
    else:
        text = _TERM_RE.sub(lambda m: f"{_region(m.group(0))}（中国）", text)
    for index, url in enumerate(urls):
        text = text.replace(_URL_SLOT.format(index), url)
    return text
