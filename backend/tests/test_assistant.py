from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, SourceRef, TimeWindow
from app.contracts.platform import (
    AlertCounts,
    OverviewModule,
    OverviewResponse,
)
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.core.assistant import (
    MAX_CONTEXT_CHARS,
    build_brief,
    build_context,
    capabilities,
)

from conftest import DEMO_AS_OF, make_config

T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)


def make_summary(module_id: str, title: str, **overrides) -> SituationSummary:
    data = dict(
        module_id=module_id,
        module_title=title,
        status="ok",
        generated_at_utc=T0,
        as_of_utc=T0,
        window=TimeWindow(start_utc=T0, end_utc=T0 + timedelta(hours=72)),
        headline=f"{title}态势平稳（示例）",
        headline_severity="info",
        kpis=[KpiItem(key="k1", label="关键指标", value=7.7, unit="dB")],
        findings=[Finding(text="发现一（示例）", severity="watch")],
        recommendations=[Recommendation(text=f"{title}建议动作", priority="medium")],
        sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
    )
    data.update(overrides)
    return SituationSummary(**data)


def make_alert(alert_id: str, severity: str = "warning", **overrides) -> Alert:
    data = dict(
        id=alert_id,
        module_id="weather",
        severity=severity,
        title=f"告警 {alert_id}",
        description="描述含 0.25 dB 数值（示例）。",
        raised_at_utc=T0,
        valid_from_utc=T0,
        valid_to_utc=T0 + timedelta(hours=3),
        entities=[EntityRef(type="station", id="ST-GZ")],
        metrics={"peak_attenuation_db": 0.25},
        sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
        deep_link="/m/weather?station_id=ST-GZ",
    )
    data.update(overrides)
    return Alert(**data)


def make_snapshot(modules: list[OverviewModule], alerts: list[Alert] | None = None) -> OverviewResponse:
    alerts = alerts or []
    counts = {s: sum(1 for a in alerts if a.severity == s) for s in ("info", "watch", "warning", "critical")}
    return OverviewResponse(
        generated_at_utc=T0,
        as_of_utc=T0,
        modules=modules,
        alerts=alerts,
        alert_counts=AlertCounts(**counts),
    )


def test_capabilities_with_and_without_llm(tmp_path):
    cfg = make_config(tmp_path)
    caps = capabilities(cfg)
    assert caps.brief_available is True
    assert caps.llm_configured is False
    assert len(caps.suggested_prompts) >= 4
    assert caps.limitations

    cfg_llm = make_config(tmp_path, llm_base_url="http://llm.local/v1", llm_model="m")
    assert capabilities(cfg_llm).llm_configured is True
    # 只有 base_url 没有 model 不算已配置
    cfg_partial = make_config(tmp_path, llm_base_url="http://llm.local/v1", llm_model="")
    assert capabilities(cfg_partial).llm_configured is False


def test_brief_structure_and_content(tmp_path):
    weather = OverviewModule(
        module_id="weather",
        module_title="气象态势",
        status="ok",
        summary=make_summary("weather", "气象态势"),
    )
    orbit = OverviewModule(
        module_id="orbit",
        module_title="轨道预警",
        status="unavailable",
        summary=SituationSummary.unavailable(
            module_id="orbit", module_title="轨道预警", as_of_utc=T0, reason="尚无计算结果"
        ),
        error="尚无计算结果",
    )
    alerts = [
        make_alert("a-critical", "critical"),
        make_alert("a-warning", "warning"),
        make_alert("a-watch", "watch"),
    ]
    snapshot = make_snapshot([weather, orbit], alerts)
    cfg = make_config(tmp_path)
    response = build_brief(snapshot, cfg, T0)

    md = response.markdown
    assert response.mode == "rules"
    assert md.startswith("# 卫星运控态势简报（示例数据）\n")
    assert "数据截至 2026-12-21 01:00 UTC" in md
    # 一、总体态势
    assert "## 一、总体态势" in md
    assert "- 气象态势：气象态势态势平稳（示例）（关键指标 7.7 dB）" in md
    assert "- 轨道预警：模块暂不可用：尚无计算结果" in md
    # 二、关键风险：仅 warning/critical，最多 8；watch 不进风险
    risk_section = md.split("## 二、关键风险")[1].split("## 三、建议动作")[0]
    assert "[严重] 告警 a-critical" in risk_section
    assert "[警告] 告警 a-warning" in risk_section
    assert "a-watch" not in risk_section
    assert "有效期至 04:00 UTC" in risk_section
    assert "来源：示例数据" in risk_section
    # 三、建议动作
    assert "## 三、建议动作" in md
    assert "- 气象态势建议动作" in md
    # 四、数据说明
    assert "## 四、数据说明" in md
    assert "数据来源：示例数据（演示模式）" in md
    assert "模块 轨道预警 暂不可用：尚无计算结果" in md
    assert "本简报由规则模板生成，未使用大模型；仅用于辅助决策" in md
    assert response.sources and response.sources[0].name == "示例数据"
    assert response.as_of_utc == T0
    assert response.generated_at_utc == T0


