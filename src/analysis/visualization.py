"""按视频生成弹幕词云和播放时间分布直方图。

独立于采集接口：只读取本地 SQLite。Agent 可在采集完成后可选调用，
命令行也可以对已有数据单独重绘。

示例：
    python -m src.analysis.visualization --bvid BV1n21Ez9EQs
    python -m src.analysis.visualization --all
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.analysis.text_stats import count_words
from src.storage.init_db import ROOT_DIR
from src.storage.repository import (
    connect,
    get_danmaku_text_and_time,
)

FIGURE_DIR = ROOT_DIR / "reports" / "figures"

FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path(r"C:\Windows\Fonts\simsun.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
    Path("/System/Library/Fonts/STHeiti Light.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
]

BOLD_FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path("/System/Library/Fonts/PingFang.ttc"),
]

WORDCLOUD_WIDTH = 1600
WORDCLOUD_HEIGHT = 900
GRADIENT_STOPS = [
    (0.0, (0, 161, 214)),       # B 站蓝
    (0.52, (91, 110, 245)),    # 蓝紫
    (1.0, (251, 114, 153)),    # B 站粉
]


class VisualizationSkipped(RuntimeError):
    """弹幕数量或有效字段不足以生成图表。"""


def resolve_output_dir(output_dir: str | Path | None) -> Path:
    path = Path(output_dir) if output_dir else FIGURE_DIR
    if not path.is_absolute():
        path = ROOT_DIR / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def configure_chinese_font() -> Path | None:
    """配置 matplotlib 中文字体，并返回词云可直接使用的字体文件。"""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import font_manager, pyplot as plt

    selected: Path | None = None
    for font_path in FONT_CANDIDATES:
        if font_path.exists():
            try:
                font_manager.fontManager.addfont(str(font_path))
                font_name = font_manager.FontProperties(fname=str(font_path)).get_name()
                plt.rcParams["font.sans-serif"] = [font_name, "DejaVu Sans"]
                selected = font_path
                break
            except Exception:
                continue

    plt.rcParams["axes.unicode_minus"] = False
    return selected


def format_clock(seconds: float | int) -> str:
    total = max(0, int(float(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def choose_bin_seconds(duration_seconds: float) -> int:
    """选择让柱子数量大致处于 10–80 个区间的桶宽。"""
    duration = max(1.0, float(duration_seconds))
    for bin_seconds in (5, 10, 15, 30, 60, 120, 300, 600):
        if duration / bin_seconds <= 80:
            return bin_seconds
    return 600


def _wordcloud_title(title: str | None, bvid: str) -> str:
    clean_title = (title or bvid).strip()
    if len(clean_title) > 34:
        clean_title = clean_title[:33] + "…"
    return f"{clean_title} 词云图"


def _histogram_title(title: str | None, bvid: str) -> str:
    clean_title = (title or bvid).strip()
    if len(clean_title) > 34:
        clean_title = clean_title[:33] + "…"
    return f"{clean_title} 弹幕时间分布图"


def _load_image_font(font_path: Path | None, size: int, bold: bool = False):
    candidates = BOLD_FONT_CANDIDATES if bold else FONT_CANDIDATES
    if font_path is not None and (not bold or font_path.exists()):
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except OSError:
            pass

    for candidate in candidates:
        if candidate.exists():
            try:
                return ImageFont.truetype(str(candidate), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _gradient_rgb(position_ratio: float) -> tuple[int, int, int]:
    ratio = max(0.0, min(1.0, position_ratio))
    for index in range(len(GRADIENT_STOPS) - 1):
        left_pos, left_color = GRADIENT_STOPS[index]
        right_pos, right_color = GRADIENT_STOPS[index + 1]
        if left_pos <= ratio <= right_pos:
            local = (ratio - left_pos) / (right_pos - left_pos)
            return tuple(
                round(left_channel + (right_channel - left_channel) * local)
                for left_channel, right_channel in zip(left_color, right_color)
            )
    return GRADIENT_STOPS[-1][1]


def _wordcloud_color_func(width: int, height: int):
    def color_func(word, font_size, position, orientation, random_state=None, **kwargs):
        x, y = position
        # 以横向渐变为主、纵向变化为辅，避免随机高饱和颜色显得杂乱。
        ratio = 0.78 * (float(x) / max(width, 1)) + 0.22 * (
            float(y) / max(height, 1)
        )
        red, green, blue = _gradient_rgb(ratio)

        # 最大的词略微加深，强化层级。
        if font_size >= 120:
            red, green, blue = (
                int(red * 0.82),
                int(green * 0.82),
                int(blue * 0.88),
            )
        return f"rgb({red},{green},{blue})"

    return color_func


def _rounded_wordcloud_mask(
    width: int = WORDCLOUD_WIDTH,
    height: int = WORDCLOUD_HEIGHT,
) -> np.ndarray:
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (48, 48, width - 48, height - 48),
        radius=72,
        fill=0,
    )
    return np.array(image)


def generate_wordcloud(
    frequencies: dict[str, int],
    output_path: Path,
    title: str,
    font_path: Path | None,
    max_words: int = 120,
) -> Path:
    if not frequencies:
        raise VisualizationSkipped("没有可用于词云的有效词语。")

    from wordcloud import WordCloud

    width, height = WORDCLOUD_WIDTH, WORDCLOUD_HEIGHT
    mask = _rounded_wordcloud_mask(width, height)

    wordcloud = WordCloud(
        font_path=str(font_path) if font_path else None,
        width=width,
        height=height,
        mask=mask,
        background_color="white",
        max_words=max_words,
        collocations=False,
        prefer_horizontal=0.92,
        relative_scaling=0.48,
        min_font_size=13,
        max_font_size=176,
        margin=10,
        random_state=42,
        color_func=_wordcloud_color_func(width, height),
    ).generate_from_frequencies(frequencies)

    cloud_image = wordcloud.to_image().convert("RGB")
    lines = title.splitlines()
    title_height = 112
    canvas = Image.new(
        "RGB",
        (width, title_height + height),
        "white",
    )
    canvas.paste(cloud_image, (0, title_height))

    draw = ImageDraw.Draw(canvas)
    title_font = _load_image_font(font_path, 38, bold=True)

    if lines:
        draw.text(
            (width // 2, 30),
            lines[0],
            font=title_font,
            fill=(31, 41, 55),
            anchor="ma",
        )
    # 与 mask 的圆角边界对齐，增加一层很淡的描边。
    draw.rounded_rectangle(
        (48, title_height + 48, width - 48, title_height + height - 48),
        radius=72,
        outline=(229, 239, 245),
        width=3,
    )
    canvas.save(output_path, dpi=(180, 180), facecolor="white")
    return output_path


def generate_time_histogram(
    video_times: list[float],
    duration_seconds: float | None,
    output_path: Path,
    title: str,
    missing_count: int = 0,
    bin_seconds: int | None = None,
) -> tuple[Path, dict[str, Any]]:
    valid_times = [float(t) for t in video_times if t is not None]
    duration = float(duration_seconds or 0)
    if duration <= 0 and valid_times:
        duration = max(valid_times)
    if not valid_times or duration <= 0:
        raise VisualizationSkipped("没有可用于时间分布直方图的有效 video_time。")

    if bin_seconds is None:
        bin_seconds = choose_bin_seconds(duration)

    in_range: list[float] = []
    out_of_range = 0
    tolerance = 1.0
    for value in valid_times:
        if 0 <= value <= duration + tolerance:
            in_range.append(min(value, duration))
        else:
            out_of_range += 1

    if not in_range:
        raise VisualizationSkipped("所有 video_time 均超出视频时长范围。")

    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    bins = np.arange(0, duration + bin_seconds, bin_seconds)
    counts, edges = np.histogram(in_range, bins=bins)
    centers = (edges[:-1] + edges[1:]) / 2

    fig, ax = plt.subplots(figsize=(12, 6.2), dpi=180)
    ax.bar(
        centers,
        counts,
        width=bin_seconds * 0.86,
        color="#4C78A8",
        edgecolor="white",
        linewidth=0.4,
    )

    median_time = float(np.median(in_range))
    ax.axvline(
        median_time,
        color="#E45756",
        linestyle="--",
        linewidth=1.4,
        label=f"中位数 {format_clock(median_time)}",
    )

    ax.set_title(title, fontsize=15, pad=12)
    ax.set_xlabel("视频播放时间")
    ax.set_ylabel("弹幕数（按时间桶统计）")
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: format_clock(x)))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=10))
    ax.grid(axis="y", alpha=0.25)
    ax.legend(loc="upper right")

    fig.tight_layout()
    fig.savefig(output_path, bbox_inches="tight", facecolor="white")
    plt.close(fig)

    return output_path, {
        "bin_seconds": bin_seconds,
        "valid_time_count": len(in_range),
        "missing_time_count": missing_count,
        "out_of_range_count": out_of_range,
        "median_time": median_time,
    }


def generate_for_bvid(
    bvid: str,
    output_dir: str | Path | None = None,
    timestamp: str | None = None,
    max_words: int = 120,
    enable_wordcloud: bool = True,
    enable_histogram: bool = True,
    conn=None,
) -> dict[str, Any]:
    """为单个 BV 号生成图表，返回文件路径和统计口径。"""
    own_conn = conn is None
    if own_conn:
        conn = connect()

    try:
        video = conn.execute(
            "SELECT title, duration FROM videos WHERE bvid = ?", (bvid,)
        ).fetchone()
        title = str(video["title"]) if video and video["title"] else None
        duration = video["duration"] if video else None

        rows = get_danmaku_text_and_time(conn, bvid)
        contents = [content for content, _ in rows]
        times = [video_time for _, video_time in rows if video_time is not None]
        missing_time_count = sum(video_time is None for _, video_time in rows)
        frequencies = count_words(contents)

        if not rows:
            raise VisualizationSkipped("数据库中没有该视频弹幕，跳过可视化。")

        target_dir = resolve_output_dir(output_dir)
        stamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
        font_path = configure_chinese_font()

        result: dict[str, Any] = {
            "bvid": bvid,
            "title": title,
            "danmaku_count": len(rows),
            "word_count": sum(frequencies.values()),
            "unique_word_count": len(frequencies),
            "missing_time_count": missing_time_count,
            "wordcloud_path": None,
            "histogram_path": None,
            "histogram": None,
            "status": "skipped",
        }

        errors: list[str] = []

        if not enable_wordcloud:
            errors.append("配置已关闭词云。")
        elif frequencies:
            wordcloud_path = target_dir / f"{bvid}_wordcloud_{stamp}.png"
            try:
                generate_wordcloud(
                    dict(frequencies.most_common(max_words)),
                    wordcloud_path,
                    _wordcloud_title(title, bvid),
                    font_path,
                    max_words=max_words,
                )
                result["wordcloud_path"] = str(wordcloud_path)
            except Exception as exc:  # 单张图失败不影响另一张图
                errors.append(f"词云生成失败：{exc}")
        else:
            errors.append("没有可用于词云的有效词语。")

        if not enable_histogram:
            errors.append("配置已关闭时间分布图。")

        try:
            if not enable_histogram:
                raise VisualizationSkipped("配置已关闭时间分布图。")
            histogram_path = target_dir / f"{bvid}_time_distribution_{stamp}.png"
            histogram_path, hist_meta = generate_time_histogram(
                times,
                duration,
                histogram_path,
                _histogram_title(title, bvid),
                missing_count=missing_time_count,
            )
            result["histogram_path"] = str(histogram_path)
            result["histogram"] = hist_meta
        except VisualizationSkipped as exc:
            errors.append(str(exc))
        except Exception as exc:
            errors.append(f"时间分布图生成失败：{exc}")

        if result["wordcloud_path"] and result["histogram_path"]:
            result["status"] = "generated"
        elif result["wordcloud_path"] or result["histogram_path"]:
            result["status"] = "partial"
            result["reason"] = "；".join(errors)
        else:
            result["status"] = "skipped"
            result["reason"] = "；".join(errors)

        return result
    finally:
        if own_conn:
            conn.close()


def generate_for_all(output_dir: str | Path | None = None) -> list[dict[str, Any]]:
    conn = connect()
    try:
        bvids = [
            str(row["bvid"])
            for row in conn.execute(
                "SELECT bvid FROM videos ORDER BY first_fetched_at"
            ).fetchall()
        ]
    finally:
        conn.close()

    results = []
    for bvid in bvids:
        try:
            results.append(generate_for_bvid(bvid, output_dir=output_dir))
        except Exception as exc:
            results.append({"bvid": bvid, "status": "failed", "reason": str(exc)})
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="生成弹幕词云和时间分布直方图")
    parser.add_argument("--bvid", help="只生成指定 BV 号")
    parser.add_argument("--all", action="store_true", help="为数据库中全部视频生成")
    parser.add_argument("--output-dir", help="输出目录，默认 reports/figures")
    parser.add_argument("--max-words", type=int, default=120, help="词云最大词数")
    args = parser.parse_args()

    if not args.bvid and not args.all:
        parser.error("请指定 --bvid BV号 或 --all")

    if args.all:
        results = generate_for_all(args.output_dir)
    else:
        results = [
            generate_for_bvid(
                args.bvid,
                output_dir=args.output_dir,
                max_words=args.max_words,
            )
        ]

    for item in results:
        print(f"\n[{item['bvid']}] {item['status']}")
        if item.get("danmaku_count") is not None:
            print(f"  弹幕数：{item['danmaku_count']}，有效词次：{item.get('word_count')}")
        if item.get("wordcloud_path"):
            print(f"  词云：{item['wordcloud_path']}")
        if item.get("histogram_path"):
            print(f"  时间分布：{item['histogram_path']}")
        if item.get("reason"):
            print(f"  说明：{item['reason']}")

    return 0 if any(r.get("status") in {"generated", "partial"} for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
