"""제안과 대상 변경을 한 연결에서 확정하는 Oracle 저장소."""

import json
from contextlib import contextmanager

import oracledb

from app.db.database import get_connection_pool
from app.db.ontology_rdf_triple_repository import discard, unusable
from app.db.oracle_errors import translate_errors
from app.db.rows import all_mappings, one_mapping


@translate_errors
class OracleOntologyChangeRepository:
    def __init__(self, pool=None, connection=None):
        self.pool, self.connection = pool, connection

    @contextmanager
    def transaction(self, change_id=None, control=None, rdf_lock=False):
        pool = self.pool or get_connection_pool()
        with pool.acquire() as connection:
            old_timeout = getattr(connection, "call_timeout", 0)
            try:
                if control is not None:
                    connection.call_timeout = control.remaining_ms()
                with connection.cursor() as cursor:
                    if rdf_lock:
                        from app.service.ontology_common import DefinitionError

                        try:
                            cursor.execute(
                                "LOCK TABLE PJT_ONTOLOGY_RDF_TRIPLE IN EXCLUSIVE MODE WAIT 5"
                            )
                        except oracledb.DatabaseError as error:
                            if getattr(error.args[0], "code", None) in {54, 30006}:
                                raise DefinitionError(
                                    409, "RDF_GRAPH_BUSY", "다른 RDF 승인을 기다리고 있습니다"
                                ) from None
                            raise
                        if control is not None:
                            control.check()
                    if change_id:
                        cursor.execute(
                            "SELECT CHANGE_ID FROM PJT_ONTOLOGY_CHANGE "
                            "WHERE CHANGE_ID=:change_id FOR UPDATE WAIT 10",
                            {"change_id": change_id},
                        )
                        cursor.fetchone()
                    else:
                        # 제안 생성의 동일 요청 경쟁을 직렬화한다. 대상 데이터는 변경하지 않는다.
                        cursor.execute("LOCK TABLE PJT_ONTOLOGY_CHANGE IN EXCLUSIVE MODE WAIT 10")
                scoped = OracleOntologyChangeRepository(connection=connection)
                scoped.control = control
                yield scoped
                if control is not None:
                    connection.call_timeout = control.remaining_ms()
                    control.enter_commit()
                connection.commit()
            except BaseException:
                # RDF 저장소가 시간 초과로 표시한 연결은 rollback하지 않는다(DPY-5000이 원래
                # 오류를 가린다). 아래에서 풀에서 버린다.
                if not unusable(connection) and connection.is_healthy():
                    connection.rollback()
                raise
            finally:
                if unusable(connection):
                    discard(pool, connection)
                # Thin의 연결 단절 후 timeout setter는 네이티브 transport를 참조한다.
                elif connection.is_healthy():
                    connection.call_timeout = old_timeout

    def _read(self, sql, params, many=False, control=None):
        def run(connection):
            active_control = control or getattr(self, "control", None)
            if active_control is not None:
                connection.call_timeout = active_control.remaining_ms()
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                if active_control is not None:
                    active_control.check()
                rows = all_mappings(cursor) if many else one_mapping(cursor)
                if active_control is not None:
                    active_control.check()
                if many:
                    return [json.loads(row["payload"]) for row in rows]
                return json.loads(rows["payload"]) if rows else None

        if self.connection is not None:
            return run(self.connection)
        with (self.pool or get_connection_pool()).acquire() as connection:
            old_timeout = getattr(connection, "call_timeout", 0)
            try:
                return run(connection)
            finally:
                if connection.is_healthy():
                    connection.call_timeout = old_timeout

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
        # 작업 종류는 PAYLOAD에만 있어 JSON_VALUE로 거른다(인덱스 없음, 관리 화면 수동 조회 전용).
        # 상태를 함께 주면 IX_POCHANGE_STATUS 범위 안에서 거르고, 상태가 없으면 전체를 훑는다.
        return self._read(
            "SELECT PAYLOAD FROM (SELECT x.PAYLOAD,ROWNUM rn FROM ("
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE "
            "WHERE (:status IS NULL OR STATUS=:status) "
            "AND (:operation IS NULL OR JSON_VALUE(PAYLOAD,'$.operation')=:operation) "
            "ORDER BY CREATE_DATETIME DESC,CHANGE_ID) x WHERE ROWNUM <= :last_row) "
            "WHERE rn > :skip_rows",
            {
                "status": status,
                "operation": operation,
                "last_row": limit + offset,
                "skip_rows": offset,
            },
            True,
        )

    def save(self, value, create=False):
        if self.connection is None:
            raise RuntimeError("변경 목록 쓰기는 transaction 안에서만 수행합니다")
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
                "(:change_id,:status,:request_id,:payload,:create_user_id,SYSTIMESTAMP,"
                ":update_user_id,SYSTIMESTAMP)"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CHANGE SET STATUS=:status,PAYLOAD=:payload,"
                "UPDATE_USER_ID=:update_user_id,UPDATE_DATETIME=SYSTIMESTAMP "
                "WHERE CHANGE_ID=:change_id"
            )
        if getattr(self, "control", None) is not None:
            self.connection.call_timeout = self.control.remaining_ms()
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            cursor.execute(sql, params)
