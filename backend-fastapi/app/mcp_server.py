"""메타데이터·조회·변경 확인과 명시적 RDF 도구를 제공한다."""

import asyncio
import json
import logging
import re
import types as pytypes
from typing import Annotated, Literal, Union, get_args, get_origin
from uuid import UUID

import mcp.types as types
from fastapi import HTTPException
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, ValidationError

from app.api.deps import get_ontology_service
from app.api.ontology_change_dependencies import get_change_service
from app.api.ontology_rdf import (
    get_describe_service,
    get_ontology_traverse_service,
    get_rdf_service,
    get_search_service,
    get_traversal_service,
)
from app.api.ontology_rdf_definitions import get_definition_service
from app.common.errors import AppError
from app.db.store_errors import StoreError, StoreIntegrityError
from app.ontology_definition_mcp import TOOLS as DEFINITION_TOOLS
from app.ontology_definition_mcp import WRITE_TOOLS as DEFINITION_WRITE_TOOLS
from app.ontology_definition_mcp import call_definition_tool
from app.ontology_question_mcp import READ_TOOLS as CQ_READ_TOOLS
from app.ontology_question_mcp import TOOLS as CQ_TOOLS
from app.ontology_question_mcp import call_question_tool
from app.security.middleware import auth_disabled_hosts
from app.service.ontology_approval_control import run_approval_work
from app.service.ontology_change_summary import summarize_change
from app.service.ontology_changes import stage_change
from app.service.ontology_common import DefinitionError
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_definition_access import definition_actor
from app.service.ontology_describe import OntologyDescribe
from app.service.ontology_metadata import OntologyConflictError
from app.service.ontology_rdf import propose_bulk_turtle, propose_rdf
from app.service.ontology_rdf_models import (
    RdfBulkTurtle,
    RdfDangling,
    RdfPropose,
    RdfSourceRegister,
    RdfSourceSearch,
    RdfTripleCountQuery,
    RdfTripleListQuery,
    RdfVocabularyFilter,
    RdfVocabularyTerm,
)
from app.service.ontology_rdf_traversal_models import RdfTraverse
from app.service.ontology_search import OntologySearch
from app.service.ontology_service import (
    OntologyConstraintError,
    OntologyDatasourceError,
    OntologyError,
    OntologyInputError,
    OntologyInstanceNotFoundError,
    OntologyMetadataError,
    OntologyQueryTimeoutError,
    OntologyRangeError,
    OntologyTypeNotFoundError,
)
from app.service.ontology_tool_catalog import (
    METADATA_TOOLS,
    READ_TOOLS,
    execute_metadata_tool,
    resolve_tool_arguments,
)
from app.service.ontology_traverse import OntologyTraverse


class ChangeList(DefinitionModel):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    # 반영을 기다리는 변경만 보거나 반영·반려된 것만 볼 때 쓴다.
    status: Literal["pending", "applied", "rejected"] | None = None


class ChangeRead(DefinitionModel):
    change_id: UUID


CHANGE_TOOLS = {
    "ontology_change_list": (
        ChangeList,
        "온톨로지 변경 목록을 요약형(changeId·operation·targetId·status·시각·reason)으로 "
        "조회합니다. status(pending|applied|rejected)로 거를 수 있습니다. 전체 내용은 "
        "ontology_change_read로 봅니다.",
    ),
    "ontology_change_read": (
        ChangeRead,
        "변경 하나의 전체 내용(변경 전 상태·미리보기·결과)과 검토·반영 상태를 확인합니다.",
    ),
}

