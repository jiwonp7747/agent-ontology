"""등록된 연결로 원본 DB 카탈로그에서 스키마·테이블 이름을 읽는다(읽기 전용, 행은 읽지 않는다).

타입 등록 때 스키마·테이블을 손으로 입력하는 대신 고르게 하기 위한 목록이다(AGENT-345). 연결 계정이
접근할 수 있는 객체만 카탈로그에 보이므로 목록은 그 범위다. 개수 상한·이름 검색·시간 제한을 둔다.
"""

from app.config.settings import get_settings
from app.db.datasource import (
    DatasourceConfigError,
    DatasourceQueryError,
    DatasourceTimeoutError,
    SelectPlan,
    fetch_rows,
)
from app.db.ontology_datasource import validate_identifier
from app.service.ontology_service import (
    OntologyCredentialKeyError,
    OntologyDatasourceError,
    OntologyInputError,
    OntologyMetadataError,
    OntologyQueryTimeoutError,
)
from app.service.ontology_tool_resolve import resolve_connection

# 한 번에 돌려줄 최대 개수. 넘으면 truncated로 알리고 검색어로 좁히게 한다.
MAX_TABLES = 200

# Oracle 12.2+의 ORACLE_MAINTAINED로 시스템 스키마(SYS 등)를 뺀다.
# 이 컬럼이 없는 이전 버전은 질의가 실패한다.
_ORACLE_SCHEMAS = (
    "SELECT OWNER AS SCHEMA_NAME, COUNT(*) AS TABLE_COUNT FROM ALL_OBJECTS "
    "WHERE OBJECT_TYPE IN ('TABLE', 'VIEW') AND ORACLE_MAINTAINED = 'N' {where}"
    "GROUP BY OWNER ORDER BY OWNER"
)
_ORACLE_SCHEMA_LIKE = "AND UPPER(OWNER) LIKE :pattern ESCAPE '\\' "
# 시스템 스키마는 목록에서 빼는 것과 같이 직접 지정해도 읽지 않는다.
ORACLE_SYSTEM_SCHEMA_SQL = (
    "SELECT COUNT(*) AS N FROM ALL_USERS WHERE USERNAME = :owner AND ORACLE_MAINTAINED = 'Y'"
)
_ORACLE_TABLES = (
    "SELECT o.OBJECT_NAME AS TABLE_NAME, o.OBJECT_TYPE AS KIND, t.NUM_ROWS AS NUM_ROWS "
    "FROM ALL_OBJECTS o LEFT JOIN ALL_TABLES t "
    "ON t.OWNER = o.OWNER AND t.TABLE_NAME = o.OBJECT_NAME "
    "WHERE o.OWNER = :owner AND o.OBJECT_TYPE IN ('TABLE', 'VIEW') {where}"
    "ORDER BY o.OBJECT_NAME"
)
_ORACLE_LIKE = "AND UPPER(o.OBJECT_NAME) LIKE :pattern ESCAPE '\\' "
# SQream 카탈로그 질의는 실제 SQream에서 검증하지 못했다.
_SQREAM_SCHEMAS = (
    "SELECT schema_name AS schema_name FROM sqream_catalog.schemas {where}ORDER BY schema_name"
)
_SQREAM_SCHEMA_LIKE = "WHERE UPPER(schema_name) LIKE ? "
_SQREAM_TABLES = (
    "SELECT table_name AS table_name FROM sqream_catalog.tables "
    "WHERE schema_name = ? {where}ORDER BY table_name"
)
_SQREAM_TABLE_LIKE = "AND UPPER(table_name) LIKE ? "


def _upper(row):
    return {str(key).upper(): value for key, value in row.items()}


def _like_pattern(query):
    escaped = query.strip().upper().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fetch(record, plan, service, timeout_s):
    try:
        return fetch_rows(record, plan, service.credential_key, timeout_s=timeout_s)
    except DatasourceConfigError as error:
        raise OntologyMetadataError(f"연결 {record['api_name']}: {error}") from error
    except DatasourceTimeoutError as error:
        raise OntologyQueryTimeoutError(error.timeout_s) from error
    except DatasourceQueryError as error:
        reason = error.reason or "데이터 소스 조회 실패"
        raise OntologyDatasourceError(f"연결 {record['api_name']}: {reason}") from error


