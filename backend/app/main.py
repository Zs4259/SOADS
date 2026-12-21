"""应用工厂：装配配置、主数据、注册器、平台路由与静态托管。"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core.artifacts import ArtifactStore, set_artifact_store
from app.core.catalog import load_catalog, set_catalog_store
from app.core.config import REPO_ROOT, PlatformConfig, load_config
from app.core.errors import register_exception_handlers
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.registry import ModuleRegistry
from app.core.timeutil import set_demo_clock
from app.platform.router import router as platform_router
from app.platform.service import PlatformService

logger = logging.getLogger("soads.app")


class _AssetsStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return response


def _install_extra_contract_schemas(app: FastAPI) -> None:
    """把未被路由直接引用的契约模型（GanttSpec/ArtifactEnvelope/ProblemDetails）加入 OpenAPI。"""
    from pydantic.json_schema import models_json_schema

    from app.contracts.artifact import ArtifactEnvelope
    from app.contracts.common import ProblemDetails
    from app.contracts.visual import GanttSpec

    default_openapi = app.openapi

    def custom_openapi():
        if app.openapi_schema:
            return app.openapi_schema
        schema = default_openapi()
        _, definitions = models_json_schema(
            [(m, "validation") for m in (GanttSpec, ArtifactEnvelope, ProblemDetails)],
            ref_template="#/components/schemas/{model}",
        )
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for name, definition in definitions.get("$defs", {}).items():
            components.setdefault(name, definition)
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]


def create_app(
    config: PlatformConfig | None = None, *, dist_dir: Path | None = None
) -> FastAPI:
    configure_logging()
    if config is None:
        config = load_config()
    set_demo_clock(config.demo_as_of_utc if config.demo_mode else None)

    catalog_store = load_catalog()
    set_catalog_store(catalog_store)

    # 初始化产物目录（确保可写）
    config.artifacts_dir.mkdir(parents=True, exist_ok=True)
    probe = config.artifacts_dir / ".write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise RuntimeError(f"产物目录不可写：{config.artifacts_dir}") from exc

    registry = ModuleRegistry()
    artifacts = ArtifactStore(config.artifacts_dir, registry.is_registered)
    set_artifact_store(artifacts)

    app = FastAPI(
        title=config.name,
        version=config.version,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.config = config
    app.state.catalog = catalog_store
    app.state.registry = registry
    app.state.artifacts = artifacts
    _install_extra_contract_schemas(app)

    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    # 注册器发现模块：失败隔离，不阻断启动
    registry.discover(enabled=config.modules_enabled, strict=config.strict_modules)
    for module in registry.modules.values():
        app.include_router(module.router, prefix=f"/api/v1/{module.id}", tags=[module.title])

    service = PlatformService(
        config=config, registry=registry, catalog_store=catalog_store, artifact_store=artifacts
    )
    app.state.service = service
    app.include_router(platform_router, prefix="/api/v1/platform", tags=["平台"])

    # 单端口演示：托管 frontend/dist，非 /api 路径回退 index.html
    dist = dist_dir if dist_dir is not None else (REPO_ROOT / "frontend" / "dist")
    if dist is not None and (dist / "index.html").is_file():
        assets_dir = dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", _AssetsStaticFiles(directory=str(assets_dir)), name="assets")
        index_file = dist / "index.html"
        dist_root = dist.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="接口不存在")
            candidate = (dist_root / full_path).resolve()
            if full_path and candidate.is_file() and dist_root in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index_file, headers={"Cache-Control": "no-cache"})

    logger.info(
        "启动完成 name=%s version=%s demo_mode=%s demo_as_of_utc=%s modules=%s failures=%s",
        config.name,
        config.version,
        config.demo_mode,
        config.demo_as_of_utc.isoformat() if config.demo_as_of_utc else None,
        [f"{m.id}:{m.title}" for m in registry.modules.values()],
        registry.failures or {},
    )
    return app


app = create_app()
