"""에이전트 제안과 사람 최종 확인의 입력 계약."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from app.service.ontology_common_models import MARKDOWN_NOTE, DefinitionModel


class ChangeProposal(DefinitionModel):
    request_id: UUID
    operation: str = Field(min_length=1, max_length=100)
    target_id: UUID | None = None
    arguments: dict


# 결정이 들어온 경로. 기록용이며 권한 판단에 쓰지 않는다(AGENT-388).
DECISION_CHANNELS = ("admin_screen", "seed_screen", "mcp", "agent_tool", "cli")


class ChangeDecision(DefinitionModel):
    request_id: UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(
        min_length=1, max_length=2000, description="승인·반려 사유. " + MARKDOWN_NOTE
    )
    channel: Literal[DECISION_CHANNELS] | None = None
