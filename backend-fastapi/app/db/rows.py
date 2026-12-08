import json
from datetime import datetime, timedelta, timezone
from typing import Any

KST = timezone(timedelta(hours=9))


def to_db_datetime(value: str | datetime | None) -> datetime | None:
    """ISO 문자열/datetime → KST naive datetime(TIMESTAMP 컬럼 바인딩용).

    적재 코드가 stamp하는 시각은 aware UTC라서 그대로 넣으면 DB에 UTC가 남는다.
    DB 시각 기준(KST)에 맞춰 변환한 뒤 tzinfo를 떼고 바인딩한다.
    naive 입력은 이미 DB 로컬시각으로 보고 그대로 둔다.
    값이 없으면 None → INSERT의 NVL이 DB SYSTIMESTAMP로 채운다.
    """
    if not value:
        return None
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return dt.astimezone(KST).replace(tzinfo=None) if dt.tzinfo else dt


def read_lob(value: Any) -> Any:
    if hasattr(value, "read"):
        return value.read()
    # 방어 코드: 현재 스키마는 IS JSON 미적용이라 23ai에서도 dict 자동변환이 없지만,
    # IS JSON 제약이 있는 외부/미래 환경 호환을 위해 dict/list → str 역변환 분기를 유지한다.
    # (우리 코드는 JSON 텍스트(envelope 포맷)를 기대하므로 str로 역변환한다.)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def row_to_mapping(cursor: Any, row: tuple[Any, ...]) -> dict[str, Any]:
    columns = [str(col[0]).lower() for col in cursor.description]
    return {column: read_lob(value) for column, value in zip(columns, row, strict=True)}


def one_mapping(cursor: Any) -> dict[str, Any] | None:
    row = cursor.fetchone()
    if row is None:
        return None
    return row_to_mapping(cursor, row)


def all_mappings(cursor: Any) -> list[dict[str, Any]]:
    # fetchall 전체를 column name 기반 dict 목록으로 매핑한다
    return [row_to_mapping(cursor, row) for row in cursor.fetchall()]
