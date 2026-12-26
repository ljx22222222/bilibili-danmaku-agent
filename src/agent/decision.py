"""采集 Agent 的确定性规则决策。

当前版本不使用自由 LLM 决策：所有动作均由配置阈值和可解释规则产生，
便于把 input_state、candidates、chosen_action、reason 写入决策日志。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": {
        "short_video_minutes": 10,
        "long_video_minutes": 30,
        "pool_danmaku_enough": 800,
        "min_danmaku_per_minute": 10,
    },
    "stop": {
        "consecutive_low_gain_segments": 2,
        "min_new_danmaku_per_segment": 5,
        "min_covered_segments_before_stop": 2,
    },
    "cache": {"ttl_hours": 6},
    "history": {
        "target_coverage_ratio": 0.8,
        "max_dates": 5,
        "consecutive_zero_dates_before_stop": 2,
    },
    "visualization": {
        "enabled": True,
        "min_danmaku": 50,
        "max_words": 120,
        "wordcloud": True,
        "time_histogram": True,
        "output_dir": "reports/figures",
    },
}


def merge_config(config: dict[str, Any] | None) -> dict[str, Any]:
    merged = {key: dict(value) for key, value in DEFAULT_CONFIG.items()}
    if not config:
        return merged

    collection = config.get("collection", {})
    for section in ("mode", "stop", "cache", "history", "visualization"):
        if isinstance(collection.get(section), dict):
            merged[section].update(collection[section])

    # 兼容直接传入 Agent 专用配置。
    for section in DEFAULT_CONFIG:
        if isinstance(config.get(section), dict):
            merged[section].update(config[section])
    return merged


def decide_cache(
    video: dict[str, Any] | None,
    danmaku_count: int,
    config: dict[str, Any],
    force_refresh: bool = False,
) -> dict[str, Any]:
    """判断是否直接使用本地缓存。"""
    if force_refresh:
        return {
            "action": "refresh",
            "reason": "用户指定强制刷新，跳过缓存复用。",
            "input_state": {"force_refresh": True, "danmaku_count": danmaku_count},
        }

    if not video or danmaku_count <= 0:
        return {
            "action": "cache_miss",
            "reason": "本地没有该视频弹幕缓存，需要发起采集。",
            "input_state": {"has_video": bool(video), "danmaku_count": danmaku_count},
        }

    ttl_hours = float(config["cache"].get("ttl_hours", 6))
    last_checked = video.get("last_checked_at")
    fresh = False
    age_hours: float | None = None

    if last_checked:
        try:
            checked_at = datetime.strptime(last_checked, "%Y-%m-%d %H:%M:%S")
            age_hours = (datetime.now() - checked_at).total_seconds() / 3600
            fresh = age_hours <= ttl_hours
        except ValueError:
            fresh = False

    if fresh:
        return {
            "action": "use_cache",
            "reason": f"缓存在 {ttl_hours:.1f} 小时有效期内，直接复用本地数据。",
            "input_state": {
                "danmaku_count": danmaku_count,
                "age_hours": round(age_hours, 2) if age_hours is not None else None,
                "ttl_hours": ttl_hours,
            },
        }

    return {
        "action": "incremental_refresh",
        "reason": "缓存已超过有效期，先请求弹幕池做轻量增量更新。",
        "input_state": {
            "danmaku_count": danmaku_count,
            "age_hours": round(age_hours, 2) if age_hours is not None else None,
            "ttl_hours": ttl_hours,
        },
    }


def decide_collection_mode(
    duration_seconds: int | None,
    page_danmaku_count: int | None,
    pool_returned: int,
    config: dict[str, Any],
) -> dict[str, Any]:
    """根据视频时长、页面弹幕密度和弹幕池返回量决定是否补分段。"""
    mode_cfg = config["mode"]
    duration_seconds = int(duration_seconds or 0)
    duration_minutes = duration_seconds / 60 if duration_seconds else 0
    page_count = int(page_danmaku_count or 0)
    density = page_count / duration_minutes if duration_minutes > 0 else 0.0

    input_state = {
        "duration_seconds": duration_seconds,
        "duration_minutes": round(duration_minutes, 2),
        "page_danmaku_count": page_count,
        "pool_returned": pool_returned,
        "danmaku_per_minute": round(density, 2),
        "thresholds": mode_cfg,
    }

    if page_count == 0 and pool_returned == 0:
        return {
            "mode": "no_danmaku",
            "fetch_segments": False,
            "reason": "视频信息与弹幕池均显示无弹幕，跳过分段请求。",
            "input_state": input_state,
            "candidates": ["pool_only", "segment_supplement", "stop_empty"],
        }

    short_limit = float(mode_cfg["short_video_minutes"])
    long_limit = float(mode_cfg["long_video_minutes"])
    enough_pool = int(mode_cfg["pool_danmaku_enough"])
    min_density = float(mode_cfg["min_danmaku_per_minute"])

    if duration_minutes <= short_limit and pool_returned >= enough_pool:
        return {
            "mode": "pool_only",
            "fetch_segments": False,
            "reason": "短视频且弹幕池返回量达到阈值，暂不请求全部分段。",
            "input_state": input_state,
            "candidates": ["pool_only", "segment_supplement"],
        }

    if duration_minutes >= long_limit or density < min_density:
        return {
            "mode": "segment_supplement",
            "fetch_segments": True,
            "reason": "视频较长或页面弹幕密度偏低，使用分段接口补充时间轴数据。",
            "input_state": input_state,
            "candidates": ["pool_only", "segment_supplement", "history_supplement"],
        }

    if pool_returned < enough_pool:
        return {
            "mode": "hybrid_supplement",
            "fetch_segments": True,
            "reason": "中等时长视频的弹幕池返回量低于充足阈值，使用分段接口补充。",
            "input_state": input_state,
            "candidates": ["pool_only", "segment_supplement"],
        }

    return {
        "mode": "pool_only",
        "fetch_segments": False,
        "reason": "弹幕池样本量足够，当前规则下不继续请求分段。",
        "input_state": input_state,
        "candidates": ["pool_only", "segment_supplement"],
    }


def decide_segment_continuation(
    segment_index: int,
    total_segments: int,
    inserted_count: int,
    consecutive_low_gain: int,
    config: dict[str, Any],
) -> dict[str, Any]:
    """决定分段采集是继续还是因边际新增过低而提前停止。"""
    stop_cfg = config["stop"]
    min_new = int(stop_cfg["min_new_danmaku_per_segment"])
    low_limit = int(stop_cfg["consecutive_low_gain_segments"])
    min_covered = int(stop_cfg["min_covered_segments_before_stop"])

    input_state = {
        "segment_index": segment_index,
        "total_segments": total_segments,
        "inserted_count": inserted_count,
        "consecutive_low_gain": consecutive_low_gain,
        "thresholds": stop_cfg,
    }

    if segment_index >= total_segments:
        return {
            "action": "stop_completed",
            "reason": "已到达最后一个计划分段。",
            "input_state": input_state,
        }

    if (
        segment_index >= min_covered
        and consecutive_low_gain >= low_limit
        and inserted_count < min_new
    ):
        return {
            "action": "stop_low_marginal_gain",
            "reason": "连续分段新增弹幕低于阈值，继续请求的边际收益较低。",
            "input_state": input_state,
        }

    return {
        "action": "continue",
        "reason": "仍有未采集分段，且未满足低增益停止条件。",
        "input_state": input_state,
    }


def decide_history_supplement(
    allow_history: bool,
    has_sessdata: bool,
    database_count: int,
    page_count: int | None,
    config: dict[str, Any],
) -> dict[str, Any]:
    """决定是否启用本机登录态历史日期补采。"""
    target = float(config["history"].get("target_coverage_ratio", 0.8))
    page_count = int(page_count or 0)
    coverage = database_count / page_count if page_count > 0 else None

    input_state = {
        "allow_history": allow_history,
        "has_sessdata": has_sessdata,
        "database_count": database_count,
        "page_count": page_count,
        "coverage_ratio": round(coverage, 4) if coverage is not None else None,
        "target_coverage_ratio": target,
    }

    if not allow_history:
        return {
            "action": "history_disabled_by_user",
            "should_fetch": False,
            "reason": "未显式允许使用本机登录态，跳过历史日期补采。",
            "input_state": input_state,
            "candidates": ["skip", "enable_local_history"],
        }

    if not has_sessdata:
        return {
            "action": "history_login_missing",
            "should_fetch": False,
            "reason": "已允许历史补采，但本地 .env 未配置有效的 BILIBILI_SESSDATA。",
            "input_state": input_state,
            "candidates": ["configure_env", "skip"],
        }

    if coverage is not None and coverage >= target:
        return {
            "action": "history_skip_high_coverage",
            "should_fetch": False,
            "reason": "当前覆盖率已达到目标阈值，不额外请求历史日期。",
            "input_state": input_state,
            "candidates": ["fetch_history", "skip"],
        }

    return {
        "action": "history_candidate",
        "should_fetch": True,
        "reason": "覆盖率低于目标阈值，可按发布月份低频尝试历史日期补采。",
        "input_state": input_state,
        "candidates": ["fetch_history", "skip"],
    }
