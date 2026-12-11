"""每日定时入口：python run_daily.py [--demo] [--hours 24] [--city 北京] [--audio]"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.handler import run


def main() -> None:
    parser = argparse.ArgumentParser(description="每日热点新闻获取系统 MVP")
    parser.add_argument("--hours", type=int, default=24, help="采集时间窗（小时）")
    parser.add_argument("--demo", action="store_true", help="使用内置样例数据验证流程")
    parser.add_argument("--llm", action="store_true", help="启用 LLM 分类接口")
    parser.add_argument("--city", default=None, help="固定城市，覆盖自动 IP 定位")
    parser.add_argument("--audio", action="store_true", help="生成 MP3 音频")
    parser.add_argument("--no-translate", action="store_true", help="保留英文原文，不执行中文化")
    parser.add_argument("--top", type=int, default=0, help="覆盖入选条数")
    parser.add_argument("--tag", default="", help="输出文件名后缀标签（小写字母、数字、连字符）")
    args = parser.parse_args()

    result = run(
        hours=args.hours,
        demo=args.demo,
        use_llm=args.llm,
        city=args.city,
        # demo 冒烟默认不合成：未显式 --audio 时传 False，避免离线环境卡在 Edge TTS
        audio=True if args.audio else (False if args.demo else None),
        top_n=args.top or None,
        translate=not args.no_translate,
        tag=args.tag,
    )
    print("\n" + "=" * 50)
    print(f"完成：入选 {result['selected']} 条，脚本 {result.get('script_path')}")


if __name__ == "__main__":
    main()
