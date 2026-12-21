"""UTC 时间契约：解析、序列化与平台时钟。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BeforeValidator, PlainSerializer

UTC = timezone.utc

_DEMO_AS_OF: datetime | None = None


class TimeFormatError(ValueError):
    """时间值不符合 UTC 契约。"""


def to_utc_z(dt: datetime) -> str:
    """把带时区 datetime 转为 UTC 并序列化为 YYYY-MM-DDTHH:mm:ssZ（截断到秒）。"""
    if dt.tzinfo is None:
        raise TimeFormatError("时间必须带时区，不接受 naive 时间")
    return dt.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: Any) -> datetime:
    """解析带时区的 ISO 8601 为 UTC aware datetime；naive 时间报错；截断到秒。"""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise TimeFormatError("时间字符串不能为空")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise TimeFormatError(f"无法解析时间：{text!r}") from exc
    else:
        raise TimeFormatError("时间必须是 ISO 8601 字符串或 datetime")
    if dt.tzinfo is None:
        raise TimeFormatError("时间必须带时区（如 ...Z 或 +08:00），不接受 naive 时间")
    return dt.astimezone(UTC).replace(microsecond=0)


def _validate_utc(value: Any) -> datetime:
    return parse_utc(value)


UtcDateTime = Annotated[
    datetime,
    BeforeValidator(_validate_utc),
    PlainSerializer(lambda v: to_utc_z(v), return_type=str, when_used="json"),
]


def set_demo_clock(demo_as_of_utc: datetime | str | None) -> None:
    """设置演示时钟；传 None 恢复真实 UTC。"""
    global _DEMO_AS_OF
    _DEMO_AS_OF = parse_utc(demo_as_of_utc) if demo_as_of_utc is not None else None


def now_utc() -> datetime:
    """平台时钟：演示模式返回 demo_as_of_utc，否则真实 UTC（秒级）。"""
    if _DEMO_AS_OF is not None:
        return _DEMO_AS_OF
    return datetime.now(UTC).replace(microsecond=0)
