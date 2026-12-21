"""主数据加载、校验与只读访问（config/catalog/*.yaml）。"""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from app.contracts.catalog import Antenna, Catalog, Satellite, Station
from app.core.config import REPO_ROOT, ConfigError, load_yaml


class CatalogError(ConfigError):
    """主数据不合法。"""


class CatalogStore:
    """只读主数据访问。"""

    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._stations = {s.id: s for s in catalog.stations}
        self._antennas = {a.id: a for a in catalog.antennas}
        self._satellites = {s.id: s for s in catalog.satellites}

    @property
    def catalog(self) -> Catalog:
        return self._catalog

    def stations(self) -> list[Station]:
        return list(self._catalog.stations)

    def antennas(self) -> list[Antenna]:
        return list(self._catalog.antennas)

    def satellites(self) -> list[Satellite]:
        return list(self._catalog.satellites)

    def get_station(self, station_id: str) -> Station | None:
        return self._stations.get(station_id)

    def get_antenna(self, antenna_id: str) -> Antenna | None:
        return self._antennas.get(antenna_id)

    def get_satellite(self, satellite_id: str) -> Satellite | None:
        return self._satellites.get(satellite_id)

    def antennas_of(self, station_id: str) -> list[Antenna]:
        return [a for a in self._catalog.antennas if a.station_id == station_id]


def _load_section(path: Path, key: str) -> list[dict]:
    if not path.is_file():
        raise CatalogError(f"缺少主数据文件：{path}")
    raw = load_yaml(path)
    if not isinstance(raw, dict) or not isinstance(raw.get(key), list):
        raise CatalogError(f"{path.name} 结构不合法，应包含列表字段 {key}")
    return raw[key]


def load_catalog(catalog_dir: Path | None = None) -> CatalogStore:
    base = catalog_dir or (REPO_ROOT / "config" / "catalog")
    errors: list[str] = []

    def _parse(model, items, label):
        out = []
        for idx, item in enumerate(items):
            try:
                out.append(model.model_validate(item))
            except ValidationError as exc:
                first = exc.errors()[0]
                errors.append(f"{label}[{idx}] 不合法：{first.get('msg')}")
        return out

    stations = _parse(Station, _load_section(base / "stations.yaml", "stations"), "stations")
    antennas = _parse(Antenna, _load_section(base / "antennas.yaml", "antennas"), "antennas")
    satellites = _parse(
        Satellite, _load_section(base / "satellites.yaml", "satellites"), "satellites"
    )

    for label, items in (("stations", stations), ("antennas", antennas), ("satellites", satellites)):
        seen: set[str] = set()
        for item in items:
            if item.id in seen:
                errors.append(f"{label} 中 ID 重复：{item.id}")
            seen.add(item.id)

    station_ids = {s.id for s in stations}
    for antenna in antennas:
        if antenna.station_id not in station_ids:
            errors.append(f"天线 {antenna.id} 引用了不存在的站点 {antenna.station_id}")

    if errors:
        raise CatalogError("主数据校验失败：" + "；".join(errors))

    return CatalogStore(Catalog(stations=stations, antennas=antennas, satellites=satellites))


_store: CatalogStore | None = None


def set_catalog_store(store: CatalogStore) -> None:
    global _store
    _store = store


def get_catalog() -> CatalogStore:
    if _store is None:
        raise RuntimeError("主数据尚未加载")
    return _store
