from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True)
class BaseCode:
    http_status: int
    code: int
    message: str


class ErrorCode(Enum):
    PERMISSION_DENIED = BaseCode(403, 403, "이 작업을 수행할 권한이 없습니다")
    HTTP_ERROR = BaseCode(400, 400, "요청 처리 중 오류가 발생했습니다")
    VALIDATION_ERROR = BaseCode(422, 422, "요청 값이 올바르지 않습니다")
    INTERNAL_SERVER_ERROR = BaseCode(500, 500, "서버 오류가 발생했습니다")
    SESSION_NOT_FOUND = BaseCode(404, 1500, "세션을 찾을 수 없습니다")
    SESSION_AGENT_MISMATCH = BaseCode(
        409, 1501, "세션에 연결된 에이전트와 요청이 다릅니다. 새 세션을 생성하세요"
    )
    SESSION_HISTORY_EXPIRED = BaseCode(
        410,
        1502,
        "대화 기록은 일정 기간만 보관됩니다. "
        "보관 기간이 지나 이 대화를 이어갈 수 없으니 새 세션에서 다시 시도해 주세요",
    )
    MODEL_NOT_FOUND = BaseCode(404, 1800, "모델을 찾을 수 없습니다")
    MODEL_ALREADY_EXISTS = BaseCode(409, 1801, "이미 존재하는 모델입니다")
    CHART_NOT_FOUND = BaseCode(404, 1700, "차트를 찾을 수 없습니다 (만료 또는 미존재)")
    TABLE_NOT_FOUND = BaseCode(404, 1701, "테이블 데이터를 찾을 수 없습니다 (만료 또는 미존재)")
    DB_UNAVAILABLE = BaseCode(503, 1600, "데이터베이스에 연결할 수 없습니다")
    SKILL_NOT_FOUND = BaseCode(404, 1900, "스킬을 찾을 수 없습니다")
    SKILL_ALREADY_EXISTS = BaseCode(409, 1901, "이미 존재하는 스킬입니다")
    SKILL_INVALID_UPLOAD = BaseCode(422, 1902, "스킬 업로드 형식이 올바르지 않습니다")
    SKILL_GIT_READ_ONLY = BaseCode(409, 1903, "Git 관리 스킬은 직접 변경할 수 없습니다")
    SKILL_MARKETPLACE_NOT_FOUND = BaseCode(404, 1910, "Marketplace를 찾을 수 없습니다")
    SKILL_MARKETPLACE_ALREADY_EXISTS = BaseCode(409, 1911, "이미 존재하는 Marketplace입니다")
    SKILL_MARKETPLACE_SYNC_FAILED = BaseCode(422, 1912, "Marketplace 동기화에 실패했습니다")
    TOOL_NOT_FOUND = BaseCode(404, 2000, "Tool을 찾을 수 없습니다")
    TOOL_ALREADY_EXISTS = BaseCode(409, 2001, "이미 존재하는 Tool입니다")
    PROMPT_NOT_FOUND = BaseCode(404, 2100, "Prompt를 찾을 수 없습니다")
    PROMPT_ALREADY_EXISTS = BaseCode(409, 2101, "이미 존재하는 Prompt입니다")
    PROMPT_HAS_CHILDREN = BaseCode(409, 2102, "자식 Prompt가 있어 삭제할 수 없습니다")
    LLM_PROVIDER_NOT_FOUND = BaseCode(404, 2200, "LLM provider를 찾을 수 없습니다")
    # LLM 호출 실패 — {provider}는 모델 경계에서 provider 등록명(없으면 유형)으로 채운다.
    LLM_STREAM_TIMEOUT = BaseCode(
        504,
        2210,
        "{provider} LLM 제공처 응답이 지연되어 중단되었습니다. 잠시 후 다시 시도해 주세요",
    )
    LLM_CONNECTION_FAILED = BaseCode(
        503, 2211, "{provider} LLM 제공처에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요"
    )
    LLM_RATE_LIMITED = BaseCode(
        429,
        2212,
        "{provider} LLM 제공처 요청이 많아 처리가 제한되었습니다. 잠시 후 다시 시도해 주세요",
    )
    LLM_PROVIDER_ERROR = BaseCode(502, 2213, "{provider} LLM 제공처에서 오류가 발생했습니다")
    LLM_AUTH_FAILED = BaseCode(
        502, 2214, "{provider} LLM 제공처 인증에 실패했습니다. 관리자에게 문의하세요"
    )
    LLM_CONTEXT_LIMIT = BaseCode(
        422, 2215, "대화가 너무 길어 처리할 수 없습니다. 새 대화에서 다시 시도해 주세요"
    )
    LLM_INVALID_RESPONSE = BaseCode(
        502, 2216, "모델 응답을 해석하지 못했습니다. 다시 시도해 주세요"
    )
    ONTOLOGY_CONFLICT = BaseCode(409, 2302, "온톨로지 revision 또는 참조가 충돌합니다")
    ONTOLOGY_TYPE_NOT_FOUND = BaseCode(404, 2300, "온톨로지 객체 타입을 찾을 수 없습니다")
    ONTOLOGY_INSTANCE_NOT_FOUND = BaseCode(404, 2301, "온톨로지 인스턴스를 찾을 수 없습니다")
    AGENT_NOT_FOUND = BaseCode(404, 2400, "에이전트를 찾을 수 없습니다")
    AGENT_ALREADY_EXISTS = BaseCode(409, 2401, "이미 존재하는 에이전트입니다")
    MCP_SERVER_NOT_FOUND = BaseCode(404, 2500, "MCP 서버를 찾을 수 없습니다")
    MCP_SERVER_ALREADY_EXISTS = BaseCode(409, 2501, "이미 존재하는 MCP 서버 키입니다")


class AppError(Exception):
    def __init__(self, code: ErrorCode, description: str | None = None) -> None:
        self.code = code
        self.definition = code.value
        self.description = description or self.definition.message
        super().__init__(self.description)
