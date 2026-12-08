"""RDF 행 반영: 정의서 항목·메타데이터 자동 행을 행 단위로 바꾸고 추론·버전 증가를 한 번 한다.

commit은 변경 목록(또는 메타데이터 트랜잭션) 소유자만 한다.
행 모델: docs/work/AGENT-383/rdf-row-model.md.
- 같은 사실은 한 행이고 출처는 사실–출처 연결로 여러 개다. 수정은 같은 TRIPLE_ID로 값만 바꾼다.
- 바뀐 직접 행마다 행 이력 1건(바뀐 뒤 상태 스냅샷). 추론 행은 이력을 남기지 않는다.
- 직접 행은 출처를 하나 이상 가진다. 마지막 출처를 떼면 soft delete한다.
"""

import hashlib
import json
from copy import deepcopy
from uuid import uuid4

from app.config.settings import get_settings
from app.service.ontology_common import DefinitionError, fingerprint, now
from app.service.ontology_rdf import SKOS, SKOS_MATCHES
from app.service.ontology_rdf_graph import check_resource, encode_json
from app.service.ontology_rdf_inference import triple_limit_message
from app.service.ontology_rdf_inference_stream import infer_graph

SOURCE_TYPES = ("metadata", "chat_session", "skill", "manual", "document")
# 정의서에 넣을 수 있는 출처 종류. metadata는 서버만 만든다.
DEFINITION_SOURCE_TYPES = ("chat_session", "skill", "manual", "document")
SOURCE_TITLES = {
    "metadata": "메타데이터 {ref}",
    "chat_session": "채팅 세션 {ref}",
    "skill": "스킬 {ref}",
    "manual": "관리 화면 {ref}",
}
RDF_OPERATIONS = {"rdf_propose", "rdf_definition_apply"}
# 어휘가 바뀌어 저장된 data 행을 재검증할 때 한 번에 검증하는 행 수.
REVALIDATE_CHUNK = 5000
# 추론 행을 임시 표에 넣는 묶음 크기.
STAGE_BATCH = 2000


def api_triple(row):
    return {
        "subject": row["subject_iri"],
        "predicate": row["predicate_iri"],
        "object": deepcopy(row["object_term"]),
    }


def key(triple, check=check_resource):
    obj = triple["object"]
    return encode_json(
        [
            triple["subject"],
            triple["predicate"],
            obj["type"],
            obj["value"],
            obj.get("datatype"),
            obj.get("language"),
        ],
        check,
    ).decode()


def digest(triple, check=check_resource):
    return hashlib.sha256(key(triple, check).encode()).digest()


def stored(triple, kind, version, inferred=False, old=None):
    from app.db.ontology_rdf_triple_repository import row_for

    row = row_for({**triple, "kind": kind}, version, inferred=inferred)
    if old:
        row["triple_id"] = old["triple_id"]
    return row


def source_id_for(source_type, source_ref):
    """출처 종류·식별자 → 출처 ID. document는 식별자가 곧 기존 SOURCE_ID다."""
    return source_ref if source_type == "document" else f"{source_type}:{source_ref}"


def skos_inputs(triples):
    """사용된 skos 매치의 표준 성질(대칭·추이·역)을 추론 입력에만 더한다(저장하지 않음)."""
    used = {t["predicate"] for t in triples} & SKOS_MATCHES
    rows = []

    def add(subject, predicate, obj):
        rows.append(
            {"subject": subject, "predicate": predicate, "object": {"type": "iri", "value": obj}}
        )

    rdf_type, owl = (
        "http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
        "http://www.w3.org/2002/07/owl#",
    )
    for name in ("exactMatch", "closeMatch", "relatedMatch"):
        if SKOS + name in used:
            add(SKOS + name, rdf_type, owl + "SymmetricProperty")
    if SKOS + "exactMatch" in used:
        add(SKOS + "exactMatch", rdf_type, owl + "TransitiveProperty")
    if used & {SKOS + "broadMatch", SKOS + "narrowMatch"}:
        add(SKOS + "broadMatch", owl + "inverseOf", SKOS + "narrowMatch")
    return rows


def dangling_kind(iri):
    """메타데이터 주소 공간의 IRI 종류: table(테이블 원천)·relation(~link)·class(타입)·row(행)."""
    from app.service.ontology_rdf_table_source import is_table_source_space

    base = get_settings().ontology_iri_base.rstrip("/") + "/"
    if is_table_source_space(iri):
        return "table"
    rest = iri[len(base) :]
    if rest.startswith("~link/"):
        return "relation"
    return "class" if "/" not in rest else "row"


def dangling_iris(triples, known):
    """저장된 사실이 가리키지만 지금 메타데이터에 없는 타입·관계·테이블 원천 주소(행 주소 제외)."""
    base = get_settings().ontology_iri_base.rstrip("/") + "/"
    found = set()
    for triple in triples:
        values = [triple["subject"], triple["predicate"]]
        if triple["object"]["type"] == "iri":
            values.append(triple["object"]["value"])
        found.update(
            v for v in values if v.startswith(base) and v not in known and dangling_kind(v) != "row"
        )
    return found


def stored_table_terms(rows):
    """저장된 metadata 행에 나오는 테이블 원천 주소. 원본 없음 노드도 포함한다(§3.4)."""
    from app.service.ontology_rdf_table_source import is_table_source_space

    terms = set()
    for row in rows:
        if row["kind"] != "metadata" or row["is_deleted"] != "N" or row["is_inferred"] != "N":
            continue
        values = [row["subject_iri"]]
        if row["object_term"]["type"] == "iri":
            values.append(row["object_term"]["value"])
        terms.update(v for v in values if is_table_source_space(v))
    return terms


