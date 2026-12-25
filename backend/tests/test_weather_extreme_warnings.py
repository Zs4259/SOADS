"""极端天气预警（NMC 来源过滤）：解析、地区/类型过滤、缓存与降级测试（不依赖外网）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.core.config import PlatformConfig
from app.main import create_app
from app.modules.weather import extreme_warnings as ew
from app.modules.weather import service as weather_service
from test_module_conventions import assert_json_contract

RAW = [
    {"alertid": "a1", "issuetime": "2026/12/25 11:28", "url": "/publish/alarm/a1.html",
     "title": "海南省气象台发布台风橙色预警信号"},
    {"alertid": "a2", "issuetime": "2026/12/25 10:00", "url": "/publish/alarm/a2.html",
     "title": "上海市浦东新区气象台发布暴雨黄色预警信号"},
    {"alertid": "a3", "issuetime": "2026/12/24 09:00", "url": "/publish/alarm/a3.html",
     "title": "黑龙江省佳木斯市桦川县气象台发布暴雪蓝色预警信号"},
    {"alertid": "a4", "issuetime": "2026/12/24 08:00", "url": "/publish/alarm/a4.html",
     "title": "新疆维吾尔自治区喀什地区莎车县气象台发布大风黄色预警信号"},
    # 关注地区内但非极端类型白名单 → 过滤
    {"alertid": "a5", "issuetime": "2026/12/25 09:00", "url": "/publish/alarm/a5.html",
     "title": "海南省气象台发布地质灾害橙色预警信号"},
    # 极端类型但不在关注地区 → 过滤
    {"alertid": "a6", "issuetime": "2026/12/25 09:00", "url": "/publish/alarm/a6.html",
     "title": "广东省广州市气象台发布暴雨红色预警信号"},
    # 非关注地区 + 非白名单 → 过滤
    {"alertid": "a7", "issuetime": "2026/12/25 09:00", "url": "/publish/alarm/a7.html",
     "title": "山西省阳泉市阳泉气象站发布大风蓝色预警信号"},
]


def _real_client(tmp_path):
    cfg = PlatformConfig(
        name="SOADS 运控辅助决策工作台", version="0.1.0", snapshot_ttl_s=30, refresh_seconds=30,
        default_module="weather", demo_mode=False, demo_as_of_utc=None,
        modules_enabled=["weather"], features={"assistant": True}, data_dir=tmp_path / "var",
    )
    return cfg, TestClient(create_app(cfg, dist_dir=tmp_path / "no_dist"))


def test_filter_items_by_region_and_types():
    cfg = weather_service.load_weather_config()
    items, excluded, region_counts = ew.filter_items(RAW, cfg)
    ids = [it["id"] for it in items]
    assert set(ids) == {"a1", "a2", "a3", "a4"}
    assert "a5" not in ids and "a6" not in ids and "a7" not in ids
    assert excluded == 3
    assert region_counts == {"kashgar": 1, "jiamusi": 1, "hainan": 1, "shanghai": 1}
    by_id = {it["id"]: it for it in items}
    assert by_id["a1"]["severity"] == "warning" and by_id["a1"]["matched_region_key"] == "hainan"
    assert by_id["a1"]["issued_at_utc"] == datetime(2026, 12, 25, 3, 28, tzinfo=timezone.utc)
    assert by_id["a1"]["source_url"] == "http://www.nmc.cn/publish/alarm/a1.html"
    assert by_id["a2"]["alert_type"] == "暴雨" and by_id["a2"]["matched_region_name"] == "海事/上海"
    assert by_id["a3"]["severity"] == "info" and by_id["a3"]["alert_type"] == "暴雪"
    assert by_id["a4"]["matched_region_key"] == "kashgar"
    # 严重级别优先排序：warning 在前，再按时间
    assert [it["id"] for it in items][:1] == ["a1"]


def test_demo_extreme_warnings_contract(client):
    r = client.get("/api/v1/weather/extreme-warnings")
    assert r.status_code == 200, r.text
    data = r.json()
    assert_json_contract(data, "/weather/extreme-warnings")
    assert data["demo_mode"] is True and data["stale"] is False
    assert data["total"] == 4 and data["source_total"] == 6 and data["excluded_count"] == 2
    assert len(data["items"]) == 4 and len(data["kpis"]) == 4
    assert [r["key"] for r in data["regions"]] == ["kashgar", "jiamusi", "hainan", "shanghai"]
    titles = " ".join(it["title"] for it in data["items"])
    assert "台风" in titles and "暴雨" in titles and "暴雪" in titles and "大风" in titles
    assert "广州" not in titles and "雅安" not in titles
    assert data["sources"][0]["name"] == "示例数据"
    assert data["notes"] and "示例数据" in data["notes"]
    r2 = client.post("/api/v1/weather/extreme-warnings/refresh")
    assert r2.status_code == 200 and r2.json()["demo_mode"] is True


def test_real_extreme_warnings_cache_refresh_and_fallback(tmp_path, monkeypatch):
    cfg, client = _real_client(tmp_path)
    calls: list[int] = []

    def fake_fetch(c):
        calls.append(1)
        return list(RAW)

    monkeypatch.setattr(ew, "fetch_nmc_raw", fake_fetch)
    r = client.get("/api/v1/weather/extreme-warnings")
    assert r.status_code == 200, r.text
    data = r.json()
    assert_json_contract(data, "/weather/extreme-warnings")
    assert data["demo_mode"] is False and data["stale"] is False
    assert data["total"] == 4 and data["source_total"] == 7 and data["excluded_count"] == 3
    assert data["warning_count"] == 1 and data["watch_count"] == 2 and data["info_count"] == 1
    assert calls == [1]
    # 命中缓存，不重复请求
    assert client.get("/api/v1/weather/extreme-warnings").status_code == 200
    assert calls == [1]
    # 强制刷新重新抓取
    assert client.post("/api/v1/weather/extreme-warnings/refresh").status_code == 200
    assert calls == [1, 1]
    # 上游失败 + 强制刷新：回退缓存并标 stale
    def _down(c):
        raise RuntimeError("down")

    monkeypatch.setattr(ew, "fetch_nmc_raw", _down)
    rs = client.post("/api/v1/weather/extreme-warnings/refresh")
    assert rs.status_code == 200, rs.text
    assert rs.json()["stale"] is True and rs.json()["total"] == 4
    assert (tmp_path / "var" / "weather" / "extreme_warnings_cache.json").is_file()

    # 无缓存 + 上游失败 → ProblemDetails（502）；超时 → 504
    cfg2, client2 = _real_client(tmp_path / "fresh")
    monkeypatch.setattr(ew, "fetch_nmc_raw", _down)
    rb = client2.get("/api/v1/weather/extreme-warnings")
    assert rb.status_code == 502 and rb.json()["code"] == "UPSTREAM_ERROR"

    def _timeout(c):
        import httpx
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(ew, "fetch_nmc_raw", _timeout)
    rt = client2.get("/api/v1/weather/extreme-warnings")
    assert rt.status_code == 504 and rt.json()["code"] == "UPSTREAM_TIMEOUT"
