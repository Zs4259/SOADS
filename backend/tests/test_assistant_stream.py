"""AI 助手流式/混合简报/意图路由测试：假 LLM（SSE 流式）代替 Ollama。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.core.assistant as assistant_mod
from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, SourceRef, TimeWindow
from app.contracts.platform import AlertCounts, OverviewModule, OverviewResponse
from app.contracts.summary import SituationSummary
from app.core.artifacts import ArtifactStore
from app.core.assistant import (
    BriefStreamParser,
    ThinkStreamFilter,
    build_context,
    route_intent,
    strip_think,
)
from app.main import create_app

from conftest import make_config

T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
SECRET_KEY = "sk-stream-secret-456"


def llm_config(tmp_path, **overrides):
    data = dict(
        llm_base_url="http://127.0.0.1:11434/v1",
        llm_model="qwen3:4b",
        llm_api_key=SECRET_KEY,
        llm_timeout_s=120.0,
    )
    data.update(overrides)
    return make_config(tmp_path, **data)


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        event = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events


def sse_lines(*contents: str) -> list[str]:
    lines = []
    for text in contents:
        chunk = {"choices": [{"delta": {"content": text}}]}
        lines.append(f"data: {json.dumps(chunk, ensure_ascii=False)}")
    lines.append("data: [DONE]")
    return lines


class FakeStreamResp:
    def __init__(self, status_code: int, lines: list[str]):
        self.status_code = status_code
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self):
        return iter(self._lines)


def install_fake_stream(monkeypatch, behavior):
    """behavior(url, json, headers) -> (status_code, lines)."""
    calls: list[dict] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            calls.append({"init": kwargs})

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, json=None, headers=None):
            calls.append({"url": url, "json": json, "headers": headers})
            status, lines = behavior(url, json, headers)
            return FakeStreamResp(status, lines)

    monkeypatch.setattr(assistant_mod.httpx, "Client", FakeClient)
    return calls


def test_route_intent_rules():
    assert route_intent("未来24小时哪个地面站受雨衰影响最大？") == ("weather", ["weather"])
    assert route_intent("哪些卫星存在高风险接近事件？") == ("orbit", ["orbit"])
    assert route_intent("空间天气怎么样") == ("orbit", ["orbit"])
    assert route_intent("多星调度任务安排") == ("schedule", ["schedule"])
    assert route_intent("生成今日运控态势简报") == ("briefing", None)
    assert route_intent("当前最严重的告警有哪些？") == ("general", None)


def test_strip_think_and_stream_filter():
    assert strip_think("<think>推理过程</think>结论：海事站 1.1 dB") == "结论：海事站 1.1 dB"
    assert strip_think("<think>未闭合的推理 结论") == ""

    filt = ThinkStreamFilter()
    out = [
        filt.feed("<thi"),
        filt.feed("nk>先想一想"),
        filt.feed("再想</th"),
        filt.feed("ink>结论"),
        filt.feed("如下"),
        filt.flush(),
    ]
    assert "".join(out) == "结论如下"
    assert "想" not in "".join(out)


def test_brief_parser_streams_two_sections():
    parser = BriefStreamParser()
    events: list[tuple[str, str]] = []
    text = "【重点分析】\n海事站雨衰 1.1 dB（04:00 UTC）。\n【处置建议】\n关注海事站 Ka 链路。"
    for i in range(0, len(text), 3):
        events += parser.feed(text[i : i + 3])
    events += parser.flush()
    analysis_parts: list[str] = []
    advice_parts: list[str] = []
    starts = 0
    for kind, text in events:
        if kind == "advice_start":
            starts += 1
        elif starts == 0:
            analysis_parts.append(text)
        else:
            advice_parts.append(text)
    assert "海事站雨衰 1.1 dB" in "".join(analysis_parts)
    assert "关注海事站 Ka 链路" in "".join(advice_parts)
    assert "【处置建议】" not in "".join(t for _, t in events)
    assert starts == 1


def test_chat_stream_api_deltas_and_done(tmp_path, monkeypatch):
    calls = install_fake_stream(
        monkeypatch,
        lambda url, json, headers: (
            200,
            sse_lines("<think>内部推理</think>", "海事站最大", "（1.10 dB，04:00 UTC）。"),
        ),
    )
    cfg = llm_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)

    resp = client.post(
        "/api/v1/platform/assistant/chat/stream",
        json={"question": "未来24小时哪个地面站受雨衰影响最大？"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    kinds = [e for e, _ in events]
    assert "status" in kinds and "delta" in kinds and "done" in kinds
    deltas = "".join(p["text"] for e, p in events if e == "delta")
    assert deltas == "海事站最大（1.10 dB，04:00 UTC）。"
    assert "内部推理" not in deltas
    done = [p for e, p in events if e == "done"][0]
    assert done["mode"] == "llm"
    assert done["answer_markdown"] == "海事站最大（1.10 dB，04:00 UTC）。"
    assert done["context_modules"] == ["weather"]
    assert done["as_of_utc"] == "2026-12-21T01:00:00Z"

    call = [c for c in calls if "url" in c][0]
    assert call["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {SECRET_KEY}"
    init = [c for c in calls if "init" in c][0]["init"]
    assert init["trust_env"] is False
    payload = call["json"]
    assert payload["model"] == "qwen3:4b"
    assert payload["stream"] is True
    assert payload["temperature"] == 0.3
    assert payload["think"] is False
    assert payload["max_tokens"] == 360
    system_msg = payload["messages"][0]["content"]
    assert "雨衰余量、G/T、EIRP、可用度、过顶" in system_msg
    user_msg = payload["messages"][1]["content"]
    assert "回答格式示例" in user_msg
    assert "<context>" in user_msg
    assert "气象态势" in user_msg
    assert "轨道预警" not in user_msg
    assert "未来24小时哪个地面站受雨衰影响最大？" in user_msg


def test_chat_stream_unconfigured_503(tmp_path):
    cfg = make_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.post("/api/v1/platform/assistant/chat/stream", json={"question": "哪个站雨衰最大？"})
    assert resp.status_code == 503
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "LLM_NOT_CONFIGURED"


def test_chat_stream_validates_question(tmp_path):
    cfg = llm_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.post("/api/v1/platform/assistant/chat/stream", json={"question": "   "})
    assert resp.status_code == 422


def test_chat_stream_error_event_retries_once(tmp_path, monkeypatch):
    calls = install_fake_stream(monkeypatch, lambda url, json, headers: (500, []))
    cfg = llm_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.post("/api/v1/platform/assistant/chat/stream", json={"question": "哪个站雨衰最大？"})
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    errors = [p for e, p in events if e == "error"]
    assert errors and errors[0]["code"] == "LLM_UPSTREAM_ERROR"
    assert errors[0]["status"] == 502
    assert errors[0]["retryable"] is True
    assert SECRET_KEY not in resp.text
    assert len([c for c in calls if "url" in c]) == 2


def test_brief_stream_hybrid(tmp_path, monkeypatch):
    calls = install_fake_stream(
        monkeypatch,
        lambda url, json, headers: (
            200,
            sse_lines(
                "【重点分析】\n海南站阵风 18.6 m/s 最大。\n",
                "【处置建议】\n关注海南站天线防风。",
            ),
        ),
    )
    cfg = llm_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)

    resp = client.post("/api/v1/platform/assistant/brief/stream")
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    deltas = "".join(p["text"] for e, p in events if e == "delta")
    for heading in ("## 一、总体态势", "## 二、关键风险", "## 三、重点分析（AI 生成）", "## 四、处置建议（AI 生成）", "## 五、数据说明"):
        assert heading in deltas
    assert "海南站阵风 18.6 m/s 最大。" in deltas
    assert "关注海南站天线防风。" in deltas
    assert "【重点分析】" not in deltas and "【处置建议】" not in deltas
    done = [p for e, p in events if e == "done"][0]
    assert done["mode"] == "hybrid"
    assert done["markdown"] == deltas
    assert "本地大模型（qwen3:4b）" in done["markdown"]
    assert "规则模板生成" in done["markdown"]

    call = [c for c in calls if "url" in c][0]
    payload = call["json"]
    assert payload["temperature"] == 0.2
    assert payload["max_tokens"] == 420
    assert payload["stream"] is True
    assert "【重点分析】" in payload["messages"][0]["content"]
    user_msg = payload["messages"][1]["content"]
    assert "以下是本次运控数据（JSON）" in user_msg
    # 站级产物数据（含未来 24h Ka 雨衰峰值）进入简报数据 JSON
    assert "forecast_max_rain_fade_db" in user_msg
    assert '"module_id":"weather"' in user_msg


def test_brief_stream_rules_when_unconfigured(tmp_path):
    cfg = make_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.post("/api/v1/platform/assistant/brief/stream")
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    done = [p for e, p in events if e == "done"][0]
    assert done["mode"] == "rules"
    deltas = "".join(p["text"] for e, p in events if e == "delta")
    assert deltas == done["markdown"]
    assert "未使用大模型" in done["markdown"]


def test_brief_stream_error_event(tmp_path, monkeypatch):
    install_fake_stream(monkeypatch, lambda url, json, headers: (503, []))
    cfg = llm_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.post("/api/v1/platform/assistant/brief/stream")
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    assert any(e == "error" and p["code"] == "LLM_UPSTREAM_ERROR" for e, p in events)
    assert not any(e == "done" for e, _ in events)


def test_build_context_module_filter_and_artifact_data(tmp_path):
    from app.contracts.artifact import ArtifactEnvelope

    store = ArtifactStore(tmp_path / "artifacts", lambda mid: mid in ("weather", "orbit"))
    store.write(
        "weather",
        "station_risk",
        {
            "title": "站点气象风险清单",
            "as_of_utc": T0,
            "summary": "海事站雨衰 1.1 dB（示例）",
            "data": {"items": [{"station_id": "ST-HS", "forecast_max_rain_fade_db": 1.101}]},
        },
    )
    store.write(
        "weather",
        "big_table",
        {
            "title": "大表",
            "as_of_utc": T0,
            "summary": "不应进入上下文的大表",
            "data": {"rows": ["x" * 4000]},
        },
    )
    summary = SituationSummary(
        module_id="weather",
        module_title="气象态势",
        status="ok",
        generated_at_utc=T0,
        as_of_utc=T0,
        window=TimeWindow(start_utc=T0, end_utc=T0 + timedelta(hours=24)),
        headline="海事站雨衰最大",
        headline_severity="info",
        kpis=[KpiItem(key="max", label="最大雨衰", value=1.1, unit="dB")],
        sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
    )
    orbit_summary = summary.model_copy(update={"module_id": "orbit", "module_title": "轨道预警", "headline": "轨道事件"})
    alerts = [
        Alert(
            id="weather:1",
            module_id="weather",
            severity="watch",
            title="气象告警",
            description="描述",
            raised_at_utc=T0,
            valid_from_utc=T0,
            valid_to_utc=T0 + timedelta(hours=1),
            entities=[EntityRef(type="station", id="ST-HS")],
            sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
            deep_link="/m/weather?station_id=ST-HS",
        ),
        Alert(
            id="orbit:1",
            module_id="orbit",
            severity="info",
            title="轨道告警",
            description="描述",
            raised_at_utc=T0,
            valid_from_utc=T0,
            valid_to_utc=T0 + timedelta(hours=1),
            entities=[],
            sources=[SourceRef(name="示例数据", updated_at_utc=T0)],
            deep_link="/m/orbit",
        ),
    ]
    snapshot = OverviewResponse(
        generated_at_utc=T0,
        as_of_utc=T0,
        modules=[
            OverviewModule(module_id="weather", module_title="气象态势", status="ok", summary=summary),
            OverviewModule(module_id="orbit", module_title="轨道预警", status="ok", summary=orbit_summary),
        ],
        alerts=alerts,
        alert_counts=AlertCounts(watch=1, info=1),
    )
    context, modules = build_context(snapshot, store, module_ids=["weather"], include_artifact_data=True)
    assert modules == ["weather"]
    assert "气象态势" in context
    assert "轨道预警" not in context
    assert "气象告警" in context
    assert "轨道告警" not in context
    assert "forecast_max_rain_fade_db" in context
    assert "big_table" in context  # 索引有标题摘要
    assert "x" * 200 not in context  # 大表 data（> 2048 字符）不进入上下文

    # 默认保持旧行为：不含产物 data
    default_context, _ = build_context(snapshot, store)
    assert "forecast_max_rain_fade_db" not in default_context


def test_weather_artifact_refreshes_with_rain_fade(tmp_path):
    cfg = make_config(tmp_path)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    weather_dir = tmp_path / "var" / "artifacts" / "weather"
    weather_dir.mkdir(parents=True, exist_ok=True)
    stale = weather_dir / "station_risk.json"
    stale.write_text(json.dumps({"title": "旧示例", "as_of_utc": "2020-01-01T00:00:00Z"}), encoding="utf-8")

    resp = client.get("/api/v1/weather/overview")
    assert resp.status_code == 200
    body = json.loads(stale.read_text(encoding="utf-8"))
    assert body["as_of_utc"] == "2026-12-21T01:00:00Z"
    assert body["data"]["rain_fade_frequency_ghz"] == 30.0
    assert body["data"]["forecast_window_hours"] == 24
    items = body["data"]["items"]
    assert len(items) == 4
    for item in items:
        assert "forecast_max_rain_fade_db" in item
        assert "forecast_max_rain_fade_at_utc" in item
    assert any((item["forecast_max_rain_fade_db"] or 0) > 0 for item in items)
