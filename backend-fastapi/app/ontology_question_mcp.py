"""공유 CQ MCP 계약. 판단·관측·실행 소유권은 기존 도메인 서비스가 검증한다."""

import asyncio
import json
import logging
from uuid import UUID

import mcp.types as types
from fastapi import HTTPException
from pydantic import Field, ValidationError
from starlette.requests import Request

from app.api.deps import get_metadata_candidates, get_ontology_service
from app.db.store import get_store
from app.service.ontology_common import DefinitionError
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_definition_access import definition_actor
from app.service.ontology_question_method_models import (
    CqList,
    CqMethodSave,
    CqRead,
    CqRegister,
    CqUpdate,
)
from app.service.ontology_question_models import (
    AssessmentCommand,
    FailureCommand,
    IncompleteCommand,
    ObservationCommand,
    QuestionTarget,
    ValidationStart,
)
from app.service.ontology_questions import OntologyQuestionService

logger = logging.getLogger(__name__)


class ReadQuestion(DefinitionModel):
    question_id: UUID


class QuestionHistory(ReadQuestion):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class ReadValidation(DefinitionModel):
    validation_id: UUID


class ObserveValidation(ObservationCommand):
    validation_id: UUID


class SubmitValidation(AssessmentCommand):
    validation_id: UUID


class IncompleteValidation(IncompleteCommand):
    validation_id: UUID


class FailValidation(FailureCommand):
    validation_id: UUID


