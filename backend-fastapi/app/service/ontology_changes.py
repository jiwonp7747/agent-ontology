"""확정 데이터와 분리된 변경 목록, 원자적인 사람 승인 적용."""

import logging
from contextlib import ExitStack
from copy import deepcopy
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import Field

from app.config.settings import get_settings
from app.db.store import get_store
from app.db.store_protocols import ChangeRepository
from app.security.models import AuthnMode
from app.security.permissions import principal_context
from app.service.ontology_approval_control import ApprovalControl
from app.service.ontology_change_models import ChangeDecision, ChangeProposal
from app.service.ontology_common import DefinitionError, fingerprint, now
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_metadata import OntologyConflictError, OntologyMetadataService
from app.service.ontology_metadata_candidates import MetadataCandidates
from app.service.ontology_question_models import QuestionCreate, QuestionDeleteBatch, QuestionUpdate
from app.service.ontology_questions import OntologyQuestionService
from app.service.ontology_rdf_approval import RDF_OPERATIONS, RdfApproval
from app.service.ontology_rdf_definitions import definition_snapshot, save_definition
from app.service.ontology_rdf_models import RdfCreate, RdfDefinitionApply
from app.service.ontology_service import (
    OntologyInputError,
    OntologyService,
    OntologyTypeNotFoundError,
)
from app.service.ontology_tool_catalog import (
    METADATA_TOOLS,
    execute_metadata_tool,
    metadata_change,
)

logger = logging.getLogger(__name__)


def _comparable(before):
    """승인 때 현재 snapshot과 비교할 기준 모양. 폐지한 키는 빼고 비교한다.

    AGENT-515 이전 버전이 만든 대기 변경의 before.objectType에는 queryMaxLimit이 있다.
    지금 snapshot에는 없으므로 빼지 않으면 모든 대기 메타데이터 변경이 CHANGE_STALE이 된다.
    """
    object_type = before.get("objectType") if isinstance(before, dict) else None
    if not isinstance(object_type, dict) or "queryMaxLimit" not in object_type:
        return before
    return {**before, "objectType": {k: v for k, v in object_type.items() if k != "queryMaxLimit"}}


class PublishAssessment(DefinitionModel):
    validation_id: UUID
    expected_revision: int = Field(ge=1)


COMMANDS = {
    "rdf_propose": RdfCreate,
    "rdf_definition_apply": RdfDefinitionApply,
    "cq_create": QuestionCreate,
    "cq_update": QuestionUpdate,
    "cq_delete_many": QuestionDeleteBatch,
    "cq_assessment_publish": PublishAssessment,
}


def normalize(body):
    operation, arguments = body.operation, deepcopy(body.arguments)
    if operation in METADATA_TOOLS and METADATA_TOOLS[operation][2] is not None:
        schema = METADATA_TOOLS[operation][0]
    elif operation in COMMANDS:
        schema = COMMANDS[operation]
    else:
        raise DefinitionError(422, "INVALID_OPERATION", "지원하지 않는 변경 제안입니다")
    payload = schema.model_validate(arguments)
    arguments = payload.model_dump(
        mode="json",
        by_alias=True,
        exclude_none=operation == "rdf_propose",
        exclude_unset=operation != "rdf_propose",
    )
    target_id = str(body.target_id) if body.target_id else None
    if operation == "cq_delete_many":
        if target_id is not None:
            raise DefinitionError(422, "TARGET_NOT_ALLOWED", "삭제 대상은 items에 지정해 주세요")
        return {"operation": operation, "targetId": None, "arguments": arguments}
    if operation in {"cq_create", "create_ontology_type", "rdf_propose"} and target_id is not None:
        raise DefinitionError(422, "TARGET_NOT_ALLOWED", "새 항목의 ID는 적용 시 서버가 생성합니다")
    embedded = getattr(payload, "object_type_id", None) or getattr(payload, "definition_id", None)
    if embedded is not None:
        if target_id is not None and target_id != str(embedded):
            raise DefinitionError(422, "TARGET_MISMATCH", "대상 ID가 일치하지 않습니다")
        target_id = str(embedded)
    if operation not in {"cq_create", "create_ontology_type", "rdf_propose"} and not target_id:
        raise DefinitionError(422, "TARGET_REQUIRED", "변경 대상을 지정해 주세요")
    return {"operation": operation, "targetId": target_id, "arguments": arguments}


