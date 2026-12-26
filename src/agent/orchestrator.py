"""本地采集 Agent 编排器。

输入 BV 链接后按“缓存判断 → 弹幕池探测 → 分段补充 → 可选历史补采”执行，
并把关键规则选择写入 agent_decisions 表。
"""
from __future__ import annotations

import math
import time
from datetime import datetime
from typing import Any, Callable

from src.analysis.visualization import generate_for_bvid
from src.agent.decision import (
    decide_cache,
    decide_collection_mode,
    decide_history_supplement,
    decide_segment_continuation,
    merge_config,
)
from src.collector.bilibili_client import (
    BilibiliApiError,
    BilibiliPublicClient,
    LoginRequiredError,
    RateLimitError,
)
from src.collector.bv_parser import extract_bvid
from src.collector.fetch_segments import SEGMENT_SECONDS
from src.storage.repository import (
    connect,
    count_danmaku,
    count_danmaku_by_source,
    ensure_db,
    insert_agent_decision,
    insert_danmaku,
    log_crawl_event,
    upsert_segment,
    upsert_video,
)
from src.utils.config import load_config
from src.utils.secrets import has_sessdata

ProgressFn = Callable[[str], None]


def _emit(progress: ProgressFn | None, message: str) -> None:
    if progress:
        progress(message)


def _record_decision(
    conn,
    bvid: str,
    decision_type: str,
    result: dict[str, Any],
    candidates: list[Any] | None = None,
) -> None:
    insert_agent_decision(
        conn=conn,
        bvid=bvid,
        decision_type=decision_type,
        input_state=result.get("input_state", {}),
        candidates=candidates or result.get("candidates", []),
        chosen_action=result.get("action") or result.get("mode", "unknown"),
        reason=result.get("reason", ""),
    )


def _fetch_segment_with_retry(
    client: BilibiliPublicClient,
    cid: int,
    index: int,
    aid: int | None,
    bvid: str,
    max_retries: int = 3,
) -> list:
    last_error = ""
    for attempt in range(1, max_retries + 1):
        try:
            return client.get_segment_danmaku(
                cid=cid, segment_index=index, aid=aid, bvid=bvid
            )
        except RateLimitError:
            raise
        except BilibiliApiError as exc:
            last_error = str(exc)
            if attempt < max_retries:
                time.sleep(min(2 ** (attempt - 1), 8))
    raise BilibiliApiError(last_error or "分段请求失败")


def _maybe_generate_visualizations(
    conn,
    bvid: str,
    cfg: dict[str, Any],
    progress: ProgressFn | None,
    visualize_override: bool | None,
) -> dict[str, Any]:
    """采集结束后的可选展示步骤；任何绘图异常都不影响采集结果。"""
    viz_cfg = cfg.get("visualization", {})
    enabled = bool(viz_cfg.get("enabled", True))
    if visualize_override is not None:
        enabled = visualize_override

    total = count_danmaku(conn, bvid)
    min_danmaku = int(viz_cfg.get("min_danmaku", 50))
    candidates = ["wordcloud", "time_histogram"]

    forced = visualize_override is True

    if not enabled:
        result = {
            "status": "disabled",
            "reason": "用户或配置关闭了采集后可视化。",
            "input_state": {"danmaku_count": total, "enabled": False},
        }
    elif total <= 0:
        result = {
            "status": "skipped",
            "reason": "当前视频没有弹幕，跳过可视化。",
            "input_state": {"danmaku_count": 0},
        }
    elif not forced and total < min_danmaku:
        result = {
            "status": "skipped",
            "reason": f"弹幕数 {total} 少于自动可视化阈值 {min_danmaku}，跳过图表生成。",
            "input_state": {
                "danmaku_count": total,
                "min_danmaku": min_danmaku,
                "forced": False,
            },
        }
    else:
        try:
            generated = generate_for_bvid(
                bvid,
                output_dir=viz_cfg.get("output_dir", "reports/figures"),
                max_words=int(viz_cfg.get("max_words", 120)),
                enable_wordcloud=bool(viz_cfg.get("wordcloud", True)),
                enable_histogram=bool(viz_cfg.get("time_histogram", True)),
                conn=conn,
            )
            status = generated.get("status", "skipped")
            reason = generated.get("reason") or (
                "词云和时间分布直方图已生成。"
                if status == "generated"
                else "仅生成部分图表或未生成图表。"
            )
            result = {
                "status": status,
                "reason": reason,
                "wordcloud_path": generated.get("wordcloud_path"),
                "histogram_path": generated.get("histogram_path"),
                "word_count": generated.get("word_count"),
                "histogram": generated.get("histogram"),
                "input_state": {
                    "danmaku_count": total,
                    "min_danmaku": min_danmaku,
                    "forced": forced,
                    "max_words": viz_cfg.get("max_words", 120),
                    "wordcloud_enabled": viz_cfg.get("wordcloud", True),
                    "time_histogram_enabled": viz_cfg.get("time_histogram", True),
                    "wordcloud_path": generated.get("wordcloud_path"),
                    "histogram_path": generated.get("histogram_path"),
                    "histogram": generated.get("histogram"),
                },
            }
        except Exception as exc:  # 可视化是附加步骤，不能让已完成采集失败。
            result = {
                "status": "failed",
                "reason": f"可视化生成失败，但弹幕已正常入库：{exc}",
                "input_state": {"danmaku_count": total, "error": str(exc)},
            }

    decision_result = {
        "action": f"visualization_{result['status']}",
        "reason": result["reason"],
        "input_state": result.get("input_state", {}),
        "candidates": candidates,
    }
    _record_decision(conn, bvid, "visualization", decision_result, candidates)
    log_crawl_event(
        conn,
        bvid,
        "agent_visualization",
        {
            "status": result["status"],
            "reason": result["reason"],
            "wordcloud_path": result.get("wordcloud_path"),
            "histogram_path": result.get("histogram_path"),
        },
    )
    _emit(progress, f"可视化：{result['reason']}")
    return result


