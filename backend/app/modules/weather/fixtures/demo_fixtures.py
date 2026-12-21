"""weather 示例模块的确定性演示数据（仅 demo_mode 使用，标注"示例数据"）。

所有时间相对 ctx.now_utc（演示基准时刻 2026-12-21T01:00:00Z）生成。
"""

from __future__ import annotations

from datetime import datetime, timedelta

DEMO_STATION_ID = "ST-GZ"
DEMO_ANTENNA_ID = "ANT-GZ-KA-01"
DEMO_STATION_NAME = "广州站"

PEAK_ATTENUATION_DB = 9.9
MAX_WIND_GUST_MS = 16.2
AFFECTED_STATIONS = 2

# 站点示例状态：severity + 状态标签
STATION_STATUS: dict[str, tuple[str, str]] = {
    "ST-GZ": ("warning", "2/3 面天线可用"),
    "ST-SY": ("watch", "3/3 面天线可用（阵风关注）"),
}


def station_severity(station_id: str) -> tuple[str, str]:
    return STATION_STATUS.get(station_id, ("info", "全部天线可用"))


def rain_fade_at(hour: int) -> float | None:
    """第 hour 小时的 Ka 雨衰（dB）；hour=12 演示缺测：null 断线而不是 0。"""
    if hour == 12:
        return None
    if hour == 2:
        return PEAK_ATTENUATION_DB
    if hour in (1, 3):
        return 8.4
    return round(1.0 + 0.6 * ((hour * 7) % 5) / 4.0, 1)


def wind_gust_ms_at(hour: int) -> float:
    if hour == 2:
        return MAX_WIND_GUST_MS
    return round(8.0 + 1.2 * ((hour * 3) % 5), 1)


def hourly_times(t0: datetime, hours: int) -> list[datetime]:
    return [t0 + timedelta(hours=h) for h in range(hours)]
