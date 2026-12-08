"""Seed 없이 실행하는 Ontology REST/MCP 서버."""

import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Mount

from app.api import (
    datasource_registry,
    ontology,
    ontology_changes,
    ontology_query,
    ontology_questions,
    ontology_rdf,
    ontology_rdf_definitions,
)
from app.common.errors import AppError
from app.common.response import api_error_response
from app.config.settings import Settings, get_settings
from app.db.database import dispose_pool, initialize_oracle_client
from app.db.readiness import check_ontology_database
from app.db.sqlite.migrate import open_store
from app.db.store_errors import StoreError
from app.mcp_server import create_mcp_server
from app.mcp_transport import mcp_transport
from app.security.authentication import Authentication
from app.security.middleware import SecurityMiddleware
from app.service.ontology_definition_access import definition_actor

# 최소 이미지의 mime 표에는 woff2가 없어 text/plain으로 나간다. 글꼴은 올바른 형식으로 내보낸다.
mimetypes.add_type("font/woff2", ".woff2")
logger = logging.getLogger(__name__)
ADMIN_DIR = Path(__file__).resolve().parent.parent / "static" / "admin"
ADMIN_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
}


class AdminFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(ADMIN_HEADERS)
        return response


class McpPathAlias:
    """`/mcp`를 리다이렉트 없이 `/mcp/` mount로 넘긴다.

    클라이언트 대부분이 `/mcp`로 접속하고, POST 307 리다이렉트를 따르지 않는 클라이언트가 있다.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/"}
        await self.app(scope, receive, send)


def _warm_search(app):
    from starlette.requests import Request

    from app.api.ontology_rdf import get_search_service

    try:
        get_search_service(Request({"type": "http", "app": app})).refresh(wait=0)
    except Exception:
        logger.warning("ontology_search 색인을 시작할 때 만들지 못했습니다", exc_info=True)


def create_app(settings: Settings | None = None):
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app):
        if settings.store_backend == "sqlite":
            # 자체 저장소에 Oracle이 필요 없다. 원본 Oracle 연결은 처음 열 때 클라이언트를
            # 초기화한다(datasource._connect_oracle). 단일 인스턴스 잠금·migration에 실패하면
            # 기동하지 않는다.
            app.state.sqlite_store = open_store(settings.ontology_data_dir)
        else:
            # thick이면 기동 시 Instant Client를 초기화해 라이브러리 누락을 바로 드러낸다.
            initialize_oracle_client(settings)
        if settings.store_backend == "sqlite" or (
            settings.oracle_user and settings.oracle_password
        ):
            # ontology_search 색인을 미리 만든다. 실패해도 첫 검색에서 다시 만든다.
            app.state.ontology_search_warmup = asyncio.create_task(
                asyncio.to_thread(_warm_search, app)
            )
        try:
            async with app.state.mcp.run():
                yield
        finally:
            warmup = getattr(app.state, "ontology_search_warmup", None)
            if warmup is not None:
                warmup.cancel()
            sqlite_store = getattr(app.state, "sqlite_store", None)
            if sqlite_store is not None:
                sqlite_store.close()
        await asyncio.to_thread(dispose_pool)

    app = FastAPI(title="Ontology Server", lifespan=lifespan)
    app.add_middleware(
        SecurityMiddleware, authentication=Authentication(settings), settings=settings
    )
    app.add_middleware(McpPathAlias)
    app.state.datasource_registry_settings = settings
    app.include_router(datasource_registry.router)
    app.include_router(ontology_questions.router)
    app.include_router(ontology_changes.router)
    app.include_router(ontology_rdf_definitions.router)
    app.include_router(ontology_rdf.router)
    app.include_router(ontology_query.router)
    app.include_router(ontology.router, dependencies=[Depends(definition_actor)])
    app.state.mcp = create_mcp_server(app, settings)
    app.router.routes.extend(
        [
            Mount("/api/ontology/mcp", app=mcp_transport(app.state.mcp)),
            # 옛 정의서 MCP 경로가 아래 /mcp mount로 메인 MCP의 별칭이 되지 않게 404로 막는다.
            Mount(
                "/mcp/ontology-definitions",
                app=JSONResponse({"code": 404, "message": "Not Found"}, status_code=404),
            ),
            Mount("/mcp", app=mcp_transport(app.state.mcp)),
            # /admin은 Router의 redirect_slashes로 /admin/에 연결된다.
            Mount("/admin", app=AdminFiles(directory=ADMIN_DIR, html=True)),
        ]
    )

    @app.get("/health")
    @app.get("/healthz")
    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "service": "ontology",
            "authEnabled": settings.auth_enabled,
            "rdfApprovalMode": settings.rdf_approval_mode,
        }

    @app.get("/readyz", dependencies=[Depends(definition_actor)])
    async def ready():
        try:
            await check_ontology_database(settings)
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    @app.exception_handler(AppError)
    async def app_error(request: Request, error: AppError):
        return api_error_response(error.code, error.description)

    @app.exception_handler(RequestValidationError)
    async def input_error(request: Request, error: RequestValidationError):
        return JSONResponse({"code": 422, "message": "입력 계약을 확인해 주세요"}, status_code=422)

    @app.exception_handler(StoreError)
    async def database_error(request: Request, error: StoreError):
        return JSONResponse(
            {"code": 503, "message": "저장소를 이용할 수 없습니다"}, status_code=503
        )

    return app