RDF_TOOLS = {
    "ontology_rdf_propose": (
        RdfPropose,
        "출처 하나의 트리플 추가·삭제를 제안합니다. RDF 승인 정책에 따라 반영됩니다.",
    ),
    "ontology_rdf_source_register": (
        RdfSourceRegister,
        "안정된 출처 식별자를 등록하거나 발급합니다.",
    ),
    "ontology_rdf_source_search": (RdfSourceSearch, "출처를 제목으로 찾습니다."),
    "ontology_rdf_bulk_turtle": (RdfBulkTurtle, "Turtle을 트리플 추가 제안으로 변환합니다."),
    "ontology_rdf_vocabulary": (
        RdfVocabularyFilter,
        "온톨로지 어휘 목록을 읽습니다: 서버 기본·표준 어휘, 메타데이터의 클래스·관계·데이터소스·"
        "테이블·컬럼·속성, rdf:type으로 선언된 사용자 어휘(이름·동의어·설명 첫 줄)와 전체 개수. "
        "query는 이름(label·altLabel) 또는 IRI 전체 정확 일치이며 부분 일치는 없습니다. "
        "새 어휘를 만들기 전에 정확한 이름이나 IRI로 기존 어휘를 찾아 재사용하세요. "
        "kind·origin·query·iri·missingDescription·limit(기본 50)·offset으로 거릅니다. "
        "말로 어휘를 찾을 때는 ontology_search를 쓰세요. "
        "missingDescription=true면 건수를 세지 않아 termTotal이 null입니다(쪽은 hasMore 대신 "
        "terms 수가 limit보다 적은지로 끝을 압니다). "
        "트리플별 출처·사용 위치는 ontology_rdf_triple_list로 봅니다.",
    ),
    "ontology_rdf_vocabulary_term": (
        RdfVocabularyTerm,
        "어휘 하나(iri 정확 일치)의 상세를 읽습니다: 선언·이름·동의어·설명(출처별, 정의서 설명이 "
        "위)·나가는·들어오는 스키마 연결·인스턴스·사용 예. 등록 타입 클래스면 typeClass(매핑 "
        "테이블), 테이블 관계면 relation(방향·출발·대상 타입·domain·range·역관계·조인 키)을 "
        "함께 줍니다. 선언이 없는 IRI도 declared=false로 엽니다. includeUsage=true면 주어·술어·"
        "목적어 위치별 현재 직접 행 수(usage)도 셉니다. iri는 rdf:·rdfs:·owl:·skos:·xsd:·aip: "
        "접두사 형태도 받습니다.",
    ),
    "ontology_rdf_dangling": (
        RdfDangling,
        "원본 없음 자동 행을 읽습니다: 메타데이터에서 지워진 항목(타입·속성·관계·데이터소스)이 "
        "만든 자동 행이 남은 출처별 건수·주소 예(danglingReferences)와 과거 매핑 어휘를 술어로 쓴 "
        "출처(legacyMappingSources). 행이 남은 출처를 식별자 순으로 최대 200개만 주며 "
        "danglingTotal(지금 메타데이터에 없는 출처 수, 행이 이미 지워진 출처 포함)·truncated를 "
        "함께 줍니다. 그 출처의 행은 ontology_rdf_triple_list의 sourceId로 봅니다.",
    ),
    "ontology_rdf_triple_list": (
        RdfTripleListQuery,
        "저장된 트리플을 DB에서 한 쪽씩 읽습니다(TRIPLE_ID 순, 삭제된 행은 최근 삭제 순: "
        "그래프 버전 내림차순, 같은 버전 안에서 TRIPLE_ID 내림차순). "
        "view(current|deleted)·origin(extracted|inferred)·kind·subject·predicate·object"
        "(값 전체 정확 일치, 목적어는 IRI와 글자 값 모두)·objectType·objectLanguage·"
        "objectDatatype·sourceId·limit(≤200)·offset으로 거릅니다. 전체 건수는 "
        "ontology_rdf_triple_count로 셉니다.",
    ),
    "ontology_rdf_triple_count": (
        RdfTripleCountQuery,
        "ontology_rdf_triple_list와 같은 조건의 트리플 수를 셉니다. 시간 제한을 넘으면 "
        "RDF_COUNT_TIMEOUT으로 실패하니 조건을 좁혀 다시 시도하세요.",
    ),
    "ontology_rdf_traverse": (
        RdfTraverse,
        "저장된 전체 추론 snapshot을 메모리 순회하고 출처·graphVersion·잘림을 반환합니다.",
    ),
}

