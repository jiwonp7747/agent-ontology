from enum import Enum
from typing import Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.common.errors import BaseCode, ErrorCode


class SuccessCode(Enum):
    OK = BaseCode(200, 200, "Success")
    SESSION_CREATED = BaseCode(201, 2004, "세션이 생성되었습니다")
    SESSION_UPDATED = BaseCode(200, 2005, "세션이 수정되었습니다")
    SESSION_DELETED = BaseCode(200, 2006, "세션이 삭제되었습니다")
    HEALTH_SUCCESS = BaseCode(200, 200, "성공")


class ApiResponse[T](BaseModel):
    code: int
    message: str
    data: T | None = None

    model_config = ConfigDict()

    @staticmethod
    def success(code: SuccessCode, data: T | None = None) -> "ApiResponse[T]":
        definition = code.value
        return ApiResponse(code=definition.code, message=definition.message, data=data)

    @staticmethod
    def error(code: ErrorCode, message: str | None = None) -> "ApiResponse[None]":
        definition = code.value
        return ApiResponse(code=definition.code, message=message or definition.message)


def api_success(code: SuccessCode, data: Any = None) -> dict[str, Any]:
    return ApiResponse.success(code, data).model_dump(exclude_none=True)


def api_success_response(code: SuccessCode, data: Any = None) -> JSONResponse:
    definition = code.value
    return JSONResponse(
        status_code=definition.http_status,
        content=api_success(code, data),
    )


def api_error(code: ErrorCode, message: str | None = None) -> dict[str, Any]:
    return ApiResponse.error(code, message).model_dump(exclude_none=True)


def api_error_response(code: ErrorCode, message: str | None = None) -> JSONResponse:
    definition = code.value
    return JSONResponse(
        status_code=definition.http_status,
        content=api_error(code, message),
    )