def run_collection_agent(
    user_input: str,
    allow_history: bool = False,
    force_refresh: bool = False,
    visualize: bool | None = None,
    config: dict[str, Any] | None = None,
    progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """执行一次本地 Agent 采集流程。"""
    ensure_db()
    cfg = merge_config(config or load_config())
    bvid = extract_bvid(user_input)
    client = BilibiliPublicClient()
    conn = connect()

    summary: dict[str, Any] = {
        "bvid": bvid,
        "title": None,
        "cache_action": None,
        "mode": None,
        "segment_count": 0,
        "segment_returned": 0,
        "segment_inserted": 0,
        "history_action": None,
        "history_inserted": 0,
        "total": 0,
        "sources": {},
        "stop_reason": None,
        "visualization": None,
    }

    try:
        log_crawl_event(conn, bvid, "agent_run_start", {"allow_history": allow_history})

        existing_count = count_danmaku(conn, bvid)
        cached_video = None
        row = conn.execute(
            "SELECT * FROM videos WHERE bvid = ?", (bvid,)
        ).fetchone()
        if row:
            cached_video = dict(row)

        cache_decision = decide_cache(
            cached_video, existing_count, cfg, force_refresh=force_refresh
        )
        _record_decision(conn, bvid, "cache", cache_decision)
        summary["cache_action"] = cache_decision["action"]
        _emit(progress, f"缓存决策：{cache_decision['reason']}")

        if cache_decision["action"] == "use_cache":
            summary["total"] = existing_count
            summary["sources"] = count_danmaku_by_source(conn, bvid)
            summary["title"] = cached_video.get("title") if cached_video else None
            summary["stop_reason"] = "cache_hit"
            log_crawl_event(conn, bvid, "agent_cache_hit", {"count": existing_count})
            summary["visualization"] = _maybe_generate_visualizations(
                conn, bvid, cfg, progress, visualize
            )
            return summary

        # 元数据：缓存不存在或强制刷新时请求接口。
        if not cached_video or force_refresh:
            meta = client.get_video_info(bvid)
            upsert_video(conn, meta)
            log_crawl_event(conn, bvid, "video_info_success", {"cid": meta.get("cid")})
        else:
            meta = cached_video

        summary["title"] = meta.get("title")
        cid = int(meta["cid"])
        aid = meta.get("aid")
        duration = int(meta.get("duration") or 0)

        # 第一步始终用弹幕池做低成本探测，再决定是否请求分段。
        pool_items = client.get_pool_danmaku(cid, bvid)
        pool_inserted = insert_danmaku(
            conn, bvid, [x.to_dict() for x in pool_items], source="pool"
        )
        log_crawl_event(
            conn,
            bvid,
            "agent_pool_probe",
            {"returned": len(pool_items), "inserted": pool_inserted},
        )
        _emit(progress, f"弹幕池探测：返回 {len(pool_items)} 条，新增 {pool_inserted} 条")

        mode_decision = decide_collection_mode(
            duration_seconds=duration,
            page_danmaku_count=meta.get("danmaku_count"),
            pool_returned=len(pool_items),
            config=cfg,
        )
        _record_decision(conn, bvid, "collection_mode", mode_decision)
        summary["mode"] = mode_decision["mode"]
        _emit(progress, f"采集模式：{mode_decision['mode']}；{mode_decision['reason']}")

        if mode_decision.get("fetch_segments"):
            total_segments = max(1, math.ceil(duration / SEGMENT_SECONDS))
            consecutive_low = 0
            interval = 1.2

            for index in range(1, total_segments + 1):
                try:
                    items = _fetch_segment_with_retry(
                        client, cid, index, aid, bvid
                    )
                    inserted = insert_danmaku(
                        conn, bvid, [x.to_dict() for x in items], source="segment"
                    )
                    upsert_segment(conn, bvid, index, "success", len(items))
                    log_crawl_event(
                        conn,
                        bvid,
                        "agent_segment_success",
                        {
                            "segment_index": index,
                            "returned": len(items),
                            "inserted": inserted,
                        },
                    )

                    summary["segment_count"] += 1
                    summary["segment_returned"] += len(items)
                    summary["segment_inserted"] += inserted
                    _emit(
                        progress,
                        f"分段 {index}/{total_segments}：返回 {len(items)}，新增 {inserted}",
                    )

                    if inserted < int(cfg["stop"]["min_new_danmaku_per_segment"]):
                        consecutive_low += 1
                    else:
                        consecutive_low = 0

                    continuation = decide_segment_continuation(
                        index,
                        total_segments,
                        inserted,
                        consecutive_low,
                        cfg,
                    )
                    _record_decision(
                        conn, bvid, "segment_scheduling", continuation
                    )

                    if continuation["action"] != "continue":
                        summary["stop_reason"] = continuation["action"]
                        _emit(progress, f"分段停止：{continuation['reason']}")
                        break

                    if index < total_segments:
                        time.sleep(interval)

                except RateLimitError as exc:
                    upsert_segment(conn, bvid, index, "rate_limited", 0)
                    log_crawl_event(
                        conn, bvid, "agent_rate_limited", {"error": str(exc)}
                    )
                    summary["stop_reason"] = "rate_limited"
                    _emit(progress, f"触发限流，停止后续分段：{exc}")
                    break
                except BilibiliApiError as exc:
                    upsert_segment(conn, bvid, index, "failed", 0)
                    log_crawl_event(
                        conn,
                        bvid,
                        "agent_segment_failed",
                        {"segment_index": index, "error": str(exc)},
                    )
                    summary["stop_reason"] = "segment_failed"
                    _emit(progress, f"分段 {index} 失败：{exc}")
                    break

        total = count_danmaku(conn, bvid)
        history_decision = decide_history_supplement(
            allow_history=allow_history,
            has_sessdata=has_sessdata(),
            database_count=total,
            page_count=meta.get("danmaku_count"),
            config=cfg,
        )
        _record_decision(conn, bvid, "history_supplement", history_decision)
        summary["history_action"] = history_decision["action"]
        _emit(progress, f"历史补采决策：{history_decision['reason']}")

        if history_decision.get("should_fetch"):
            summary["history_inserted"] = _run_history_supplement(
                client=client,
                conn=conn,
                bvid=bvid,
                meta=meta,
                cfg=cfg,
                progress=progress,
            )

        summary["total"] = count_danmaku(conn, bvid)
        summary["sources"] = count_danmaku_by_source(conn, bvid)
        summary["visualization"] = _maybe_generate_visualizations(
            conn, bvid, cfg, progress, visualize
        )
        log_crawl_event(
            conn,
            bvid,
            "agent_run_finish",
            {
                "mode": summary["mode"],
                "total": summary["total"],
                "segment_inserted": summary["segment_inserted"],
                "history_inserted": summary["history_inserted"],
                "stop_reason": summary["stop_reason"],
                "visualization_status": (summary["visualization"] or {}).get("status"),
            },
        )
        return summary
    finally:
        conn.close()


def _run_history_supplement(
    client: BilibiliPublicClient,
    conn,
    bvid: str,
    meta: dict[str, Any],
    cfg: dict[str, Any],
    progress: ProgressFn | None,
) -> int:
    """只按发布月份做低频历史补采，并在连续无新增时停止。"""
    pubdate = meta.get("pubdate")
    if not pubdate:
        _emit(progress, "缺少发布时间，跳过历史日期补采。")
        return 0

    month = datetime.fromtimestamp(int(pubdate)).strftime("%Y-%m")
    max_dates = int(cfg["history"].get("max_dates", 5))
    zero_limit = int(cfg["history"].get("consecutive_zero_dates_before_stop", 2))

    try:
        dates = client.get_history_dates(int(meta["cid"]), month, bvid)[:max_dates]
    except (LoginRequiredError, RateLimitError, BilibiliApiError) as exc:
        log_crawl_event(conn, bvid, "agent_history_failed", {"error": str(exc)})
        _emit(progress, f"历史日期接口不可用：{exc}")
        return 0

    inserted_total = 0
    consecutive_zero = 0

    for index, date in enumerate(dates, start=1):
        try:
            items = client.get_history_segment(int(meta["cid"]), date, meta.get("aid"), bvid)
            inserted = insert_danmaku(
                conn, bvid, [x.to_dict() for x in items], source="history"
            )
            log_crawl_event(
                conn,
                bvid,
                "agent_history_date",
                {"date": date, "returned": len(items), "inserted": inserted},
            )
            inserted_total += inserted
            _emit(progress, f"历史日期 {date}：返回 {len(items)}，新增 {inserted}")

            if inserted == 0:
                consecutive_zero += 1
            else:
                consecutive_zero = 0

            if consecutive_zero >= zero_limit:
                _emit(progress, "连续历史日期无新增，停止历史补采。")
                break

            if index < len(dates):
                time.sleep(1.5)
        except (LoginRequiredError, RateLimitError, BilibiliApiError) as exc:
            log_crawl_event(conn, bvid, "agent_history_failed", {"error": str(exc)})
            _emit(progress, f"历史补采中止：{exc}")
            break

    return inserted_total