def read_source_tables(service, connection, schema=None, query=None, limit=100):
    """schema가 없으면 접근 가능한 스키마 목록, 있으면 그 스키마의 테이블·뷰 목록."""
    listed = resolve_connection(service.data_sources.list_connections(), connection)
    record = service.data_sources.get_connection(listed["id"]) or listed
    db_type = record.get("db_type")
    if db_type not in {"oracle", "sqream"}:
        raise OntologyInputError(f"지원하지 않는 db_type의 연결입니다: {db_type}")
    try:
        schema = validate_identifier(schema, "schema") if schema else None
    except ValueError as error:
        raise OntologyInputError(str(error)) from error
    if not service.credential_key:
        raise OntologyCredentialKeyError("DATASOURCE_CREDENTIAL_KEY가 설정되지 않았습니다")
    settings = get_settings()
    timeout_s = (
        settings.sqream_query_timeout_seconds
        if db_type == "sqream"
        else settings.datasource_query_timeout_seconds
    )
    conn = {"id": record["id"], "apiName": record["api_name"], "dbType": db_type}
    needle = (query or "").strip()

    # 검색어는 SQL 조건으로 건다(목록을 먼저 자른 뒤 거르면 뒤쪽 이름이 검색에서 빠지고
    # truncated도 잘못 표시된다). SQream은 LIKE의 이스케이프 지원을 확인하지 못해 와일드카드
    # 문자가 든 검색어만 가져온 목록에서 거르고, 한도에 걸리면 truncated로 알린다.
    sql_filter = bool(needle) and not (db_type == "sqream" and any(c in needle for c in "%_\\"))
    if schema is None:
        if db_type == "oracle":
            sql = _ORACLE_SCHEMAS.format(where=_ORACLE_SCHEMA_LIKE if needle else "")
            params = {"pattern": _like_pattern(needle)} if needle else {}
        else:
            sql = _SQREAM_SCHEMAS.format(where=_SQREAM_SCHEMA_LIKE if sql_filter else "")
            params = (f"%{needle.upper()}%",) if sql_filter else ()
        rows = _fetch(record, SelectPlan(sql, params, MAX_TABLES + 1), service, timeout_s)
        items = []
        for raw in rows:
            row = _upper(raw)
            item = {"name": row["SCHEMA_NAME"]}
            if row.get("TABLE_COUNT") is not None:
                item["tableCount"] = int(row["TABLE_COUNT"])
            if not needle or sql_filter or needle.upper() in str(item["name"]).upper():
                items.append(item)
        truncated = len(items) > limit or len(rows) > MAX_TABLES
        return {"connection": conn, "schemas": items[:limit], "truncated": truncated}

    # 이름은 그대로 찾고, 없으면 Oracle 카탈로그의 관례(대문자)로 한 번 더 찾는다.
    candidates = [schema]
    if db_type == "oracle" and schema.upper() != schema:
        candidates.append(schema.upper())
    if db_type == "oracle":
        for owner in candidates:
            plan = SelectPlan(ORACLE_SYSTEM_SCHEMA_SQL, {"owner": owner}, 1)
            hit = _fetch(record, plan, service, timeout_s)
            if hit and int(_upper(hit[0]).get("N") or 0):
                raise OntologyInputError(
                    f"스키마 {owner}는 데이터베이스 시스템 스키마라 목록을 읽지 않습니다"
                )
    rows, matched = [], schema
    for owner in candidates:
        if db_type == "oracle":
            sql = _ORACLE_TABLES.format(where=_ORACLE_LIKE if needle else "")
            params = {"owner": owner, **({"pattern": _like_pattern(needle)} if needle else {})}
        else:
            sql = _SQREAM_TABLES.format(where=_SQREAM_TABLE_LIKE if sql_filter else "")
            params = (owner, f"%{needle.upper()}%") if sql_filter else (owner,)
        rows = _fetch(record, SelectPlan(sql, params, MAX_TABLES + 1), service, timeout_s)
        matched = owner
        if rows:
            break
    tables = []
    for raw in rows:
        row = _upper(raw)
        name = row["TABLE_NAME"]
        if (
            db_type == "sqream"
            and needle
            and not sql_filter
            and needle.upper() not in str(name).upper()
        ):
            continue
        item = {"name": name, "kind": str(row.get("KIND") or "TABLE").lower()}
        if row.get("NUM_ROWS") is not None:
            # 통계 기준 추정값이다(최신이 아닐 수 있음). 큰 표 판단의 참고로만 쓴다.
            item["rowCountEstimate"] = int(row["NUM_ROWS"])
        tables.append(item)
    if not tables and not needle:
        raise OntologyInputError(
            f"연결 {record['api_name']}의 카탈로그에서 스키마 {schema}의 테이블이 보이지 않습니다. "
            "스키마 이름(대소문자)과 연결 계정의 조회 권한(카탈로그에는 접근 가능한 객체만 "
            "보입니다)을 확인하세요"
        )
    result = {
        "connection": conn,
        "schema": matched,
        "tables": tables[:limit],
        "truncated": len(tables) > limit or len(rows) > MAX_TABLES,
    }
    if db_type == "sqream":
        result["note"] = "SQream 목록 질의는 실제 SQream에서 검증하지 못했다(행 수 추정값 없음)"
    return result