class _Work:
    """한 번의 반영 동안 행·출처 연결 상태와 바뀐 행을 추적한다(쓰기는 마지막에 한 번)."""

    def __init__(self, approval, version, rows, links):
        self.approval, self.version = approval, version
        self.by_key, self.by_id = {}, {}
        for row in rows:
            approval.check()
            self.by_key[key(api_triple(row), approval.check)] = row
            self.by_id[row["triple_id"]] = row
        self.links, self.sources = {}, {}
        for link in links:
            approval.check()
            self.sources[link["source_id"]] = (
                link.get("source_type") or "document",
                link.get("source_ref"),
            )
            if link["is_deleted"] == "N":
                self.links.setdefault(link["triple_id"], set()).add(link["source_id"])
        self.changed, self.link_writes, self.new_ids = {}, {}, set()
        # 일부만 읽었으면(정의서 승인) 나머지 행은 DB에 있다(AGENT-402). 읽을 때 상태를 기억한다.
        self.partial = False
        self.original = {
            row["triple_id"]: (row["is_inferred"], row["is_deleted"], row["kind"]) for row in rows
        }

    def vocabulary_touched(self):
        """이번 반영이 어휘 행(전이나 뒤의 분류가 vocabulary)을 바꿨는지."""
        for triple_id, change in self.changed.items():
            before = self.original.get(triple_id)
            if change["row"]["kind"] == "vocabulary" or (before and before[2] == "vocabulary"):
                return True
        return False

    def direct_delta(self):
        """읽은 행 가운데 현재 직접 행이 된 수 - 현재 직접 행이 아니게 된 수."""
        delta = 0
        for triple_id, row in self.by_id.items():
            now_direct = row["is_inferred"] == "N" and row["is_deleted"] == "N"
            before = self.original.get(triple_id)
            was_direct = before is not None and before[0] == "N" and before[1] == "N"
            delta += int(now_direct) - int(was_direct)
        return delta

    def find(self, triple):
        return self.by_key.get(key(triple, self.approval.check))

    def active_direct(self, triple_id):
        row = self.by_id.get(triple_id)
        if row is None or row["is_inferred"] != "N" or row["is_deleted"] != "N":
            return None
        return row

    def metadata_sources(self, row):
        return {
            s
            for s in self.links.get(row["triple_id"], ())
            if self.sources.get(s, ("document",))[0] == "metadata"
        }

    def touch(self, row, action):
        self.changed[row["triple_id"]] = {"row": row, "action": action}

    def link(self, row, source_id, source_type, source_ref):
        self.sources.setdefault(source_id, (source_type, source_ref))
        self.links.setdefault(row["triple_id"], set()).add(source_id)
        self.link_writes[(row["triple_id"], source_id)] = "N"

    def unlink(self, row, source_id):
        self.links.get(row["triple_id"], set()).discard(source_id)
        self.link_writes[(row["triple_id"], source_id)] = "Y"

    def insert(self, triple, kind):
        row = stored(triple, kind, self.version)
        self.by_key[key(triple, self.approval.check)] = row
        self.by_id[row["triple_id"]] = row
        self.new_ids.add(row["triple_id"])
        return row

    def revive(self, row, kind):
        """삭제되었거나 추론 행인 같은 내용의 행을 직접 행으로 되살린다(같은 ID)."""
        row.update(is_deleted="N", is_inferred="N", kind=kind)

    def rewrite(self, row, triple):
        """같은 TRIPLE_ID로 값만 바꾼다(해시 재계산). 새 값의 행이 없을 때만 부른다."""
        old_key = key(api_triple(row), self.approval.check)
        fresh = stored(triple, row["kind"], self.version, old=row)
        self.by_key.pop(old_key, None)
        row.update({k: fresh[k] for k in fresh if k not in ("triple_id", "kind", "is_inferred")})
        row["is_deleted"] = "N"
        self.by_key[key(triple, self.approval.check)] = row

    def detach_or_delete(self, row, source_id):
        self.unlink(row, source_id)
        if not self.links.get(row["triple_id"]):
            row["is_deleted"] = "Y"
            return True
        return False

    def direct(self):
        return {
            k: row
            for k, row in self.by_key.items()
            if row["is_inferred"] == "N" and row["is_deleted"] == "N"
        }

    def snapshot(self, row):
        return {
            "subject": row["subject_iri"],
            "predicate": row["predicate_iri"],
            "object": deepcopy(row["object_term"]),
            "kind": row["kind"],
            "isDeleted": row["is_deleted"] == "Y",
            "sources": [
                {
                    "sourceId": source,
                    "type": self.sources.get(source, ("document", None))[0],
                    "ref": self.sources.get(source, ("document", None))[1],
                }
                for source in sorted(self.links.get(row["triple_id"], ()))
            ],
        }


