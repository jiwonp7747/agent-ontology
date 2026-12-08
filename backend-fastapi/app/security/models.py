from dataclasses import dataclass, field
from enum import StrEnum


class AuthnMode(StrEnum):
    DISABLED = "DISABLED"
    UPSTREAM = "UPSTREAM"
    JWT = "JWT"


class AuthzMode(StrEnum):
    DISABLED = "DISABLED"
    COMPATIBLE = "COMPATIBLE"
    REQUIRED = "REQUIRED"


@dataclass(frozen=True, slots=True)
class Permission:
    resource_type: str
    resource_id: str
    action_code: str

    def __post_init__(self) -> None:
        if not all((self.resource_type, self.resource_id, self.action_code)):
            raise ValueError("권한의 타입, 대상 ID, 행동은 필수입니다")
        if self.resource_type == "*" or self.action_code == "*":
            raise ValueError("전체 허용은 대상 ID에만 지정할 수 있습니다")


@dataclass(frozen=True, slots=True)
class RequestPrincipal:
    user_id: str
    authn_mode: AuthnMode
    authorization_enabled: bool
    permissions: frozenset[Permission] = field(default_factory=frozenset, repr=False)

    def __post_init__(self) -> None:
        if not self.user_id or not self.user_id.strip():
            raise ValueError("사용자 ID는 필수입니다")
        # 호출자가 mutable set을 전달해도 실행 중 권한이 바뀌지 않는다.
        object.__setattr__(self, "permissions", frozenset(self.permissions))
