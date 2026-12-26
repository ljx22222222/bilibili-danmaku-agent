"""B 站公开页面接口与可选本机登录态历史弹幕接口。

默认只访问无需登录的公开视频信息、弹幕池和分段接口。
只有显式调用历史日期接口时，才从本地 .env 读取 SESSDATA 并携带 Cookie。
"""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.utils.secrets import get_sessdata

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


class BilibiliApiError(RuntimeError):
    """接口请求或解析失败。"""


class VideoUnavailableError(BilibiliApiError):
    """视频不存在、不可见或已下架。"""


class RateLimitError(BilibiliApiError):
    """触发风控、限流或请求被拒绝。"""


class LoginRequiredError(BilibiliApiError):
    """接口需要登录态，但本机未配置有效 SESSDATA。"""


@dataclass
class DanmakuItem:
    content: str
    video_time: float | None
    send_time: int | None
    dmid: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "video_time": self.video_time,
            "send_time": self.send_time,
            "dmid": self.dmid,
        }


class BilibiliPublicClient:
    def __init__(
        self,
        timeout: int = 10,
        sessdata: str | None = None,
    ) -> None:
        self.timeout = timeout
        # 默认从本机环境变量/.env读取；不要在日志中输出该值。
        self.sessdata = sessdata if sessdata is not None else get_sessdata()

    def _get(
        self,
        url: str,
        referer: str | None = None,
        authenticated: bool = False,
    ) -> bytes:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if referer:
            headers["Referer"] = referer
        if authenticated:
            if not self.sessdata:
                raise LoginRequiredError(
                    "该接口需要登录态。请在本地 .env 中配置 BILIBILI_SESSDATA，"
                    "不要把凭证发送到对话或写入代码。"
                )
            headers["Cookie"] = f"SESSDATA={self.sessdata}"

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                encoding = (response.headers.get("Content-Encoding") or "").lower()
                return self._decode_body(raw, encoding)
        except urllib.error.HTTPError as exc:
            if exc.code in {412, 429}:
                raise RateLimitError(f"请求被限流或风控，HTTP {exc.code}") from exc
            raise BilibiliApiError(f"HTTP 请求失败：{exc.code} {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise BilibiliApiError(f"网络请求失败：{exc.reason}") from exc

    @staticmethod
    def _decode_body(raw: bytes, encoding: str) -> bytes:
        """处理 B 站接口可能强制返回的 gzip/deflate 压缩响应。"""
        if not encoding:
            return raw

        if "gzip" in encoding:
            return gzip.decompress(raw)

        if "deflate" in encoding:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                # 部分服务返回的是不带 zlib 头的 raw deflate 数据。
                return zlib.decompress(raw, -zlib.MAX_WBITS)

        return raw

    def resolve_short_url(self, url: str) -> str:
        """跟随 b23.tv 短链重定向，返回最终 URL。"""
        if "b23.tv" not in url:
            return url
        try:
            # urlopen 默认跟随 3xx 重定向，response.url 为最终地址。
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT}, method="GET"
            )
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.geturl()
        except Exception as exc:  # 短链解析失败时交给上层提示。
            raise BilibiliApiError(f"短链解析失败，请在浏览器展开后重试：{exc}") from exc

    def get_video_info(self, bvid: str) -> dict[str, Any]:
        """获取视频公开元数据，包括弹幕接口需要的 cid。"""
        query = urllib.parse.urlencode({"bvid": bvid})
        url = f"https://api.bilibili.com/x/web-interface/view?{query}"
        raw = self._get(url, referer=f"https://www.bilibili.com/video/{bvid}")

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BilibiliApiError("视频信息接口返回内容不是有效 JSON") from exc

        code = payload.get("code")
        message = payload.get("message", "")

        if code == -412 or code == -352:
            raise RateLimitError(f"触发接口风控：code={code}, message={message}")
        if code in {-404, 62002, 62004}:
            raise VideoUnavailableError(f"视频不可用：code={code}, message={message}")
        if code != 0:
            raise BilibiliApiError(f"视频信息接口异常：code={code}, message={message}")

        data = payload.get("data") or {}
        stat = data.get("stat") or {}
        owner = data.get("owner") or {}

        return {
            "bvid": data.get("bvid") or bvid,
            "aid": data.get("aid"),
            "cid": data.get("cid"),
            "title": data.get("title"),
            "up_name": owner.get("name"),
            "duration": data.get("duration"),
            "tname": data.get("tname"),
            "pubdate": data.get("pubdate"),
            "danmaku_count": stat.get("danmaku"),
        }

    def get_pool_danmaku(self, cid: int, bvid: str | None = None) -> list[DanmakuItem]:
        """获取历史弹幕池 XML。该接口通常只返回有限数量弹幕。"""
        if not cid:
            raise BilibiliApiError("缺少 cid，无法请求弹幕池")

        url = f"https://comment.bilibili.com/{cid}.xml"
        referer = f"https://www.bilibili.com/video/{bvid}" if bvid else None
        raw = self._get(url, referer=referer)

        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise BilibiliApiError("弹幕 XML 解析失败，可能触发风控或接口已变更") from exc

        items: list[DanmakuItem] = []
        for node in root.findall("d"):
            content = "".join(node.itertext()).strip()
            if not content:
                continue

            fields = (node.attrib.get("p") or "").split(",")
            video_time = _safe_float(fields[0]) if fields else None
            send_time = _safe_int(fields[4]) if len(fields) > 4 else None
            dmid = fields[7].strip() if len(fields) > 7 and fields[7].strip() else None

            items.append(
                DanmakuItem(
                    content=content,
                    video_time=video_time,
                    send_time=send_time,
                    dmid=dmid,
                )
            )

        return items

    def get_segment_danmaku(
        self,
        cid: int,
        segment_index: int,
        aid: int | None = None,
        bvid: str | None = None,
    ) -> list[DanmakuItem]:
        """获取指定分段弹幕。网页端约 6 分钟为一个分段。"""
        from src.collector.dm_proto import ProtobufDecodeError, decode_dm_seg_reply

        if not cid:
            raise BilibiliApiError("缺少 cid，无法请求分段弹幕")
        if segment_index < 1:
            raise BilibiliApiError("segment_index 必须从 1 开始")

        params: dict[str, Any] = {
            "type": 1,
            "oid": cid,
            "segment_index": segment_index,
        }
        if aid:
            params["pid"] = aid

        query = urllib.parse.urlencode(params)
        url = f"https://api.bilibili.com/x/v2/dm/web/seg.so?{query}"
        referer = f"https://www.bilibili.com/video/{bvid}" if bvid else None
        raw = self._get(url, referer=referer)
        return self._parse_dm_binary(raw, "分段")

    def get_history_dates(
        self,
        cid: int,
        month: str,
        bvid: str | None = None,
    ) -> list[str]:
        """获取某个月存在历史弹幕的日期，格式通常为 YYYY-MM-DD。"""
        if not cid:
            raise BilibiliApiError("缺少 cid，无法请求历史弹幕日期")
        try:
            datetime.strptime(month, "%Y-%m")
        except ValueError as exc:
            raise BilibiliApiError("month 格式必须为 YYYY-MM，例如 2025-01") from exc

        query = urllib.parse.urlencode({"type": 1, "oid": cid, "month": month})
        url = f"https://api.bilibili.com/x/v2/dm/history/index?{query}"
        referer = f"https://www.bilibili.com/video/{bvid}" if bvid else None
        raw = self._get(url, referer=referer, authenticated=True)

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BilibiliApiError("历史日期接口返回内容不是有效 JSON") from exc

        code = payload.get("code")
        message = payload.get("message", "")
        if code == -101:
            raise LoginRequiredError("SESSDATA 无效或已过期，历史日期接口要求登录")
        if code in {-412, -352}:
            raise RateLimitError(f"历史日期接口触发风控：code={code}, message={message}")
        if code != 0:
            raise BilibiliApiError(f"历史日期接口异常：code={code}, message={message}")

        data = payload.get("data")
        if isinstance(data, list):
            return [str(item) for item in data if item]
        if isinstance(data, dict):
            dates = data.get("date") or data.get("dates") or []
            return [str(item) for item in dates if item]
        return []

    def get_history_segment(
        self,
        cid: int,
        date: str,
        aid: int | None = None,
        bvid: str | None = None,
    ) -> list[DanmakuItem]:
        """获取指定日期的历史弹幕 Protobuf 数据。"""
        if not cid:
            raise BilibiliApiError("缺少 cid，无法请求历史弹幕")
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise BilibiliApiError("date 格式必须为 YYYY-MM-DD") from exc

        params: dict[str, Any] = {"type": 1, "oid": cid, "date": date}
        if aid:
            params["pid"] = aid

        query = urllib.parse.urlencode(params)
        url = f"https://api.bilibili.com/x/v2/dm/web/history/seg.so?{query}"
        referer = f"https://www.bilibili.com/video/{bvid}" if bvid else None
        raw = self._get(url, referer=referer, authenticated=True)
        return self._parse_dm_binary(raw, f"历史日期 {date}")

    @staticmethod
    def _parse_dm_binary(raw: bytes, scene: str) -> list[DanmakuItem]:
        from src.collector.dm_proto import ProtobufDecodeError, decode_dm_seg_reply

        if raw.lstrip().startswith(b"{"):
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BilibiliApiError(f"{scene}接口返回无法解析的 JSON 错误") from exc

            code = payload.get("code")
            message = payload.get("message", "")
            if code == -101:
                raise LoginRequiredError(f"{scene}接口要求登录，或 SESSDATA 无效/过期")
            if code in {-412, -352}:
                raise RateLimitError(
                    f"{scene}接口触发风控：code={code}, message={message}"
                )
            raise BilibiliApiError(f"{scene}接口异常：code={code}, message={message}")

        try:
            return decode_dm_seg_reply(raw)
        except ProtobufDecodeError as exc:
            raise BilibiliApiError(f"{scene} Protobuf 解析失败：{exc}") from exc


def _safe_float(value: str | None) -> float | None:
    try:
        return float(value) if value not in {None, ""} else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value not in {None, ""} else None
    except (TypeError, ValueError):
        return None