# 노출 도구: 등록·수정·삭제·복원·목록·읽기·재현 방법 저장. 승인 절차 없이 바로 반영한다.
TOOLS = {
    "ontology_cq_register": (
        CqRegister,
        "CQ(역량 질문)를 등록합니다. 질문만 등록하면 재현 방법은 비어 있고(status=unexplored), "
        "탐색한 뒤 ontology_cq_method_save로 채웁니다. 같은 질문이 이미 있으면 새로 만들지 않고 "
        "created=false로 기존 항목을 돌려줍니다.",
    ),
    "ontology_cq_update": (
        CqUpdate,
        "이미 등록된 CQ의 질문 문구·purpose(목적)·criteria(기준)를 고칩니다"
        "(승인 없이 바로 반영). 보낸 항목만 바뀌고(null·생략은 그대로, 빈 문자열은 비움) "
        "하나 이상 필요합니다. "
        "ontology_cq_register는 같은 질문이면 기존 항목을 그대로 돌려줄 뿐 purpose·criteria를 "
        "바꾸지 않으므로 고칠 때는 이 도구를 씁니다. "
        "expectedRevision은 ontology_cq_read의 revision(질문 개정 번호)이며 다르면 "
        "REVISION_CONFLICT입니다. 질문 문구를 바꾸면 최신 재현 방법이 예시와 함께 지난 판으로 "
        "옮겨지고(methodCleared=true, status=unexplored) 다시 탐색해야 합니다. purpose·criteria만 "
        "바꾸면 방법과 상태는 유지되지만 methodRevision이 올라가 이전 값으로 하는 "
        "ontology_cq_method_save는 충돌입니다. 다른 CQ와 같은 문구로는 바꿀 수 없습니다"
        "(CQ_DUPLICATE). 사람 확인·삭제는 이 도구로 할 수 없습니다.",
    ),
    "ontology_cq_delete": (
        QuestionTarget,
        "사용자가 삭제를 요청한 질문 한 건을 즉시 목록에서 숨깁니다. 질문 개정 번호를 확인하고 "
        "검증 이력·재현 방법·예시는 보존합니다. ontology_cq_restore로 복원할 수 있습니다.",
    ),
    "ontology_cq_restore": (
        QuestionTarget,
        "ontology_cq_list(deletedOnly=true)에서 찾은 질문 ID와 개정 번호로 즉시 복원합니다. "
        "같은 문구의 질문이 이미 활성 상태이면 CQ_DUPLICATE로 거절합니다.",
    ),
    "ontology_cq_list": (
        CqList,
        "등록된 CQ 목록(요약). status로 거릅니다: unexplored(미탐색), "
        "agent_found(에이전트가 찾음), human_confirmed(사람이 확인함), unanswerable(찾지 못함). "
        "q는 질문 문구 검색. 쓰기 없음.",
    ),
    "ontology_cq_read": (
        CqRead,
        "CQ 한 건과 저장된 재현 방법(절차·관련 타입/속성/관계·확인한 답 요약·확인 시점과 버전)을 "
        "읽습니다. needsRecheck는 저장 뒤 메타데이터·그래프가 바뀌었는지 알려 줍니다. "
        "최신 판만 싣습니다: exploration.methodNo는 판 번호, exampleCount는 이 판의 실행 예시 "
        "수이고, examples에는 examplesOffset부터 examplesLimit개(기본 3)만 싣습니다. "
        "examplesHasMore가 true면 examplesOffset을 늘려 다시 읽습니다. previousMethodCount는 "
        "보관된 지난 판 수입니다(지난 판은 화면에서 읽습니다). 예시에는 실제 데이터 값이 들어 "
        "있으며 온톨로지 관리 권한이 있으면 누구나 봅니다. 쓰기 없음.",
    ),
    "ontology_cq_method_save": (
        CqMethodSave,
        "탐색해 찾은 재현 방법을 CQ에 저장합니다(승인 없이 바로 반영, status=agent_found). "
        "절차는 읽기 도구 호출·원본 SQL·RDF 순회로 적고 서버는 실행하지 않습니다. 못 찾았으면 "
        "outcome=unanswerable과 missingKind(concept 개념 없음/value 값 없음)·missing으로 부족한 "
        "것을 적습니다. expectedMethodRevision은 ontology_cq_read의 methodRevision입니다(질문 "
        "revision과 별개, 처음 저장은 0). 사람의 확인은 이 도구로 할 수 없습니다. "
        "found에는 실제로 실행해 본 examples(1~200개)가 필요합니다. 예시마다 inputs(입력 조건), "
        "실행 단계(tool·source_sql·rdf_traverse, note 제외)마다 observations 하나"
        "(step은 procedure 배열의 1부터 센 번호, result는 실제로 본 값), conclusion(답), "
        "observedAt(관찰 날짜)를 적습니다. 예시는 절차를 실제로 끝까지 실행했다는 증거입니다: "
        "inputs에는 실제로 넣은 값, result에는 나온 건수와 대표 행 2~3개의 실제 값, "
        "conclusion에는 질문의 답을 숫자·이름으로 적습니다('조회됨'·'정상' 같은 말만 쓰면 "
        "사람이 재현할 수 없습니다). 절차도 같은 기준으로 실제 실행한 도구 인자·SQL을 그대로 "
        "적습니다. 실행하지 않은 값을 지어내지 않으며 자격 증명·비밀값은 적지 않습니다. "
        "예시는 온톨로지 관리 "
        "권한이 있는 사람 모두가 봅니다. unanswerable에는 examples를 쓰지 않습니다. "
        "saveMode=new(기본)는 새 판을 만들고 이전 판은 예시와 함께 보관합니다(지우지 않음). "
        "절차는 그대로 두고 예시만 더하려면 saveMode=append로 ontology_cq_read의 procedure를 "
        "그대로, 새 examples만 보냅니다(기존 예시는 다시 보내지 않음, answerSummary·related*·"
        "missing은 보내지 않음, 절차가 다르면 PROCEDURE_MISMATCH, 한 판 합계 200개). "
        "새 판 저장과 append 모두 사람 확인을 풀어 다시 확인을 받아야 합니다. "
        "기간과 대상이 고정돼 다시 실행해도 같은 결과가 나오는 예시는 closed=true와 "
        "replay(데이터 단계마다 실제 SQL·RDF 호출과 기대 결과: 개수, 20개 이하면 전체 집합)를 "
        "적습니다. 플랫폼의 로직 검증이 모델 없이 다시 실행해 비교합니다. 메타데이터 읽기 "
        "단계는 replay에 적지 않으며, 데이터 단계가 없는 절차는 닫힌 예시로 저장할 수 없습니다. "
        "닫힌 예시가 있으면 응답의 warnings(기간 끝이 관찰일 뒤, SQL에서 기간을 못 찾음, "
        "현재 시각 함수)를 확인합니다. 경고는 저장을 막지 않습니다.",
    ),
}
READ_TOOLS = {"ontology_cq_list", "ontology_cq_read"}

VALIDATION_TOOLS = {
    "ontology_cq_history": (QuestionHistory, "CQ 평가 이력을 읽습니다"),
    "ontology_cq_validation_start": (
        ValidationStart,
        "CQ 평가 실행과 불변 입력을 만듭니다. 개념·값 부족을 구분하고 정본을 수정하지 않습니다",
    ),
    "ontology_cq_validation_read": (ReadValidation, "본인의 CQ 평가 실행을 읽습니다"),
    "ontology_cq_validation_observe": (
        ObserveValidation,
        "읽기 도구를 실행하고 서버가 실제 조회 근거를 기록합니다",
    ),
    "ontology_cq_validation_submit": (
        SubmitValidation,
        "평가 결과를 제출합니다. 서버가 개념·값 부족과 조회 근거를 검증합니다",
    ),
    "ontology_cq_validation_incomplete": (
        IncompleteValidation,
        "탐색이 불완전한 실행을 확인 필요 상태로 종료합니다",
    ),
    "ontology_cq_validation_fail": (FailValidation, "실행 실패를 기록합니다"),
}
VALIDATION_READ_TOOLS = {
    "ontology_cq_history",
    "ontology_cq_validation_read",
}


