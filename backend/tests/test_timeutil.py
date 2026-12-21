from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ValidationError

from app.core.timeutil import UtcDateTime, now_utc, parse_utc, set_demo_clock, to_utc_z


class M(BaseModel):
    t: UtcDateTime


def test_serialize_to_z():
    m = M(t="2026-12-21T01:00:00Z")
    assert m.model_dump(mode="json") == {"t": "2026-12-21T01:00:00Z"}
    assert m.model_dump_json() == '{"t":"2026-12-21T01:00:00Z"}'


def test_offset_input_converted_to_utc():
    m = M(t="2026-12-21T09:00:00+08:00")
    assert m.t == datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
    assert m.model_dump(mode="json")["t"] == "2026-12-21T01:00:00Z"


def test_microseconds_truncated():
    m = M(t="2026-12-21T01:00:00.987654Z")
    assert m.model_dump(mode="json")["t"] == "2026-12-21T01:00:00Z"


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-21T01:00:00",  # naive 字符串
        "2026-12-21",  # 仅日期 → naive
        datetime(2026, 12, 21, 1, 0, 0),  # naive datetime
        "",
        "not-a-time",
        12345,
    ],
)
def test_rejects_naive_and_invalid(value):
    with pytest.raises(ValidationError):
        M(t=value)


def test_aware_datetime_input_converted():
    m = M(t=datetime(2026, 12, 21, 9, 0, tzinfo=timezone(timedelta(hours=8))))
    assert m.model_dump(mode="json")["t"] == "2026-12-21T01:00:00Z"


def test_to_utc_z_and_parse_errors():
    assert (
        to_utc_z(datetime(2026, 12, 21, 1, 0, 0, 123456, tzinfo=timezone.utc))
        == "2026-12-21T01:00:00Z"
    )
    with pytest.raises(ValueError):
        to_utc_z(datetime(2026, 12, 21, 1, 0, 0))
    with pytest.raises(ValueError):
        parse_utc("")


def test_now_utc_demo_clock_and_real_clock():
    set_demo_clock("2026-12-21T01:00:00Z")
    try:
        assert to_utc_z(now_utc()) == "2026-12-21T01:00:00Z"
        set_demo_clock(None)
        real = now_utc()
        assert real.tzinfo is not None
        assert abs((real - datetime.now(timezone.utc)).total_seconds()) < 5
    finally:
        set_demo_clock(None)
