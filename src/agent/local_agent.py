"""本地采集 Agent 交互入口。

用法：
    python -m src.agent.local_agent
    python -m src.agent.local_agent "https://www.bilibili.com/video/BVxxxx"
    python -m src.agent.local_agent BVxxxx --refresh
    python -m src.agent.local_agent BVxxxx --allow-history
"""
from __future__ import annotations

import argparse
import sys

from src.agent.orchestrator import run_collection_agent
from src.collector.bilibili_client import BilibiliApiError
from src.collector.bv_parser import BvidParseError


def print_summary(result: dict) -> None:
    print("\n========== 采集摘要 ==========")
    print(f"BV 号：{result['bvid']}")
    if result.get("title"):
        print(f"标题：{result['title']}")
    print(f"缓存决策：{result.get('cache_action')}")
    if result.get("mode"):
        print(f"采集模式：{result['mode']}")
    if result.get("segment_count"):
        print(
            "分段："
            f"请求 {result['segment_count']} 包，"
            f"返回 {result['segment_returned']} 条，"
            f"新增 {result['segment_inserted']} 条"
        )
    if result.get("history_action"):
        print(f"历史补采：{result['history_action']}，新增 {result['history_inserted']} 条")
    print(f"数据库弹幕总数：{result['total']}")
    if result.get("sources"):
        sources = "，".join(f"{k}={v}" for k, v in result["sources"].items())
        print(f"来源分布：{sources}")
    if result.get("stop_reason"):
        print(f"结束原因：{result['stop_reason']}")

    visualization = result.get("visualization") or {}
    viz_status = visualization.get("status")
    if viz_status == "generated":
        print("可视化图表：")
        if visualization.get("wordcloud_path"):
            print(f"  词云：{visualization['wordcloud_path']}")
        if visualization.get("histogram_path"):
            print(f"  时间分布：{visualization['histogram_path']}")
    elif viz_status in {"skipped", "failed", "partial"}:
        print(f"可视化：{visualization.get('reason', viz_status)}")

    print("决策日志已写入 agent_decisions 表。")


def analyze(
    url_or_bvid: str,
    allow_history: bool,
    refresh: bool,
    visualize: bool | None = None,
) -> int:
    try:
        result = run_collection_agent(
            url_or_bvid,
            allow_history=allow_history,
            force_refresh=refresh,
            visualize=visualize,
            progress=print,
        )
    except (BvidParseError, BilibiliApiError) as exc:
        print(f"Agent 执行失败：{exc}", file=sys.stderr)
        return 1

    print_summary(result)
    return 0


def interactive_loop(
    allow_history_default: bool,
    refresh: bool,
    visualize: bool | None = None,
) -> int:
    print("本地 B 站弹幕采集 Agent")
    print("粘贴视频链接或 BV 号后回车；输入 q 退出。")
    print(f"历史登录态补采：{'默认允许' if allow_history_default else '默认关闭，可加 --allow-history 开启'}")

    while True:
        try:
            user_input = input("\n链接/BV> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return 0

        if not user_input:
            continue
        if user_input.lower() in {"q", "quit", "exit"}:
            print("已退出。")
            return 0

        allow_history = allow_history_default
        if not allow_history:
            answer = input("是否允许本次使用本机登录态补历史弹幕？[y/N] ").strip().lower()
            allow_history = answer in {"y", "yes", "是"}

        code = analyze(user_input, allow_history, refresh, visualize)
        if code != 0:
            print("本次任务失败，可更换链接或查看 crawl_logs / agent_decisions。")


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 B 站弹幕采集 Agent")
    parser.add_argument("url_or_bvid", nargs="?", help="视频链接或 BV 号；不传则进入交互模式")
    parser.add_argument("--allow-history", action="store_true", help="允许使用本机 .env 登录态补历史弹幕")
    parser.add_argument("--refresh", action="store_true", help="忽略缓存有效期并重新请求弹幕池")
    parser.add_argument("--visualize", action="store_true", help="采集后强制生成词云和时间分布图")
    parser.add_argument("--no-visualize", action="store_true", help="本次不生成可视化图表")
    args = parser.parse_args()

    visualize: bool | None = None
    if args.visualize:
        visualize = True
    elif args.no_visualize:
        visualize = False

    if args.url_or_bvid:
        return analyze(args.url_or_bvid, args.allow_history, args.refresh, visualize)

    return interactive_loop(args.allow_history, args.refresh, visualize)


if __name__ == "__main__":
    raise SystemExit(main())
