"""메타데이터 저장소의 공통 컬럼 변환과 PK 기반 upsert."""

import json
from typing import Any

import oracledb

_BOOL_COLUMNS = {
    "edits_enabled",
    "required",
    "is_title",
    "is_primary_key",
    "is_deleted",
    "is_visible",
}
_JSON_COLUMNS = {"parameter_schema", "via_keys"}
_CLOB_COLUMNS = ("description", "parameter_schema", "query_constraint", "via_keys")
# maxLimit(최대 행 수)은 폐지했다(AGENT-515). 저장된 값은 모르는 키처럼 보관해 그대로 다시 쓴다.
_CONSTRAINT_KEYS = ("range", "hops", "guide", "rangeCondition")
# 범위 조건 상태. 키가 없는 기존 값은 읽을 때 범위 속성 유무로 해석한다(range_condition).
RANGE_CONDITIONS = ("unconfirmed", "not_needed", "optional", "required")

# 레코드 키(API·MCP·revision 스냅샷 계약)는 유지하고 이름이 다른 lite DB 컬럼만 대응시킨다.
DB_COLUMNS = {
    "PJT_DATASOURCE": {"id": "DATASOURCE_ID"},
    "PJT_ONTOLOGY_OBJECT_TYPE": {
        "id": "OBJECT_TYPE_ID",
        "datasource_connection_id": "DATASOURCE_ID",
    },
    "PJT_ONTOLOGY_PROPERTY": {"id": "PROPERTY_ID"},
    "PJT_ONTOLOGY_LINK": {"id": "LINK_ID"},
    "PJT_ONTOLOGY_ACTION_TYPE": {"id": "ACTION_TYPE_ID"},
}


def select_list(table: str, columns: tuple[str, ...]) -> str:
    """DB 컬럼을 레코드 키 이름으로 alias한 SELECT 목록."""
    renamed = DB_COLUMNS[table]
    return ", ".join(f"{renamed[c]} AS {c.upper()}" if c in renamed else c.upper() for c in columns)


def _to_db(record: dict[str, Any], columns: tuple[str, ...]) -> dict[str, Any]:
    binds: dict[str, Any] = {}
    for column in columns:
        value = record.get(column)
        if column == "query_constraint" and record.get("query_constraint_error"):
            # 해석하지 못한 값은 다른 변경으로 저장될 때 그대로 둔다. 조회 제약을 새로 설정하면
            # 교체된다.
            value = record.get("query_constraint_raw")
        elif column == "query_constraint":
            # 레코드의 키들을 DB 컬럼 하나(JSON)로 묶는다. 제약이 없으면 NULL이다.
            # 이 버전이 모르는 키는 읽을 때 보관해 둔 것을 그대로 다시 쓴다. 이전 버전이 보관한
            # 판(예: 복원 대상)에 이 버전이 아는 키가 남아 있으면 레코드 값만 쓴다.
            extra = record.get("query_constraint_extra") or {}
            constraint = {k: v for k, v in extra.items() if k not in _CONSTRAINT_KEYS}
            if record.get("query_range_property_id"):
                constraint["range"] = {
                    "propertyId": record["query_range_property_id"],
                    "maxDays": record.get("query_max_range_days"),
                }
            if record.get("query_max_hops") is not None:
                constraint["hops"] = record["query_max_hops"]
            if record.get("query_guide"):
                constraint["guide"] = record["query_guide"]
            if record.get("query_range_condition"):
                constraint["rangeCondition"] = record["query_range_condition"]
            value = json.dumps(constraint, ensure_ascii=False) if constraint else None
        elif column == "is_visible":
            # 키가 없는 기존 record는 표시로 저장한다(기본값 Y와 같게).
            value = "N" if value is False else "Y"
        elif column in _BOOL_COLUMNS:
            value = "Y" if value else "N"
        elif column in _JSON_COLUMNS and value is not None and not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        binds[column] = value
    return binds


