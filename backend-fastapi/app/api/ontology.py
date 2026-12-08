"""온톨로지 읽기 API와 임시 관리 페이지 route.

Vue는 SpringBoot admin 프록시(/rest/v2/agent/admin/ontology)로 같은 후행 경로를 호출한다.
외부 DB 조회는 sync라 asyncio.to_thread로 넘긴다. 드라이버 오류·SQL·접속 설정은 응답에 싣지 않는다.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Any, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from app.api.deps import get_ontology_service
from app.api.ontology_change_dependencies import Changes
from app.api.ontology_route import DefinitionRoute
from app.common.errors import AppError, ErrorCode
from app.common.response import SuccessCode, api_success_response
from app.security.permissions import principal_context
from app.service.ontology_changes import stage_change
from app.service.ontology_definition_access import require_approver
from app.service.ontology_filters import InstanceListQuery, ObjectQuery
from app.service.ontology_metadata import OntologyConflictError
from app.service.ontology_metadata_models import Identifier, MetadataModel, Name
from app.service.ontology_schema_catalog import MAX_CATALOG_TYPES
from app.service.ontology_service import (
    OntologyConnectionInputError,
    OntologyCredentialKeyError,
    OntologyDatasourceError,
    OntologyInputError,
    OntologyInstanceNotFoundError,
    OntologyMetadataError,
    OntologyQueryTimeoutError,
    OntologyRangeError,
    OntologyService,
    OntologyTypeNotFoundError,
)
from app.service.ontology_tool_catalog import (
    METADATA_TOOLS,
    READ_TOOLS,
    execute_metadata_tool,
)

router = APIRouter(prefix="/api/ontology", tags=["ontology"], route_class=DefinitionRoute)
logger = logging.getLogger(__name__)

Service = Annotated[OntologyService, Depends(get_ontology_service)]


async def _call(fn: Callable[..., Any], *args: Any) -> JSONResponse:
    try:
        data = await asyncio.to_thread(fn, *args)
    except OntologyTypeNotFoundError as error:
        raise AppError(ErrorCode.ONTOLOGY_TYPE_NOT_FOUND) from error
    except OntologyInstanceNotFoundError as error:
        raise AppError(ErrorCode.ONTOLOGY_INSTANCE_NOT_FOUND) from error
    except OntologyConflictError as error:
        if error.reason:
            definition = ErrorCode.ONTOLOGY_CONFLICT.value
            return JSONResponse(
                status_code=definition.http_status,
                content={
                    "code": definition.code,
                    "message": str(error),
                    "data": {"reason": error.reason},
                },
            )
        raise AppError(ErrorCode.ONTOLOGY_CONFLICT, str(error)) from error
    except ValidationError as error:
        raise AppError(ErrorCode.VALIDATION_ERROR, "입력 항목을 확인해 주세요") from error
    except OntologyRangeError as error:
        return JSONResponse(
            status_code=422,
            content={
                "code": 422,
                "message": error.message,
                "data": {"reason": error.code, **error.detail},
            },
        )
    except OntologyConnectionInputError as error:
        data: dict[str, Any] = {"reason": error.reason}
        if error.field_issues:
            data["fieldIssues"] = error.field_issues
        return JSONResponse(
            status_code=422, content={"code": 422, "message": error.message, "data": data}
        )
    except OntologyInputError as error:
        raise AppError(ErrorCode.VALIDATION_ERROR, str(error)) from error
    except OntologyCredentialKeyError as error:
        invalid_key = error.reason == "CREDENTIAL_KEY_INVALID"
        return JSONResponse(
            status_code=503,
            content={
                # 기존 AppError(DB_UNAVAILABLE) 본문 code(1600)를 유지하고 reason만 더한다.
                "code": ErrorCode.DB_UNAVAILABLE.value.code,
                "message": "온톨로지 데이터소스 키 형식이 올바르지 않습니다"
                if invalid_key
                else "온톨로지 데이터소스 키가 설정되지 않았습니다",
                "data": {"reason": error.reason},
            },
        )
    except OntologyQueryTimeoutError as error:
        logger.warning("온톨로지 데이터소스 조회 시간 초과 timeout_s=%s", error.timeout_seconds)
        return JSONResponse(
            status_code=504,
            content={
                "code": 504,
                "message": error.message,
                "data": {"reason": "QUERY_TIMEOUT", "timeoutSeconds": error.timeout_seconds},
            },
        )
    except OntologyDatasourceError as error:
        # 서버가 만든 문구다: 드라이버 본문·접속 정보 없이 서버가 정한 진단 문구만 전달한다.
        logger.warning("온톨로지 데이터소스 조회 실패: %s", error)
        raise AppError(ErrorCode.DB_UNAVAILABLE, str(error)) from error
    except OntologyMetadataError as error:
        logger.warning("온톨로지 메타데이터 오류: %s", error)
        raise AppError(ErrorCode.INTERNAL_SERVER_ERROR, str(error)) from error
    return api_success_response(SuccessCode.OK, data)


@router.get("/connections")
async def list_connections(service: Service) -> JSONResponse:
    return await _call(service.public_connections)


class ConnectionSave(MetadataModel):
    api_name: Identifier
    name: Name
    db_type: Literal["oracle", "sqream", "mysql"]
    config: dict[str, Any] | None = None


@router.post("/connections")
async def create_connection(body: ConnectionSave, service: Service) -> JSONResponse:
    require_approver()
    return await _call(service.save_public_connection, None, body)


@router.put("/connections/{connection_id}")
async def update_connection(
    connection_id: str, body: ConnectionSave, service: Service
) -> JSONResponse:
    require_approver()
    return await _call(service.save_public_connection, connection_id, body)


@router.delete("/connections/{connection_id}")
async def delete_connection(connection_id: str, service: Service) -> JSONResponse:
    require_approver()
    return await _call(service.delete_public_connection, connection_id)


IncludeHidden = Annotated[bool, Query(alias="includeHidden")]


class SchemaCatalogRequest(MetadataModel):
    type_api_names: list[Identifier] | None = Field(default=None, max_length=MAX_CATALOG_TYPES)


@router.post("/schema/catalog")
async def schema_catalog(
    service: Service, body: SchemaCatalogRequest | None = None
) -> JSONResponse:
    return await _call(service.public_schema_catalog, body.type_api_names if body else None)


@router.get("/types")
async def list_types(service: Service, include_hidden: IncludeHidden = False) -> JSONResponse:
    return await _call(service.public_types, include_hidden)


class TypeNameUpdate(MetadataModel):
    name: Name


@router.patch("/types/{type_api_name}")
async def rename_type(
    type_api_name: str, body: TypeNameUpdate, service: Service, changes: Changes
) -> JSONResponse:
    principal = principal_context.get()
    actor = principal.user_id
    try:
        detail = await asyncio.to_thread(service.public_type_detail, type_api_name, True)
    except OntologyTypeNotFoundError as error:
        raise AppError(ErrorCode.ONTOLOGY_TYPE_NOT_FOUND) from error
    target = detail["objectType"]
    return await _call(
        stage_change,
        changes,
        "update_ontology_type",
        {
            "objectTypeId": target["id"],
            "expectedRevision": target["revision"],
            "changes": {"name": body.name},
            "reason": "표시명 변경",
        },
        actor,
        target["id"],
    )


@router.get("/types/{type_api_name}")
async def get_type(
    type_api_name: str, service: Service, include_hidden: IncludeHidden = False
) -> JSONResponse:
    return await _call(service.public_type_detail, type_api_name, include_hidden)


@router.get("/objects/{type_api_name}")
async def list_objects(
    type_api_name: str,
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> JSONResponse:
    return await _call(service.list_instances, type_api_name, limit, offset)


# id에 `/`가 들어갈 수 있다(percent-encoding된 `%2F`도 라우팅 전에 `/`로 풀린다).
# 나머지 경로 전체를 id로 받는다.
@router.get("/objects/{type_api_name}/{instance_id:path}")
async def get_object(
    request: Request,
    type_api_name: str,
    instance_id: str,
    service: Service,
    link_limit: Annotated[int, Query(alias="linkLimit", ge=1, le=100)] = 50,
    hops: Annotated[int, Query(ge=0, le=1)] = 1,
    properties: Annotated[list[str] | None, Query(max_length=500)] = None,
) -> JSONResponse:
    # 복합 PK의 값 안 %2F는 라우팅 전에 /로 풀리므로 원본 경로 꼬리를 함께 본다.
    raw = request.scope.get("raw_path", b"").decode("ascii", "ignore")
    segment, _, rest = raw.partition("/objects/")[2].partition("/")
    raw_tail = rest if segment and unquote(segment) == type_api_name else None

    def read():
        resolved = service.path_instance_id(type_api_name, instance_id, raw_tail)
        return service.get_instance(type_api_name, resolved, link_limit, hops, properties)

    return await _call(read)


@router.post("/objects/{type_api_name}/query")
async def query_objects(
    type_api_name: str, body: InstanceListQuery, service: Service
) -> JSONResponse:
    return await _call(service.query_instances, type_api_name, body)


@router.get("/instances/{type_api_name}")
async def get_instance(
    type_api_name: str,
    service: Service,
    instance_id: Annotated[str, Query(alias="instanceId")],
    link_limit: Annotated[int, Query(alias="linkLimit", ge=1, le=100)] = 50,
    hops: Annotated[int, Query(ge=0, le=1)] = 1,
    properties: Annotated[list[str] | None, Query(max_length=500)] = None,
) -> JSONResponse:
    return await _call(
        service.get_instance, type_api_name, instance_id, link_limit, hops, properties
    )


# 공통 도구 계약을 API에서도 사용한다. 변경 경로는 UUID 기반이며 기존 apiName 조회는 유지한다.


# 화면의 타입 등록이 쓰는 원본 카탈로그 읽기 도구. MCP와 같은 계약이며 읽기 전용이다.
SOURCE_READ_TOOLS = ("list_ontology_source_tables", "list_ontology_source_columns")


def _metadata_endpoint(tool_name, schema):
    async def endpoint(body, service: Service, changes: Changes):
        principal = principal_context.get()
        actor = principal.user_id
        if tool_name in METADATA_TOOLS and METADATA_TOOLS[tool_name][2] is not None:
            return await _call(
                stage_change,
                changes,
                tool_name,
                body.model_dump(mode="json", by_alias=True, exclude_unset=True),
                actor,
            )
        return await _call(
            execute_metadata_tool, tool_name, body.model_dump(exclude_unset=True), service, actor
        )

    endpoint.__annotations__["body"] = schema
    endpoint.__name__ = tool_name
    return endpoint


for _name, (_schema, _description, _) in [
    *METADATA_TOOLS.items(),
    *((n, READ_TOOLS[n]) for n in SOURCE_READ_TOOLS),
]:
    router.add_api_route(
        f"/metadata/{_name}",
        _metadata_endpoint(_name, _schema),
        methods=["POST"],
        summary=_description,
        response_model=None,
    )


# Agent Platform 화면의 연결 객체 표가 쓴다. MCP·에이전트 도구에는 노출하지 않는다.
@router.post("/instances/{type_api_name}/related/query")
async def query_related(
    type_api_name: str,
    body: ObjectQuery,
    service: Service,
    instance_id: Annotated[str, Query(alias="instanceId", min_length=1)],
    relation: Annotated[str, Query(min_length=1)],
    direction: Literal["forward", "reverse"],
) -> JSONResponse:
    return await _call(service.query_related, type_api_name, instance_id, relation, direction, body)
