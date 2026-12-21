from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.contracts.artifact import ArtifactEnvelope
from app.core import artifacts as artifacts_module
from app.core.artifacts import ArtifactStore
from app.core.errors import AppError
from app.core.timeutil import set_demo_clock

T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
ISO_Z = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


def make_store(tmp_path) -> ArtifactStore:
    return ArtifactStore(tmp_path / "artifacts", lambda mid: mid == "weather")


def payload(**overrides) -> dict:
    data = {
        "title": "站点风险清单（示例）",
        "as_of_utc": "2026-12-21T01:00:00Z",
        "summary": "示例摘要",
        "data": {"items": [1, 2, 3]},
        "sources": [{"name": "示例数据", "updated_at_utc": "2026-12-21T01:00:00Z"}],
    }
    data.update(overrides)
    return data


def test_write_fills_metadata_and_read_roundtrip(tmp_path):
    import json
    import re

    set_demo_clock("2026-12-21T01:00:00Z")
    store = make_store(tmp_path)
    envelope = store.write("weather", "station_risk", payload())
    assert envelope.module_id == "weather"
    assert envelope.name == "station_risk"
    assert envelope.model_dump(mode="json")["generated_at_utc"] == "2026-12-21T01:00:00Z"
    assert re.match(ISO_Z, json.loads((tmp_path / "artifacts/weather/station_risk.json").read_text(encoding="utf-8"))["generated_at_utc"])
    assert store.read("weather", "station_risk")["data"] == {"items": [1, 2, 3]}
    assert store.list_names("weather") == ["station_risk"]
    assert list((tmp_path / "artifacts/weather").glob("*.tmp")) == []


def test_overwrite_is_atomic_and_valid_json(tmp_path):
    import json

    store = make_store(tmp_path)
    store.write("weather", "risk", payload(summary="第一版"))
    store.write("weather", "risk", payload(summary="第二版"))
    saved = json.loads((tmp_path / "artifacts/weather/risk.json").read_text(encoding="utf-8"))
    assert saved["summary"] == "第二版"
    assert list((tmp_path / "artifacts/weather").glob("*.tmp")) == []


def test_envelope_input_validated_for_consistency(tmp_path):
    store = make_store(tmp_path)
    good = ArtifactEnvelope(
        module_id="weather", name="risk", title="标题", as_of_utc=T0, summary="s", data={}
    )
    written = store.write("weather", "risk", good)
    assert written.generated_at_utc is not None

    with pytest.raises(AppError) as exc:
        store.write("weather", "risk", good.model_copy(update={"module_id": "orbit"}))
    assert exc.value.code == "BAD_REQUEST"
    with pytest.raises(AppError):
        store.write("weather", "other", good)


@pytest.mark.parametrize(
    "bad_name",
    ["", "Bad", "a-b", "a/b", "..", "../x", "a" * 65, "summary", "名字"],
)
def test_rejects_invalid_names(tmp_path, bad_name):
    store = make_store(tmp_path)
    with pytest.raises(AppError) as exc:
        store.write("weather", bad_name, payload())
    assert exc.value.code == "BAD_REQUEST"
    with pytest.raises(AppError) as exc2:
        store.read("weather", bad_name)
    if bad_name == "summary":
        # summary 允许读取（由底座保留写入），但此时尚未生成 → 404
        assert exc2.value.code == "NOT_FOUND"
    else:
        assert exc2.value.code == "BAD_REQUEST"


def test_rejects_unknown_module_and_missing_artifact(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(AppError) as exc:
        store.write("orbit", "risk", payload())
    assert exc.value.status == 404 and exc.value.code == "NOT_FOUND"
    with pytest.raises(AppError) as exc2:
        store.read("orbit", "risk")
    assert exc2.value.status == 404
    with pytest.raises(AppError):
        store.list_names("orbit")
    with pytest.raises(AppError) as exc3:
        store.read("weather", "missing")
    assert exc3.value.status == 404


def test_path_escape_rejected_even_if_validator_bypassed(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts", lambda _: True)
    with pytest.raises(AppError) as exc:
        store.read("..", "secret")
    assert exc.value.code == "BAD_REQUEST"
    with pytest.raises(AppError):
        store.read("weather", "../secret")


def test_rejects_nan_and_invalid_payload(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(AppError) as exc:
        store.write("weather", "risk", payload(data={"x": float("nan")}))
    assert exc.value.code == "BAD_REQUEST"
    with pytest.raises(AppError):
        store.write("weather", "risk", payload(data={"x": float("inf")}))
    with pytest.raises(AppError) as exc2:
        store.write("weather", "risk", {"summary": "缺字段"})
    assert exc2.value.code == "BAD_REQUEST"
    with pytest.raises(AppError):
        store.write("weather", "risk", "not-dict")  # type: ignore[arg-type]
    assert store.list_names("weather") == []


def test_summary_write_read_and_index(tmp_path):
    from app.contracts.summary import SituationSummary

    store = make_store(tmp_path)
    summary = SituationSummary.unavailable(
        module_id="weather", module_title="气象态势", as_of_utc=T0, reason="测试"
    )
    store.write_summary("weather", summary)
    assert "summary" in store.list_names("weather")
    loaded = store.read("weather", "summary")
    assert loaded["status"] == "unavailable"
    # 模块不得占用 summary 名称
    with pytest.raises(AppError):
        store.write("weather", "summary", payload())

    # 产物索引排除 summary 且不含 data 大表
    store.write("weather", "station_risk", payload(data={"big": "x" * 100}))
    index = store.list_index("weather")
    assert len(index) == 1
    item = index[0]
    assert item["name"] == "station_risk"
    assert set(item.keys()) == {"module_id", "name", "title", "summary", "as_of_utc"}
    assert "data" not in item


def test_module_proxy_delegates_to_current_store(tmp_path):
    store = make_store(tmp_path)
    artifacts_module.set_artifact_store(store)
    written = artifacts_module.artifact_store.write("weather", "risk", payload())
    assert written.name == "risk"
    assert artifacts_module.artifact_store.read("weather", "risk")["title"] == "站点风险清单（示例）"
    assert artifacts_module.artifact_store.list_names("weather") == ["risk"]
    assert len(artifacts_module.artifact_store.list_index("weather")) == 1
