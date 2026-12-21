from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter

from app.contracts.common import KpiItem, SourceRef, TimeWindow
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.core.artifacts import ArtifactStore
from app.core.module import Module, PlatformContext
from app.core.summary import collect_summaries

from conftest import DEMO_AS_OF, make_config

T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)


def make_module(module_id: str, summary=None, alerts=None, health=None) -> Module:
    return Module(
        id=module_id,
        title=f"模块{module_id}",
        owner="T",
        version="0.1.0",
        router=APIRouter(),
        summary=summary,
        alerts=alerts,
        health=health,
    )


def make_summary(module_id: str = "weather", **overrides) -> SituationSummary:
    data = dict(
        module_id=module_id,
        module_title="气象态势",
        status="ok",
        generated_at_utc=T0,
        as_of_utc=T0,
        window=TimeWindow(start_utc=T0, end_utc=T0 + timedelta(hours=72)),
        headline="未来72小时广州站 Ka 雨衰风险最高（示例）",
        headline_severity="warning",
        kpis=[KpiItem(key="max_attenuation", label="最大雨衰", value=9.9, unit="dB")],
        findings=[Finding(text="峰值约 9.9 dB（示例）", severity="critical")],
        recommendations=[Recommendation(text="准备备份链路。", priority="high")],
        sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
    )
    data.update(overrides)
    return SituationSummary(**data)


def make_ctx(tmp_path, now=T0) -> PlatformContext:
    config = make_config(tmp_path)
    return PlatformContext(now_utc=now, demo_mode=True, config=config)


def test_summary_ok_normalizes_module_identity_and_writes_artifact(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts", lambda mid: mid in {"weather", "other"})

    def provider(ctx):
        return make_summary(module_id="wrong", module_title="错误标题")

    modules = [make_module("weather", summary=provider)]
    entries = collect_summaries(modules, make_ctx(tmp_path), timeout_s=1.0, artifacts=store)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.status == "ok"
    assert entry.error is None
    assert entry.module_id == "weather"
    assert entry.module_title == "模块weather"
    assert entry.summary.module_id == "weather"
    assert entry.summary.module_title == "模块weather"

    summary_file = tmp_path / "artifacts" / "weather" / "summary.json"
    assert summary_file.is_file()
    saved = json.loads(summary_file.read_text(encoding="utf-8"))
    assert saved["module_id"] == "weather"
    assert saved["headline"].startswith("未来72小时")
    assert saved["as_of_utc"] == DEMO_AS_OF


def test_summary_provider_exception_falls_back_to_unavailable(tmp_path):
    def boom(ctx):
        raise RuntimeError("boom")

    entries = collect_summaries(
        [make_module("broken", summary=boom)], make_ctx(tmp_path), timeout_s=1.0
    )
    entry = entries[0]
    assert entry.status == "unavailable"
    assert entry.summary.status == "unavailable"
    assert entry.summary.headline.startswith("模块暂不可用：")
    assert entry.summary.kpis == []
    assert entry.error is not None and "RuntimeError" in entry.error


def test_summary_provider_timeout_falls_back_to_unavailable(tmp_path):
    def slow(ctx):
        time.sleep(0.5)
        return make_summary()

    started = time.monotonic()
    entries = collect_summaries(
        [make_module("slow", summary=slow)], make_ctx(tmp_path), timeout_s=0.05
    )
    assert time.monotonic() - started < 0.4
    entry = entries[0]
    assert entry.status == "unavailable"
    assert "超时" in (entry.error or "")


def test_missing_summary_provider_and_invalid_summary(tmp_path):
    def invalid(ctx):
        return {"module_id": "bad", "status": "ok"}  # 缺字段，不符合契约

    modules = [
        make_module("nosummary"),
        make_module("bad", summary=invalid),
    ]
    entries = collect_summaries(modules, make_ctx(tmp_path), timeout_s=1.0)
    assert entries[0].status == "unavailable"
    assert entries[0].error == "模块未提供摘要"
    assert entries[1].status == "unavailable"
    assert entries[1].error == "摘要不符合契约"


def test_summary_returning_dict_is_validated(tmp_path):
    def as_dict(ctx):
        return make_summary().model_dump(mode="python")

    entries = collect_summaries(
        [make_module("weather", summary=as_dict)], make_ctx(tmp_path), timeout_s=1.0
    )
    assert entries[0].status == "ok"
    assert entries[0].summary.headline.startswith("未来72小时")


def test_module_self_unavailable_error_uses_notes(tmp_path):
    def unavailable(ctx):
        return SituationSummary.unavailable(
            module_id="weather", module_title="气象态势", as_of_utc=T0, reason="尚无计算结果"
        )

    entries = collect_summaries(
        [make_module("weather", summary=unavailable)], make_ctx(tmp_path), timeout_s=1.0
    )
    entry = entries[0]
    assert entry.status == "unavailable"
    assert entry.error == "尚无计算结果"
    assert entry.summary.headline == "模块暂不可用：尚无计算结果"


def test_demo_summary_in_ctx(tmp_path):
    # 避免未使用导入告警：确认 make_summary 默认值稳定
    assert make_summary().window is not None
