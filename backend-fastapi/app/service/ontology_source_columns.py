"""등록된 연결로 원본 DB의 카탈로그에서 컬럼 정보를 읽는다(읽기 전용, 데이터 행은 읽지 않는다)."""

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
from app.service.ontology_source_tables import ORACLE_SYSTEM_SCHEMA_SQL
from app.service.ontology_tool_resolve import resolve_connection

# 외부 카탈로그 한 번에 돌려줄 컬럼 수. 넘으면 잘렸다고 표시한다.
MAX_COLUMNS = 500

_ORACLE_SQL = (
    "SELECT c.COLUMN_ID AS POSITION, c.COLUMN_NAME, c.DATA_TYPE, c.DATA_PRECISION, c.DATA_SCALE, "
    "c.NULLABLE, "
    "(SELECT MIN(cc.POSITION) FROM ALL_CONSTRAINTS k JOIN ALL_CONS_COLUMNS cc "
    "ON cc.OWNER = k.OWNER AND cc.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
    "AND cc.TABLE_NAME = k.TABLE_NAME "
    "WHERE k.CONSTRAINT_TYPE = 'P' AND k.OWNER = c.OWNER AND k.TABLE_NAME = c.TABLE_NAME "
    "AND cc.COLUMN_NAME = c.COLUMN_NAME) AS PK_POSITION "
    "FROM ALL_TAB_COLUMNS c WHERE c.OWNER = :owner AND c.TABLE_NAME = :tbl "
    "ORDER BY c.COLUMN_ID"
)
# SQream 카탈로그는 PK를 강제하지 않는다(PK 정보 없음). 이 질의는 실제 SQream에서 검증하지 못했다.
_SQREAM_SQL = (
    "SELECT column_id AS position, column_name, type_name FROM sqream_catalog.columns "
    "WHERE schema_name = ? AND table_name = ? ORDER BY column_id"
)

_SQREAM_TYPES = {
    "string": {"text", "varchar", "nvarchar"},
    "integer": {"tinyint", "smallint", "int", "integer", "bigint"},
    "decimal": {"real", "float", "double", "numeric"},
    "boolean": {"bool", "boolean"},
    "date": {"date"},
    "datetime": {"datetime", "timestamp"},
}


