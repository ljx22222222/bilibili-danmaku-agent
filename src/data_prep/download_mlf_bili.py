"""下载并校验 MLF-TextComplexity 仓库中的 Bili 三分类语料。

数据来源：
    https://github.com/aufe-nlp/MLF-TextComplexity
论文：
    Text Complexity Quantification and Multi-Layer Fusion Sentiment
    Classification for Multi-Platform Chinese Comments.

注意：代码采用 MIT License，但 README 明确说明 Bili/Douyin 数据仅用于学术研究。
因此原始 TSV 只保存在本机 data/external/，不写入代码仓库或对外重新分发。

用法：
    python -m src.data_prep.download_mlf_bili
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT_DIR / "data" / "external" / "mlf_textcomplexity"
REPO = "aufe-nlp/MLF-TextComplexity"
BRANCH = "main"
DATASET = "Bili"
SPLITS = ("train", "val", "test")

API_BASE = f"https://api.github.com/repos/{REPO}/contents"
USER_AGENT = "doubao-local-sentiment-coursework"


class DatasetDownloadError(RuntimeError):
    pass


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def github_file_bytes(remote_path: str) -> bytes:
    url = f"{API_BASE}/{remote_path}?ref={BRANCH}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
        method="GET",
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        if exc.code in {403, 429}:
            raise DatasetDownloadError(
                "GitHub API 访问受限（可能是未认证请求频率限制）。"
                "可稍后重试，或手动下载仓库 ZIP 后放到 data/external/mlf_textcomplexity/。"
                f" HTTP {exc.code}: {detail}"
            ) from exc
        raise DatasetDownloadError(f"下载 {remote_path} 失败：HTTP {exc.code} {detail}") from exc
    except urllib.error.URLError as exc:
        raise DatasetDownloadError(f"网络请求失败：{exc.reason}") from exc

    if payload.get("encoding") != "base64" or "content" not in payload:
        raise DatasetDownloadError(f"{remote_path} 不是可解码的文件内容响应")

    return base64.b64decode(payload["content"])


def download_file(
    remote_path: str,
    output_path: Path,
    expected_sha256: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    if output_path.exists() and not force:
        content = output_path.read_bytes()
        actual = sha256_bytes(content)
        if expected_sha256 is None or actual == expected_sha256:
            return {
                "path": str(output_path),
                "status": "cached",
                "sha256": actual,
                "bytes": len(content),
            }

    content = github_file_bytes(remote_path)
    actual = sha256_bytes(content)
    if expected_sha256 and actual != expected_sha256:
        raise DatasetDownloadError(
            f"{output_path.name} SHA256 校验失败：期望 {expected_sha256}，实际 {actual}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(content)
    return {
        "path": str(output_path),
        "status": "downloaded",
        "sha256": actual,
        "bytes": len(content),
    }


def download_bili_dataset(force: bool = False) -> dict[str, Any]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    report_path = OUTPUT_DIR / "split_report.json"
    report_result = download_file(
        "data/split_report.json", report_path, expected_sha256=None, force=force
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))

    try:
        dataset_info = report["datasets"][DATASET]
        expected_hashes = dataset_info["sha256"]
    except KeyError as exc:
        raise DatasetDownloadError("split_report.json 中缺少 Bili 数据集校验信息") from exc

    file_results = {}
    for split in SPLITS:
        output_path = OUTPUT_DIR / DATASET / f"{split}.tsv"
        file_results[split] = download_file(
            f"data/{DATASET}/{split}.tsv",
            output_path,
            expected_sha256=expected_hashes.get(split),
            force=force,
        )

    manifest = {
        "dataset": DATASET,
        "source_repository": f"https://github.com/{REPO}",
        "source_paper": (
            "https://www.mdpi.com/2076-3417/16/24/12536"
        ),
        "license_note": (
            "Code: MIT. Bili data: academic research only; "
            "copyright and terms remain with the original providers."
        ),
        "split_report": report_result,
        "files": file_results,
        "official_label_counts": dataset_info.get("label_counts", {}),
    }
    manifest_path = OUTPUT_DIR / "download_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="下载并校验 Bili 三分类情感语料")
    parser.add_argument("--force", action="store_true", help="忽略本地缓存并重新下载")
    args = parser.parse_args()

    try:
        manifest = download_bili_dataset(force=args.force)
    except DatasetDownloadError as exc:
        print(f"下载失败：{exc}")
        return 1

    print(f"Bili 数据集已就绪：{OUTPUT_DIR}")
    for split, info in manifest["files"].items():
        print(f"  {split}: {info['status']}, {info['bytes']} bytes, sha256={info['sha256'][:12]}...")
    print("来源与学术使用限制已写入 download_manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
