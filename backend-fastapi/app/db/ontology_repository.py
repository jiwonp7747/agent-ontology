"""seed Oracle의 온톨로지 메타데이터 저장/조회.

데이터 소스 접속정보는 `app/db/datasource.py`가 소유한다. 레코드는 컬럼명 snake_case 키의 dict다.
참조·이름 충돌 검증은 OntologyService가 맡고, 여기서는 UUID 기준 upsert(UPDATE 후 미적중 시
INSERT)와 컬럼명 매핑만 담당한다.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC
from time import monotonic
from typing import Any

import oracledb

from app.db import ontology_rdf_sync_pending_repository as rdf_sync_pending
from app.db.database import get_connection_pool
from app.db.metadata_rows import _from_db, _upsert, select_list
from app.db.oracle_errors import translate_errors
from app.db.rows import all_mappings, one_mapping

OBJECT_TYPE_COLUMNS = (
    "id",
    "api_name",
    "name",
    "description",
    "datasource_connection_id",
    "datasource_schema",
    "datasource_table",
    "status",
    "visibility",
    "point_of_contact",
    "edits_enabled",
    "is_deleted",
    "revision",
    "is_visible",
    "query_constraint",
)
PROPERTY_COLUMNS = (
    "id",
    "api_name",
    "name",
    "object_type_id",
    "data_type",
    "required",
    "is_title",
    "is_primary_key",
    "datasource_column",
    "is_deleted",
    "is_visible",
    "description",
)
LINK_COLUMNS = (
    "id",
    "api_name",
    "name",
    "inverse_api_name",
    "inverse_name",
    "source_type_id",
    "target_type_id",
    "via_property_id",
    "cardinality",
    "description",
    "is_deleted",
    "via_keys",
)
ACTION_COLUMNS = ("id", "api_name", "name", "object_type_id", "description", "parameter_schema")
_LIST_TYPE_COLUMNS = (
    "id",
    "api_name",
    "name",
    "description",
    "datasource_connection_id",
    "revision",
    "is_deleted",
    "is_visible",
    "query_constraint",
)

# save_metadata가 저장하는 (bundle 키, 테이블, 컬럼) 순서 — 참조 대상이 먼저 들어간다.
_METADATA_TABLES = (
    ("object_types", "PJT_ONTOLOGY_OBJECT_TYPE", OBJECT_TYPE_COLUMNS),
    ("properties", "PJT_ONTOLOGY_PROPERTY", PROPERTY_COLUMNS),
    ("links", "PJT_ONTOLOGY_LINK", LINK_COLUMNS),
    ("actions", "PJT_ONTOLOGY_ACTION_TYPE", ACTION_COLUMNS),
)



def group_bundles(records):
    """삭제되지 않은 타입·속성·관계·액션 행을 타입별 묶음으로 모은다(양 끝 타입과 연결 속성이 있는
    관계만)."""
    bundles = {
        row["id"]: {"object_type": row, "properties": [], "links": [], "actions": []}
        for row in records["object_types"]
    }
    properties = {row["id"] for row in records["properties"]}
    for row in records["properties"]:
        if row["object_type_id"] in bundles:
            bundles[row["object_type_id"]]["properties"].append(row)
    for row in records["actions"]:
        if row["object_type_id"] in bundles:
            bundles[row["object_type_id"]]["actions"].append(row)
    for row in records["links"]:
        owners = {row["source_type_id"], row["target_type_id"]}
        if owners <= bundles.keys() and row["via_property_id"] in properties:
            for owner in owners:
                bundles[owner]["links"].append(row)
    return list(bundles.values())

@translate_errors
class OracleOntologyRepository:
    def __init__(
        self,
        pool: Any | None = None,
        connection: Any | None = None,
        deadline: float | None = None,
    ) -> None:
        self.pool = pool
        self.connection = connection
        self.deadline = deadline

    def _remaining_timeout(self, connection: Any) -> None:
        if self.deadline is not None:
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Ontology metadata deadline exceeded")
            connection.call_timeout = max(1, int(remaining * 1000))

    def _run(self, fn: Callable[[Any], Any]) -> Any:
        def run(connection):
            if self.deadline is None:
                return fn(connection)
            previous_timeout = connection.call_timeout
            try:
                self._remaining_timeout(connection)
                result = fn(connection)
                self._remaining_timeout(connection)
                return result
            finally:
                if connection.is_healthy():
                    connection.call_timeout = previous_timeout

        if self.connection is not None:
            return run(self.connection)
        pool = self.pool if self.pool is not None else get_connection_pool()
        with pool.acquire() as connection:
            return run(connection)

    def _write(self, fn: Callable[[Any], None]) -> None:
        def _op(connection: Any) -> None:
            try:
                with connection.cursor() as cursor:
                    fn(cursor)
                if self.connection is None:
                    connection.commit()
            except Exception:
                if self.connection is None:
                    connection.rollback()
                raise

        self._run(_op)

    # --- metadata ----------------------------------------------------------
    def list_types(self) -> list[dict[str, Any]]:
        def _op(connection: Any) -> list[dict[str, Any]]:
            with connection.cursor() as cursor:
                columns = select_list("PJT_ONTOLOGY_OBJECT_TYPE", _LIST_TYPE_COLUMNS)
                cursor.execute(
                    f"SELECT {columns} FROM PJT_ONTOLOGY_OBJECT_TYPE WHERE IS_DELETED = 'N' "
                    "ORDER BY API_NAME",
                    {},
                )
                return all_mappings(cursor)

        return [_from_db(row) for row in self._run(_op)]

    def metadata_fingerprint(self) -> str:
        """메타데이터 변경 지문(타입 수·revision 합, 삭제 행 포함). 검색 색인 재생성 판단용이다.

        속성·관계 변경도 소속 타입의 revision을 올린다.
        """

        def _op(connection: Any) -> str:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT COUNT(*), NVL(SUM(REVISION), 0) FROM PJT_ONTOLOGY_OBJECT_TYPE", {}
                )
                count, total = cursor.fetchone()
                return f"{count}:{total}"

        return self._run(_op)

    def get_type(self, api_name: str) -> dict[str, Any] | None:
        def _op(connection: Any) -> dict[str, Any] | None:
            with connection.cursor() as cursor:
                return self._fetch_type(cursor, api_name)

        row = self._run(_op)
        return None if row is None else _from_db(row)

    @staticmethod
    def _fetch_type(cursor: Any, api_name: str) -> dict[str, Any] | None:
        columns = select_list("PJT_ONTOLOGY_OBJECT_TYPE", OBJECT_TYPE_COLUMNS)
        cursor.execute(
            f"SELECT {columns} FROM PJT_ONTOLOGY_OBJECT_TYPE WHERE API_NAME = :api_name "
            "AND IS_DELETED = 'N'",
            {"api_name": api_name},
        )
        return one_mapping(cursor)

    def get_type_bundle(self, api_name: str) -> dict[str, Any] | None:
        def _op(connection: Any) -> dict[str, Any] | None:
            with connection.cursor() as cursor:
                type_row = self._fetch_type(cursor, api_name)
                if type_row is None:
                    return None
                type_id = type_row["id"]
                self._remaining_timeout(connection)
                cursor.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_PROPERTY', PROPERTY_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_PROPERTY WHERE OBJECT_TYPE_ID = :object_type_id "
                    "AND IS_DELETED = 'N' ORDER BY API_NAME",
                    {"object_type_id": type_id},
                )
                properties = all_mappings(cursor)
                self._remaining_timeout(connection)
                cursor.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_LINK', LINK_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_LINK "
                    "WHERE (SOURCE_TYPE_ID = :source_type_id OR TARGET_TYPE_ID = :target_type_id) "
                    "AND IS_DELETED = 'N' "
                    "AND SOURCE_TYPE_ID IN (SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                    "WHERE IS_DELETED = 'N') "
                    "AND TARGET_TYPE_ID IN (SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                    "WHERE IS_DELETED = 'N') "
                    "AND VIA_PROPERTY_ID IN (SELECT PROPERTY_ID FROM PJT_ONTOLOGY_PROPERTY "
                    "WHERE IS_DELETED = 'N') "
                    "ORDER BY API_NAME",
                    {"source_type_id": type_id, "target_type_id": type_id},
                )
                links = all_mappings(cursor)
                self._remaining_timeout(connection)
                cursor.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_ACTION_TYPE', ACTION_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_ACTION_TYPE WHERE OBJECT_TYPE_ID = :object_type_id "
                    "ORDER BY API_NAME",
                    {"object_type_id": type_id},
                )
                actions = all_mappings(cursor)
                return {
                    "object_type": _from_db(type_row),
                    "properties": [_from_db(row) for row in properties],
                    "links": [_from_db(row) for row in links],
                    "actions": [_from_db(row) for row in actions],
                }

        return self._run(_op)

    def list_type_bundles(self) -> list[dict[str, Any]]:
        """RDF 순회의 fingerprint와 테이블 가지에 쓸 메타데이터를 네 번 읽는다."""

        def _op(connection):
            records = {}
            with connection.cursor() as cursor:
                for name, table, columns in _METADATA_TABLES:
                    self._remaining_timeout(connection)
                    where = "" if name == "actions" else " WHERE IS_DELETED = 'N'"
                    cursor.execute(
                        f"SELECT {select_list(table, columns)} FROM {table}{where} "
                        "ORDER BY API_NAME",
                        {},
                    )
                    records[name] = [_from_db(row) for row in all_mappings(cursor)]
            return group_bundles(records)

        return self._run(_op)

    def save_metadata(self, bundle: dict[str, Any], pending_refs=()) -> None:
        """pending_refs: 같은 트랜잭션에서 RDF 동기화 대기로 표시할 원본 참조(AGENT-401)."""

        def _op(cursor: Any) -> None:
            for key, table, columns in _METADATA_TABLES:
                for record in bundle.get(key) or []:
                    _upsert(cursor, table, columns, record)
            rdf_sync_pending.mark(cursor, pending_refs)

        self._write(_op)

    @contextmanager
    def metadata_transaction(self):
        if self.connection is not None:
            with self.connection.cursor() as cursor:
                for _, table, _ in _METADATA_TABLES:
                    cursor.execute(f"LOCK TABLE {table} IN EXCLUSIVE MODE WAIT 10")
            yield self
            return
        pool = self.pool if self.pool is not None else get_connection_pool()
        with pool.acquire() as connection:
            try:
                with connection.cursor() as cursor:
                    # 낮은 빈도의 관리 쓰기를 직렬화해 이름 예약과 교차 타입 참조 경합을 막는다.
                    for _, table, _ in _METADATA_TABLES:
                        cursor.execute(f"LOCK TABLE {table} IN EXCLUSIVE MODE WAIT 10")
                yield OracleOntologyRepository(connection=connection)
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def read_catalog(self):
        def read(connection):
            with connection.cursor() as cursor:
                result = {}
                for key, table, columns in _METADATA_TABLES:
                    cursor.execute(f"SELECT {select_list(table, columns)} FROM {table}")
                    result[key] = [_from_db(row) for row in all_mappings(cursor)]
                cursor.execute("SELECT DATASOURCE_ID AS ID, DB_TYPE FROM PJT_DATASOURCE")
                result["connections"] = all_mappings(cursor)
                return result

        return self._run(read)

    def revision_history(self, type_id, limit=50, offset=0):
        def read(connection):
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM (SELECT h.*, ROWNUM rn FROM ("
                    "SELECT OBJECT_TYPE_ID, REVISION, OPERATION, ACTOR, REASON, "
                    "RESTORED_FROM_REVISION, SYS_EXTRACT_UTC(CREATED_AT) AS CREATED_AT "
                    "FROM PJT_ONTOLOGY_REVISION "
                    "WHERE OBJECT_TYPE_ID = :type_id ORDER BY REVISION DESC) h "
                    "WHERE ROWNUM <= :last_row) WHERE rn > :skip_rows",
                    {"type_id": type_id, "last_row": offset + limit, "skip_rows": offset},
                )
                rows = all_mappings(cursor)
                for row in rows:
                    row.pop("rn", None)
                    # SYS_EXTRACT_UTC는 DB 서버 시간대와 무관하게 UTC 순간을 돌려준다. 오프셋을 붙여
                    # 화면이 시간대를 추측하지 않게 한다(다른 API의 시각과 같은 +00:00 표기).
                    created = row["created_at"]
                    row["created_at"] = (
                        created.replace(tzinfo=UTC) if created.tzinfo is None else created
                    ).isoformat()
                return rows

        return self._run(read)

    def get_revision(self, type_id, revision):
        def read(connection):
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT SNAPSHOT FROM PJT_ONTOLOGY_REVISION "
                    "WHERE OBJECT_TYPE_ID = :type_id AND REVISION = :revision",
                    {"type_id": type_id, "revision": revision},
                )
                row = one_mapping(cursor)
                return json.loads(row["snapshot"]) if row else None

        return self._run(read)

    def append_revision(self, snapshot, operation, actor, reason, restored_from=None):
        object_type = snapshot["object_type"]

        def write(cursor):
            cursor.setinputsizes(snapshot=oracledb.DB_TYPE_CLOB, reason=oracledb.DB_TYPE_CLOB)
            cursor.execute(
                "INSERT INTO PJT_ONTOLOGY_REVISION (OBJECT_TYPE_ID, REVISION, SNAPSHOT, "
                "OPERATION, ACTOR, REASON, RESTORED_FROM_REVISION) "
                "VALUES (:type_id, :revision, :snapshot, :operation, :actor, :reason, :restored)",
                {
                    "type_id": object_type["id"],
                    "revision": object_type["revision"],
                    "snapshot": json.dumps(snapshot, ensure_ascii=False),
                    "operation": operation,
                    "actor": actor,
                    "reason": reason or None,
                    "restored": restored_from,
                },
            )

        self._write(write)