def _int_in(value: Any, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _constraint_problem(constraint: Any) -> str | None:
    """저장된 QUERY_CONSTRAINT가 이 버전이 쓰는 형식인지 본다. 문제가 없으면 None."""
    if not isinstance(constraint, dict):
        return "JSON 객체가 아닙니다"
    limits = constraint.get("range")
    if limits is not None and not (
        isinstance(limits, dict)
        and isinstance(limits.get("propertyId"), str)
        and limits["propertyId"]
        and _int_in(limits.get("maxDays"), 1, 3660)
    ):
        return "range는 propertyId(문자열)와 maxDays(1~3660 정수)가 있어야 합니다"
    if constraint.get("hops") is not None and not _int_in(constraint["hops"], 0, 1):
        return "hops는 0 또는 1이어야 합니다"
    if constraint.get("guide") is not None and not isinstance(constraint["guide"], str):
        return "guide는 문자열이어야 합니다"
    condition = constraint.get("rangeCondition")
    if condition is not None and condition not in RANGE_CONDITIONS:
        return "rangeCondition은 " + "·".join(RANGE_CONDITIONS) + " 중 하나여야 합니다"
    return None


def _from_db(row: dict[str, Any]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for column, value in row.items():
        if column == "query_constraint":
            constraint: Any = {}
            try:
                constraint = json.loads(value) if value else {}
                problem = _constraint_problem(constraint)
            except ValueError:
                problem = "JSON으로 읽을 수 없습니다"
            if problem:
                # 한 타입의 깨진 값이 타입 목록과 다른 타입을 막지 않게 예외 대신 표시만 남긴다.
                # 이 타입의 데이터 조회는 제약을 알 수 없어 거절한다(ontology_service).
                name = row.get("api_name") or row.get("id")
                record["query_constraint_error"] = (
                    f"객체 타입 {name}의 QUERY_CONSTRAINT 값이 올바르지 않습니다: {problem}. "
                    "조회 제약을 다시 설정하세요"
                )
                record["query_constraint_raw"] = value
                # 다른 키 때문에 깨졌어도 이 버전이 모르는 키(폐지한 maxLimit 등)는 보관해,
                # 제약을 새로 설정할 때 함께 다시 쓴다.
                kept = constraint if isinstance(constraint, dict) else {}
                constraint = {k: v for k, v in kept.items() if k not in _CONSTRAINT_KEYS}
            limits = constraint.get("range") or {}
            extra = {k: v for k, v in constraint.items() if k not in _CONSTRAINT_KEYS}
            if extra:
                record["query_constraint_extra"] = extra
            record["query_range_property_id"] = limits.get("propertyId")
            record["query_max_range_days"] = limits.get("maxDays")
            record["query_max_hops"] = constraint.get("hops")
            record["query_guide"] = constraint.get("guide")
            record["query_range_condition"] = constraint.get("rangeCondition")
            continue
        if column in _BOOL_COLUMNS:
            value = str(value or "").strip().upper() == "Y"
        elif column in _JSON_COLUMNS and isinstance(value, str) and value:
            value = json.loads(value)
        record[column] = value
    return record


def _upsert(cursor: Any, table: str, columns: tuple[str, ...], record: dict[str, Any]) -> None:
    binds = _to_db(record, columns)
    clobs = {column: oracledb.DB_TYPE_CLOB for column in columns if column in _CLOB_COLUMNS}
    if clobs:
        cursor.setinputsizes(**clobs)
    renamed = DB_COLUMNS[table]
    names = {c: renamed.get(c, c.upper()) for c in columns}
    assignments = ", ".join(f"{names[c]} = :{c}" for c in columns if c != "id")
    cursor.execute(f"UPDATE {table} SET {assignments} WHERE {names['id']} = :id", binds)
    if cursor.rowcount == 0:
        names = ", ".join(names.values())
        placeholders = ", ".join(f":{c}" for c in columns)
        # setinputsizes는 다음 execute 한 번에만 적용되므로 INSERT 전에 다시 지정한다.
        if clobs:
            cursor.setinputsizes(**clobs)
        cursor.execute(f"INSERT INTO {table} ({names}) VALUES ({placeholders})", binds)
