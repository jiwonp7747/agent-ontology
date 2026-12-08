"""접속 성공과 필수 스키마 준비를 구분한다. DDL은 실행하지 않는다.

그래프 전체를 메모리에 올리지 않는다(AGENT-402). 트리플 500만 건에서도 준비 확인은
테이블·컬럼·인덱스 조회만 한다. 저장 그래프 형식 오류는 그 행을 읽는 조회가 알린다.
"""

import asyncio
from pathlib import Path

from app.config.settings import get_settings
from app.db.database import run_db
from app.db.sqlite.migrate import DB_FILE, VERSION_TABLE, connect, load_migrations

# sql/lite/L1-ontology-lite.sql 전체 설치 + L9(0.2.0 RDF 행 모델) + L10(목록 인덱스).
# 0.1.2 schema는 L4, 0.1.4 schema는 L5, 0.1.7 이하 schema는 L7, 0.1.x schema는 L9,
# 0.2.2 이하 schema는 L10을 추가 적용한다.
TABLES = (
    "PJT_DATASOURCE",
    "PJT_ONTOLOGY_OBJECT_TYPE",
    "PJT_ONTOLOGY_PROPERTY",
    "PJT_ONTOLOGY_LINK",
    "PJT_ONTOLOGY_ACTION_TYPE",
    "PJT_ONTOLOGY_REVISION",
    "PJT_ONTOLOGY_CHANGE",
    "PJT_ONTOLOGY_RDF_TRIPLE",
    "PJT_ONTOLOGY_RDF_SOURCE",
    "PJT_ONTOLOGY_RDF_TRIPLE_SRC",
    "PJT_ONTOLOGY_CQ",
    "PJT_ONTOLOGY_CQ_HISTORY",
    # RDF 행 이력·정의서(RDF 변경 묶음): sql/lite/L9-ontology-rdf-rows.sql
    "PJT_ONTOLOGY_RDF_TRIPLE_HIST",
    "PJT_ONTOLOGY_RDF_DEFINITION",
    "PJT_ONTOLOGY_RDF_DEF_ITEM",
    "PJT_ONTOLOGY_RDF_DEF_REV",
    # 승인 추론 결과의 세션 임시 표: sql/lite/L13-ontology-rdf-infer-stage.sql(AGENT-402)
    "PJT_ONTOLOGY_RDF_INFER_STAGE",
    # 메타데이터 → RDF 동기화 대기 표시: sql/lite/L12-ontology-rdf-sync-pending.sql(AGENT-401)
    "PJT_ONTOLOGY_RDF_SYNC_PENDING",
    # CQ 재현 방법의 지난 판·실행 예시: sql/lite/L14-ontology-cq-method.sql(AGENT-462)
    "PJT_ONTOLOGY_CQ_METHOD",
    "PJT_ONTOLOGY_CQ_EXAMPLE",
)

