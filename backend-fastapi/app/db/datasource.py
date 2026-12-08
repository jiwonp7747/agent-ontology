"""데이터 소스 레지스트리 — 물리 DB 접속정보(PJT_DATASOURCE)와 물리 조회 경계.

온톨로지(개념 계층)와 DB_QUERY 노드(물리 접근 계층)가 함께 쓰는 하부 인프라다. 오브젝트 타입을
알지 않는다. 외부 연결은 기본적으로 조회마다 열고 닫는다(pool 없음).
"""

from __future__ import annotations

import json
import logging
import math
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

import oracledb

from app.common.credential_crypto import CredentialCryptoError, decrypt_credential
from app.db import ontology_rdf_sync_pending_repository as rdf_sync_pending
from app.db.database import get_connection_pool, initialize_oracle_client
from app.db.metadata_rows import _from_db, _upsert, select_list
from app.db.oracle_errors import translate_errors
from app.db.rows import all_mappings, one_mapping

DbType = Literal["oracle", "sqream"]
_DB_TYPES = ("oracle", "sqream")
_ORACLE_CONNECT_TIMEOUT = 10.0
# 호출자가 기본값을 주지 않을 때 쓰는 DB별 조회 timeout(초). 연결 config의 timeout_s가 우선한다.
_DEFAULT_TIMEOUT_S = {"oracle": 30, "sqream": 600}
# Oracle call_timeout 초과: thin DPY-4024, thick DPI-1067.
_ORACLE_TIMEOUT_CODES = ("DPY-4024", "DPI-1067")

logger = logging.getLogger(__name__)

_TABLE = "PJT_DATASOURCE"
DATA_SOURCE_COLUMNS = ("id", "api_name", "name", "db_type", "config_encrypted")


class DatasourceConfigError(ValueError):
    """접속 설정·암호문·드라이버 구성이 잘못된 경우(운영자 조치 대상)."""


