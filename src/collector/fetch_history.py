"""使用本机可选登录态按日期采集历史弹幕。

安全边界：
- SESSDATA 只从 .env / 环境变量读取；
- 不通过命令行参数传入，避免进入 shell 历史；
- 不写入数据库、日志或输出内容。

用法：
    # 列出某个月有历史弹幕的日期
    python -m src.collector.fetch_history BV1n21Ez9EQs --month 2025-01 --list-only

    # 只采集某一天
    python -m src.collector.fetch_history BV1n21Ez9EQs --date 2025-01-08

    # 采集某个月前 N 个有弹幕的日期（默认最多 5 天）
    python -m src.collector.fetch_history BV1n21Ez9EQs --month 2025-01 --fetch-all --max-dates 5
"""
from __future__ import annotations

import argparse
import sys
import time

from src.collector.bilibili_client import (
    BilibiliApiError,
    BilibiliPublicClient,
    LoginRequiredError,
    RateLimitError,
)
from src.collector.bv_parser import BvidParseError, extract_bvid
from src.collector.fetch_segments import _get_or_fetch_video
from src.storage.repository import (
    connect,
    count_danmaku,
    ensure_db,
    insert_danmaku,
    log_crawl_event,
)
from src.utils.secrets import has_sessdata


def fetch_one_date(
    client: BilibiliPublicClient,
    conn,
    bvid: str,
    cid: int,
    date: str,
    aid: int | None,
) -> tuple[int, int]:
    items = client.get_history_segment(
        cid=cid,
        date=date,
        aid=aid,
        bvid=bvid,
    )
    inserted = insert_danmaku(conn, bvid, [x.to_dict() for x in items], source="history")
    log_crawl_event(
        conn,
        bvid,
        "history_date_success",
        {"date": date, "returned_count": len(items), "inserted_count": inserted},
    )
    return len(items), inserted


def main() -> int:
    parser = argparse.ArgumentParser(description="按日期采集 B 站历史弹幕（可选本机登录态）")
    parser.add_argument("url_or_bvid", help="B 站视频链接或 BV 号")
    parser.add_argument("--month", help="查询月份，格式 YYYY-MM")
    parser.add_argument("--date", help="只采集指定日期，格式 YYYY-MM-DD")
    parser.add_argument("--list-only", action="store_true", help="只列出日期，不采集弹幕")
    parser.add_argument("--fetch-all", action="store_true", help="采集月份内的历史日期")
    parser.add_argument("--max-dates", type=int, default=5, help="单次最多采集天数，默认 5")
    parser.add_argument("--interval", type=float, default=1.5, help="日期间请求间隔秒数")
    args = parser.parse_args()

    if not args.month and not args.date:
        parser.error("至少提供 --month YYYY-MM 或 --date YYYY-MM-DD")
    if args.fetch_all and not args.month:
        parser.error("--fetch-all 需要与 --month 一起使用")

    ensure_db()
    bvid = extract_bvid(args.url_or_bvid)
    client = BilibiliPublicClient()
    conn = connect()

    try:
        video = _get_or_fetch_video(conn, client, bvid)
        cid = int(video["cid"])
        aid = video.get("aid")

        if args.date:
            returned, inserted = fetch_one_date(
                client, conn, bvid, cid, args.date, aid
            )
            print(f"{args.date}: 返回 {returned} 条，新增 {inserted} 条")
            print(f"数据库累计：{count_danmaku(conn, bvid)} 条")
            return 0

        dates = client.get_history_dates(cid, args.month, bvid)
        print(f"{args.month} 可采集日期：{', '.join(dates) if dates else '无'}")

        if args.list_only or not args.fetch_all:
            if not args.fetch_all:
                print("如需采集，请追加 --fetch-all，或使用 --date 指定单日。")
            return 0

        selected = dates[: max(0, args.max_dates)]
        total_returned = 0
        total_inserted = 0

        for index, date in enumerate(selected, start=1):
            returned, inserted = fetch_one_date(
                client, conn, bvid, cid, date, aid
            )
            total_returned += returned
            total_inserted += inserted
            print(f"[{index}/{len(selected)}] {date}: 返回 {returned}，新增 {inserted}")
            if index < len(selected):
                time.sleep(args.interval)

        print("\n历史日期采集完成")
        print(f"采集天数：{len(selected)}")
        print(f"接口返回：{total_returned} 条")
        print(f"新增入库：{total_inserted} 条")
        print(f"数据库累计：{count_danmaku(conn, bvid)} 条")
        return 0

    except LoginRequiredError as exc:
        log_crawl_event(conn, bvid, "history_login_required", {"error": str(exc)})
        print("需要本机登录态。请复制 .env.example 为 .env，并填写你自己的 BILIBILI_SESSDATA。", file=sys.stderr)
        print(f"接口说明：{exc}", file=sys.stderr)
        if not has_sessdata():
            print("当前未检测到 BILIBILI_SESSDATA。", file=sys.stderr)
        return 3
    except (BvidParseError, BilibiliApiError, RateLimitError) as exc:
        log_crawl_event(conn, bvid, "history_fetch_failed", {"error": str(exc)})
        print(f"历史弹幕采集失败：{exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
