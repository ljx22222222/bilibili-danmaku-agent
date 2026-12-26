"""清洗 Bili 三分类语料并统一为 positive / neutral / negative。

输入：data/external/mlf_textcomplexity/Bili/{train,val,test}.tsv
输出：data/processed/sentiment/bili_{train,val,test}.csv、合并文件、统计与数据卡。

标签映射（来源仓库 README）：
    0 -> negative
    1 -> neutral
    2 -> positive

去重与泄漏策略：
- 仅做空白规范化，不删除 emoji、标点和口语词；
- train/val 内部按规范化文本去重；
- test 保留官方评测样本，只统计重复，不擅自删除；
- 删除 train/val 中与 test 完全相同的文本，以及 val 中与 train 相同的文本；
- 若同一文本存在冲突标签，保留首次出现标签并记录数量。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_INPUT_DIR = ROOT_DIR / "data" / "external" / "mlf_textcomplexity"
DEFAULT_OUTPUT_DIR = ROOT_DIR / "data" / "processed" / "sentiment"

LABEL_MAP = {
    0: "negative",
    1: "neutral",
    2: "positive",
}
SPLITS = ("train", "val", "test")
WHITESPACE_RE = re.compile(r"\s+")
BILI_ID_RE = re.compile(r"^B\d+$")


def normalize_text(text: str) -> str:
    return WHITESPACE_RE.sub(" ", text.replace("\u3000", " ")).strip()


def generated_id(split: str, text: str) -> str:
    digest = hashlib.sha1(f"{split}|{text}".encode("utf-8")).hexdigest()[:16]
    return f"generated_{digest}"


def parse_tsv(path: Path, split: str) -> tuple[list[dict[str, str]], dict[str, int]]:
    """按官方说明直接按 tab 切分，不启用 CSV 引号转义。"""
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if not lines:
        return [], {"raw_rows": 0, "empty_text": 0, "invalid_label": 0, "bad_column_count": 0}

    header = lines[0].split("\t")
    has_id_column = "id" in header
    records: list[dict[str, str]] = []
    stats = {
        "raw_rows": 0,
        "empty_text": 0,
        "invalid_label": 0,
        "bad_column_count": 0,
    }

    for line in lines[1:]:
        if not line.strip():
            continue
        stats["raw_rows"] += 1
        parts = line.split("\t")

        if len(parts) < 2:
            stats["bad_column_count"] += 1
            continue

        try:
            source_label = int(parts[0].strip())
            label_name = LABEL_MAP[source_label]
        except (ValueError, KeyError):
            stats["invalid_label"] += 1
            continue

        sample_id = ""
        if has_id_column and len(parts) >= 3 and BILI_ID_RE.match(parts[-1].strip()):
            sample_id = parts[-1].strip()
            text_parts = parts[1:-1]
        else:
            text_parts = parts[1:]

        text = normalize_text("\t".join(text_parts))
        if not text:
            stats["empty_text"] += 1
            continue

        if not sample_id:
            sample_id = generated_id(split, text)

        records.append(
            {
                "id": sample_id,
                "text": text,
                "source_label": str(source_label),
                "label": label_name,
            }
        )

    return records, stats


def dedupe_with_label_conflicts(
    records: list[dict[str, str]], split: str
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    seen: dict[str, str] = {}
    unique: list[dict[str, str]] = []
    duplicate_rows = 0
    conflicting_labels = 0

    for record in records:
        text = record["text"]
        if text in seen:
            duplicate_rows += 1
            if seen[text] != record["label"]:
                conflicting_labels += 1
            continue

        seen[text] = record["label"]
        record["split"] = split
        unique.append(record)

    return unique, {
        "parsed_rows": len(records),
        "duplicate_rows_removed": duplicate_rows,
        "conflicting_label_duplicates": conflicting_labels,
        "unique_rows": len(unique),
    }


def filter_against_texts(
    records: list[dict[str, str]], blocked_texts: set[str]
) -> tuple[list[dict[str, str]], int]:
    kept = [record for record in records if record["text"] not in blocked_texts]
    return kept, len(records) - len(kept)


def text_length_stats(records: list[dict[str, str]]) -> dict[str, float | int]:
    lengths = sorted(len(record["text"]) for record in records)
    if not lengths:
        return {"min": 0, "median": 0, "mean": 0.0, "p90": 0, "max": 0}

    def percentile(q: float) -> int:
        index = min(len(lengths) - 1, int(round(q * (len(lengths) - 1))))
        return lengths[index]

    mean = sum(lengths) / len(lengths)
    return {
        "min": lengths[0],
        "median": percentile(0.5),
        "mean": round(mean, 2),
        "p90": percentile(0.9),
        "max": lengths[-1],
    }


def write_csv(path: Path, records: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "text", "label", "source_label", "split", "source_dataset"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(
                {
                    "id": record["id"],
                    "text": record["text"],
                    "label": record["label"],
                    "source_label": record["source_label"],
                    "split": record["split"],
                    "source_dataset": "MLF-TextComplexity/Bili",
                }
            )


def build_dataset_card(
    output_dir: Path,
    final_records: dict[str, list[dict[str, str]]],
    stats: dict[str, Any],
) -> None:
    total = sum(len(rows) for rows in final_records.values())
    lines = [
        "# B 站三分类情感数据卡",
        "",
        "## 来源",
        "",
        "- 仓库：<https://github.com/aufe-nlp/MLF-TextComplexity>",
        "- 论文：*Text Complexity Quantification and Multi-Layer Fusion Sentiment Classification for Multi-Platform Chinese Comments*",
        "- 原始目录：`data/Bili/{train,val,test}.tsv`",
        "- 采集关键词：论文 README 说明为 “AI” 和 “人工智能与就业”。",
        "",
        "## 许可证与使用边界",
        "",
        "仓库代码为 MIT License，但 README 明确说明 Bili/Douyin 数据仅用于学术研究；",
        "原始数据版权和使用条款归原作者/平台所有。本项目仅在本地课程作业中使用，",
        "不重新发布原始 TSV 或派生全量数据。",
        "",
        "## 标签口径",
        "",
        "| 原始标签 | 统一标签 | 含义 |",
        "|---:|---|---|",
        "| 0 | `negative` | 负面 |",
        "| 1 | `neutral` | 中性 |",
        "| 2 | `positive` | 正面 |",
        "",
        "论文说明每条评论由 3 名标注者独立标注，多数票决定；三人标签均不同的样本由第 4 人仲裁。",
        "该数据是 **B 站视频评论**，不是带视频时间轴的弹幕；用于弹幕情感模型时存在领域差异，",
        "课程报告中应表述为“相关社交平台文本迁移实验”，不能称为完全同分布弹幕训练集。",
        "",
        "## 处理结果",
        "",
        f"总样本数：{total}",
        "",
        "| 划分 | 样本数 | negative | neutral | positive | 文本长度中位数 | P90 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    for split in SPLITS:
        rows = final_records[split]
        counts = Counter(row["label"] for row in rows)
        lengths = text_length_stats(rows)
        lines.append(
            f"| {split} | {len(rows)} | {counts['negative']} | "
            f"{counts['neutral']} | {counts['positive']} | "
            f"{lengths['median']} | {lengths['p90']} |"
        )

    lines.extend(
        [
            "",
            "## 清洗与泄漏检查",
            "",
            f"- 空白规范化后空文本：{stats['cleaning']['empty_text']}",
            f"- 非法标签：{stats['cleaning']['invalid_label']}",
            f"- 列数异常：{stats['cleaning']['bad_column_count']}",
            f"- train 内部重复删除：{stats['deduplication']['train']['duplicate_rows_removed']}",
            f"- val 内部重复删除：{stats['deduplication']['val']['duplicate_rows_removed']}",
            f"- test 内部重复（保留官方测试集，仅统计）：{stats['test_duplicate_rows_preserved']}",
            f"- train 对 test 泄漏删除：{stats['leakage']['train_removed_for_test']}",
            f"- val 对 test 泄漏删除：{stats['leakage']['val_removed_for_test']}",
            f"- val 对 train 泄漏删除：{stats['leakage']['val_removed_for_train']}",
            f"- 冲突标签重复：{stats['conflicting_label_duplicates']}",
            "",
            "## 文件",
            "",
            "- `bili_train.csv` / `bili_val.csv` / `bili_test.csv`",
            "- `bili_all_clean.csv`：以上三个划分的合并文件，含 `split` 列。",
            "- `dataset_stats.json`：机器可读统计。",
            "",
            "## 复现命令",
            "",
            "```powershell",
            "python -m src.data_prep.download_mlf_bili",
            "python -m src.data_prep.prepare_bili",
            "```",
            "",
        ]
    )

    (output_dir / "DATA_CARD.md").write_text("\n".join(lines), encoding="utf-8")


def prepare_dataset(input_dir: Path, output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)

    parsed: dict[str, list[dict[str, str]]] = {}
    parse_stats: dict[str, dict[str, int]] = {}
    dedupe_stats: dict[str, dict[str, Any]] = {}

    for split in SPLITS:
        records, stats = parse_tsv(input_dir / "Bili" / f"{split}.tsv", split)
        unique, dedup_info = dedupe_with_label_conflicts(records, split)
        parsed[split] = unique
        parse_stats[split] = stats
        dedupe_stats[split] = dedup_info

    test_texts = {record["text"] for record in parsed["test"]}
    train_before_leak = parsed["train"]
    val_before_leak = parsed["val"]

    train_rows, train_test_removed = filter_against_texts(train_before_leak, test_texts)
    train_texts = {record["text"] for record in train_rows}

    val_after_test, val_test_removed = filter_against_texts(val_before_leak, test_texts)
    val_rows, val_train_removed = filter_against_texts(val_after_test, train_texts)

    final_records = {
        "train": train_rows,
        "val": val_rows,
        "test": parsed["test"],
    }

    for split, rows in final_records.items():
        write_csv(output_dir / f"bili_{split}.csv", rows)
    write_csv(output_dir / "bili_all_clean.csv", [r for split in SPLITS for r in final_records[split]])

    total_conflicts = sum(
        info["conflicting_label_duplicates"] for info in dedupe_stats.values()
    )
    test_duplicate_rows = dedupe_stats["test"]["duplicate_rows_removed"]

    stats = {
        "label_map": LABEL_MAP,
        "cleaning": {
            "empty_text": sum(x["empty_text"] for x in parse_stats.values()),
            "invalid_label": sum(x["invalid_label"] for x in parse_stats.values()),
            "bad_column_count": sum(x["bad_column_count"] for x in parse_stats.values()),
            "raw_rows": {split: parse_stats[split]["raw_rows"] for split in SPLITS},
        },
        "deduplication": dedupe_stats,
        "test_duplicate_rows_preserved": test_duplicate_rows,
        "leakage": {
            "train_removed_for_test": train_test_removed,
            "val_removed_for_test": val_test_removed,
            "val_removed_for_train": val_train_removed,
        },
        "conflicting_label_duplicates": total_conflicts,
        "final_counts": {
            split: {
                "total": len(rows),
                **dict(Counter(row["label"] for row in rows)),
                "text_length": text_length_stats(rows),
            }
            for split, rows in final_records.items()
        },
    }

    (output_dir / "dataset_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    build_dataset_card(output_dir, final_records, stats)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="清洗并统一 Bili 情感数据集")
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    stats = prepare_dataset(args.input_dir, args.output_dir)
    print(f"处理完成，输出目录：{args.output_dir}")
    for split in SPLITS:
        count = stats["final_counts"][split]
        print(
            f"  {split}: total={count['total']}, "
            f"negative={count['negative']}, neutral={count['neutral']}, "
            f"positive={count['positive']}"
        )
    print("已生成 DATA_CARD.md 和 dataset_stats.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
