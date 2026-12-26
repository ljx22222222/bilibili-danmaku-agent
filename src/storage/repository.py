"""采集数据的 SQLite 读写封装。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from src.storage.init_db import DB_PATH, init_db


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db(db_path: Path | str = DB_PATH) -> None:
    if not Path(db_path).exists():
        init_db(Path(db_path))
    else:
        # 兼容开发过程中新增字段。
        init_db(Path(db_path))


def upsert_video(conn: sqlite3.Connection, meta: dict[str, Any]) -> None:
    """插入或更新视频元数据。首次采集时间保持不变。"""
    bvid = meta["bvid"]
    existed = conn.execute(
        "SELECT bvid FROM videos WHERE bvid = ?", (bvid,)
    ).fetchone()
    ts = now_str()

    if existed:
        conn.execute(
            """
            UPDATE videos SET
                aid = ?, cid = ?, title = ?, up_name = ?, duration = ?,
                tname = ?, pubdate = ?, danmaku_count = ?, last_checked_at = ?
            WHERE bvid = ?
            """,
            (
                meta.get("aid"),
                meta.get("cid"),
                meta.get("title"),
                meta.get("up_name"),
                meta.get("duration"),
                meta.get("tname"),
                meta.get("pubdate"),
                meta.get("danmaku_count"),
                ts,
                bvid,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO videos (
                bvid, aid, cid, title, up_name, duration, tname, pubdate,
                danmaku_count, first_fetched_at, last_checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bvid,
                meta.get("aid"),
                meta.get("cid"),
                meta.get("title"),
                meta.get("up_name"),
                meta.get("duration"),
                meta.get("tname"),
                meta.get("pubdate"),
                meta.get("danmaku_count"),
                ts,
                ts,
            ),
        )
    conn.commit()


def _stable_dmid(bvid: str, item: dict[str, Any]) -> str:
    """接口缺少 dmid 时，用视频时间、发送时间和正文生成稳定伪 ID。"""
    raw = "|".join(
        [
            bvid,
            str(item.get("video_time")),
            str(item.get("send_time")),
            item.get("content") or "",
        ]
    )
    return "generated_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def insert_danmaku(
    conn: sqlite3.Connection,
    bvid: str,
    records: Iterable[dict[str, Any]],
    source: str = "pool",
) -> int:
    """批量写入弹幕，依赖 UNIQUE(bvid, dmid) 去重，返回实际新增条数。"""
    ts = now_str()
    inserted = 0

    for item in records:
        content = (item.get("content") or "").strip()
        if not content:
            continue

        dmid = str(item.get("dmid") or "").strip() or _stable_dmid(bvid, item)
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO raw_danmaku (
                bvid, dmid, content, send_time, video_time, source, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bvid,
                dmid,
                content,
                item.get("send_time"),
                item.get("video_time"),
                item.get("source", source),
                ts,
            ),
        )
        inserted += cursor.rowcount

    conn.commit()
    return inserted


def upsert_segment(
    conn: sqlite3.Connection,
    bvid: str,
    segment_index: int,
    status: str,
    danmaku_count: int,
) -> None:
    conn.execute(
        """
        INSERT INTO segments (bvid, segment_index, status, danmaku_count, fetched_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(bvid, segment_index) DO UPDATE SET
            status = excluded.status,
            danmaku_count = excluded.danmaku_count,
            fetched_at = excluded.fetched_at
        """,
        (bvid, segment_index, status, danmaku_count, now_str()),
    )
    conn.commit()


def log_crawl_event(
    conn: sqlite3.Connection,
    bvid: str | None,
    event: str,
    detail: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO crawl_logs (bvid, event, detail, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (bvid, event, json.dumps(detail or {}, ensure_ascii=False), now_str()),
    )
    conn.commit()


def count_danmaku(conn: sqlite3.Connection, bvid: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM raw_danmaku WHERE bvid = ?", (bvid,)
    ).fetchone()
    return int(row["n"])


def count_danmaku_by_source(conn: sqlite3.Connection, bvid: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT source, COUNT(*) AS n FROM raw_danmaku WHERE bvid = ? GROUP BY source",
        (bvid,),
    ).fetchall()
    return {str(row["source"]): int(row["n"]) for row in rows}


def get_danmaku_text_and_time(
    conn: sqlite3.Connection, bvid: str
) -> list[tuple[str, float | None]]:
    """读取可视化所需的弹幕正文和视频内时间，按播放时间排序。"""
    rows = conn.execute(
        """
        SELECT content, video_time
        FROM raw_danmaku
        WHERE bvid = ?
          AND content IS NOT NULL
          AND TRIM(content) <> ''
        ORDER BY CASE WHEN video_time IS NULL THEN 1 ELSE 0 END,
                 video_time,
                 id
        """,
        (bvid,),
    ).fetchall()
    return [(str(row["content"]), row["video_time"]) for row in rows]


def get_video(conn: sqlite3.Connection, bvid: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT bvid, aid, cid, title, duration, tname, pubdate,
               danmaku_count, first_fetched_at, last_checked_at
        FROM videos WHERE bvid = ?
        """,
        (bvid,),
    ).fetchone()
    return dict(row) if row else None


def insert_agent_decision(
    conn: sqlite3.Connection,
    bvid: str,
    decision_type: str,
    input_state: dict[str, Any],
    candidates: list[Any],
    chosen_action: str,
    reason: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO agent_decisions (
            bvid, decision_type, input_state, candidates,
            chosen_action, reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bvid,
            decision_type,
            json.dumps(input_state, ensure_ascii=False),
            json.dumps(candidates, ensure_ascii=False),
            chosen_action,
            reason,
            now_str(),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)
