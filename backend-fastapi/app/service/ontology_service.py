"""온톨로지 서비스 — 암호화 연결 등록, 메타데이터 검증·저장, 인스턴스·1홉 관계 조립.

repository dict는 DB 컬럼 snake_case 키를 쓰고, 공개 API camelCase 변환은 api 계층이 맡는다.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote, unquote

from app.common.credential_crypto import CredentialCryptoError, encrypt_credential
from app.db.datasource import (
    DatasourceConfigError,
    DatasourceQueryError,
    DatasourceTimeoutError,
    DuplicateDatasourceNameError,
    SelectPlan,
    fetch_rows,
)
from app.db.datasource import (
    json_value as _db_json_value,
)
from app.db.ontology_datasource import IN_LIMITS, build_select, validate_identifier
from app.db.store_protocols import DatasourceRegistry, MetadataRepository
from app.service.ontology_filters import (
    InstanceListQuery,
    LinkFilters,
    ObjectFilter,
    ObjectQuery,
    filter_value,
    resolve_filters,
)
from app.service.ontology_link_keys import (
    REFERENCE_MAX_ROWS,
    REFERENCE_SQL,
    contradicting_constraint,
    pair_targets_problem,
    pairs_for,
    referenced_key,
    stored_pairs,
    target_ids,
    via_ids,
)
from app.service.ontology_schema_catalog import build_schema_catalog

# JavaScript(브라우저)가 정확히 표현하는 정수의 한계. 넘는 정수는 JSON 숫자로 보내면 화면이 정밀도를
# 잃어 관계 이동이 이웃 행을 열므로 문자열로 보낸다(AGENT-345 6차 N1). 행의 `id`는 원래 문자열이다.
_JS_SAFE_INT = 2**53 - 1


def json_value(value: Any) -> Any:
    out = _db_json_value(value)
    if type(out) is int and abs(out) > _JS_SAFE_INT:
        return str(out)
    return out


logger = logging.getLogger(__name__)

# 복합 참조 키의 Oracle FK 대조(선택 검증)에 쓰는 전체 시간 예산(초).
LINK_CONSTRAINT_CHECK_SECONDS = 5

_QUERY_DEADLINE = ContextVar("ontology_query_deadline", default=None)


@contextmanager
def query_deadline(deadline):
    """복합 순회의 모든 원본 조회에 남은 전체 시간을 적용한다."""
    token = _QUERY_DEADLINE.set(deadline)
    try:
        yield
    finally:
        _QUERY_DEADLINE.reset(token)


class OntologyError(Exception):
    pass


class OntologyCredentialKeyError(OntologyError):
    """DATASOURCE_CREDENTIAL_KEY 누락·형식 오류. 연결 등록·이용만 거부한다.

    reason: CREDENTIAL_KEY_MISSING(미설정) | CREDENTIAL_KEY_INVALID(Fernet 키 형식 오류)
    """

    def __init__(self, message: str, reason: str = "CREDENTIAL_KEY_MISSING") -> None:
        super().__init__(message)
        self.reason = reason


class OntologyMetadataError(OntologyError):
    """등록 입력 또는 저장된 메타데이터가 계약을 위반한다(API 500)."""


class ConnectionConfigError(OntologyMetadataError):
    """접속 설정 검증 실패. 어느 필드인지(fields)를 함께 싣는다. 필드와 무관하면 비어 있다."""

    def __init__(self, message: str, fields: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.fields = fields


class OntologyConstraintError(OntologyMetadataError):
    """저장된 조회 제약을 해석할 수 없어 그 타입의 데이터 조회를 거절한다."""


class OntologyInputError(OntologyError):
    """요청 입력이 식별 속성 타입 등과 맞지 않는다(API 422)."""


class OntologyConnectionInputError(OntologyInputError):
    """연결 등록·수정·삭제의 입력 오류. 화면이 원인별로 안내하도록 reason과 필드를 싣는다.

    reason: INVALID_INPUT(fieldIssues 포함) | CONNECTION_NAME_DUPLICATE | CONNECTION_IN_USE
    """

    def __init__(self, reason: str, message: str, field_issues: list[dict] | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.field_issues = field_issues or []


class OntologyRangeError(OntologyInputError):
    """범위 조건 누락·초과·역전(API 422). 모델이 고칠 수 있도록 구조화된 내용을 함께 싣는다."""

    def __init__(self, code: str, message: str, detail: dict[str, Any]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def payload(self) -> dict[str, Any]:
        # reason은 REST의 data.reason과 같은 값이다. error는 기존 클라이언트용으로 유지한다.
        return {"error": self.code, "reason": self.code, "message": self.message, **self.detail}


class OntologyTypeNotFoundError(OntologyError):
    pass


class OntologyInstanceNotFoundError(OntologyError):
    pass


class OntologyDatasourceError(OntologyError):
    """외부 DB 연결·조회 실패(API 503). 빈 결과로 바꾸지 않는다."""


class OntologyQueryTimeoutError(OntologyDatasourceError):
    """외부 조회가 timeout 안에 끝나지 않았다(API 504). 클라이언트 대기만 끊었다."""

    def __init__(self, timeout_seconds: float) -> None:
        whole = timeout_seconds == int(timeout_seconds)
        self.timeout_seconds = int(timeout_seconds) if whole else timeout_seconds
        self.message = (
            f"데이터 소스 조회가 {self.timeout_seconds}초 안에 끝나지 않아 대기를 중단했습니다. "
            "조회 범위를 좁히거나 나중에 다시 시도하세요."
        )
        super().__init__(self.message)

    def payload(self) -> dict[str, Any]:
        return {
            "error": "query_timeout",
            "reason": "QUERY_TIMEOUT",
            "message": self.message,
            "timeoutSeconds": self.timeout_seconds,
        }


DB_TYPES = ("oracle", "sqream", "mysql")
DATA_TYPES = ("string", "integer", "decimal", "boolean", "date", "datetime")
CARDINALITIES = ("many_to_one", "one_to_one")

# 드라이버에 그대로 펼쳐 넘기지 않고 DB 종류별 허용 필드만 받는다.
_CONFIG_FIELDS: dict[str, tuple[dict[str, type], dict[str, type]]] = {
    "oracle": ({"user": str, "password": str, "dsn": str}, {"timeout_s": int}),
    "mysql": (
        {"host": str, "database": str, "username": str, "password": str},
        {"port": int, "use_ssl": bool, "ssl_ca": str, "timeout_s": int},
    ),
    "sqream": (
        # service를 빼면 드라이버 기본 큐로 붙으므로 필수로 받는다(python-executor와 동일).
        {
            "host": str,
            "port": int,
            "database": str,
            "username": str,
            "password": str,
            "service": str,
        },
        {"clustered": bool, "use_ssl": bool, "timeout_s": int},
    ),
}

_TYPE_DEFAULTS = {
    "description": None,
    "status": None,
    "visibility": None,
    "point_of_contact": None,
    "edits_enabled": False,
    "is_visible": True,
    "query_range_property_id": None,
    "query_max_range_days": None,
    "query_max_hops": None,
    "query_guide": None,
    "query_range_condition": None,
}
_PROPERTY_DEFAULTS = {
    "required": False,
    "is_title": False,
    "is_primary_key": False,
    "is_visible": True,
    "description": None,
}
_ACTION_DEFAULTS = {"description": None, "parameter_schema": None}


def _require(record: dict[str, Any], fields: tuple[str, ...], what: str) -> None:
    for field in fields:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            raise OntologyMetadataError(f"{what}의 {field}이(가) 비어 있습니다")


def _normalize(
    record: dict[str, Any], required: tuple[str, ...], defaults: dict[str, Any], what: str
) -> dict[str, Any]:
    _require(record, required, what)
    out = {field: record[field] for field in required}
    for field, default in defaults.items():
        out[field] = record.get(field, default)
        if isinstance(default, bool) and not isinstance(out[field], bool):
            raise OntologyMetadataError(f"{what}의 {field}은(는) boolean이어야 합니다")
    return out


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.title() for part in rest)


def range_condition(record: dict[str, Any]) -> str:
    """타입의 범위 조건 상태. 저장하지 않은 기존 타입은 범위 속성 유무로 해석한다."""
    stored = record.get("query_range_condition")
    if stored:
        return stored
    return "required" if record.get("query_range_property_id") else "unconfirmed"


def _public(record: dict[str, Any]) -> dict[str, Any]:
    # query_constraint_extra는 다시 쓸 때 보존하려고 들고 있는 내부 값이다.
    # query_max_limit은 폐지한 값이다(AGENT-515). 이전 판 스냅샷에 남아 있어도 내보내지 않는다.
    hidden = (
        "config_encrypted",
        "query_constraint_extra",
        "query_constraint_raw",
        "query_max_limit",
    )
    public = {_camel(key): value for key, value in record.items() if key not in hidden}
    if "query_range_condition" in record or "query_range_property_id" in record:
        # 저장된 제약을 읽을 수 없으면 상태도 알 수 없다(queryConstraintError가 기준).
        public["queryRangeCondition"] = (
            None if record.get("query_constraint_error") else range_condition(record)
        )
    return public


# ObjectQuery.offset의 입력 상한
MAX_OFFSET = 10000


def _truncated(
    reason: str, returned: int, message: str, following: dict[str, Any] | None
) -> dict[str, Any]:
    """돌려주지 않은 결과가 있다는 공통 표시. next는 이어서 조회하는 방법이다.

    reason: PAGE_LIMIT·LINK_LIMIT(요청 건수),
    HOP_RULE(타입 홉 규칙 0), LIST_REVERSE(목록의 역방향),
    RANGE_CONSTRAINED(건너편이 기간 범위 제약 타입이라 관계로 연결하지 않음).
    관계의 next는 도구 호출이 아니라 원본 SQL을 직접 실행하라는 안내(action: run_sql)다.
    페이지의 next는 같은 조회를 다음 offset으로 다시 부르는 도구 호출이다.
    next가 null이면 이어서 조회할 수 없다(message에 이유).
    """
    return {"reason": reason, "returned": returned, "message": message, "next": following}


def _call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments}


def _raw_sql_next(
    other: Any, head: dict[str, Any], join_property: str, join_value: Any = None
) -> dict[str, Any]:
    """범위 제약 타입은 관계로 연결하지 않는다. 원본 SQL로 직접 조회하도록 안내한다.

    기간을 안 주면 실행할 수 없고 주면 기간 밖 데이터가 빠지므로, 에이전트가 타입 상세의
    물리 테이블·조인 키·조회 제약·guide를 읽고 원본 SQL을 직접 실행한다. 어떤 SQL 실행
    도구를 쓰는지는 이 서버가 알 수 없으므로 도구 이름 없이 할 일(action)만 준다.
    """
    following = {
        "action": "run_sql",
        "readFirst": _call("get_ontology_type", {"object_type_id": other.type_id}),
        "targetType": other.api_name,
        "relation": head["apiName"],
        "direction": head["direction"],
        # 조인에 쓸 이쪽 속성. 값이 하나면 joinValue로 함께 준다.
        "joinProperty": join_property,
    }
    if join_value is not None:
        following["joinValue"] = json_value(join_value)
    return following


def _range_blocked(other: Any) -> str:
    return (
        f"{other.api_name}은(는) 기간 범위 제약이 있는 타입이라 관계로 연결하지 않습니다. "
        "next.readFirst로 타입 상세(물리 테이블·조인 키·조회 제약·guide)를 읽고 "
        "원본 테이블에 SQL을 직접 실행해 조회하세요"
    )


def iri_prefix(api_name: str) -> str:
    from app.config.settings import get_settings

    # API 이름은 #·$를 허용하므로 PK 값과 같이 인코딩한다.
    return f"{get_settings().ontology_iri_base.rstrip('/')}/{quote(api_name, safe='')}/"


def type_class_iri(api_name: str) -> str:
    """등록 타입의 RDF 클래스 주소. 행 주소({base}/{타입}/{PK})의 앞부분이다(AGENT-283)."""
    return iri_prefix(api_name)[:-1]


def instance_iri_info(
    object_type: dict[str, Any], pks: dict[str, Any] | list[dict[str, Any]] | None
) -> dict[str, Any]:
    """타입 상세에 싣는 인스턴스 IRI 규칙. 원본 SQL로 얻은 PK 값에서 IRI를 만들 때 쓴다.

    PK가 하나면 {id} 하나짜리 형식(기존 응답 그대로), 복합이면 이름 붙은 자리표시로 보여 준다.
    """
    pk_list = [pks] if isinstance(pks, dict) else sorted(pks or [], key=lambda p: p["api_name"])
    prefix = iri_prefix(object_type["api_name"])
    if len(pk_list) > 1:
        return {
            "template": prefix + "/".join("{" + p["api_name"] + "}" for p in pk_list),
            "composite": True,
            "idProperties": [
                {
                    "apiName": p["api_name"],
                    "column": p["datasource_column"],
                    "dataType": p["data_type"],
                    "idFormat": ID_FORMATS.get(p["data_type"]),
                }
                for p in pk_list
            ],
            "idProperty": None,
            "idColumn": None,
            "idDataType": None,
            "idFormat": None,
            "encoding": "각 키 값을 idFormat대로 만든 문자열에서 영문·숫자·-._~ 외 문자를 UTF-8 "
            "percent-encoding한 뒤 template의 자리표시에 넣고 키는 /로 잇는다. instance_id는 "
            "이 인코딩한 값들을 /로 이은 문자열이다",
        }
    pk = pk_list[0] if pk_list else None
    return {
        "template": prefix + "{id}",
        "idProperty": pk["api_name"] if pk else None,
        "idColumn": pk["datasource_column"] if pk else None,
        "idDataType": pk["data_type"] if pk else None,
        # 원본 SQL 결과의 PK 값을 instance_id와 같은 문자열로 만드는 규칙
        "idFormat": ID_FORMATS.get(pk["data_type"]) if pk else None,
        "encoding": "idFormat대로 만든 문자열(instance_id)에서 영문·숫자·-._~ 외 문자를 "
        "UTF-8 percent-encoding한 뒤 {id}에 넣는다",
    }


def _datasource(connection: dict[str, Any] | None) -> dict[str, Any] | None:
    """접속 설정(암호문)은 싣지 않고 이름과 DB 종류만 공개한다."""
    return connection and {"apiName": connection["api_name"], "dbType": connection["db_type"]}


def link_join(
    source: dict[str, Any],
    target: dict[str, Any],
    via: dict[str, Any],
    target_pk: dict[str, Any] | None,
    connections: dict[str, dict[str, Any]],
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """타입 상세의 관계에 붙이는 원본 SQL 조인 정보: source 연결 컬럼 = target PK 컬럼."""
    names = {}
    for side, record in (("source", source), ("target", target)):
        datasource = _datasource(connections.get(record["datasource_connection_id"])) or {}
        names.update(
            {
                f"{side}DatasourceApiName": datasource.get("apiName"),
                f"{side}DbType": datasource.get("dbType"),
                f"{side}Schema": record["datasource_schema"],
                f"{side}Table": record["datasource_table"],
            }
        )
    pairs = pairs if pairs is not None else ([(via, target_pk)] if target_pk else [])
    # 복합 관계의 sourceColumn·targetColumn은 첫 쌍이다(대상 PK 순서와 짝 순서가 다를 수 있다).
    first_target = pairs[0][1] if len(pairs) > 1 else target_pk
    return {
        **names,
        "sourceColumn": via["datasource_column"],
        "targetColumn": first_target["datasource_column"] if first_target else None,
        # 복합 관계에만 연결 속성 짝 전체를 준다. 단일 키 관계의 기존 응답은 그대로다(중첩 값 없음).
        # referencedKey: 짝의 대상이 대상 PK 전체면 primaryKey, PK에 열을 더한 UNIQUE 묶음이면
        # uniqueKey(AGENT-359).
        **(
            {
                "referencedKey": referenced_key([t for _, t in pairs]),
                "joinKeys": [
                    {
                        "viaPropertyId": v["id"],
                        "viaPropertyApiName": v["api_name"],
                        "sourceColumn": v["datasource_column"],
                        "targetPropertyId": t["id"],
                        "targetPropertyApiName": t["api_name"],
                        "targetColumn": t["datasource_column"],
                    }
                    for v, t in pairs
                ],
            }
            if len(pairs) > 1
            else {}
        ),
        # 데이터소스가 다르면 한 SQL로 JOIN할 수 없다.
        "sameDatasource": source["datasource_connection_id"] == target["datasource_connection_id"],
    }


def listed_type(record: dict[str, Any]) -> dict[str, Any]:
    """타입 목록 항목. 조회 안내(guide)는 길 수 있어 상세에서만 주고, 있는지만 알린다."""
    public = _public(record)
    listed = {k: v for k, v in public.items() if k != "queryGuide"}
    listed["hasQueryGuide"] = bool(public.get("queryGuide"))
    return listed


def _page(
    context: Any,
    rows: list[dict[str, Any]],
    limit: int,
    offset: int,
    shown: list[dict[str, Any]],
    tool: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    result = {
        "items": [context.envelope(row, shown) for row in rows[:limit]],
        "limit": limit,
        "offset": offset,
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        reason = "PAGE_LIMIT"
        if offset + limit > MAX_OFFSET:
            result["truncated"] = _truncated(
                reason,
                limit,
                f"{limit}건만 돌려주었습니다. offset 상한({MAX_OFFSET})을 넘어 이어서 조회할 수 "
                "없습니다. 조건을 좁혀 다시 조회하세요",
                None,
            )
        else:
            result["truncated"] = _truncated(
                reason,
                limit,
                f"{limit}건만 돌려주었습니다. next로 다음 건을 조회하세요",
                _call(tool, {**arguments, "limit": limit, "offset": offset + limit}),
            )
    return result


def _first_pk(context: Any) -> dict[str, Any]:
    """복합 PK 타입도 안내문·조인 속성에 쓸 수 있게 첫 PK 속성을 돌려준다."""
    return context.pks[0] if context.composite else context.pk


def _link_match(
    link: dict[str, Any],
    forward: bool,
    source: Any,
    target: Any,
    row: dict[str, Any],
    key: dict[str, Any],
) -> Any:
    """복합 키 관계의 조회 조건 {컬럼: 값}(AGENT-346).

    정방향은 source 행의 연결 값 → 대상 열, 역방향은 대상 행의 짝 열 값 → source 연결 컬럼.
    대상 열은 대상 PK 전체이거나 PK를 포함하는 UNIQUE 묶음이다(AGENT-359). 역방향 값은 대상 행
    (PK 밖 열은 PK 값만으로 알 수 없다)에서 읽고, 행에 없을 때만 instance_id의 PK 값을 쓴다.
    연결 값이 하나라도 없으면 None(따라갈 대상 없음), 형식을 맞출 수 없으면 _NO_MATCH.
    """
    match: dict[str, Any] = {}
    for via_id, target_id in stored_pairs(link):
        via, tpk = source.props_by_id[via_id], target.props_by_id[target_id]
        column = (via if forward else tpk)["datasource_column"]
        raw = row.get(column) if forward or column in row else key.get(column)
        compared = _comparable(raw, (tpk if forward else via)["data_type"])
        if compared is None:
            return None
        if compared is _NO_MATCH:
            return _NO_MATCH
        match[(tpk if forward else via)["datasource_column"]] = compared
    return match


def _same_value(source_value: Any, target_value: Any, target_prop: dict[str, Any]) -> bool:
    """연결 값과 대상 열 값이 같은지(대상 속성 data_type 기준). 어느 쪽이든 NULL이면 다르다."""
    expected = _comparable(source_value, target_prop["data_type"])
    if expected is None or expected is _NO_MATCH or target_value is None:
        return False
    data_type = target_prop["data_type"]
    return instance_id_text(expected, data_type) == instance_id_text(target_value, data_type)


def _link_head(link: dict[str, Any], forward: bool, other_api_name: str) -> dict[str, Any]:
    return {
        "apiName": link["api_name"] if forward else link["inverse_api_name"],
        "name": link["name"] if forward else link["inverse_name"],
        "direction": "forward" if forward else "reverse",
        "cardinality": link["cardinality"],
        "targetTypeApiName": other_api_name,
        # 관계의 출처. 지금은 테이블 메타데이터 링크뿐이다.
        "source": "table",
        "value": None,
        "hasMore": False,
    }


def _related_sql_next(
    origin: Any, head: dict[str, Any], instance_id: str | None = None
) -> dict[str, Any]:
    """관계 하나의 건너편은 서버가 더 조회하지 않는다. 원본 SQL로 직접 조회하도록 안내한다.

    instance_id가 없으면(목록 결과) 행마다 items[].id의 키로 조회한다.
    """
    following = {
        "action": "run_sql",
        "readFirst": _call("get_ontology_type", {"object_type_id": origin.type_id}),
        "type": origin.api_name,
        "relation": head["apiName"],
        "direction": head["direction"],
    }
    if instance_id is not None:
        following["instanceId"] = instance_id
    return following


@contextmanager
def _relation_errors(head: dict[str, Any]):
    """관계 대상 조회가 실패하면 어느 관계에서 났는지 오류에 덧붙인다."""
    try:
        yield
    except OntologyQueryTimeoutError:
        raise
    except (OntologyDatasourceError, OntologyMetadataError) as error:
        raise type(error)(f"관계 {head['apiName']}: {error}") from error


def _conditions(filters: list[ObjectFilter], context: Any) -> list[tuple[str, str, Any]]:
    try:
        return resolve_filters(
            ObjectQuery(filters=filters), context.properties, context.connection["db_type"]
        )
    except (ValueError, OverflowError) as error:
        raise OntologyInputError(str(error)) from error


ID_FORMATS = {
    "string": "값 그대로",
    "integer": "10진 정수. 선행 0·소수점·지수 표기 없음(예: 42, -7)",
    "decimal": "고정 소수점 10진수. 지수 표기 없음, 끝의 0과 남는 소수점 제거(예: 1.50→1.5, 2.0→2)",
    "date": "YYYY-MM-DD",
    "datetime": "YYYY-MM-DDTHH:MM:SS. 초 미만은 0이 아닐 때만 6자리(.ffffff)를 붙임. "
    "시간대 표기 없이 DB에 저장된 시각 그대로",
}


def instance_id_text(value: Any, data_type: str) -> str:
    """PK 값을 instance_id·IRI에 쓰는 문자열로 만든다. 같은 값은 드라이버 타입이 달라도 같다.

    드라이버가 정수를 Decimal·float로, DATE를 datetime으로 줄 수 있어 속성 data_type에 맞춘다.
    """
    if data_type in ("integer", "decimal") and isinstance(value, int | float | Decimal):
        if isinstance(value, bool):
            return str(value)
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        if number == number.to_integral_value():
            return str(int(number))
        # normalize()는 유효 숫자 28자리로 반올림하므로 쓰지 않고 끝의 0만 뗀다.
        return format(number, "f").rstrip("0")
    if data_type == "date" and isinstance(value, datetime):
        return value.date().isoformat()
    if data_type == "datetime" and isinstance(value, date) and not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day).isoformat()
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


_PLAIN_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def _parse_id(instance_id: str, data_type: str) -> Any:
    """instance_id는 PK 문자열 규칙(ID_FORMATS)의 정규 문자열만 받는다."""
    parsers = {
        "integer": int,
        "decimal": Decimal,
        "date": date.fromisoformat,
        "datetime": datetime.fromisoformat,
    }
    if data_type not in parsers:
        return instance_id
    try:
        # 지수 표기·NaN·밑줄 등은 변환 전에 거른다(큰 지수를 정수로 펼치지 않게 한다).
        if data_type in ("integer", "decimal") and not _PLAIN_NUMBER.fullmatch(instance_id):
            raise ValueError
        value = parsers[data_type](instance_id)
        # 042·1.50·20260102·시간대 표기처럼 같은 값의 다른 표기는 다시 만든 문자열과 다르다.
        aware = isinstance(value, datetime) and value.tzinfo is not None
        if not aware and instance_id_text(value, data_type) == instance_id:
            return value
    except (ValueError, ArithmeticError):
        pass
    raise OntologyInputError(
        f"인스턴스 ID 형식이 식별 속성의 data_type({data_type})과 맞지 않습니다. "
        f"기대 형식: {ID_FORMATS[data_type]}. 조회 결과의 id 값을 그대로 쓰세요"
    )


def pk_text(value: Any, data_type: str) -> str:
    """원본 SQL의 PK 값 하나를 instance_id 규칙의 정규 문자열로 만든다. 고치지 않고 거절한다."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise OntologyInputError("PK 값은 문자열 또는 숫자여야 합니다")
    if isinstance(value, str):
        text = value
    elif data_type in ("integer", "decimal"):
        if isinstance(value, float):
            if not math.isfinite(value):
                raise OntologyInputError("무한대·NaN은 PK 값으로 쓸 수 없습니다")
            digits = len(Decimal(repr(value)).normalize().as_tuple().digits)
            if abs(value) >= 2**53 or digits > 15:
                raise OntologyInputError(
                    "정밀도를 보장할 수 없는 소수·큰 수입니다. 원본 값을 문자열로 보내세요"
                )
        text = instance_id_text(value, data_type)
    else:
        raise OntologyInputError(
            f"숫자 값은 integer·decimal PK에만 쓸 수 있습니다(이 PK는 {data_type}). "
            "원본 값이 문자열이면 문자열로 보내세요"
        )
    if not text:
        raise OntologyInputError("빈 PK 값은 쓸 수 없습니다")
    try:
        _parse_id(text, data_type)
    except OntologyInputError as error:
        raise OntologyInputError(f"값 {value!r}: {error}") from None
    return text


