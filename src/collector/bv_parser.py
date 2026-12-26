"""B 站视频链接与 BV 号解析。"""
from __future__ import annotations

import re
from urllib.parse import urlparse

BV_PATTERN = re.compile(r"BV[0-9A-Za-z]{10}")
AV_PATTERN = re.compile(r"(?:av|AV)(\d+)")


class BvidParseError(ValueError):
    """无法从输入中解析出 BV 号。"""


def extract_bvid(text: str) -> str:
    """从 BV 号、完整视频 URL 或包含链接的文本中提取 BV 号。

    注意：b23.tv 短链需要先跟随 HTTP 重定向才能得到最终 URL，
    本函数不发起网络请求，遇到短链时应先由采集客户端解析跳转。
    """
    if not text or not isinstance(text, str):
        raise BvidParseError("输入为空，请提供 BV 号或 B 站视频链接")

    text = text.strip()

    # 输入本身可能是纯 BV 号。
    match = BV_PATTERN.search(text)
    if match:
        return match.group(0)

    # 标准 URL 路径中通常包含 /video/BVxxxx。
    parsed = urlparse(text)
    if parsed.netloc and "bilibili.com" in parsed.netloc:
        match = BV_PATTERN.search(parsed.path)
        if match:
            return match.group(0)

    raise BvidParseError(
        "未识别到 BV 号。请输入形如 "
        "https://www.bilibili.com/video/BV1xx411c7mD 的链接，"
        "或直接输入 BV 号；b23.tv 短链请先在浏览器中展开。"
    )


def extract_aid(text: str) -> int | None:
    """尝试提取 av 号；当前主流程以 BV 号为主，av 号仅作备用。"""
    match = AV_PATTERN.search(text)
    return int(match.group(1)) if match else None


if __name__ == "__main__":
    samples = [
        "BV1xx411c7mD",
        "https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333.999",
        "看看这个视频 https://www.bilibili.com/video/BV1xx411c7mD 真不错",
    ]
    for sample in samples:
        print(sample, "->", extract_bvid(sample))