class RdfApproval:
    def __init__(self, domains):
        self.domains = domains
        self.repo, self.sources = domains.rdf_repo, domains.source_repo

    def check(self):
        control = getattr(self.domains, "control", None)
        if control is not None:
            control.check()
        check_resource(control.deadline if control is not None else None)

    def _type_classes(self):
        """등록된 타입의 클래스 주소 집합(메타데이터에서 읽음). 도메인이 지원하지 않으면 빈 집합."""
        reader = getattr(self.domains, "type_classes", None)
        return set(reader()) if reader is not None else set()

    def _live_metadata_refs(self):
        """지금 메타데이터 항목의 출처 식별자 집합(원본 없음 판단). 요청 안에서 한 번만 읽는다."""
        if getattr(self, "_live_refs", None) is None:
            from app.service.ontology_rdf_table_source import metadata_refs

            repo = getattr(self.domains, "metadata_repo", None)
            metadata = getattr(self.domains, "metadata", None)
            self._live_refs = (
                metadata_refs(repo.list_type_bundles(), metadata.data_sources.list_connections())
                if repo is not None and metadata is not None
                else set()
            )
        return self._live_refs

    def _table_relations(self):
        """등록된 테이블 관계 정보({주소: 정보}). 도메인이 지원하지 않으면 빈 사전."""
        reader = getattr(self.domains, "table_relations", None)
        return dict(reader()) if reader is not None else {}

    def _load(self, triples=()):
        """현재 직접·추론 행 전부와, 주어진 내용과 같은 과거 행(삭제·추론 포함)을 읽는다."""
        version = self.repo.version()
        self.check()
        rows = {r["triple_id"]: r for r in self.repo.all_rows()}
        needed = [digest(t, self.check) for t in triples]
        rows.update({r["triple_id"]: r for r in self.repo.rows_for_hashes(needed)})
        return _Work(self, version, list(rows.values()), self.repo.source_links())

    def _load_for(self, triples, triple_ids):
        """정의서가 다루는 행만 읽는다: 같은 내용의 행(해시)과 대상 행 ID, 그 행들의 출처 연결.

        그래프 전체를 읽지 않는다(AGENT-402). 나머지 행은 검증·추론이 DB에서 직접 읽는다.
        """
        version = self.repo.version()
        self.check()
        rows = {r["triple_id"]: r for r in self.repo.rows_for_ids(sorted(set(triple_ids)))}
        needed = [digest(t, self.check) for t in triples]
        rows.update({r["triple_id"]: r for r in self.repo.rows_for_hashes(needed)})
        work = _Work(self, version, list(rows.values()), self.repo.links_for(list(rows)))
        work.partial = True
        return work

    def _direct_rows(self, work, kinds):
        """반영 중 상태의 현재 직접 행(분류 kinds). 읽은 행은 메모리 상태, 나머지는 DB."""
        if not work.partial:
            yield from (r for r in work.direct().values() if r["kind"] in kinds)
            return
        for row in self.repo.iter_direct(kinds):
            if row["triple_id"] not in work.by_id:
                yield row
        for row in work.by_id.values():
            if row["kind"] in kinds and row["is_inferred"] == "N" and row["is_deleted"] == "N":
                yield row

    def _table_terms(self, work, iris):
        """iris 가운데 저장된 metadata 행에 나오는 테이블 원천 주소(반영 중 상태 기준)."""
        from app.service.ontology_rdf_table_source import is_table_source_space

        candidates = {iri for iri in iris if is_table_source_space(iri)}
        if not work.partial:
            return stored_table_terms(work.direct().values()) & candidates
        if not candidates:
            return set()
        found = self.repo.metadata_term_iris(sorted(candidates), list(work.by_id))
        return found | (stored_table_terms(work.by_id.values()) & candidates)

    # --- 정의서 ---------------------------------------------------------------

    def _definition_source(self, definition, author):
        """정의서 출처(종류·식별자). 없으면 작성자 기준 manual:{사용자 ID}."""
        source_type, source_ref = definition.get("sourceType"), definition.get("sourceRef")
        if not source_type or source_type == "manual":
            # manual 출처는 다른 사용자로 지정할 수 없다(작성자로 고정, 리뷰 N3).
            source_type, source_ref = "manual", author
        if source_type not in DEFINITION_SOURCE_TYPES or not source_ref:
            raise DefinitionError(
                422,
                "RDF_SOURCE_TYPE_INVALID",
                "정의서 출처는 chat_session·skill·manual·document입니다",
            )
        source_id = source_id_for(source_type, source_ref)
        if len(source_id.encode()) > 512:  # PJT_ONTOLOGY_RDF_SOURCE.SOURCE_ID VARCHAR2(512 BYTE)
            raise DefinitionError(422, "RDF_SOURCE_TOO_LONG", "출처 식별자가 512바이트를 넘습니다")
        if source_type == "document":
            found = self.sources.get(source_id)
            if found is None:
                raise DefinitionError(422, "RDF_SOURCE_NOT_FOUND", "출처를 먼저 등록해 주세요")
            if (found.get("source_type") or "document") != "document":
                raise DefinitionError(
                    409, "RDF_SOURCE_TYPE_CONFLICT", "출처 ID의 종류가 정의서 출처와 다릅니다"
                )
        return source_id, source_type, source_ref

    def _apply_items(self, work, items, source):
        """항목을 순서대로 반영한다. 반환: 새로 쓰거나 바꾼 트리플 [(트리플, 종류)]."""
        source_id, source_type, source_ref = source
        written, targets = [], set()
        for item in items:
            self.check()
            action = item["action"]
            if action in {"update", "remove", "remove_all"}:
                if item["tripleId"] in targets:
                    raise DefinitionError(
                        422, "RDF_DEFINITION_DUPLICATE_TARGET", "같은 행을 두 번 바꿀 수 없습니다"
                    )
                targets.add(item["tripleId"])
                row = work.active_direct(item["tripleId"])
                if row is None:
                    raise DefinitionError(
                        409, "RDF_TRIPLE_NOT_FOUND", "대상 행이 없거나 이미 삭제되었습니다"
                    )
                if item.get("baseHash") and bytes(row["triple_hash"]).hex() != item["baseHash"]:
                    raise DefinitionError(
                        409,
                        "RDF_TRIPLE_CHANGED",
                        "작성 뒤 대상 행이 바뀌었습니다. 다시 확인해 주세요",
                    )
                linked = source_id in work.links.get(row["triple_id"], ())
                automatic = work.metadata_sources(row)
                # 원본 없음(출처 메타데이터가 모두 지워짐)인 자동 행은 remove_all로 지울 수 있다.
                orphan = action == "remove_all" and all(
                    work.sources.get(s, ("metadata", None))[1] not in self._live_metadata_refs()
                    for s in automatic
                )
                if automatic and not orphan and (action != "remove" or not linked):
                    raise DefinitionError(
                        422,
                        "RDF_METADATA_ROW_READONLY",
                        "메타데이터 자동 행은 정의서로 수정·삭제할 수 없습니다. "
                        "메타데이터를 바꾸세요",
                    )
                if (
                    action in {"remove", "remove_all"}
                    and row["kind"] != "metadata"
                    and row["kind"] != item["kind"]
                ):
                    raise DefinitionError(409, "RDF_KIND_CONFLICT", "같은 사실의 분류가 다릅니다")
            triple = (
                {k: deepcopy(item[k]) for k in ("subject", "predicate", "object")}
                if action not in {"remove", "remove_all"}
                else None
            )
            if action == "add":
                old = work.find(triple)
                if old is not None and old["is_inferred"] == "N" and old["is_deleted"] == "N":
                    if old["kind"] != item["kind"]:
                        raise DefinitionError(
                            409, "RDF_KIND_CONFLICT", "같은 사실의 분류가 다릅니다"
                        )
                    if source_id in work.links.get(old["triple_id"], ()):
                        raise DefinitionError(
                            409, "RDF_SOURCE_LINK_CONFLICT", "출처 연결의 현재 상태가 다릅니다"
                        )
                    work.link(old, source_id, source_type, source_ref)
                    work.touch(old, "source_add")
                    continue
                if old is not None:
                    restored = old["is_inferred"] == "N"
                    work.revive(old, item["kind"])
                    row, label = old, "restore" if restored else "add"
                else:
                    row, label = work.insert(triple, item["kind"]), "add"
                work.link(row, source_id, source_type, source_ref)
                work.touch(row, label)
                written.append((triple, item["kind"]))
            elif action == "update":
                same = key(api_triple(row), self.check) == key(triple, self.check)
                if same and row["kind"] == item["kind"]:
                    raise DefinitionError(422, "RDF_NO_CHANGE", "바꿀 값이 없습니다")
                other = work.find(triple)
                if other is not None and other is not row:
                    if other["is_inferred"] == "N" and other["is_deleted"] == "N":
                        raise DefinitionError(
                            409, "RDF_TRIPLE_DUPLICATE", "바꾼 값과 같은 내용의 다른 행이 있습니다"
                        )
                    # 같은 내용의 삭제·추론 행이 있으면(해시 유일) 그 행을 직접 행으로 되살리고
                    # 대상 행은 출처를 옮긴 뒤 지운다.
                    work.revive(other, item["kind"])
                    for moved in sorted(work.links.get(row["triple_id"], ())):
                        work.link(other, moved, *work.sources.get(moved, ("document", None)))
                        work.unlink(row, moved)
                    work.link(other, source_id, source_type, source_ref)
                    row["is_deleted"] = "Y"
                    work.touch(row, "remove")
                    work.touch(other, "update")
                else:
                    if other is None:
                        work.rewrite(row, triple)
                    row["kind"] = item["kind"]
                    work.link(row, source_id, source_type, source_ref)
                    work.touch(row, "update")
                written.append((triple, item["kind"]))
            elif action == "remove_all":
                for attached in sorted(work.links.get(row["triple_id"], ())):
                    work.detach_or_delete(row, attached)
                work.touch(row, "remove")
            else:
                if not linked:
                    raise DefinitionError(
                        409, "RDF_SOURCE_LINK_CONFLICT", "출처 연결의 현재 상태가 다릅니다"
                    )
                deleted = work.detach_or_delete(row, source_id)
                work.touch(row, "remove" if deleted else "source_remove")
        if not work.changed:
            raise DefinitionError(422, "RDF_NO_CHANGE", "변경할 트리플이 없습니다")
        return written

    def _validate(self, work, written):
        """§3.4 검증: 새 값은 1차 규칙 전체, 저장된 행은 metadata 행을 빼고 재검증.

        AGENT-402: 그래프 전체를 올리지 않는다. 어휘 행은 매번 재검증하고, 저장된 data 행은 이번
        반영이 어휘 행을 바꿨을 때만 묶음으로 흘려 재검증한다(data 행 검증은 행마다 독립이다).
        테이블 원천 주소는 검증하는 행에 나오는 주소만 확인한다.
        """
        from app.service.ontology_rdf import validate_triples

        def iris_of(triples):
            found = set()
            for t in triples:
                found.update((t["subject"], t["predicate"]))
                if t["object"]["type"] == "iri":
                    found.add(t["object"]["value"])
            return found

        vocabulary = [api_triple(row) for row in self._direct_rows(work, {"vocabulary"})]
        classes, relations = self._type_classes(), set(self._table_relations())
        new_triples = [triple for triple, _kind in written]
        table_terms = self._table_terms(work, iris_of(new_triples) | iris_of(vocabulary))
        for kind in ("vocabulary", "data"):
            new = [triple for triple, item_kind in written if item_kind == kind]
            if new:
                validate_triples(new, kind, vocabulary, classes, relations, table_terms)

        def revalidate(rows, kind):
            # 저장된 행이 지금은 없는 메타데이터 항(끊어진 참조)을 가리켜도 승인을 막지 않는다.
            terms = table_terms if kind == "vocabulary" else self._table_terms(work, iris_of(rows))
            dangling = dangling_iris(rows, classes | relations | terms)
            validate_triples(
                rows,
                kind,
                vocabulary,
                classes | {i for i in dangling if dangling_kind(i) == "class"},
                relations | {i for i in dangling if dangling_kind(i) == "relation"},
                terms | {i for i in dangling if dangling_kind(i) == "table"},
                reject_declaration=False,  # 이미 저장된 정의는 새 타입 이름과 겹쳐도 막지 않는다
            )

        revalidate(vocabulary, "vocabulary")
        if work.vocabulary_touched():
            chunk = []
            for row in self._direct_rows(work, {"data"}):
                chunk.append(api_triple(row))
                if len(chunk) >= REVALIDATE_CHUNK:
                    revalidate(chunk, "data")
                    chunk = []
            if chunk:
                revalidate(chunk, "data")
        iris = {t[n] for t, _kind in written for n in ("subject", "predicate")}
        iris.update(t["object"]["value"] for t, _kind in written if t["object"]["type"] == "iri")
        self.domains.validate_rdf_iris({"iris": iris}, table_terms=table_terms)
        direct = (
            self.repo.count_direct() + work.direct_delta() if work.partial else len(work.direct())
        )
        if direct > get_settings().rdf_max_graph_triples:
            raise DefinitionError(422, "RDF_GRAPH_TRIPLE_LIMIT", triple_limit_message("직접 사실"))

    def plan_definition(self, definition, items, source=None):
        """정의서 항목을 현재 그래프에 적용해 검증만 한다(저장 없음). 반환: (작업 상태, 출처).

        source: 이미 확인한 (출처 ID, 종류, 식별자). 없으면 정의서에서 정한다.
        """
        triples = [
            {k: item[k] for k in ("subject", "predicate", "object")}
            for item in items
            if item["action"] not in {"remove", "remove_all"}
        ]
        targets = [item["tripleId"] for item in items if item["action"] != "add"]
        work = self._load_for(triples, targets)
        source = source or self._definition_source(definition, definition["createUserId"])
        written = self._apply_items(work, items, source)
        self._validate(work, written)
        return work, source

    def apply_definition(self, definition, items, actor, change_id):
        """승인: 항목 전체를 반영하고 추론·버전 증가를 한 번 한다. 실패하면 호출자가 rollback."""
        control = self.domains.control
        self.repo.control = self.sources.control = control
        control.check()
        work, (source_id, source_type, source_ref) = self.plan_definition(definition, items)
        # 추가 항목에 반영된 행 ID를 채운다(승인 뒤 정의서에서 그 행의 이력으로 갈 수 있게).
        for item in items:
            if item["action"] == "add":
                row = work.find({k: item[k] for k in ("subject", "predicate", "object")})
                item["tripleId"] = row["triple_id"] if row is not None else None
        if source_type != "document":
            title = SOURCE_TITLES[source_type].format(ref=source_ref)
            self._ensure_sources([(source_id, source_type, source_ref, title)])
        return self._finish(
            work, actor, definition_id=definition["definitionId"], change_id=change_id
        )

    def _ensure_sources(self, values):
        found = self.sources.ensure_sources(
            [
                {"source_id": sid, "source_type": stype, "source_ref": ref, "title": title}
                for sid, stype, ref, title in values
            ]
        )
        for sid, stype, _ref, _title in values:
            row = found.get(sid)
            if row is None or (row.get("source_type") or "document") != stype:
                raise DefinitionError(
                    409, "RDF_SOURCE_TYPE_CONFLICT", f"출처 {sid}의 종류가 {stype}가 아닙니다"
                )

    # --- 하위 호환: rdf_propose ------------------------------------------------

    def propose_items(self, arguments):
        """rdf_propose 입력(add/remove 내용)을 정의서 항목으로 바꾼다(remove는 현재 행 ID로)."""
        found = {
            row["triple_hash"]: row
            for row in self.repo.rows_for_hashes(
                [digest(t, self.check) for t in arguments["remove"]]
            )
        }
        items = []
        for triple in arguments["add"]:
            items.append({"action": "add", "kind": arguments["kind"], **deepcopy(triple)})
        for triple in arguments["remove"]:
            row = found.get(digest(triple, self.check))
            if row is None or row["is_inferred"] != "N" or row["is_deleted"] != "N":
                raise DefinitionError(
                    409, "RDF_SOURCE_LINK_CONFLICT", "출처 연결의 현재 상태가 다릅니다"
                )
            items.append(
                {
                    "action": "remove",
                    "kind": row["kind"] if row["kind"] != "metadata" else arguments["kind"],
                    "tripleId": row["triple_id"],
                    "baseHash": bytes(row["triple_hash"]).hex(),
                }
            )
        for seq, item in enumerate(items, start=1):
            item.update(itemId=str(uuid4()), seqNo=seq)
        return items

    @staticmethod
    def propose_source(source):
        """rdf_propose의 sourceId 출처를 정의서 출처(ID, 종류, 식별자)로 본다."""
        source_type = source.get("source_type") or "document"
        if source_type not in DEFINITION_SOURCE_TYPES:
            raise DefinitionError(
                422, "RDF_SOURCE_TYPE_INVALID", "metadata 출처로는 사실을 제안할 수 없습니다"
            )
        ref = source["source_id"] if source_type == "document" else source.get("source_ref")
        return source["source_id"], source_type, ref

    def prepare(self, arguments):
        """rdf_propose 제안 미리보기. 같은 반영 경로로 검증만 한다(저장 없음)."""
        from app.service.ontology_rdf import OntologyRdfService

        version = self.repo.version()
        if str(version) != arguments["expectedGraphVersion"]:
            raise DefinitionError(409, "RDF_GRAPH_STALE", "기준 그래프 버전이 다릅니다")
        source = self.sources.get(arguments["sourceId"])
        if source is None:
            raise DefinitionError(422, "RDF_SOURCE_NOT_FOUND", "출처를 먼저 등록해 주세요")
        if not arguments["add"] and not arguments["remove"]:
            raise DefinitionError(422, "RDF_NO_CHANGE", "변경할 트리플이 없습니다")
        self.plan_definition(None, self.propose_items(arguments), self.propose_source(source))
        return {
            **deepcopy(arguments),
            "title": source["title"],
            "currentGraphVersion": str(version),
            "newSource": not self.repo.has_source_history(source["source_id"]),
            "similarSources": OntologyRdfService(self.sources).similar_sources(
                source["title"], exclude_source_id=source["source_id"]
            ),
            "changesInferenceRules": arguments["kind"] == "vocabulary",
        }

    # --- 메타데이터 자동 행 ---------------------------------------------------------

    def sync_metadata(self, before_bundles, after_bundles, connections, actor, change_id=None):
        """메타데이터 변경 트랜잭션 안에서 자동 행을 맞춘다(§3.2). 바뀐 것이 없으면 None.

        - 원하는 자동 행(현재 메타데이터)과 저장된 metadata 출처 행을 비교해 추가·같은 ID 수정·출처
          연결 변경을 반영한다. 이전 메타데이터로 만든 자리(slot)가 같으면 이름이 바뀌어도
          같은 행이다.
        - 메타데이터에서 삭제된 항목의 행은 지우지 않는다(원본 없음). 숨김 등으로 지금 항목이 더는
          만들지 않는 행은 그 항목의 출처 연결을 떼고, 남은 출처가 없으면 soft delete한다.
        - 주소가 바뀐 노드를 쓰던 사용자 사실은 새 주소로 바꾸고 rename_reference 이력을 남긴다.
        """
        from app.service.ontology_rdf_table_source import build, metadata_refs

        control = self.domains.control
        self.repo.control = self.sources.control = control
        desired = build(after_bundles, connections)
        previous = build(before_bundles, connections) if before_bundles is not None else None
        live = metadata_refs(after_bundles, connections)
        wanted = {}
        for entry in desired.rows.values():
            self.check()
            wanted[key(entry["triple"], self.check)] = entry
        renames = self._renames(previous, desired)
        work = self._load([entry["triple"] for entry in wanted.values()])
        slot_rows = {}
        if previous is not None:
            for entry in previous.rows.values():
                old = work.by_key.get(key(entry["triple"], self.check))
                if old is not None:
                    for slot in entry["slots"]:
                        slot_rows[slot] = old
        sources = {}
        claimed = set()
        for k, entry in sorted(wanted.items()):
            self.check()
            row = work.by_key.get(k)
            modified = False
            if row is None:
                # 같은 자리의 이전 행을 새 값으로 고친다(이름 변경). 그 행이 지금도 원하는 값이면
                # 그대로 두고 새 행을 만든다.
                for slot in sorted(entry["slots"]):
                    old = slot_rows.get(slot)
                    if (
                        old is not None
                        and old["triple_id"] not in claimed
                        and old["kind"] == "metadata"
                        and old["is_inferred"] == "N"
                        and key(api_triple(old), self.check) not in wanted
                    ):
                        work.rewrite(old, entry["triple"])
                        row, modified = old, True
                        break
            if row is None:
                row = work.insert(entry["triple"], "metadata")
            elif row["is_inferred"] == "Y" or row["is_deleted"] == "Y":
                work.revive(row, "metadata")
                modified = True
            # 같은 내용의 사용자 사실이 있으면 그 행에 메타데이터 출처만 더한다(같은 사실은 한 행).
            claimed.add(row["triple_id"])
            current = work.metadata_sources(row)
            want = {"metadata:" + ref for ref in entry["refs"]}
            for ref in entry["refs"]:
                sources["metadata:" + ref] = ref
            for sid in sorted(want - current):
                work.link(row, sid, "metadata", sid.removeprefix("metadata:"))
            for sid in sorted(current - want):
                work.unlink(row, sid)
            if modified or row["triple_id"] in work.new_ids or want != current:
                work.touch(row, "metadata_sync")
        for row in list(work.direct().values()):
            self.check()
            if row["triple_id"] in claimed:
                continue
            alive = [
                s for s in sorted(work.metadata_sources(row)) if s.removeprefix("metadata:") in live
            ]
            if not alive:
                continue  # 원본 없음: 만든 항목이 모두 메타데이터에서 삭제됐다
            for sid in alive:
                work.unlink(row, sid)
            if not work.links.get(row["triple_id"]):
                row["is_deleted"] = "Y"
            work.touch(row, "metadata_sync")
        self._rename_references(work, renames)
        if not work.changed:
            return None
        linked = {sid for (_tid, sid), deleted in work.link_writes.items() if deleted == "N"}
        self._ensure_sources(
            [
                (sid, "metadata", ref, SOURCE_TITLES["metadata"].format(ref=ref))
                for sid, ref in sorted(sources.items())
                if sid in linked
            ]
        )
        deleted = {tid for tid, c in work.changed.items() if c["row"]["is_deleted"] == "Y"}
        row_changes = {
            "added": len(work.new_ids - deleted),
            "updated": len(set(work.changed) - work.new_ids - deleted),
            "deleted": len(deleted),
            "detached": sum(1 for value in work.link_writes.values() if value == "Y"),
        }
        sync_id = str(uuid4())
        result = self._finish(work, actor, change_id=change_id or sync_id)
        result["rowChanges"] = row_changes
        self._record_sync(sync_id, result, actor, change_id)
        return result

    @staticmethod
    def _renames(previous, desired):
        """이전·현재 메타데이터에서 같은 항목·역할의 노드 주소가 바뀐 것 {옛 주소: 새 주소}."""
        if previous is None:
            return {}
        current = set(desired.nodes.values())
        found = {}
        for slot, old in previous.nodes.items():
            new = desired.nodes.get(slot)
            if new is None or new == old or old in current:
                continue
            found.setdefault(old, set()).add(new)
        # 한 옛 주소가 여러 새 주소로 갈라지면 어느 쪽인지 알 수 없어 바꾸지 않는다.
        return {old: next(iter(new)) for old, new in found.items() if len(new) == 1}

    def _rename_references(self, work, renames):
        """옛 주소를 쓰던 사용자 사실(주어·술어·목적어)을 새 주소로 바꾼다(출처는 그대로)."""
        if not renames:
            return
        base = get_settings().ontology_iri_base.rstrip("/") + "/"
        prefixes = {
            old + "/": new + "/"
            for old, new in renames.items()
            if "/" not in old[len(base) :]  # 타입 클래스 주소는 그 타입의 행 주소 앞부분이다
        }

        def moved(iri):
            if iri in renames:
                return renames[iri]
            for old, new in prefixes.items():
                if iri.startswith(old):
                    return new + iri[len(old) :]
            return iri

        targets = []
        for row in list(work.direct().values()):
            self.check()
            if row["kind"] == "metadata":
                continue
            triple = api_triple(row)
            fresh = {
                "subject": moved(triple["subject"]),
                "predicate": moved(triple["predicate"]),
                "object": triple["object"],
            }
            if triple["object"]["type"] == "iri":
                fresh["object"] = {**triple["object"], "value": moved(triple["object"]["value"])}
            if fresh != triple:
                targets.append((row, fresh))
        # 새 주소의 같은 사실이 삭제·추론 행으로 남아 있을 수 있다(해시 유일). 미리 읽어 둔다.
        for found in self.repo.rows_for_hashes(
            [digest(fresh, self.check) for _row, fresh in targets]
        ):
            if found["triple_id"] not in work.by_id:
                work.by_key.setdefault(key(api_triple(found), self.check), found)
                work.by_id[found["triple_id"]] = found
        for row, fresh in targets:
            self.check()
            other = work.find(fresh)
            if other is None:
                work.rewrite(row, fresh)
                work.touch(row, "rename_reference")
                continue
            # 새 주소의 같은 사실이 이미 있으면 그 행으로 출처를 옮기고 옛 행은 지운다.
            if other["is_inferred"] == "Y" or other["is_deleted"] == "Y":
                work.revive(other, row["kind"])
            for sid in sorted(work.links.get(row["triple_id"], ())):
                work.link(other, sid, *work.sources.get(sid, ("document", None)))
                work.unlink(row, sid)
            row["is_deleted"] = "Y"
            work.touch(row, "rename_reference")
            work.touch(other, "rename_reference")

    def _record_sync(self, sync_id, result, actor, change_id):
        """메타데이터 자동 반영의 추론 통계를 변경 목록에 남긴다(스냅샷 적재가 이 행을 읽는다)."""
        command = {
            "operation": "rdf_metadata_sync",
            "targetId": None,
            "arguments": {"metadataChangeId": change_id},
        }
        value = {
            **command,
            "changeId": sync_id,
            "requestId": sync_id,
            "requestDigest": fingerprint(command),
            "before": None,
            "preview": None,
            "digest": fingerprint({"command": command, "result": result}),
            "status": "applied",
            "createUserId": actor,
            "updateUserId": actor,
            "createdAt": now(),
            "reviewedAt": now(),
            "result": result,
            "graphVersion": result["graphVersion"],
        }
        self.domains.change_repo.save(value, create=True)

    # --- 공통 반영 ---------------------------------------------------------------

    def _finish(self, work, actor, *, definition_id=None, change_id=None):
        """바뀐 직접 행을 쓰고 전체 추론·추론 교체·버전 증가·행 이력을 한 번에 한다.

        AGENT-402: 바뀐 직접 행을 먼저 쓰고(같은 트랜잭션), 현재 직접 행을 DB에서 흘려 읽어 Nemo
        입력 파일로 보낸다. 도출 결과는 임시 표에 넣고 저장된 추론 행과 비교해 바뀐 행만 쓴다.
        추론 입력과 규칙은 전과 같다(직접 사실 + 행 소속 + 사용된 타입·관계·skos 선언).
        """
        control = self.domains.control
        version = work.version + 1
        inserts, updates = [], []
        for triple_id, change in work.changed.items():
            control.check()
            row = change["row"]
            row["graph_version"] = version
            (inserts if triple_id in work.new_ids else updates).append(row)
        # 값이 바뀌는 행을 먼저 써서 옛 해시를 비운 뒤 새 행을 넣는다(해시 유일 제약).
        self.repo.save_triples(updates)
        control.check()
        self.repo.save_triples(inserts, create=True)
        control.check()
        self.repo.set_source_links(
            [
                {"triple_id": tid, "source_id": sid, "is_deleted": deleted}
                for (tid, sid), deleted in sorted(work.link_writes.items())
            ]
        )
        control.check()
        self.repo.clear_staged()
        inputs = _InferenceInputs(self._type_classes(), self._table_relations(), self.check)
        counter = {"direct": 0}

        def facts():
            for row in self.repo.iter_direct():
                triple = api_triple(row)
                members = inputs.add(triple, row["kind"])
                counter["direct"] += 1
                yield triple
                yield from members
            yield from inputs.declarations()

        source = facts()
        limit = get_settings().rdf_max_graph_triples
        try:
            payload = infer_graph(
                source, deadline=control.deadline, control=control, check=self.check
            )
        except BaseException:
            inputs.close()
            raise
        derived = payload["inferred"]
        try:
            for _ in source:  # 입력을 모두 읽지 않는 추론기(시험용)에도 직접 행 수·소속을 같게 센다
                pass
            control.check()
            batch = []

            def stage(triple, kind):
                batch.append(stored(triple, kind, version, True))
                if len(batch) >= STAGE_BATCH:
                    self.repo.stage_inferred(batch)
                    batch.clear()

            staged = 0
            for item in derived:
                triple = {
                    "subject": _iri_text(item["subject"]),
                    "predicate": _iri_text(item["predicate"]),
                    "object": item["object"],
                }
                stage(triple, _inferred_kind(triple))
                staged += 1
                # 도출은 입력(직접 행)과 겹치지 않으므로 지금까지 수만으로도 한도를 넘으면 멈춘다
                # (임시 표가 한도 없이 커지지 않게).
                if counter["direct"] + staged > limit:
                    raise DefinitionError(
                        422,
                        "RDF_GRAPH_TRIPLE_LIMIT",
                        triple_limit_message(
                            f"직접 {counter['direct']:,}개 + 추론 {staged:,}개 이상의 전체 저장 행"
                        ),
                    )
            # 소속은 입력이라 도출 결과에 없으므로 추론 행으로 따로 저장한다. 같은 내용의 도출이
            # 먼저 들어가 있으면 그것을 남기고, 현재 직접 행과 같으면 반영 단계가 건드리지 않는다.
            for triple in inputs.membership():
                stage(triple, "data")
            self.repo.stage_inferred(batch)
        finally:
            inputs.close()
            close = getattr(derived, "close", None)
            if close is not None:
                close()
        direct = counter["direct"]
        omitted = payload.get("omittedGeneralizedCount", 0)
        trivial = payload.get("omittedTrivialCount", 0)
        control.check()
        inferred = self.repo.count_staged_inferred()
        if direct + inferred > limit:
            raise DefinitionError(
                422,
                "RDF_GRAPH_TRIPLE_LIMIT",
                triple_limit_message(f"직접 {direct:,}개 + 추론 {inferred:,}개의 전체 저장 행"),
            )
        self.repo.apply_inferred(version)
        control.check()
        self.repo.append_history(
            [
                {
                    "hist_id": str(uuid4()),
                    "triple_id": triple_id,
                    "graph_version": version,
                    "action": change["action"],
                    "snapshot": work.snapshot(change["row"]),
                    "definition_id": definition_id,
                    "change_id": change_id,
                    "create_user_id": actor,
                }
                for triple_id, change in sorted(work.changed.items())
            ]
        )
        control.check()
        return {
            "graphVersion": str(version),
            "assertedCount": direct,
            "inferredCount": inferred,
            "engine": payload["engine"],
            "profile": payload["profile"],
            "omittedGeneralizedCount": omitted,
            "omittedTrivialCount": trivial,
        }


