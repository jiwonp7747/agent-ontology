"""정의서(RDF 변경 묶음)·항목·정의서 이력 저장소. 트랜잭션 연결이 있으면 commit은 소유자가 한다."""

import json
from contextlib import contextmanager
from datetime import UTC

import oracledb

from app.db.database import get_connection_pool
from app.db.ontology_rdf_triple_repository import discard, unusable
from app.db.oracle_errors import translate_errors
from app.db.rows import all_mappings, one_mapping

DEFINITION_COLUMNS = (
    "DEFINITION_ID,TITLE,STATUS,SOURCE_TYPE,SOURCE_REF,REVISION,BASE_GRAPH_VERSION,"
    "APPLIED_GRAPH_VERSION,CHANGE_ID,CREATE_USER_ID,"
    "SYS_EXTRACT_UTC(CREATE_DATETIME) CREATE_DATETIME,"
    "UPDATE_USER_ID,SYS_EXTRACT_UTC(UPDATE_DATETIME) UPDATE_DATETIME"
)


def _utc(value):
    if value is None:
        return None
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).isoformat()


def _number(value):
    return None if value is None else str(value)


def _definition(row):
    return {
        "definitionId": row["definition_id"],
        "title": row["title"],
        "status": row["status"],
        "sourceType": row["source_type"],
        "sourceRef": row["source_ref"],
        "revision": int(row["revision"]),
        "baseGraphVersion": _number(row["base_graph_version"]),
        "appliedGraphVersion": _number(row["applied_graph_version"]),
        "changeId": row["change_id"],
        "createUserId": row["create_user_id"],
        "createdAt": _utc(row["create_datetime"]),
        "updateUserId": row["update_user_id"],
        "updatedAt": _utc(row["update_datetime"]),
    }


def _item(row):
    item = {
        "itemId": row["item_id"],
        "seqNo": int(row["seq_no"]),
        "action": row["action"],
        "kind": row["kind"],
        "tripleId": row["triple_id"],
        "baseHash": bytes(row["base_hash"]).hex() if row["base_hash"] is not None else None,
    }
    if row["subject_iri"] is not None:
        item.update(
            subject=row["subject_iri"],
            predicate=row["predicate_iri"],
            object=json.loads(row["object_term"]),
        )
    return item


