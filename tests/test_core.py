"""采集项目核心离线测试：不访问 B 站接口、不使用 Cookie。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.agent.decision import (
    decide_cache,
    decide_collection_mode,
    decide_history_supplement,
    decide_segment_continuation,
    merge_config,
)
from src.analysis.text_stats import count_words
from src.analysis.visualization import choose_bin_seconds, format_clock
from src.collector.bv_parser import extract_bvid
from src.storage.repository import (
    connect,
    count_danmaku,
    count_danmaku_by_source,
    ensure_db,
    insert_danmaku,
    upsert_video,
)


class BvParserTest(unittest.TestCase):
    def test_extract_bvid_from_share_url(self):
        url = (
            "https://www.bilibili.com/video/BV1df4y1g7Tp/"
            "?spm_id_from=333.337.search-card.all.click"
        )
        self.assertEqual(extract_bvid(url), "BV1df4y1g7Tp")

    def test_extract_bvid_from_plain_text(self):
        self.assertEqual(extract_bvid("帮我采集 BV1n21Ez9EQs 这个视频"), "BV1n21Ez9EQs")

    def test_invalid_input(self):
        with self.assertRaises(ValueError):
            extract_bvid("没有视频编号的文本")


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.cfg = merge_config(None)

    def test_empty_video_stops_segment_fetch(self):
        decision = decide_collection_mode(
            duration_seconds=59,
            page_danmaku_count=0,
            pool_returned=0,
            config=self.cfg,
        )
        self.assertEqual(decision["mode"], "no_danmaku")
        self.assertFalse(decision["fetch_segments"])

    def test_long_video_uses_segment_supplement(self):
        decision = decide_collection_mode(
            duration_seconds=2453,
            page_danmaku_count=13402,
            pool_returned=7200,
            config=self.cfg,
        )
        self.assertEqual(decision["mode"], "segment_supplement")
        self.assertTrue(decision["fetch_segments"])

    def test_low_gain_segment_stops_after_min_covered(self):
        decision = decide_segment_continuation(
            segment_index=3,
            total_segments=7,
            inserted_count=1,
            consecutive_low_gain=2,
            config=self.cfg,
        )
        self.assertEqual(decision["action"], "stop_low_marginal_gain")

    def test_fresh_cache_hit(self):
        decision = decide_cache(
            video={"last_checked_at": "2099-01-01 00:00:00"},
            danmaku_count=100,
            config=self.cfg,
        )
        self.assertEqual(decision["action"], "use_cache")

    def test_history_requires_explicit_permission_and_cookie(self):
        decision = decide_history_supplement(
            allow_history=False,
            has_sessdata=True,
            database_count=100,
            page_count=1000,
            config=self.cfg,
        )
        self.assertFalse(decision["should_fetch"])
        self.assertEqual(decision["action"], "history_disabled_by_user")


class RepositoryTest(unittest.TestCase):
    def test_dedup_and_first_source_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            ensure_db(db_path)
            conn = connect(db_path)
            try:
                upsert_video(
                    conn,
                    {
                        "bvid": "BVtest000001",
                        "aid": 1,
                        "cid": 2,
                        "title": "测试视频",
                        "duration": 60,
                        "danmaku_count": 2,
                    },
                )
                records = [
                    {
                        "dmid": "d1",
                        "content": "前方高能",
                        "video_time": 1.0,
                        "send_time": 1700000000,
                    },
                    {
                        "dmid": "d2",
                        "content": "哈哈哈哈",
                        "video_time": 2.0,
                        "send_time": 1700000001,
                    },
                ]
                first_inserted = insert_danmaku(conn, "BVtest000001", records, "pool")
                second_inserted = insert_danmaku(
                    conn,
                    "BVtest000001",
                    [
                        {**records[0], "content": "重复弹幕不应覆盖首次来源"},
                        {
                            "dmid": "d3",
                            "content": "分段新增",
                            "video_time": 3.0,
                            "send_time": 1700000002,
                        },
                    ],
                    "segment",
                )

                self.assertEqual(first_inserted, 2)
                self.assertEqual(second_inserted, 1)
                self.assertEqual(count_danmaku(conn, "BVtest000001"), 3)
                self.assertEqual(
                    count_danmaku_by_source(conn, "BVtest000001"),
                    {"pool": 2, "segment": 1},
                )
                row = conn.execute(
                    "SELECT content, source FROM raw_danmaku WHERE dmid='d1'"
                ).fetchone()
                self.assertEqual(row["content"], "前方高能")
                self.assertEqual(row["source"], "pool")
            finally:
                conn.close()


class TextAndChartTest(unittest.TestCase):
    def test_word_count_keeps_danmaku_reactions(self):
        frequencies = count_words(["哈哈哈哈 前方高能", "前方高能 名场面"])
        self.assertGreaterEqual(frequencies["前方高能"], 2)
        self.assertIn("哈哈哈哈", frequencies)

    def test_clock_and_bin_selection(self):
        self.assertEqual(format_clock(65), "01:05")
        self.assertEqual(choose_bin_seconds(352), 5)
        self.assertEqual(choose_bin_seconds(2453), 60)


if __name__ == "__main__":
    unittest.main()
