"""REST와 MCP에 공통으로 적용하는 인증 경계."""

from app.security.permissions import current_principal, require_permission


def definition_actor() -> str:
    require_permission("SYSTEM", "ONTOLOGY", "MANAGE")
    return current_principal().user_id


def require_approver() -> str:
    # 사람·에이전트·대리 토큰을 구별하지 않는다. 승인은 APPROVE 권한만 본다(AGENT-388).
    # 무엇을 승인하는지는 결정 요청의 digest를 현재 변경과 대조해 확인한다.
    require_permission("SYSTEM", "ONTOLOGY", "APPROVE")
    return current_principal().user_id
