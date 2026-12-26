"""初始化 SQLite 数据库。

运行方式：
    python -m src.storage.init_db
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data" / "raw"
DB_PATH = DATA_DIR / "danmaku_system.db"

SCHEMA = """
-- 视频元数据
CREATE TABLE IF NOT EXISTS videos (
    bvid TEXT PRIMARY KEY,
    aid INTEGER,
    cid INTEGER,
    title TEXT,
    up_name TEXT,
    duration INTEGER,
    tname TEXT,
    pubdate INTEGER,
    danmaku_count INTEGER,
    first_fetched_at DATETIME,
    last_checked_at DATETIME
);

-- 原始弹幕
CREATE TABLE IF NOT EXISTS raw_danmaku (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT NOT NULL,
    dmid TEXT,
    content TEXT,
    send_time INTEGER,
    video_time REAL,
    source TEXT,
    fetched_at DATETIME,
    UNIQUE(bvid, dmid)
);

-- 分段采集记录
CREATE TABLE IF NOT EXISTS segments (
    bvid TEXT NOT NULL,
    segment_index INTEGER NOT NULL,
    status TEXT,
    danmaku_count INTEGER,
    fetched_at DATETIME,
    PRIMARY KEY (bvid, segment_index)
);

-- Agent 决策日志
CREATE TABLE IF NOT EXISTS agent_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT,
    decision_type TEXT,
    input_state JSON,
    candidates JSON,
    chosen_action TEXT,
    reason TEXT,
    created_at DATETIME
);

-- 分析结果
CREATE TABLE IF NOT EXISTS analysis_results (
    bvid TEXT NOT NULL,
    model_version TEXT NOT NULL,
    window_size INTEGER,
    curve_json JSON,
    events_json JSON,
    created_at DATETIME,
    PRIMARY KEY (bvid, model_version)
);

-- 采集日志
CREATE TABLE IF NOT EXISTS crawl_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT,
    event TEXT,
    detail JSON,
    created_at DATETIME
);

-- 异常弹幕
CREATE TABLE IF NOT EXISTS danmaku_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT,
    dmid TEXT,
    issue_type TEXT,
    detail JSON,
    resolved INTEGER DEFAULT 0
);

-- 标注数据
CREATE TABLE IF NOT EXISTS danmaku_labels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT,
    dmid TEXT,
    content TEXT,
    sentiment TEXT,
    irony_label TEXT,
    source TEXT,
    annotator TEXT,
    note TEXT,
    created_at DATETIME
);

CREATE INDEX IF NOT EXISTS idx_danmaku_bvid ON raw_danmaku(bvid);
CREATE INDEX IF NOT EXISTS idx_danmaku_bvid_time ON raw_danmaku(bvid, video_time);
CREATE INDEX IF NOT EXISTS idx_labels_sentiment ON danmaku_labels(sentiment);
"""


def init_db(db_path: Path = DB_PATH) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        existing_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(videos)").fetchall()
        }
        if "aid" not in existing_columns:
            conn.execute("ALTER TABLE videos ADD COLUMN aid INTEGER")
        if "cid" not in existing_columns:
            conn.execute("ALTER TABLE videos ADD COLUMN cid INTEGER")
        conn.commit()
    finally:
        conn.close()
    print(f"数据库已初始化: {db_path}")


if __name__ == "__main__":
    init_db()
