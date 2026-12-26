"""单视频弹幕池采集入口。

用法：
    python -m src.collector.fetch_video "https://www.bilibili.com/video/BVxxxx"
    python -m src.collector.fetch_video BVxxxx
"""
from __future__ import annotations

import argparse
import sys

from src.collector.bilibili_client import (
    BilibiliApiError,
    BilibiliPublicClient,
    RateLimitError,
    VideoUnavailableError,
)
from src.collector.bv_parser import BvidParseError, extract_bvid
from src.storage.repository import (
    connect,
    count_danmaku,
    ensure_db,
    insert_danmaku,
    log_crawl_event,
    upsert_video,
)


def fetch_once(user_input: str) -> dict[str, int | str]:
    ensure_db()
    client = BilibiliPublicClient()

    resolved_url = user_input
    if "b23.tv" in user_input:
        resolved_url = client.resolve_short_url(user_input)

    bvid = extract_bvid(resolved_url)
    conn = connect()

    try:
        log_crawl_event(conn, bvid, "fetch_start", {"input": user_input})

        meta = client.get_video_info(bvid)
        upsert_video(conn, meta)
        log_crawl_event(
            conn,
            bvid,
            "video_info_success",
            {
                "title": meta.get("title"),
                "cid": meta.get("cid"),
                "duration": meta.get("duration"),
                "danmaku_count": meta.get("danmaku_count"),
            },
        )

        items = client.get_pool_danmaku(int(meta["cid"]), bvid)
        records = [item.to_dict() for item in items]
        inserted = insert_danmaku(conn, bvid, records, source="pool")
        total = count_danmaku(conn, bvid)

        invalid_time = sum(item.video_time is None for item in items)
        log_crawl_event(
            conn,
            bvid,
            "pool_fetch_success",
            {
                "returned_count": len(items),
                "inserted_count": inserted,
                "database_total": total,
                "invalid_time_count": invalid_time,
            },
        )

        return {
            "bvid": bvid,
            "title": meta.get("title") or "",
            "cid": meta.get("cid") or "",
            "returned": len(items),
            "inserted": inserted,
            "total": total,
        }
    except RateLimitError as exc:
        log_crawl_event(conn, bvid, "rate_limited", {"error": str(exc)})
        raise
    except VideoUnavailableError as exc:
        log_crawl_event(conn, bvid, "video_unavailable", {"error": str(exc)})
        raise
    except BilibiliApiError as exc:
        log_crawl_event(conn, bvid, "fetch_failed", {"error": str(exc)})
        raise
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="采集单个 B 站视频的弹幕池数据")
    parser.add_argument("url_or_bvid", help="B 站视频链接、BV 号或 b23.tv 短链")
    args = parser.parse_args()

    try:
        result = fetch_once(args.url_or_bvid)
    except (BvidParseError, BilibiliApiError) as exc:
        print(f"采集失败：{exc}", file=sys.stderr)
        return 1

    print("采集完成")
    print(f"BV 号：{result['bvid']}")
    print(f"标题：{result['title']}")
    print(f"本次接口返回：{result['returned']} 条")
    print(f"新增入库：{result['inserted']} 条")
    print(f"数据库累计：{result['total']} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
