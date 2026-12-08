"""RDF 트리플 제안·출처 예약과 승인된 행 snapshot 조회."""

import asyncio
from functools import partial
from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_ontology_service
from app.api.ontology_change_dependencies import Changes
from app.api.ontology_route import Actor, DefinitionRoute, Limit, Offset
from app.common.response import SuccessCode, api_success_response
from app.config.settings import get_settings
from app.db.store import get_store
from app.db.store_protocols import SyncPendingRepository
from app.service.ontology_approval_control import run_approval_work
from app.service.ontology_common import DefinitionError
from app.service.ontology_definition_access import definition_actor, require_approver
from app.service.ontology_rdf import OntologyRdfService, propose_bulk_turtle, propose_rdf
from app.service.ontology_rdf_graph import OntologyRdfGraphCache, graph_response
from app.service.ontology_rdf_graph_reader import StoredRdfGraph
from app.service.ontology_rdf_models import RdfBulkTurtle, RdfInfer, RdfPropose, RdfSourceRegister
from app.service.ontology_rdf_traversal import OntologyRdfTraversalService
from app.service.ontology_rdf_traversal_models import RdfTraverse


def get_rdf_service(request: Request):
    override = getattr(request.app.state, "ontology_rdf_service_override", None)
    if override:
        return override
    store = get_store()
    return OntologyRdfService(store.sources(), get_graph_cache(request), store.vocabulary())


_GRAPH_CACHE_LOCK = Lock()


def get_graph_cache(request: Request):
    override = getattr(request.app.state, "ontology_rdf_graph_cache_override", None)
    if override is not None:
        return override
    with _GRAPH_CACHE_LOCK:
        cache = getattr(request.app.state, "ontology_rdf_graph_cache", None)
        if cache is None:
            cache = OntologyRdfGraphCache(get_store().triples())
            request.app.state.ontology_rdf_graph_cache = cache
        return cache


_SEARCH_LOCK = Lock()


def get_search_service(request: Request):
    """프로세스마다 하나인 ontology_search 서비스(Pod 로컬 색인을 가진다, AGENT-414)."""
    override = getattr(request.app.state, "ontology_search_service_override", None)
    if override is not None:
        return override
    from app.db.ontology_search_index import SqliteSearchIndex
    from app.service.ontology_search import OntologySearchService

    app = request.app
    with _SEARCH_LOCK:
        service = getattr(app.state, "ontology_search_service", None)
        if service is None:
            settings = get_settings()
            service = OntologySearchService(
                get_store(settings).vocabulary(),
                lambda: get_ontology_service(
                    Request({"type": "http", "app": app})
                ).table_relations(),
                SqliteSearchIndex(settings.ontology_search_index_dir),
                metadata_fingerprint=lambda: get_ontology_service(
                    Request({"type": "http", "app": app})
                ).repository.metadata_fingerprint(),
                settings=settings,
            )
            app.state.ontology_search_service = service
        return service


def get_traversal_service(request: Request):
    definition_actor()
    override = getattr(request.app.state, "ontology_rdf_traversal_service_override", None)
    if override is not None:
        return override
    return OntologyRdfTraversalService(
        StoredRdfGraph(get_store().triples()), get_ontology_service(request)
    )


def get_ontology_traverse_service(request: Request):
    """질의 에이전트용 ontology_traverse(AGENT-414). 이름 찾기에 ontology_search 색인을 쓴다."""
    definition_actor()
    override = getattr(request.app.state, "ontology_traverse_service_override", None)
    if override is not None:
        return override
    from app.service.ontology_traverse import OntologyTraverseService

    return OntologyTraverseService(
        StoredRdfGraph(get_store().triples()),
        get_ontology_service(request),
        get_search_service(request),
    )


def get_describe_service(request: Request):
    """질의 에이전트용 ontology_describe(AGENT-414). MCP 도구와 조회 REST가 같이 쓴다."""
    from app.service.ontology_describe import OntologyDescribeService

    return OntologyDescribeService(
        get_rdf_service(request),
        get_ontology_service(request),
        lambda: get_search_service(request),
    )


Traversal = Annotated[OntologyRdfTraversalService, Depends(get_traversal_service)]
Service = Annotated[OntologyRdfService, Depends(get_rdf_service)]
router = APIRouter(prefix="/api/ontology/rdf", tags=["ontology-rdf"], route_class=DefinitionRoute)


@router.post("/proposals")
async def propose(body: RdfPropose, changes: Changes, actor: Actor, request: Request):
    data = await run_approval_work(propose_rdf, changes, body, actor, request=request)
    return api_success_response(SuccessCode.OK, data)


@router.post("/bulk-turtle")
async def bulk_turtle(body: RdfBulkTurtle, changes: Changes, actor: Actor, request: Request):
    data = await run_approval_work(propose_bulk_turtle, changes, body, actor, request=request)
    return api_success_response(SuccessCode.OK, data)


@router.post("/sources")
async def register_source(body: RdfSourceRegister, service: Service, actor: Actor):
    data = await asyncio.to_thread(service.register_source, body)
    return api_success_response(SuccessCode.OK, data)


@router.get("/sources")
async def search_sources(
    service: Service, actor: Actor, query: str = "", limit: Limit = 20, offset: Offset = 0
):
    from app.service.ontology_rdf_models import RdfSourceSearch

    body = RdfSourceSearch(query=query, limit=limit, offset=offset)
    data = await asyncio.to_thread(service.search_sources, body.query, body.limit, body.offset)
    return api_success_response(SuccessCode.OK, data)