SEARCH_TOOLS = {
    "ontology_search": (
        OntologySearch,
        "온톨로지에 등록된 어휘(클래스·관계·속성, 요청하면 테이블·컬럼)만 찾습니다. 질의마다 "
        "키워드(형태소)와 의미 검색을 함께 하고, 이름 전체 일치를 먼저 보인 뒤 순위를 합쳐 hits를 "
        "줍니다. queries는 구나 문장 1~5개, kinds 기본값은 class·relation·property, top_k는 "
        "질의마다 보일 수(기본 5)입니다. kinds가 기본값이면 속성·관계에 걸린 것도 소속 클래스"
        "(관계는 출발 클래스) hit 하나로 묶고, 그 클래스 자신에 없는 검색어 낱말로 걸린 속성·관계 "
        "이름을 properties·relations에 각각 최대 5개 보입니다. 클래스 자신은 이름·키워드로 "
        "걸리지 않고 속성·관계 덕분에 올라온 hit은 viaMembers=true입니다. kinds를 좁히면 "
        "종류별 hit 그대로입니다. "
        "hit의 match는 그 hit 자신의 일치로 name(이름 완전 일치)·synonym(동의어 altLabel 일치)·"
        "keyword(그 밖의 키워드 일치: 이름 일부·설명·테이블 이름, 묶인 속성·관계 등)·semantic"
        "(임베딩으로만 찾음)이고, 키워드로 걸렸으면서 의미 검색에도 걸리면 "
        "alsoSemantic=true입니다. 클래스는 table, 관계는 from·to를 함께 줍니다. 키워드로 더 찾은 "
        "것이 있으면 more=true입니다. semantic=false면 임베딩 모델을 쓸 수 없어 키워드만으로 찾은 "
        "결과입니다. 색인 준비 중이면 ONTOLOGY_SEARCH_NOT_READY이니 잠시 후 다시 부르세요.\n"
        "constrained: true인 클래스는 ontology_describe의 query 항목에 따라 조회해야 합니다"
        "(범위 조건 상태가 미확인인 클래스도 포함).\n"
        "그 항목을 아직 보지 않았다면 SQL을 쓰기 전에 ontology_describe를 먼저 호출하세요.",
    ),
    "ontology_describe": (
        OntologyDescribe,
        "어휘 1~5개의 상세를 한 번에 읽습니다. iris에는 IRI(rdfs: 같은 접두사 형태 포함) 또는 "
        "이름(label·altLabel·apiName 전체 일치, 대소문자 무시)을 넣습니다. 클래스는 label·"
        "altLabels·description·table(스키마.테이블)·key(PK 컬럼)·properties[name·label·column·"
        "type·note]·relations[label·to·toIri·관계 API 이름 relation·direction(forward/inverse)·join·cardinality](20개까지, 넘으면 more=true와 "
        "relationTotal)·"
        "source(datasource·dbType)와 조회 제약 query(rangeCondition·rangeRequired·rangeColumn·"
        "guide·maxHops·rowIri, 있으면 maxRangeDays)를 줍니다. "
        "maxHops는 서버가 직접 읽는 조회(화면·역량 질문 검증)에만 적용되고 원본 SQL 조인에는 "
        "적용되지 않습니다. 원본 SQL을 쓰기 전에 query를 지키세요: "
        "등록된 조건만 걸고 등록되지 않은 조건을 임의로 붙이지 마세요. rangeCondition이 "
        "required면 rangeColumn에 maxRangeDays 이내 기간 조건을 반드시 걸고(질문에 기간이 없으면 "
        "부족한 조건을 설명하고 멈춤), optional이면 질문에 기간이 있을 때만 걸고, not_needed면 "
        "식별자와 행 상한만으로 조회하고, unconfirmed면 기간 조건 없이 식별자와 작은 행 상한으로 "
        "조회하되 결과에 조회 조건 미확인을 알립니다. query.unavailable이 있으면 rangeCondition은 "
        "null이고 원본을 조회하지 말고 조회 제약을 다시 설정해야 한다고 알립니다. guide를 따르고, "
        "rowIri로 행 IRI를 만듭니다. 관계 행의 join은 f.컬럼 = t.컬럼이며 f는 출발 테이블, t는 "
        "대상 테이블(대상 클래스 describe의 table)의 별칭입니다. sameDatasource=false인 관계는 한 "
        "SQL로 조인할 수 없습니다. "
        "관계는 from·to·fromTable·toTable·join·cardinality·direction·inverse, 속성은 class·table·"
        "column·type을 줍니다. 설명은 300자를 넘을 때만 잘리고 끝에 …(전체 N자)가 붙습니다. "
        "include의 full_descriptions는 그렇게 잘린 설명이 있을 때만 넣어 다시 부르세요. "
        "include의 usage는 사용 위치 수·예, evidence는 "
        "출처(sourceId·title)입니다. 찾지 못한 항목은 error=NOT_FOUND와 비슷한 후보 3개를 줍니다. "
        "이름이 종류가 다른 여러 어휘에 맞으면 클래스를 고르고 같은 이름의 다른 어휘 수를 "
        "sameNameCount로 알립니다. 같은 종류 둘 이상이나 클래스 "
        "없이 여럿에 맞으면 error=AMBIGUOUS와 후보를 줍니다(고르지 않으니 후보 IRI로 다시 "
        "부르세요). 모두 실패하면 ONTOLOGY_TERM_NOT_FOUND(모두 모호하면 ONTOLOGY_TERM_AMBIGUOUS).",
    ),
    "ontology_traverse": (
        OntologyTraverse,
        "클래스나 데이터 행 주변의 관계를 짧게 봅니다. start(IRI 또는 클래스 이름·동의어·API 이름. "
        "이름은 클래스만 찾고 관계·속성 이름은 보지 않습니다. 대소문자까지 같은 클래스가 하나면 "
        "그것, 아니면 대소문자 무시)에서 direction(기본 both) "
        "방향으로 depth(기본 1, 최대 3)만큼 걷고, 관계마다 "
        "limit(기본 10)개 이웃만 보입니다. relations는 관계 이름이나 IRI로 거릅니다. "
        "두 클래스의 조인 경로는 ontology_traverse(start,to)로 본다(최대 3단계, 가장 짧은 경로). "
        "to를 넣으면 depth와 상관없이 3단계까지 넓혀 start에서 to까지 가장 짧은 경로만 edges로 "
        "주고 found로 찾았는지 알립니다. 길이가 같은 경로가 더 있으면 pathCount와 다른 경로 "
        "3개까지 alternatives로 줍니다. pathCount는 보인 범위 안의 수이고, "
        "잘린 관계나 시간 제한이 있으면 pathCountAtLeast(그 수 이상)입니다. "
        "3단계 안에 없으면 found: false와 notFound 안내이고, "
        "잘린 관계가 있으면 그 수를 truncatedRelations로 줍니다(그 너머는 보지 못함). edges는 "
        "from·relation·relationLabel·to 한 줄입니다. relation은 relations에 넣는 관계 값이고, "
        "relationLabel은 사람에게 보일 관계 이름(테이블 관계는 등록 이름, 역방향 관계는 역방향 "
        "이름, 그 밖은 rdfs:label, 없으면 relation과 같음)입니다. 클래스 사이 테이블 관계는 "
        "join(조인 조건)·cardinality를 함께 주고(join의 f는 from, t는 to 테이블), "
        "양끝 데이터소스가 달라 한 SQL로 조인할 수 없으면 sameDatasource: false입니다. "
        "행 IRI에서 시작하면 그 행에 기록된 사실을 같은 모양으로 주고 값은 그대로 둡니다(to가 "
        "nodes에 없으면 값). nodes는 IRI별 label·table·constrained입니다. 이름·설명·컬럼 대응 "
        "같은 정의는 ontology_describe로 봅니다. 다음 호출 방법: more[node, relation, "
        "relationLabel, direction(out|in), shown, total]은 보이지 않은 이웃이 남은 관계이니 "
        "relations로 좁히거나(relation 값을 그대로 넣으면 됩니다) limit을 올려 다시 부르고, "
        "frontier의 노드는 그 IRI를 start로 다시 부르면 더 걷습니다. shown은 보인 이웃 수, "
        "total은 그 관계의 저장 행 수(정의처럼 걸러 보이지 않는 행도 셉니다)이고, atLeast가 "
        "있으면 그 수 이상(total이 없으면 세지 않음)입니다. 시간 제한에 가까우면 그때까지의 "
        "결과에 stopped: "
        '"TIME_LIMIT"를 붙이니 frontier에서 이어 부르세요. 행 목록은 서버가 '
        "조회하지 않습니다: 행은 SQL로 조회하고 build_ontology_instance_iris로 만든 행 IRI를 "
        'start로 넣으세요. include: ["evidence"]면 edges에 짧은 출처를 붙입니다. start·to 이름이 '
        "클래스 둘 이상에 맞으면 ONTOLOGY_TERM_AMBIGUOUS(고르지 않으니 후보 IRI로 다시 "
        "부르세요), 없으면 "
        "ONTOLOGY_TERM_NOT_FOUND이고 fieldIssues의 항목마다 error(AMBIGUOUS|NOT_FOUND)와 "
        "candidates(최대 3개)가 있습니다. 색인 준비 중이라 이름을 찾지 못하면 "
        "ONTOLOGY_SEARCH_NOT_READY이니 잠시 후 다시 부르거나 IRI를 쓰세요.\n"
        "constrained: true인 클래스는 ontology_describe의 query 항목에 따라 조회해야 합니다"
        "(범위 조건 상태가 미확인인 클래스도 포함).\n"
        "그 항목을 아직 보지 않았다면 SQL을 쓰기 전에 ontology_describe를 먼저 호출하세요.",
    ),
}

