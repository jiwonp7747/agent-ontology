"""SQLite 자체 저장소: 메타데이터·연결 등록부·동기화 대기·변경 목록·CQ(AGENT-418 조각 3).

Oracle 구현(app/db/ontology_repository.py 등)과 같은 표·컬럼·레코드 모양을 쓴다. Oracle 전용 문법은
여기서 SQLite로 옮긴다(ROWNUM → LIMIT/OFFSET, SYSTIMESTAMP → UTC ISO 문자열, NVL → COALESCE,
MERGE·UPDATE 후 INSERT → ON CONFLICT, LOCK TABLE·FOR UPDATE → 이름 잠금, session.py 참고).
변경 목록의 작업 종류 필터는 JSON 함수 없이 Python에서 거른다.
JSON1은 RDF 저장소(rdf.py)가 쓰며 기동 때 확인한다(migrate.JSON1_PROBE).
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from app.db.datasource import DATA_SOURCE_COLUMNS, DuplicateDatasourceNameError
from app.db.metadata_rows import DB_COLUMNS, _from_db, _to_db, select_list
from app.db.ontology_rdf_sync_pending_repository import KINDS
from app.db.ontology_repository import (
    _LIST_TYPE_COLUMNS,
    _METADATA_TABLES,
    ACTION_COLUMNS,
    LINK_COLUMNS,
    OBJECT_TYPE_COLUMNS,
    PROPERTY_COLUMNS,
    group_bundles,
)
from app.db.rows import all_mappings, one_mapping
from app.db.sqlite.session import (
    NOW,
    RDF_LOCK,
    RDF_LOCK_WAIT_SECONDS,
    SqliteRepository,
    session,
    translate_errors,
)
from app.db.store_errors import StoreTimeoutError

_DATASOURCE = "PJT_DATASOURCE"
# Oracle 메타데이터 표 잠금(LOCK TABLE ... EXCLUSIVE, 데이터소스 삭제의 SHARE 포함)을 대신하는 이름.
METADATA_LOCK = "metadata"


def oracle_nulls(params):
    """Oracle은 빈 문자열('')을 NULL로 저장한다. 같은 응답(null)과 NOT NULL 위반을 내도록 맞춘다."""
    return {key: None if value == "" else value for key, value in params.items()}


def upsert(connection, table, columns, record):
    binds = oracle_nulls(_to_db(record, columns))
    renamed = DB_COLUMNS[table]
    names = {c: renamed.get(c, c.upper()) for c in columns}
    assignments = ", ".join(f"{names[c]}=excluded.{names[c]}" for c in columns if c != "id")
    connection.execute(
        f"INSERT INTO {table} ({', '.join(names.values())}) "
        f"VALUES ({', '.join(':' + c for c in columns)}) "
        f"ON CONFLICT({names['id']}) DO UPDATE SET {assignments}",
        binds,
    )


def mark_pending(connection, refs):
    """메타데이터·데이터소스를 쓴 트랜잭션에서 원본 참조마다 동기화 대기 행을 넣는다(AGENT-401)."""
    rows = [{"pending_id": str(uuid4()), "source_ref": ref} for ref in sorted(set(refs))]
    if rows:
        connection.executemany(
            "INSERT INTO PJT_ONTOLOGY_RDF_SYNC_PENDING (PENDING_ID,SOURCE_REF) "
            "VALUES (:pending_id,:source_ref)",
            [oracle_nulls(row) for row in rows],
        )


def _utc_iso(text):
    # 저장 형식(밀리초, Z)을 Oracle 구현과 같은 +00:00 표기로 돌려준다.
    return datetime.fromisoformat(text).astimezone(UTC).isoformat()


@translate_errors
class SqliteMetadataRepository(SqliteRepository):
    def _all(self, sql, params=None):
        with self._session() as current:
            return all_mappings(current.connection.execute(sql, params or {}))

    def list_types(self):
        columns = select_list("PJT_ONTOLOGY_OBJECT_TYPE", _LIST_TYPE_COLUMNS)
        rows = self._all(
            f"SELECT {columns} FROM PJT_ONTOLOGY_OBJECT_TYPE WHERE IS_DELETED = 'N' "
            "ORDER BY API_NAME"
        )
        return [_from_db(row) for row in rows]

    def metadata_fingerprint(self):
        with self._session() as current:
            count, total = current.connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(REVISION), 0) FROM PJT_ONTOLOGY_OBJECT_TYPE"
            ).fetchone()
        return f"{count}:{total}"

    @staticmethod
    def _fetch_type(connection, api_name):
        columns = select_list("PJT_ONTOLOGY_OBJECT_TYPE", OBJECT_TYPE_COLUMNS)
        return one_mapping(
            connection.execute(
                f"SELECT {columns} FROM PJT_ONTOLOGY_OBJECT_TYPE WHERE API_NAME = :api_name "
                "AND IS_DELETED = 'N'",
                {"api_name": api_name},
            )
        )

    def get_type(self, api_name):
        with self._session() as current:
            row = self._fetch_type(current.connection, api_name)
        return None if row is None else _from_db(row)

    def get_type_bundle(self, api_name):
        with self._session() as current:
            connection = current.connection
            type_row = self._fetch_type(connection, api_name)
            if type_row is None:
                return None
            type_id = type_row["id"]
            properties = all_mappings(
                connection.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_PROPERTY', PROPERTY_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_PROPERTY WHERE OBJECT_TYPE_ID = :type_id "
                    "AND IS_DELETED = 'N' ORDER BY API_NAME",
                    {"type_id": type_id},
                )
            )
            links = all_mappings(
                connection.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_LINK', LINK_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_LINK "
                    "WHERE (SOURCE_TYPE_ID = :type_id OR TARGET_TYPE_ID = :type_id) "
                    "AND IS_DELETED = 'N' "
                    "AND SOURCE_TYPE_ID IN (SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                    "WHERE IS_DELETED = 'N') "
                    "AND TARGET_TYPE_ID IN (SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                    "WHERE IS_DELETED = 'N') "
                    "AND VIA_PROPERTY_ID IN (SELECT PROPERTY_ID FROM PJT_ONTOLOGY_PROPERTY "
                    "WHERE IS_DELETED = 'N') "
                    "ORDER BY API_NAME",
                    {"type_id": type_id},
                )
            )
            actions = all_mappings(
                connection.execute(
                    f"SELECT {select_list('PJT_ONTOLOGY_ACTION_TYPE', ACTION_COLUMNS)} "
                    "FROM PJT_ONTOLOGY_ACTION_TYPE WHERE OBJECT_TYPE_ID = :type_id "
                    "ORDER BY API_NAME",
                    {"type_id": type_id},
                )
            )
        return {
            "object_type": _from_db(type_row),
            "properties": [_from_db(row) for row in properties],
            "links": [_from_db(row) for row in links],
            "actions": [_from_db(row) for row in actions],
        }

    def list_type_bundles(self):
        records = {}
        with self._session() as current:
            for name, table, columns in _METADATA_TABLES:
                where = "" if name == "actions" else " WHERE IS_DELETED = 'N'"
                rows = current.connection.execute(
                    f"SELECT {select_list(table, columns)} FROM {table}{where} ORDER BY API_NAME"
                )
                records[name] = [_from_db(row) for row in all_mappings(rows)]
        return group_bundles(records)

    def save_metadata(self, bundle, pending_refs=()):
        with self._session() as current:
            current.write()
            for key, table, columns in _METADATA_TABLES:
                for record in bundle.get(key) or []:
                    upsert(current.connection, table, columns, record)
            mark_pending(current.connection, pending_refs)

    @contextmanager
    def metadata_transaction(self):
        with self._session() as current:
            # 관리 쓰기를 직렬화해 이름 예약과 교차 타입 참조 경합을 막는다(Oracle 표 잠금).
            current.require_lock(METADATA_LOCK)
            # 메타데이터 변경은 같은 트랜잭션에서 RDF 자동 행을 맞춘다. 첫 쓰기(쓰기 잠금) 전에 RDF
            # 잠금을 잡아 RDF 반영과 잠금 순서(RDF 잠금 → 쓰기 잠금)를 맞춘다. 반대로 잡으면 서로
            # 기다린다(쓰기 잠금을 쥔 메타데이터 변경 ↔ RDF 잠금을 쥔 승인). 쓰지 않는 미리보기는
            # RDF 잠금을 잡지 않는다(Session.write가 첫 쓰기 때 잡는다).
            current.rdf_before_write = True
            if current.connection.in_transaction:
                current.require_rdf_lock()
            yield self._scoped(current)

    def read_catalog(self):
        result = {}
        with self._session() as current:
            for key, table, columns in _METADATA_TABLES:
                rows = current.connection.execute(
                    f"SELECT {select_list(table, columns)} FROM {table}"
                )
                result[key] = [_from_db(row) for row in all_mappings(rows)]
            result["connections"] = all_mappings(
                current.connection.execute(
                    "SELECT DATASOURCE_ID AS ID, DB_TYPE FROM PJT_DATASOURCE"
                )
            )
        return result

    def revision_history(self, type_id, limit=50, offset=0):
        rows = self._all(
            "SELECT OBJECT_TYPE_ID, REVISION, OPERATION, ACTOR, REASON, RESTORED_FROM_REVISION, "
            "CREATED_AT FROM PJT_ONTOLOGY_REVISION WHERE OBJECT_TYPE_ID = :type_id "
            "ORDER BY REVISION DESC LIMIT :limit OFFSET :offset",
            {"type_id": type_id, "limit": limit, "offset": offset},
        )
        for row in rows:
            row["created_at"] = _utc_iso(row["created_at"])
        return rows

    def get_revision(self, type_id, revision):
        rows = self._all(
            "SELECT SNAPSHOT FROM PJT_ONTOLOGY_REVISION "
            "WHERE OBJECT_TYPE_ID = :type_id AND REVISION = :revision",
            {"type_id": type_id, "revision": revision},
        )
        return json.loads(rows[0]["snapshot"]) if rows else None

    def append_revision(self, snapshot, operation, actor, reason, restored_from=None):
        object_type = snapshot["object_type"]
        with self._session() as current:
            current.write()
            current.connection.execute(
                "INSERT INTO PJT_ONTOLOGY_REVISION (OBJECT_TYPE_ID, REVISION, SNAPSHOT, "
                "OPERATION, ACTOR, REASON, RESTORED_FROM_REVISION) "
                "VALUES (:type_id, :revision, :snapshot, :operation, :actor, :reason, :restored)",
                oracle_nulls(
                    {
                        "type_id": object_type["id"],
                        "revision": object_type["revision"],
                        "snapshot": json.dumps(snapshot, ensure_ascii=False),
                        "operation": operation,
                        "actor": actor,
                        "reason": reason or None,
                        "restored": restored_from,
                    }
                ),
            )


@translate_errors
class SqliteDatasourceRegistry(SqliteRepository):
    """연결 등록부(PJT_DATASOURCE). 접속 정보는 Fernet 암호문 그대로 보관한다."""

    def list_connections(self):
        with self._session() as current:
            rows = all_mappings(
                current.connection.execute(
                    f"SELECT {select_list(_DATASOURCE, ('id', 'api_name', 'name', 'db_type'))} "
                    f"FROM {_DATASOURCE} ORDER BY API_NAME"
                )
            )
        return [_from_db(row) for row in rows]

    def get_connection(self, connection_id):
        with self._session() as current:
            row = one_mapping(
                current.connection.execute(
                    f"SELECT {select_list(_DATASOURCE, DATA_SOURCE_COLUMNS)} "
                    f"FROM {_DATASOURCE} WHERE DATASOURCE_ID = :id",
                    {"id": connection_id},
                )
            )
        return None if row is None else _from_db(row)

    def save_connection(self, record, pending_refs=()):
        try:
            with self._session() as current:
                current.write()
                upsert(current.connection, _DATASOURCE, DATA_SOURCE_COLUMNS, record)
                mark_pending(current.connection, pending_refs)
        except sqlite3.IntegrityError as error:
            if "UX_PDSRC_API_NAME" in str(error):
                raise DuplicateDatasourceNameError("같은 API 이름이 이미 있습니다") from error
            raise

    def delete_connection(self, connection_id):
        with self._session() as current:
            # 논리 참조를 확인하는 동안 타입 정의 쓰기와 경합하지 않는다(Oracle SHARE 잠금).
            current.require_lock(METADATA_LOCK)
            if current.connection.execute(
                "SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                "WHERE DATASOURCE_ID = :datasource_id",
                {"datasource_id": connection_id},
            ).fetchone():
                raise ValueError(
                    "객체 타입이 참조하는 데이터 소스는 삭제할 수 없습니다. "
                    "삭제된 타입의 복원용 참조도 포함합니다."
                )
            current.write()
            current.connection.execute(
                f"DELETE FROM {_DATASOURCE} WHERE DATASOURCE_ID = :id", {"id": connection_id}
            )


@translate_errors
class SqliteSyncPendingRepository(SqliteRepository):
    def pending_ids(self):
        with self._session() as current:
            rows = current.connection.execute(
                "SELECT PENDING_ID FROM PJT_ONTOLOGY_RDF_SYNC_PENDING"
            ).fetchall()
        return [row[0] for row in rows]

    def delete(self, pending_ids):
        connection = self._require_connection(
            "동기화 대기 표시 삭제는 동기화 트랜잭션 연결이 필요합니다"
        )
        if pending_ids:
            connection.executemany(
                "DELETE FROM PJT_ONTOLOGY_RDF_SYNC_PENDING WHERE PENDING_ID=:pending_id",
                [{"pending_id": pending_id} for pending_id in pending_ids],
            )

    def status(self):
        by_kind = dict.fromkeys(KINDS, 0)
        with self._session() as current:
            connection = current.connection
            for kind, count in connection.execute(
                "SELECT SUBSTR(SOURCE_REF,1,INSTR(SOURCE_REF,':')-1),COUNT(DISTINCT SOURCE_REF) "
                "FROM PJT_ONTOLOGY_RDF_SYNC_PENDING "
                "GROUP BY SUBSTR(SOURCE_REF,1,INSTR(SOURCE_REF,':')-1)"
            ):
                by_kind[kind] = int(count)
            by_type = all_mappings(
                connection.execute(
                    "SELECT x.TYPE_ID,t.API_NAME,COUNT(DISTINCT x.SOURCE_REF) REF_COUNT FROM ("
                    "SELECT s.SOURCE_REF,CASE WHEN s.SOURCE_REF LIKE 'type:%' "
                    "THEN SUBSTR(s.SOURCE_REF,6) ELSE p.OBJECT_TYPE_ID END TYPE_ID "
                    "FROM PJT_ONTOLOGY_RDF_SYNC_PENDING s LEFT JOIN PJT_ONTOLOGY_PROPERTY p "
                    "ON s.SOURCE_REF LIKE 'property:%' AND p.PROPERTY_ID=SUBSTR(s.SOURCE_REF,10) "
                    "WHERE s.SOURCE_REF LIKE 'type:%' OR s.SOURCE_REF LIKE 'property:%') x "
                    "LEFT JOIN PJT_ONTOLOGY_OBJECT_TYPE t ON t.OBJECT_TYPE_ID=x.TYPE_ID "
                    "WHERE x.TYPE_ID IS NOT NULL GROUP BY x.TYPE_ID,t.API_NAME ORDER BY x.TYPE_ID"
                )
            )
        return {
            "pending": sum(by_kind.values()),
            "byKind": by_kind,
            "byType": [
                {
                    "typeId": row["type_id"],
                    "apiName": row["api_name"],
                    "pending": int(row["ref_count"]),
                }
                for row in by_type
            ],
        }


@translate_errors
class SqliteChangeRepository(SqliteRepository):
    def __init__(self, path, connection=None):
        super().__init__(path, connection)
        self.control = None

    @contextmanager
    def transaction(self, change_id=None, control=None, rdf_lock=False):
        with session(self.path) as current:
            if control is not None:
                current.watch(control)
            if rdf_lock:
                from app.service.ontology_common import DefinitionError

                if not current.lock(RDF_LOCK, RDF_LOCK_WAIT_SECONDS):
                    raise DefinitionError(
                        409, "RDF_GRAPH_BUSY", "다른 RDF 승인을 기다리고 있습니다"
                    )
                if control is not None:
                    control.check()
            # 변경 ID가 있으면 그 행(FOR UPDATE), 없으면 제안 생성끼리(LOCK TABLE)를 직렬화한다.
            current.require_lock(f"change:{change_id}" if change_id else "change")
            scoped = SqliteChangeRepository(self.path, current)
            scoped.control = control
            try:
                yield scoped
            except (StoreTimeoutError, sqlite3.OperationalError):
                # 승인 기한·취소로 문장이 중단됐으면 Oracle과 같은 승인 시간 제한·취소 오류로 낸다.
                if control is not None:
                    control.check()
                raise
            if control is not None:
                control.check()
                control.enter_commit()

    def _read(self, sql, params, many=False, control=None):
        active_control = control or self.control
        with self._session() as current:
            if active_control is not None:
                active_control.check()
            rows = all_mappings(current.connection.execute(sql, params))
            if active_control is not None:
                active_control.check()
        values = [json.loads(row["payload"]) for row in rows]
        return values if many else (values[0] if values else None)

    def read_for_approval(self, change_id, control):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE WHERE CHANGE_ID=:change_id",
            {"change_id": change_id},
            control=control,
        )

    def get(self, change_id):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE WHERE CHANGE_ID=:change_id",
            {"change_id": change_id},
        )

    def replay(self, actor, request_id):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE "
            "WHERE CREATE_USER_ID=:create_user_id AND REQUEST_ID=:request_id",
            {"create_user_id": actor, "request_id": request_id},
        )

    def list(self, limit, offset, status=None, operation=None):
        order = "ORDER BY CREATE_DATETIME DESC,CHANGE_ID"
        where = "WHERE (:status IS NULL OR STATUS=:status) "
        if operation is None:
            return self._read(
                f"SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE {where}{order} "
                "LIMIT :limit OFFSET :offset",
                {"status": status, "limit": limit, "offset": offset},
                True,
            )
        # 작업 종류는 PAYLOAD에만 있다. JSON 함수 없이 읽으며 거른다(관리 화면 수동 조회 전용).
        values = []
        with self._session() as current:
            for (payload,) in current.connection.execute(
                f"SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE {where}{order}", {"status": status}
            ):
                value = json.loads(payload)
                if value.get("operation") != operation:
                    continue
                if offset:
                    offset -= 1
                    continue
                values.append(value)
                if len(values) == limit:
                    break
        return values

    def save(self, value, create=False):
        connection = self._require_connection("변경 목록 쓰기는 transaction 안에서만 수행합니다")
        if self.control is not None:
            self.control.check()
        params = {
            "change_id": value["changeId"],
            "status": value["status"],
            "payload": json.dumps(value, ensure_ascii=False),
            "update_user_id": value["updateUserId"],
        }
        if create:
            params.update(create_user_id=value["createUserId"], request_id=value["requestId"])
            sql = (
                "INSERT INTO PJT_ONTOLOGY_CHANGE (CHANGE_ID,STATUS,REQUEST_ID,PAYLOAD,"
                "CREATE_USER_ID,CREATE_DATETIME,UPDATE_USER_ID,UPDATE_DATETIME) VALUES "
                f"(:change_id,:status,:request_id,:payload,:create_user_id,{NOW},"
                f":update_user_id,{NOW})"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CHANGE SET STATUS=:status,PAYLOAD=:payload,"
                f"UPDATE_USER_ID=:update_user_id,UPDATE_DATETIME={NOW} "
                "WHERE CHANGE_ID=:change_id"
            )
        connection.execute(sql, oracle_nulls(params))


@translate_errors
class SqliteQuestionRepository(SqliteRepository):
    @contextmanager
    def transaction(self, question_id=None, *, lock_names=False):
        with self._session() as current:
            if lock_names:
                current.require_lock("question:names")
            if question_id:
                # 같은 질문의 관측·완료·실패·만료를 직렬화한다(Oracle FOR UPDATE WAIT 10).
                current.require_lock(f"question:{question_id}")
            yield self._scoped(current)

    def _read(self, sql, params, many=False):
        with self._session() as current:
            rows = current.connection.execute(sql, params).fetchall()
        values = [json.loads(row[0]) for row in rows]
        return values if many else (values[0] if values else None)

    def _write(self, sql, params):
        connection = self._require_connection("CQ 쓰기는 transaction 안에서만 수행합니다")
        return connection.execute(sql, oracle_nulls(params)).rowcount

    def insert_examples(self, question_id, method_id, examples, user_id, start=1):
        connection = self._require_connection("CQ 쓰기는 transaction 안에서만 수행합니다")
        connection.executemany(
            "INSERT INTO PJT_ONTOLOGY_CQ_EXAMPLE (METHOD_ID,EXAMPLE_NO,QUESTION_ID,PAYLOAD,"
            f"CREATE_USER_ID,CREATE_DATETIME) VALUES (:method_id,:example_no,:question_id,"
            f":payload,:create_user_id,{NOW})",
            [
                {
                    "method_id": method_id,
                    "example_no": number,
                    "question_id": question_id,
                    "payload": json.dumps(example, ensure_ascii=False),
                    "create_user_id": user_id,
                }
                for number, example in enumerate(examples, start)
            ],
        )

    def insert_method_version(self, question_id, method_id, method_no, payload, user_id):
        return self._write(
            "INSERT INTO PJT_ONTOLOGY_CQ_METHOD (METHOD_ID,QUESTION_ID,METHOD_NO,PAYLOAD,"
            f"CREATE_USER_ID,CREATE_DATETIME) VALUES (:method_id,:question_id,:method_no,"
            f":payload,:create_user_id,{NOW})",
            {
                "method_id": method_id,
                "question_id": question_id,
                "method_no": method_no,
                "payload": json.dumps(payload, ensure_ascii=False),
                "create_user_id": user_id,
            },
        )

    def list_method_versions(self, question_id, limit, offset=0):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ_METHOD WHERE QUESTION_ID=:question_id "
            "ORDER BY METHOD_NO DESC LIMIT :limit OFFSET :offset",
            {"question_id": question_id, "limit": limit, "offset": offset},
            True,
        )

    def get_method_version(self, question_id, method_id):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ_METHOD "
            "WHERE METHOD_ID=:method_id AND QUESTION_ID=:question_id",
            {"method_id": method_id, "question_id": question_id},
        )

    def list_examples(self, method_id, limit, offset=0):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ_EXAMPLE WHERE METHOD_ID=:method_id "
            "ORDER BY EXAMPLE_NO LIMIT :limit OFFSET :offset",
            {"method_id": method_id, "limit": limit, "offset": offset},
            True,
        )

    def get_question(self, question_id, *, deleted_only=False):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ WHERE QUESTION_ID=:question_id "
            "AND COALESCE(IS_DELETED,'N')=:deleted",
            {"question_id": question_id, "deleted": "Y" if deleted_only else "N"},
        )

    def list_questions(self, limit, offset, q="", statuses=None, *, deleted_only=False):
        statuses = list(statuses or [])
        params = {
            "deleted": "Y" if deleted_only else "N",
            "question": "%"
            + q.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            + "%",
            "limit": limit,
            "offset": offset,
        }
        status_filter = ""
        if statuses:
            names = [f":status{index}" for index in range(len(statuses))]
            params.update({f"status{index}": value for index, value in enumerate(statuses)})
            status_filter = f"AND EXPLORATION_STATUS IN ({','.join(names)}) "
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ WHERE ONT_LOWER(QUESTION) LIKE :question "
            "ESCAPE '!' AND COALESCE(IS_DELETED,'N')=:deleted "
            + status_filter
            + "ORDER BY UPDATE_DATETIME DESC,QUESTION_ID "
            "LIMIT :limit OFFSET :offset",
            params,
            True,
        )

    def find_question(self, question):
        """같은 질문(공백·대소문자 무시)이 이미 있으면 그 행."""
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ WHERE ONT_SPACES(ONT_LOWER(QUESTION))=:question "
            "AND COALESCE(IS_DELETED,'N')='N' ORDER BY CREATE_DATETIME,QUESTION_ID LIMIT 1",
            {"question": " ".join(question.lower().split())},
        )

    def save_question(self, value, create=False):
        params = {
            "question_id": value["questionId"],
            "question": value["question"],
            "revision": value["revision"],
            "deleted": "Y" if value.get("isDeleted") else "N",
            "exploration_status": (value.get("exploration") or {}).get("status", "unexplored"),
            "payload": json.dumps(value, ensure_ascii=False),
            "update_user_id": value["updateUserId"],
        }
        if create:
            params["create_user_id"] = value["createUserId"]
            sql = (
                "INSERT INTO PJT_ONTOLOGY_CQ (QUESTION_ID,QUESTION,REVISION,IS_DELETED,"
                "EXPLORATION_STATUS,"
                "PAYLOAD,CREATE_USER_ID,CREATE_DATETIME,UPDATE_USER_ID,UPDATE_DATETIME) VALUES "
                "(:question_id,:question,:revision,:deleted,:exploration_status,:payload,"
                f":create_user_id,{NOW},:update_user_id,{NOW})"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CQ SET QUESTION=:question,REVISION=:revision,"
                "IS_DELETED=:deleted,EXPLORATION_STATUS=:exploration_status,PAYLOAD=:payload,"
                f"UPDATE_USER_ID=:update_user_id,UPDATE_DATETIME={NOW} "
                "WHERE QUESTION_ID=:question_id"
            )
        self._write(sql, params)

    def list_history(self, question_id, limit, offset=0, completed_only=False):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ_HISTORY WHERE QUESTION_ID=:question_id "
            + ("AND STATUS='completed' " if completed_only else "")
            + "ORDER BY CREATE_DATETIME DESC,VALIDATION_ID LIMIT :limit OFFSET :offset",
            {"question_id": question_id, "limit": limit, "offset": offset},
            True,
        )

    def get_history(self, validation_id):
        return self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ_HISTORY WHERE VALIDATION_ID=:validation_id",
            {"validation_id": validation_id},
        )

    def save_history(self, value, create=False):
        params = {
            "validation_id": value["validationId"],
            "status": value["status"],
            "payload": json.dumps(value, ensure_ascii=False),
        }
        if create:
            params.update(
                question_id=value["questionId"],
                execution_id=value["executionId"],
                create_user_id=value["createUserId"],
            )
            sql = (
                "INSERT INTO PJT_ONTOLOGY_CQ_HISTORY (VALIDATION_ID,QUESTION_ID,EXECUTION_ID,"
                "STATUS,PAYLOAD,CREATE_USER_ID,CREATE_DATETIME) VALUES "
                "(:validation_id,:question_id,:execution_id,:status,:payload,"
                f":create_user_id,{NOW})"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CQ_HISTORY SET STATUS=:status,PAYLOAD=:payload "
                "WHERE VALIDATION_ID=:validation_id AND STATUS='running'"
            )
        return self._write(sql, params)
