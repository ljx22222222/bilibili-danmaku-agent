"""按 6 分钟分段采集视频弹幕。

用法：
    # 只测试第 1 个分段
    python -m src.collector.fetch_segments BV1n21Ez9EQs --max-segments 1

    # 采集全部分段
    python -m src.collector.fetch_segments BV1n21Ez9EQs
"""
from __future__ import annotations

import argparse
import math
import sys
import time

from src.collector.bilibili_client import (
    BilibiliApiError,
    BilibiliPublicClient,
    RateLimitError,
)
from src.collector.bv_parser import BvidParseError, extract_bvid
from src.storage.repository import (
    connect,
    count_danmaku,
    ensure_db,
    insert_danmaku,
    log_crawl_event,
    upsert_segment,
    upsert_video,
)

SEGMENT_SECONDS = 360


def _get_or_fetch_video(conn, client: BilibiliPublicClient, bvid: str) -> dict:
    row = conn.execute(
        "SELECT bvid, aid, cid, title, duration FROM videos WHERE bvid = ?",
        (bvid,),
    ).fetchone()

    if row and row["cid"] and row["duration"]:
        return dict(row)

    meta = client.get_video_info(bvid)
    upsert_video(conn, meta)
    return meta


def fetch_segments(
    user_input: str,
    max_segments: int | None = None,
    interval_seconds: float = 1.2,
    max_retries: int = 3,
) -> dict[str, int | str]:
    ensure_db()
    bvid = extract_bvid(user_input)
    client = BilibiliPublicClient()
    conn = connect()

    total_returned = 0
    total_inserted = 0
    success_segments = 0
    failed_segments = 0

    try:
        video = _get_or_fetch_video(conn, client, bvid)
        cid = int(video["cid"])
        aid = video.get("aid")
        duration = int(video.get("duration") or 0)
        planned_segments = max(1, math.ceil(duration / SEGMENT_SECONDS))
        if max_segments is not None:
            planned_segments = min(planned_segments, max_segments)

        log_crawl_event(
            conn,
            bvid,
            "segment_fetch_start",
            {
                "cid": cid,
                "duration": duration,
                "planned_segments": planned_segments,
                "interval_seconds": interval_seconds,
            },
        )

        for index in range(1, planned_segments + 1):
            items = None
            last_error = ""

            for attempt in range(1, max_retries + 1):
                try:
                    items = client.get_segment_danmaku(
                        cid=cid,
                        segment_index=index,
                        aid=aid,
                        bvid=bvid,
                    )
                    break
                except RateLimitError:
                    # 风控时不继续打后续分段，避免扩大请求频率。
                    raise
                except BilibiliApiError as exc:
                    last_error = str(exc)
                    if attempt < max_retries:
                        backoff = min(2 ** (attempt - 1), 8)
                        log_crawl_event(
                            conn,
                            bvid,
                            "segment_retry",
                            {
                                "segment_index": index,
                                "attempt": attempt,
                                "backoff_seconds": backoff,
                                "error": last_error,
                            },
                        )
                        time.sleep(backoff)

            if items is None:
                failed_segments += 1
                upsert_segment(conn, bvid, index, "failed", 0)
                log_crawl_event(
                    conn,
                    bvid,
                    "segment_failed",
                    {"segment_index": index, "error": last_error},
                )
                continue

            records = [item.to_dict() for item in items]
            inserted = insert_danmaku(conn, bvid, records, source="segment")
            upsert_segment(conn, bvid, index, "success", len(items))
            log_crawl_event(
                conn,
                bvid,
                "segment_success",
                {
                    "segment_index": index,
                    "returned_count": len(items),
                    "inserted_count": inserted,
                },
            )

            total_returned += len(items)
            total_inserted += inserted
            success_segments += 1
            print(
                f"分段 {index}/{planned_segments}: "
                f"返回 {len(items)} 条，新增 {inserted} 条"
            )

            if index < planned_segments:
                time.sleep(interval_seconds)

        database_total = count_danmaku(conn, bvid)
        log_crawl_event(
            conn,
            bvid,
            "segment_fetch_finish",
            {
                "planned_segments": planned_segments,
                "success_segments": success_segments,
                "failed_segments": failed_segments,
                "returned_count": total_returned,
                "inserted_count": total_inserted,
                "database_total": database_total,
            },
        )

        return {
            "bvid": bvid,
            "planned_segments": planned_segments,
            "success_segments": success_segments,
            "failed_segments": failed_segments,
            "returned": total_returned,
            "inserted": total_inserted,
            "total": database_total,
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="按分段采集 B 站视频弹幕")
    parser.add_argument("url_or_bvid", help="B 站视频链接或 BV 号")
    parser.add_argument(
        "--max-segments",
        type=int,
        default=None,
        help="只采集前 N 个分段，用于小范围测试",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=1.2,
        help="分段请求间隔秒数，默认 1.2 秒",
    )
    args = parser.parse_args()

    try:
        result = fetch_segments(
            args.url_or_bvid,
            max_segments=args.max_segments,
            interval_seconds=args.interval,
        )
    except (BvidParseError, BilibiliApiError) as exc:
        print(f"分段采集失败：{exc}", file=sys.stderr)
        return 1

    print("\n分段采集完成")
    print(f"计划分段：{result['planned_segments']}")
    print(f"成功/失败：{result['success_segments']}/{result['failed_segments']}")
    print(f"接口返回：{result['returned']} 条")
    print(f"新增入库：{result['inserted']} 条")
    print(f"数据库累计：{result['total']} 条")
    return 0 if result["failed_segments"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