def test_brief_does_not_invent_decimals(tmp_path):
    snapshot = make_snapshot(
        [OverviewModule(module_id="weather", module_title="气象态势", status="ok", summary=make_summary("weather", "气象态势"))],
        [make_alert("a1", "warning")],
    )
    cfg = make_config(tmp_path)
    md = build_brief(snapshot, cfg, T0).markdown
    input_decimals = set(re.findall(r"\d+\.\d+", snapshot.model_dump_json()))
    output_decimals = set(re.findall(r"\d+\.\d+", md))
    assert output_decimals
    assert output_decimals <= input_decimals
    # 未出现的编造数值
    assert "9.9" not in md
    assert "7.7" in md
    assert "0.25" not in md  # 告警 description 不进入规则版简报


def test_brief_no_risks_and_recommendation_priority_dedupe(tmp_path):
    s1 = make_summary(
        "weather",
        "气象态势",
        recommendations=[
            Recommendation(text="低优先级动作", priority="low"),
            Recommendation(text="重复动作", priority="medium"),
            Recommendation(text="高优先级动作", priority="high"),
        ],
    )
    s2 = make_summary(
        "schedule",
        "多星调度",
        recommendations=[
            Recommendation(text="重复动作", priority="high"),
            Recommendation(text="多星动作", priority="medium"),
        ],
    )
    snapshot = make_snapshot(
        [
            OverviewModule(module_id="weather", module_title="气象态势", status="ok", summary=s1),
            OverviewModule(module_id="schedule", module_title="多星调度", status="ok", summary=s2),
        ],
        [make_alert("info-only", "info")],
    )
    cfg = make_config(tmp_path)
    md = build_brief(snapshot, cfg, T0).markdown
    assert "当前无警告及以上级别的有效告警。" in md
    rec_section = md.split("## 三、建议动作")[1].split("## 四、数据说明")[0]
    lines = [line for line in rec_section.strip().splitlines() if line.startswith("- ")]
    assert lines[0] == "- 高优先级动作"
    assert lines[1] == "- 重复动作"
    assert lines.count("- 重复动作") == 1
    assert lines[-1] == "- 低优先级动作"


def test_brief_limits_alerts_to_eight_and_marks_degraded(tmp_path):
    alerts = [make_alert(f"w{i}", "warning") for i in range(12)]
    summary = make_summary("weather", "气象态势", status="degraded")
    snapshot = make_snapshot(
        [OverviewModule(module_id="weather", module_title="气象态势", status="degraded", summary=summary)],
        alerts,
    )
    md = build_brief(snapshot, make_config(tmp_path), T0).markdown
    risk_section = md.split("## 二、关键风险")[1].split("## 三、建议动作")[0]
    assert risk_section.count("- [警告]") == 8
    assert "气象态势（部分数据缺失）" in md
    assert "模块 气象态势 数据部分缺失" in md


def test_brief_non_demo_has_no_demo_markers(tmp_path):
    snapshot = make_snapshot(
        [OverviewModule(module_id="weather", module_title="气象态势", status="ok", summary=make_summary("weather", "气象态势"))]
    )
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None)
    md = build_brief(snapshot, cfg, T0).markdown
    assert md.startswith("# 卫星运控态势简报\n")
    assert "演示模式" not in md
    assert "（示例数据）" not in md.splitlines()[0]


def test_build_context_contains_summary_alerts_and_truncates(tmp_path):
    from app.contracts.artifact import ArtifactEnvelope
    from app.core.artifacts import ArtifactStore

    store = ArtifactStore(tmp_path / "artifacts", lambda mid: mid == "weather")
    store.write(
        "weather",
        "station_risk",
        {
            "title": "风险清单",
            "as_of_utc": T0,
            "summary": "两站受影响（示例）",
            "data": {"secret_big_table": "SHOULD_NOT_BE_IN_CONTEXT" * 10},
        },
    )
    alerts = [make_alert(f"a{i}") for i in range(25)]
    snapshot = make_snapshot(
        [
            OverviewModule(
                module_id="weather",
                module_title="气象态势",
                status="ok",
                summary=make_summary("weather", "气象态势"),
            )
        ],
        alerts,
    )
    context, modules = build_context(snapshot, store)
    assert modules == ["weather"]
    assert "气象态势态势平稳（示例）" in context
    assert "关键指标=7.7 dB" in context
    assert "<context>" not in context
    assert context.count("- [警告]") == 20
    assert "weather/station_risk" in context
    assert "风险清单" in context
    assert "SHOULD_NOT_BE_IN_CONTEXT" not in context
    assert len(context) <= MAX_CONTEXT_CHARS

    long_summary = make_summary("weather", "气象态势", notes="很长" * 10000)
    long_snapshot = make_snapshot(
        [OverviewModule(module_id="weather", module_title="气象态势", status="ok", summary=long_summary)]
    )
    long_context, _ = build_context(long_snapshot)
    assert len(long_context) <= MAX_CONTEXT_CHARS
    assert "上下文已截断" in long_context