def _oracle_type(row):
    kind = (row.get("DATA_TYPE") or "").upper()
    scale = row.get("DATA_SCALE")
    if kind in {"VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "CLOB", "NCLOB", "VARCHAR"}:
        return "string", None
    if kind in {"INTEGER", "INT", "SMALLINT"}:
        return "integer", None
    if kind == "NUMBER":
        # 정밀도·scale이 없는 NUMBER와 scale > 0은 소수, scale 0은 정수로 본다.
        return ("integer" if scale == 0 else "decimal"), None
    if kind in {"FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE"}:
        return "decimal", None
    if kind == "DATE":
        return "datetime", (
            "Oracle DATE는 시각을 가진다. 시각이 모두 00:00:00이면 date로 등록할 수 있다. "
            "PK·관계 연결 속성이면 시각이 하나라도 있을 때 datetime으로 등록한다"
        )
    if kind.startswith("TIMESTAMP"):
        if "TIME ZONE" in kind:
            return "datetime", "시간대가 있는 TIMESTAMP는 PK로 등록하지 않는다"
        return "datetime", None
    return None, "표에 없는 자료형이다. 추측하지 말고 등록에서 빼고 자료형 확인 필요로 알린다"


def _sqream_type(row):
    kind = (row.get("TYPE_NAME") or row.get("type_name") or "").lower()
    for data_type, names in _SQREAM_TYPES.items():
        if kind in names:
            return data_type, None
    return None, "표에 없는 자료형이다. 추측하지 말고 등록에서 빼고 자료형 확인 필요로 알린다"


def _upper(row):
    return {str(key).upper(): value for key, value in row.items()}


def read_source_columns(service, connection, schema, table, limit=MAX_COLUMNS):
    """연결(ID 또는 apiName)·스키마·테이블의 컬럼 목록. 물리 이름은 카탈로그 값 그대로다."""
    listed = resolve_connection(service.data_sources.list_connections(), connection)
    record = service.data_sources.get_connection(listed["id"]) or listed
    db_type = record.get("db_type")
    if db_type not in {"oracle", "sqream"}:
        raise OntologyInputError(f"지원하지 않는 db_type의 연결입니다: {db_type}")
    try:
        schema = validate_identifier(schema, "schema")
        table = validate_identifier(table, "table")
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
    # 이름은 그대로 찾고, 없으면 Oracle 카탈로그의 관례(대문자)로 한 번 더 찾는다.
    candidates = [(schema, table)]
    if db_type == "oracle" and (schema.upper(), table.upper()) != (schema, table):
        candidates.append((schema.upper(), table.upper()))
    rows, matched = [], None

    def run(plan):
        try:
            return fetch_rows(record, plan, service.credential_key, timeout_s=timeout_s)
        except DatasourceConfigError as error:
            raise OntologyMetadataError(f"연결 {record['api_name']}: {error}") from error
        except DatasourceTimeoutError as error:
            raise OntologyQueryTimeoutError(error.timeout_s) from error
        except DatasourceQueryError as error:
            reason = error.reason or "데이터 소스 조회 실패"
            raise OntologyDatasourceError(f"연결 {record['api_name']}: {reason}") from error

    if db_type == "oracle":
        # 테이블 목록과 같은 정책: 시스템 스키마는 직접 지정해도 읽지 않는다.
        for owner in dict.fromkeys(owner for owner, _ in candidates):
            hit = run(SelectPlan(ORACLE_SYSTEM_SCHEMA_SQL, {"owner": owner}, 1))
            if hit and int({str(k).upper(): v for k, v in hit[0].items()}.get("N") or 0):
                raise OntologyInputError(
                    f"스키마 {owner}는 데이터베이스 시스템 스키마라 컬럼을 읽지 않습니다"
                )
    for owner, name in candidates:
        if db_type == "oracle":
            plan = SelectPlan(_ORACLE_SQL, {"owner": owner, "tbl": name}, MAX_COLUMNS + 1)
        else:
            plan = SelectPlan(_SQREAM_SQL, (owner, name), MAX_COLUMNS + 1)
        rows = run(plan)
        if rows:
            matched = (owner, name)
            break
    if not rows:
        raise OntologyInputError(
            f"연결 {record['api_name']}의 카탈로그에서 {schema}.{table}의 컬럼이 보이지 않습니다. "
            "스키마·테이블 이름(대소문자), 연결 계정의 조회 권한(카탈로그에는 접근 가능한 "
            "객체만 보입니다)을 확인하세요"
        )
    columns, pk = [], []
    # PK는 표시 개수(limit)와 무관하게 읽은 전체 컬럼(최대 500개)에서 구한다.
    for raw in rows[:MAX_COLUMNS]:
        row = _upper(raw)
        suggested, note = _oracle_type(row) if db_type == "oracle" else _sqream_type(row)
        pk_position = row.get("PK_POSITION")
        item = {
            "position": int(row["POSITION"]),
            "name": row["COLUMN_NAME"],
            "sourceType": (row.get("DATA_TYPE") or row.get("TYPE_NAME")),
            "nullable": row.get("NULLABLE") == "Y" if "NULLABLE" in row else None,
            "isPrimaryKey": pk_position is not None,
            "suggestedDataType": suggested,
        }
        if row.get("DATA_PRECISION") is not None or row.get("DATA_SCALE") is not None:
            precision, scale = row.get("DATA_PRECISION"), row.get("DATA_SCALE")
            item["precision"] = None if precision is None else int(precision)
            item["scale"] = None if scale is None else int(scale)
        if note:
            item["note"] = note
        if len(columns) < limit:
            columns.append(item)
        if pk_position is not None:
            pk.append((int(pk_position), row["COLUMN_NAME"]))
    result = {
        "connection": {"id": record["id"], "apiName": record["api_name"], "dbType": db_type},
        "schema": matched[0],
        "table": matched[1],
        "columns": columns,
        "primaryKey": [name for _, name in sorted(pk)],
        "compositePrimaryKey": len(pk) > 1,
        "truncated": len(rows) > limit,
    }
    if len(rows) > MAX_COLUMNS:
        # 500개를 넘는 표는 PK가 뒤쪽에 있을 수 있어 PK 정보를 확정하지 않는다.
        result["primaryKeyComplete"] = False
        result["note"] = "컬럼이 500개를 넘어 PK 정보가 불완전할 수 있다"
    if db_type == "sqream":
        result["note"] = "SQream 카탈로그에는 PK 정보가 없다(isPrimaryKey는 항상 false)"
    elif not pk and len(rows) <= MAX_COLUMNS:
        result["note"] = "PK 제약이 없다(뷰이거나 PK가 정의되지 않은 테이블)"
    return result
