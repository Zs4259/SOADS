from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter

from app.contracts.alert import Alert
from app.core.alerts import collect_alerts, count_by_severity, filter_alerts, normalize_alerts
from app.core.module import Module, PlatformContext

from conftest import make_config

T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)


def alert_dict(**overrides) -> dict:
    data = dict(
        id="weather:rain-fade:ST-GZ:ANT-GZ-KA-01",
        module_id="weather",
        severity="warning",
        title="广州站 Ka 雨衰接近链路余量",
        description="未来3小时峰值雨衰约 9.9 dB，链路余量 6.0 dB（示例）。",
        raised_at_utc="2026-12-21T01:00:00Z",
        valid_from_utc="2026-12-21T01:00:00Z",
        valid_to_utc="2026-12-21T04:00:00Z",
        entities=[{"type": "station", "id": "ST-GZ"}],
        metrics={"peak_attenuation_db": 9.9, "margin_db": 6.0},
        sources=[{"name": "示例数据", "updated_at_utc": "2026-12-21T00:55:00Z", "stale": False}],
        deep_link="/m/weather?station_id=ST-GZ",
    )
    data.update(overrides)
    return data


def test_dedupe_keeps_latest_raised():
    old = alert_dict(raised_at_utc="2026-12-21T00:50:00Z", description="旧")
    new = alert_dict(raised_at_utc="2026-12-21T01:00:00Z", description="新")
    alerts = normalize_alerts([("weather", old), ("weather", new)], T0)
    assert len(alerts) == 1
    assert alerts[0].description == "新"
    assert alerts[0].raised_at_utc == T0


def test_validity_filter_half_open_and_future():
    active = alert_dict(id="a")
    expired = alert_dict(
        id="b",
        valid_from_utc="2026-12-20T00:00:00Z",
        valid_to_utc="2026-12-21T01:00:00Z",  # valid_to == now → 不包含
    )
    future = alert_dict(
        id="c",
        valid_from_utc="2026-12-21T01:00:01Z",
        valid_to_utc="2026-12-21T05:00:00Z",
    )
    alerts = normalize_alerts([("weather", active), ("weather", expired), ("weather", future)], T0)
    assert [a.id for a in alerts] == ["a"]


def test_sort_severity_then_raised_desc():
    entries = [
        ("weather", alert_dict(id="w-old", severity="warning", raised_at_utc="2026-12-21T00:30:00Z")),
        ("weather", alert_dict(id="c1", severity="critical", raised_at_utc="2026-12-21T00:10:00Z")),
        ("weather", alert_dict(id="i1", severity="info", raised_at_utc="2026-12-21T00:59:00Z")),
        ("weather", alert_dict(id="w-new", severity="warning", raised_at_utc="2026-12-21T00:50:00Z")),
        ("weather", alert_dict(id="watch1", severity="watch", raised_at_utc="2026-12-21T00:55:00Z")),
    ]
    alerts = normalize_alerts(entries, T0)
    assert [a.id for a in alerts] == ["c1", "w-new", "w-old", "watch1", "i1"]


def test_invalid_alerts_dropped():
    entries = [
        ("weather", alert_dict(id="ok")),
        ("weather", alert_dict(id="bad-sev", severity="fatal")),
        ("weather", alert_dict(id="bad-link", deep_link="/m/schedule?x=1")),
        ("weather", alert_dict(id="bad-window", valid_to_utc="2026-12-21T01:00:00Z")),
        ("weather", alert_dict(id="bad-metric", metrics={"x": float("nan")})),
        ("weather", alert_dict(id="bad-whitespace", deep_link="/m/weather/a b")),
        ("weather", alert_dict(id="naive-time", raised_at_utc="2026-12-21T01:00:00")),
        ("weather", alert_dict(id="bad-metric-str", metrics={"x": "9.9"})),
        ("weather", "not-an-alert"),
    ]
    alerts = normalize_alerts(entries, T0)
    assert [a.id for a in alerts] == ["ok"]


def test_alert_claiming_other_module_is_dropped():
    # 提供模块为 weather 但告警声称属于 someone-else（deep_link 也指向别的模块）→ 丢弃
    wrong_link = alert_dict(id="wrong", module_id="someone-else", deep_link="/m/someone-else?x=1")
    # 声称属于别的模块、deep_link 却指向 weather → 不符合 Alert 契约，同样丢弃
    mismatched = alert_dict(module_id="someone-else", deep_link="/m/weather?station_id=ST-GZ")
    alerts = normalize_alerts([("weather", wrong_link), ("weather", mismatched)], T0)
    assert alerts == []


def test_alert_with_blank_whitespace_link_dropped():
    # deep_link 带空白不合法
    from pydantic import ValidationError

    import pytest

    with pytest.raises(ValidationError):
        Alert.model_validate(alert_dict(deep_link="/m/weather /x"))


def test_alert_model_rejects_bad_values():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Alert.model_validate(alert_dict(valid_to_utc="2026-12-21T01:00:00Z"))
    with pytest.raises(ValidationError):
        Alert.model_validate(alert_dict(metrics={"x": float("inf")}))
    with pytest.raises(ValidationError):
        Alert.model_validate(alert_dict(deep_link="https://evil.example/m/weather"))


def make_module(module_id: str, alerts) -> Module:
    return Module(
        id=module_id,
        title=module_id,
        owner="T",
        version="0.1.0",
        router=APIRouter(),
        alerts=alerts,
    )


def test_collect_alerts_isolates_provider_failures(tmp_path):
    config = make_config(tmp_path)
    ctx = PlatformContext(now_utc=T0, demo_mode=True, config=config)

    def ok(ctx_):
        return [Alert.model_validate(alert_dict())]

    def boom(ctx_):
        raise RuntimeError("boom")

    def slow(ctx_):
        time.sleep(0.5)
        return [Alert.model_validate(alert_dict(id="late"))]

    def not_a_list(ctx_):
        return {"oops": True}

    modules = [
        make_module("weather", ok),
        make_module("boom", boom),
        make_module("slow", slow),
        make_module("weird", not_a_list),
        Module(id="noalerts", title="n", owner="T", version="0.1.0", router=APIRouter()),
    ]
    started = time.monotonic()
    alerts = collect_alerts(modules, ctx, timeout_s=0.05)
    assert time.monotonic() - started < 0.4
    assert [a.id for a in alerts] == ["weather:rain-fade:ST-GZ:ANT-GZ-KA-01"]


def test_counts_and_filter():
    a = Alert.model_validate(alert_dict(id="a", severity="critical"))
    b = Alert.model_validate(alert_dict(id="b", severity="watch", module_id="weather"))
    c = Alert.model_validate(
        alert_dict(id="c", severity="critical", module_id="orbit", deep_link="/m/orbit?x=1")
    )
    counts = count_by_severity([a, b, c])
    assert counts.model_dump() == {"info": 0, "watch": 1, "warning": 0, "critical": 2}
    assert [x.id for x in filter_alerts([a, b, c], module_id="weather")] == ["a", "b"]
    assert [x.id for x in filter_alerts([a, b, c], severity="critical")] == ["a", "c"]
    assert [x.id for x in filter_alerts([a, b, c], module_id="orbit", severity="watch")] == []
