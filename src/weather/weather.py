"""天气模块：IP 定位或固定城市，Open-Meteo 为主、OpenWeatherMap 可切换。"""

from __future__ import annotations

import os
from dataclasses import dataclass

import requests

WMO_TEXT = {
    0: "晴", 1: "大部晴朗", 2: "局部多云", 3: "阴",
    45: "雾", 48: "冻雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨", 56: "冻毛毛雨", 57: "强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "小阵雪", 86: "大阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}

OWM_TEXT = {
    800: "晴", 801: "局部多云", 802: "多云", 803: "阴", 804: "阴",
}

CITY_COORDS = {
    "北京": (39.9042, 116.4074), "上海": (31.2304, 121.4737),
    "广州": (23.1291, 113.2644), "深圳": (22.5431, 114.0579),
    "中国香港": (22.3193, 114.1694), "东京": (35.6762, 139.6503),
    "首尔": (37.5665, 126.9780), "伦敦": (51.5072, -0.1276),
    "巴黎": (48.8566, 2.3522), "纽约": (40.7128, -74.0060),
    "多哈": (25.2854, 51.5310), "利雅得": (24.7136, 46.6753),
    "莫斯科": (55.7558, 37.6173),
}

CITY_ZH = {
    "Beijing": "北京", "Shanghai": "上海", "Guangzhou": "广州", "Shenzhen": "深圳",
    "Hong Kong": "中国香港", "Tokyo": "东京", "Seoul": "首尔", "London": "伦敦",
    "Paris": "巴黎", "New York": "纽约", "Doha": "多哈", "Riyadh": "利雅得",
    "Moscow": "莫斯科",
    # 接口未返回中文时的拼音兜底，覆盖常见中国城市
    "Kunming": "昆明", "Chengdu": "成都", "Chongqing": "重庆", "Tianjin": "天津",
    "Wuhan": "武汉", "Xi'an": "西安", "Xian": "西安", "Hangzhou": "杭州",
    "Nanjing": "南京", "Suzhou": "苏州", "Changsha": "长沙", "Zhengzhou": "郑州",
    "Jinan": "济南", "Qingdao": "青岛", "Shenyang": "沈阳", "Harbin": "哈尔滨",
    "Changchun": "长春", "Hefei": "合肥", "Nanchang": "南昌", "Fuzhou": "福州",
    "Xiamen": "厦门", "Guiyang": "贵阳", "Nanning": "南宁", "Haikou": "海口",
    "Lanzhou": "兰州", "Xining": "西宁", "Yinchuan": "银川", "Urumqi": "乌鲁木齐",
    "Lhasa": "拉萨", "Hohhot": "呼和浩特", "Taiyuan": "太原", "Shijiazhuang": "石家庄",
    "Dalian": "大连", "Ningbo": "宁波", "Wuxi": "无锡", "Foshan": "佛山",
    "Macao": "中国澳门", "Macau": "中国澳门", "Taipei": "中国台北",
}


@dataclass
class WeatherInfo:
    city: str
    condition: str
    temp_min: float
    temp_max: float
    wind_speed: float
    wind_text: str
    advice: str
    provider: str


def wmo_to_text(code: int) -> str:
    return WMO_TEXT.get(int(code), "天气多变")


WIND_LABELS = ["无风", "软风", "轻风", "微风", "和风", "清风", "强风", "大风"]


def wind_level_number(speed_kmh: float) -> int:
    """按蒲福风级近似换算等级：0 无风，1 软风，依此类推。"""
    for threshold, level in ((1, 0), (6, 1), (12, 2), (20, 3),
                             (29, 4), (39, 5), (50, 6)):
        if speed_kmh < threshold:
            return level
    return 7


def wind_level(speed_kmh: float) -> str:
    """按蒲福风级近似把风速换算为中文描述。"""
    return WIND_LABELS[wind_level_number(speed_kmh)]


def travel_advice(condition: str, temp_min: float, temp_max: float, wind_speed: float) -> str:
    """确定性出行提示规则，供播报直接引用。"""
    if "雷" in condition:
        return "尽量避免户外活动，注意防雷"
    if "雪" in condition:
        return "注意保暖，路面湿滑，出行留意安全"
    if "雨" in condition:
        return "出门请携带雨具，注意路面湿滑"
    if wind_speed >= 40:
        return "风力较大，注意防风"
    if temp_max >= 32:
        return "天气炎热，注意防暑补水"
    if temp_min <= 0:
        return "天气寒冷，注意防寒保暖"
    return "天气适宜，适合出行"


def _build_info(city, condition, tmin, tmax, wind, provider) -> WeatherInfo:
    return WeatherInfo(
        city=city,
        condition=condition,
        temp_min=float(tmin),
        temp_max=float(tmax),
        wind_speed=float(wind),
        wind_text=wind_level(float(wind)),
        advice=travel_advice(condition, float(tmin), float(tmax), float(wind)),
        provider=provider,
    )


