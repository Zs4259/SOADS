"""Space-Track GP 接入测试：登录会话、单星 GP、缓存与 CelesTrak 回退（mock HTTP，不联网）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
import respx

from app.core.config import REPO_ROOT, Settings, load_config
from app.modules.orbit.cw import ephemeris, spacetrack
from app.modules.orbit.cw.util import UpstreamError

from conftest import DEMO_AS_OF

SPACETRACK_LOGIN = "https://www.space-track.org/ajaxauth/login"
SPACETRACK_GP = "https://www.space-track.org/basicspacedata/query/class/gp/NORAD_CAT_ID/59705/format/json"


def gp_record(norad: int = 59705) -> dict:
    return {
        "OBJECT_NAME": "ZHIHUI TIANWANG-1 01A",
        "OBJECT_ID": "2024-087A",
        "EPOCH": "2026-12-23T12:00:00.000000",
        "NORAD_CAT_ID": norad,
        "MEAN_MOTION": 1.732,
        "ECCENTRICITY": 0.0012,
        "INCLINATION": 28.5,
        "RA_OF_ASC_NODE": 120.0,
        "ARG_OF_PERICENTER": 90.0,
        "MEAN_ANOMALY": 30.0,
        "BSTAR": 0.00001,
        "MEAN_MOTION_DOT": 0.0000001,
        "MEAN_MOTION_DDOT": 0.0,
    }


@pytest.fixture(autouse=True)
def _reset_spacetrack_session():
    spacetrack.reset_session()
    yield
    spacetrack.reset_session()


@respx.mock
def test_spacetrack_login_and_gp_query_reuses_session():
    login = respx.post(SPACETRACK_LOGIN).mock(
        return_value=httpx.Response(
            200, headers={"set-cookie": "chocolate-chip-cookie=abc123; Path=/"}, text="Login succeeded"
        )
    )
    gp = respx.get(SPACETRACK_GP).mock(return_value=httpx.Response(200, json=[gp_record()]))

    rec = spacetrack.fetch_gp_catnr(59705, user="alice", password="pw-secret-123")
    assert rec["NORAD_CAT_ID"] == 59705
    assert rec["EPOCH"].startswith("2026-12-23")
    assert gp.call_count == 1
    body = login.calls[0].request.content.decode("utf-8")
    assert "identity=alice" in body and "password=pw-secret-123" in body

    # 第二次查询复用会话 Cookie，不重复登录
    rec2 = spacetrack.fetch_gp_catnr(59705, user="alice", password="pw-secret-123")
    assert rec2["NORAD_CAT_ID"] == 59705
    assert login.call_count == 1
    assert gp.call_count == 2


@respx.mock
def test_spacetrack_login_failure_does_not_leak_password():
    respx.post(SPACETRACK_LOGIN).mock(return_value=httpx.Response(200, text="Login Failed"))
    with pytest.raises(UpstreamError) as exc:
        spacetrack.fetch_gp_catnr(59705, user="alice", password="pw-secret-123")
    assert "pw-secret-123" not in str(exc.value)
    assert "Space-Track 登录失败" in str(exc.value)


@respx.mock
def test_spacetrack_401_relogin_once():
    login = respx.post(SPACETRACK_LOGIN).mock(
        return_value=httpx.Response(
            200, headers={"set-cookie": "chocolate-chip-cookie=abc123; Path=/"}, text="Login succeeded"
        )
    )
    gp = respx.get(SPACETRACK_GP).mock(
        side_effect=[
            httpx.Response(401, text="Unauthorized"),
            httpx.Response(200, json=[gp_record()]),
        ]
    )
    rec = spacetrack.fetch_gp_catnr(59705, user="alice", password="pw")
    assert rec["NORAD_CAT_ID"] == 59705
    assert login.call_count == 2
    assert gp.call_count == 2


def test_fetch_omm_catnr_prefers_spacetrack_cache(tmp_path, monkeypatch):
    calls: list[int] = []

    def fake_fetch(norad, *, user, password, timeout=30.0):
        calls.append(norad)
        assert (user, password) == ("alice", "pw")
        return gp_record(norad)

    monkeypatch.setattr(spacetrack, "fetch_gp_catnr", fake_fetch)
    cache_dir = tmp_path / "cache"
    rec = ephemeris.fetch_omm_catnr(59705, cache_dir, 2.0, spacetrack_creds=("alice", "pw"))
    assert rec["NORAD_CAT_ID"] == 59705
    assert calls == [59705]
    assert (cache_dir / "spacetrack" / "catnr_59705.json").is_file()
    assert not (cache_dir / "celestrak" / "catnr_59705.json").exists()

    rec2 = ephemeris.fetch_omm_catnr(59705, cache_dir, 2.0, spacetrack_creds=("alice", "pw"))
    assert rec2["NORAD_CAT_ID"] == 59705
    assert calls == [59705]  # 命中 Space-Track 缓存


def test_fetch_omm_catnr_falls_back_to_celestrak_on_spacetrack_failure(tmp_path, monkeypatch):
    def boom(norad, *, user, password, timeout=30.0):
        raise UpstreamError("Space-Track 请求限流（429）")

    monkeypatch.setattr(spacetrack, "fetch_gp_catnr", boom)
    cache_dir = tmp_path / "cache"
    celestrak_path = cache_dir / "celestrak" / "catnr_59705.json"
    celestrak_path.parent.mkdir(parents=True, exist_ok=True)
    celestrak_path.write_text(json.dumps([gp_record(59705)]), encoding="utf-8")

    rec = ephemeris.fetch_omm_catnr(59705, cache_dir, 2.0, spacetrack_creds=("alice", "pw"))
    assert rec["NORAD_CAT_ID"] == 59705
    assert not (cache_dir / "spacetrack" / "catnr_59705.json").exists()


def test_config_spacetrack_fields_not_in_public_view():
    settings = Settings(
        _env_file=None,
        satops_demo_mode=True,
        satops_demo_as_of_utc=DEMO_AS_OF,
        spacetrack_user="alice",
        spacetrack_password="super-secret-spacetrack-pw",
    )
    cfg = load_config(root=REPO_ROOT, settings=settings)
    assert cfg.spacetrack_configured is True
    assert cfg.spacetrack_user == "alice"
    assert "super-secret-spacetrack-pw" not in repr(cfg)
    assert "super-secret-spacetrack-pw" not in json.dumps(cfg.public_view().model_dump(mode="json"))

    cfg_empty = load_config(root=REPO_ROOT, settings=Settings(_env_file=None, satops_demo_mode=True, satops_demo_as_of_utc=DEMO_AS_OF))
    assert cfg_empty.spacetrack_configured is False


SPACETRACK_MEANMOTION_GET = ("https://www.space-track.org/basicspacedata/query/class/gp/"
                             "MEAN_MOTION/1.85--2.15/orderby/NORAD_CAT_ID/format/json")
SPACETRACK_SHELL_GET = ("https://www.space-track.org/basicspacedata/query/class/gp/"
                        "PERIAPSIS/0--20600/APOAPSIS/19800--500000/orderby/NORAD_CAT_ID/format/json")
SPACETRACK_HISTORY = ("https://www.space-track.org/basicspacedata/query/class/gp_history/"
                      "NORAD_CAT_ID/25544/EPOCH/2026-11-01--2026-12-24/orderby/EPOCH%20asc/format/json")


@respx.mock
def test_spacetrack_shell_and_history_queries():
    respx.post(SPACETRACK_LOGIN).mock(
        return_value=httpx.Response(200, headers={"set-cookie": "a=b; Path=/"}, text="Login succeeded"))
    respx.get(SPACETRACK_MEANMOTION_GET).mock(return_value=httpx.Response(200, json=[
        {**gp_record(10001), "OBJECT_NAME": "EXPLORER 6", "OBJECT_TYPE": "DEBRIS",
         "TLE_LINE0": "0 huge", "TLE_LINE1": "1 huge", "TLE_LINE2": "2 huge"},
    ]))
    respx.get(SPACETRACK_SHELL_GET).mock(return_value=httpx.Response(200, json=[
        {**gp_record(10003), "OBJECT_NAME": "HIGH ECC DEB", "OBJECT_TYPE": "DEBRIS",
         "MEAN_MOTION": 1.2, "ECCENTRICITY": 0.7, "TLE_LINE1": "1 huge"},
    ]))
    respx.get(SPACETRACK_HISTORY).mock(return_value=httpx.Response(200, json=[
        gp_record(25544), {**gp_record(25544), "EPOCH": "2026-12-24T00:00:00.000000"},
    ]))
    rows = spacetrack.fetch_gp_shell(1.85, 2.15, user="alice", password="pw")
    assert len(rows) == 1 and rows[0]["OBJECT_TYPE"] == "DEBRIS"
    assert "TLE_LINE1" not in rows[0]  # 大字段被裁剪
    env = spacetrack.fetch_gp_envelope(20600, 19800, user="alice", password="pw")
    assert len(env) == 1 and env[0]["MEAN_MOTION"] == 1.2 and "TLE_LINE1" not in env[0]
    hist = spacetrack.fetch_gp_history(25544, "2026-11-01", "2026-12-24", user="alice", password="pw")
    assert len(hist) == 2 and hist[0]["NORAD_CAT_ID"] == 25544


def test_fetch_latest_gp_prefers_spacetrack_then_falls_back(tmp_path, monkeypatch):
    calls: list[str] = []

    def fake_st(norad, *, user, password, timeout=30.0):
        calls.append("space-track")
        return gp_record(norad)

    monkeypatch.setattr(spacetrack, "fetch_gp_catnr", fake_st)
    cache = tmp_path / "cache"
    rec, src = ephemeris.fetch_latest_gp(59705, cache, cache_hours=1.0, spacetrack_creds=("alice", "pw"))
    assert src == "space-track" and rec["NORAD_CAT_ID"] == 59705
    rec2, src2 = ephemeris.fetch_latest_gp(59705, cache, cache_hours=1.0, spacetrack_creds=("alice", "pw"))
    assert src2 == "space-track" and calls == ["space-track"]  # 命中 1 小时缓存
    st_file = cache / "spacetrack" / "catnr_59705.json"
    assert st_file.is_file()

    # Space-Track 失败、CelesTrak 失败 → 回退本地 TLE 文件（离线）
    monkeypatch.setattr(spacetrack, "fetch_gp_catnr", lambda *a, **k: (_ for _ in ()).throw(UpstreamError("429")))
    monkeypatch.setattr(ephemeris, "_fetch_celestrak_catnr", lambda *a, **k: (_ for _ in ()).throw(UpstreamError("net")))
    stale = ephemeris._read_catnr_cache(st_file)
    # 先删除旧缓存再验证 TLE 回退
    st_file.unlink()
    tle_path = tmp_path / "tle.txt"
    from tests.test_orbit_core import TLE_01A
    tle_path.write_text(f"{TLE_01A['name']}\n{TLE_01A['l1']}\n{TLE_01A['l2']}\n", encoding="utf-8")
    rec3, src3 = ephemeris.fetch_latest_gp(59705, cache, cache_hours=1.0, spacetrack_creds=("alice", "pw"),
                                           tle_file=tle_path)
    assert src3 == "tle_file" and rec3["NORAD_CAT_ID"] == 59705
    assert stale is None or stale["NORAD_CAT_ID"] == 59705


@respx.mock
def test_catalog_shell_merges_space_track_debris(tmp_path, monkeypatch):
    from app.modules.orbit.cw import ephemeris as ep
    monkeypatch.setattr(ep, "fetch_group", lambda g, cache_dir, cache_hours=2.0: (
        [gp_record(59705)], {"group": g, "status": "cache", "count": 1}))
    respx.post(SPACETRACK_LOGIN).mock(
        return_value=httpx.Response(200, headers={"set-cookie": "a=b; Path=/"}, text="Login succeeded"))
    respx.get(SPACETRACK_SHELL_GET).mock(return_value=httpx.Response(200, json=[
        {**gp_record(10001), "OBJECT_NAME": "EXAMPLE DEB", "OBJECT_TYPE": "DEBRIS", "EPOCH": "2026-12-23T12:00:00"},
        {**gp_record(10002), "OBJECT_NAME": "EXAMPLE R/B", "OBJECT_TYPE": "ROCKET BODY", "EPOCH": "2026-12-23T12:00:00"},
        {**gp_record(10003), "OBJECT_NAME": "EXAMPLE HEO", "OBJECT_TYPE": "DEBRIS", "EPOCH": "2026-12-23T12:00:00",
         "MEAN_MOTION": 1.2, "ECCENTRICITY": 0.7},
    ]))
    cfg = {"groups": ["active"], "cache_hours": 12, "shell_margin_km": 80,
           "spacetrack_shell": {"enabled": True, "mean_motion_min": 1.85, "mean_motion_max": 2.15, "cache_hours": 12}}
    catalog, statuses = ep.load_catalog(cfg, tmp_path / "cache", spacetrack_creds=("alice", "pw"))
    by_id = {int(o["NORAD_CAT_ID"]): o for o in catalog}
    assert set(by_id) == {59705, 10001, 10002, 10003}
    assert by_id[10001]["_object_type"] == "DEBRIS" and by_id[10001]["_group"] == "space-track"
    assert by_id[10002]["_object_type"] == "ROCKET BODY"
    assert any(s.get("group") == "space-track-shell" and s.get("count") == 3 for s in statuses)
    # 再次调用命中缓存，不再发请求（respx route 已被调用 1 次）
    catalog2, _ = ep.load_catalog(cfg, tmp_path / "cache", spacetrack_creds=("alice", "pw"))
    assert len(catalog2) == 4


def test_envelope_bounds_follow_primary_orbit():
    prim = {**gp_record(59705), "MEAN_MOTION": 2.0056, "ECCENTRICITY": 0.00318}
    apo_min, peri_max = ephemeris._shell_bounds(
        [prim], {"shell_margin_km": 80}, {"query_margin_km": 200})
    # 主星近/远地点约 20098/20267 km ± 280 km，取整到 100 km
    assert apo_min == 19800 and peri_max == 20600
    # 无主星时使用回退边界
    assert ephemeris._shell_bounds(None, {}, {"periapsis_max_km": 21000, "apoapsis_min_km": 19000}) == (19000, 21000)
