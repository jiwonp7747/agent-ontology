"""변경 목록 조회와 승인 권한(APPROVE)을 가진 주체의 최종 결정."""

import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.api.ontology_change_dependencies import Changes
from app.api.ontology_route import Actor, DefinitionRoute, Limit, Offset
from app.common.response import SuccessCode, api_success_response
from app.service.ontology_approval_control import run_approval_work
from app.service.ontology_change_models import ChangeDecision, ChangeProposal
from app.service.ontology_definition_access import require_approver

router = APIRouter(
    prefix="/api/ontology/changes", tags=["ontology-changes"], route_class=DefinitionRoute
)


@router.get("")
async def list_changes(
    service: Changes,
    actor: Actor,
    limit: Limit = 20,
    offset: Offset = 0,
    status: Literal["pending", "applied", "rejected"] | None = None,
    operation: Annotated[str | None, Query(pattern=r"^[a-z_]{1,64}$")] = None,
):
    data = await asyncio.to_thread(service.list, limit, offset, status, operation)
    return api_success_response(SuccessCode.OK, data)


@router.post("")
async def propose_change(
    body: ChangeProposal, service: Changes, actor: Actor, request: Request
):
    data = await run_approval_work(service.propose, body, actor, request=request)
    return api_success_response(SuccessCode.OK, data)


@router.get("/{change_id}")
async def get_change(change_id: UUID, service: Changes, actor: Actor):
    data = await asyncio.to_thread(service.get, str(change_id))
    return api_success_response(SuccessCode.OK, data)


@router.post("/{change_id}/apply")
@router.post("/{change_id}/reject")
async def decide_change(
    change_id: UUID, body: ChangeDecision, request: Request, service: Changes, actor: Actor
):
    action = request.url.path.rsplit("/", 1)[-1]
    reviewer = require_approver()
    data = await run_approval_work(
        service.decide, str(change_id), body, reviewer, action, request=request
    )
    return api_success_response(SuccessCode.OK, data)