MAX_INSTANCE_ID = 10000


def pk_properties(properties: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """삭제되지 않은 PK 속성을 api_name 오름차순으로 돌려준다(주소의 키 순서, AGENT-282)."""
    return sorted(
        (p for p in properties if p.get("is_primary_key") and not p.get("is_deleted")),
        key=lambda p: p.get("api_name", ""),
    )


def instance_id_of(pks: list[dict[str, Any]], row: dict[str, Any]) -> str:
    """행에서 instance_id를 만든다. 단일 PK는 값 문자열, 복합 PK는 인코딩한 값들을 /로 이은 꼬리."""
    texts = [instance_id_text(row.get(p["datasource_column"]), p["data_type"]) for p in pks]
    return texts[0] if len(pks) == 1 else "/".join(quote(text, safe="") for text in texts)


def instance_tail(pks: list[dict[str, Any]], instance_id: str) -> str:
    """instance_id를 IRI 꼬리(타입 이름 뒤 부분)로 바꾼다. 복합은 이미 꼬리 형태다."""
    return quote(instance_id, safe="") if len(pks) == 1 else instance_id


def instance_values(pks: list[dict[str, Any]], instance_id: str) -> list[Any]:
    """instance_id를 PK 속성 순서대로 값 목록으로 푼다. 규칙에 맞지 않으면 OntologyInputError."""
    if len(pks) == 1:
        return [_parse_id(instance_id, pks[0]["data_type"])]
    names = ", ".join(p["api_name"] for p in pks)
    parts = instance_id.split("/")
    if len(parts) != len(pks) or not all(parts):
        raise OntologyInputError(
            f"복합 PK 타입의 instance_id는 값 {len(pks)}개({names} 순서)를 '/'로 이은 형태여야 "
            "합니다. 값 안의 '/'는 %2F로 인코딩하세요"
        )
    values = []
    for pk, part in zip(pks, parts, strict=True):
        text = unquote(part)
        if quote(text, safe="") != part:
            raise OntologyInputError(
                f"{pk['api_name']} 값 {part!r}의 인코딩이 정규 형식이 아닙니다. 영문·숫자·-._~ 외 "
                "문자만 대문자 percent-encoding하세요"
            )
        values.append(_parse_id(text, pk["data_type"]))
    return values


def instance_key(pks: list[dict[str, Any]], instance_id: str) -> dict[str, Any]:
    """instance_id를 {물리 컬럼: 값}으로 푼다."""
    values = instance_values(pks, instance_id)
    return {pk["datasource_column"]: value for pk, value in zip(pks, values, strict=True)}


_NO_MATCH = object()


def _comparable(value: Any, data_type: str) -> Any:
    """다른 컬럼에서 얻은 키 값을 비교 대상 속성의 data_type에 맞는 바인드 값으로 바꾼다.

    드라이버는 바인드 값의 타입을 DB가 암묵 변환하게 두거나(Oracle: 문자 컬럼에 숫자가 아닌 값이
    한 행만 있어도 조회 전체가 실패) 타입이 다르면 거절한다(pysqream). 바꿀 수 없는 값은 같은
    값일 수 없으므로 _NO_MATCH(일치 없음)로 돌려준다.
    """
    if value is None:
        return None
    try:
        if data_type == "string":
            return value if isinstance(value, str) else instance_id_text(value, "decimal")
        if data_type in ("integer", "decimal"):
            if isinstance(value, bool | date):
                return _NO_MATCH
            # 문자 값은 정규 표기만 숫자로 본다('007'·공백·지수 표기는 같은 값으로 치지 않는다).
            # 반대 방향(숫자 → 문자)도 정규 표기로만 맞으므로 양방향 결과가 같다.
            if isinstance(value, str) and not _PLAIN_NUMBER.fullmatch(value):
                return _NO_MATCH
            number = Decimal(str(value))
            if not number.is_finite() or number.adjusted() > 37:
                return _NO_MATCH
            if isinstance(value, str) and instance_id_text(number, data_type) != value:
                return _NO_MATCH
            if data_type == "decimal":
                return number
            return int(number) if number == number.to_integral_value() else _NO_MATCH
        if data_type == "date" and isinstance(value, str):
            return date.fromisoformat(value)
        if data_type == "datetime":
            if isinstance(value, str):
                parsed = datetime.fromisoformat(value)
                return _NO_MATCH if parsed.tzinfo else parsed
            if isinstance(value, date) and not isinstance(value, datetime):
                return datetime(value.year, value.month, value.day)
        if data_type in ("date", "datetime") and not isinstance(value, date):
            return _NO_MATCH
    except (ValueError, ArithmeticError):
        return _NO_MATCH
    return value


def _visible(record: dict[str, Any]) -> bool:
    return record.get("is_visible", True) is not False


LOWER_OPS = ("gte", "gt")
UPPER_OPS = ("lte", "lt")


def _range_detail(prop: dict[str, Any], max_days: int) -> dict[str, Any]:
    sample = "2026-01-01" if prop["data_type"] == "date" else "2026-01-01T00:00:00"
    end = "2026-01-02" if prop["data_type"] == "date" else "2026-01-02T00:00:00"
    return {
        "rangeProperty": prop["api_name"],
        "maxRangeDays": max_days,
        "example": {
            "filters": [
                {"property": prop["api_name"], "op": "gte", "value": sample},
                {"property": prop["api_name"], "op": "lt", "value": end},
            ]
        },
    }


def enforce_range(context: Any, filters: list[ObjectFilter]) -> None:
    """타입 조회 범위 제약을 SQL을 만들기 전에 검사한다.

    required는 기간 조건이 있어야 하고, optional은 기간 조건을 걸었을 때만 같은 검사를 한다.
    """
    prop = context.range_property
    if prop is None:
        return
    max_days = context.max_range_days
    detail = _range_detail(prop, max_days)
    items = [f for f in filters if f.property == prop["api_name"]]
    if not items and not context.range_required:
        return
    if len(items) == 1 and items[0].op == "eq":
        return
    lowers = [f for f in items if f.op in LOWER_OPS]
    uppers = [f for f in items if f.op in UPPER_OPS]
    if len(lowers) != 1 or len(uppers) != 1:
        raise OntologyRangeError(
            "RANGE_REQUIRED",
            f"{prop['api_name']}에 하한(gte/gt)과 상한(lte/lt)을 하나씩 지정하거나 eq 하나만 "
            f"지정하세요. 최대 {max_days}일입니다",
            detail,
        )
    try:
        lower = filter_value(lowers[0].value, prop["data_type"])
        upper = filter_value(uppers[0].value, prop["data_type"])
    except (ValueError, OverflowError) as error:
        raise OntologyInputError(str(error)) from error
    if lower > upper:
        raise OntologyRangeError(
            "RANGE_INVALID", f"{prop['api_name']}의 하한이 상한보다 늦습니다", detail
        )
    span = upper - lower
    # date의 lte는 그날 하루를 포함하므로 하루를 더해 "최대 N일"과 맞춘다.
    if prop["data_type"] == "date" and uppers[0].op == "lte":
        span += timedelta(days=1)
    if span > timedelta(days=max_days):
        raise OntologyRangeError(
            "RANGE_TOO_WIDE",
            f"{prop['api_name']} 조회 기간은 최대 {max_days}일입니다. 기간을 줄이세요",
            detail,
        )


class _TypeContext:
    """조회에 필요한 타입 정의 조각: 연결 record, 물리 위치, 공개 컬럼, PK·제목, 조회 제약.

    숨김 속성은 조회 컬럼·필터·응답에서 뺀다. PK·제목·범위·관계 속성은 숨길 수 없다.
    """

    def __init__(self, bundle: dict[str, Any], connection: dict[str, Any]) -> None:
        object_type = bundle["object_type"]
        if object_type.get("query_constraint_error"):
            raise OntologyConstraintError(object_type["query_constraint_error"])
        self.bundle = bundle
        self.connection = connection
        self.type_id = object_type["id"]
        self.api_name = object_type["api_name"]
        self.schema = object_type["datasource_schema"]
        self.table = object_type["datasource_table"]
        self.properties = [p for p in bundle["properties"] if _visible(p)]
        self.props_by_id = {p["id"]: p for p in self.properties}
        primary = pk_properties(self.properties)
        titles = [p for p in self.properties if p["is_title"]]
        if not primary or len(titles) != 1:
            raise OntologyMetadataError(
                f"타입 {self.api_name}의 PK 속성(1개 이상)과 제목 속성(1개) 구성이 "
                "올바르지 않습니다. 속성 탭에서 PK와 제목을 확인하세요"
            )
        self.pks = primary
        self.composite = len(primary) > 1
        self.title = titles[0]
        self.columns = [p["datasource_column"] for p in self.properties]
        range_id = object_type.get("query_range_property_id")
        self.range_property = self.props_by_id.get(range_id) if range_id else None
        if range_id and self.range_property is None:
            raise OntologyMetadataError(f"object_type {self.api_name}의 조회 범위 속성이 없습니다")
        # optional이면 기간 조건 없이도 조회할 수 있어 관계 연결을 막지 않는다.
        self.range_required = (
            self.range_property is not None and range_condition(object_type) == "required"
        )
        self.max_range_days = object_type.get("query_max_range_days")
        self.max_hops = object_type.get("query_max_hops")
        self.iri_prefix = iri_prefix(self.api_name)

    @property
    def pk(self) -> dict[str, Any]:
        """PK가 하나인 타입의 PK 속성. 복합 PK 타입에서는 단일 PK가 없으므로 쓸 수 없다."""
        if self.composite:
            raise OntologyMetadataError(f"object_type {self.api_name}은(는) 복합 PK 타입입니다")
        return self.pks[0]

    def select(self, names: list[str] | None) -> tuple[list[dict[str, Any]], list[str]]:
        """돌려줄 속성과 읽을 컬럼. PK·제목·이 타입이 source인 관계의 연결 컬럼은 항상 읽는다."""
        if names is None:
            return self.properties, self.columns
        by_name = {p["api_name"]: p for p in self.properties}
        unknown = [name for name in names if name not in by_name]
        if unknown:
            raise OntologyInputError(f"등록되지 않은 속성: {', '.join(unknown)}")
        shown = [by_name[name] for name in dict.fromkeys(names)]
        needed = {p["id"] for p in shown} | {p["id"] for p in self.pks} | {self.title["id"]}
        needed |= {
            via
            for k in self.bundle["links"]
            if k["source_type_id"] == self.type_id
            for via in via_ids(k)
        }
        # 역방향 복합 조인은 이 타입 행의 짝 대상 열(UNIQUE 묶음의 PK 밖 열 포함)을 값으로 쓴다.
        needed |= {
            target
            for k in self.bundle["links"]
            if k["target_type_id"] == self.type_id
            for target in target_ids(k)
        }
        return shown, [p["datasource_column"] for p in self.properties if p["id"] in needed]

    def envelope(
        self, row: dict[str, Any], shown: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        # properties 안에만 등록 api_name 키를 두어 links 같은 제어 필드와 충돌하지 않게 한다.
        identifier = instance_id_of(self.pks, row)
        return {
            "typeApiName": self.api_name,
            "id": identifier,
            "iri": self.iri_prefix + instance_tail(self.pks, identifier),
            "title": json_value(row.get(self.title["datasource_column"])),
            "properties": {
                p["api_name"]: json_value(row.get(p["datasource_column"]))
                for p in (self.properties if shown is None else shown)
            },
        }


def validate_connection_config(db_type: str, config: Any) -> dict[str, Any]:
    if db_type not in _CONFIG_FIELDS:
        raise ConnectionConfigError(f"지원하지 않는 db_type입니다: {', '.join(DB_TYPES)}만 허용")
    if not isinstance(config, dict):
        raise ConnectionConfigError("접속 설정은 JSON object여야 합니다")
    required, optional = _CONFIG_FIELDS[db_type]
    unknown = set(config) - set(required) - set(optional)
    if unknown:
        raise ConnectionConfigError(
            f"허용되지 않는 접속 설정 필드: {', '.join(sorted(unknown))}", tuple(sorted(unknown))
        )
    missing = set(required) - set(config)
    if missing:
        raise ConnectionConfigError(
            f"접속 설정 필드 누락: {', '.join(sorted(missing))}", tuple(sorted(missing))
        )
    for field, expected in {**required, **optional}.items():
        if field not in config:
            continue
        value = config[field]
        # bool은 int의 서브클래스라 port에 true가 들어오는 것을 막는다
        ok = isinstance(value, expected) and not (expected is int and isinstance(value, bool))
        if expected is str:
            ok = ok and bool(value.strip())
        if not ok:
            raise ConnectionConfigError(f"접속 설정 필드 형식 오류: {field}", (field,))
    if "port" in config and not 1 <= config["port"] <= 65535:
        raise ConnectionConfigError("포트는 1~65535 범위여야 합니다", ("port",))
    if "timeout_s" in config and config["timeout_s"] < 1:
        raise ConnectionConfigError("timeout_s는 양의 정수(초)여야 합니다", ("timeout_s",))
    return dict(config)


class OntologyService:
    def __init__(
        self,
        repository: MetadataRepository,
        credential_key: str,
        data_sources: DatasourceRegistry | None = None,
    ) -> None:
        self.repository = repository
        self.credential_key = credential_key
        # 데이터 소스 레지스트리. 지정하지 않으면 같은 인터페이스의 repository를 쓴다(테스트 fake).
        self.data_sources = data_sources if data_sources is not None else repository
        # 메타데이터 변경 트랜잭션 안에서 RDF 자동 행을 맞추는 함수
        # (repo, 이전 묶음, 작업자, 변경 ID).
        # 변경 목록 승인(ChangeDomains)과 CLI import가 지정한다. 없으면 RDF를 건드리지 않는다.
        self.rdf_sync = None

    # --- connections -------------------------------------------------------
    def register_connection(
        self, record: dict[str, Any], config: Any, pending_refs=()
    ) -> dict[str, Any]:
        _require(record, ("api_name", "name", "db_type"), "connection")
        db_type = record["db_type"]
        clean = validate_connection_config(db_type, config)
        if not self.credential_key:
            raise OntologyCredentialKeyError("DATASOURCE_CREDENTIAL_KEY가 필요합니다")
        try:
            ciphertext = encrypt_credential(json.dumps(clean), self.credential_key)
        except CredentialCryptoError as error:
            raise OntologyCredentialKeyError(str(error), "CREDENTIAL_KEY_INVALID") from error
        connection_id = record.get("id") or str(uuid.uuid4())
        folded_name = record["api_name"].casefold()
        for other in self.data_sources.list_connections():
            if other["id"] == connection_id and db_type == "mysql" and other["db_type"] != db_type:
                raise OntologyMetadataError("기존 연결을 MySQL로 전환할 수 없습니다")
            if other["api_name"].casefold() == folded_name and other["id"] != connection_id:
                raise OntologyMetadataError("같은 api_name의 connection이 이미 있습니다")
        self.data_sources.save_connection(
            {
                "id": connection_id,
                "api_name": record["api_name"],
                "name": record["name"],
                "db_type": db_type,
                "config_encrypted": ciphertext,
            },
            pending_refs,
        )
        return {
            "id": connection_id,
            "api_name": record["api_name"],
            "name": record["name"],
            "db_type": db_type,
        }

    def save_public_connection(self, connection_id: str | None, body: Any) -> dict[str, Any]:
        old = self.data_sources.get_connection(connection_id) if connection_id else None
        if connection_id and old is None:
            raise OntologyInputError("데이터 소스를 찾을 수 없습니다")
        if old and (old["api_name"] != body.api_name or old["db_type"] != body.db_type):
            raise OntologyInputError("등록된 API 이름과 DB 종류는 변경할 수 없습니다")
        if any(
            row["api_name"].casefold() == body.api_name.casefold() and row["id"] != connection_id
            for row in self.data_sources.list_connections()
        ):
            raise OntologyConnectionInputError(
                "CONNECTION_NAME_DUPLICATE",
                "같은 API 이름의 데이터 소스가 있습니다",
                [{"path": "body.apiName", "message": "이미 사용 중인 API 이름입니다"}],
            )
        record = {"api_name": body.api_name, "name": body.name, "db_type": body.db_type}
        if connection_id:
            record["id"] = connection_id
        # 데이터소스 자동 행(이름)은 그 연결을 쓰는 타입이 있을 때만 생기고 이름만 담는다. 그래서
        # 기존 연결의 이름이 바뀐 경우만 동기화 대기로 표시한다(새 연결은 아직 쓰는 타입이 없다).
        pending = [f"datasource:{connection_id}"] if old and old["name"] != body.name else []
        if body.config is None:
            if old is None:
                raise OntologyInputError("새 데이터 소스의 접속 정보를 입력하세요")
            self.data_sources.save_connection({**old, "name": body.name}, pending)
            return _public(record)
        try:
            result = self.register_connection(record, body.config, pending)
        except DuplicateDatasourceNameError as error:
            raise OntologyConnectionInputError(
                "CONNECTION_NAME_DUPLICATE",
                "같은 API 이름의 데이터 소스가 있습니다",
                [{"path": "body.apiName", "message": "이미 사용 중인 API 이름입니다"}],
            ) from error
        except ConnectionConfigError as error:
            raise OntologyConnectionInputError(
                "INVALID_INPUT",
                str(error),
                [{"path": f"body.config.{field}", "message": str(error)} for field in error.fields]
                or [{"path": "body.config", "message": str(error)}],
            ) from error
        except OntologyMetadataError as error:
            raise OntologyInputError(str(error)) from error
        return _public(result)

    def delete_public_connection(self, connection_id: str) -> None:
        try:
            self.data_sources.delete_connection(connection_id)
        except ValueError as error:
            raise OntologyConnectionInputError(
                "CONNECTION_IN_USE",
                "객체 타입이 참조 중이거나 참조를 확인할 수 없는 데이터 소스입니다. "
                "참조를 해제한 뒤 삭제하세요.",
            ) from error

    # --- metadata ----------------------------------------------------------
    def import_metadata(self, bundle: dict[str, Any]) -> None:
        from app.service.ontology_metadata import OntologyMetadataService

        try:
            OntologyMetadataService(self).import_metadata(bundle)
        except OntologyInputError as error:
            raise OntologyMetadataError(str(error)) from error

    @staticmethod
    def _normalize_type(record: dict[str, Any]) -> dict[str, Any]:
        out = _normalize(
            record,
            (
                "id",
                "api_name",
                "name",
                "datasource_connection_id",
                "datasource_schema",
                "datasource_table",
            ),
            _TYPE_DEFAULTS,
            "object_type",
        )
        try:
            validate_identifier(out["datasource_schema"], "datasource_schema")
            validate_identifier(out["datasource_table"], "datasource_table")
        except ValueError as error:
            raise OntologyMetadataError(f"object_type {out['api_name']}: {error}") from error
        return out

    @staticmethod
    def _normalize_property(record: dict[str, Any]) -> dict[str, Any]:
        out = _normalize(
            record,
            ("id", "api_name", "name", "object_type_id", "data_type", "datasource_column"),
            _PROPERTY_DEFAULTS,
            "property",
        )
        if out["data_type"] not in DATA_TYPES:
            raise OntologyMetadataError(
                f"property {out['api_name']}의 data_type은 {', '.join(DATA_TYPES)} 중 하나여야 함"
            )
        try:
            validate_identifier(out["datasource_column"], "datasource_column")
        except ValueError as error:
            raise OntologyMetadataError(f"property {out['api_name']}: {error}") from error
        return out

    @staticmethod
    def _normalize_link(record: dict[str, Any]) -> dict[str, Any]:
        out = _normalize(
            record,
            (
                "id",
                "api_name",
                "name",
                "inverse_api_name",
                "inverse_name",
                "source_type_id",
                "target_type_id",
                "via_property_id",
            ),
            {"description": None, "via_keys": None},
            "link",
        )
        cardinality = record.get("cardinality")
        if cardinality not in CARDINALITIES:
            raise OntologyMetadataError(
                f"link {out['api_name']}의 cardinality는 {', '.join(CARDINALITIES)}만 지원합니다"
            )
        out["cardinality"] = cardinality
        return out

    @staticmethod
    def _normalize_action(record: dict[str, Any]) -> dict[str, Any]:
        out = _normalize(
            record, ("id", "api_name", "name", "object_type_id"), _ACTION_DEFAULTS, "action"
        )
        schema = out["parameter_schema"]
        if schema is not None and not isinstance(schema, dict):
            raise OntologyMetadataError(
                f"action {out['api_name']}의 parameter_schema는 JSON object여야 합니다"
            )
        return out

    @staticmethod
    def _validate_type_properties(object_type: dict[str, Any], props: list[dict[str, Any]]) -> None:
        api_names = [p["api_name"] for p in props]
        if len(set(api_names)) != len(api_names):
            raise OntologyMetadataError(
                f"object_type {object_type['api_name']}에 중복 property api_name이 있습니다"
            )
        pk_count = sum(1 for p in props if p["is_primary_key"])
        if pk_count < 1:
            raise OntologyMetadataError(
                f"타입 {object_type['api_name']}의 PK 속성은 1개 이상이어야 합니다"
                f"(현재 {pk_count}개)"
            )
        pk_columns = [p["datasource_column"] for p in props if p["is_primary_key"]]
        if len(set(pk_columns)) != len(pk_columns):
            raise OntologyMetadataError(
                f"object_type {object_type['api_name']}의 primary key property들이 같은 "
                "물리 컬럼을 가리킵니다"
            )
        if sum(1 for p in props if p["is_title"]) != 1:
            raise OntologyMetadataError(
                f"object_type {object_type['api_name']}의 title property는 정확히 하나여야 합니다"
            )

    def check_link_constraint(
        self, link: dict[str, Any], types: dict[str, Any], props: dict[str, Any]
    ) -> None:
        """복합 참조 키를 원본 Oracle의 선언된 FK와 대조한다(선택 검증, AGENT-359).

        두 타입이 같은 Oracle 연결일 때만 본다. 같은 source 열 묶음을 대상 테이블의 다른 열로
        잇는 활성 FK가 있으면 짝이 잘못된 것이므로 거절한다. FK가 없거나 사전 조회를 못 하면
        통과시킨다: 선언되지 않은 관계(뷰·적재 테이블·다른 DB)도 등록할 수 있어야 한다.
        """
        source, target = types[link["source_type_id"]], types[link["target_type_id"]]
        if source["datasource_connection_id"] != target["datasource_connection_id"]:
            return
        connection = self.data_sources.get_connection(source["datasource_connection_id"])
        if not connection or connection.get("db_type") != "oracle":
            return
        physical = [
            (props[via]["datasource_column"], props[key]["datasource_column"])
            for via, key in stored_pairs(link)
        ]
        plan = SelectPlan(
            REFERENCE_SQL,
            {
                # 조회 SQL이 식별자를 따옴표로 감싸 그대로 쓰므로 사전 조회도 등록 값 그대로 쓴다.
                "source_owner": source["datasource_schema"],
                "source_table": source["datasource_table"],
                "target_owner": target["datasource_schema"],
                "target_table": target["datasource_table"],
            },
            REFERENCE_MAX_ROWS,
        )
        try:
            # 메타데이터 잠금 안에서 실행되므로 짧은 예산만 쓴다(넘으면 대조를 생략한다).
            rows = fetch_rows(
                connection,
                plan,
                self.credential_key,
                deadline=time.monotonic() + LINK_CONSTRAINT_CHECK_SECONDS,
            )
        except (DatasourceConfigError, DatasourceQueryError, DatasourceTimeoutError) as error:
            # 원문에 접속 정보가 섞일 수 있어 종류만 남긴다.
            logger.warning(
                "관계 %s의 Oracle FK 대조 생략: %s", link["api_name"], type(error).__name__
            )
            return
        name = contradicting_constraint(rows, physical)
        if name:
            raise OntologyInputError(
                f"관계 {link['api_name']}의 연결 속성 짝이 원본 Oracle 외래키 {name}과 다릅니다"
                "(같은 연결 컬럼이 대상의 다른 컬럼을 참조). 짝을 FK 정의대로 지정하세요"
            )

    @staticmethod
    def _validate_link(
        link: dict[str, Any],
        types_by_id: dict[str, dict[str, Any]],
        props_by_id: dict[str, dict[str, Any]],
        links_by_id: dict[str, dict[str, Any]],
    ) -> None:
        name = link["api_name"]
        if link["source_type_id"] not in types_by_id:
            raise OntologyMetadataError(f"link {name}의 source_type이 없습니다")
        if link["target_type_id"] not in types_by_id:
            raise OntologyMetadataError(f"link {name}의 target_type이 없습니다")
        for via_id in via_ids(link):
            via = props_by_id.get(via_id)
            if via is None or via["object_type_id"] != link["source_type_id"]:
                raise OntologyMetadataError(
                    f"link {name}의 via_property는 source_type의 property여야 합니다"
                )
        pairs = stored_pairs(link)
        if pairs and not link.get("is_deleted"):
            # 짝의 대상 속성은 대상 PK 전체이거나 PK 전체를 포함하는 UNIQUE 열 묶음이어야 한다
            # (import·레거시 VIA_KEYS 행도 같은 검증, AGENT-359).
            pk_ids = {
                p["id"]
                for p in props_by_id.values()
                if p["object_type_id"] == link["target_type_id"]
                and p["is_primary_key"]
                and not p.get("is_deleted")
            }
            targets = [t for _, t in pairs]
            problem = pair_targets_problem(targets, pk_ids)
            if pairs[0][0] != link["via_property_id"]:
                problem = "첫 연결 속성이 via_property_id여야 합니다"
            elif any(
                props_by_id.get(t, {}).get("object_type_id") != link["target_type_id"]
                for t in targets
            ):
                problem = "대상 속성은 대상 타입의 속성이어야 합니다"
            if problem:
                raise OntologyMetadataError(f"link {name}의 연결 속성 짝(via_keys): {problem}")
        for other in links_by_id.values():
            if other["id"] == link["id"]:
                continue
            if other["source_type_id"] == link["source_type_id"] and other["api_name"] == name:
                raise OntologyMetadataError(
                    f"같은 source_type에 중복 link api_name이 있습니다: {name}"
                )
            if (
                other["target_type_id"] == link["target_type_id"]
                and other["inverse_api_name"] == link["inverse_api_name"]
            ):
                raise OntologyMetadataError(
                    "같은 target_type에 중복 inverse_api_name이 있습니다: "
                    f"{link['inverse_api_name']}"
                )

    # --- public metadata DTO ------------------------------------------------
    def public_connections(self) -> list[dict[str, Any]]:
        return [_public(row) for row in self.data_sources.list_connections()]

    def public_types(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        return [
            listed_type(row)
            for row in self.repository.list_types()
            if include_hidden or _visible(row)
        ]

    def rename_type(
        self, type_api_name: str, name: str, actor: str = "legacy-api"
    ) -> dict[str, Any]:
        name = name.strip()
        # NAME VARCHAR2(200)의 BYTE 의미에서도 한글이 안전하게 저장되도록 제한한다.
        if not name or len(name.encode("utf-8")) > 200 or any(ord(c) < 32 for c in name):
            raise OntologyInputError(
                "타입 이름은 공백이 아닌 UTF-8 200바이트 이내의 한 줄이어야 합니다"
            )
        from app.service.ontology_metadata import OntologyMetadataService
        from app.service.ontology_metadata_models import TypePatch, TypeUpdate

        record = self.repository.get_type(type_api_name)
        if record is None:
            raise OntologyTypeNotFoundError(type_api_name)
        OntologyMetadataService(self).change(
            "update_type",
            TypeUpdate(expected_revision=record["revision"], changes=TypePatch(name=name)),
            record["id"],
            actor=actor,
        )
        return {"id": record["id"], "apiName": type_api_name, "name": name}

    def public_schema_catalog(self, type_api_names: list[str] | None):
        bundles = self.repository.list_type_bundles()
        try:
            return build_schema_catalog(bundles, type_api_names)
        except ValueError as error:
            raise OntologyInputError(str(error)) from None

    def public_type_detail(
        self, type_api_name: str, include_hidden: bool = False
    ) -> dict[str, Any]:
        bundle = self.repository.get_type_bundle(type_api_name)
        if bundle is None or not (include_hidden or _visible(bundle["object_type"])):
            raise OntologyTypeNotFoundError(type_api_name)
        types_by_id = {
            t["id"]: t for t in self.repository.list_types() if include_hidden or _visible(t)
        }

        def type_name(type_id: str) -> str | None:
            found = types_by_id.get(type_id)
            return found["api_name"] if found else None

        connections = {c["id"]: c for c in self.data_sources.list_connections()}
        bundles = {bundle["object_type"]["id"]: bundle}
        links = []
        for link in sorted(bundle["links"], key=lambda item: item["api_name"]):
            # 숨김 타입을 가리키는 관계는 공개 응답에서 뺀다.
            if not {link["source_type_id"], link["target_type_id"]} <= types_by_id.keys():
                continue
            public = _public(link)
            if public.get("viaKeys") is None:
                public.pop("viaKeys", None)  # 단일 키 관계 응답은 이전 버전과 같게 둔다
            public["sourceTypeApiName"] = type_name(link["source_type_id"])
            public["targetTypeApiName"] = type_name(link["target_type_id"])
            # 건너편 타입 상세를 다시 조회하지 않고도 JOIN SQL을 쓸 수 있게 한다.
            for type_id in (link["source_type_id"], link["target_type_id"]):
                if type_id not in bundles:
                    bundles[type_id] = self.repository.get_type_bundle(type_name(type_id))
            source, target = bundles[link["source_type_id"]], bundles[link["target_type_id"]]
            via = next(
                (p for p in source["properties"] if p["id"] == link["via_property_id"]), None
            )
            public["viaPropertyApiName"] = via["api_name"] if via else None
            if via:
                target_pks = pk_properties(target["properties"])
                by_id = {p["id"]: p for p in [*source["properties"], *target["properties"]]}
                public.update(
                    link_join(
                        source["object_type"],
                        target["object_type"],
                        via,
                        next(iter(target_pks), None),
                        connections,
                        [(by_id[v], by_id[t]) for v, t in pairs_for(link, target_pks)],
                    )
                )
            links.append(public)
        return {
            "objectType": _public(bundle["object_type"]),
            "datasource": _datasource(
                connections.get(bundle["object_type"]["datasource_connection_id"])
            ),
            "instanceIri": instance_iri_info(
                bundle["object_type"], pk_properties(bundle["properties"])
            ),
            "properties": [
                _public(p)
                for p in sorted(bundle["properties"], key=lambda item: item["api_name"])
                if include_hidden or _visible(p)
            ],
            "links": links,
            "actions": [
                _public(a) for a in sorted(bundle["actions"], key=lambda item: item["api_name"])
            ],
        }

    # --- instances ------------------------------------------------------------
    def query_instances(self, type_api_name: str, query: InstanceListQuery) -> dict[str, Any]:
        context = self._context(type_api_name)
        shown, columns = context.select(query.properties)
        filters = _conditions(query.filters, context)
        enforce_range(context, query.filters)
        limit = query.limit
        arguments = {"type": type_api_name, **query.model_dump(mode="json", exclude_unset=True)}
        across = self._link_conditions(context, query.link_filters)
        rows = []
        if across is not None:
            rows = self._fetch(
                context, {}, limit + 1, query.offset, filters=[*filters, *across], columns=columns
            )
        page = _page(context, rows, limit, query.offset, shown, "query_objects", arguments)
        if query.hops:
            self._attach_links(context, rows[:limit], page)
        return page

    def _link_conditions(
        self, context: _TypeContext, link_filters: LinkFilters
    ) -> list[tuple[str, str, Any]] | None:
        """정방향 관계 건너편 조건을 연결 컬럼 IN 조건으로 바꾼다. 맞는 대상이 없으면 None."""
        if not link_filters:
            return []
        types_by_id = {t["id"]: t for t in self.repository.list_types()}
        # 관계 건너편 조건은 SQL을 실행하기 전에 모두 검증한다.
        across = []
        for name, items in link_filters.items():
            link = next(
                (
                    k
                    for k in context.bundle["links"]
                    if k["source_type_id"] == context.type_id
                    and k["api_name"] == name
                    and _visible(types_by_id.get(k["target_type_id"], {}))
                ),
                None,
            )
            via = context.props_by_id.get(link["via_property_id"]) if link else None
            if via is None:
                raise OntologyInputError(f"현재 객체 타입의 정방향 관계가 아닙니다: {name}")
            if link.get("via_keys"):
                raise OntologyInputError(
                    f"복합 PK 대상 관계({name})는 link_filters를 지원하지 않습니다. "
                    "타입 상세의 조인 키로 원본 SQL을 실행해 건너편을 조회하세요"
                )
            target = self._context_by_id(link["target_type_id"], types_by_id)
            if target.range_required:
                head = _link_head(link, True, target.api_name)
                raise OntologyRangeError(
                    "RANGE_CONSTRAINED",
                    _range_blocked(target),
                    {"next": _raw_sql_next(target, head, via["api_name"])},
                )
            across.append((name, via, target, _conditions(items, target)))
        result = []
        for name, via, target, conditions in across:
            # 100건까지만 PK를 모은다. 넘으면 일부만 쓰지 않고 조건을 좁히게 한다.
            most = 100
            pk_column = target.pk["datasource_column"]
            found = self._fetch(target, {}, most + 1, 0, filters=conditions, columns=[pk_column])
            if len(found) > most:
                raise OntologyRangeError(
                    "LINK_FILTER_TOO_MANY",
                    f"{name} 조건에 맞는 {target.api_name}이(가) {most}건을 넘습니다. "
                    "조건을 더 좁히세요",
                    {"link": name, "targetType": target.api_name, "maxTargets": most},
                )
            keys = [_comparable(row[pk_column], via["data_type"]) for row in found]
            keys = [key for key in keys if key is not _NO_MATCH]
            if not keys:
                return None
            result.append((via["datasource_column"], "in", keys))
        return result

    def _attach_links(
        self, context: _TypeContext, rows: list[dict[str, Any]], page: dict[str, Any]
    ) -> None:
        """목록 행에 정방향 관계 대상을 붙인다. 관계마다 대상 PK IN 조회를 한 번씩만 실행한다.

        역방향은 붙이지 않는다. 행마다 건수 제한을 걸 수 없어 한 번의 IN 조회로는 결과가
        한 행에 몰릴 수 있고, 건너편이 범위 제약 타입인 경우가 많다. 원본 SQL로 안내한다.
        """
        types_by_id = {t["id"]: t for t in self.repository.list_types()}
        skipped = []
        messages = {
            "HOP_RULE": f"{context.api_name}은(는) 관계를 따라가지 않도록 설정된 타입입니다. "
            "필요한 관계만 next.readFirst의 조인 키와 items[].id로 원본 SQL을 실행해 조회하세요",
            "LIST_REVERSE": "목록 조회는 역방향 관계를 붙이지 않습니다. "
            "next.readFirst의 조인 키와 items[].id로 원본 SQL을 실행해 조회하세요",
            "COMPOSITE_KEY": "복합 PK 대상 관계는 목록에서 붙이지 않습니다. "
            "next.readFirst의 조인 키와 items[].id로 원본 SQL을 실행해 조회하세요",
        }

        def skip(head: dict[str, Any], reason: str, message: str | None = None, *following) -> None:
            # following을 주지 않으면 원본 SQL 조회를 안내한다. None이면 이어서 조회할 수 없다.
            call = following[0] if following else _related_sql_next(context, head)
            head["truncated"] = _truncated(reason, 0, message or messages[reason], call)
            skipped.append(head)

        for item in page["items"]:
            item["links"] = []
        for link in context.bundle["links"]:
            source_id, target_id = link["source_type_id"], link["target_type_id"]
            if not _visible(types_by_id.get(source_id, {})) or not _visible(
                types_by_id.get(target_id, {})
            ):
                continue
            if target_id == context.type_id:
                source, problem = self._linked_context(source_id, types_by_id)
                head = _link_head(link, False, types_by_id[source_id]["api_name"])
                # 범위 제약을 먼저 본다: 범위 제약 타입은 기간 조건까지 넣은 원본 SQL이 필요하다.
                if source is None:
                    skip(head, "METADATA_ERROR", problem, None)
                elif source.range_required:
                    following = _raw_sql_next(source, head, _first_pk(context)["api_name"])
                    skip(head, "RANGE_CONSTRAINED", _range_blocked(source), following)
                elif context.max_hops == 0:
                    skip(head, "HOP_RULE")
                else:
                    skip(head, "LIST_REVERSE")
            if source_id != context.type_id:
                continue
            via = context.props_by_id.get(link["via_property_id"])
            if via is None:
                raise OntologyMetadataError(f"link {link['api_name']}의 via_property가 없습니다")
            target, problem = self._linked_context(target_id, types_by_id)
            head = _link_head(link, True, types_by_id[target_id]["api_name"])
            if target is None:
                skip(head, "METADATA_ERROR", problem, None)
                continue
            if target.range_required:
                following = _raw_sql_next(target, head, via["api_name"])
                skip(head, "RANGE_CONSTRAINED", _range_blocked(target), following)
                continue
            if context.max_hops == 0:
                skip(head, "HOP_RULE")
                continue
            pairs = stored_pairs(link)
            if pairs and (target.composite or target.pk["id"] not in target_ids(link)):
                # 복합 PK 대상은 한 열 IN으로 묶을 수 없어 행마다 조회가 필요하다.
                skip(head, "COMPOSITE_KEY")
                continue
            # 대상 PK에 열을 더한 UNIQUE 묶음(AGENT-359)은 PK 짝으로 한 번에 읽고 나머지 짝을 행마다
            # 비교한다(모든 짝 AND). PK가 유일하므로 PK로 읽은 한 행 밖에는 후보가 없다.
            key_via = (
                context.props_by_id[next(v for v, t in pairs if t == target.pk["id"])]
                if pairs
                else via
            )
            others = [
                (context.props_by_id[v], target.props_by_id[t])
                for v, t in pairs
                if t != target.pk["id"]
            ]
            pk_column, pk_type = target.pk["datasource_column"], target.pk["data_type"]
            # 연결 값을 대상 PK의 data_type으로 맞춘다. 바꿀 수 없는 값은 대상이 없는 것으로 본다.
            row_keys = [_comparable(row.get(key_via["datasource_column"]), pk_type) for row in rows]
            keys = list(dict.fromkeys(k for k in row_keys if k is not None and k is not _NO_MATCH))
            found: dict[Any, dict[str, Any]] = {}
            # 모르는 db_type은 조회 단계(fetch_rows)가 설정 오류로 알린다.
            size = IN_LIMITS.get(target.connection["db_type"], 100)
            for start in range(0, len(keys), size):
                chunk = keys[start : start + size]
                with _relation_errors(head):
                    hits = self._fetch(
                        target, {}, len(chunk) + 1, 0, filters=[(pk_column, "in", chunk)]
                    )
                if len(hits) > len(chunk):
                    raise OntologyMetadataError(
                        f"link {link['api_name']}의 대상 primary key가 유일하지 않습니다"
                    )
                # 드라이버 타입이 달라도(Decimal·float·int) 같은 값이면 맞도록 instance_id
                # 문자열로 맞춰 대응시킨다. 단건 정방향 조회와 결과가 같아진다.
                found.update((instance_id_text(hit[pk_column], pk_type), hit) for hit in hits)
            for item, row, key in zip(page["items"], rows, row_keys, strict=True):
                head = _link_head(link, True, target.api_name)
                hit = None
                if key is not None and key is not _NO_MATCH:
                    hit = found.get(instance_id_text(key, pk_type))
                if hit is not None and not all(
                    _same_value(row.get(v["datasource_column"]), hit.get(t["datasource_column"]), t)
                    for v, t in others
                ):
                    hit = None
                head["value"] = target.envelope(hit) if hit else None
                item["links"].append(head)
        if skipped:
            page["unexpandedLinks"] = skipped

    def list_instances(self, type_api_name: str, limit: int, offset: int) -> dict[str, Any]:
        context = self._context(type_api_name)
        enforce_range(context, [])
        rows = self._fetch(context, {}, limit + 1, offset)  # 한 행 더 읽어 hasMore 계산
        return _page(
            context,
            rows,
            limit,
            offset,
            context.properties,
            "query_objects",
            {"type": type_api_name},
        )

    def build_instance_iris(self, type_api_name: str, keys: list[Any]) -> dict[str, Any]:
        """원본 SQL 결과의 PK 값에서 인스턴스 IRI를 만든다. DB를 조회하지 않고 기존 규칙만 쓴다.

        keys의 각 항목은 PK 값(문자열·숫자, PK가 하나인 타입만) 또는 {PK 속성 apiName: 값}이다.
        복합 PK는 모든 PK 속성 이름이 필요하다. 규칙에 맞지 않는 값은 고치지 않고 항목별
        오류로 돌려준다.
        """
        context = self._context(type_api_name)
        results = []
        for index, item in enumerate(keys):
            try:
                instance_id = self._named_instance_id(context, item)
                results.append(
                    {
                        "index": index,
                        "instanceId": instance_id,
                        "iri": context.iri_prefix + instance_tail(context.pks, instance_id),
                    }
                )
            except OntologyInputError as error:
                results.append({"index": index, "input": item, "error": str(error)})
        return {
            "type": context.api_name,
            "instanceIri": instance_iri_info(context.bundle["object_type"], context.pks),
            "results": results,
            "errorCount": sum(1 for row in results if "error" in row),
        }

    @staticmethod
    def _named_instance_id(context: _TypeContext, item: Any) -> str:
        """PK 값 하나 또는 {PK 속성 apiName: 값}에서 instance_id를 만든다."""
        names = [p["api_name"] for p in context.pks]
        if isinstance(item, dict):
            if set(item) != set(names):
                raise OntologyInputError(
                    f"키 이름이 맞지 않습니다. 필요한 이름: {', '.join(names)}, "
                    f"받은 이름: {', '.join(item) or '없음'}"
                )
            values = item
        elif not context.composite:
            values = {names[0]: item}
        else:
            raise OntologyInputError(
                f"복합 PK 타입에는 모든 키 이름({', '.join(names)})을 가진 객체가 필요합니다"
            )
        texts = []
        for pk in context.pks:
            try:
                texts.append(pk_text(values[pk["api_name"]], pk["data_type"]))
            except OntologyInputError as error:
                if context.composite:
                    raise OntologyInputError(f"{pk['api_name']}: {error}") from None
                raise
        instance_id = texts[0] if len(texts) == 1 else "/".join(quote(t, safe="") for t in texts)
        if len(instance_id) > MAX_INSTANCE_ID:
            raise OntologyInputError(
                f"instance_id가 {MAX_INSTANCE_ID}자를 넘습니다. 값이 너무 깁니다"
            )
        return instance_id

    def type_classes(self) -> list[dict[str, Any]]:
        """등록된(보이는) 타입의 RDF 클래스 목록. 메타데이터에서 읽는다(선언 행 없음)."""
        return [
            {
                "iri": type_class_iri(t["api_name"]),
                "apiName": t["api_name"],
                "name": t["name"],
                "source": "table_type",
            }
            for t in sorted(self.repository.list_types(), key=lambda item: item["api_name"])
            if _visible(t)
        ]

    def metadata_source_refs(self) -> set[str]:
        """지금 메타데이터에 있는 항목의 RDF 출처 식별자(원본 없음 판단용, 숨김 포함·삭제 제외)."""
        from app.service.ontology_rdf_table_source import metadata_refs

        return metadata_refs(
            self.repository.list_type_bundles(), self.data_sources.list_connections()
        )

    def table_relations(self) -> list[dict[str, Any]]:
        """등록된 테이블 관계를 RDF 관계로 본 목록(정방향·역방향). 메타데이터에서 읽는다."""
        from app.service.ontology_rdf_relations import table_relations

        relations = table_relations(self.repository.list_type_bundles())
        return sorted(relations.values(), key=lambda item: item["iri"])

    def rdf_term_metadata(self, iri: str) -> dict[str, Any]:
        """어휘 상세용: IRI 하나가 등록 타입 클래스·테이블 관계면 그 메타데이터.

        전체 목록을 만들지 않는다. 클래스는 타입 한 행, 관계는 출발 타입 묶음 하나와 타입 목록
        (대상 타입 이름 확인, 속성·링크는 읽지 않음)만 읽는다.
        """
        from urllib.parse import unquote

        from app.service.ontology_rdf_relations import LINK_SEGMENT, table_relations

        link_base = iri_prefix(LINK_SEGMENT)
        if iri.startswith(link_base):
            parts = iri[len(link_base) :].split("/")
            if len(parts) not in (2, 3) or parts[2:] not in ([], ["inverse"]):
                return {}
            bundle = self.repository.get_type_bundle(unquote(parts[0]))
            if bundle is None:
                return {}
            others = [
                {"object_type": row, "links": []}
                for row in self.repository.list_types()
                if row["id"] != bundle["object_type"]["id"]
            ]
            relation = table_relations([bundle, *others]).get(iri)
            return {"relation": relation} if relation else {}
        base = type_class_iri("")  # 타입 클래스 주소 앞부분 `{base}/`
        name = iri[len(base) :] if iri.startswith(base) else ""
        if not name or "/" in name:
            return {}
        record = self.repository.get_type(unquote(name))
        if record is None or not _visible(record) or type_class_iri(record["api_name"]) != iri:
            return {}
        return {
            "typeClass": {
                "iri": iri,
                "apiName": record["api_name"],
                "name": record["name"],
                "source": "table_type",
            }
        }

    def instance_id_from_key(self, type_api_name: str, key: dict[str, Any]) -> str:
        """{PK 속성 apiName: 값}에서 instance_id를 만든다(DB 조회 없음). 맞지 않으면 입력 오류."""
        context = self._context(type_api_name)
        return self._named_instance_id(context, key)

    def path_instance_id(self, type_api_name: str, decoded: str, raw_tail: str | None) -> str:
        """REST 경로의 instance_id. 복합 PK 타입은 %2F가 풀리기 전의 원본 꼬리를 쓴다."""
        if raw_tail and "/" in decoded and self._context(type_api_name).composite:
            return raw_tail
        return decoded

    def get_instance(
        self,
        type_api_name: str,
        instance_id: str,
        link_limit: int,
        hops: int = 1,
        properties: list[str] | None = None,
    ) -> dict[str, Any]:
        context = self._context(type_api_name)
        shown, columns = context.select(properties)
        key = instance_key(context.pks, instance_id)
        pk_value = None if context.composite else next(iter(key.values()))
        rows = self._fetch(context, key, 2, 0, columns=columns)
        if not rows:
            raise OntologyInstanceNotFoundError(instance_id)
        if len(rows) > 1:
            raise OntologyMetadataError(
                f"object_type {type_api_name}의 primary key가 유일하지 않습니다"
            )
        row = rows[0]
        result = {"instance": context.envelope(row, shown), "links": []}
        if hops == 0:
            return result
        types_by_id = {t["id"]: t for t in self.repository.list_types()}
        # 숨김 타입과의 관계는 에이전트 결과에서 제외한다.
        links = [
            link
            for link in context.bundle["links"]
            if all(
                _visible(types_by_id.get(type_id, {}))
                for type_id in (link["source_type_id"], link["target_type_id"])
            )
        ]
        for link in links:
            for forward in (True, False):
                if link["source_type_id" if forward else "target_type_id"] != context.type_id:
                    continue
                if not forward and context.composite and not link.get("via_keys"):
                    continue  # 복합 PK 타입은 join_keys 없이는 관계의 대상이 될 수 없다
                other_id = link["target_type_id" if forward else "source_type_id"]
                other, problem = self._linked_context(other_id, types_by_id)
                head = _link_head(link, forward, types_by_id[other_id]["api_name"])
                if other is None:
                    # 건너편 타입의 저장된 조회 제약이 깨져 있으면 이 관계만 표시하고 넘어간다.
                    head["truncated"] = _truncated("METADATA_ERROR", 0, problem, None)
                    result["links"].append(head)
                    continue
                via = (context if forward else other).props_by_id.get(link["via_property_id"])
                if via is None:
                    raise OntologyMetadataError(
                        f"link {link['api_name']}의 via_property가 없습니다"
                    )
                composite_link = bool(link.get("via_keys"))
                match = None
                if composite_link:
                    # 복합 PK 대상 관계: 연결 속성 짝 전체로 조건을 만든다(AGENT-346).
                    source_ctx, target_ctx = (context, other) if forward else (other, context)
                    match = _link_match(
                        link,
                        forward,
                        source_ctx,
                        target_ctx,
                        row,
                        instance_key(context.pks, instance_id),
                    )
                    join_value = next(iter(match.values())) if isinstance(match, dict) else None
                    key = _NO_MATCH if match is _NO_MATCH else match
                else:
                    join_value = row.get(via["datasource_column"]) if forward else pk_value
                    # 조회 조건 값은 비교 대상 속성(정방향: 대상 PK, 역방향: 연결 속성)에 맞춘다.
                    key = _comparable(join_value, (other.pk if forward else via)["data_type"])
                if forward and join_value is None:
                    # 연결 값이 없으면 따라갈 대상이 없다.
                    pass
                elif other.range_required:
                    # 범위 제약을 먼저 본다: 기간 조건까지 넣은 원본 SQL이 필요하다.
                    if not forward:
                        head.update(
                            constrained=True,
                            type=other.api_name,
                            viaProperty=via["api_name"],
                            rangeProperty=other.range_property["api_name"],
                            maxRangeDays=other.max_range_days,
                        )
                    head["truncated"] = _truncated(
                        "RANGE_CONSTRAINED",
                        0,
                        _range_blocked(other),
                        _raw_sql_next(
                            other,
                            head,
                            (via if forward else _first_pk(context))["api_name"],
                            # 복합 관계는 값이 여러 개라 한 값만 주면 속성과 짝이 어긋난다.
                            # 짝 전체는 readFirst의 타입 상세(joinKeys)에서 읽는다.
                            None if composite_link else join_value,
                        ),
                    )
                elif context.max_hops == 0:
                    # 타입 홉 규칙: 이 타입에서는 관계를 따라가지 않고 조회 방법만 알려 준다.
                    head["truncated"] = _truncated(
                        "HOP_RULE",
                        0,
                        f"{context.api_name}은(는) 관계를 따라가지 않도록 설정된 타입입니다. "
                        "필요한 관계만 next대로 원본 SQL을 실행해 조회하세요",
                        _related_sql_next(context, head, instance_id),
                    )
                elif key is _NO_MATCH:
                    # 형식을 맞출 수 없는 값은 같은 값일 수 없다. 조회하지 않고 대상 없음으로 둔다.
                    if not forward and link["cardinality"] != "one_to_one":
                        head["value"] = []
                elif forward:
                    with _relation_errors(head):
                        head = self._forward_link(
                            link, head, key, other, match if composite_link else None
                        )
                else:
                    with _relation_errors(head):
                        head = self._reverse_link(
                            link,
                            head,
                            via,
                            key,
                            link_limit,
                            other,
                            context,
                            instance_id,
                            match if composite_link else None,
                        )
                result["links"].append(head)
        return result

    def query_related(
        self,
        type_api_name: str,
        instance_id: str,
        relation: str,
        direction: str,
        query: ObjectQuery,
    ) -> dict[str, Any]:
        context = self._context(type_api_name)
        source_key = "source_type_id" if direction == "forward" else "target_type_id"
        name_key = "api_name" if direction == "forward" else "inverse_api_name"
        link = next(
            (
                item
                for item in context.bundle["links"]
                if item[source_key] == context.type_id and item[name_key] == relation
            ),
            None,
        )
        if direction not in ("forward", "reverse") or link is None:
            raise OntologyInputError("현재 객체 타입에 속하지 않는 관계입니다")
        types = {t["id"]: t for t in self.repository.list_types()}
        target_id = link["target_type_id"] if direction == "forward" else link["source_type_id"]
        if not _visible(types.get(target_id, {})):
            raise OntologyInputError("현재 객체 타입에 속하지 않는 관계입니다")
        target = self._context_by_id(target_id, types)
        via = (context if direction == "forward" else target).props_by_id.get(
            link["via_property_id"]
        )
        if via is None:
            raise OntologyMetadataError("관계 연결 속성이 없습니다")
        key = instance_key(context.pks, instance_id)
        pk_value = None if context.composite else next(iter(key.values()))
        if target.range_required:
            # 범위 제약 타입은 관계로 연결하지 않는다. 어떤 SQL도 실행하지 않고 원본 SQL로 안내한다.
            forward = direction == "forward"
            head = _link_head(link, forward, target.api_name)
            raise OntologyRangeError(
                "RANGE_CONSTRAINED",
                _range_blocked(target),
                {
                    "next": _raw_sql_next(
                        target,
                        head,
                        (via if forward else _first_pk(context))["api_name"],
                        None if forward else pk_value,
                    )
                },
            )
        shown, columns = target.select(query.properties)
        filters = _conditions(query.filters, target)
        limit = query.limit
        origin_columns = [p["datasource_column"] for p in context.pks]
        composite_link = bool(link.get("via_keys"))
        if direction == "forward":
            via_props = [context.props_by_id[v] for v in via_ids(link)] if composite_link else [via]
            origin_columns.extend(p["datasource_column"] for p in via_props)
        elif composite_link:
            # 역방향은 이 행의 짝 대상 열 값으로 source를 찾는다(UNIQUE 묶음의 PK 밖 열 포함).
            origin_columns.extend(
                context.props_by_id[t]["datasource_column"] for t in target_ids(link)
            )
        rows = self._fetch(context, key, 2, 0, columns=list(dict.fromkeys(origin_columns)))
        if not rows:
            raise OntologyInstanceNotFoundError(instance_id)
        if len(rows) != 1:
            raise OntologyMetadataError("원본 객체의 primary key가 유일하지 않습니다")
        if composite_link:
            # 복합 PK 대상 관계: 연결 속성 짝 전체로 조건을 만든다(AGENT-346).
            forward = direction == "forward"
            source_ctx, target_ctx = (context, target) if forward else (target, context)
            match = _link_match(link, forward, source_ctx, target_ctx, rows[0], key)
        else:
            value = rows[0].get(via["datasource_column"]) if direction == "forward" else pk_value
            compared = target.pk if direction == "forward" else via
            column = compared["datasource_column"]
            value = _comparable(value, compared["data_type"])
            match = None if value is None or value is _NO_MATCH else {column: value}
        # 검색 조건과 별도로 관계 범위를 고정해 다른 객체의 행이 섞이지 않게 한다.
        related = (
            []
            if not isinstance(match, dict)
            else self._fetch(
                target, match, limit + 1, query.offset, filters=filters, columns=columns
            )
        )
        arguments = {
            "type": type_api_name,
            "instance_id": instance_id,
            "relation": relation,
            "direction": direction,
            **query.model_dump(mode="json", exclude_unset=True),
        }
        return _page(
            target, related, limit, query.offset, shown, "query_related", arguments
        )

    def _context(self, type_api_name: str) -> _TypeContext:
        bundle = self.repository.get_type_bundle(type_api_name)
        if bundle is None:
            raise OntologyTypeNotFoundError(type_api_name)
        if not _visible(bundle["object_type"]):
            raise OntologyTypeNotFoundError(type_api_name)
        connection = self.data_sources.get_connection(
            bundle["object_type"]["datasource_connection_id"]
        )
        if connection is None:
            raise OntologyMetadataError(f"object_type {type_api_name}의 connection이 없습니다")
        return _TypeContext(bundle, connection)

    def _context_by_id(self, type_id: str, types_by_id: dict[str, dict[str, Any]]) -> _TypeContext:
        found = types_by_id.get(type_id)
        if found is None:
            raise OntologyMetadataError(f"link가 참조하는 object_type이 없습니다: {type_id}")
        return self._context(found["api_name"])

    def _linked_context(
        self, type_id: str, types_by_id: dict[str, dict[str, Any]]
    ) -> tuple[_TypeContext | None, str | None]:
        """관계 건너편 타입. 그 타입의 저장된 조회 제약이 깨져 있으면 (None, 이유)를 준다."""
        try:
            return self._context_by_id(type_id, types_by_id), None
        except OntologyConstraintError as error:
            return None, str(error)

    def _fetch(
        self,
        context: _TypeContext,
        match: dict[str, Any],
        limit: int,
        offset: int,
        *,
        filters: list[tuple[str, str, Any]] | None = None,
        columns: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.credential_key:
            raise OntologyCredentialKeyError("DATASOURCE_CREDENTIAL_KEY가 설정되지 않았습니다")
        # 조건에 쓰는 컬럼은 돌려줄 속성이 아니어도 읽는다(build_select가 조회 컬럼만 허용).
        columns = list(
            dict.fromkeys([*(columns or context.columns), *(c for c, _, _ in filters or [])])
        )
        try:
            plan = build_select(
                context.connection["db_type"],
                context.schema,
                context.table,
                columns,
                match=match,
                order_by=(
                    tuple(p["datasource_column"] for p in context.pks)
                    if context.composite
                    else context.pk["datasource_column"]
                ),
                limit=limit,
                offset=offset,
                filters=filters,
            )
        except ValueError as error:
            raise OntologyMetadataError(
                f"object_type {context.api_name}의 물리 식별자가 올바르지 않습니다"
            ) from error
        from app.config.settings import get_settings

        # 서비스 생성자 계약을 바꾸지 않고 실행 중 설정(timeout)을 따르도록 호출 시점에 읽는다.
        # DB별 기본값이며, 연결 config의 timeout_s가 있으면 fetch_rows가 그 값을 쓴다.
        settings = get_settings()
        if context.connection["db_type"] == "sqream":
            timeout_s = settings.sqream_query_timeout_seconds
        else:
            timeout_s = settings.datasource_query_timeout_seconds
        try:
            options = {"timeout_s": timeout_s}
            deadline = _QUERY_DEADLINE.get()
            if deadline is not None:
                options["deadline"] = deadline
            return fetch_rows(context.connection, plan, self.credential_key, **options)
        except DatasourceConfigError as error:
            raise OntologyMetadataError(f"객체 타입 {context.api_name}: {error}") from error
        except DatasourceTimeoutError as error:
            raise OntologyQueryTimeoutError(error.timeout_s) from error
        except DatasourceQueryError as error:
            # 예외 본문은 싣지 않는다. reason은 드라이버 원문을 뺀 서버 생성 문구다.
            reason = error.reason or "데이터 소스 조회 실패"
            raise OntologyDatasourceError(f"객체 타입 {context.api_name}: {reason}") from error

    def _forward_link(
        self,
        link: dict[str, Any],
        result: dict[str, Any],
        value: Any,
        target: _TypeContext,
        match: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        match = match or {target.pk["datasource_column"]: value}
        rows = self._fetch(target, match, 2, 0)
        if len(rows) > 1:
            raise OntologyMetadataError(f"link {link['api_name']}의 대상 인스턴스가 여러 행입니다")
        result["value"] = target.envelope(rows[0]) if rows else None
        return result

    def _reverse_link(
        self,
        link: dict[str, Any],
        result: dict[str, Any],
        via: dict[str, Any],
        pk_value: Any,
        link_limit: int,
        source: _TypeContext,
        origin: _TypeContext,
        instance_id: str,
        match: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        match = match or {via["datasource_column"]: pk_value}
        if link["cardinality"] == "one_to_one":
            rows = self._fetch(source, match, 2, 0)
            if len(rows) > 1:
                raise OntologyMetadataError(
                    f"one_to_one link {link['api_name']}의 역방향 결과가 여러 행입니다"
                )
            result["value"] = source.envelope(rows[0]) if rows else None
            return result
        rows = self._fetch(source, match, link_limit + 1, 0)
        result["value"] = [source.envelope(item) for item in rows[:link_limit]]
        result["hasMore"] = len(rows) > link_limit
        if result["hasMore"]:
            result["truncated"] = _truncated(
                "LINK_LIMIT",
                link_limit,
                f"{link_limit}건만 돌려주었습니다. 나머지는 next대로 원본 SQL을 실행해 조회하세요",
                _related_sql_next(origin, result, instance_id),
            )
        return result
