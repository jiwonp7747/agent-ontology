"""CQ 요구사항과 서버 소유 관측·검증 이력. LLM 실행과 독립적이다."""

import json
import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import ValidationError

from app.db.store import get_store
from app.db.store_protocols import QuestionRepository
from app.service.ontology_common import (
    DefinitionError,
    dump,
    fingerprint,
    now,
)
from app.service.ontology_metadata_candidates import MetadataCandidates
from app.service.ontology_question_method import QuestionMethodMixin
from app.service.ontology_question_method_models import MAX_EXAMPLES, CqMethodSave
from app.service.ontology_question_models import QuestionAssessment
from app.service.ontology_question_observations import (
    initial_input,
    logical_detail,
    matches_initial_metadata,
    observed_metadata,
)
from app.service.ontology_question_validation import QuestionOutputError, QuestionValidator
from app.service.ontology_service import (
    OntologyQueryTimeoutError,
    OntologyRangeError,
    OntologyService,
)
from app.service.ontology_tool_catalog import execute_metadata_tool

logger = logging.getLogger(__name__)
SCOPE = "CQ별 독립 세션에서 필요한 타입·관계·실데이터를 읽기 도구로 검증. 원문 문서 미조회."
PROMPT_VERSION = "ontology-cq-agent-v5"
MAX_TOOL_CALLS = 24
MAX_RESULT_CHARS = 24000
INCOMPLETE_REASONS = {
    "INSUFFICIENT_EVIDENCE": "실제로 확인한 근거만으로 재현 방법을 확정하지 못했습니다.",
    "EXPLORATION_LIMIT": "조회 단계 한도에 도달했습니다. 확인한 범위만 보존합니다.",
    "METADATA_CHANGED": "검증 중 메타데이터가 변경됐습니다. 다시 검증해 주세요.",
    "INPUT_BUDGET": "평가 입력 한도에 도달했습니다. 확인한 범위만 보존합니다.",
    "TIMEOUT": "평가 시간이 초과됐습니다. 확인한 범위만 보존합니다.",
}


def _step_signature(steps):
    # 단계 번호와 실행 인자가 같으면 설명 문구가 달라도 기존 판의 절차로 재현할 수 있다.
    return [
        {k: v for k, v in step.items() if k != "purpose" or step["kind"] == "note"}
        for step in steps
    ]


