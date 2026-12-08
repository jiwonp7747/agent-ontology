"""정의서(RDF 변경 묶음) REST와 RDF 행 이력 조회. 승인·반려는 변경 목록 결정 경로를 쓴다."""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_ontology_service
from app.api.ontology_change_dependencies import Changes
from app.api.ontology_route import Actor, DefinitionRoute, Limit, Offset
from app.common.response import SuccessCode, api_success_response
from app.db.store import get_store
from app.service.ontology_approval_control import run_approval_work
from app.service.ontology_rdf_definitions import OntologyRdfDefinitionService
from app.service.ontology_rdf_models import (
    RdfDefinitionCreate,
    RdfDefinitionQuery,
    RdfDefinitionReview,
    RdfDefinitionSave,
    RdfTripleCountQuery,
    RdfTripleListQuery,
)


def get_definition_service(request: Request, changes: Changes):
    override = getattr(request.app.state, "ontology_rdf_definition_service_override", None)
    if override:
        return override
    store = get_store()
    return OntologyRdfDefinitionService(
        store.definitions(),
        store.triples(),
        changes,
        store.sources(),
        get_ontology_service(request),
    )


Service = Annotated[OntologyRdfDefinitionService, Depends(get_definition_service)]
# /api/ontology/rdf/{document_id}(폐기 안내) 경로보다 먼저 등록해야 한다(main.py).
router = APIRouter(prefix="/api/ontology/rdf", tags=["ontology-rdf"], route_class=DefinitionRoute)


class TripleFilters:
    """목록·건수 공통 query. 검증은 RdfTripleCountQuery가 한다(알 수 없는 query는 무시)."""

    def __init__(
        self,
        view: str = "current",
        origin: str | None = None,
        kind: str | None = None,
        subject: str | None = None,
        predicate: str | None = None,
        object: str | None = None,
        object_type: Annotated[str | None, Query(alias="objectType")] = None,
        object_language: Annotated[str | None, Query(alias="objectLanguage")] = None,
        object_datatype: Annotated[str | None, Query(alias="objectDatatype")] = None,
        source_id: Annotated[str | None, Query(alias="sourceId")] = None,
    ):
        self.values = {
            "view": view,
            "origin": origin,
            "kind": kind,
            "subject": subject,
            "predicate": predicate,
            "object": object,
            "objectType": object_type,
            "objectLanguage": object_language,
            "objectDatatype": object_datatype,
            "sourceId": source_id,
        }


Filters = Annotated[TripleFilters, Depends()]


# /triples/{triple_id} 보다 먼저 등록한다(count·deleted가 UUID 검증에 걸리지 않게).
@router.get("/triples")
async def list_triples(
    filters: Filters, service: Service, actor: Actor, limit: int = 50, offset: int = 0
):
    query = RdfTripleListQuery.model_validate({**filters.values, "limit": limit, "offset": offset})
    data = await asyncio.to_thread(service.list_triples, query)
    return api_success_response(SuccessCode.OK, data)


@router.get("/triples/count")
async def count_triples(filters: Filters, service: Service, actor: Actor):
    query = RdfTripleCountQuery.model_validate(filters.values)
    data = await asyncio.to_thread(service.count_triples, query)
    return api_success_response(SuccessCode.OK, data)


@router.get("/triples/deleted")
async def deleted_triples(service: Service, actor: Actor, limit: Limit = 50, offset: Offset = 0):
    data = await asyncio.to_thread(service.deleted_triples, limit, offset)
    return api_success_response(SuccessCode.OK, data)


@router.get("/triples/{triple_id}")
async def triple_detail(triple_id: UUID, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.triple_detail, str(triple_id))
    return api_success_response(SuccessCode.OK, data)


@router.get("/sources/{source_id}")
async def source_detail(source_id: str, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.source_detail, source_id)
    return api_success_response(SuccessCode.OK, data)


@router.get("/triples/{triple_id}/history")
async def triple_history(
    triple_id: UUID, service: Service, actor: Actor, limit: Limit = 50, offset: Offset = 0
):
    data = await asyncio.to_thread(service.triple_history, str(triple_id), limit, offset)
    return api_success_response(SuccessCode.OK, data)


@router.get("/definitions")
async def list_definitions(
    service: Service,
    actor: Actor,
    status: str | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
):
    query = RdfDefinitionQuery.model_validate({"status": status, "limit": limit, "offset": offset})
    data = await asyncio.to_thread(service.list, query.status, query.limit, query.offset)
    return api_success_response(SuccessCode.OK, data)


@router.post("/definitions")
async def create_definition(body: RdfDefinitionCreate, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.create, body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.get("/definitions/{definition_id}")
async def get_definition(definition_id: UUID, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.get, str(definition_id))
    return api_success_response(SuccessCode.OK, data)


@router.put("/definitions/{definition_id}/items")
async def save_definition(
    definition_id: UUID, body: RdfDefinitionSave, service: Service, actor: Actor
):
    data = await asyncio.to_thread(service.save, str(definition_id), body, actor)
    return api_success_response(SuccessCode.OK, data)


@router.post("/definitions/{definition_id}/review")
async def request_review(
    definition_id: UUID,
    body: RdfDefinitionReview,
    service: Service,
    actor: Actor,
    request: Request,
):
    data = await run_approval_work(service.review, str(definition_id), body, actor, request=request)
    return api_success_response(SuccessCode.OK, data)


@router.get("/definitions/{definition_id}/revisions")
async def definition_revisions(
    definition_id: UUID, service: Service, actor: Actor, limit: Limit = 20, offset: Offset = 0
):
    data = await asyncio.to_thread(service.revisions, str(definition_id), limit, offset)
    return api_success_response(SuccessCode.OK, data)