def _iri_text(term):
    return term["value"] if isinstance(term, dict) else term


def _schema_predicates():
    from rdflib import OWL, RDFS

    return {
        str(RDFS.subClassOf),
        str(RDFS.subPropertyOf),
        str(RDFS.domain),
        str(RDFS.range),
        str(OWL.inverseOf),
        str(OWL.sameAs),
        str(OWL.equivalentClass),
        str(OWL.equivalentProperty),
        *SKOS_MATCHES,
    }


def _inferred_kind(triple):
    """추론 행의 분류: 스키마 관계·스키마 유형 소속이면 vocabulary, 나머지는 data."""
    from rdflib import OWL, RDF, RDFS

    if triple["predicate"] in _schema_predicates() or (
        triple["predicate"] == str(RDF.type)
        and triple["object"]["value"].startswith((str(RDF), str(RDFS), str(OWL)))
    ):
        return "vocabulary"
    return "data"


class _InferenceInputs:
    """직접 행을 하나씩 받아 추론 입력에만 더할 소속·선언을 모은다.

    `type_inputs`(data 행의 소속, 모든 행의 사용 타입 선언), `relation_inputs`, `skos_inputs`,
    `class_declarations`를 전체 목록에 한 번 부르던 것과 같은 결과를 행 단위로 만든다.
    """

    def __init__(self, classes, relations, check):
        from app.config.settings import get_settings as settings

        self.classes, self.relations, self.check = classes, relations, check
        self.base = settings().ontology_iri_base.rstrip("/") + "/"
        self.used_classes, self.used_relations, self.used_predicates = set(), set(), set()
        # 소속은 메모리에 모으지 않고 옆 파일에 쓴다(행 주소 수만큼 커지므로, AGENT-402 리뷰 I-2).
        # 같은 행 주소가 여러 번 나와도 Nemo 입력은 집합이고 임시 표는 해시로 한 번만 남긴다.
        import tempfile

        from app.db.sqlite.migrate import scratch_dir

        self._file = tempfile.NamedTemporaryFile(
            "w+", encoding="utf-8", prefix="membership-", suffix=".jsonl", dir=scratch_dir()
        )

    def add(self, triple, kind):
        """행 하나를 보고, 그 행 때문에 생기는 소속 사실 목록을 돌려준다(옆 파일에도 쓴다)."""
        from urllib.parse import unquote

        from app.service.ontology_service import type_class_iri

        self.check()
        from app.service.ontology_rdf_types import RDF_TYPE

        found = []
        terms = [triple["subject"]]
        if triple["object"]["type"] == "iri":
            terms.append(triple["object"]["value"])
        for term in terms:
            if not term.startswith(self.base):
                continue
            parts = term[len(self.base) :].split("/")
            cls = type_class_iri(unquote(parts[0]))
            if cls not in self.classes:
                continue
            self.used_classes.add(cls)
            if kind == "data" and len(parts) > 1:
                found.append(
                    {
                        "subject": term,
                        "predicate": RDF_TYPE,
                        "object": {"type": "iri", "value": cls},
                    }
                )
        for term in (*terms, triple["predicate"]):
            if term in self.relations:
                self.used_relations.add(term)
        if triple["predicate"] in SKOS_MATCHES:
            self.used_predicates.add(triple["predicate"])
        for item in found:
            self._file.write(json.dumps(item, ensure_ascii=False) + "\n")
        return found

    def membership(self):
        """지금까지 쓴 소속 사실을 파일에서 하나씩 읽는다(중복 포함)."""
        self._file.flush()
        self._file.seek(0)
        for line in self._file:
            self.check()
            yield json.loads(line)

    def close(self):
        self._file.close()

    def declarations(self):
        from app.service.ontology_rdf_relations import relation_inputs
        from app.service.ontology_rdf_types import class_declarations

        declarations = class_declarations(self.used_classes)
        relation_triples, relation_classes = relation_inputs(
            [
                {"subject": iri, "predicate": iri, "object": {"type": "literal", "value": ""}}
                for iri in sorted(self.used_relations)
            ],
            self.relations,
            self.check,
        )
        declared = {t["subject"] for t in declarations}
        return [
            *declarations,
            *relation_triples,
            *class_declarations(relation_classes - declared),
            *skos_inputs([{"predicate": p} for p in sorted(self.used_predicates)]),
        ]