WRITE_NOTICE = {
    True: "변경 목록에 제안합니다. 사람 최종 확인 후 반영. ",
    False: "즉시 반영하고 변경 목록과 revision을 기록합니다. ",
}

logger = logging.getLogger(__name__)


def _inline_refs(schema):
    """공개 inputSchema의 $ref를 $defs 본문으로 바꾼다(AGENT-375).

    $ref를 따라가지 않는 MCP 클라이언트·모델은 중첩 객체 자리를 JSON 문자열로 보낸다.
    """
    defs = schema.get("$defs", {})

    def walk(node, seen):
        if isinstance(node, list):
            return [walk(item, seen) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            key = ref.removeprefix("#/$defs/")
            if key in seen:
                raise ValueError(f"순환 참조 스키마는 인라인할 수 없습니다: {key}")
            rest = {k: walk(v, seen) for k, v in node.items() if k != "$ref"}
            return {**walk(defs[key], seen | {key}), **rest}
        # discriminator.mapping은 $defs 경로를 문자열로 가리킨다. 인라인하면 가리킬 곳이 없어
        # 뺀다. oneOf 각 갈래의 const kind로 같은 구분이 남는다.
        return {
            k: walk(v, seen)
            for k, v in node.items()
            if k != "$defs" and not (k == "discriminator" and "oneOf" in node)
        }

    return walk(schema, frozenset())


def _candidates(annotation):
    origin = get_origin(annotation)
    if origin is Annotated:
        return _candidates(get_args(annotation)[0])
    if origin in (Union, pytypes.UnionType):
        return [c for arg in get_args(annotation) for c in _candidates(arg)]
    return [annotation]


def _is_model(annotation):
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def _coerce(annotation, value):
    """중첩 모델·배열·dict 자리에 온 JSON 문자열을 한 번만 파싱한다. 검증은 그 뒤 pydantic이 한다.

    문자열도 받는 자리(str 포함 Union)는 의미가 바뀌지 않게 건드리지 않는다.
    """
    candidates = _candidates(annotation)
    if str in candidates:
        return value
    containers = (list, dict, tuple, set, frozenset)
    if isinstance(value, str) and any(
        _is_model(c) or c in containers or get_origin(c) in containers for c in candidates
    ):
        if value.lstrip()[:1] in ("{", "["):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                parsed = None
            if isinstance(parsed, (dict, list)):
                value = parsed
    models = [c for c in candidates if _is_model(c)]
    if isinstance(value, dict) and len(models) == 1:
        return _coerce_arguments(models[0], value)
    sequences = [
        get_args(c)[0]
        for c in candidates
        if get_origin(c) in (list, set, frozenset) and get_args(c)
    ]
    if isinstance(value, list) and len(sequences) == 1:
        return [_coerce(sequences[0], item) for item in value]
    mappings = [get_args(c)[1] for c in candidates if get_origin(c) is dict and get_args(c)]
    if isinstance(value, dict) and not models and len(mappings) == 1:
        return {key: _coerce(mappings[0], item) for key, item in value.items()}
    return value


def _coerce_arguments(model, arguments):
    if not isinstance(arguments, dict):
        return arguments
    fields = {}
    for name, field in model.model_fields.items():
        fields[name] = field.annotation
        if field.alias:
            fields[field.alias] = field.annotation
    return {
        key: _coerce(fields[key], value) if key in fields else value
        for key, value in arguments.items()
    }


_OBJECT_ERRORS = {"model_type", "model_attributes_type", "dict_type"}
_ARRAY_ERRORS = {"list_type", "tuple_type", "set_type", "frozen_set_type"}


def _field_issue(error):
    issue = {"path": ".".join(map(str, error["loc"])), "message": error["msg"]}
    if isinstance(error.get("input"), str):
        if error["type"] in _OBJECT_ERRORS:
            issue["message"] += (
                ". 이 인자는 따옴표로 감싼 문자열이 아니라 JSON 객체로 보내야 합니다(예: {...})"
            )
        elif error["type"] in _ARRAY_ERRORS:
            issue["message"] += (
                ". 이 인자는 따옴표로 감싼 문자열이 아니라 JSON 배열로 보내야 합니다(예: [{...}])"
            )
    return issue


def _error(error):
    if isinstance(error, (OntologyRangeError, OntologyQueryTimeoutError)):
        return error.payload()
    if isinstance(error, OntologyConflictError):
        payload = {"error": "conflict", "message": str(error)}
        if error.reason:
            payload["reason"] = error.reason
        return payload
    if isinstance(error, (OntologyTypeNotFoundError, OntologyInstanceNotFoundError)):
        return {"error": "not_found", "message": f"대상을 찾을 수 없습니다: {error}"}
    if isinstance(error, DefinitionError):
        message = {
            "error": error.reason,
            "reason": error.reason,
            "message": error.message,
            "status": error.status,
        }
        if error.latest_revision is not None:
            message["latestRevision"] = error.latest_revision
        if error.field_issues:
            message["fieldIssues"] = error.field_issues
        if getattr(error, "change_id", None):
            message["changeId"] = error.change_id
        if getattr(error, "apply_error", None):
            message["applyError"] = error.apply_error
        return message
    if isinstance(error, ValidationError):
        return {
            "error": "invalid_input",
            "message": "입력 계약을 확인해 주세요",
            "fieldIssues": [_field_issue(e) for e in error.errors()],
        }
    if isinstance(error, OntologyInputError):
        # 입력 검증 메시지에는 SQL·접속 정보가 없다. 모델이 고칠 수 있게 그대로 싣는다.
        return {"error": "invalid_input", "message": str(error)}
    if isinstance(error, OntologyConstraintError):
        # 어느 타입의 저장 값이 깨졌는지 알려 준다(값 자체는 싣지 않는다).
        return {"error": "invalid_metadata", "message": str(error)}
    if isinstance(error, (OntologyDatasourceError, OntologyMetadataError)):
        # 서버가 정한 진단 문구다(접속 정보·데이터 값 없음).
        return {"error": "unavailable", "message": str(error)}
    if isinstance(error, OntologyError):
        return {"error": "unavailable", "message": "온톨로지 메타데이터를 처리할 수 없습니다"}
    if isinstance(error, (AppError, HTTPException)):
        if isinstance(error, AppError):
            # 권한 부족 외(예: DB_UNAVAILABLE)도 서버가 정한 코드 이름과 문구만 싣는다.
            status, reason = error.definition.http_status, error.code.name
            message = error.definition.message
        else:
            status = error.status_code
            reason = {401: "AUTHENTICATION_REQUIRED", 403: "PERMISSION_DENIED"}.get(
                status, "REQUEST_REJECTED"
            )
            message = "인증이 필요합니다" if status == 401 else "요청을 처리할 수 없습니다"
        if status == 403:
            message = "이 작업을 수행할 권한이 없습니다"
        if status >= 500:
            logger.warning("MCP 온톨로지 도구 실패 reason=%s", reason, exc_info=error)
        return {"error": reason, "reason": reason, "status": status, "message": message}
    return None


def _internal_error(error):
    """분류하지 못한 실패. 원인 종류와 DB 오류 코드만 싣고 SQL·자격 정보·데이터 값은 싣지 않는다."""
    if isinstance(error, StoreError):
        code = error.code
        integrity = isinstance(error, StoreIntegrityError)
        reason = "DB_CONSTRAINT_VIOLATION" if integrity else "STORAGE_ERROR"
        payload = {
            "error": reason,
            "reason": reason,
            "status": 409 if integrity else 503,
            "message": "저장 제약 조건을 위반했습니다"
            if integrity
            else "온톨로지 저장소 처리에 실패했습니다",
        }
        # Oracle(ORA-00001 등)과 SQLite 확장 코드 이름(SQLITE_CONSTRAINT_UNIQUE 등)만 싣는다.
        if isinstance(code, str) and re.fullmatch(r"[A-Z]{2,5}-\d{3,5}|SQLITE_[A-Z_]{1,40}", code):
            payload["dbErrorCode"] = code
        return payload
    return {
        "error": "INTERNAL_ERROR",
        "reason": "INTERNAL_ERROR",
        "status": 500,
        "message": "온톨로지 서버 내부 오류입니다",
        "errorType": type(error).__name__,
    }


def create_mcp_server(app, settings):
    # 행 조회는 역량 질문 검증의 서버 관찰 전용이다. 에이전트는 원본 SQL로 조회한다.
    catalog = {
        name: tool
        for name, tool in {**METADATA_TOOLS, **READ_TOOLS}.items()
        if name not in ("query_objects", "get_ontology_instance")
    }
    server = Server("ai-ontology-server")
    notice = WRITE_NOTICE[settings.auth_enabled]

    @server.list_tools()
    async def list_tools():
        definition_actor()
        return (
            [
                types.Tool(
                    name=name,
                    description=(notice if operation else "") + description,
                    inputSchema=_inline_refs(schema.model_json_schema(by_alias=False)),
                    annotations=types.ToolAnnotations(
                        readOnlyHint=operation is None, destructiveHint=False
                    ),
                )
                for name, (schema, description, operation) in catalog.items()
            ]
            + [
                types.Tool(
                    name=name,
                    description=description,
                    inputSchema=_inline_refs(schema.model_json_schema(by_alias=True)),
                    annotations=types.ToolAnnotations(
                        readOnlyHint=name
                        not in {
                            "ontology_rdf_propose",
                            "ontology_rdf_bulk_turtle",
                            "ontology_rdf_source_register",
                        },
                        destructiveHint=False,
                    ),
                )
                for name, (schema, description) in {
                    **CHANGE_TOOLS,
                    **RDF_TOOLS,
                    **SEARCH_TOOLS,
                }.items()
            ]
            + [
                types.Tool(
                    name=name,
                    description=description,
                    inputSchema=_inline_refs(schema.model_json_schema(by_alias=True)),
                    annotations=types.ToolAnnotations(
                        readOnlyHint=name in CQ_READ_TOOLS,
                        destructiveHint=name == "ontology_cq_delete",
                    ),
                )
                for name, (schema, description) in CQ_TOOLS.items()
            ]
            + [
                types.Tool(
                    name=name,
                    description=description,
                    inputSchema=_inline_refs(schema.model_json_schema(by_alias=True)),
                    annotations=types.ToolAnnotations(
                        readOnlyHint=name not in DEFINITION_WRITE_TOOLS, destructiveHint=False
                    ),
                )
                for name, (schema, description) in DEFINITION_TOOLS.items()
            ]
        )

    # SDK의 JSON Schema 검사는 평문 오류를 준다. 같은 계약의 pydantic 검사로 fieldIssues를 싣는다.
    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        tool = (
            catalog.get(name)
            or CHANGE_TOOLS.get(name)
            or RDF_TOOLS.get(name)
            or SEARCH_TOOLS.get(name)
            or CQ_TOOLS.get(name)
            or DEFINITION_TOOLS.get(name)
        )
        if tool is not None:
            arguments = _coerce_arguments(tool[0], arguments or {})
        if name in CQ_TOOLS:
            return await call_question_tool(app, name, arguments)
        if (
            name not in catalog
            and name not in CHANGE_TOOLS
            and name not in RDF_TOOLS
            and name not in SEARCH_TOOLS
            and name not in DEFINITION_TOOLS
        ):
            return types.CallToolResult(
                isError=True,
                content=[types.TextContent(type="text", text="공개되지 않은 도구입니다")],
            )
        try:
            actor = definition_actor()
            from starlette.requests import Request

            request = Request({"type": "http", "app": app, "headers": []})
            if name in DEFINITION_TOOLS:
                body = DEFINITION_TOOLS[name][0].model_validate(arguments or {})
                result = await call_definition_tool(request, name, body, actor)
            elif name in RDF_TOOLS:
                body = RDF_TOOLS[name][0].model_validate(arguments or {})
                if name == "ontology_rdf_propose":
                    result = await run_approval_work(
                        propose_rdf, get_change_service(request), body, actor
                    )
                elif name == "ontology_rdf_bulk_turtle":
                    result = await run_approval_work(
                        propose_bulk_turtle, get_change_service(request), body, actor
                    )
                elif name == "ontology_rdf_traverse":
                    result = await asyncio.to_thread(get_traversal_service(request).traverse, body)
                elif name in ("ontology_rdf_triple_list", "ontology_rdf_triple_count"):
                    service = get_definition_service(request, get_change_service(request))
                    read = (
                        service.list_triples
                        if name == "ontology_rdf_triple_list"
                        else service.count_triples
                    )
                    result = await asyncio.to_thread(read, body)
                else:
                    service = get_rdf_service(request)
                    if name == "ontology_rdf_source_register":
                        result = await asyncio.to_thread(service.register_source, body)
                    elif name == "ontology_rdf_source_search":
                        result = await asyncio.to_thread(
                            service.search_sources, body.query, body.limit, body.offset
                        )
                    elif name == "ontology_rdf_vocabulary_term":
                        result = await asyncio.to_thread(
                            service.vocabulary_term,
                            body.iri,
                            metadata=get_ontology_service(request).rdf_term_metadata,
                        )
                        if body.include_usage:
                            usage = await asyncio.to_thread(service.vocabulary_usage, body.iri)
                            result["usage"] = {
                                key: usage[key] for key in ("asSubject", "asPredicate", "asObject")
                            }
                    elif name == "ontology_rdf_dangling":
                        result = await asyncio.to_thread(
                            service.dangling, get_ontology_service(request).metadata_source_refs
                        )
                    else:
                        result = await asyncio.to_thread(service.vocabulary, query=body)
            elif name in SEARCH_TOOLS:
                body = SEARCH_TOOLS[name][0].model_validate(arguments or {})
                if name == "ontology_describe":
                    describe = get_describe_service(request)
                    result = await asyncio.to_thread(describe.describe, body)
                elif name == "ontology_traverse":
                    traverse = get_ontology_traverse_service(request)
                    result = await asyncio.to_thread(traverse.traverse, body)
                else:
                    result = await asyncio.to_thread(get_search_service(request).search, body)
            elif name in CHANGE_TOOLS:
                body = CHANGE_TOOLS[name][0].model_validate(arguments or {})
                changes = get_change_service(request)
                if name == "ontology_change_read":
                    result = await asyncio.to_thread(changes.get, str(body.change_id))
                else:
                    result = await asyncio.to_thread(
                        changes.list, body.limit, body.offset, body.status
                    )
                    result = {
                        **result,
                        "items": [
                            summarize_change(item, with_result=False) for item in result["items"]
                        ],
                    }
            elif catalog[name][2] is not None:
                service = get_ontology_service(request)
                resolved = await asyncio.to_thread(
                    resolve_tool_arguments, name, arguments or {}, service
                )
                result = await asyncio.to_thread(
                    stage_change, get_change_service(request), name, resolved, actor
                )
                result = summarize_change(result)
            else:
                service = get_ontology_service(request)
                result = await asyncio.to_thread(
                    execute_metadata_tool, name, arguments or {}, service, actor
                )
            return types.CallToolResult(
                content=[
                    types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))
                ]
            )
        except Exception as error:
            message = _error(error)
            if message is None:
                # 호출자에게는 원인 종류만 주고, 진단용 traceback은 서버 로그에 남긴다.
                logger.exception("MCP 온톨로지 도구 실패 name=%s", name)
                message = _internal_error(error)
        return types.CallToolResult(
            isError=True,
            content=[types.TextContent(type="text", text=json.dumps(message, ensure_ascii=False))],
        )

    security = None
    hosts = [] if settings.auth_enabled else auth_disabled_hosts(settings)
    if hosts:
        # 미들웨어 Host·Origin 검사와 같은 목록으로 MCP 전송 계층에서도 한 번 더 막는다.
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[f"http://{host}" for host in hosts],
        )
    return StreamableHTTPSessionManager(
        server, stateless=True, json_response=True, security_settings=security
    )