class ChangeDomains:
    def __init__(self, connection):
        store = get_store()
        self.metadata_repo = store.metadata(connection=connection)
        self.question_repo = store.questions(connection=connection)
        self.rdf_repo = store.triples(connection=connection)
        self.source_repo = store.sources(connection=connection)
        self.pending_repo = store.sync_pending(connection=connection)
        self.definition_repo = store.definitions(connection=connection)
        self.change_repo = store.changes(connection=connection)
        # 데이터소스 목록도 같은 연결로 읽는다(트랜잭션 중 pool을 하나 더 쓰지 않게).
        self.metadata = OntologyService(
            self.metadata_repo,
            get_settings().datasource_credential_key,
            store.datasources(connection=connection),
        )
        self.metadata.rdf_sync = self.sync_metadata
        self.questions = OntologyQuestionService(
            self.question_repo, MetadataCandidates(self.metadata_repo), self.metadata
        )

    def lock(self, command, stack):
        operation, target = command["operation"], command["targetId"]
        if operation in RDF_OPERATIONS:
            self.rdf_repo.control = self.control
            stack.enter_context(self.rdf_repo.lock(deadline=self.control.deadline))
        elif operation in METADATA_TOOLS:
            stack.enter_context(self.metadata_repo.metadata_transaction())
        elif operation == "cq_delete_many":
            for question_id in sorted(item["questionId"] for item in command["arguments"]["items"]):
                stack.enter_context(self.question_repo.transaction(question_id))
        else:
            stack.enter_context(
                self.question_repo.transaction(
                    target, lock_names=operation in {"cq_create", "cq_update"}
                )
            )

    def type_classes(self):
        """등록된(보이는) 타입의 클래스 주소 집합. 메타데이터에서 매번 읽는다."""
        from app.service.ontology_service import type_class_iri

        return {
            type_class_iri(b["object_type"]["api_name"])
            for b in self.metadata_repo.list_type_bundles()
            if b["object_type"].get("is_visible") is not False
        }

    def table_relations(self):
        """등록된 테이블 관계의 RDF 관계 정보({주소: 정보}). 메타데이터에서 매번 읽는다."""
        from app.service.ontology_rdf_relations import table_relations

        return table_relations(self.metadata_repo.list_type_bundles())

    def sync_metadata(self, repo, before_bundles, actor, change_id=None, *, clear_pending=True):
        """메타데이터 변경 트랜잭션(같은 연결)에서 RDF 자동 행을 맞춘다. 반환: 통계 또는 None."""
        control = getattr(self, "control", None) or ApprovalControl()
        self.control = control
        self.rdf_repo.control = self.source_repo.control = self.pending_repo.control = control
        # 메타데이터 잠금 뒤 RDF 잠금을 잡는다. RDF 승인은 메타데이터를 잠그지 않아
        # 잠금 순서가 엇갈리지 않는다. SQLite 모드는 파일 쓰기 잠금이 하나라서 메타데이터
        # 트랜잭션이 첫 쓰기 전에 RDF 잠금을 먼저 잡는다(app/db/sqlite/repositories.py).
        with self.rdf_repo.lock(deadline=control.deadline):
            # 전체 동기화이므로 잠금 뒤 읽은 대기 표시를 성공하면 지운다(바뀐 행이 없어도 이미
            # 일치한다). 그 뒤 다른 트랜잭션이 넣은 표시는 남는다(AGENT-401).
            pending = self.pending_repo.pending_ids()
            bundles = repo.list_type_bundles()
            connections = self.metadata.data_sources.list_connections()
            result = RdfApproval(self).sync_metadata(
                before_bundles, bundles, connections, actor, change_id
            )
            self.title_changes = self.refresh_metadata_titles(bundles, connections)
            if clear_pending:
                self.pending_repo.delete(pending)
            return result

    def refresh_metadata_titles(self, bundles, connections):
        """메타데이터 출처 제목을 지금 이름(`컬럼 · 주문.고객번호`)으로 맞춘다(AGENT-401).

        자동 행 반영과 같은 트랜잭션에서 부른다. 트리플은 바꾸지 않으므로 그래프 버전도 그대로다."""
        from app.service.ontology_rdf_table_source import metadata_sources

        titles = {
            "metadata:" + ref: value["title"]
            for ref, value in metadata_sources(bundles, connections).items()
        }
        return self.source_repo.update_metadata_titles(titles)

    def _definition(self, definition_id, *, lock=False):
        value = self.definition_repo.get(definition_id, lock=lock)
        if value is None:
            raise DefinitionError(404, "DEFINITION_NOT_FOUND", "정의서를 찾을 수 없습니다")
        return value

    def _definition_id(self, command):
        if command["operation"] == "rdf_propose":
            return command["definitionId"]
        return command["targetId"]

    def after_propose(self, value):
        """제안 저장과 같은 트랜잭션에서 정의서를 검토 요청 상태로 만든다."""
        operation, actor = value["operation"], value["createUserId"]
        if operation == "rdf_propose":
            # 기존 입력 계약은 그대로 두고 정의서 1건(출처 = sourceId)으로 같은 반영 경로를 탄다.
            approval = RdfApproval(self)
            items = approval.propose_items(value["arguments"])
            source = self.source_repo.get(value["arguments"]["sourceId"])
            if source is None:
                raise DefinitionError(422, "RDF_SOURCE_NOT_FOUND", "출처를 먼저 등록해 주세요")
            _source_id, source_type, source_ref = approval.propose_source(source)
            definition = {
                "definitionId": value["definitionId"],
                "title": value["preview"]["title"],
                "status": "review",
                "sourceType": source_type,
                "sourceRef": source_ref,
                "revision": 1,
                "baseGraphVersion": value["preview"]["currentGraphVersion"],
                "appliedGraphVersion": None,
                "changeId": value["changeId"],
                "createUserId": actor,
                "updateUserId": actor,
            }
            self.definition_repo.create(definition)
            self.definition_repo.replace_items(definition["definitionId"], items)
            self.definition_repo.append_revision(
                definition["definitionId"], 1, definition_snapshot(definition, items), actor
            )
        elif operation == "rdf_definition_apply":
            definition = self._definition(value["targetId"], lock=True)
            expected = value["arguments"]["definitionRevision"]
            if definition["status"] != "drafting" or definition["revision"] != expected:
                raise DefinitionError(
                    409,
                    "REVISION_CONFLICT",
                    "정의서가 바뀌었습니다. 다시 확인해 주세요",
                    latest_revision=definition["revision"],
                )
            definition.update(
                status="review",
                baseGraphVersion=value["preview"]["currentGraphVersion"],
                changeId=value["changeId"],
            )
            save_definition(self.definition_repo, definition, expected, None, actor)

    def reject(self, value, actor):
        """반려: 정의서를 rejected로 남긴다(그래프 변화 없음)."""
        if value["operation"] == "rdf_propose" and "definitionId" not in value:
            return  # 0.1.x에서 만든 대기 제안: 정의서가 없다
        definition = self._definition(self._definition_id(value), lock=True)
        if definition["status"] == "review" and definition["changeId"] == value["changeId"]:
            definition["status"] = "rejected"
            save_definition(self.definition_repo, definition, definition["revision"], None, actor)

    def validate_rdf_iris(self, parsed, table_terms=frozenset()):
        from urllib.parse import quote, unquote

        from app.service.ontology_rdf_table_source import is_table_source_space
        from app.service.ontology_service import (
            _parse_id,
            instance_values,
            iri_prefix,
            pk_properties,
        )

        base = get_settings().ontology_iri_base.rstrip("/") + "/"
        bundles = classes = relations = None
        for iri in parsed["iris"]:
            if not iri.startswith(base):
                continue
            parts = iri[len(base) :].split("/")
            if not all(parts):
                raise DefinitionError(
                    422, "RDF_INSTANCE_IRI_INVALID", "정규 인스턴스 IRI가 필요합니다"
                )
            if is_table_source_space(iri):
                # 테이블 원천 주소(~ds·~prop·~key·관계/~join)는 저장된 metadata 행에 있는 것만
                # 인정한다(원본 없음 노드도 다시 연결할 수 있게, §3.4).
                if iri not in table_terms:
                    raise DefinitionError(
                        422,
                        "RDF_INSTANCE_IRI_INVALID",
                        "등록된 테이블·컬럼·속성 IRI가 필요합니다. 메타데이터에 먼저 등록하세요",
                    )
                continue
            if parts[0] == "~link":
                # 테이블 관계 주소({base}/~link/{출발 타입}/{관계}[/inverse])는 등록된 것만 인정
                if relations is None:
                    relations = self.table_relations()
                if iri not in relations:
                    raise DefinitionError(
                        422, "RDF_INSTANCE_IRI_INVALID", "등록된 테이블 관계 IRI가 필요합니다"
                    )
                continue
            api_name = unquote(parts[0])
            if len(parts) == 1:
                # 등록 타입의 클래스 주소({base}/{타입})는 정규 표기일 때만 인정한다.
                if classes is None:
                    classes = self.type_classes()
                if iri not in classes or iri != iri_prefix(api_name)[:-1]:
                    raise DefinitionError(
                        422, "RDF_INSTANCE_IRI_INVALID", "등록된 타입 IRI가 필요합니다"
                    )
                continue
            if bundles is None:
                bundles = {
                    b["object_type"]["api_name"]: b for b in self.metadata_repo.list_type_bundles()
                }
            bundle = bundles.get(api_name)
            if bundle is None or bundle["object_type"].get("is_visible") is False:
                raise DefinitionError(
                    422, "RDF_INSTANCE_IRI_INVALID", "등록된 타입 IRI가 필요합니다"
                )
            keys = pk_properties(bundle["properties"])
            if not keys or len(parts) - 1 != len(keys):
                raise DefinitionError(
                    422, "RDF_INSTANCE_IRI_INVALID", "정규 인스턴스 IRI가 필요합니다"
                )
            if len(keys) == 1:
                identifier = unquote(parts[1])
                if iri != iri_prefix(api_name) + quote(identifier, safe=""):
                    raise DefinitionError(
                        422, "RDF_INSTANCE_IRI_INVALID", "정규 인스턴스 IRI가 필요합니다"
                    )
            if len(keys) > 1 and iri != iri_prefix(api_name) + "/".join(parts[1:]):
                raise DefinitionError(
                    422, "RDF_INSTANCE_IRI_INVALID", "정규 인스턴스 IRI가 필요합니다"
                )
            try:
                if len(keys) == 1:
                    _parse_id(identifier, keys[0]["data_type"])
                else:
                    instance_values(keys, "/".join(parts[1:]))
            except OntologyInputError:
                raise DefinitionError(
                    422, "RDF_INSTANCE_IRI_INVALID", "정규 PK 문자열이 필요합니다"
                ) from None

    def snapshot(self, command):
        operation, target = command["operation"], command["targetId"]
        if operation == "rdf_propose":
            return {"graphVersion": str(self.rdf_repo.version())}
        if operation == "rdf_definition_apply":
            # 검토 요청 뒤 항목은 바뀌지 않는다. 상태·revision 전환은 스냅샷에서 뺀다.
            self._definition(target)
            return {
                "definitionId": target,
                "items": fingerprint(self.definition_repo.items(target)),
            }
        if operation in {"cq_create", "create_ontology_type"}:
            return None
        if operation in METADATA_TOOLS:
            return OntologyMetadataService(self.metadata).detail(target, include_deleted=True)
        if operation == "cq_delete_many":
            items = []
            for item in command["arguments"]["items"]:
                row = self.question_repo.get_question(item["questionId"])
                if row is None:
                    raise DefinitionError(404, "TARGET_NOT_FOUND", "삭제할 질문을 찾을 수 없습니다")
                items.append(
                    {
                        "questionId": row["questionId"],
                        "question": row["question"],
                        "revision": row["revision"],
                        "methodRevision": row.get("methodRevision", 0),
                        "isDeleted": False,
                        "snapshotHash": fingerprint(row),
                    }
                )
            return {"items": items}
        value = self.question_repo.get_question(target)
        if value is None:
            raise DefinitionError(404, "TARGET_NOT_FOUND", "변경 대상을 찾을 수 없습니다")
        return value

    def preview(self, command, before):
        operation, arguments = command["operation"], command["arguments"]
        if operation == "rdf_propose":
            return RdfApproval(self).prepare(arguments)
        if operation == "rdf_definition_apply":
            definition = self._definition(command["targetId"])
            if definition["status"] != "drafting":
                raise DefinitionError(
                    409, "DEFINITION_NOT_DRAFTING", "작성 중인 정의서만 검토 요청할 수 있습니다"
                )
            if definition["revision"] != arguments["definitionRevision"]:
                raise DefinitionError(
                    409,
                    "REVISION_CONFLICT",
                    "최신 변경과 차이를 확인하세요",
                    latest_revision=definition["revision"],
                )
            items = self.definition_repo.items(command["targetId"])
            if not items:
                raise DefinitionError(422, "RDF_NO_CHANGE", "변경할 트리플이 없습니다")
            RdfApproval(self).plan_definition(definition, items)
            return {
                **deepcopy(arguments),
                "title": definition["title"],
                "sourceType": definition["sourceType"],
                "sourceRef": definition["sourceRef"],
                "currentGraphVersion": str(self.rdf_repo.version()),
                "itemCount": len(items),
                "items": items,
                "changesInferenceRules": any(i["kind"] == "vocabulary" for i in items),
            }
        if operation == "cq_assessment_publish":
            row = self.question_repo.get_history(arguments["validationId"])
            if row is None or row["questionId"] != command["targetId"]:
                raise DefinitionError(404, "VALIDATION_NOT_FOUND", "평가를 찾을 수 없습니다")
            return {key: deepcopy(value) for key, value in row.items() if key != "requests"}
        if operation == "cq_delete_many":
            for item, row in zip(arguments["items"], before["items"], strict=True):
                if item["expectedRevision"] != row["revision"]:
                    raise DefinitionError(
                        409,
                        "REVISION_CONFLICT",
                        "선택한 질문이 변경됐습니다",
                        latest_revision=row["revision"],
                    )
            return {"items": [{**row, "isDeleted": True} for row in before["items"]]}
        if operation == "cq_update":
            return {
                **deepcopy(before),
                **{k: v for k, v in arguments.items() if k != "expectedRevision"},
            }
        if operation in METADATA_TOOLS:
            # 승인 시점이 아니라 제안 시점에 불변식 위반을 돌려준다(저장하지 않는 dry-run).
            payload = METADATA_TOOLS[operation][0].model_validate(arguments)
            OntologyMetadataService(self.metadata).validate_change(
                *metadata_change(operation, payload)
            )
        return deepcopy(arguments)

    def apply(self, command, actor):
        operation, target = command["operation"], command["targetId"]
        arguments = deepcopy(command["arguments"])
        if operation in RDF_OPERATIONS:
            if operation == "rdf_propose" and "definitionId" not in command:
                # 0.1.x에서 만든 대기 제안은 정의서가 없다. 승인 때 같은 내용으로 만든다(같은 검증).
                command["definitionId"] = str(
                    uuid5(NAMESPACE_URL, "rdf-definition:" + command["changeId"])
                )
                self.after_propose(command)
            definition_id = self._definition_id(command)
            definition = self._definition(definition_id, lock=True)
            if definition["status"] != "review" or definition["changeId"] != command["changeId"]:
                raise DefinitionError(
                    409, "DEFINITION_NOT_IN_REVIEW", "검토 요청 상태의 정의서가 아닙니다"
                )
            items = self.definition_repo.items(definition_id)
            result = RdfApproval(self).apply_definition(
                definition, items, actor, command["changeId"]
            )
            self.definition_repo.replace_items(definition_id, items)
            definition.update(status="approved", appliedGraphVersion=result["graphVersion"])
            save_definition(self.definition_repo, definition, definition["revision"], None, actor)
            return result
        if operation in METADATA_TOOLS:
            return execute_metadata_tool(
                operation, arguments, self.metadata, actor, command["changeId"]
            )
        if operation == "cq_delete_many":
            return {
                "items": [
                    self.questions.set_deleted(
                        item["questionId"], item["expectedRevision"], True, actor
                    )
                    for item in arguments["items"]
                ]
            }
        if operation == "cq_create":
            return self.questions.create(QuestionCreate.model_validate(arguments), actor)
        if operation == "cq_update":
            return self.questions.update(target, QuestionUpdate.model_validate(arguments), actor)
        if operation == "cq_assessment_publish":
            body = PublishAssessment.model_validate(arguments)
            return self.questions.publish_assessment(
                target, str(body.validation_id), actor, body.expected_revision
            )
        raise DefinitionError(422, "INVALID_OPERATION", "지원하지 않는 변경 제안입니다")


