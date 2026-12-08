"""정의서(RDF 변경 묶음) 작성·검토 요청·조회와 행 이력 조회(AGENT-383 §3.1).

상태: drafting(작성 중) → review(검토 요청) → approved(전부 반영)/rejected(반려).
승인·반려는 변경 목록의 rdf_definition_apply 항목을 기존 사람 확인 경로로 결정한다
(ontology_changes). 검토 요청 뒤에는 수정할 수 없다.
"""

from copy import deepcopy
from uuid import uuid4

from app.db.store_protocols import DefinitionRepository, SourceRepository, TripleRepository
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_models import (
    RdfDefinitionCreate,
    RdfDefinitionSave,
    RdfTripleListQuery,
)


def definition_snapshot(definition, items):
    """정의서 이력 스냅샷(정의서+항목 전체)."""
    return {**deepcopy(definition), "items": deepcopy(items)}


def save_definition(repo, value, expected_revision, items, actor):
    """revision을 올려 저장하고 정의서 이력 1건을 남긴다. items가 None이면 항목은 그대로 둔다."""
    value = {**value, "revision": expected_revision + 1, "updateUserId": actor}
    if repo.update(value, expected_revision) != 1:
        raise DefinitionError(
            409, "REVISION_CONFLICT", "최신 변경과 차이를 확인하세요", latest_revision=None
        )
    if items is not None:
        repo.replace_items(value["definitionId"], items)
    else:
        items = repo.items(value["definitionId"])
    repo.append_revision(
        value["definitionId"], value["revision"], definition_snapshot(value, items), actor
    )
    return value, items


def triple_items(repo, rows):
    """목록·상세 공용 행 모양. 현재 행은 지금 연결된 출처, 삭제된 직접 행은 삭제 직전 이력의 출처를
    보여 준다(삭제된 행의 연결은 모두 끊겨 있다)."""
    sources = {}
    current = [r["triple_id"] for r in rows if r["is_deleted"] == "N"]
    for link in repo.active_links(current):
        sources.setdefault(link["triple_id"], []).append(
            source_item(link["source_id"], link.get("source_type"), link.get("source_ref"), link)
        )
    deleted = [r["triple_id"] for r in rows if r["is_deleted"] == "Y" and r["is_inferred"] == "N"]
    snapshots = repo.last_active_sources(deleted) if deleted else {}
    known = {
        row["source_id"]: row
        for row in repo.sources_for({s["sourceId"] for v in snapshots.values() for s in v})
    }
    for triple_id, values in snapshots.items():
        sources[triple_id] = [
            source_item(s["sourceId"], s.get("type"), s.get("ref"), known.get(s["sourceId"]))
            for s in values
        ]
    return [
        {
            "tripleId": row["triple_id"],
            "subject": {"type": "iri", "value": row["subject_iri"]},
            "predicate": {"type": "iri", "value": row["predicate_iri"]},
            "object": row["object_term"],
            "kind": row["kind"],
            "origin": "inferred" if row["is_inferred"] == "Y" else "extracted",
            "deleted": row["is_deleted"] == "Y",
            "graphVersion": str(row["graph_version"]),
            "sources": sources.get(row["triple_id"], []),
        }
        for row in rows
    ]


def source_item(source_id, source_type, source_ref, row):
    """출처 표시값. 출처 행이 지워지지 않으므로 제목은 보통 있고, 없으면 None이다."""
    row = row or {}
    item = {
        "sourceId": source_id,
        "sourceType": source_type or row.get("source_type") or "document",
        "title": row.get("title"),
    }
    if source_ref or row.get("source_ref"):
        item["sourceRef"] = source_ref or row.get("source_ref")
    return item


