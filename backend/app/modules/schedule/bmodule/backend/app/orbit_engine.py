from __future__ import annotations

import os
import threading
from datetime import UTC, datetime
from pathlib import Path

_OREKIT_LOCK = threading.RLock()
_OREKIT_READY = False
_OREKIT_MODULES: dict[str, object] = {}


class OrbitEngineError(RuntimeError):
    """Orekit 初始化或传播失败。"""


def _find_java_home() -> Path | None:
    candidates: list[str] = []
    for key in ("OREKIT_JAVA_HOME", "JAVA_HOME"):
        value = os.environ.get(key)
        if value:
            candidates.append(value)
    candidates.extend([r"C:\jdk17", r"C:\Program Files\Java\jdk-17"])
    for candidate in candidates:
        path = Path(candidate)
        if (path / "bin" / "java.exe").is_file() or (path / "bin" / "java").is_file():
            return path
    return None


def _find_orekit_data() -> Path | None:
    candidates: list[str] = []
    value = os.environ.get("OREKIT_DATA")
    if value:
        candidates.append(value)
    candidates.append(r"C:\orekit-data")
    for candidate in candidates:
        path = Path(candidate)
        if path.is_dir():
            return path
    return None


def orekit_available() -> bool:
    """检查本机是否具备 Orekit + JDK + 数据目录。"""
    return _find_java_home() is not None and _find_orekit_data() is not None


def warm_up() -> None:
    """在主线程中预热 Orekit JVM，避免首次请求在 worker 线程启动 JVM。"""
    _ensure_orekit()


def _ensure_orekit() -> None:
    global _OREKIT_READY
    if _OREKIT_READY:
        return

    with _OREKIT_LOCK:
        if _OREKIT_READY:
            return

        java_home = _find_java_home()
        data_dir = _find_orekit_data()
        if java_home is None:
            raise OrbitEngineError("没有找到 JDK 17，无法启动 Orekit JVM")
        if data_dir is None:
            raise OrbitEngineError("没有找到 Orekit 数据目录（OREKIT_DATA）")

        os.environ["JAVA_HOME"] = str(java_home)
        bin_dir = str(java_home / "bin")
        current_path = os.environ.get("PATH", "")
        if bin_dir.lower() not in current_path.lower():
            os.environ["PATH"] = bin_dir + os.pathsep + current_path
        os.environ.setdefault("OREKIT_DATA", str(data_dir))

        try:
            import jpype

            import orekit_jpype as orekit
        except Exception as exc:  # pragma: no cover - depends on host JVM
            raise OrbitEngineError(f"Orekit Python 包导入失败：{exc}") from exc

        try:
            if not jpype.isJVMStarted():
                orekit.initVM()
            from orekit_jpype.pyhelpers import setup_orekit_data

            setup_orekit_data([str(data_dir)], from_pip_library=False)
            from org.orekit.frames import FramesFactory
            from org.orekit.propagation.analytical.tle import TLE, TLEPropagator
            from org.orekit.time import AbsoluteDate, TimeScalesFactory
            from org.orekit.utils import IERSConventions
        except Exception as exc:  # pragma: no cover - depends on host JVM
            raise OrbitEngineError(f"Orekit JVM 初始化失败：{exc}") from exc

        _OREKIT_MODULES.update(
            {
                "TLE": TLE,
                "TLEPropagator": TLEPropagator,
                "AbsoluteDate": AbsoluteDate,
                "TimeScalesFactory": TimeScalesFactory,
                "FramesFactory": FramesFactory,
                "IERSConventions": IERSConventions,
            }
        )
        _OREKIT_READY = True


def _absolute_date(moment: datetime) -> object:
    AbsoluteDate = _OREKIT_MODULES["AbsoluteDate"]
    TimeScalesFactory = _OREKIT_MODULES["TimeScalesFactory"]
    return AbsoluteDate(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second + moment.microsecond / 1_000_000,
        TimeScalesFactory.getUTC(),
    )


def propagate_tracks(
    tles: list[tuple[str, str]],
    start_utc: datetime,
    step_s: int,
    count: int,
    frame: str = "ecef",
) -> list[list[list[float]]]:
    """用 Orekit TLEPropagator 生成每一颗星的 ECEF/ECI 采样点。

    frame:
      - ecef: ITRF（地固系，用于当前三维视图）
      - eci: EME2000（惯性系，后续可做惯性视图/地转视图切换）
    """
    if frame not in {"ecef", "eci"}:
        raise OrbitEngineError(f"不支持的坐标框架：{frame}")
    if count <= 0:
        return []

    with _OREKIT_LOCK:
        _ensure_orekit()
        TLE = _OREKIT_MODULES["TLE"]
        TLEPropagator = _OREKIT_MODULES["TLEPropagator"]
        TimeScalesFactory = _OREKIT_MODULES["TimeScalesFactory"]
        FramesFactory = _OREKIT_MODULES["FramesFactory"]
        IERSConventions = _OREKIT_MODULES["IERSConventions"]

        itrf = FramesFactory.getITRF(IERSConventions.IERS_2010, True)
        eme2000 = FramesFactory.getEME2000()
        target_frame = itrf if frame == "ecef" else eme2000
        start_date = _absolute_date(start_utc.astimezone(UTC))

        # All TLE propagators share their native TEME frame. A position-only
        # transform depends on the sample time, not on which satellite we use.
        transforms = []
        native_frame = None
        tracks: list[list[list[float]]] = []
        for line1, line2 in tles:
            try:
                tle = TLE(line1, line2)
                propagator = TLEPropagator.selectExtrapolator(tle)
            except Exception as exc:  # pragma: no cover - invalid TLE already validated
                raise OrbitEngineError(f"Orekit TLEPropagator 创建失败：{exc}") from exc

            points: list[list[float]] = []
            if len(tles) > 1 and count <= 4321 and not transforms:
                native_frame = propagator.getFrame()
                for index in range(count):
                    date = start_date.shiftedBy(float(index * step_s))
                    transforms.append((date, native_frame.getStaticTransformTo(target_frame, date)))
            shared = transforms and native_frame == propagator.getFrame()
            for index in range(count):
                if shared:
                    date, transform = transforms[index]
                    position = transform.transformPosition(propagator.getPVCoordinates(date).getPosition())
                else:
                    date = start_date.shiftedBy(float(index * step_s))
                    position = propagator.getPVCoordinates(date, target_frame).getPosition()
                points.append(
                    [
                        round(float(position.getX()) / 1000.0, 4),
                        round(float(position.getY()) / 1000.0, 4),
                        round(float(position.getZ()) / 1000.0, 4),
                    ]
                )
            tracks.append(points)
        return tracks


def orbit_source_description() -> str:
    return "Orekit 13.1.9 · TLEPropagator（DeepSDP4）· ITRF 地固系"
