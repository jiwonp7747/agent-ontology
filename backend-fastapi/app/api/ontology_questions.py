"""CQ 등록, 선택 검증, 질문별 이력 API."""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_metadata_candidates, get_ontology_service
from app.api.ontology_change_dependencies import Changes
from app.api.ontology_route import Actor, DefinitionRoute, Limit, Offset
from app.common.response import SuccessCode, api_success_response
from app.db.store import get_store
from app.service.ontology_changes import stage_change
from app.service.ontology_common import DefinitionError
from app.service.ontology_definition_access import require_approver
from app.service.ontology_question_method_models import STATUSES, CqConfirm, CqList, CqRegister
from app.service.ontology_question_models import (
    AssessmentCommand,
    FailureCommand,
    IncompleteCommand,
    MethodResultCommand,
    ObservationCommand,
    QuestionCreate,
    QuestionDeleteBatch,
    QuestionUpdate,
    ReplayClaim,
    ReplayResults,
    ValidationStart,
)
from app.service.ontology_questions import OntologyQuestionService

router = APIRouter(
    prefix="/api/ontology/questions", tags=["ontology-questions"], route_class=DefinitionRoute
)


def get_service(request: Request, metadata: Annotated[object, Depends(get_metadata_candidates)]):
    override = getattr(request.app.state, "ontology_question_service_override", None)
    if override:
        return override
    store = get_store()
    return OntologyQuestionService(
        store.questions(),
        metadata,
        get_ontology_service(request),
        graph_version=store.triples().version,
    )


Service = Annotated[OntologyQuestionService, Depends(get_service)]


@router.get("")
async def list_questions(
    service: Service,
    actor: Actor,
    limit: Limit = 20,
    offset: Offset = 0,
    q: str = Query(default="", max_length=200),
):
    data = await asyncio.to_thread(service.list, limit, offset, q)
    return api_success_response(SuccessCode.OK, data)


@router.get("/methods")
async def list_methods(
    service: Service,
    actor: Actor,
    status: Annotated[list[str] | None, Query(max_length=4)] = None,
    q: str = Query(default="", max_length=200),
    limit: Limit = 20,
    offset: Offset = 0,
):
    """화면용 CQ 목록(요약). MCP ontology_cq_list와 같은 응답이다."""
    status = status or []
    unknown = [value for value in status if value not in STATUSES]
    if unknown:
        raise DefinitionError(422, "INVALID_STATUS", f"알 수 없는 상태입니다: {unknown[0]}")
    body = CqList(status=status, q=q, limit=limit, offset=offset)
    data = await asyncio.to_thread(service.list_summary, body)
    return api_success_response(SuccessCode.OK, data)


