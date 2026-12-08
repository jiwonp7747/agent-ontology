import contextvars

from fastapi import HTTPException

from app.security.authorization import authorize
from app.security.models import RequestPrincipal

principal_context = contextvars.ContextVar[RequestPrincipal | None](
    "ontology_principal", default=None
)


def current_principal():
    principal = principal_context.get()
    if principal is None:
        raise HTTPException(401, "인증이 필요합니다")
    return principal


def require_permission(resource_type, resource_id, action):
    authorize(current_principal(), resource_type, resource_id, action)


def can_access(resource_type, resource_id, action):
    from app.common.errors import AppError

    try:
        require_permission(resource_type, resource_id, action)
        return True
    except (AppError, HTTPException):
        return False
