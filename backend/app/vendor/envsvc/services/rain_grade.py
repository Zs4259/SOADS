"""1h 雨强分级（任务书 10 mm/h 口径）：无雨 <0.1 / 小雨 0.1–2.5 / 中雨 2.5–10 / 大雨 ≥10 mm/h。

说明：GB/T 28592-2012 原文只规定 12h/24h 雨量等级；这里按项目选用口径
（任务书规定大雨 ≥10 mm/h，另取 0.1 与 2.5 作无雨/小雨/中雨分界）统一全站分级。
"""
from __future__ import annotations

from typing import Any

RAIN_GRADE_LEVELS = (
    {"key": "none", "label": "无雨", "min_mm_h": None},
    {"key": "light", "label": "小雨", "min_mm_h": 0.1},
    {"key": "moderate", "label": "中雨", "min_mm_h": 2.5},
    {"key": "heavy", "label": "大雨", "min_mm_h": 10.0},
)
RAIN_GRADE_THRESHOLDS = {"light": 0.1, "moderate": 2.5, "heavy": 10.0}
_LABELS = {level["key"]: level["label"] for level in RAIN_GRADE_LEVELS}
_RANK = {level["key"]: index for index, level in enumerate(RAIN_GRADE_LEVELS)}
BASIS = "1h 雨强 mm/h（任务书口径：无雨 <0.1、小雨 0.1–2.5、中雨 2.5–10、大雨 ≥10）"


def grade_of(rate_mm_h: float | None) -> dict[str, Any] | None:
    if rate_mm_h is None:
        return None
    value = float(rate_mm_h)
    if value < RAIN_GRADE_THRESHOLDS["light"]:
        key = "none"
    elif value < RAIN_GRADE_THRESHOLDS["moderate"]:
        key = "light"
    elif value < RAIN_GRADE_THRESHOLDS["heavy"]:
        key = "moderate"
    else:
        key = "heavy"
    return {"key": key, "label": _LABELS[key], "rank": _RANK[key]}


def grade_key(rate_mm_h: float | None) -> str | None:
    grade = grade_of(rate_mm_h)
    return grade["key"] if grade else None


def grade_label(rate_mm_h: float | None) -> str | None:
    grade = grade_of(rate_mm_h)
    return grade["label"] if grade else None


def grade_meta() -> dict[str, Any]:
    return {
        "basis": BASIS,
        "thresholds_mm_h": dict(RAIN_GRADE_THRESHOLDS),
        "levels": [dict(level) for level in RAIN_GRADE_LEVELS],
    }
