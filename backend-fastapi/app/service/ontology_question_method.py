"""CQ 등록·재현 방법 저장·사람 확인. 승인 절차 없이 바로 반영하며 개정 번호로 충돌을 처리한다."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.service.ontology_common import DefinitionError, dump, fingerprint, now
from app.service.ontology_question_method_models import MAX_EXAMPLES
from app.service.ontology_question_replay import attach_warnings
from app.service.ontology_service import OntologyInputError, OntologyTypeNotFoundError
from app.service.ontology_tool_resolve import (
    _find,
    _hint,
    resolve_link,
    resolve_property,
    resolve_type,
)

logger = logging.getLogger(__name__)
# 로직 검증 작업 하나의 잠금 시간. 플랫폼은 질문당 이보다 짧은 시간 안에 결과를 보낸다.
REPLAY_LEASE_SECONDS = 900
# 재현 방법의 tool 단계에 쓸 수 있는 읽기 도구. 쓰기 도구는 절차로 저장하지 않는다.
RDF_READ_TOOLS = (
    "ontology_rdf_vocabulary",
    "ontology_rdf_vocabulary_term",
    "ontology_rdf_dangling",
    "ontology_rdf_traverse",
    "ontology_rdf_source_search",
    "ontology_rdf_triple_list",
    "ontology_rdf_triple_count",
)
EXTRA_READ_TOOLS = (
    "ontology_describe",
    "ontology_search",
    "ontology_traverse",
    "ontology_change_read",
    "ontology_change_list",
    "ontology_cq_list",
    "ontology_cq_read",
)


def public(question, *, detail=False, recheck=None):
    """MCP·REST 공용 요약. 목록은 요약, 단건은 exploration 전체."""
    exploration = question.get("exploration") or {}
    status = exploration.get("status", "unexplored")
    item = {
        "questionId": question["questionId"],
        "question": question["question"],
        "status": status,
        "revision": question["revision"],
        "methodRevision": question.get("methodRevision", 0),
        "updatedAt": question.get("updatedAt"),
    }
    if question.get("isDeleted"):
        item["isDeleted"] = True
    if not detail:
        return item
    item.update(
        purpose=question.get("purpose", ""),
        criteria=question.get("criteria", ""),
        previousMethodCount=question.get("archivedMethodCount", 0),
    )
    # 예시가 생기기 전에 저장된 방법은 methodId·methodNo·exampleCount가 없다.
    # 다음 판 번호(처음이면 1판), 예시 없음으로 읽는다(화면은 "예시 없음").
    item["exploration"] = (
        {
            "methodNo": untracked_method_no(question),
            "exampleCount": 0,
            # 로직 검증 잠금은 작업 사이의 내부 값이라 읽기에 싣지 않는다.
            **{k: v for k, v in exploration.items() if k != "replayLease"},
            "needsRecheck": recheck,
        }
        if exploration
        else None
    )
    return item


def untracked_method_no(question):
    """판 번호 없이 저장된 최신 방법의 번호. 예시 기능 전 방법은 1판이고, 이전 버전으로
    되돌린 동안 저장된 방법은 이미 쓴 번호 다음이다(지난 판 번호와 겹치지 않게)."""
    return question.get("lastMethodNo", 0) + 1


def version_summary(payload):
    """지난 판 목록의 한 줄. 본문(절차·답)은 단건 조회에서 읽는다."""
    return {
        key: payload.get(key)
        for key in (
            "methodId",
            "methodNo",
            "status",
            "exampleCount",
            "question",
            "verifiedAt",
            "confirmedBy",
            "confirmedAt",
            "archivedAt",
            "archivedReason",
        )
    }


class QuestionMethodMixin:
    """OntologyQuestionService에 더하는 CQ 등록·방법 저장. graph_version은 호출 가능한 값 공급자."""

    graph_version = None

    def _graph_version(self):
        if self.graph_version is None:
            return None
        try:
            return self.graph_version()
        except Exception as error:
            logger.warning(
                "ontology_cq_graph_version_unavailable error_type=%s", type(error).__name__
            )
            return None

    def _metadata_version(self):
        return fingerprint(self.metadata_service.metadata_candidates())

    def register(self, body, actor):
        with self.repository.transaction(lock_names=True) as repo:
            existing = repo.find_question(body.question)
            if existing is not None:
                return {**_summary(existing), "created": False}
            value = {
                **dump(body),
                "questionId": str(uuid4()),
                "revision": 1,
                "createdAt": now(),
                "updatedAt": now(),
                "createUserId": actor,
                "updateUserId": actor,
            }
            repo.save_question(value, create=True)
        return {**_summary(value), "created": True}

    def list_summary(self, body):
        rows = self.repository.list_questions(
            body.limit + 1, body.offset, body.q, body.status, deleted_only=body.deleted_only
        )
        return {
            "items": [public(row) for row in rows[: body.limit]],
            "limit": body.limit,
            "offset": body.offset,
            "hasMore": len(rows) > body.limit,
        }

    def read_method(self, question_id, examples_limit=0, examples_offset=0):
        question = self._require(question_id)
        recheck = None
        exploration = question.get("exploration")
        if exploration and exploration.get("status") != "unexplored":
            try:
                metadata = self._metadata_version()
            except Exception:
                metadata = None
            graph = self._graph_version()
            recheck = {
                "metadata": None
                if metadata is None
                else metadata != exploration.get("metadataVersion"),
                "graph": None if graph is None else graph != exploration.get("graphVersion"),
            }
        item = public(question, detail=True, recheck=recheck)
        if examples_limit and item["exploration"]:
            page = self._example_page(question, examples_limit, examples_offset)
            item["exploration"].update(
                examples=page["items"],
                examplesOffset=page["offset"],
                examplesHasMore=page["hasMore"],
            )
        return item

    def list_examples(self, question_id, limit, offset=0, method_id=None):
        question = self._require(question_id)
        current = (question.get("exploration") or {}).get("methodId")
        if method_id is None or method_id == current:
            return self._example_page(question, limit, offset)
        version = self._require_version(question_id, method_id)
        return self._example_page(question, limit, offset, version)

    def _example_page(self, question, limit, offset, version=None):
        """한 판(기본은 최신 판)의 예시를 EXAMPLE_NO 순서로 읽는다."""
        method = version or question.get("exploration") or {}
        method_id = method.get("methodId")
        total = method.get("exampleCount", 0)
        rows = self.repository.list_examples(method_id, limit, offset) if method_id else []
        return {
            "items": [{"exampleNo": offset + n, **row} for n, row in enumerate(rows, 1)],
            "total": total,
            "limit": limit,
            "offset": offset,
            "hasMore": offset + len(rows) < total,
            "methodId": method_id,
            "methodNo": (method.get("methodNo") or untracked_method_no(question))
            if method
            else None,
            "latest": version is None,
            "methodRevision": question.get("methodRevision", 0),
        }

    def list_method_versions(self, question_id, limit, offset=0):
        """지난 판 목록(최근 판부터). 최신 판은 read_method로 읽는다."""
        question = self._require(question_id)
        total = question.get("archivedMethodCount", 0)
        rows = self.repository.list_method_versions(question_id, limit, offset)
        return {
            "items": [version_summary(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
            "hasMore": offset + len(rows) < total,
        }

    def read_method_version(self, question_id, method_id):
        self._require(question_id)
        return self._require_version(question_id, method_id)

    def _require_version(self, question_id, method_id):
        version = self.repository.get_method_version(question_id, method_id)
        if version is None:
            raise DefinitionError(404, "CQ_METHOD_NOT_FOUND", "이 질문의 재현 방법 판이 아닙니다")
        return version

    @staticmethod
    def _archive_method(repo, value, exploration, actor, reason):
        """최신 판을 지난 판으로 보관한다. 보관 행은 바꾸거나 지우지 않는다."""
        if not exploration or exploration.get("status", "unexplored") == "unexplored":
            return
        method_id = exploration.get("methodId") or str(uuid4())
        method_no = exploration.get("methodNo") or untracked_method_no(value)
        payload = {
            **{k: v for k, v in exploration.items() if k != "replayLease"},
            "methodId": method_id,
            "methodNo": method_no,
            "exampleCount": exploration.get("exampleCount", 0),
            "question": value["question"],
            "archivedAt": now(),
            "archivedBy": actor,
            "archivedReason": reason,
        }
        repo.insert_method_version(value["questionId"], method_id, method_no, payload, actor)
        value["archivedMethodCount"] = value.get("archivedMethodCount", 0) + 1
        value["lastMethodNo"] = max(value.get("lastMethodNo", 0), method_no)

    def _related(self, body):
        try:
            return self._resolve_related(body)
        except (OntologyTypeNotFoundError, OntologyInputError) as error:
            raise DefinitionError(422, "RELATED_NOT_FOUND", str(error)) from None

    def _resolve_related(self, body):
        names = (body.related_types, body.related_properties, body.related_links)
        if not any(names):
            return {"relatedTypes": [], "relatedProperties": [], "relatedLinks": []}
        full = self.metadata_service.metadata_repository.read_catalog()
        # 삭제된 항목은 재현 방법의 관련 항목으로 저장하지 않는다.
        catalog = {
            key: [row for row in rows if not row.get("is_deleted")]
            if key in {"object_types", "properties", "links"}
            else rows
            for key, rows in full.items()
        }
        types = {t["id"]: t for t in catalog["object_types"]}
        out = {"relatedTypes": [], "relatedProperties": [], "relatedLinks": []}
        type_ids = {t["id"].lower(): t["id"] for t in catalog["object_types"]}
        for value in body.related_types:
            row = resolve_type(catalog, type_ids.get(value.lower(), value))
            out["relatedTypes"].append({"id": row["id"], "apiName": row["api_name"]})
        for key, rows, field, resolver in (
            ("relatedProperties", catalog["properties"], "object_type_id", resolve_property),
            ("relatedLinks", catalog["links"], "source_type_id", resolve_link),
        ):
            values = body.related_properties if key == "relatedProperties" else body.related_links
            for value in values:
                ids = {r["id"].lower(): r["id"] for r in rows}
                row = _find(rows, ids[value.lower()]) if value.lower() in ids else None
                if row is None:
                    type_name, _, member = value.partition(".")
                    if not member:
                        raise DefinitionError(
                            422,
                            "RELATED_NOT_FOUND",
                            f"'{value}'은(는) UUID이거나 '타입apiName.이름' 형식이어야 합니다",
                        )
                    row = resolver(catalog, resolve_type(catalog, type_name), member)
                owner = types[row[field]]
                out[key].append(
                    {"id": row["id"], "apiName": row["api_name"], "typeApiName": owner["api_name"]}
                )
        return out

    def _check_tools(self, body):
        from app.service.ontology_tool_catalog import METADATA_TOOLS, READ_TOOLS

        # operation이 None인 도구만 읽기 도구다(쓰기 도구는 변경 목록을 만든다).
        allowed = {name for name, row in {**METADATA_TOOLS, **READ_TOOLS}.items() if row[2] is None}
        allowed |= set(RDF_READ_TOOLS) | set(EXTRA_READ_TOOLS)
        for step in body.procedure:
            if step.kind == "tool" and step.tool not in allowed:
                raise DefinitionError(
                    422,
                    "TOOL_NOT_ALLOWED",
                    f"절차에는 읽기 도구만 쓸 수 있습니다: '{step.tool}'. "
                    + _hint(step.tool, sorted(allowed)),
                )

    def save_method(self, body, actor):
        if body.save_mode == "append":
            return self._append_examples(body, actor)
        self._check_tools(body)
        related = self._related(body)
        metadata_version = self._metadata_version()
        graph_version = self._graph_version()
        question_id = str(body.question_id)
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            self._check_method_revision(value, body.expected_method_revision)
            old = value.get("exploration")
            previous = (old or {}).get("status")
            # 새 판을 만든다. 최신 판은 예시와 함께 지난 판으로 보관하고 지우지 않는다.
            self._archive_method(repo, value, old, actor, "replaced")
            method_no = value.get("lastMethodNo", 0) + 1
            method_id = str(uuid4())
            examples = [
                example.model_dump(mode="json", by_alias=True, exclude_none=True)
                for example in body.examples
            ]
            warnings = attach_warnings(examples, 1)
            repo.insert_examples(question_id, method_id, examples, actor)
            exploration = {
                "methodId": method_id,
                "methodNo": method_no,
                "exampleCount": len(examples),
                "status": "agent_found" if body.outcome == "found" else "unanswerable",
                "procedure": [
                    step.model_dump(mode="json", by_alias=True, exclude_none=True)
                    for step in body.procedure
                ],
                **related,
                "answerSummary": body.answer_summary.strip(),
                "unanswerable": (
                    {"kind": body.missing_kind, "missing": body.missing}
                    if body.outcome == "unanswerable"
                    else None
                ),
                "verifiedAt": now(),
                "metadataVersion": metadata_version,
                "graphVersion": graph_version,
                "exploredBy": actor,
            }
            value.update(
                exploration=exploration,
                lastMethodNo=method_no,
                methodRevision=value.get("methodRevision", 0) + 1,
                updatedAt=now(),
                updateUserId=actor,
            )
            repo.save_question(value)
        result = {**_summary(value), **warnings}
        if previous == "human_confirmed":
            result["confirmationCleared"] = True
        return result

    def _append_examples(self, body, actor):
        """최신 판 절차는 그대로 두고 예시만 덧붙인다. 기존 예시는 다시 받지 않는다."""
        question_id = str(body.question_id)
        procedure = [
            step.model_dump(mode="json", by_alias=True, exclude_none=True)
            for step in body.procedure
        ]
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            self._check_method_revision(value, body.expected_method_revision)
            exploration = value.get("exploration") or {}
            if exploration.get("status") not in {"agent_found", "human_confirmed"}:
                raise DefinitionError(
                    409,
                    "CQ_APPEND_NOT_ALLOWED",
                    "예시는 찾은 방법(agent_found·human_confirmed)에만 덧붙일 수 있습니다. "
                    "saveMode=new로 방법을 먼저 저장해 주세요",
                )
            stored = exploration.get("procedure") or []
            if procedure != stored:
                raise DefinitionError(
                    422,
                    "PROCEDURE_MISMATCH",
                    "append의 procedure가 저장된 최신 절차와 다릅니다("
                    + _first_difference(procedure, stored)
                    + "). ontology_cq_read의 procedure를 그대로 보내거나, 절차를 바꾸려면 "
                    "saveMode=new로 새 판을 저장해 주세요",
                )
            count = exploration.get("exampleCount", 0)
            if count + len(body.examples) > MAX_EXAMPLES:
                raise DefinitionError(
                    422,
                    "EXAMPLE_LIMIT",
                    f"한 판의 예시는 {MAX_EXAMPLES}개까지입니다(지금 {count}개)",
                )
            if not exploration.get("methodId"):
                # 판 번호 없이 저장된 방법은 여기서 판 ID와 다음 판 번호를 받는다.
                exploration.update(methodId=str(uuid4()), methodNo=untracked_method_no(value))
                value["lastMethodNo"] = exploration["methodNo"]
            examples = [
                example.model_dump(mode="json", by_alias=True, exclude_none=True)
                for example in body.examples
            ]
            warnings = attach_warnings(examples, count + 1)
            repo.insert_examples(
                question_id, exploration["methodId"], examples, actor, start=count + 1
            )
            cleared = exploration.get("status") == "human_confirmed"
            if cleared:
                # 확인 뒤 더한 예시를 화면이 구분하도록 직전 확인을 남긴다.
                exploration["previousConfirmation"] = {
                    "confirmedBy": exploration.pop("confirmedBy", None),
                    "confirmedAt": exploration.pop("confirmedAt", None),
                    "confirmedExampleCount": exploration.pop("confirmedExampleCount", 0),
                }
                exploration["status"] = "agent_found"
            exploration.update(exampleCount=count + len(examples), examplesUpdatedAt=now())
            value.update(
                exploration=exploration,
                methodRevision=value.get("methodRevision", 0) + 1,
                updatedAt=now(),
                updateUserId=actor,
            )
            repo.save_question(value)
        result = {**_summary(value), "exampleCount": exploration["exampleCount"], **warnings}
        if cleared:
            result["confirmationCleared"] = True
        return result

    def claim_replay(self, question_id, body, actor):
        """질문 하나의 로직 검증 작업을 잡는다(AGENT-517). 여러 서버 중 한 작업만 돈다."""
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            exploration = _replay_target(value, body.method_id)
            lease = exploration.get("replayLease")
            current = datetime.now(UTC)
            if lease and datetime.fromisoformat(lease["until"]) > current:
                raise DefinitionError(
                    409, "REPLAY_RUNNING", "이 질문의 로직 검증이 이미 진행 중입니다"
                )
            if any(
                row["status"] == "running"
                and row.get("deadline")
                and datetime.fromisoformat(row["deadline"]) > current
                for row in repo.list_history(question_id, 50, 0)
            ):
                raise DefinitionError(
                    409,
                    "VALIDATION_RUNNING",
                    "이 질문의 CQ 검증이 진행 중입니다. 끝난 뒤에 다시 시도해 주세요",
                )
            lease = {
                "leaseId": str(uuid4()),
                "until": (current + timedelta(seconds=REPLAY_LEASE_SECONDS)).isoformat(),
                "by": actor,
            }
            exploration["replayLease"] = lease
            value["exploration"] = exploration
            repo.save_question(value)
        return {**_summary(value), "leaseId": lease["leaseId"], "leaseUntil": lease["until"]}

    def release_replay(self, question_id, lease_id):
        """실패한 작업의 잠금을 푼다. 다른 작업의 잠금이면 그대로 둔다."""
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            exploration = value.get("exploration") or {}
            lease = exploration.get("replayLease")
            if lease and lease["leaseId"] == str(lease_id):
                exploration.pop("replayLease")
                repo.save_question(value)
        return _summary(value)

    def record_replay(self, question_id, body, actor):
        """로직 검증 결과를 예시별 마지막 값으로 남긴다(AGENT-517). 방법 개정 번호는 그대로다."""
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            exploration = _replay_target(value, body.method_id)
            lease = exploration.get("replayLease") or {}
            # 한 잠금에 결과는 한 번(질문당 닫힌 예시 최대 20개)만 보낸다. 시간이 지난 잠금의
            # 결과는 다른 작업이 아직 잡지 않았어도 받지 않는다.
            if lease.get("leaseId") != str(body.lease_id) or datetime.fromisoformat(
                lease["until"]
            ) <= datetime.now(UTC):
                raise DefinitionError(
                    409,
                    "REPLAY_LEASE_LOST",
                    "로직 검증 작업 시간이 지나 다른 작업이 맡았습니다. 다시 검증해 주세요",
                )
            exploration.pop("replayLease")
            count = exploration.get("exampleCount", 0)
            beyond = [item.example_no for item in body.results if item.example_no > count]
            if beyond:
                raise DefinitionError(
                    422, "EXAMPLE_NOT_FOUND", f"이 판에 예시 {beyond[0]}번이 없습니다"
                )
            status = exploration.get("replayStatus") or {}
            if status.get("methodId") != str(body.method_id):
                status = {"methodId": str(body.method_id), "examples": {}}
            checked_at = now()
            recheck = str(body.recheck_validation_id) if body.recheck_validation_id else None
            for item in body.results:
                previous = status["examples"].get(str(item.example_no), {})
                entry = {
                    "result": item.result,
                    "checkedAt": checked_at,
                    "checkedBy": actor,
                    "stepsRun": item.steps_run,
                    "detail": item.detail,
                }
                if item.cause:
                    entry["cause"] = item.cause
                if "supersededBy" in previous:
                    entry["supersededBy"] = previous["supersededBy"]
                if recheck and item.result == "mismatch":
                    entry["recheckValidationId"] = recheck
                status["examples"][str(item.example_no)] = entry
            exploration["replayStatus"] = status
            value["exploration"] = exploration
            repo.save_question(value)
        return {**_summary(value), "replayStatus": status}

    @staticmethod
    def _check_method_revision(value, expected):
        """탐색 개정 번호 검사. 질문 개정 번호(문구·목적·기준)는 건드리지 않는다."""
        current = value.get("methodRevision", 0)
        if current != expected:
            raise DefinitionError(
                409,
                "REVISION_CONFLICT",
                "다른 변경이 있습니다. ontology_cq_read로 다시 확인해 주세요(methodRevision 기준)",
                latest_revision=current,
            )

    def confirm(self, question_id, expected_method_revision, actor):
        with self.repository.transaction(question_id) as repo:
            value = self._require(question_id, repo)
            self._check_method_revision(value, expected_method_revision)
            exploration = value.get("exploration") or {}
            if exploration.get("status") not in {"agent_found", "unanswerable"}:
                raise DefinitionError(
                    409,
                    "CQ_NOT_CONFIRMABLE",
                    "에이전트가 찾은(또는 찾지 못한) 방법만 확인할 수 있습니다",
                )
            exploration.pop("previousConfirmation", None)
            exploration.update(
                status="human_confirmed",
                confirmedBy=actor,
                confirmedAt=now(),
                # 확인한 시점의 예시 수. 이후 덧붙인 예시는 확인 뒤 추가로 보인다.
                confirmedExampleCount=exploration.get("exampleCount", 0),
            )
            value.update(
                exploration=exploration,
                methodRevision=value.get("methodRevision", 0) + 1,
                updatedAt=now(),
                updateUserId=actor,
            )
            repo.save_question(value)
        return _summary(value)


def _first_difference(sent, stored):
    if len(sent) != len(stored):
        return f"보낸 단계 {len(sent)}개, 저장된 단계 {len(stored)}개"
    number = next(n for n, (a, b) in enumerate(zip(sent, stored, strict=True), 1) if a != b)
    keys = sorted(
        k
        for k in {*sent[number - 1], *stored[number - 1]}
        if sent[number - 1].get(k) != stored[number - 1].get(k)
    )
    return f"단계 {number}의 {'·'.join(keys)}이(가) 다릅니다"


def _replay_target(question, method_id):
    exploration = question.get("exploration") or {}
    if exploration.get("methodId") != str(method_id):
        raise DefinitionError(
            409,
            "METHOD_CHANGED",
            "로직 검증 중 다른 판이 저장됐습니다. 최신 판으로 다시 검증해 주세요",
        )
    return exploration


def _summary(question):
    exploration = question.get("exploration") or {}
    return {
        "questionId": question["questionId"],
        "revision": question["revision"],
        "methodRevision": question.get("methodRevision", 0),
        "status": exploration.get("status", "unexplored"),
    }
