"""정의서 작성·검토 요청과 변경 결정(승인·반려) MCP 도구(AGENT-388).

입력은 REST 본문과 같은 camelCase이고 모르는 필드는 거절한다(DefinitionModel). 응답은 REST의
data와 같다. 권한도 REST와 같다: 모든 도구는 MANAGE, 결정은 APPROVE가 더 필요하다.
"""

import asyncio
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.api.ontology_change_dependencies import get_change_service
from app.api.ontology_rdf_definitions import get_definition_service
from app.service.ontology_approval_control import run_approval_work
from app.service.ontology_change_models import DECISION_CHANNELS, ChangeDecision
from app.service.ontology_common_models import MARKDOWN_NOTE, DefinitionModel
from app.service.ontology_definition_access import require_approver
from app.service.ontology_rdf_models import (
    RdfDefinitionCreate,
    RdfDefinitionQuery,
    RdfDefinitionReview,
    RdfDefinitionSave,
)


class DefinitionRead(DefinitionModel):
    definition_id: UUID


class DefinitionSaveItems(RdfDefinitionSave):
    definition_id: UUID


class DefinitionRequestReview(RdfDefinitionReview):
    definition_id: UUID


class ChangeDecide(DefinitionModel):
    change_id: UUID
    decision: Literal["approve", "reject"]
    request_id: UUID
    expected_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(
        min_length=1, max_length=2000, description="승인·반려 사유. " + MARKDOWN_NOTE
    )
    # 생략하면 서버가 mcp로 기록한다. 권한 판단에는 쓰지 않는다.
    channel: Literal[DECISION_CHANNELS] | None = None


TOOLS = {
    "ontology_rdf_definition_create": (
        RdfDefinitionCreate,
        "정의서(RDF 변경 묶음)를 작성 중 상태로 만듭니다. items 원소는 action(add·update·remove·"
        "remove_all), kind, tripleId, subject, predicate, object{type,value,datatype?,language?}"
        "입니다. sourceType·sourceRef는 함께 지정합니다. copiedFrom은 반려된 정의서를 복제할 때만.",
    ),
    "ontology_rdf_definition_list": (
        RdfDefinitionQuery,
        "정의서 목록을 상태(drafting·review·approved·rejected)별로 조회합니다.",
    ),
    "ontology_rdf_definition_read": (
        DefinitionRead,
        "정의서 상세(제목·출처·상태·revision·항목·연결된 changeId)를 조회합니다.",
    ),
    "ontology_rdf_definition_save_items": (
        DefinitionSaveItems,
        "작성 중 정의서의 항목 전체를 바꿔 저장합니다(부분 저장 아님). expectedRevision이 최신이 "
        "아니면 REVISION_CONFLICT로 거절합니다. title·sourceType·sourceRef는 선택입니다.",
    ),
    "ontology_rdf_definition_request_review": (
        DefinitionRequestReview,
        "작성 중 정의서를 검증해 검토 대기 변경으로 올립니다. 결과의 changeId·digest로 결정합니다. "
        "같은 요청 재시도는 같은 requestId를 씁니다.",
    ),
    "ontology_change_decide": (
        ChangeDecide,
        "검토 대기 변경(정의서 반영·메타데이터 변경 등)을 승인(approve)하거나 반려(reject)합니다. "
        "APPROVE 권한이 필요합니다. expectedDigest가 현재 변경의 digest와 다르면 "
        "CHANGE_DIGEST_CONFLICT로 거절합니다. 같은 결정 재시도는 같은 requestId를 씁니다.",
    ),
}

WRITE_TOOLS = {
    "ontology_rdf_definition_create",
    "ontology_rdf_definition_save_items",
    "ontology_rdf_definition_request_review",
    "ontology_change_decide",
}


async def call_definition_tool(request, name, body, actor):
    changes = get_change_service(request)
    if name == "ontology_change_decide":
        # REST POST /changes/{id}/apply|reject와 같은 결정 경로다.
        reviewer = require_approver()
        decision = ChangeDecision(
            request_id=body.request_id,
            digest=body.expected_digest,
            reason=body.reason,
            channel=body.channel or "mcp",
        )
        action = "apply" if body.decision == "approve" else "reject"
        return await run_approval_work(
            changes.decide, str(body.change_id), decision, reviewer, action
        )
    service = get_definition_service(request, changes)
    if name == "ontology_rdf_definition_create":
        return await asyncio.to_thread(service.create, body, actor)
    if name == "ontology_rdf_definition_list":
        return await asyncio.to_thread(service.list, body.status, body.limit, body.offset)
    if name == "ontology_rdf_definition_read":
        return await asyncio.to_thread(service.get, str(body.definition_id))
    # DefinitionSaveItems·DefinitionRequestReview는 REST 본문 모델의 하위 클래스라 그대로 넘긴다.
    if name == "ontology_rdf_definition_save_items":
        return await asyncio.to_thread(service.save, str(body.definition_id), body, actor)
    return await run_approval_work(service.review, str(body.definition_id), body, actor)