@router.post("/inference")
async def infer(body: RdfInfer, request: Request, actor: Actor):
    def read():
        deadline = monotonic() + get_settings().rdf_read_seconds
        cache = get_graph_cache(request)
        with cache.borrow(deadline=deadline) as snapshot:

            def check():
                return cache.check(deadline)

            return graph_response(snapshot.inference_response(check), check)

    return await asyncio.to_thread(read)


@router.post("/traverse")
async def traverse(body: RdfTraverse, service: Traversal, actor: Actor):
    return await asyncio.to_thread(service.traverse, body, render=graph_response)


@router.get("/vocabulary")
async def vocabulary(
    service: Service,
    actor: Actor,
    kind: str | None = None,
    origin: str | None = None,
    query: str = "",
    iri: str | None = None,
    missing_description: Annotated[bool, Query(alias="missingDescription")] = False,
    contains: str | None = None,
    limit: int = 500,
    offset: int = 0,
):
    """어휘 목록. query·iri는 전체 정확 일치이고, contains는 이름 일부(2글자 이상, 건수 없이
    termHasMore만 준다, AGENT-403)다."""
    from app.service.ontology_rdf_models import RdfVocabularyFilter

    filters = RdfVocabularyFilter.model_validate(
        {
            "kind": kind,
            "origin": origin,
            "query": query,
            "iri": iri,
            "missingDescription": missing_description,
            "contains": contains,
            "limit": limit,
            "offset": offset,
        }
    )
    data = await asyncio.to_thread(service.vocabulary, query=filters)
    return api_success_response(SuccessCode.OK, data)


@router.get("/vocabulary/count")
async def vocabulary_count(
    service: Service,
    actor: Actor,
    kind: str | None = None,
    origin: str | None = None,
    query: str = "",
    iri: str | None = None,
    missing_description: Annotated[bool, Query(alias="missingDescription")] = False,
):
    """어휘 목록과 같은 조건의 건수. "설명 없음" 목록은 termTotal 없이 오므로 이것으로 센다(U20)."""
    from app.service.ontology_rdf_models import RdfVocabularyFilter

    filters = RdfVocabularyFilter.model_validate(
        {
            "kind": kind,
            "origin": origin,
            "query": query,
            "iri": iri,
            "missingDescription": missing_description,
        }
    )
    data = await asyncio.to_thread(service.vocabulary_count, filters)
    return api_success_response(SuccessCode.OK, data)


@router.get("/vocabulary/term")
async def vocabulary_term(request: Request, service: Service, actor: Actor, iri: str):
    from app.service.ontology_rdf_models import RdfVocabularyTerm

    body = RdfVocabularyTerm.model_validate({"iri": iri})
    ontology = get_ontology_service(request)
    data = await asyncio.to_thread(
        service.vocabulary_term, body.iri, metadata=ontology.rdf_term_metadata
    )
    return api_success_response(SuccessCode.OK, data)


@router.get("/vocabulary/term/usage")
async def vocabulary_usage(service: Service, actor: Actor, iri: str):
    from app.service.ontology_rdf_models import RdfVocabularyTerm

    body = RdfVocabularyTerm.model_validate({"iri": iri})
    data = await asyncio.to_thread(service.vocabulary_usage, body.iri)
    return api_success_response(SuccessCode.OK, data)


@router.get("/dangling")
async def dangling(request: Request, service: Service, actor: Actor):
    """원본 없음 자동 행(이전 어휘 응답의 danglingReferences). AGENT-401 동기화 화면이 대신한다."""
    ontology = get_ontology_service(request)
    data = await asyncio.to_thread(service.dangling, ontology.metadata_source_refs)
    return api_success_response(SuccessCode.OK, data)


@router.post("/metadata-resync")
async def metadata_resync(
    changes: Changes,
    actor: Actor,
    request: Request,
    dry_run: Annotated[bool, Query(alias="dryRun")] = False,
):
    """자동 행 다시 맞추기: 현재 메타데이터로 RDF 자동 행을 맞춘다(온톨로지 승인 권한).

    dryRun=true면 같은 계산을 하고 되돌려 바뀔 행 수만 돌려준다.
    """
    approver = require_approver()
    data = await run_approval_work(
        partial(changes.resync_metadata, dry_run=dry_run), approver, request=request
    )
    return api_success_response(SuccessCode.OK, data)


def get_sync_pending_repository(request: Request):
    override = getattr(request.app.state, "ontology_rdf_sync_pending_override", None)
    return override or get_store().sync_pending()


@router.get("/metadata-sync/status")
async def metadata_sync_status(
    actor: Actor,
    pending: Annotated[SyncPendingRepository, Depends(get_sync_pending_repository)],
):
    """메타데이터를 바꾼 뒤 RDF 자동 행에 아직 반영하지 않은(동기화 대기) 원본 수(AGENT-401).

    앱 경로의 메타데이터·데이터소스 이름 변경만 센다. 0이어도 메타데이터에서 삭제된 원본이 남긴
    행은 원본 없음 목록(`GET /dangling`)에서 따로 본다."""
    data = await asyncio.to_thread(pending.status)
    return api_success_response(SuccessCode.OK, data)


def document_api_removed():
    raise DefinitionError(
        410,
        "RDF_DOCUMENT_API_REMOVED",
        "문서 API는 폐기됐습니다. 출처 검색과 전체 snapshot 조회를 사용하세요",
    )


@router.get("")
async def list_documents(actor: Actor):
    document_api_removed()


@router.get("/{document_id}")
@router.get("/{document_id}/revisions")
@router.get("/{document_id}/export")
async def removed_document(document_id: str, actor: Actor):
    document_api_removed()