# lite 컬럼이 없으면 앱이 저장 시점에 실패하므로 테이블과 함께 확인한다.
COLUMNS = {
    "PJT_ONTOLOGY_RDF_TRIPLE": "TRIPLE_ID, TRIPLE_HASH, SUBJECT_IRI, SUBJECT_HASH, "
    "PREDICATE_IRI, PREDICATE_HASH, OBJECT_TERM, OBJECT_IRI_HASH, KIND, "
    "IS_INFERRED, IS_DELETED, GRAPH_VERSION, OBJECT_NAME_KEY",
    "PJT_ONTOLOGY_CQ": "QUESTION_ID, QUESTION, REVISION, IS_DELETED, EXPLORATION_STATUS, PAYLOAD",
    "PJT_ONTOLOGY_CQ_HISTORY": "VALIDATION_ID, QUESTION_ID, EXECUTION_ID, STATUS, PAYLOAD",
    "PJT_ONTOLOGY_RDF_SOURCE": "SOURCE_ID, TITLE, TITLE_KEY, REGISTER_REQUEST_ID, REGISTER_DIGEST, "
    "SOURCE_TYPE, SOURCE_REF",
    "PJT_ONTOLOGY_RDF_TRIPLE_HIST": "HIST_ID, TRIPLE_ID, GRAPH_VERSION, ACTION, SNAPSHOT, "
    "DEFINITION_ID, CHANGE_ID, CREATE_USER_ID, CREATE_DATETIME",
    "PJT_ONTOLOGY_RDF_DEFINITION": "DEFINITION_ID, TITLE, STATUS, SOURCE_TYPE, SOURCE_REF, "
    "REVISION, BASE_GRAPH_VERSION, APPLIED_GRAPH_VERSION, CHANGE_ID, CREATE_USER_ID, "
    "CREATE_DATETIME, UPDATE_USER_ID, UPDATE_DATETIME",
    "PJT_ONTOLOGY_RDF_DEF_ITEM": "ITEM_ID, DEFINITION_ID, SEQ_NO, ACTION, KIND, TRIPLE_ID, "
    "SUBJECT_IRI, PREDICATE_IRI, OBJECT_TERM, BASE_HASH",
    "PJT_ONTOLOGY_RDF_DEF_REV": "DEFINITION_ID, REVISION, SNAPSHOT, CREATE_USER_ID, "
    "CREATE_DATETIME",
    "PJT_ONTOLOGY_RDF_TRIPLE_SRC": "TRIPLE_ID, SOURCE_ID, IS_DELETED",
    "PJT_ONTOLOGY_OBJECT_TYPE": "IS_VISIBLE, QUERY_CONSTRAINT",
    "PJT_ONTOLOGY_PROPERTY": "IS_VISIBLE, DESCRIPTION",
    "PJT_ONTOLOGY_LINK": "DESCRIPTION, IS_DELETED, VIA_KEYS",
    "PJT_ONTOLOGY_RDF_SYNC_PENDING": "PENDING_ID, SOURCE_REF, CREATE_DATETIME",
    "PJT_ONTOLOGY_CQ_METHOD": "METHOD_ID, QUESTION_ID, METHOD_NO, PAYLOAD",
    "PJT_ONTOLOGY_CQ_EXAMPLE": "METHOD_ID, EXAMPLE_NO, QUESTION_ID, PAYLOAD",
}


# 트리플·출처 목록이 인덱스 범위만 읽도록 하는 인덱스: sql/lite/L10-ontology-rdf-listing.sql.
# 없으면 목록·건수가 테이블 전체를 읽으므로 준비되지 않은 것으로 본다.
INDEXES = (
    "IX_PORDFTRIPLE_LIST",
    "IX_PORDFTRIPLE_DELETED",
    "IX_PORDFTRIPLE_SUBJ",
    "IX_PORDFTRIPLE_PRED",
    "IX_PORDFTRIPLE_OBJ",
    "IX_PORDFSOURCE_TITLE",
    # 어휘 이름 부분 일치: sql/lite/L11-ontology-rdf-name-key.sql(AGENT-403).
    "IX_PORDFTRIPLE_NAMEKEY",
)


# SQLite에는 전역 임시 표가 없다. 승인 연결이 TEMP 표를 연결마다 만든다.
SQLITE_TABLES = tuple(table for table in TABLES if table != "PJT_ONTOLOGY_RDF_INFER_STAGE")


class MissingIndexError(RuntimeError):
    pass


class SchemaVersionError(RuntimeError):
    pass


def check_sqlite_database(path):
    expected = len(load_migrations())
    connection = connect(path)
    try:
        for table in SQLITE_TABLES:
            connection.execute(f"SELECT {COLUMNS.get(table, '1')} FROM {table} WHERE 1=0")
        found = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='index' AND name IN ("
            + ",".join("?" for _ in INDEXES)
            + ")",
            INDEXES,
        ).fetchall()
        missing = set(INDEXES) - {row[0] for row in found}
        if missing:
            raise MissingIndexError("필수 인덱스가 없습니다: " + ",".join(sorted(missing)))
        version = connection.execute(f"SELECT MAX(VERSION) FROM {VERSION_TABLE}").fetchone()[0]
        if version != expected:
            raise SchemaVersionError(f"스키마 버전 {version}, 기대 {expected}")
    finally:
        connection.close()


async def check_ontology_database(settings=None):
    settings = settings or get_settings()
    if settings.store_backend == "sqlite":
        await asyncio.to_thread(check_sqlite_database, Path(settings.ontology_data_dir) / DB_FILE)
        return

    def check(connection):
        with connection.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"SELECT {COLUMNS.get(table, '1')} FROM {table} WHERE 1=0")
            cursor.execute(
                "SELECT INDEX_NAME FROM USER_INDEXES WHERE INDEX_NAME IN ("
                + ",".join(f"'{name}'" for name in INDEXES)
                + ")"
            )
            missing = set(INDEXES) - {row[0] for row in cursor.fetchall()}
            if missing:
                raise MissingIndexError("필수 인덱스가 없습니다: " + ",".join(sorted(missing)))

    await run_db(check)
