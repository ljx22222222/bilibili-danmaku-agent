"""B 站 seg.so 返回内容的最小 Protobuf 解码器。

只解析弹幕列表需要的字段，不引入完整 .proto 编译流程：
- DmSegMobileReply.elems = field 1, repeated message
- DanmakuElem.id = field 1, int64
- DanmakuElem.progress = field 2, int32（毫秒）
- DanmakuElem.content = field 7, string
- DanmakuElem.ctime = field 8, int64（秒级时间戳）
- DanmakuElem.idStr = field 12, string

字段定义参考公开接口文档：
https://gitee.com/Gongzx_0313/bilibili-API-collect/blob/master/danmaku/danmaku_proto.md
"""
from __future__ import annotations

from typing import Any

from src.collector.bilibili_client import DanmakuItem


class ProtobufDecodeError(ValueError):
    pass


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(buf):
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtobufDecodeError("varint 过长，响应格式可能已变化")
    raise ProtobufDecodeError("缓冲区结束时 varint 未终止")


def _skip_field(buf: bytes, pos: int, wire_type: int) -> int:
    if wire_type == 0:
        _, pos = _read_varint(buf, pos)
        return pos
    if wire_type == 1:
        return pos + 8
    if wire_type == 2:
        length, pos = _read_varint(buf, pos)
        return pos + length
    if wire_type == 5:
        return pos + 4
    raise ProtobufDecodeError(f"不支持的 wire type: {wire_type}")


def _parse_danmaku_elem(payload: bytes) -> DanmakuItem | None:
    pos = 0
    dm_id: int | None = None
    id_str: str | None = None
    progress_ms: int | None = None
    content: str | None = None
    ctime: int | None = None

    while pos < len(payload):
        tag, pos = _read_varint(payload, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07

        if field_number == 1 and wire_type == 0:
            dm_id, pos = _read_varint(payload, pos)
        elif field_number == 2 and wire_type == 0:
            progress_ms, pos = _read_varint(payload, pos)
        elif field_number == 7 and wire_type == 2:
            length, pos = _read_varint(payload, pos)
            raw = payload[pos : pos + length]
            pos += length
            content = raw.decode("utf-8", errors="ignore")
        elif field_number == 8 and wire_type == 0:
            ctime, pos = _read_varint(payload, pos)
        elif field_number == 12 and wire_type == 2:
            length, pos = _read_varint(payload, pos)
            raw = payload[pos : pos + length]
            pos += length
            id_str = raw.decode("utf-8", errors="ignore")
        else:
            pos = _skip_field(payload, pos, wire_type)

    if not content:
        return None

    dmid = id_str or (str(dm_id) if dm_id is not None else None)
    video_time = progress_ms / 1000.0 if progress_ms is not None else None
    return DanmakuItem(
        content=content,
        video_time=video_time,
        send_time=ctime,
        dmid=dmid,
    )


def decode_dm_seg_reply(data: bytes) -> list[DanmakuItem]:
    """解析 DmSegMobileReply，返回普通弹幕条目。"""
    if not data:
        return []

    # 风控或错误时接口可能返回 JSON，而不是 Protobuf。
    stripped = data.lstrip()
    if stripped.startswith(b"{"):
        raise ProtobufDecodeError("分段接口返回 JSON 错误信息而非 Protobuf 数据")

    items: list[DanmakuItem] = []
    pos = 0

    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07

        if field_number == 1 and wire_type == 2:
            length, pos = _read_varint(data, pos)
            payload = data[pos : pos + length]
            pos += length
            item = _parse_danmaku_elem(payload)
            if item is not None:
                items.append(item)
        else:
            pos = _skip_field(data, pos, wire_type)

    return items


def decode_to_dicts(data: bytes) -> list[dict[str, Any]]:
    return [item.to_dict() for item in decode_dm_seg_reply(data)]
