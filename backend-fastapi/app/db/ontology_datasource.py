"""외부 Oracle·SQream 조회 경계 — 식별자 검증, 제한 SELECT 조립.

MCP·CSV 경로를 반환하지 않고 검증된 컬럼의 행 dict 목록만 돌려준다.
접속·조회 실행(fetch_rows)과 예외·SelectPlan은 app/db/datasource.py가 소유한다.
"""

from __future__ import annotations

import re
from typing import Any

from app.db.datasource import (  # noqa: F401 — 기존 import 경로 호환
    _DB_TYPES,
    DatasourceConfigError,
    DatasourceQueryError,
    SelectPlan,
    fetch_rows,
)

# Oracle은 IN 목록을 1000개까지 받는다(ORA-01795). SQream은 값을 리터럴로 SQL에 넣으므로(AGENT-369)
# SQL 길이를 줄이려 더 작게 나눈다(값은 실서버에서 측정하지 못했다).
IN_LIMITS = {"oracle": 1000, "sqream": 100}
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]*$")
# Oracle pseudo-column·예약어와 페이지 바인드 이름은 컬럼 바인드 이름으로 쓰지 않는다.
_RESERVED_BINDS = {"uid", "user", "level", "rowid", "rownum", "sysdate", "systimestamp",
                   "currval", "nextval", "max_row", "skip_row"}


def validate_identifier(name: Any, what: str = "identifier") -> str:
    # 물리 이름은 등록 시 확인한 실제 카탈로그 이름을 그대로 쓰며 대소문자를 변환하지 않는다.
    if not isinstance(name, str) or len(name) > 128 or not IDENTIFIER_RE.match(name):
        raise ValueError(f"{what}이(가) 허용되지 않는 식별자입니다")
    return name


def _quote(name: str) -> str:
    return f'"{name}"'


def _bind_name(column: str) -> str:
    name = column.lower().replace("$", "_").replace("#", "_")
    return f"{name}_" if name in _RESERVED_BINDS else name


def _page_int(value: Any, what: str, minimum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{what}은(는) {minimum} 이상의 정수여야 합니다")
    return value


def build_select(
    db_type: str,
    schema: str,
    table: str,
    columns: list[str],
    *,
    match: dict[str, Any],
    order_by: str | tuple[str, ...],
    limit: int,
    offset: int,
    filters: list[tuple[str, str, Any]] | None = None,
) -> SelectPlan:
    if db_type not in _DB_TYPES:
        raise ValueError("지원하지 않는 db_type입니다")
    source = f"{_quote(validate_identifier(schema, 'schema'))}." \
             f"{_quote(validate_identifier(table, 'table'))}"
    if not columns:
        raise ValueError("조회 컬럼이 비어 있습니다")
    select_cols = ", ".join(_quote(validate_identifier(c, "column")) for c in columns)
    order_columns = (order_by,) if isinstance(order_by, str) else tuple(order_by)
    if not order_columns:
        raise ValueError("order_by가 비어 있습니다")
    order_col = ", ".join(_quote(validate_identifier(c, "order_by")) for c in order_columns)
    id_column = order_by if isinstance(order_by, str) else order_columns
    match_cols = [validate_identifier(c, "match column") for c in match]
    limit = _page_int(limit, "limit", 1)
    offset = _page_int(offset, "offset", 0)

    filter_params: dict[str, Any] = {}
    filter_values: list[Any] = []
    filter_conditions = []
    operators = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
    for index, (column, op, value) in enumerate(filters or []):
        col = _quote(validate_identifier(column, "filter column"))
        if column not in columns:
            raise ValueError("등록되지 않은 필터 컬럼입니다")
        if op in ("isNull", "isNotNull"):
            filter_conditions.append(f"{col} IS {'NOT ' if op == 'isNotNull' else ''}NULL")
            continue
        values = value if op == "in" else [value]
        if op == "contains" and db_type == "oracle":
            # LIKE의 와일드카드를 일반 문자로 취급한다. 대소문자는 구분하지 않는다.
            values = ["%" + value.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"]
        if not isinstance(values, list) or not values:
            raise ValueError("필터 값이 비어 있습니다")
        if len(values) > IN_LIMITS[db_type]:
            raise ValueError(f"IN 값은 {IN_LIMITS[db_type]}개까지 지정할 수 있습니다")
        placeholders = []
        for value_index, scalar in enumerate(values):
            bind = f"f{index}_{value_index}_{_bind_name(column)[:80]}"
            filter_params[bind] = scalar
            filter_values.append(scalar)
            placeholders.append(f":{bind}" if db_type == "oracle" else "?")
        if op == "in":
            filter_conditions.append(f"{col} IN ({', '.join(placeholders)})")
        elif op == "contains":
            if db_type == "oracle":
                filter_conditions.append(f"LOWER({col}) LIKE LOWER({placeholders[0]}) ESCAPE '!'")
            else:
                filter_conditions.append(f"CHARINDEX(LOWER({placeholders[0]}), LOWER({col})) > 0")
        elif op in operators:
            filter_conditions.append(f"{col} {operators[op]} {placeholders[0]}")
        else:
            raise ValueError("허용되지 않는 필터 연산자입니다")

    if db_type == "oracle":
        params: dict[str, Any] = {}
        conditions = []
        for column in match_cols:
            base = bind = _bind_name(column)
            suffix = 1
            while bind in params:  # A$B와 A#B처럼 이름이 같아지는 컬럼의 바인드가 겹치지 않게 한다
                bind = f"{base}_{suffix}"
                suffix += 1
            conditions.append(f"{_quote(column)} = :{bind}")
            params[bind] = match[column]
        conditions.extend(filter_conditions)
        params.update(filter_params)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        inner = f"SELECT {select_cols} FROM {source}{where} ORDER BY {order_col}"
        # Oracle 11g 호환 ROWNUM 페이지 래핑. 페이지 값도 바인드한다.
        sql = (
            f"SELECT {select_cols} FROM ("
            f"SELECT q.*, ROWNUM ontology_rn__ FROM ({inner}) q WHERE ROWNUM <= :max_row"
            f") WHERE ontology_rn__ > :skip_row"
        )
        params["max_row"] = offset + limit
        params["skip_row"] = offset
        return SelectPlan(sql, params, limit, id_column)

    conditions = [f"{_quote(column)} = ?" for column in match_cols]
    conditions.extend(filter_conditions)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    # SQream: 첫 페이지는 OFFSET 절을 생략해 OFFSET 미지원 버전에서도 기본 조회가 동작하게 한다.
    sql = f"SELECT {select_cols} FROM {source}{where} ORDER BY {order_col} LIMIT {limit}"
    if offset:
        sql += f" OFFSET {offset}"
    return SelectPlan(
        sql, (*[match[column] for column in match_cols], *filter_values), limit, id_column
    )
