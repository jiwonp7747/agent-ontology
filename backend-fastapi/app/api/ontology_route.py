"""온톨로지 REST 공통 경로: 요청 크기 한도, 도메인 오류 응답, 공통 의존성."""

import logging
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError

from app.db.store_errors import StoreError
from app.service.ontology_definition_access import definition_actor

logger = logging.getLogger(__name__)


def domain_error_response(error):
    data = {"reason": error.reason}
    if getattr(error, "latest_revision", None) is not None:
        data["latestRevision"] = error.latest_revision
    if getattr(error, "field_issues", None):
        data["fieldIssues"] = error.field_issues
    if getattr(error, "change_id", None):
        data["changeId"] = error.change_id
    if getattr(error, "apply_error", None):
        data["applyError"] = error.apply_error
    if getattr(error, "action_hint", None):
        from app.security.permissions import can_access

        if can_access("SYSTEM", "ONTOLOGY", "MANAGE"):
            data["actionHint"] = error.action_hint
    return JSONResponse(
        status_code=error.status,
        content={
            "code": error.status,
            "message": error.message,
            "data": data,
        },
    )


class DefinitionRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded_handler(request: Request):
            from app.service.ontology_common import DefinitionError

            try:
                # JSON 파싱 전 한도를 검사하여 대형 입력이 DTO 검사를 우회하지 못하게 한다.
                chunks, length = [], 0
                async for chunk in request.stream():
                    length += len(chunk)
                    if length > 2 * 1048576:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "code": 413,
                                "message": "요청은 2 MiB 이하여야 합니다. CQ 방법 예시가 크면 "
                                "관찰을 건수와 대표 행 몇 개로 요약해 주세요",
                                "data": {"reason": "REQUEST_TOO_LARGE"},
                            },
                        )
                    chunks.append(chunk)
                request._body = b"".join(chunks)
                return await handler(request)
            except DefinitionError as error:
                return domain_error_response(error)
            except StoreError:
                logger.warning("ontology_storage_unavailable", exc_info=True)
                return JSONResponse(
                    status_code=503,
                    content={
                        "code": 503,
                        "message": "온톨로지 저장소를 이용할 수 없습니다",
                        "data": {"reason": "STORAGE_UNAVAILABLE"},
                    },
                )
            except (RequestValidationError, ValidationError) as error:
                issues = [
                    {"path": ".".join(map(str, e["loc"])), "message": e["msg"]}
                    for e in error.errors()
                ]
                return JSONResponse(
                    status_code=422,
                    content={
                        "code": 422,
                        "message": "입력 항목을 확인해 주세요",
                        "data": {"reason": "INVALID_INPUT", "fieldIssues": issues},
                    },
                )

        return bounded_handler


Actor = Annotated[str, Depends(definition_actor)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