class OntologyRdfDefinitionService:
    def __init__(
        self,
        repository: DefinitionRepository,
        triple_repository: TripleRepository,
        changes=None,
        source_repository: SourceRepository | None = None,
        metadata=None,
    ):
        self.repository, self.triples, self.changes = repository, triple_repository, changes
        self.sources = source_repository
        # 메타데이터 출처의 원본 화면을 찾는 온톨로지 서비스(AGENT-401). 없으면 origin이 없다.
        self.metadata = metadata

    def _require(self, repo, definition_id, *, lock=False):
        value = repo.get(definition_id, lock=lock)
        if value is None:
            raise DefinitionError(404, "DEFINITION_NOT_FOUND", "정의서를 찾을 수 없습니다")
        return value

    def _items(self, payload):
        """입력 항목에 순번·항목 ID를 붙이고 update·remove 대상의 작성 시점 해시·분류를 채운다."""
        items = [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in payload]
        targets = {item["tripleId"] for item in items if "tripleId" in item}
        rows = {row["triple_id"]: row for row in self.triples.rows_for_ids(sorted(targets))}
        result = []
        for seq, item in enumerate(items, start=1):
            value = {**item, "itemId": str(uuid4()), "seqNo": seq}
            if item["action"] == "add":
                value.setdefault("kind", "data")
            else:
                row = rows.get(item["tripleId"])
                if row is None or row["is_inferred"] != "N" or row["is_deleted"] != "N":
                    raise DefinitionError(
                        409, "RDF_TRIPLE_NOT_FOUND", "대상 행이 없거나 이미 삭제되었습니다"
                    )
                value["baseHash"] = bytes(row["triple_hash"]).hex()
                value.setdefault("kind", "data" if row["kind"] == "metadata" else row["kind"])
            result.append(value)
        return result

    def list(self, status=None, limit=20, offset=0):
        rows = self.repository.list(limit + 1, offset, status)
        return {
            "items": rows[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }

    def get(self, definition_id):
        return self.get_in(self.repository, definition_id)

    def create(self, body, actor):
        body = RdfDefinitionCreate.model_validate(body)
        items = self._items(body.items)
        value = {
            "definitionId": str(uuid4()),
            "title": body.title,
            "status": "drafting",
            "sourceType": body.source_type,
            "sourceRef": body.source_ref,
            "revision": 1,
            "baseGraphVersion": None,
            "appliedGraphVersion": None,
            "changeId": None,
            "createUserId": actor,
            "updateUserId": actor,
        }
        with self.repository.transaction() as repo:
            snapshot = definition_snapshot(value, items)
            if body.copied_from is not None:
                origin = self._require(repo, str(body.copied_from))
                # 반려된 정의서만 복제해 다시 쓴다(작성 중·검토 중·승인은 그 정의서를 쓴다).
                if origin["status"] != "rejected":
                    raise DefinitionError(
                        409, "DEFINITION_NOT_REJECTED", "반려된 정의서만 복제해 다시 쓸 수 있습니다"
                    )
                snapshot["copiedFrom"] = origin["definitionId"]
            repo.create(value)
            repo.replace_items(value["definitionId"], items)
            repo.append_revision(value["definitionId"], 1, snapshot, actor)
            return self.get_in(repo, value["definitionId"])

    def get_in(self, repo, definition_id):
        """상세·생성·저장 응답(같은 모양): 정의서+항목과 복제 관계(관리 화면 상호 링크).

        복제본 찾기는 반려된 정의서에서만 한다.
        """
        value = self._require(repo, definition_id)
        result = definition_snapshot(value, repo.items(definition_id))
        result.update(repo.copy_links(definition_id, with_copies=value["status"] == "rejected"))
        return result

    def save(self, definition_id, body, actor):
        body = RdfDefinitionSave.model_validate(body)
        items = self._items(body.items)
        with self.repository.transaction() as repo:
            value = self._require(repo, definition_id, lock=True)
            if value["status"] != "drafting":
                raise DefinitionError(
                    409, "DEFINITION_NOT_DRAFTING", "검토 요청·승인·반려 뒤에는 수정할 수 없습니다"
                )
            if value["revision"] != body.expected_revision:
                raise DefinitionError(
                    409,
                    "REVISION_CONFLICT",
                    "최신 변경과 차이를 확인하세요",
                    latest_revision=value["revision"],
                )
            if body.title is not None:
                value["title"] = body.title
            if "source_type" in body.model_fields_set or "source_ref" in body.model_fields_set:
                value.update(sourceType=body.source_type, sourceRef=body.source_ref)
            save_definition(repo, value, body.expected_revision, items, actor)
            return self.get_in(repo, definition_id)

    def review(self, definition_id, body, actor, control=None):
        """검토 요청: 변경 목록에 rdf_definition_apply 항목을 만든다.

        검증과 상태 전환은 그 제안 생성(ChangeDomains.preview·after_propose)이 한다.
        """
        from app.service.ontology_changes import stage_change

        return stage_change(
            self.changes,
            "rdf_definition_apply",
            {"definitionId": definition_id, "definitionRevision": body.expected_revision},
            actor,
            target_id=definition_id,
            request_id=body.request_id,
            control=control,
        )

    def revisions(self, definition_id, limit=20, offset=0):
        self._require(self.repository, definition_id)
        rows = self.repository.revisions(definition_id, limit + 1, offset)
        return {
            "items": rows[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }

    def deleted_triples(self, limit=50, offset=0):
        """삭제된 직접 사실(옛 경로). 트리플 목록의 view=deleted와 같은 질의다."""
        return self.list_triples(RdfTripleListQuery(view="deleted", limit=limit, offset=offset))

    def list_triples(self, query):
        """트리플 한 쪽. 전체 건수는 삭제된 행·출처별 행에만 함께 센다(U20, 나머지는 count)."""
        filters = query.model_dump(by_alias=True, exclude={"limit", "offset"})
        with self.triples.read_snapshot() as repo:
            version = repo.version()
            rows = repo.list_rows(filters, query.limit + 1, query.offset)
            result = {
                "items": triple_items(repo, rows[: query.limit]),
                "limit": query.limit,
                "offset": query.offset,
                "hasMore": len(rows) > query.limit,
                "graphVersion": str(version),
            }
            if query.view == "deleted" or query.source_id is not None:
                result["total"] = repo.count_rows(filters)
        return result

    def count_triples(self, query):
        filters = query.model_dump(by_alias=True)
        with self.triples.read_snapshot() as repo:
            return {"count": repo.count_rows(filters), "graphVersion": str(repo.version())}

    def triple_detail(self, triple_id):
        with self.triples.read_snapshot() as repo:
            rows = repo.rows_for_ids([triple_id])
            if not rows:
                raise DefinitionError(404, "RDF_TRIPLE_NOT_FOUND", "행을 찾을 수 없습니다")
            (item,) = triple_items(repo, rows)
        return item

    def source_detail(self, source_id):
        row = self.sources.get(source_id)
        if row is None:
            raise DefinitionError(404, "RDF_SOURCE_NOT_FOUND", "출처를 찾을 수 없습니다")
        return {
            "sourceId": row["source_id"],
            "title": row["title"],
            "sourceType": row.get("source_type") or "document",
            "sourceRef": row.get("source_ref"),
            "registerRequestId": row.get("register_request_id"),
            # 이 출처에 지금 연결된 현재 행 수. 행 목록은 GET /triples?sourceId=로 본다.
            "tripleCount": self.triples.count_rows({"view": "current", "sourceId": source_id}),
            **self._origin(row),
        }

    def _origin(self, row):
        """메타데이터 출처가 가리키는 원본 항목(화면 이동용). 원본이 지워졌으면 None."""
        if row.get("source_type") != "metadata" or self.metadata is None:
            return {}
        from app.service.ontology_rdf_table_source import metadata_sources

        found = metadata_sources(
            self.metadata.repository.list_type_bundles(),
            self.metadata.data_sources.list_connections(),
        ).get(row.get("source_ref") or "")
        return {"origin": found["origin"] if found else None}

    def triple_history(self, triple_id, limit=50, offset=0):
        rows = self.triples.history(triple_id, limit + 1, offset)
        if not rows and offset == 0 and not self.triples.rows_for_ids([triple_id]):
            raise DefinitionError(404, "RDF_TRIPLE_NOT_FOUND", "행을 찾을 수 없습니다")
        return {
            "tripleId": triple_id,
            "items": rows[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
        }