class DatasourceQueryError(RuntimeError):
    """외부 DB 연결·조회 실패(일시 장애로 취급).

    reason은 응답에 실어도 되는 서버 생성 문구이며 드라이버 메시지 원문은 담지 않는다.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class DatasourceTimeoutError(DatasourceQueryError):
    """조회가 timeout 안에 끝나지 않아 클라이언트 대기를 끊었다. 서버 쿼리는 계속될 수 있다."""

    def __init__(self, message: str, timeout_s: float) -> None:
        super().__init__(message)
        self.timeout_s = timeout_s


class ReadOnlySqlError(ValueError):
    """DB_QUERY 노드가 허용하지 않는 SQL(쓰기·다중 문장·잠금)."""


@dataclass(frozen=True)
class SelectPlan:
    sql: str
    params: dict[str, Any] | tuple[Any, ...]
    max_rows: int | None
    # 식별(PK) 컬럼. 시간대가 있는 형식이면 조회를 거절한다(드라이버가 시간대를 떼고 돌려준다).
    id_column: str | tuple[str, ...] | None = None


_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_FOR_UPDATE = re.compile(r"\bFOR\s+UPDATE\b", re.I)


def ensure_readonly_sql(sql: str) -> str:
    """주석·끝 세미콜론을 벗긴 단일 SELECT/WITH 문장만 돌려준다. ponytail: 문자열 리터럴 안의
    세미콜론도 거절한다 — 파서 없이 안전 쪽으로 기울인 규칙이다."""
    text = _BLOCK_COMMENT.sub(" ", _LINE_COMMENT.sub(" ", sql or "")).strip().rstrip(";").strip()
    if not text:
        raise ReadOnlySqlError("SQL이 비어 있습니다")
    if ";" in text:
        raise ReadOnlySqlError("한 문장만 실행할 수 있습니다")
    if text.split(None, 1)[0].upper() not in {"SELECT", "WITH"}:
        raise ReadOnlySqlError("SELECT 또는 WITH로 시작하는 조회만 허용합니다")
    if _FOR_UPDATE.search(text):
        raise ReadOnlySqlError("FOR UPDATE는 허용하지 않습니다")
    return text


def json_value(value: Any) -> Any:
    # Decimal은 float로 바꾸지 않는다: 정수값은 int, 소수는 문자열로 정밀도를 유지한다.
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


class DuplicateDatasourceNameError(ValueError):
    pass


@translate_errors
class DataSourceRepository:
    def __init__(
        self,
        pool: Any | None = None,
        connection: Any | None = None,
        *,
        deadline: float | None = None,
    ) -> None:
        self.pool = pool
        self.connection = connection
        self.deadline = deadline

    def _run(self, fn: Callable[[Any], Any]) -> Any:
        def run(connection):
            if self.deadline is None:
                return fn(connection)
            previous = connection.call_timeout
            try:
                connection.call_timeout = max(1, int(_remaining(self.deadline) * 1000))
                result = fn(connection)
                _remaining(self.deadline)
                return result
            finally:
                if connection.is_healthy():
                    connection.call_timeout = previous

        if self.connection is not None:
            return run(self.connection)
        pool = self.pool if self.pool is not None else get_connection_pool()
        with pool.acquire() as connection:
            return run(connection)

    def list_connections(self) -> list[dict[str, Any]]:
        def _op(connection: Any) -> list[dict[str, Any]]:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT {select_list(_TABLE, ('id', 'api_name', 'name', 'db_type'))} "
                    f"FROM {_TABLE} ORDER BY API_NAME",
                    {},
                )
                return all_mappings(cursor)

        return [_from_db(row) for row in self._run(_op)]

    def get_connection(self, connection_id: str) -> dict[str, Any] | None:
        def _op(connection: Any) -> dict[str, Any] | None:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT {select_list(_TABLE, DATA_SOURCE_COLUMNS)} "
                    f"FROM {_TABLE} WHERE DATASOURCE_ID = :id",
                    {"id": connection_id},
                )
                return one_mapping(cursor)

        row = self._run(_op)
        return None if row is None else _from_db(row)

    def save_connection(self, record: dict[str, Any], pending_refs=()) -> None:
        """pending_refs: 같은 트랜잭션에서 RDF 동기화 대기로 표시할 원본 참조(AGENT-401)."""

        def _op(connection: Any) -> None:
            try:
                with connection.cursor() as cursor:
                    _upsert(cursor, _TABLE, DATA_SOURCE_COLUMNS, record)
                    rdf_sync_pending.mark(cursor, pending_refs)
                if self.connection is None:
                    connection.commit()
            except Exception as error:
                if self.connection is None:
                    connection.rollback()
                detail = error.args[0] if isinstance(error, oracledb.IntegrityError) else None
                if getattr(detail, "code", None) == 1 and "UX_PDSRC_API_NAME" in detail.message:
                    raise DuplicateDatasourceNameError("같은 API 이름이 이미 있습니다") from error
                raise

        self._run(_op)

    def delete_connection(self, connection_id: str) -> None:
        def _op(connection: Any) -> None:
            try:
                with connection.cursor() as cursor:
                    # 논리 참조를 확인하는 동안 타입 정의 쓰기와 경합하지 않는다.
                    cursor.execute("LOCK TABLE PJT_ONTOLOGY_OBJECT_TYPE IN SHARE MODE")
                    cursor.execute(
                        "SELECT OBJECT_TYPE_ID FROM PJT_ONTOLOGY_OBJECT_TYPE "
                        "WHERE DATASOURCE_ID = :datasource_id",
                        {"datasource_id": connection_id},
                    )
                    if cursor.fetchone():
                        raise ValueError(
                            "객체 타입이 참조하는 데이터 소스는 삭제할 수 없습니다. "
                            "삭제된 타입의 복원용 참조도 포함합니다."
                        )
                    cursor.execute(
                        f"DELETE FROM {_TABLE} WHERE DATASOURCE_ID = :id", {"id": connection_id}
                    )
                if self.connection is None:
                    connection.commit()
            except Exception:
                if self.connection is None:
                    connection.rollback()
                raise

        self._run(_op)


def _oracle_number_handler(cursor: Any, metadata: Any) -> Any:
    # 소수부가 있을 수 있는 NUMBER(scale≠0, 미지정 -127 포함)는 float 대신 Decimal로 받는다.
    if metadata.type_code == oracledb.DB_TYPE_NUMBER and metadata.scale != 0:
        return cursor.var(Decimal, arraysize=cursor.arraysize)
    return None


def _connect_oracle(config: dict[str, Any], *, timeout_s: float | None = None) -> Any:
    initialize_oracle_client()
    connection = oracledb.connect(
        user=config["user"],
        password=config["password"],
        dsn=config["dsn"],
        tcp_connect_timeout=(
            min(_ORACLE_CONNECT_TIMEOUT, timeout_s)
            if timeout_s is not None
            else _ORACLE_CONNECT_TIMEOUT
        ),
    )
    connection.outputtypehandler = _oracle_number_handler
    return connection


def _connect_sqream(config: dict[str, Any]) -> Any:
    try:
        import pysqream
    except ImportError as error:
        raise DatasourceConfigError("pysqream 드라이버가 설치되지 않았습니다") from error
    # pysqream 6.3.0 connect(host, port, database, username, password, clustered, use_ssl, service).
    # 연결 timeout 인자는 드라이버가 노출하지 않는다(TCP 연결에만 내부 10초).
    kwargs = {key: config[key] for key in ("host", "port", "database", "username", "password")}
    # clustered 미지정은 True(로드밸런서 경유, python-executor와 동일). pysqream 기본값은 False다.
    kwargs["clustered"] = config.get("clustered", True)
    # service를 빼면 드라이버 기본 큐("sqream")로 붙는다. 이전에 service 없이 등록된 것은 거절한다.
    if not config.get("service"):
        raise DatasourceConfigError(
            "SQream 데이터 소스에 service가 없습니다. 데이터 소스를 수정해 service를 입력하세요"
        )
    kwargs["service"] = config["service"]
    if "use_ssl" in config:
        kwargs["use_ssl"] = config["use_ssl"]
    return pysqream.connect(**kwargs)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _arm_sqream_deadline(cursor: Any, deadline: float) -> tuple[Any, threading.Timer]:
    """cursor 실행 소켓에 남은 시간을 걸고, deadline에 소켓을 shutdown하는 타이머를 건다.

    pysqream 6.3.0은 연결 후 소켓 timeout을 None으로 되돌리고(sqsocket.py) cursor마다 별도
    sub connection 소켓(Cursor.__client.socket.s)으로 실행·fetch한다. settimeout만으로는
    execute 실패 시 드라이버의 closeStatement가 같은 시간을 한 번 더 기다리고, clustered
    reconnect가 timeout 없는 새 소켓으로 바꾸므로 deadline에 그 시점 소켓을 shutdown한다.
    클라이언트 대기만 끊으며 서버 쪽 statement는 중지하지 않는다(STOP_STATEMENT 권한 없음).
    """
    client = getattr(cursor, "_Cursor__client", None)
    sqsocket = getattr(client, "socket", None)
    if not callable(getattr(getattr(sqsocket, "s", None), "settimeout", None)):
        raise DatasourceConfigError(
            "pysqream 내부 소켓(Cursor.__client.socket.s)이 없어 조회 timeout을 적용할 수 없습니다"
        )
    remaining = _remaining(deadline)
    sqsocket.s.settimeout(remaining)

    def cut() -> None:
        try:
            sqsocket.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = threading.Timer(remaining, cut)
    timer.daemon = True
    timer.start()
    return client, timer


def _timed_out(error: BaseException | None, deadline: float) -> bool:
    if time.monotonic() >= deadline:
        return True
    while error is not None:
        if isinstance(error, TimeoutError) or any(
            code in str(error) for code in _ORACLE_TIMEOUT_CODES
        ):
            return True
        error = error.__cause__ or error.__context__
    return False


def _close_quietly(db_type: str, connection: Any, clients: list[Any]) -> None:
    try:
        connection.close()
    except Exception as error:
        logger.warning("%s 연결 닫기 실패 type=%s", db_type, type(error).__name__)
        # 끊긴 소켓에서 pysqream close가 실패하면 소켓·ping 스레드가 남아 직접 끊는다.
        for client in clients:
            try:
                client.disconnect_socket()
            except Exception:
                pass
        if clients:
            # pysqream __del__이 끊긴 소켓으로 close를 다시 시도하지 않게 닫힘으로 표시한다.
            for item in [connection, *getattr(connection, "_Connection__sub_connections", [])]:
                item._Connection__is_connection_closed = True


_ERROR_CODE = re.compile(r"\b(?:ORA|DPY|DPI)-\d+")
_ORACLE_TZ_TYPES = (oracledb.DB_TYPE_TIMESTAMP_TZ, oracledb.DB_TYPE_TIMESTAMP_LTZ)


def _error_label(error: BaseException) -> str:
    """드라이버 메시지에는 host·계정·데이터 값이 섞일 수 있어 예외 타입과 오류 코드만 남긴다."""
    code = _ERROR_CODE.search(str(error))
    return f"{type(error).__name__} {code.group()}" if code else type(error).__name__


def _oracle_input_sizes(params: dict[str, Any]) -> dict[str, Any]:
    """초 미만이 있는 datetime은 TIMESTAMP로 바인드한다.

    기본 바인드는 DATE라 초 미만이 잘려 다른 행과 맞는다. 초 미만이 없는 값은 DATE로 두어
    DATE 컬럼의 인덱스·파티션 프루닝을 유지한다(TIMESTAMP 바인드는 DATE 컬럼 쪽을 변환시킨다).
    """
    return {
        name: oracledb.DB_TYPE_TIMESTAMP
        for name, value in params.items()
        if isinstance(value, datetime) and value.microsecond
    }


# 리터럴 안에서 허용하는 제어문자는 탭·LF·CR뿐이다. NUL 등 나머지 C0 제어문자와 짝 없는 surrogate,
# 백슬래시는 거절한다. 백슬래시: 문서상 일반 '...'은 이스케이프로 처리하지 않지만 내부망 서버에서
# 확인하지 못했다. 이스케이프로 처리하는 서버라면 \' 가 문자열을 닫지 않아 뒤 값이 SQL이 된다.
_SQREAM_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\\\ud800-\udfff]")
_BIGINT_MAX = 2**63 - 1


def _sqream_number(text: str) -> str:
    # BIGINT를 넘는 정수 리터럴은 정수 형식으로 해석되지 않도록 소수점을 붙여 NUMERIC으로 둔다.
    if "." not in text and abs(int(text)) > _BIGINT_MAX:
        text += ".0"
    # 음수는 괄호로 감싼다: 앞에 -가 오는 자리에 들어가도 -- 주석이 되지 않는다.
    return f"({text})" if text.startswith("-") else text


def _sqream_literal(value: Any) -> str:
    """값 하나를 SQream SQL 리터럴로 만든다. 지원하지 않는 타입·값은 거절한다.

    작은따옴표는 두 번 써서 넣는다(docs.sqream.com literals). DATETIME은 밀리초 정밀도다.
    하위 클래스(numpy 등)의 repr이 SQL에 들어가지 않게 기반 타입의 변환을 직접 호출한다.
    """
    if isinstance(value, bool):  # int보다 먼저 본다(bool은 int의 하위 타입)
        return "true" if value else "false"
    if isinstance(value, int):
        return _sqream_number(int.__str__(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("NaN·무한대는 SQream 리터럴로 쓸 수 없습니다")
        # 'f' 형식은 지수 표기 없이 자릿수를 그대로 둔다(소수점이 있으면 NUMERIC 리터럴).
        return _sqream_number(Decimal.__format__(value, "f"))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("NaN·무한대는 SQream 리터럴로 쓸 수 없습니다")
        text = float.__repr__(value)
        return f"({text})" if text.startswith("-") else text
    if isinstance(value, datetime):
        if value.tzinfo is not None or value.microsecond % 1000:
            raise ValueError("SQream 날짜·시각은 시간대 없는 밀리초 정밀도까지만 쓸 수 있습니다")
        text = value.strftime("%Y-%m-%d %H:%M:%S.") + f"{value.microsecond // 1000:03d}"
        return f"CAST('{text}' AS DATETIME)"
    if isinstance(value, date):
        return f"CAST('{value.strftime('%Y-%m-%d')}' AS DATE)"
    if isinstance(value, str):
        if _SQREAM_BAD_CHARS.search(value):
            raise ValueError("문자열에 허용하지 않는 문자(제어문자·백슬래시)가 있습니다")
        return "'" + str.replace(value, "'", "''") + "'"
    # None은 = 비교에서 어떤 행과도 맞지 않는데 리터럴 NULL은 그 의미를 숨긴다. NULL 검사는
    # 필터의 isNull/isNotNull(IS NULL)로만 만든다.
    raise ValueError(f"SQream 리터럴로 쓸 수 없는 값 형식입니다: {type(value).__name__}")


def render_sqream_sql(sql: str, params: Any) -> str:
    """SQream 조회의 ? 자리에 값 리터럴을 넣은 SQL을 만든다(AGENT-369).

    pysqream의 파라미터 바인드가 내부망 SQream에서 실패해 python-executor처럼 값이 들어간 SQL만
    실행한다. ? 자리는 서버가 조립한 SQL에만 있고(식별자는 정규식 검증, 템플릿에 문자열 리터럴
    없음) 작은따옴표가 이미 있으면 ? 위치를 믿을 수 없어 거절한다. 한 번에 나눠 끼우므로
    값 안의 ?는 다시 치환되지 않는다.
    """
    if isinstance(params, dict):
        raise ValueError("SQream 조회 인자는 위치 인자여야 합니다")
    values = tuple(params or ())
    parts = sql.split("?")
    if "'" in sql or len(parts) - 1 != len(values):
        raise ValueError("SQream 조회 SQL의 ? 자리와 값 개수가 맞지 않습니다")
    rendered = [parts[0]]
    for value, part in zip(values, parts[1:], strict=True):
        rendered.append(_sqream_literal(value))
        rendered.append(part)
    return "".join(rendered)


def _load_config(connection_record: dict[str, Any], credential_key: str) -> dict[str, Any]:
    if not credential_key:
        raise DatasourceConfigError("DATASOURCE_CREDENTIAL_KEY가 설정되지 않았습니다")
    try:
        config = json.loads(
            decrypt_credential(str(connection_record.get("config_encrypted") or ""), credential_key)
        )
    except (CredentialCryptoError, ValueError) as error:
        raise DatasourceConfigError("데이터소스 접속 설정을 복호화할 수 없습니다") from error
    if not isinstance(config, dict):
        raise DatasourceConfigError("데이터소스 접속 설정 형식이 올바르지 않습니다")
    return config


def fetch_rows(
    connection_record: dict[str, Any],
    plan: SelectPlan,
    credential_key: str,
    *,
    timeout_s: float | None = None,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """연결/인자 timeout 우선순위를 유지하며 남은 외부 조회 예산을 적용한다."""
    db_type = connection_record.get("db_type")
    if db_type not in _DB_TYPES:
        raise DatasourceConfigError("지원하지 않는 db_type의 connection입니다")
    config = _load_config(connection_record, credential_key)
    sqream_sql = None
    if db_type == "sqream":
        # 연결 전에 렌더링해 거절할 값이면 접속하지 않는다. 값 원문은 메시지에 넣지 않는다.
        try:
            sqream_sql = render_sqream_sql(plan.sql, plan.params)
        except ValueError as error:
            raise DatasourceConfigError(str(error)) from error
    timeout = config.get("timeout_s") or timeout_s or _DEFAULT_TIMEOUT_S[db_type]
    outer_deadline = deadline
    own_deadline = time.monotonic() + timeout
    deadline = min(own_deadline, deadline) if deadline is not None else own_deadline
    try:
        _remaining(deadline)
    except TimeoutError:
        raise DatasourceTimeoutError("전체 조회 시간 제한을 초과했습니다", 0) from None
    try:
        if db_type == "oracle" and outer_deadline is not None:
            connection = _connect_oracle(config, timeout_s=_remaining(deadline))
        else:
            connection = (_connect_oracle if db_type == "oracle" else _connect_sqream)(config)
    except DatasourceConfigError:
        raise
    except Exception as error:
        logger.warning("%s 연결 실패 %s", db_type, _error_label(error))
        reason = (
            f"{db_type} 원본 데이터베이스에 연결하지 못했습니다. "
            "데이터 소스의 연결 설정과 서버 접근 가능 여부를 확인해 주세요."
        )
        raise DatasourceQueryError(reason, reason) from error
    client = getattr(connection, "_Connection__client", None)
    clients = [client] if client is not None else []
    timer = None
    try:
        cursor = connection.cursor()
        try:
            if db_type == "oracle":
                # call_timeout은 round-trip별 상한이라 단계마다 deadline의 남은 시간으로 다시 건다.
                connection.call_timeout = max(1, int(_remaining(deadline) * 1000))
                sizes = _oracle_input_sizes(plan.params)
                if sizes:
                    cursor.setinputsizes(**sizes)
                cursor.execute(plan.sql, plan.params)
                connection.call_timeout = max(1, int(_remaining(deadline) * 1000))
                id_columns = (
                    plan.id_column if isinstance(plan.id_column, tuple) else (plan.id_column,)
                )
                tz_columns = [
                    getattr(item, "name", None)
                    for item in cursor.description
                    if getattr(item, "name", None) in id_columns
                    and getattr(item, "type_code", None) in _ORACLE_TZ_TYPES
                ]
                if tz_columns:
                    raise DatasourceConfigError(
                        f"식별(PK) 컬럼 {tz_columns[0]}은(는) 시간대가 있는 TIMESTAMP 형식이라 "
                        "식별 속성으로 쓸 수 없습니다. 시간대가 없는 컬럼을 식별 속성으로 "
                        "등록하세요"
                    )
            else:
                client, timer = _arm_sqream_deadline(cursor, deadline)
                clients.append(client)
                # params를 넘기지 않는다: 바인드(prepare 후 put) 경로가 SELECT에서 실패한다.
                cursor.execute(sqream_sql)
            rows = cursor.fetchall() if plan.max_rows is None else cursor.fetchmany(plan.max_rows)
            columns = [str(item[0]) for item in cursor.description]
            return [dict(zip(columns, row, strict=True)) for row in rows]
        finally:
            close = getattr(cursor, "close", None)
            if close is not None:
                close()
    except DatasourceConfigError:
        raise
    except Exception as error:
        if _timed_out(error, deadline):
            raise DatasourceTimeoutError(
                f"{db_type} 조회 시간 초과: {timeout}초", timeout
            ) from error
        logger.warning("%s 조회 실패 %s", db_type, _error_label(error))
        reason = f"{db_type} 조회 실패: {_error_label(error)}"
        raise DatasourceQueryError(reason, reason) from error
    finally:
        if timer is not None:
            timer.cancel()
        _close_quietly(db_type, connection, clients)
