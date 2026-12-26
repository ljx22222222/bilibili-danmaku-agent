"""固定弹幕池、全分段与 Agent 自适应采集策略对照基准。

特点：
- 只请求无需登录的公开视频信息、弹幕池和分段接口；
- 弹幕只在内存中按 dmid 去重统计，不写入主 SQLite 数据库，避免历史入库顺序影响“新增”口径；
- 元数据接口是三种策略的共同前置请求，单独统计，不计入各策略业务请求数；
- 页面弹幕数只是平台展示的累计口径，覆盖率仅作为近似代理指标。

用法：
    python -m src.evaluation.collection_benchmark
    python -m src.evaluation.collection_benchmark BV1n21Ez9EQs --interval 1.5
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from src.agent.decision import (
    decide_collection_mode,
    decide_segment_continuation,
    merge_config,
)
from src.collector.bilibili_client import (
    BilibiliApiError,
    BilibiliPublicClient,
    DanmakuItem,
    RateLimitError,
)
from src.collector.bv_parser import extract_bvid
from src.collector.fetch_segments import SEGMENT_SECONDS
from src.utils.config import load_config

ROOT_DIR = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT_DIR / "experiments" / "collection"

DEFAULT_BVIDS = [
    "BV1FS8J6iE49",  # 短视频、弹幕较多
    "BV1n21Ez9EQs",  # 20 分钟以上长视频
    "BV1goUhzLET4",  # 低弹幕/新视频
]

STRATEGY_NAMES = {
    "fixed_pool": "固定弹幕池",
    "full_segments": "固定全分段",
    "pool_plus_all_segments": "弹幕池+全分段",
    "adaptive_agent": "Agent自适应",
}


def md_text(value: Any) -> str:
    """转义 Markdown 表格中的换行和竖线。"""
    text = "—" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def item_id(item: DanmakuItem) -> str:
    """优先使用 dmid；极端缺失时用时间和正文生成内存去重键。"""
    if item.dmid:
        return str(item.dmid)
    return f"generated:{item.video_time}:{item.send_time}:{item.content}"


def timed_call(func, *args, **kwargs) -> tuple[Any, float]:
    start = time.perf_counter()
    result = func(*args, **kwargs)
    return result, time.perf_counter() - start


def fetch_segment_with_retry(
    client: BilibiliPublicClient,
    cid: int,
    index: int,
    aid: int | None,
    bvid: str,
    max_retries: int = 3,
) -> tuple[list[DanmakuItem], float]:
    last_error = ""
    elapsed_total = 0.0

    for attempt in range(1, max_retries + 1):
        try:
            items, elapsed = timed_call(
                client.get_segment_danmaku,
                cid=cid,
                segment_index=index,
                aid=aid,
                bvid=bvid,
            )
            return items, elapsed_total + elapsed
        except RateLimitError:
            raise
        except BilibiliApiError as exc:
            last_error = str(exc)
            if attempt < max_retries:
                backoff = min(2 ** (attempt - 1), 8)
                time.sleep(backoff)
                elapsed_total += backoff

    raise BilibiliApiError(last_error or f"分段 {index} 请求失败")


def coverage_ratio(unique_count: int, page_count: int | None) -> float | None:
    page_count = int(page_count or 0)
    if page_count <= 0:
        return None
    return unique_count / page_count


def format_ratio(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.2f}%"


def benchmark_video(
    client: BilibiliPublicClient,
    bvid: str,
    config: dict[str, Any],
    interval: float,
) -> dict[str, Any]:
    """对单个视频采集同一组原始响应，并离线模拟三种策略。"""
    meta, meta_elapsed = timed_call(client.get_video_info, bvid)
    cid = int(meta["cid"])
    aid = meta.get("aid")
    duration = int(meta.get("duration") or 0)
    page_count = int(meta.get("danmaku_count") or 0)
    total_segments = max(1, math.ceil(duration / SEGMENT_SECONDS))

    pool_items, pool_elapsed = timed_call(
        client.get_pool_danmaku, cid, bvid
    )
    pool_ids = {item_id(item) for item in pool_items}

    mode_decision = decide_collection_mode(
        duration_seconds=duration,
        page_danmaku_count=page_count,
        pool_returned=len(pool_items),
        config=config,
    )

    segment_metrics: list[dict[str, Any]] = []
    segment_union: set[str] = set()
    known_after_pool = set(pool_ids)
    previous_segment_ids: set[str] = set()
    failed_segments: list[int] = []

    # 全部分段只实际请求一次；Agent 策略基于同一组响应和耗时做前缀模拟，
    # 避免对同一视频重复打接口。
    if mode_decision.get("fetch_segments"):
        for index in range(1, total_segments + 1):
            try:
                items, request_elapsed = fetch_segment_with_retry(
                    client, cid, index, aid, bvid
                )
            except RateLimitError:
                raise
            except BilibiliApiError as exc:
                failed_segments.append(index)
                segment_metrics.append(
                    {
                        "index": index,
                        "returned": 0,
                        "response_unique": 0,
                        "new_vs_known": 0,
                        "overlap_pool": 0,
                        "new_pool_overlap": 0,
                        "overlap_previous_segments": 0,
                        "elapsed_seconds": None,
                        "error": str(exc),
                    }
                )
                # 与线上编排器一致：普通分段失败后中止后续请求。
                break

            ids = {item_id(item) for item in items}
            new_vs_known = len(ids - known_after_pool)
            metric = {
                "index": index,
                "returned": len(items),
                "response_unique": len(ids),
                "new_vs_known": new_vs_known,
                "overlap_pool": len(ids & pool_ids),
                "new_pool_overlap": len((ids & pool_ids) - previous_segment_ids),
                "overlap_previous_segments": len(ids & previous_segment_ids),
                "elapsed_seconds": round(request_elapsed, 3),
                "error": None,
            }
            segment_metrics.append(metric)

            segment_union.update(ids)
            known_after_pool.update(ids)
            previous_segment_ids.update(ids)

            if index < total_segments:
                time.sleep(interval)
    else:
        # 即使 Agent 不请求分段，为了得到“固定全分段”对照，仍请求一个或全部分段。
        # 对短视频通常只有 1 包；低弹幕视频也只有 1 包。
        for index in range(1, total_segments + 1):
            try:
                items, request_elapsed = fetch_segment_with_retry(
                    client, cid, index, aid, bvid
                )
            except RateLimitError:
                raise
            except BilibiliApiError as exc:
                failed_segments.append(index)
                segment_metrics.append(
                    {
                        "index": index,
                        "returned": 0,
                        "response_unique": 0,
                        "new_vs_known": 0,
                        "overlap_pool": 0,
                        "new_pool_overlap": 0,
                        "overlap_previous_segments": 0,
                        "elapsed_seconds": None,
                        "error": str(exc),
                    }
                )
                break

            ids = {item_id(item) for item in items}
            new_vs_known = len(ids - known_after_pool)
            segment_metrics.append(
                {
                    "index": index,
                    "returned": len(items),
                    "response_unique": len(ids),
                    "new_vs_known": new_vs_known,
                    "overlap_pool": len(ids & pool_ids),
                    "new_pool_overlap": len((ids & pool_ids) - previous_segment_ids),
                    "overlap_previous_segments": len(ids & previous_segment_ids),
                    "elapsed_seconds": round(request_elapsed, 3),
                    "error": None,
                }
            )
            segment_union.update(ids)
            known_after_pool.update(ids)
            previous_segment_ids.update(ids)

            if index < total_segments:
                time.sleep(interval)

    success_metrics = [m for m in segment_metrics if m.get("error") is None]
    segment_latencies = [float(m["elapsed_seconds"] or 0.0) for m in success_metrics]
    requested_segment_count = len(success_metrics)
    segment_elapsed = sum(segment_latencies)
    if requested_segment_count > 1:
        segment_elapsed += interval * (requested_segment_count - 1)

    pool_plus_all_ids = set(pool_ids) | segment_union

    # Agent 自适应前缀模拟。
    adaptive_segment_count = 0
    adaptive_returned = len(pool_items)
    adaptive_elapsed = pool_elapsed
    adaptive_pool_overlap = 0
    adaptive_stop_reason = mode_decision["mode"]
    consecutive_low = 0

    if mode_decision.get("fetch_segments"):
        for metric in segment_metrics:
            if metric.get("error"):
                adaptive_stop_reason = "segment_failed"
                break

            index = int(metric["index"])
            new_count = int(metric["new_vs_known"])
            adaptive_pool_overlap += int(metric.get("new_pool_overlap") or 0)
            adaptive_segment_count += 1
            adaptive_returned += int(metric["returned"])
            adaptive_elapsed += float(metric["elapsed_seconds"] or 0.0)
            if adaptive_segment_count > 1:
                adaptive_elapsed += interval

            # 注意：metric.new_vs_known 是相对弹幕池和此前分段的新增，
            # 与线上编排器的“本次实际新增”语义一致（忽略历史来源已存在记录的情况除外）。
            if new_count < int(config["stop"]["min_new_danmaku_per_segment"]):
                consecutive_low += 1
            else:
                consecutive_low = 0

            continuation = decide_segment_continuation(
                segment_index=index,
                total_segments=total_segments,
                inserted_count=new_count,
                consecutive_low_gain=consecutive_low,
                config=config,
            )
            adaptive_stop_reason = continuation["action"]

            # adaptive_ids 只累计 Agent 实际会请求到的前缀。
            # segment_union 已包含全部分段，因此按 index 从原始结果无法直接切集合；
            # 这里使用 metric 没有保存 ID 集合，故用累计新增数不能还原唯一集合，
            # 改为在下方重新按前缀统计：benchmark 主循环中 known 已推进，
            # 所以这里通过 new_count 累计唯一总数。
            if continuation["action"] != "continue":
                break

    # 为避免在 metric 中保存大量文本，Agent 唯一数使用“池唯一数 + 前缀新增”。
    adaptive_unique_count = len(pool_ids)
    for metric in segment_metrics[:adaptive_segment_count]:
        if metric.get("error"):
            break
        adaptive_unique_count += int(metric["new_vs_known"])

    rows = [
        {
            "strategy": "fixed_pool",
            "requests": 1,
            "returned_records": len(pool_items),
            "unique_danmaku": len(pool_ids),
            "new_vs_pool": 0,
            "overlap_with_pool": 0,
            "elapsed_seconds": round(pool_elapsed, 3),
            "coverage_proxy": coverage_ratio(len(pool_ids), page_count),
            "stop_reason": "single_pool_request",
        },
        {
            "strategy": "full_segments",
            "requests": requested_segment_count,
            "returned_records": sum(int(m["returned"]) for m in success_metrics),
            "unique_danmaku": len(segment_union),
            "new_vs_pool": len(segment_union - pool_ids),
            "overlap_with_pool": len(segment_union & pool_ids),
            "elapsed_seconds": round(segment_elapsed, 3),
            "coverage_proxy": coverage_ratio(len(segment_union), page_count),
            "stop_reason": "all_planned_segments",
        },
        {
            "strategy": "pool_plus_all_segments",
            "requests": 1 + requested_segment_count,
            "returned_records": len(pool_items)
            + sum(int(m["returned"]) for m in success_metrics),
            "unique_danmaku": len(pool_plus_all_ids),
            "new_vs_pool": len(pool_plus_all_ids - pool_ids),
            "overlap_with_pool": len(segment_union & pool_ids),
            "elapsed_seconds": round(pool_elapsed + segment_elapsed, 3),
            "coverage_proxy": coverage_ratio(len(pool_plus_all_ids), page_count),
            "stop_reason": "all_sources_union",
        },
        {
            "strategy": "adaptive_agent",
            "requests": 1 + adaptive_segment_count,
            "returned_records": adaptive_returned,
            "unique_danmaku": adaptive_unique_count,
            "new_vs_pool": max(0, adaptive_unique_count - len(pool_ids)),
            "overlap_with_pool": adaptive_pool_overlap,
            "elapsed_seconds": round(adaptive_elapsed, 3),
            "coverage_proxy": coverage_ratio(adaptive_unique_count, page_count),
            "stop_reason": adaptive_stop_reason,
        },
    ]

    return {
        "bvid": bvid,
        "title": meta.get("title"),
        "duration_seconds": duration,
        "page_danmaku_count": page_count,
        "total_segments": total_segments,
        "metadata_requests": 1,
        "metadata_elapsed_seconds": round(meta_elapsed, 3),
        "mode_decision": {
            "mode": mode_decision["mode"],
            "reason": mode_decision["reason"],
            "input_state": mode_decision["input_state"],
        },
        "failed_segments": failed_segments,
        "segment_metrics": segment_metrics,
        "strategies": rows,
    }


def write_outputs(results: list[dict[str, Any]], interval: float) -> dict[str, Path]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    json_path = OUTPUT_DIR / f"collection_benchmark_{stamp}.json"
    csv_path = OUTPUT_DIR / f"collection_benchmark_{stamp}.csv"
    md_path = OUTPUT_DIR / f"2026-12-23_采集策略对照_{stamp}.md"

    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "interval_seconds": interval,
        "notes": [
            "公开接口、内存去重、不写入主数据库。",
            "元数据请求为所有策略共同前置成本，未计入策略 requests。",
            "coverage_proxy = 唯一dmid数 / 视频页 danmaku_count；页面计数不是可获取全量真值。",
            "Agent 策略基于实际分段响应前缀和相同阈值模拟；未启用登录态历史接口。",
        ],
        "videos": results,
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    fieldnames = [
        "bvid",
        "title",
        "duration_seconds",
        "page_danmaku_count",
        "total_segments",
        "strategy",
        "requests",
        "returned_records",
        "unique_danmaku",
        "new_vs_pool",
        "overlap_with_pool",
        "elapsed_seconds",
        "coverage_proxy",
        "stop_reason",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for video in results:
            for row in video["strategies"]:
                flat = {"bvid": video["bvid"], "title": video["title"], **row}
                if flat.get("coverage_proxy") is not None:
                    flat["coverage_proxy"] = f"{flat['coverage_proxy']:.6f}"
                writer.writerow({key: flat.get(key) for key in fieldnames})

    lines = [
        "# 采集策略对照实验",
        "",
        f"生成时间：{payload['generated_at']}",
        "",
        "## 口径说明",
        "",
        *[f"- {note}" for note in payload["notes"]],
        "",
        "## 汇总表",
        "",
        "| 视频 | 时长(秒) | 页面弹幕 | 策略 | 请求数 | 返回记录 | 唯一弹幕 | 相对池新增 | 与池重复 | 耗时(秒) | 近似覆盖率 | 停止原因 |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]

    for video in results:
        for row in video["strategies"]:
            overlap = row["overlap_with_pool"]
            lines.append(
                "| {title} | {duration} | {page} | {strategy} | {requests} | "
                "{returned} | {unique} | {new} | {overlap} | {elapsed} | {coverage} | {stop} |".format(
                    title=md_text(video["title"] or video["bvid"]),
                    duration=video["duration_seconds"],
                    page=video["page_danmaku_count"],
                    strategy=md_text(STRATEGY_NAMES.get(row["strategy"], row["strategy"])),
                    requests=row["requests"],
                    returned=row["returned_records"],
                    unique=row["unique_danmaku"],
                    new=row["new_vs_pool"],
                    overlap="—" if overlap is None else overlap,
                    elapsed=row["elapsed_seconds"],
                    coverage=format_ratio(row["coverage_proxy"]),
                    stop=md_text(row["stop_reason"]),
                )
            )

    lines.extend(["", "## 分段边际明细", ""])
    for video in results:
        lines.extend(
            [
                f"### {md_text(video['title'] or video['bvid'])}（{video['bvid']}）",
                "",
                f"Agent 模式判断：`{video['mode_decision']['mode']}`；{video['mode_decision']['reason']}",
                "",
            ]
        )
        if not video["segment_metrics"]:
            lines.extend(["本次没有成功分段响应。", ""])
            continue

        lines.extend(
            [
                "| 分段 | 返回 | 响应内唯一 | 相对已有集合新增 | 与弹幕池重复 | 与此前分段重复 | 请求耗时(秒) | 错误 |",
                "|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for metric in video["segment_metrics"]:
            lines.append(
                f"| {metric['index']} | {metric['returned']} | "
                f"{metric['response_unique']} | {metric['new_vs_known']} | "
                f"{metric['overlap_pool']} | {metric['overlap_previous_segments']} | "
                f"{metric['elapsed_seconds'] if metric['elapsed_seconds'] is not None else '—'} | "
                f"{metric.get('error') or ''} |"
            )
        lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return {"json": json_path, "csv": csv_path, "markdown": md_path}


def main() -> int:
    parser = argparse.ArgumentParser(description="B站弹幕采集策略对照基准")
    parser.add_argument("bvids", nargs="*", help="一个或多个 BV 号/链接；默认使用三个测试视频")
    parser.add_argument("--interval", type=float, default=1.5, help="分段请求间隔秒数")
    parser.add_argument(
        "--from-json",
        type=str,
        default=None,
        help="从已有 benchmark JSON 重新生成 CSV/Markdown，不发起网络请求",
    )
    args = parser.parse_args()

    if args.from_json:
        source_path = Path(args.from_json)
        payload = json.loads(source_path.read_text(encoding="utf-8"))
        paths = write_outputs(
            payload["videos"],
            float(payload.get("interval_seconds", args.interval)),
        )
        print("已从本地 JSON 重新生成结果：")
        for key, path in paths.items():
            print(f"  {key}: {path}")
        return 0

    bvids = [extract_bvid(x) for x in args.bvids] if args.bvids else DEFAULT_BVIDS
    config = merge_config(load_config())
    client = BilibiliPublicClient()
    results: list[dict[str, Any]] = []

    for position, bvid in enumerate(bvids):
        print(f"\n开始基准测试：{bvid}")
        try:
            result = benchmark_video(client, bvid, config, args.interval)
        except RateLimitError as exc:
            print(f"触发风控，停止后续实验：{exc}")
            return 2
        except BilibiliApiError as exc:
            print(f"视频 {bvid} 基准失败：{exc}")
            continue

        results.append(result)
        for row in result["strategies"]:
            print(
                f"  {STRATEGY_NAMES[row['strategy']]}: "
                f"请求 {row['requests']}，唯一 {row['unique_danmaku']}，"
                f"耗时 {row['elapsed_seconds']}s，"
                f"覆盖率 {format_ratio(row['coverage_proxy'])}，"
                f"停止={row['stop_reason']}"
            )

        if position < len(bvids) - 1:
            time.sleep(args.interval)

    if not results:
        print("没有成功生成任何视频的基准结果。")
        return 1

    paths = write_outputs(results, args.interval)
    print("\n结果文件：")
    for key, path in paths.items():
        print(f"  {key}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
