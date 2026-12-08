"""화면·도구 공통 필터 계약. 논리 속성 검증 후 물리 조건으로 변환한다."""

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.rows import to_db_datetime

FilterOp = Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "contains", "isNull", "isNotNull"]


class ObjectFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property: str = Field(strict=True, min_length=1, max_length=128)
    op: FilterOp
    value: Any = None


class ObjectQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filters: list[ObjectFilter] = Field(default_factory=list, max_length=50)
    limit: int = Field(default=50, strict=True, ge=1, le=100)
    offset: int = Field(default=0, strict=True, ge=0, le=10000)
    # 돌려받을 속성 apiName. 생략하면 전체다. PK·제목·관계 연결 컬럼은 내부적으로 항상 읽는다.
    properties: list[str] | None = Field(default=None, min_length=1, max_length=500)


LinkFilters = dict[str, list[ObjectFilter]]


class InstanceListQuery(ObjectQuery):
    # 1이면 결과 행마다 정방향 관계 대상을 붙인다(관계마다 IN 조회 한 번).
    hops: Literal[0, 1] = 0
    # 정방향 관계 apiName별 대상 타입 조건. 대상 PK를 먼저 찾아 IN 조건으로 건다.
    link_filters: LinkFilters = Field(default_factory=dict, max_length=5)


def filter_value(value: Any, data_type: str) -> Any:
    if data_type == "string":
        if not isinstance(value, str) or not value or len(value) > 4000:
            raise ValueError("문자 값은 비어 있지 않은 4000자 이내 문자열이어야 합니다")
        return value
    if data_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError("boolean 값은 true 또는 false여야 합니다")
        return value
    if data_type in ("integer", "decimal"):
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError("숫자 값이 필요합니다")
        if len(str(value)) > 128:
            raise ValueError("숫자 값이 너무 깁니다")
        try:
            number = Decimal(str(value))
        except InvalidOperation as error:
            raise ValueError("숫자 형식이 잘못되었습니다") from error
        if (
            not number.is_finite()
            or len(number.as_tuple().digits) > 38
            or abs(number.as_tuple().exponent) > 125
            or number.adjusted() > 37
            or (data_type == "integer" and number != number.to_integral_value())
        ):
            raise ValueError("유효한 숫자 형식이 아닙니다")
        return int(number) if data_type == "integer" else number
    if not isinstance(value, str):
        raise ValueError("날짜 값은 ISO 문자열이어야 합니다")
    if data_type == "date":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("날짜 형식은 YYYY-MM-DD입니다")
        return date.fromisoformat(value)
    if data_type == "datetime":
        if "T" not in value:
            raise ValueError("날짜·시간은 ISO 날짜·시간 형식이어야 합니다")
        return to_db_datetime(value)
    raise ValueError("지원하지 않는 속성 타입입니다")


def resolve_filters(
    query: ObjectQuery, properties: list[dict], db_type: str
) -> list[tuple[str, str, Any]]:
    props = {p["api_name"]: p for p in properties}
    conditions = []
    for item in query.filters:
        prop = props.get(item.property)
        if prop is None:
            raise ValueError(f"등록되지 않은 속성: {item.property}")
        kind = prop["data_type"]
        allowed = {"eq", "neq", "isNull", "isNotNull"}
        if kind != "boolean":
            allowed.add("in")
        if kind == "string":
            allowed.add("contains")
        if kind in ("integer", "decimal", "date", "datetime"):
            allowed.update(("gt", "gte", "lt", "lte"))
        if (
            kind not in ("string", "integer", "decimal", "boolean", "date", "datetime")
            or item.op not in allowed
        ):
            raise ValueError(f"{item.property}: 속성 타입에 맞지 않는 연산자입니다")
        if item.op in ("isNull", "isNotNull"):
            if "value" in item.model_fields_set:
                raise ValueError("NULL 검사에는 value를 전달하지 않습니다")
            value = None
        else:
            values = item.value if item.op == "in" else [item.value]
            if not isinstance(values, list) or not 1 <= len(values) <= 100:
                raise ValueError("in 값은 1~100개의 배열이어야 합니다")
            converted = [filter_value(v, kind) for v in values]
            if kind == "boolean" and db_type == "oracle":
                converted = [int(v) for v in converted]
            value = converted if item.op == "in" else converted[0]
        if kind == "date" and item.op == "eq":
            # DATE 컬럼에 시각이 들어 있어도 그날 값이 맞도록 하루 범위로 비교한다.
            column = prop["datasource_column"]
            conditions.append((column, "gte", value))
            if value < date.max:  # 9999-12-31은 다음 날이 없어 하한만 둔다
                conditions.append((column, "lt", value + timedelta(days=1)))
            continue
        conditions.append((prop["datasource_column"], item.op, value))
    return conditions
