"""三段式播客脚本：开场 → 男女分播新闻 → 天气收尾。

播报内容只包含事实性新闻文本与必要天气信息，不追加评价或凑字解说。
"""

from __future__ import annotations

import re
from datetime import datetime

from src.config import OUTPUT_DIR
from src.processor.sovereignty import normalize_sovereignty
from src.weather.weather import format_weather_zh

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
HOST_MALE = "男声"
HOST_FEMALE = "女声"


def count_cjk(text: str) -> int:
    """统计中文字符数，用于确定性的时长校验。"""
    return len(re.findall(r"[\u4e00-\u9fff]", text or ""))


def truncate_cjk(text: str, limit: int) -> str:
    """按中文字符数截断，保留完整句子边界附近的内容。"""
    count = 0
    chars = []
    for char in text or "":
        chars.append(char)
        if "\u4e00" <= char <= "\u9fff":
            count += 1
            if count >= limit:
                break
    return "".join(chars)


def _normalized(text: str) -> str:
    """用于判断摘要是否只是标题的重复。"""
    return re.sub(r"[\s，。！？、；：,\.!\?;:]+", "", text or "")


LIVE_REPORT_RE = re.compile(r"正在.{0,24}进行现场报道|现场报道|正在.{0,24}发回报道")


def is_live_report(text: str) -> bool:
    """识别记者现场连线等非新闻正文片段。"""
    return bool(LIVE_REPORT_RE.search(text or ""))


def normalize_title(text: str) -> str:
    """把被截断的职务前缀补回主体，例如「州长：…库尔斯克州…」。"""
    title = (text or "").strip()
    matched = re.match(r"^(州长|省长|市长|部长|发言人)[：:]\s*(.+)$", title)
    if not matched:
        return title
    role, rest = matched.group(1), matched.group(2)
    regions = re.findall(r"[\u4e00-\u9fff]{2,4}(?:州|省|市|县|区)", rest)
    if regions:
        return f"{regions[-1]}{role}：{rest}"
    return title


def broadcast_summary(item: dict) -> str:
    """返回可播报的摘要；空摘要、重复标题或现场报道片段直接丢弃。"""
    summary = (item.get("summary") or "").strip()
    title = _normalized(item.get("title") or "")
    compact = _normalized(summary)
    if not compact or is_live_report(summary):
        return ""
    if compact == title or compact.startswith(title) or title.startswith(compact):
        return ""
    return summary


def news_link(item: dict, title: str) -> str:
    """脚本文件里给出可点击链接；语音层会剥离 Markdown 链接语法。"""
    url = (item.get("url") or "").strip()
    return f"[{title}]({url})" if url.startswith(("http://", "https://")) else title


OPENING_DELAY_MINUTES = 3


def scheduled_opening_clock(settings: dict, now: datetime | None = None) -> str:
    """按“定时时刻 + 3 分钟”返回开场口播时间；无有效定时时刻时用当前时刻。"""
    now = now or datetime.now()
    scheduler = settings.get("scheduler") or {}
    raw = scheduler.get("time", settings.get("scheduler.time", ""))
    value = str(raw).strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value)
    if not match:
        return now.strftime("%H:%M")
    minutes = int(match.group(1)) * 60 + int(match.group(2)) + OPENING_DELAY_MINUTES
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}"


def format_opening(now: datetime, clock: str = "") -> str:
    clock = clock or now.strftime("%H:%M")
    date = f"{now.year} 年 {now.month:02d} 月 {now.day:02d} 日"
    weekday = WEEKDAYS[now.weekday()]
    return (
        f"Hello，大家好！今天是 {date}，{weekday}，现在时间：{clock}。"
        "欢迎收听每日热点新闻。"
    )


def format_news_turn(item: dict, index: int, detail_chars: int = 1200) -> str:
    """男声播带链接的标题，女声播摘要；没有独立摘要时不补任何内容。"""
    title = normalize_title(item.get("title") or "未命名新闻")
    if is_live_report(title):
        return ""
    lines = [f"{HOST_MALE}：{news_link(item, title)}。"]
    summary = truncate_cjk(broadcast_summary(item), detail_chars)
    if summary:
        lines.append(f"{HOST_FEMALE}：{summary}")
    return "\n".join(lines)


def format_closing(weather) -> str:
    return (
        f"{HOST_FEMALE}：{format_weather_zh(weather)}\n"
        f"{HOST_MALE}：感谢各位的收听，我们明天见！"
    )


def render_script(items: list[dict], weather, now: datetime, detail_chars: int = 1200,
                  clock: str = "") -> str:
    parts = [format_opening(now, clock), ""]
    current_region = None
    for index, item in enumerate(items, 1):
        region = item.get("region")
        if region in ("国内", "国际") and region != current_region:
            parts.append(f"## {region}新闻")
            current_region = region
        turn = format_news_turn(item, index, detail_chars)
        if turn:
            parts.append(turn)
    parts.extend(["", format_closing(weather)])
    return normalize_sovereignty("\n".join(parts))


def build_script(items: list[dict], weather, now: datetime | None = None,
                 min_chars: int = 200, max_chars: int = 4000,
                 clock: str = "") -> str:
    """只渲染真实新闻内容；超长时收紧摘要，不再追加解说凑字数。"""
    now = now or datetime.now()
    detail = 1200
    script = render_script(items, weather, now, detail, clock)
    length = count_cjk(script)

    while length > max_chars and detail > 60:
        detail = max(60, detail - 100)
        candidate = render_script(items, weather, now, detail, clock)
        candidate_length = count_cjk(candidate)
        if candidate_length >= length:
            break
        script, length = candidate, candidate_length

    return script


def validate_script(script: str, min_chars: int = 200, max_chars: int = 4000) -> tuple[bool, int]:
    """校验三段式必需语句与角色格式；返回 (是否通过, 中文字符数)。"""
    length = count_cjk(script)
    has_opening = "Hello，大家好！今天是" in script
    has_closing = "感谢各位的收听，我们明天见！" in script
    has_weather = "今天，" in script and (
        "气温" in script or "天气数据暂不可用" in script
    )
    no_old_hosts = "主播甲" not in script and "主播乙" not in script
    return (
        min_chars <= length <= max_chars and has_opening and has_closing
        and has_weather and no_old_hosts,
        length,
    )


def save_script(script: str, date_str: str) -> str:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"script-{date_str}.md"
    path.write_text(script, encoding="utf-8")
    return str(path)