class OntologyChangeService:
    def __init__(self, repository: ChangeRepository, domains_factory=ChangeDomains):
        self.repository, self.domains_factory = repository, domains_factory

    def get(self, change_id, repo=None):
        value = (repo or self.repository).get(change_id)
        if value is None:
            raise DefinitionError(404, "CHANGE_NOT_FOUND", "변경 제안을 찾을 수 없습니다")
        return value

    def list(self, limit=20, offset=0, status=None, operation=None):
        rows = self.repository.list(limit + 1, offset, status, operation)
        return {
            "items": rows[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }

    def propose(self, body, actor, control=None):
        value, created = self._propose(body, actor)
        if (
            not created
            or body.operation not in RDF_OPERATIONS
            or get_settings().rdf_approval_mode != "immediate"
            or value["status"] != "pending"
        ):
            return value
        decision = ChangeDecision(
            request_id=uuid4(), digest=value["digest"], reason="RDF 즉시 반영 정책"
        )
        try:
            return self.decide(value["changeId"], decision, actor, "apply", control, policy=True)
        except Exception as error:
            failure = {
                "code": error.reason
                if isinstance(error, DefinitionError)
                else "STORAGE_UNAVAILABLE",
                "reason": "즉시 반영에 실패하여 제안이 대기 상태로 남았습니다",
            }
            try:
                with self.repository.transaction(value["changeId"]) as repo:
                    current = self.get(value["changeId"], repo)
                    if current["status"] == "pending":
                        current["applyError"] = failure
                        repo.save(current)
            except Exception:
                failure["recorded"] = False
            if isinstance(error, DefinitionError):
                error.change_id, error.apply_error = value["changeId"], failure
                raise
            raised = DefinitionError(503, "STORAGE_UNAVAILABLE", failure["reason"])
            raised.change_id, raised.apply_error = value["changeId"], failure
            raise raised from error

    def _propose(self, body, actor):
        command = normalize(body)
        # 원 요청은 출처 해석과 파싱보다 먼저 replay 비교한다.
        request_digest = fingerprint(command)
        with self.repository.transaction() as repo:
            prior = repo.replay(actor, str(body.request_id))
            if prior:
                if prior["requestDigest"] != request_digest:
                    raise DefinitionError(
                        409, "REQUEST_CONFLICT", "같은 요청 ID에 다른 변경이 있습니다"
                    )
                return prior, False
        with self.repository.transaction() as repo:
            prior = repo.replay(actor, str(body.request_id))
            if prior:
                if prior["requestDigest"] != request_digest:
                    raise DefinitionError(
                        409, "REQUEST_CONFLICT", "같은 요청 ID에 다른 변경이 있습니다"
                    )
                return prior, False
            domains = self.domains_factory(repo.connection)
            # 제안 생성은 대상 잠금을 잡지 않는다. CQ 결과 INSERT와 역순 잠금을 피한다.
            before = domains.snapshot(command)
            expected = command["arguments"].get("expectedRevision")
            current = (before.get("objectType", before) or {}).get("revision") if before else None
            if expected is not None and expected != current:
                raise DefinitionError(
                    409, "REVISION_CONFLICT", "기준 revision이 다릅니다", latest_revision=current
                )
            value = {
                **command,
                "changeId": str(uuid4()),
                "requestId": str(body.request_id),
                "requestDigest": request_digest,
                "before": before,
                "status": "pending",
                "createUserId": actor,
                "updateUserId": actor,
                "createdAt": now(),
            }
            if command["operation"] in RDF_OPERATIONS:
                value.update(
                    approvalMode=get_settings().rdf_approval_mode,
                    identityVerified=get_settings().auth_enabled,
                )
                if command["operation"] == "rdf_propose":
                    value.update(
                        sourceId=command["arguments"]["sourceId"],
                        definitionId=str(
                            uuid5(NAMESPACE_URL, "rdf-definition:" + value["changeId"])
                        ),
                    )
                else:
                    value["definitionId"] = command["targetId"]
                if not get_settings().auth_enabled:
                    value["identityWarning"] = "인증 off에서는 승인자 신원이 보장되지 않습니다"
            value["preview"] = domains.preview(command, before)
            value["digest"] = fingerprint(
                {"command": command, "before": before, "preview": value["preview"]}
            )
            if command["operation"] in RDF_OPERATIONS:
                domains.after_propose(value)
            repo.save(value, create=True)
            return deepcopy(value), True

    def decide(self, change_id, body, actor, action, control=None, *, policy=False):
        if action not in {"apply", "reject"}:
            raise ValueError("잘못된 승인 작업")
        decision = {
            "requestId": str(body.request_id),
            "actor": actor,
            "action": action,
            "reason": body.reason,
            "digest": body.digest,
        }
        if body.channel is not None:
            decision["channel"] = body.channel
        control = control or ApprovalControl()
        control.check()
        preflight = self.repository.read_for_approval(change_id, control)
        if preflight is None:
            raise DefinitionError(404, "CHANGE_NOT_FOUND", "변경 제안을 찾을 수 없습니다")
        rdf_apply = action == "apply" and preflight["operation"] in RDF_OPERATIONS
        options = {"rdf_lock": True} if rdf_apply else {}
        with (
            self.repository.transaction(change_id, control=control, **options) as repo,
            ExitStack() as stack,
        ):
            value = self.get(change_id, repo)
            if body.digest != value["digest"]:
                raise DefinitionError(
                    409, "CHANGE_DIGEST_CONFLICT", "검토한 변경 내용이 일치하지 않습니다"
                )
            if value["status"] != "pending":
                # 같은 결정의 재시도는 들어온 경로(channel)가 달라도 같은 결정으로 본다.
                if _without_channel(value.get("decision")) == _without_channel(decision):
                    return value
                raise DefinitionError(409, "CHANGE_TERMINAL", "이미 처리한 변경 제안입니다")
            if action == "apply":
                domains = self.domains_factory(repo.connection)
                domains.control = control
                if rdf_apply:
                    domains.rdf_repo.control = domains.source_repo.control = control
                control.check()
                if not rdf_apply:
                    domains.lock(value, stack)
                current = fingerprint(domains.snapshot(value))
                if current != fingerprint(_comparable(value["before"])):
                    raise DefinitionError(
                        409,
                        "RDF_GRAPH_STALE" if rdf_apply else "CHANGE_STALE",
                        "기준 데이터가 바뀌었습니다. 새 제안을 검토해 주세요",
                    )
                value["result"] = domains.apply(value, actor)
                if rdf_apply:
                    value["graphVersion"] = value["result"]["graphVersion"]
            elif value["operation"] in RDF_OPERATIONS:
                domains = self.domains_factory(repo.connection)
                domains.control = control
                domains.reject(value, actor)
            if value["operation"] in RDF_OPERATIONS:
                value["approvalMode"] = "immediate" if policy else "manual"
                value["identityVerified"] = get_settings().auth_enabled
                if policy:
                    decision["policy"] = "RDF_APPROVAL_MODE=immediate"
            value.update(
                status="applied" if action == "apply" else "rejected",
                decision=decision,
                updateUserId=actor,
                reviewedAt=now(),
            )
            control.check()
            repo.save(value)
            control.check()
            return deepcopy(value)

    def resync_metadata(self, actor, control=None, *, dry_run=False):
        """'자동 행 다시 맞추기'(AGENT-400 §2.13): 현재 메타데이터로 RDF 자동 행을 한 번 맞춘다.

        메타데이터 변경 적용과 같은 경로(메타데이터 잠금 → RDF 잠금 → sync_metadata)를 승인 흐름
        없이 실행한다. 바뀐 행이 없으면 아무것도 쓰지 않으므로 다시 실행해도 같다.
        dry_run은 같은 트랜잭션에서 계산한 뒤 되돌려(rollback) 바뀔 행 수만 돌려준다.
        """
        control = control or ApprovalControl()
        control.check()
        try:
            # 새 변경 행만 쓰므로 변경 목록 테이블을 잠그지 않는다(없는 ID라 행 잠금도 없음).
            with self.repository.transaction(str(uuid4()), control=control) as repo:
                domains = self.domains_factory(repo.connection)
                domains.control = control
                with domains.metadata_repo.metadata_transaction() as metadata:
                    result = domains.sync_metadata(metadata, None, actor, clear_pending=not dry_run)
                    version = domains.rdf_repo.version()
                titles = getattr(domains, "title_changes", 0)
                if dry_run:
                    raise _ResyncPreview(result, version, titles)
        except _ResyncPreview as preview:
            result, version, titles = preview.args
        empty = {"added": 0, "updated": 0, "deleted": 0, "detached": 0}
        return {
            "changed": result is not None or titles > 0,
            "dryRun": dry_run,
            "graphVersion": str(version),
            "rowChanges": result["rowChanges"] if result is not None else empty,
            # 출처 제목만 바뀐 수(AGENT-401). 트리플 행 변경과 따로 센다.
            "sourceTitleChanges": titles,
        }


class _ResyncPreview(Exception):
    """미리 보기 결과를 들고 트랜잭션을 되돌리게 하는 내부 신호."""


def _without_channel(decision):
    if not isinstance(decision, dict):
        return decision
    return {key: value for key, value in decision.items() if key != "channel"}


def stage_change(
    service, operation, arguments, actor, target_id=None, request_id=None, control=None
):
    value = service.propose(
        ChangeProposal(
            request_id=request_id or uuid4(),
            operation=operation,
            target_id=target_id,
            arguments=arguments,
        ),
        actor,
        **({"control": control} if control is not None else {}),
    )
    principal = principal_context.get()
    if (
        principal is None
        or principal.authn_mode != AuthnMode.DISABLED
        or value["status"] != "pending"
        or operation not in METADATA_TOOLS
        or METADATA_TOOLS[operation][2] is None
    ):
        return value
    # 인증 off는 메타데이터만 같은 제안·승인 경로로 즉시 반영해 변경 목록과 revision을 남긴다.
    decision = ChangeDecision(
        request_id=uuid4(), digest=value["digest"], reason="인증 off 모드 자동 반영"
    )
    try:
        return service.decide(value["changeId"], decision, actor, "apply")
    except Exception as error:
        # decide 트랜잭션이 rollback되어 제안은 pending으로 남는다. 같은 digest로 재시도할 수 있다.
        logger.warning(
            "인증 off 자동 반영 실패 changeId=%s type=%s", value["changeId"], type(error).__name__
        )
        if isinstance(error, DefinitionError):
            error.change_id = value["changeId"]
            raise
        status = (
            409
            if isinstance(error, OntologyConflictError)
            else 404
            if isinstance(error, OntologyTypeNotFoundError)
            else 422
            if isinstance(error, OntologyInputError)
            else None
        )
        if status is None:
            raise
        failure = DefinitionError(
            status, "AUTO_APPLY_FAILED", f"{error} 변경 제안은 대기 상태로 남았습니다"
        )
        failure.change_id = value["changeId"]
        raise failure from error


def propose_assessment(
    question_id, validation_id, expected_revision, actor, connection, assessment
):
    """CQ 평가 트랜잭션 안에서 새 제안만 INSERT하여 역순 잠금을 만들지 않는다."""
    command = {
        "operation": "cq_assessment_publish",
        "targetId": question_id,
        "arguments": {"validationId": validation_id, "expectedRevision": expected_revision},
    }
    store = get_store()
    before = store.questions(connection=connection).get_question(question_id)
    value = {
        **command,
        "changeId": str(uuid5(NAMESPACE_URL, "ontology-assessment:" + validation_id)),
        "requestId": validation_id,
        "requestDigest": fingerprint(command),
        "before": before,
        "status": "pending",
        "createUserId": actor,
        "updateUserId": actor,
        "createdAt": now(),
        "preview": deepcopy(assessment),
        "digest": fingerprint({"command": command, "before": before, "preview": assessment}),
    }
    store.changes(connection=connection).save(value, create=True)
    return value