class OntologyQuestionService(QuestionMethodMixin):
    def __init__(
        self,
        repository: QuestionRepository,
        metadata_service,
        read_service=None,
        *,
        proposal_stager=None,
        graph_version=None,
    ):
        self.graph_version = graph_version
        self.repository, self.metadata_service = repository, metadata_service
        self.read_service = read_service
        self.proposal_stager = proposal_stager

    def _require(self, question_id, repo=None):
        question = (repo or self.repository).get_question(question_id)
        if question is None:
            raise DefinitionError(404, "QUESTION_NOT_FOUND", "질문을 찾을 수 없습니다")
        return question

    def _inputs(self, question, metadata):
        if metadata is not None:
            metadata = deepcopy(metadata)
            metadata["types"].sort(key=lambda item: str(item["id"]))
            for item in metadata["types"]:
                item["properties"].sort(key=lambda entry: str(entry["id"]))
                item["links"].sort(key=lambda entry: str(entry["id"]))
        return {
            "question": {
                key: question[key]
                for key in ("questionId", "question", "purpose", "criteria", "revision")
            },
            "logicalMetadata": metadata,
            "validationScope": SCOPE,
        }

    def create(self, body, actor):
        value = {
            **dump(body),
            "questionId": str(uuid4()),
            "revision": 1,
            "createdAt": now(),
            "updatedAt": now(),
            "createUserId": actor,
            "updateUserId": actor,
        }
        with self.repository.transaction(lock_names=True) as repo:
            if repo.find_question(body.question):
                raise DefinitionError(409, "CQ_DUPLICATE", "같은 질문이 이미 등록되어 있습니다")
            repo.save_question(value, create=True)
        return self.get(value["questionId"])

    def set_deleted(self, question_id, expected_revision, deleted, actor):
        with self.repository.transaction(question_id, lock_names=not deleted) as repo:
            value = repo.get_question(question_id, deleted_only=not deleted)
            if value is None:
                raise DefinitionError(
                    404, "QUESTION_NOT_FOUND", "대상 상태의 질문을 찾을 수 없습니다"
                )
            if value["revision"] != expected_revision:
                raise DefinitionError(
                    409,
                    "REVISION_CONFLICT",
                    "질문이 변경됐습니다",
                    latest_revision=value["revision"],
                )
            if not deleted and repo.find_question(value["question"]):
                raise DefinitionError(409, "CQ_DUPLICATE", "같은 질문이 이미 등록되어 있습니다")
            # 복원 후에도 삭제 전에 읽은 개정 번호로 방법을 덮어쓰지 못하게 한다.
            value.update(
                isDeleted=deleted,
                revision=value["revision"] + 1,
                methodRevision=value.get("methodRevision", 0) + 1,
                updatedAt=now(),
                updateUserId=actor,
            )
            repo.save_question(value)
            return {
                key: value[key] for key in ("questionId", "isDeleted", "revision", "methodRevision")
            }

    def update(self, question_id, body, actor):
        self._update_value(question_id, body, actor)
        return self.get(question_id)

    def update_summary(self, question_id, body, actor):
        """MCP용 수정. 보내지 않은 항목은 그대로 두고, 같은 질문이 따로 있으면 거절한다."""
        value, cleared = self._update_value(question_id, body, actor, normalize=True)
        return {
            "questionId": value["questionId"],
            "question": value["question"],
            "purpose": value.get("purpose", ""),
            "criteria": value.get("criteria", ""),
            "revision": value["revision"],
            "methodRevision": value.get("methodRevision", 0),
            "status": (value.get("exploration") or {}).get("status", "unexplored"),
            "methodCleared": cleared,
        }

    def _update_value(self, question_id, body, actor, *, normalize=False):
        with self.repository.transaction(question_id, lock_names=body.question is not None) as repo:
            value = self._require(question_id, repo)
            if value["revision"] != body.expected_revision:
                raise DefinitionError(
                    409,
                    "REVISION_CONFLICT",
                    "다른 변경이 있습니다. 다시 확인해 주세요",
                    latest_revision=value["revision"],
                )
            # None은 "바꾸지 않음"이다(REST 본문은 세 항목이 항상 있다).
            question = body.question if body.question is not None else value["question"]
            purpose = body.purpose if body.purpose is not None else value.get("purpose", "")
            criteria = body.criteria if body.criteria is not None else value.get("criteria", "")
            cleared = False
            if normalize and " ".join(value["question"].split()) == question:
                # MCP는 공백을 정규화해 보낸다. 저장값과 공백만 다르면 문구를 바꾼 것이 아니다.
                question = value["question"]
            if question != value["question"]:
                same = repo.find_question(question)
                if same is not None and same["questionId"] != question_id:
                    raise DefinitionError(409, "CQ_DUPLICATE", "같은 질문이 이미 등록되어 있습니다")
                # 문구가 바뀌면 최신 방법은 다른 질문의 답이다. 지난 판으로 보관하고
                # 최신 방법 없음으로 둔다(예시와 지난 판은 지우지 않는다).
                old = value.pop("exploration", None)
                self._archive_method(repo, value, old, actor, "question_changed")
                cleared = old is not None
            if (question, purpose, criteria) != (
                value["question"],
                value.get("purpose", ""),
                value.get("criteria", ""),
            ):
                # 바뀌기 전 내용을 보고 탐색·확인하던 호출자의 저장·확인은 충돌로 거절된다.
                value["methodRevision"] = value.get("methodRevision", 0) + 1
            value.update(
                question=question,
                purpose=purpose,
                criteria=criteria,
                revision=value["revision"] + 1,
                updatedAt=now(),
                updateUserId=actor,
            )
            repo.save_question(value)
        return value, cleared

    def _expire(self, rows):
        result = []
        for candidate in rows:
            with self.repository.transaction(candidate["questionId"]) as repo:
                row = repo.get_history(candidate["validationId"])
                if row["status"] == "running" and datetime.fromisoformat(
                    row["deadline"]
                ) <= datetime.now(UTC):
                    row.update(
                        errorCode="TIMEOUT",
                        status="failed",
                        error="검증 시간이 초과되었습니다. 다시 검증해 주세요",
                        validatedAt=now(),
                    )
                    repo.save_history(row)
                result.append(self._public(row, self._require(row["questionId"], repo)))
        return result

    def _decorate(self, question, metadata):
        attempts = self._expire(self.repository.list_history(question["questionId"], 1))
        approved_id = question.get("latestApprovedValidationId")
        approved = self.repository.get_history(approved_id) if approved_id else None
        latest = self._public(approved, question) if approved else None
        return {
            **question,
            "latestAttempt": attempts[0] if attempts else None,
            "latestValidation": latest,
            "metadataAvailable": metadata is not None,
            "needsRevalidation": latest is None
            or latest.get("criteria", {}).get("promptVersion") != PROMPT_VERSION
            or latest["inputSnapshot"]["question"] != self._inputs(question, metadata)["question"]
            or (
                metadata is not None
                and latest["inputHash"] != fingerprint(self._inputs(question, metadata))
            ),
        }

    def _metadata(self, service=None):
        try:
            return (service or self.metadata_service).metadata_candidates()
        except Exception as error:
            # 질문과 이력 조회는 메타데이터 장애와 독립적으로 제공한다.
            logger.warning("ontology_cq_metadata_unavailable error_type=%s", type(error).__name__)
            return None

    def get(self, question_id):
        return self._decorate(self._require(question_id), self._metadata())

    def list(self, limit=20, offset=0, q=""):
        rows = self.repository.list_questions(limit + 1, offset, q)
        metadata = self._metadata()
        return {
            "items": [self._decorate(row, metadata) for row in rows[:limit]],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }

    def history(self, question_id, limit=20, offset=0):
        self._require(question_id)
        rows = self._expire(self.repository.list_history(question_id, limit + 1, offset))
        return {
            "items": rows[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }

    def start(self, body, actor, execution_snapshot=None):
        questions = [self._require(str(identifier)) for identifier in body.question_ids]
        metadata = self.metadata_service.metadata_candidates()
        execution_id, rows = str(uuid4()), []
        for question in questions:
            inputs = self._inputs(question, metadata)
            rows.append(
                {
                    "validationId": str(uuid4()),
                    "executionId": execution_id,
                    "questionId": question["questionId"],
                    "methodRevision": question.get("methodRevision", 0),
                    "status": "running",
                    "solvability": None,
                    "requiresInstanceData": None,
                    "verificationStatus": "incomplete",
                    "toolObservations": [],
                    "summary": "",
                    "missingEvidence": [],
                    "ambiguousMeaning": [],
                    "reasoning": [],
                    "error": None,
                    "errorCode": None,
                    "errorReason": None,
                    "startedAt": now(),
                    "validatedAt": None,
                    "deadline": (datetime.now(UTC) + timedelta(minutes=40)).isoformat(),
                    "criteria": {
                        "scope": SCOPE,
                        "questionCriteria": question["criteria"],
                        "promptVersion": PROMPT_VERSION,
                    },
                    "inputSnapshot": inputs,
                    "inputHash": fingerprint(inputs),
                    "executionSnapshot": execution_snapshot or {},
                    "createUserId": actor,
                }
            )
        recheck = {
            str(k): v.model_dump(mode="json", by_alias=True)
            for k, v in getattr(body, "recheck", {}).items()
        }
        for row in rows:
            # 재검증 입력은 inputSnapshot·inputHash 밖에 둔다. 넣으면 method-result의 입력 해시
            # 다시 계산(질문·메타데이터)과 늘 달라져 ASSESSMENT_STALE이 된다.
            if row["questionId"] in recheck:
                row["recheck"] = recheck[row["questionId"]]
            row["sessionId"] = row["validationId"]
            row["sessionInput"] = initial_input(row["inputSnapshot"])
            row["sessionInput"]["evaluationRules"] = {
                "version": PROMPT_VERSION,
                "needs_clarification": "필요한 클래스·속성·관계가 없으면 새 개념을 제안합니다. "
                "미조회 타입의 빈 속성 목록은 부재 증거가 아닙니다.",
                "partial": "개념 경로가 모두 있고 관련 실제 조회에서 인스턴스·값 부족이 "
                "확인된 경우입니다. 필요한 데이터와 추천 수집처를 제시하고 "
                "모르면 모름으로 남깁니다.",
                "unverified": "미조회·조회 실패·개념 확인 미완료는 부재로 단정하지 않습니다.",
                "evidence": "실제 조회 소스는 서버 관측 영수증으로만 확인합니다. "
                "추천 데이터소스를 조회한 출처처럼 표현하지 않습니다.",
                "review": "평가 결과와 변경 제안은 사람의 최종 확인 전 확정되지 않습니다.",
            }
        with self.repository.transaction() as repo:
            for question in sorted(questions, key=lambda value: value["questionId"]):
                question_id = question["questionId"]
                with repo.transaction(question_id):
                    current = self._require(question_id, repo)
                    if (current["revision"], current.get("methodRevision", 0)) != (
                        question["revision"],
                        question.get("methodRevision", 0),
                    ):
                        raise DefinitionError(409, "REVISION_CONFLICT", "질문이 변경됐습니다")
            for row in rows:
                repo.save_history(row, create=True)
        return {"executionId": execution_id, "items": rows}

    def _owned(self, repo, validation_id, actor):
        row = repo.get_history(validation_id)
        if row is None:
            raise DefinitionError(404, "VALIDATION_NOT_FOUND", "검증 실행을 찾을 수 없습니다")
        if row["createUserId"] != actor:
            raise DefinitionError(
                403, "VALIDATION_OWNER_REQUIRED", "실행 소유자만 접근할 수 있습니다"
            )
        self._require(row["questionId"], repo)
        return row

    def _locked(self, validation_id, actor):
        # CQ 행 잠금은 같은 질문의 observation/submit/expire를 프로세스 간 직렬화한다.
        row = self._owned(self.repository, validation_id, actor)
        return self.repository.transaction(row["questionId"])

    def validation(self, validation_id, actor):
        self._owned(self.repository, validation_id, actor)
        return self._expire([self.repository.get_history(validation_id)])[0]

    @staticmethod
    def _public(row, question=None):
        value = {k: deepcopy(v) for k, v in row.items() if k != "requests"}
        if row["status"] == "completed":
            question = question or {}
            value["reviewStatus"] = (
                "approved"
                if row["validationId"] in question.get("approvedValidationIds", [])
                else "pending"
                if row.get("criteria", {}).get("promptVersion") == PROMPT_VERSION
                else "unreviewed"
            )
        return value

    def publish_assessment(self, question_id, validation_id, actor, expected_revision):
        """승인 경로에서 호출하며 불변 실행 이력 대신 질문의 승인 포인터만 갱신한다."""
        with self.repository.transaction(question_id) as repo:
            question = self._require(question_id, repo)
            row = repo.get_history(validation_id)
            if row is None or row["questionId"] != question_id:
                raise DefinitionError(404, "VALIDATION_NOT_FOUND", "검증 실행을 찾을 수 없습니다")
            if validation_id in question.get("approvedValidationIds", []):
                return self._public(row, question)
            if question["revision"] != expected_revision:
                raise DefinitionError(409, "REVISION_CONFLICT", "질문이 변경됐습니다")
            metadata_service, _ = self._transaction_readers(repo)
            metadata = self._metadata(metadata_service)
            if (
                row["status"] != "completed"
                or row.get("verificationStatus") != "complete"
                or row.get("criteria", {}).get("promptVersion") != PROMPT_VERSION
                or metadata is None
                or row["inputHash"] != fingerprint(self._inputs(question, metadata))
            ):
                raise DefinitionError(
                    409, "ASSESSMENT_STALE", "현재 질문·메타데이터에 대한 평가를 다시 실행해 주세요"
                )
            question.setdefault("approvedValidationIds", []).append(validation_id)
            question.update(latestApprovedValidationId=validation_id, updateUserId=actor)
            repo.save_question(question)
            return self._public(row, question)

    def _replay(self, row, body, operation):
        digest = fingerprint({"operation": operation, "body": dump(body)})
        record = row.get("requests", {}).get(str(body.request_id))
        if record is not None:
            if record["digest"] != digest:
                raise DefinitionError(
                    409, "REQUEST_CONFLICT", "같은 요청 ID에 다른 내용이 있습니다"
                )
            return digest, deepcopy(record["response"])
        return digest, None

    def _record(self, repo, row, body, digest, response):
        row.setdefault("requests", {})[str(body.request_id)] = {
            "digest": digest,
            "response": deepcopy(response),
        }
        if not repo.save_history(row):
            raise DefinitionError(409, "VALIDATION_TERMINAL", "이미 종료된 검증입니다")
        return response

    @staticmethod
    def _running(row):
        if row["status"] != "running":
            raise DefinitionError(409, "VALIDATION_TERMINAL", "이미 종료된 검증입니다")
        if datetime.fromisoformat(row["deadline"]) <= datetime.now(UTC):
            raise DefinitionError(409, "VALIDATION_EXPIRED", "검증 시간이 만료됐습니다")

    def _transaction_readers(self, repo):
        connection = getattr(repo, "connection", None)
        if connection is None:
            return self.metadata_service, self.read_service
        # CQ 잠금 연결을 그대로 사용한다. 별도 acquire는 pool 크기 1에서 교착한다.
        store = get_store()
        repository = store.metadata(connection=connection)
        metadata = MetadataCandidates(repository)
        reader = (
            OntologyService(
                repository,
                self.read_service.credential_key,
                store.datasources(connection=connection),
            )
            if self.read_service is not None
            else None
        )
        return metadata, reader

    def observe(self, validation_id, body, actor):
        with self._locked(validation_id, actor) as repo:
            row = self._owned(repo, validation_id, actor)
            digest, replay = self._replay(row, body, "observation")
            if replay is not None:
                return replay
            self._running(row)
            observations = row["toolObservations"]
            if len(observations) >= MAX_TOOL_CALLS:
                raise DefinitionError(409, "OBSERVATION_LIMIT", "조회 횟수 한도에 도달했습니다")
            if self.read_service is None:
                raise DefinitionError(
                    503, "READ_UNAVAILABLE", "온톨로지 조회가 준비되지 않았습니다"
                )
            _, reader = self._transaction_readers(repo)
            entry = {
                "evidenceId": f"tool:{validation_id}:{len(observations) + 1}",
                "toolName": "system__" + body.tool_name,
                "arguments": deepcopy(body.arguments),
                "startedAt": now(),
                "observedAt": None,
                "status": "error",
                "result": {"error": "query_unavailable", "message": "조회를 완료하지 못했습니다"},
            }
            arguments = body.arguments
            if body.tool_name == "get_ontology_type":
                # 시작 snapshot은 숨김 항목을 포함하므로 같은 범위로 읽어야 비교가 맞는다.
                arguments = {
                    **{
                        k: v
                        for k, v in arguments.items()
                        if k not in ("includeHidden", "include_hidden")
                    },
                    "includeHidden": True,
                }
            try:
                result = execute_metadata_tool(body.tool_name, arguments, reader, actor)
                if body.tool_name == "get_ontology_type":
                    result = logical_detail(result)
                if len(json.dumps(result, ensure_ascii=False)) > MAX_RESULT_CHARS:
                    result = {
                        "error": "result_too_large",
                        "truncated": True,
                        "message": "조회 범위를 줄여 다시 확인해야 합니다",
                    }
                entry.update(result=result, status="error" if result.get("error") else "success")
            except ValidationError:
                raise DefinitionError(
                    422, "INVALID_TOOL_INPUT", "조회 인자를 확인해 주세요"
                ) from None
            except (OntologyRangeError, OntologyQueryTimeoutError) as error:
                # 범위 위반·조회 시간 초과는 범위를 고쳐 다시 볼 수 있어 구조를 근거로 남긴다.
                entry.update(result=error.payload())
            except Exception as error:
                logger.warning("cq_observation_failed error_type=%s", type(error).__name__)
            entry["observedAt"] = now()
            # 장시간 조회 중 deadline이 지나면 성공 근거로 등록하지 않는다.
            self._running(row)
            observations.append(entry)
            return self._record(repo, row, body, digest, entry)

    def submit(self, validation_id, body, actor):
        with self._locked(validation_id, actor) as repo:
            row = self._owned(repo, validation_id, actor)
            digest, replay = self._replay(row, body, "result")
            if replay is not None:
                return replay
            self._running(row)
            observations = row["toolObservations"]
            metadata_service, _ = self._transaction_readers(repo)
            current = self._metadata(metadata_service)
            question = self._require(row["questionId"], repo)
            stale = (
                current is None or fingerprint(self._inputs(question, current)) != row["inputHash"]
            )
            metadata = observed_metadata(row["sessionInput"], observations)
            if not matches_initial_metadata(row["inputSnapshot"]["logicalMetadata"], observations):
                stale = True
            try:
                result = QuestionValidator().validate_result(
                    QuestionAssessment.model_validate(body.assessment), metadata, observations
                )
            except QuestionOutputError as error:
                raise DefinitionError(422, error.reason.value, str(error)) from None
            if stale:
                result = QuestionValidator.incomplete_result(
                    "검증 중 질문 또는 메타데이터가 변경됐습니다. 다시 검증해 주세요.", observations
                )
            self._running(row)
            row.update(
                result,
                status="completed",
                verificationStatus="incomplete" if stale else "complete",
                validatedAt=now(),
                error=None,
                errorCode=None,
                errorReason=None,
            )
            if not stale:
                self._stage_assessment(repo, question, row, actor)
            return self._record(repo, row, body, digest, self._public(row, question))

    def _stage_assessment(self, repo, question, row, actor):
        from app.service.ontology_changes import propose_assessment

        proposal = (self.proposal_stager or propose_assessment)(
            row["questionId"],
            row["validationId"],
            question["revision"],
            actor,
            getattr(repo, "connection", None),
            self._public(row, question),
        )
        row["changeId"] = proposal["changeId"]

    def submit_method(self, validation_id, body, actor):
        method = body.method
        with self._locked(validation_id, actor) as repo:
            row = self._owned(repo, validation_id, actor)
            digest, replay = self._replay(row, body, "method-result")
            if replay is not None:
                return replay
            self._running(row)
            question_id = row["questionId"]
            if str(method.question_id) != question_id:
                raise DefinitionError(
                    422, "QUESTION_MISMATCH", "선택한 검증과 재현 방법의 질문이 다릅니다"
                )
            if row.get("methodRevision") != method.expected_method_revision:
                raise DefinitionError(
                    409, "REVISION_CONFLICT", "검증을 시작할 때의 방법 개정 번호가 필요합니다"
                )
            question = self._require(question_id, repo)
            self._check_method_revision(question, method.expected_method_revision)
            metadata_service, _ = self._transaction_readers(repo)
            metadata = self._metadata(metadata_service)
            if (
                metadata is None
                or fingerprint(self._inputs(question, metadata)) != row["inputHash"]
            ):
                raise DefinitionError(
                    409, "ASSESSMENT_STALE", "검증 중 질문이나 메타데이터가 변경됐습니다"
                )
            if method.save_mode != "new":
                raise DefinitionError(
                    422, "INVALID_INPUT", "이번 실행에서 확인한 전체 방법과 예시가 필요합니다"
                )
            if method.outcome == "found" and all(step.kind == "note" for step in method.procedure):
                raise DefinitionError(
                    422, "INSUFFICIENT_EVIDENCE", "실행 예시에는 실제로 실행한 단계가 필요합니다"
                )
            if any(
                step.tool in {"query_objects", "get_ontology_instance", "query_related"}
                for step in method.procedure
            ):
                raise DefinitionError(
                    422, "TOOL_NOT_ALLOWED", "업무 행 조회는 source_sql 단계로 저장해 주세요"
                )

            # 검증 종료·제안·재현 방법·예시가 같은 저장소 트랜잭션에 속한다.
            connection = getattr(repo, "connection", None)
            scoped = OntologyQuestionService(
                repo,
                metadata_service,
                graph_version=(
                    get_store().triples(connection=connection).version
                    if connection is not None
                    else self.graph_version
                ),
            )
            previous = question.get("exploration") or {}
            old_steps = previous.get("procedure") or []
            same_steps = _step_signature(old_steps) == _step_signature(
                [
                    step.model_dump(mode="json", by_alias=True, exclude_none=True)
                    for step in method.procedure
                ]
            )
            if (
                method.outcome == "found"
                and previous.get("status") in {"agent_found", "human_confirmed"}
                and not previous.get("unanswerable")
                and previous.get("exampleCount", 0) + len(method.examples) <= MAX_EXAMPLES
                and same_steps
            ):
                scoped.save_method(
                    CqMethodSave(
                        question_id=method.question_id,
                        expected_method_revision=method.expected_method_revision,
                        outcome="found",
                        save_mode="append",
                        procedure=old_steps,
                        examples=method.examples,
                    ),
                    actor,
                )
            else:
                scoped.save_method(method, actor)
            question = self._require(question_id, repo)
            saved = question["exploration"]
            self._mark_superseded(repo, question, row.get("recheck"), len(method.examples))
            example_count = len(method.examples)
            total = saved["exampleCount"]
            summary = (
                method.examples[-1].conclusion.strip()
                if example_count
                else method.answer_summary.strip() or " / ".join(method.missing)
            )
            # 실행 예시는 에이전트가 제출한 근거다. 서버 발급 관측 ID는 생성하지 않는다.
            result = QuestionValidator.incomplete_result(summary)
            result.update(
                solvability="answerable" if method.outcome == "found" else "unverified",
                methodResult={
                    "methodId": saved["methodId"],
                    "methodNo": saved["methodNo"],
                    "methodRevision": question["methodRevision"],
                    "outcome": method.outcome,
                    "firstExampleNo": total - example_count + 1 if example_count else None,
                    "lastExampleNo": total if example_count else None,
                },
            )
            result["missingEvidence"] = [
                {"description": item, "referenceIds": [], "suggestedSources": []}
                for item in method.missing
            ]
            result["dataVerification"].update(source="method_examples")
            self._running(row)
            row.update(result, status="completed", verificationStatus="complete", validatedAt=now())
            self._stage_assessment(repo, question, row, actor)
            return self._record(repo, row, body, digest, self._public(row, question))

    @staticmethod
    def _mark_superseded(repo, question, recheck, added):
        """재검증이 같은 판에 예시를 더했으면 깨졌던 예시를 새 예시로 가린다(AGENT-517)."""
        saved = question.get("exploration") or {}
        status = saved.get("replayStatus") or {}
        if not recheck or not added or saved.get("methodId") != recheck["methodId"]:
            return
        if status.get("methodId") != recheck["methodId"]:
            return
        entry = status.get("examples", {}).get(str(recheck["exampleNo"]))
        if entry is None:
            return
        entry["supersededBy"] = saved["exampleCount"]
        # 로직 검증 기록은 방법 개정 번호를 올리지 않는다(진행 중 검증과 충돌하지 않게).
        repo.save_question(question)

    def incomplete(self, validation_id, body, actor):
        with self._locked(validation_id, actor) as repo:
            row = self._owned(repo, validation_id, actor)
            digest, replay = self._replay(row, body, "incomplete")
            if replay is not None:
                return replay
            self._running(row)
            result = QuestionValidator.incomplete_result(
                INCOMPLETE_REASONS[body.reason], row["toolObservations"]
            )
            self._running(row)
            row.update(
                result,
                status="completed",
                verificationStatus="incomplete",
                validatedAt=now(),
                error=None,
                errorCode=None,
                errorReason=None,
                incompleteReason=body.reason,
            )
            response = self._public(row, self._require(row["questionId"], repo))
            return self._record(repo, row, body, digest, response)

    def fail(self, validation_id, body, actor):
        with self._locked(validation_id, actor) as repo:
            row = self._owned(repo, validation_id, actor)
            digest, replay = self._replay(row, body, "fail")
            if replay is not None:
                return replay
            self._running(row)
            row.update(
                status="failed",
                errorCode=body.error_code,
                error="검증에 실패했습니다. 다시 시도해 주세요",
                validatedAt=now(),
            )
            response = self._public(row)
            return self._record(repo, row, body, digest, response)
