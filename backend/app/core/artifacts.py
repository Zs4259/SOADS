"""产物存储：var/artifacts/<module_id>/<name>.json，路径白名单校验 + 原子写入。"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from app.contracts.artifact import ArtifactEnvelope
from app.contracts.summary import SituationSummary
from app.core.errors import AppError
from app.core.timeutil import now_utc, to_utc_z

logger = logging.getLogger("soads.artifacts")

ARTIFACT_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def _first_validation_error(exc: ValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "格式不合法"
    parts = []
    for err in errors[:3]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg', '不合法')}")
    return "；".join(parts)


class ArtifactStore:
    def __init__(self, base_dir: Path, is_registered: Callable[[str], bool]) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.is_registered = is_registered

    def _check_module(self, module_id: str) -> None:
        if not isinstance(module_id, str) or not self.is_registered(module_id):
            raise AppError("NOT_FOUND", 404, "模块不存在", "未注册的模块，无法访问产物")

    @staticmethod
    def _check_name(name: str, *, allow_summary: bool) -> None:
        if not isinstance(name, str) or not ARTIFACT_NAME_RE.fullmatch(name):
            raise AppError(
                "BAD_REQUEST",
                400,
                "产物名称不合法",
                "产物名称须匹配 ^[a-z0-9_]{1,64}$，禁止路径分隔符与 ..",
            )
        if name == "summary" and not allow_summary:
            raise AppError("BAD_REQUEST", 400, "产物名称不合法", "summary 为底座保留名称，模块不得占用")

    def _path(self, module_id: str, name: str) -> Path:
        module_dir = (self.base_dir / module_id).resolve()
        if module_dir.parent != self.base_dir:
            raise AppError("BAD_REQUEST", 400, "产物路径不合法", "产物路径越界")
        target = (module_dir / f"{name}.json").resolve()
        if target.parent != module_dir:
            raise AppError("BAD_REQUEST", 400, "产物路径不合法", "产物路径越界")
        return target

    @staticmethod
    def _atomic_write(path: Path, payload: Any) -> None:
        try:
            text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2)
        except (TypeError, ValueError) as exc:
            raise AppError(
                "BAD_REQUEST", 400, "产物含非法数值", "产物必须可 JSON 序列化且不含 NaN/Infinity"
            ) from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def write(self, module_id: str, name: str, payload: ArtifactEnvelope | dict[str, Any]) -> ArtifactEnvelope:
        """写入产物：校验模块已注册、name 合法且非 summary，自动补 generated_at_utc，原子写入。"""
        self._check_module(module_id)
        self._check_name(name, allow_summary=False)
        if isinstance(payload, ArtifactEnvelope):
            if payload.module_id != module_id or payload.name != name:
                raise AppError(
                    "BAD_REQUEST",
                    400,
                    "产物元数据不一致",
                    "ArtifactEnvelope 的 module_id/name 必须与写入参数一致",
                )
            envelope = payload
        elif isinstance(payload, dict):
            data = dict(payload)
            data["module_id"] = module_id
            data["name"] = name
            data.setdefault("generated_at_utc", to_utc_z(now_utc()))
            try:
                envelope = ArtifactEnvelope.model_validate(data)
            except ValidationError as exc:
                raise AppError(
                    "BAD_REQUEST", 400, "产物格式不符合契约", _first_validation_error(exc)
                ) from exc
        else:
            raise AppError("BAD_REQUEST", 400, "产物格式不符合契约", "payload 必须是 ArtifactEnvelope 或 dict")

        if envelope.generated_at_utc is None:
            envelope = envelope.model_copy(update={"generated_at_utc": now_utc()})
        self._atomic_write(self._path(module_id, name), envelope.model_dump(mode="json"))
        return envelope

    def write_summary(self, module_id: str, summary: SituationSummary) -> None:
        """底座专用：把模块最终摘要写入 var/artifacts/<module_id>/summary.json。"""
        self._check_module(module_id)
        self._atomic_write(self._path(module_id, "summary"), summary.model_dump(mode="json"))

    def read(self, module_id: str, name: str) -> dict[str, Any]:
        self._check_module(module_id)
        self._check_name(name, allow_summary=True)
        path = self._path(module_id, name)
        if not path.is_file():
            raise AppError("NOT_FOUND", 404, "产物不存在", f"未找到产物 {module_id}/{name}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取产物失败 module=%s name=%s", module_id, name)
            raise AppError("INTERNAL_ERROR", 500, "产物读取失败", "产物文件损坏或不可读") from exc
        if not isinstance(data, dict):
            raise AppError("INTERNAL_ERROR", 500, "产物读取失败", "产物文件结构不合法")
        return data

    def list_names(self, module_id: str) -> list[str]:
        self._check_module(module_id)
        module_dir = (self.base_dir / module_id).resolve()
        if module_dir.parent != self.base_dir or not module_dir.is_dir():
            return []
        names: list[str] = []
        for path in sorted(module_dir.glob("*.json")):
            if ARTIFACT_NAME_RE.fullmatch(path.stem):
                names.append(path.stem)
        return names

    def list_index(self, module_id: str, limit: int = 5) -> list[dict[str, Any]]:
        """产物摘要索引（不含 data 大表），供 AI 上下文使用；排除 summary。"""
        self._check_module(module_id)
        items: list[dict[str, Any]] = []
        for name in self.list_names(module_id):
            if name == "summary":
                continue
            try:
                raw = self.read(module_id, name)
            except AppError:
                continue
            items.append(
                {
                    "module_id": module_id,
                    "name": raw.get("name", name),
                    "title": raw.get("title", name),
                    "summary": raw.get("summary", ""),
                    "as_of_utc": raw.get("as_of_utc"),
                }
            )
            if len(items) >= limit:
                break
        return items


_store: ArtifactStore | None = None


def set_artifact_store(store: ArtifactStore) -> None:
    global _store
    _store = store


def get_artifact_store() -> ArtifactStore:
    if _store is None:
        raise RuntimeError("产物存储尚未初始化")
    return _store


class _ArtifactStoreProxy:
    """模块通过 `from app.core.artifacts import artifact_store` 调用。"""

    def write(self, module_id: str, name: str, payload: ArtifactEnvelope | dict[str, Any]) -> ArtifactEnvelope:
        return get_artifact_store().write(module_id, name, payload)

    def read(self, module_id: str, name: str) -> dict[str, Any]:
        return get_artifact_store().read(module_id, name)

    def list_names(self, module_id: str) -> list[str]:
        return get_artifact_store().list_names(module_id)

    def list_index(self, module_id: str, limit: int = 5) -> list[dict[str, Any]]:
        return get_artifact_store().list_index(module_id, limit=limit)


artifact_store = _ArtifactStoreProxy()