@translate_errors
class OracleRdfDefinitionRepository:
    def __init__(self, pool=None, connection=None):
        self.pool, self.connection = pool, connection

    @contextmanager
    def transaction(self):
        if self.connection is not None:
            yield self
            return
        pool = self.pool or get_connection_pool()
        with pool.acquire() as connection:
            try:
                yield OracleRdfDefinitionRepository(connection=connection)
                connection.commit()
            except BaseException:
                # 시간 초과로 표시된 연결은 rollback 없이 버린다(ontology_rdf_triple_repository).
                if not unusable(connection) and connection.is_healthy():
                    connection.rollback()
                raise
            finally:
                # 안에서 시간 초과를 삼키고 정상으로 끝나도 표시된 연결은 풀에 돌려주지 않는다.
                if unusable(connection):
                    discard(pool, connection)

    def _run(self, fn):
        if self.connection is not None:
            return fn(self.connection)
        with (self.pool or get_connection_pool()).acquire() as connection:
            return fn(connection)

    def _rows(self, sql, params, many=True):
        def run(connection):
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                return all_mappings(cursor) if many else one_mapping(cursor)

        return self._run(run)

    def _write(self, sql, params, clobs=()):
        if self.connection is None:
            raise RuntimeError("정의서 쓰기는 transaction 안에서만 수행합니다")
        with self.connection.cursor() as cursor:
            if clobs:
                cursor.setinputsizes(**{name: oracledb.DB_TYPE_CLOB for name in clobs})
            cursor.execute(sql, params)
            return cursor.rowcount

    def get(self, definition_id, *, lock=False):
        row = self._rows(
            f"SELECT {DEFINITION_COLUMNS} FROM PJT_ONTOLOGY_RDF_DEFINITION "
            "WHERE DEFINITION_ID=:definition_id" + (" FOR UPDATE WAIT 10" if lock else ""),
            {"definition_id": definition_id},
            many=False,
        )
        return _definition(row) if row else None

    def list(self, limit, offset, status=None):
        rows = self._rows(
            f"SELECT {DEFINITION_COLUMNS} FROM (SELECT x.*,ROWNUM rn FROM ("
            "SELECT * FROM PJT_ONTOLOGY_RDF_DEFINITION WHERE (:status IS NULL OR STATUS=:status) "
            "ORDER BY UPDATE_DATETIME DESC,DEFINITION_ID) x WHERE ROWNUM<=:last_row) "
            "WHERE rn>:skip_rows",
            {"status": status, "last_row": offset + limit, "skip_rows": offset},
        )
        return [_definition(row) for row in rows]

    def items(self, definition_id):
        rows = self._rows(
            "SELECT ITEM_ID,SEQ_NO,ACTION,KIND,TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,"
            "BASE_HASH FROM PJT_ONTOLOGY_RDF_DEF_ITEM WHERE DEFINITION_ID=:definition_id "
            "ORDER BY SEQ_NO",
            {"definition_id": definition_id},
        )
        return [_item(row) for row in rows]

    def create(self, value):
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEFINITION (DEFINITION_ID,TITLE,STATUS,SOURCE_TYPE,"
            "SOURCE_REF,REVISION,BASE_GRAPH_VERSION,APPLIED_GRAPH_VERSION,CHANGE_ID,CREATE_USER_ID,"
            "CREATE_DATETIME,UPDATE_USER_ID,UPDATE_DATETIME) VALUES (:definition_id,:title,:status,"
            ":source_type,:source_ref,:revision,:base_graph_version,:applied_graph_version,"
            ":change_id,:actor,SYSTIMESTAMP,:actor,SYSTIMESTAMP)",
            {
                "definition_id": value["definitionId"],
                "title": value["title"],
                "status": value["status"],
                "source_type": value["sourceType"],
                "source_ref": value["sourceRef"],
                "revision": value["revision"],
                # rdf_propose는 검토 요청 상태로 바로 만들므로 기준 버전·변경 ID를 함께 넣는다.
                "base_graph_version": value.get("baseGraphVersion"),
                "applied_graph_version": value.get("appliedGraphVersion"),
                "change_id": value.get("changeId"),
                "actor": value["createUserId"],
            },
        )

    def update(self, value, expected_revision):
        """낙관적 잠금: 기준 revision이 같을 때만 바꾼다. 바뀐 행 수(0 또는 1)를 돌려준다."""
        return self._write(
            "UPDATE PJT_ONTOLOGY_RDF_DEFINITION SET TITLE=:title,STATUS=:status,"
            "SOURCE_TYPE=:source_type,SOURCE_REF=:source_ref,REVISION=:revision,"
            "BASE_GRAPH_VERSION=:base_graph_version,APPLIED_GRAPH_VERSION=:applied_graph_version,"
            "CHANGE_ID=:change_id,UPDATE_USER_ID=:actor,UPDATE_DATETIME=SYSTIMESTAMP "
            "WHERE DEFINITION_ID=:definition_id AND REVISION=:expected_revision",
            {
                "definition_id": value["definitionId"],
                "title": value["title"],
                "status": value["status"],
                "source_type": value["sourceType"],
                "source_ref": value["sourceRef"],
                "revision": value["revision"],
                "base_graph_version": value["baseGraphVersion"],
                "applied_graph_version": value["appliedGraphVersion"],
                "change_id": value["changeId"],
                "actor": value["updateUserId"],
                "expected_revision": expected_revision,
            },
        )

    def replace_items(self, definition_id, items):
        """항목 전체 교체. items: [{itemId, seqNo, action, kind, tripleId, subject…, baseHash}]."""
        self._write(
            "DELETE FROM PJT_ONTOLOGY_RDF_DEF_ITEM WHERE DEFINITION_ID=:definition_id",
            {"definition_id": definition_id},
        )
        if not items:
            return
        batch = [
            {
                "item_id": item["itemId"],
                "definition_id": definition_id,
                "seq_no": item["seqNo"],
                "action": item["action"],
                "kind": item["kind"],
                "triple_id": item.get("tripleId"),
                "subject_iri": item.get("subject"),
                "predicate_iri": item.get("predicate"),
                "object_term": (
                    json.dumps(item["object"], ensure_ascii=False, separators=(",", ":"))
                    if item.get("object") is not None
                    else None
                ),
                "base_hash": item.get("baseHash"),
            }
            for item in items
        ]
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEF_ITEM (ITEM_ID,DEFINITION_ID,SEQ_NO,ACTION,"
            "KIND,TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,BASE_HASH) "
            "SELECT j.ITEM_ID,j.DEFINITION_ID,j.SEQ_NO,j.ACTION,j.KIND,j.TRIPLE_ID,j.SUBJECT_IRI,"
            "j.PREDICATE_IRI,j.OBJECT_TERM,HEXTORAW(j.BASE_HASH) FROM JSON_TABLE(:payload, '$[*]' "
            "ERROR ON ERROR COLUMNS (ITEM_ID VARCHAR2(36) PATH '$.item_id' ERROR ON ERROR,"
            "DEFINITION_ID VARCHAR2(36) PATH '$.definition_id' ERROR ON ERROR,"
            "SEQ_NO NUMBER(10,0) PATH '$.seq_no' ERROR ON ERROR,"
            "ACTION VARCHAR2(40) PATH '$.action' ERROR ON ERROR,"
            "KIND VARCHAR2(10) PATH '$.kind' ERROR ON ERROR,"
            "TRIPLE_ID VARCHAR2(36) PATH '$.triple_id' NULL ON ERROR,"
            "SUBJECT_IRI CLOB PATH '$.subject_iri' NULL ON ERROR,"
            "PREDICATE_IRI CLOB PATH '$.predicate_iri' NULL ON ERROR,"
            "OBJECT_TERM CLOB PATH '$.object_term' NULL ON ERROR,"
            "BASE_HASH VARCHAR2(64) PATH '$.base_hash' NULL ON ERROR)) j",
            {"payload": json.dumps(batch, ensure_ascii=False, separators=(",", ":"))},
            clobs=("payload",),
        )

    def append_revision(self, definition_id, revision, snapshot, actor):
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEF_REV (DEFINITION_ID,REVISION,SNAPSHOT,"
            "CREATE_USER_ID,CREATE_DATETIME) VALUES (:definition_id,:revision,:snapshot,:actor,"
            "SYSTIMESTAMP)",
            {
                "definition_id": definition_id,
                "revision": revision,
                "snapshot": json.dumps(snapshot, ensure_ascii=False),
                "actor": actor,
            },
            clobs=("snapshot",),
        )

    def copy_links(self, definition_id, *, with_copies=False):
        """복제 관계: 원본(r1 스냅샷 copiedFrom)과, 원하면 이 정의서를 원본으로 한 복제본 20건."""
        row = self._rows(
            "SELECT JSON_VALUE(SNAPSHOT,'$.copiedFrom') COPIED_FROM FROM PJT_ONTOLOGY_RDF_DEF_REV "
            "WHERE DEFINITION_ID=:definition_id AND REVISION=1",
            {"definition_id": definition_id},
            many=False,
        )
        copies = []
        if with_copies:
            copies = self._rows(
                "SELECT d.DEFINITION_ID,d.TITLE FROM PJT_ONTOLOGY_RDF_DEF_REV r "
                "JOIN PJT_ONTOLOGY_RDF_DEFINITION d ON d.DEFINITION_ID=r.DEFINITION_ID "
                "WHERE r.REVISION=1 AND JSON_VALUE(r.SNAPSHOT,'$.copiedFrom')=:definition_id "
                "AND ROWNUM<=20",
                {"definition_id": definition_id},
            )
        return {
            "copiedFrom": row["copied_from"] if row else None,
            "copies": [{"definitionId": c["definition_id"], "title": c["title"]} for c in copies],
        }

    def revisions(self, definition_id, limit, offset):
        rows = self._rows(
            "SELECT DEFINITION_ID,REVISION,SNAPSHOT,CREATE_USER_ID,CREATE_DATETIME FROM ("
            "SELECT x.*,ROWNUM rn FROM (SELECT DEFINITION_ID,REVISION,SNAPSHOT,CREATE_USER_ID,"
            "SYS_EXTRACT_UTC(CREATE_DATETIME) CREATE_DATETIME FROM PJT_ONTOLOGY_RDF_DEF_REV "
            "WHERE DEFINITION_ID=:definition_id ORDER BY REVISION DESC) x WHERE ROWNUM<=:last_row) "
            "WHERE rn>:skip_rows",
            {"definition_id": definition_id, "last_row": offset + limit, "skip_rows": offset},
        )
        return [
            {
                "definitionId": row["definition_id"],
                "revision": int(row["revision"]),
                "snapshot": json.loads(row["snapshot"]),
                "createUserId": row["create_user_id"],
                "createdAt": _utc(row["create_datetime"]),
            }
            for row in rows
        ]
