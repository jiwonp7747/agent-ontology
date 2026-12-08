"""CQ와 질문별 검증 이력만 저장한다. 완료 이력은 덮어쓰지 않는다."""

import json
from contextlib import contextmanager

import oracledb

from app.db.database import get_connection_pool
from app.db.oracle_errors import translate_errors
from app.db.rows import all_mappings, one_mapping


@translate_errors
class OracleOntologyQuestionRepository:
    def __init__(self, pool=None, connection=None):
        self.pool, self.connection = pool, connection

    @contextmanager
    def transaction(self, question_id=None, *, lock_names=False):
        if self.connection is not None:
            # 서로 다른 행에 같은 문구를 등록·복원하는 경쟁을 막는다.
            if lock_names:
                with self.connection.cursor() as cursor:
                    cursor.execute("LOCK TABLE PJT_ONTOLOGY_CQ IN EXCLUSIVE MODE WAIT 10")
            if question_id:
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT QUESTION_ID FROM PJT_ONTOLOGY_CQ "
                        "WHERE QUESTION_ID=:question_id FOR UPDATE WAIT 10",
                        {"question_id": question_id},
                    )
                    cursor.fetchone()
            yield self
            return
        with (self.pool or get_connection_pool()).acquire() as connection:
            try:
                scoped = OracleOntologyQuestionRepository(connection=connection)
                with scoped.transaction(question_id, lock_names=lock_names):
                    yield scoped
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _read(self, sql, params, many=False):
        def run(connection):
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                rows = all_mappings(cursor) if many else one_mapping(cursor)
                if many:
                    return [json.loads(row["payload"]) for row in rows]
                return json.loads(rows["payload"]) if rows else None

        if self.connection is not None:
            return run(self.connection)
        with (self.pool or get_connection_pool()).acquire() as connection:
            return run(connection)

    def _write(self, sql, params):
        if self.connection is None:
            raise RuntimeError("CQ 쓰기는 transaction 안에서만 수행합니다")
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            cursor.execute(sql, params)
            return cursor.rowcount

    def insert_examples(self, question_id, method_id, examples, user_id, start=1):
        """판 하나에 예시를 EXAMPLE_NO start부터 넣는다. 질문 잠금 transaction 안에서만 쓴다."""
        if self.connection is None:
            raise RuntimeError("CQ 쓰기는 transaction 안에서만 수행합니다")
        if not examples:
            return
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            cursor.executemany(
                "INSERT INTO PJT_ONTOLOGY_CQ_EXAMPLE (METHOD_ID,EXAMPLE_NO,QUESTION_ID,PAYLOAD,"
                "CREATE_USER_ID,CREATE_DATETIME) VALUES (:method_id,:example_no,:question_id,"
                ":payload,:create_user_id,SYSTIMESTAMP)",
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
        """지난 판 하나를 보관한다. 행은 바꾸거나 지우지 않는다."""
        return self._write(
            "INSERT INTO PJT_ONTOLOGY_CQ_METHOD (METHOD_ID,QUESTION_ID,METHOD_NO,PAYLOAD,"
            "CREATE_USER_ID,CREATE_DATETIME) VALUES (:method_id,:question_id,:method_no,"
            ":payload,:create_user_id,SYSTIMESTAMP)",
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
            "SELECT PAYLOAD FROM (SELECT x.*, ROWNUM rn FROM (SELECT PAYLOAD FROM "
            "PJT_ONTOLOGY_CQ_METHOD WHERE QUESTION_ID=:question_id ORDER BY METHOD_NO DESC) x "
            "WHERE ROWNUM <= :last_row) WHERE rn > :skip_rows",
            {"question_id": question_id, "last_row": offset + limit, "skip_rows": offset},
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
            "SELECT PAYLOAD FROM (SELECT x.*, ROWNUM rn FROM (SELECT PAYLOAD FROM "
            "PJT_ONTOLOGY_CQ_EXAMPLE WHERE METHOD_ID=:method_id ORDER BY EXAMPLE_NO) x "
            "WHERE ROWNUM <= :last_row) WHERE rn > :skip_rows",
            {"method_id": method_id, "last_row": offset + limit, "skip_rows": offset},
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
            "last_row": offset + limit,
            "skip_rows": offset,
        }
        status_filter = ""
        if statuses:
            names = [f":status{index}" for index in range(len(statuses))]
            params.update({f"status{index}": value for index, value in enumerate(statuses)})
            status_filter = f"AND EXPLORATION_STATUS IN ({','.join(names)}) "
        return self._read(
            "SELECT PAYLOAD FROM (SELECT x.PAYLOAD,ROWNUM rn FROM ("
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ WHERE LOWER(QUESTION) LIKE :question "
            "ESCAPE '!' AND COALESCE(IS_DELETED,'N')=:deleted "
            + status_filter
            + "ORDER BY UPDATE_DATETIME DESC,QUESTION_ID) x "
            "WHERE ROWNUM <= :last_row) WHERE rn > :skip_rows",
            params,
            True,
        )

    def find_question(self, question):
        """같은 질문(공백·대소문자 무시)이 이미 있으면 그 행."""
        return self._read(
            "SELECT PAYLOAD FROM (SELECT PAYLOAD FROM PJT_ONTOLOGY_CQ "
            "WHERE REGEXP_REPLACE(LOWER(QUESTION),'\\s+',' ')=:question "
            "AND COALESCE(IS_DELETED,'N')='N' ORDER BY CREATE_DATETIME,QUESTION_ID) "
            "WHERE ROWNUM=1",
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
                ":create_user_id,SYSTIMESTAMP,"
                ":update_user_id,SYSTIMESTAMP)"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CQ SET QUESTION=:question,REVISION=:revision,"
                "IS_DELETED=:deleted,EXPLORATION_STATUS=:exploration_status,PAYLOAD=:payload,"
                "UPDATE_USER_ID=:update_user_id,UPDATE_DATETIME=SYSTIMESTAMP "
                "WHERE QUESTION_ID=:question_id"
            )
        self._write(sql, params)

    def list_history(self, question_id, limit, offset=0, completed_only=False):
        return self._read(
            "SELECT PAYLOAD FROM (SELECT x.PAYLOAD,ROWNUM rn FROM (SELECT PAYLOAD "
            "FROM PJT_ONTOLOGY_CQ_HISTORY WHERE QUESTION_ID=:question_id "
            + ("AND STATUS='completed' " if completed_only else "")
            + "ORDER BY CREATE_DATETIME DESC,VALIDATION_ID) x WHERE ROWNUM <= :last_row) "
            "WHERE rn > :skip_rows",
            {"question_id": question_id, "last_row": offset + limit, "skip_rows": offset},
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
                ":create_user_id,SYSTIMESTAMP)"
            )
        else:
            sql = (
                "UPDATE PJT_ONTOLOGY_CQ_HISTORY SET STATUS=:status,PAYLOAD=:payload "
                "WHERE VALIDATION_ID=:validation_id AND STATUS='running'"
            )
        return self._write(sql, params)
