"""질의 에이전트 도구와 같은 조회 REST(AGENT-429).

`ontology_search`·`ontology_describe`·`ontology_traverse` MCP 도구와 같은 입력 모델과 같은 서비스
함수를 부르고, 도구 JSON을 그대로 `data`에 담는다. 쓰기는 없다. 검색 색인은 Pod 로컬이라 아직
없으면 503 `ONTOLOGY_SEARCH_NOT_READY`다.
"""

import asyncio

from fastapi import APIRouter, Request

from app.api.ontology_rdf import (
    get_describe_service,
    get_ontology_traverse_service,
    get_search_service,
)
from app.api.ontology_route import Actor, DefinitionRoute
from app.common.response import SuccessCode, api_success_response
from app.service.ontology_describe import OntologyDescribe
from app.service.ontology_search import OntologySearch
from app.service.ontology_traverse import OntologyTraverse

router = APIRouter(prefix="/api/ontology", tags=["ontology-query"], route_class=DefinitionRoute)


@router.post("/search")
async def search(body: OntologySearch, request: Request, actor: Actor):
    data = await asyncio.to_thread(get_search_service(request).search, body)
    return api_success_response(SuccessCode.OK, data)


@router.post("/describe")
async def describe(body: OntologyDescribe, request: Request, actor: Actor):
    data = await asyncio.to_thread(get_describe_service(request).describe, body)
    return api_success_response(SuccessCode.OK, data)


@router.post("/traverse")
async def traverse(body: OntologyTraverse, request: Request, actor: Actor):
    data = await asyncio.to_thread(get_ontology_traverse_service(request).traverse, body)
    return api_success_response(SuccessCode.OK, data)
