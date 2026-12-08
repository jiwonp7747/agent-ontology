from app.common.errors import AppError, ErrorCode
from app.security.models import Permission, RequestPrincipal


def authorize(principal: RequestPrincipal, resource_type: str, resource_id: str, action_code: str):
    if not principal.authorization_enabled:
        raise AppError(ErrorCode.PERMISSION_DENIED)
    if (
        Permission(resource_type, resource_id, action_code) in principal.permissions
        or Permission(resource_type, "*", action_code) in principal.permissions
    ):
        return
    raise AppError(ErrorCode.PERMISSION_DENIED)
