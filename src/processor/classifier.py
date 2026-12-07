"""新闻分类：默认关键词规则，LLM 分类器作为可插拔实现。"""

from __future__ import annotations

import json
import re

import requests

CATEGORY_KEYWORDS = {
    "国际": ["国际", "外交", "峰会", "联合国", "战争", "冲突", "制裁", "world", "diplomacy",
             "summit", "united nations", "war", "sanction", "foreign"],
    "时政": ["政府", "总统", "选举", "议会", "政策", "内阁", "大选", "government", "president",
             "election", "parliament", "policy", "cabinet"],
    "财经": ["经济", "市场", "股市", "央行", "利率", "融资", "收购", "贸易", "通胀", "economy",
             "market", "central bank", "interest rate", "funding", "acquisition", "stocks", "trade"],
    "科技": ["科技", "人工智能", "芯片", "模型", "卫星", "开源", "量子", "technology", "artificial intelligence",
             "ai ", "chip", "model", "satellite", "open source", "quantum"],
}

ENTERTAINMENT_KEYWORDS = [
    "娱乐", "明星", "电影", "电视剧", "综艺", "音乐", "演唱会", "票房", "红毯", "八卦", "恋情",
    "celebrity", "entertainment", "movie", "film", "music", "concert", "box office",
    "red carpet", "gossip", "tv show",
]

VALID_CATEGORIES = {"国际", "时政", "财经", "科技", "其他"}

# 国内/国际分组按正文判定：出现中国主体或中国地名即国内，其余归国际。
DOMESTIC_KEYWORDS = [
    "中国", "我国", "国内", "国务院", "中央", "全国", "人大", "政协", "外交部",
    "商务部", "国防部", "国家统计局", "中国人民银行", "工信部", "发改委",
    "教育部", "卫健委", "农业农村部", "交通运输部", "应急管理部",
    "北京", "上海", "广州", "深圳", "天津", "重庆", "河北", "山西", "辽宁",
    "吉林", "黑龙江", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
    "湖北", "湖南", "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃",
    "青海", "内蒙古", "广西", "西藏", "宁夏", "新疆", "香港", "澳门", "台湾",
    "china", "chinese", "beijing", "shanghai", "guangzhou", "shenzhen",
]


def classify_region(item: dict) -> str:
    """返回国内或国际；判定只基于标题与摘要，不依赖信源国别。"""
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    return "国内" if any(keyword in text for keyword in DOMESTIC_KEYWORDS) else "国际"


def classify_by_rule(item: dict) -> tuple[str, bool]:
    """返回 (分类, 是否娱乐)。娱乐判定优先于其它分类。"""
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    is_entertainment = any(kw in text for kw in ENTERTAINMENT_KEYWORDS)
    if is_entertainment:
        return "娱乐", True
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(kw in text for kw in keywords):
            return category, False
    return "其他", False


class LLMClassifier:
    """OpenAI 兼容接口的 LLM 分类器；接口与规则分类器一致。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 20):
        if not base_url or not api_key:
            raise ValueError("LLMClassifier 需要 base_url 与 api_key")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def classify(self, item: dict) -> dict | None:
        system = (
            "你是新闻分类器。只输出 JSON，格式为 "
            '{"category": "国际|时政|财经|科技|娱乐|其他", "is_entertainment": true|false}。'
            "娱乐圈、明星、影视综艺、音乐八卦一律归入娱乐。"
        )
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(
                    {"title": item.get("title", ""), "summary": item.get("summary", "")[:600]},
                    ensure_ascii=False)},
            ],
        }
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            match = re.search(r"\{.*\}", content, re.S)
            data = json.loads(match.group(0) if match else content)
            category = str(data.get("category", "其他"))
            if category not in VALID_CATEGORIES | {"娱乐"}:
                category = "其他"
            return {
                "category": category,
                "is_entertainment": bool(data.get("is_entertainment", category == "娱乐")),
            }
        except Exception:
            return None


def classify_items(items: list[dict], classifier=None, block_entertainment: bool = True):
    """给条目打分类标签；返回 (保留条目, 屏蔽的娱乐条数)。"""
    kept = []
    blocked = 0
    for item in items:
        result = classifier.classify(item) if classifier else None
        if result:
            category = result["category"]
            is_entertainment = result["is_entertainment"]
            source = "llm"
        else:
            category, is_entertainment = classify_by_rule(item)
            source = "rule"

        if block_entertainment and is_entertainment:
            blocked += 1
            continue

        item["category"] = category
        item["region"] = classify_region(item)
        item["is_entertainment"] = is_entertainment
        item["category_source"] = source
        kept.append(item)
    return kept, blocked
