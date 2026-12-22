from __future__ import annotations

from .models import utc_now
from .planning_models import PlanningPersistedData, SatelliteOut, parse_tle

TLE_SPECS = [
    {
        "code": "SAT-01",
        "name": "ZHIHUI TIANWANG-1 01A",
        "tle_name": "ZHIHUI TIANWANG-1 01A",
        "line1": "1 59705U 24087A   26350.60865442  .00000113  00000+0  00000+0 0  9991",
        "line2": "2 59705  53.1342 163.0621 0031828 200.8961 158.9913  2.00560407 18967",
    },
    {
        "code": "SAT-02",
        "name": "ZHIHUI-ROSE-SIM-02",
        "tle_name": "ZHIHUI-ROSE-SIM-02",
        "line1": "1 99002U 24087C   26350.60865442  .00000113  00000+0  00000+0 0  9995",
        "line2": "2 99002  53.1342 208.0621 0031828 200.8961  68.9913  2.00560407 18961",
    },
    {
        "code": "SAT-03",
        "name": "ZHIHUI-ROSE-SIM-03",
        "tle_name": "ZHIHUI-ROSE-SIM-03",
        "line1": "1 99003U 24087D   26350.60865442  .00000113  00000+0  00000+0 0  9996",
        "line2": "2 99003  53.1342 253.0621 0031828 200.8961 338.9913  2.00560407 18962",
    },
    {
        "code": "SAT-04",
        "name": "ZHIHUI-ROSE-SIM-04",
        "tle_name": "ZHIHUI-ROSE-SIM-04",
        "line1": "1 99004U 24087E   26350.60865442  .00000113  00000+0  00000+0 0  9997",
        "line2": "2 99004  53.1342 298.0621 0031828 200.8961 248.9913  2.00560407 18962",
    },
    {
        "code": "SAT-05",
        "name": "ZHIHUI-ROSE-SIM-05",
        "tle_name": "ZHIHUI-ROSE-SIM-05",
        "line1": "1 99005U 24087F   26350.60865442  .00000113  00000+0  00000+0 0  9998",
        "line2": "2 99005  53.1342 343.0621 0031828 200.8961 158.9913  2.00560407 18964",
    },
    {
        "code": "SAT-06",
        "name": "ZHIHUI-ROSE-SIM-06",
        "tle_name": "ZHIHUI-ROSE-SIM-06",
        "line1": "1 99006U 24087G   26350.60865442  .00000113  00000+0  00000+0 0  9999",
        "line2": "2 99006  53.1342  28.0621 0031828 200.8961  68.9913  2.00560407 18965",
    },
    {
        "code": "SAT-07",
        "name": "ZHIHUI-ROSE-SIM-07",
        "tle_name": "ZHIHUI-ROSE-SIM-07",
        "line1": "1 99007U 24087H   26350.60865442  .00000113  00000+0  00000+0 0  9990",
        "line2": "2 99007  53.1342  73.0621 0031828 200.8961 338.9913  2.00560407 18966",
    },
    {
        "code": "SAT-08",
        "name": "ZHIHUI-ROSE-SIM-08",
        "tle_name": "ZHIHUI-ROSE-SIM-08",
        "line1": "1 99008U 24087I   26350.60865442  .00000113  00000+0  00000+0 0  9991",
        "line2": "2 99008  53.1342 118.0621 0031828 200.8961 248.9913  2.00560407 18967",
    },
]


def build_satellite(spec: dict, satellite_id: str, timestamp: str) -> SatelliteOut:
    derived = parse_tle(spec["line1"], spec["line2"])
    return SatelliteOut(
        id=satellite_id,
        code=spec["code"],
        name=spec["name"],
        tle_name=spec.get("tle_name") or spec["name"],
        tle_line1=spec["line1"],
        tle_line2=spec["line2"],
        enabled=True,
        notes="",
        created_at=timestamp,
        updated_at=timestamp,
        **derived,
    )


def build_seed_planning() -> PlanningPersistedData:
    timestamp = utc_now()
    satellites = [
        build_satellite(spec, f"sat-{index:02d}", timestamp)
        for index, spec in enumerate(TLE_SPECS, start=1)
    ]
    return PlanningPersistedData(
        version=1,
        satellites=satellites,
        tasks=[],
        updated_at=timestamp,
    )