def resolve_location(config: dict, timeout: int = 15) -> tuple[str, float, float]:
    """返回 (中文城市名, 纬度, 经度)。自动模式失败时回退北京。"""
    if config.get("mode") == "fixed":
        city = config.get("fixed_city") or "北京"
        lat, lon = CITY_COORDS.get(city, CITY_COORDS["北京"])
        return city, lat, lon

    try:
        # lang=zh-CN 让定位接口直接返回中文地名；静态表用于接口忽略语言参数时兜底
        resp = requests.get("https://ipwho.is/", params={"lang": "zh-CN"}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("success"):
            raw_city = str(data.get("city") or "").strip()
            city = CITY_ZH.get(raw_city, raw_city) or "北京"
            return city, float(data["latitude"]), float(data["longitude"])
    except Exception:
        pass

    return "北京", CITY_COORDS["北京"]


def fetch_open_meteo(city: str, lat: float, lon: float, timeout: int = 15) -> WeatherInfo:
    resp = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min",
            "timezone": "auto",
            "forecast_days": 1,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    current = data["current"]
    daily = data["daily"]
    condition = wmo_to_text(current.get("weather_code", 0))
    return _build_info(
        city, condition,
        daily["temperature_2m_min"][0], daily["temperature_2m_max"][0],
        current.get("wind_speed_10m", 0), "Open-Meteo",
    )


WTTR_TEXT = {
    "Sunny": "晴", "Clear": "晴", "Partly cloudy": "局部多云", "Cloudy": "阴",
    "Overcast": "阴", "Mist": "雾", "Fog": "雾", "Rain": "雨", "Light rain": "小雨",
    "Moderate rain": "中雨", "Heavy rain": "大雨", "Snow": "雪", "Light snow": "小雪",
    "Thunderstorm": "雷暴",
}


def wttr_to_text(description: str) -> str:
    text = (description or "").strip()
    if text in WTTR_TEXT:
        return WTTR_TEXT[text]
    lowered = text.lower()
    for keyword, result in (("thunder", "雷暴"), ("snow", "雪"), ("rain", "雨"),
                            ("cloud", "多云"), ("fog", "雾"), ("mist", "雾")):
        if keyword in lowered:
            return result
    return "天气多变"


def fetch_wttr(city: str, lat: float, lon: float, timeout: int = 15) -> WeatherInfo:
    """免密钥备用天气源；主源不可达时使用。"""
    resp = requests.get(
        f"https://wttr.in/{lat:.4f},{lon:.4f}",
        params={"format": "j1"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    current = data["current_condition"][0]
    daily = data["weather"][0]
    condition = wttr_to_text(current.get("weatherDesc", [{}])[0].get("value", ""))
    return _build_info(
        city, condition,
        daily.get("mintempC", current.get("temp_C", 0)),
        daily.get("maxtempC", current.get("temp_C", 0)),
        current.get("windspeedKmph", 0), "wttr.in",
    )


def fetch_openweathermap(city: str, lat: float, lon: float, api_key: str,
                         timeout: int = 15) -> WeatherInfo:
    resp = requests.get(
        "https://api.openweathermap.org/data/2.5/weather",
        params={"lat": lat, "lon": lon, "appid": api_key, "units": "metric"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    code = int(data["weather"][0]["id"])
    if code in OWM_TEXT:
        condition = OWM_TEXT[code]
    elif 200 <= code < 300:
        condition = "雷阵雨"
    elif 300 <= code < 400:
        condition = "毛毛雨"
    elif 500 <= code < 600:
        condition = "雨"
    elif 600 <= code < 700:
        condition = "雪"
    else:
        condition = "雾"
    main = data["main"]
    wind = float(data.get("wind", {}).get("speed", 0)) * 3.6
    return _build_info(city, condition, main["temp_min"], main["temp_max"], wind,
                       "OpenWeatherMap")


def unavailable_weather(city: str = "北京") -> WeatherInfo:
    """天气源全部失败时的诚实兜底：不编造温度与风力。"""
    return WeatherInfo(city, "暂不可用", 0.0, 0.0, 0.0, "未知",
                       "请通过权威渠道查询实时天气", "unavailable")


def get_weather(settings: dict) -> WeatherInfo:
    config = settings.get("weather", {})
    timeout = int(config.get("timeout", 15))
    city, lat, lon = resolve_location(config, timeout)

    providers: list[tuple[str, object]] = []
    if config.get("provider") == "openweathermap":
        key_name = config.get("openweather_api_key_env", "OPENWEATHER_API_KEY")
        api_key = os.getenv(key_name, "")
        if api_key:
            providers.append(("OpenWeatherMap", lambda: fetch_openweathermap(
                city, lat, lon, api_key, timeout)))
    # 主源只等 8 秒，超时后尽快切备用源，避免整条流水线被单点阻塞
    providers.append(("Open-Meteo", lambda: fetch_open_meteo(city, lat, lon, min(timeout, 8))))
    providers.append(("wttr.in", lambda: fetch_wttr(city, lat, lon, timeout)))

    errors = []
    for name, provider in providers:
        try:
            return provider()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    print(f"  全部天气源不可用：{' | '.join(errors)}")
    return unavailable_weather(city)


def format_weather_zh(info: WeatherInfo) -> str:
    if info.provider == "unavailable":
        return f"今天，{info.city}天气数据暂不可用，请通过权威渠道查询实时天气。"
    return (
        f"今天，{info.city}{info.condition}，"
        f"气温 {info.temp_min:.0f} 到 {info.temp_max:.0f} 摄氏度，"
        f"{info.wind_text}，{info.advice}。"
    )
