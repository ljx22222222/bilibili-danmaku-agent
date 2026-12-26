"""将 SQLite 中的弹幕、视频汇总和采集日志导出为 Excel。

用法：
    python -m src.storage.export_data
    python -m src.storage.export_data --bvid BV1n21Ez9EQs
    python -m src.storage.export_data --output data/exports/danmaku.xlsx

注意：source 是弹幕首次入库时的采集通道；同一 dmid 被后续接口重复返回时，
不会在 raw_danmaku 中生成第二条来源记录。
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src.storage.init_db import DB_PATH, ROOT_DIR
from src.storage.repository import connect

EXPORT_DIR = ROOT_DIR / "data" / "exports"

HEADER_FILL = PatternFill("solid", fgColor="D9EAF7")
HEADER_FONT = Font(bold=True, color="1F4E78")
WRAP_ALIGNMENT = Alignment(vertical="top", wrap_text=True)
TOP_ALIGNMENT = Alignment(vertical="top")

COLUMN_WIDTHS = {
    "BV号": 16,
    "视频标题": 34,
    "UP主": 16,
    "弹幕ID": 22,
    "弹幕内容": 52,
    "视频内秒数": 12,
    "视频时间": 12,
    "发送时间戳": 14,
    "发送时间": 20,
    "首次入库来源": 14,
    "入库时间": 20,
    "弹幕数": 10,
    "空时间数": 10,
    "最早视频时间": 14,
    "最晚视频时间": 14,
    "decision_type": 18,
    "chosen_action": 24,
    "reason": 56,
    "input_state": 50,
    "candidates": 36,
    "event": 24,
    "detail": 70,
    "created_at": 20,
}

WRAP_COLUMNS = {
    "视频标题",
    "弹幕内容",
    "reason",
    "input_state",
    "candidates",
    "detail",
}


def format_clock(seconds: float | None) -> str:
    if seconds is None or pd.isna(seconds):
        return ""
    total = max(0, int(float(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_datetime(value: int | float | str | None) -> str:
    if value is None or pd.isna(value) or value == "":
        return ""
    try:
        number = int(float(value))
        if number > 10_000_000_000:  # 毫秒时间戳
            number //= 1000
        return datetime.fromtimestamp(number).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return str(value)


def read_danmaku(conn, bvid: str | None) -> pd.DataFrame:
    params: list[str] = []
    where = ""
    if bvid:
        where = "WHERE d.bvid = ?"
        params.append(bvid)

    query = f"""
    SELECT
        d.bvid AS "BV号",
        v.title AS "视频标题",
        v.up_name AS "UP主",
        d.dmid AS "弹幕ID",
        d.content AS "弹幕内容",
        d.video_time AS "视频内秒数",
        d.send_time AS "发送时间戳",
        d.source AS "首次入库来源",
        d.fetched_at AS "入库时间"
    FROM raw_danmaku d
    LEFT JOIN videos v ON v.bvid = d.bvid
    {where}
    ORDER BY d.bvid,
             CASE WHEN d.video_time IS NULL THEN 1 ELSE 0 END,
             d.video_time,
             d.id
    """
    df = pd.read_sql_query(query, conn, params=params)
    if df.empty:
        return df

    df["视频时间"] = df["视频内秒数"].map(format_clock)
    df["发送时间"] = df["发送时间戳"].map(format_datetime)

    column_order = [
        "BV号",
        "视频标题",
        "UP主",
        "弹幕ID",
        "弹幕内容",
        "视频内秒数",
        "视频时间",
        "发送时间戳",
        "发送时间",
        "首次入库来源",
        "入库时间",
    ]
    return df[column_order]


def read_video_summary(conn, bvid: str | None) -> pd.DataFrame:
    params: list[str] = []
    where = ""
    if bvid:
        where = "WHERE v.bvid = ?"
        params.append(bvid)

    query = f"""
    SELECT
        v.bvid AS "BV号",
        v.title AS "视频标题",
        v.up_name AS "UP主",
        v.duration AS "视频时长秒",
        v.pubdate AS "发布时间戳",
        v.danmaku_count AS "页面展示弹幕数",
        COUNT(d.id) AS "库内弹幕数",
        SUM(CASE WHEN d.video_time IS NULL THEN 1 ELSE 0 END) AS "缺少视频时间数",
        MIN(d.video_time) AS "最早视频时间秒",
        MAX(d.video_time) AS "最晚视频时间秒",
        v.first_fetched_at AS "首次采集时间",
        v.last_checked_at AS "最近检查时间"
    FROM videos v
    LEFT JOIN raw_danmaku d ON d.bvid = v.bvid
    {where}
    GROUP BY v.bvid
    ORDER BY v.first_fetched_at
    """
    df = pd.read_sql_query(query, conn, params=params)
    if df.empty:
        return df

    df["发布时间"] = df["发布时间戳"].map(format_datetime)
    df["最早视频时间"] = df["最早视频时间秒"].map(format_clock)
    df["最晚视频时间"] = df["最晚视频时间秒"].map(format_clock)
    return df


def read_source_counts(conn, bvid: str | None) -> pd.DataFrame:
    params: list[str] = []
    where = ""
    if bvid:
        where = "WHERE bvid = ?"
        params.append(bvid)

    query = f"""
    SELECT bvid AS "BV号", source AS "首次入库来源", COUNT(*) AS "弹幕数"
    FROM raw_danmaku
    {where}
    GROUP BY bvid, source
    ORDER BY bvid, source
    """
    return pd.read_sql_query(query, conn, params=params)


def read_decisions(conn, bvid: str | None) -> pd.DataFrame:
    params: list[str] = []
    where = ""
    if bvid:
        where = "WHERE bvid = ?"
        params.append(bvid)
    query = f"""
    SELECT bvid, decision_type, input_state, candidates,
           chosen_action, reason, created_at
    FROM agent_decisions
    {where}
    ORDER BY id
    """
    return pd.read_sql_query(query, conn, params=params)


def read_logs(conn, bvid: str | None) -> pd.DataFrame:
    params: list[str] = []
    where = ""
    if bvid:
        where = "WHERE bvid = ?"
        params.append(bvid)
    query = f"""
    SELECT bvid, event, detail, created_at
    FROM crawl_logs
    {where}
    ORDER BY id
    """
    return pd.read_sql_query(query, conn, params=params)


def field_notes() -> pd.DataFrame:
    return pd.DataFrame(
        [
            ["弹幕ID", "B站 dmid；缺失时由内容和时间生成稳定伪ID，本批数据均为真实 dmid。"],
            ["视频内秒数/视频时间", "弹幕在视频播放时间轴上的位置；历史接口个别弹幕可能为空。"],
            ["发送时间", "弹幕实际发送时间，由 send_time Unix 时间戳转换。"],
            ["首次入库来源", "该 dmid 第一次写入数据库时的通道：pool/segment/history。重复接口返回不会更新此列。"],
            ["页面展示弹幕数", "视频页 stat.danmaku，是平台展示的累计口径，不等于接口可获取全量。"],
            ["缺少视频时间数", "video_time 为空的记录数；做时间窗口可视化前应过滤或单独分组。"],
            ["Agent决策", "规则 Agent 的缓存、模式选择、分段调度和历史补采决策。"],
            ["采集日志", "接口成功、失败、重试、分段和历史采集事件明细。"],
        ],
        columns=["字段/口径", "说明"],
    )


def format_sheet(writer: pd.ExcelWriter, sheet_name: str, df: pd.DataFrame) -> None:
    worksheet = writer.sheets[sheet_name]
    worksheet.freeze_panes = "A2"
    if df.empty:
        return

    worksheet.auto_filter.ref = worksheet.dimensions
    for col_index, column_name in enumerate(df.columns, start=1):
        letter = get_column_letter(col_index)
        width = COLUMN_WIDTHS.get(column_name, 16)
        if column_name in WRAP_COLUMNS:
            width = min(width, 60)
        worksheet.column_dimensions[letter].width = width

        for cell in worksheet[letter]:
            cell.alignment = (
                WRAP_ALIGNMENT if column_name in WRAP_COLUMNS else TOP_ALIGNMENT
            )

        header_cell = worksheet.cell(row=1, column=col_index)
        header_cell.fill = HEADER_FILL
        header_cell.font = HEADER_FONT
        header_cell.alignment = Alignment(vertical="center", wrap_text=True)

    # 长 ID 强制文本，避免 Excel 科学计数或精度损失。
    if "弹幕ID" in df.columns:
        id_col = list(df.columns).index("弹幕ID") + 1
        for row in range(2, len(df) + 2):
            worksheet.cell(row=row, column=id_col).number_format = "@"


def export_workbook(output_path: Path, bvid: str | None = None) -> dict[str, int]:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    conn = connect(DB_PATH)
    try:
        sheets = {
            "弹幕明细": read_danmaku(conn, bvid),
            "视频汇总": read_video_summary(conn, bvid),
            "来源统计": read_source_counts(conn, bvid),
            "Agent决策": read_decisions(conn, bvid),
            "采集日志": read_logs(conn, bvid),
            "字段说明": field_notes(),
        }
    finally:
        conn.close()

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            # Excel sheet 名最长 31 字符，当前名称均合法。
            df.to_excel(writer, sheet_name=sheet_name, index=False)
            format_sheet(writer, sheet_name, df)

    return {name: len(df) for name, df in sheets.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 B 站弹幕 SQLite 数据为 Excel")
    parser.add_argument("--bvid", help="只导出指定 BV 号；默认导出全部视频")
    parser.add_argument("--output", type=Path, help="输出 xlsx 路径")
    args = parser.parse_args()

    if args.output:
        output_path = args.output
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = f"_{args.bvid}" if args.bvid else "_all"
        output_path = EXPORT_DIR / f"bilibili_danmaku{suffix}_{stamp}.xlsx"

    counts = export_workbook(output_path, args.bvid)
    print(f"导出完成：{output_path}")
    for sheet_name, count in counts.items():
        print(f"  {sheet_name}: {count} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
