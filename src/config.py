"""配置加载：只依赖 PyYAML，路径相对项目根目录。"""

from pathlib import Path
import os
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"  # 交付成品：脚本、MP3、入选 JSON 与健康检查


def load_yaml(name: str) -> dict:
    path = CONFIG_DIR / name
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_sources() -> list[dict]:
    return load_yaml("feeds.yaml").get("sources", [])


def enabled_sources() -> list[dict]:
    return [s for s in load_sources() if s.get("enabled", False)]


def load_settings() -> dict:
    return load_yaml("settings.yaml")


def resolve_env(name: str, default: str = "") -> str:
    return os.getenv(name, default)