@router.post("/register")
async def register_question(body: CqRegister, service: Service, actor: Actor):
    """승인 절차 없이 CQ를 등록한다(MCP ontology_cq_register와 같다). 같은 질문은 created=false."""
    data = await asyncio.to_thread(service.register, body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("")
async def create_question(body: QuestionCreate, service: Service, actor: Actor, changes: Changes):
    data = await asyncio.to_thread(
        stage_change, changes, "cq_create", body.model_dump(mode="json", by_alias=True), actor
    )
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations")
async def start_validation(body: ValidationStart, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.start, body, actor, body.execution_snapshot)
    return api_success_response(SuccessCode.OK, data)


@router.get("/validations/{validation_id}")
async def get_validation(validation_id: UUID, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.validation, str(validation_id), actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations/{validation_id}/observations")
async def observe(validation_id: UUID, body: ObservationCommand, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.observe, str(validation_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations/{validation_id}/result")
async def submit(validation_id: UUID, body: AssessmentCommand, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.submit, str(validation_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations/{validation_id}/method-result")
async def submit_method(
    validation_id: UUID, body: MethodResultCommand, service: Service, actor: Actor
):
    data = await asyncio.to_thread(service.submit_method, str(validation_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations/{validation_id}/incomplete")
async def incomplete(validation_id: UUID, body: IncompleteCommand, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.incomplete, str(validation_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/validations/{validation_id}/fail")
async def fail(validation_id: UUID, body: FailureCommand, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.fail, str(validation_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/delete")
async def delete_questions(body: QuestionDeleteBatch, actor: Actor, changes: Changes):
    data = await asyncio.to_thread(
        stage_change, changes, "cq_delete_many", body.model_dump(mode="json", by_alias=True), actor
    )
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}")
async def get_question(question_id: UUID, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.get, str(question_id))
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}/method")
async def get_method(question_id: UUID, service: Service, actor: Actor):
    """질문과 저장된 재현 방법(MCP ontology_cq_read와 같다). needsRecheck 포함."""
    data = await asyncio.to_thread(service.read_method, str(question_id))
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}/method/versions")
async def method_versions(
    question_id: UUID, service: Service, actor: Actor, limit: Limit = 20, offset: Offset = 0
):
    """지난 재현 방법 판 목록(최근 판부터). 최신 판은 /method로 읽는다."""
    data = await asyncio.to_thread(service.list_method_versions, str(question_id), limit, offset)
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}/method/versions/{method_id}")
async def method_version(question_id: UUID, method_id: UUID, service: Service, actor: Actor):
    """지난 판 하나의 본문(읽기 전용). 예시는 /examples?methodId=로 읽는다."""
    data = await asyncio.to_thread(service.read_method_version, str(question_id), str(method_id))
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}/examples")
async def method_examples(
    question_id: UUID,
    service: Service,
    actor: Actor,
    limit: Limit = 20,
    offset: Offset = 0,
    method_id: Annotated[UUID | None, Query(alias="methodId")] = None,
):
    """재현 방법 판(기본은 최신 판)의 실행 예시 페이지. 예시에는 실제 데이터 값이 들어 있다."""
    data = await asyncio.to_thread(
        service.list_examples,
        str(question_id),
        limit,
        offset,
        str(method_id) if method_id else None,
    )
    return api_success_response(SuccessCode.OK, data)


@router.patch("/{question_id}")
async def update_question(
    question_id: UUID, body: QuestionUpdate, service: Service, actor: Actor, changes: Changes
):
    data = await asyncio.to_thread(
        stage_change,
        changes,
        "cq_update",
        body.model_dump(mode="json", by_alias=True),
        actor,
        str(question_id),
    )
    return api_success_response(SuccessCode.OK, data)


@router.post("/{question_id}/replay-lease")
async def claim_replay(question_id: UUID, body: ReplayClaim, service: Service, actor: Actor):
    """로직 검증 작업 잠금(AGENT-517). 같은 질문의 다른 로직 검증·CQ 검증이 돌면 409다."""
    data = await asyncio.to_thread(service.claim_replay, str(question_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.delete("/{question_id}/replay-lease/{lease_id}")
async def release_replay(question_id: UUID, lease_id: UUID, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.release_replay, str(question_id), lease_id)
    return api_success_response(SuccessCode.OK, data)


@router.post("/{question_id}/replay-results")
async def record_replay(question_id: UUID, body: ReplayResults, service: Service, actor: Actor):
    """플랫폼 로직 검증 결과(AGENT-517). 예시별 마지막 결과만 남기고 방법은 바꾸지 않는다."""
    data = await asyncio.to_thread(service.record_replay, str(question_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/{question_id}/confirm")
async def confirm_question(question_id: UUID, body: CqConfirm, service: Service, actor: Actor):
    """사람이 에이전트가 찾은 재현 방법을 확인한다. MCP에는 같은 도구가 없다."""
    reviewer = require_approver()
    data = await asyncio.to_thread(
        service.confirm, str(question_id), body.expected_method_revision, reviewer
    )
    return api_success_response(SuccessCode.OK, data)


@router.get("/{question_id}/history")
async def question_history(
    question_id: UUID, service: Service, actor: Actor, limit: Limit = 20, offset: Offset = 0
):
    data = await asyncio.to_thread(service.history, str(question_id), limit, offset)
    return api_success_response(SuccessCode.OK, data)