ALL_TOOLS = {**TOOLS, **VALIDATION_TOOLS}


def list_question_tools():
    definition_actor()
    return [
        types.Tool(
            name=name,
            description=description,
            inputSchema=schema.model_json_schema(by_alias=True),
            annotations=types.ToolAnnotations(
                readOnlyHint=name in READ_TOOLS | VALIDATION_READ_TOOLS,
                destructiveHint=name == "ontology_cq_delete",
            ),
        )
        for name, (schema, description) in ALL_TOOLS.items()
    ]


def question_service(app):
    override = getattr(app.state, "ontology_question_service_override", None)
    if override is not None:
        return override
    request = Request({"type": "http", "app": app, "headers": []})
    store = get_store()
    return OntologyQuestionService(
        store.questions(),
        get_metadata_candidates(request),
        get_ontology_service(request),
        graph_version=store.triples().version,
    )


async def call_question_tool(app, name, arguments):
    try:
        actor = definition_actor()
        if name not in ALL_TOOLS:
            raise HTTPException(403, "공개되지 않은 도구입니다")
        body = ALL_TOOLS[name][0].model_validate(arguments or {})
        service = question_service(app)
        if name == "ontology_cq_register":
            result = await asyncio.to_thread(service.register, body, actor)
        elif name == "ontology_cq_update":
            result = await asyncio.to_thread(
                service.update_summary, str(body.question_id), body, actor
            )
        elif name in {"ontology_cq_delete", "ontology_cq_restore"}:
            result = await asyncio.to_thread(
                service.set_deleted,
                str(body.question_id),
                body.expected_revision,
                name == "ontology_cq_delete",
                actor,
            )
        elif name == "ontology_cq_list":
            result = await asyncio.to_thread(service.list_summary, body)
        elif name == "ontology_cq_read":
            result = await asyncio.to_thread(
                service.read_method,
                str(body.question_id),
                body.examples_limit,
                body.examples_offset,
            )
        elif name == "ontology_cq_method_save":
            result = await asyncio.to_thread(service.save_method, body, actor)
        elif name == "ontology_cq_history":
            result = await asyncio.to_thread(
                service.history, str(body.question_id), body.limit, body.offset
            )
        elif name == "ontology_cq_validation_start":
            result = await asyncio.to_thread(service.start, body, actor, body.execution_snapshot)
        elif name == "ontology_cq_validation_read":
            result = await asyncio.to_thread(service.validation, str(body.validation_id), actor)
        else:
            operation, schema = {
                "ontology_cq_validation_observe": (service.observe, ObservationCommand),
                "ontology_cq_validation_submit": (service.submit, AssessmentCommand),
                "ontology_cq_validation_incomplete": (service.incomplete, IncompleteCommand),
                "ontology_cq_validation_fail": (service.fail, FailureCommand),
            }[name]
            command = schema.model_validate(body.model_dump(exclude={"validation_id"}))
            result = await asyncio.to_thread(operation, str(body.validation_id), command, actor)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        )
    except DefinitionError as error:
        detail = {"reason": error.reason, "message": error.message, "status": error.status}
        if error.latest_revision is not None:
            detail["latestRevision"] = error.latest_revision
    except HTTPException as error:
        detail = {"reason": "ACCESS_DENIED", "message": error.detail, "status": error.status_code}
    except ValidationError as error:
        detail = {
            "reason": "INVALID_INPUT",
            "message": "입력 계약을 확인해 주세요",
            "status": 422,
            "fieldIssues": [
                {"field": ".".join(str(part) for part in issue["loc"]), "message": issue["msg"]}
                for issue in error.errors()[:20]
            ],
        }
    except Exception:
        logger.exception("ontology_cq_mcp_failed tool=%s", name)
        detail = {
            "reason": "UNAVAILABLE",
            "message": "CQ 저장소를 이용할 수 없습니다",
            "status": 503,
        }
    return types.CallToolResult(
        isError=True,
        content=[types.TextContent(type="text", text=json.dumps(detail, ensure_ascii=False))],
    )
