import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import oracledb

from app.config.settings import Settings, get_settings

_pool: oracledb.ConnectionPool | None = None
_client_initialized = False
logger = logging.getLogger(__name__)
_DISCONNECT_CODES = {"ORA-03113", "ORA-03114", "ORA-03135", "DPY-4011", "DPI-1080"}


def oracle_error_code(error: BaseException) -> str:
    if isinstance(error, oracledb.Error) and error.args:
        detail = error.args[0]
        full_code = getattr(detail, "full_code", None)
        if full_code:
            return full_code
        code = getattr(detail, "code", 0)
        if code:
            return f"ORA-{code:05d}"
    return type(error).__name__


@dataclass(frozen=True)
class OraclePoolConfig:
    user: str
    password: str
    dsn: str
    min: int
    max: int
    increment: int
    client_lib_dir: str | None


def resolve_pool_config(settings: Settings | None = None) -> OraclePoolConfig:
    resolved = settings or get_settings()
    user = resolved.oracle_user
    password = resolved.oracle_password
    dsn = resolved.oracle_dsn or (
        f"{resolved.oracle_host}:{resolved.oracle_port}/{resolved.oracle_service_name}"
    )

    if not user or not password:
        raise RuntimeError("Oracle connection settings are incomplete")

    return OraclePoolConfig(
        user=user,
        password=password,
        dsn=dsn,
        min=resolved.oracle_pool_min,
        max=resolved.oracle_pool_max,
        increment=resolved.oracle_pool_increment,
        client_lib_dir=resolved.oracle_client_lib_dir,
    )


def initialize_oracle_client(settings: Settings | None = None, *, force: bool = False) -> None:
    """thick mode일 때만 Instant Client를 프로세스당 1회 초기화. thin(로컬 기본)이면 no-op.

    메타데이터 풀과 원본 Oracle 연결 중 무엇이 먼저 열려도 thin 연결보다 앞서 호출해야 한다.
    """
    global _client_initialized
    if _client_initialized and not force:
        return
    resolved = settings or get_settings()
    if not resolved.oracle_thick_mode:
        _client_initialized = True  # thin mode: init_oracle_client를 호출하지 않음
        return
    # .env에 ORACLE_CLIENT_LIB_DIR=(빈 값)이면 ""로 읽히므로 None으로 정규화해 OS 기본 탐색에 맡긴다
    lib_dir = resolved.oracle_client_lib_dir or None
    try:
        oracledb.init_oracle_client(lib_dir=lib_dir)
    except oracledb.Error as error:
        raise RuntimeError(
            "ORACLE_THICK_MODE=true이지만 Oracle Instant Client를 불러오지 못했습니다 "
            f"(ORACLE_CLIENT_LIB_DIR={lib_dir or '미지정'}). Instant Client를 설치하거나 "
            "thin으로 실행하려면 ORACLE_THICK_MODE=false로 설정하세요."
        ) from error
    _client_initialized = True


def get_connection_pool(settings: Settings | None = None) -> oracledb.ConnectionPool:
    global _pool
    if _pool is None:
        resolved = settings or get_settings()
        oracledb.defaults.fetch_lobs = False  # CLOB을 str로 fetch (thin·thick 일치)
        initialize_oracle_client(resolved)
        config = resolve_pool_config(resolved)
        dsn = config.dsn
        if resolved.oracle_expire_time:
            # thick에 DSN을 그대로 전달해도 keepalive가 적용되도록 descriptor에 넣는다.
            params = oracledb.ConnectParams()
            params.parse_connect_string(dsn)
            params.set(expire_time=resolved.oracle_expire_time)
            dsn = params.get_connect_string()

        def configure_connection(connection, requested_tag):
            connection.call_timeout = resolved.oracle_call_timeout_ms

        _pool = oracledb.create_pool(
            user=config.user,
            password=config.password,
            dsn=dsn,
            min=config.min,
            max=config.max,
            increment=config.increment,
            ping_interval=resolved.oracle_pool_ping_interval,
            getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
            wait_timeout=resolved.oracle_pool_wait_timeout_ms,
            session_callback=configure_connection,
        )
    return _pool


def _run_db_sync[T](fn: Callable[[oracledb.Connection], T]) -> T:
    pool = get_connection_pool()
    with pool.acquire() as connection:
        return fn(connection)


async def run_db[T](fn: Callable[[oracledb.Connection], T], *, retry_disconnect: bool = False) -> T:
    if not retry_disconnect:
        return await asyncio.to_thread(_run_db_sync, fn)

    cancelled = threading.Event()
    first_error: Exception | None = None

    def save() -> T:
        nonlocal first_error
        pool = get_connection_pool()
        for attempt in (1, 2):
            connection = None
            failed = False
            started = time.monotonic()
            phase = "acquire"
            try:
                if cancelled.is_set():
                    raise asyncio.CancelledError()
                connection = pool.acquire()
                if cancelled.is_set():
                    raise asyncio.CancelledError()
                phase = "save"
                result = fn(connection)
                if attempt == 2:
                    logger.info("checkpoint_db recovered attempt=2 elapsed_ms=%d",
                                (time.monotonic() - started) * 1000)
                return result
            except Exception as error:
                failed = True
                code = oracle_error_code(error)
                logger.warning("checkpoint_db attempt=%s phase=%s code=%s elapsed_ms=%d",
                               attempt, phase, code, (time.monotonic() - started) * 1000)
                if connection is not None and code in _DISCONNECT_CODES:
                    try:
                        pool.drop(connection)
                    except Exception as cleanup_error:
                        logger.warning("checkpoint_db phase=drop code=%s",
                                       oracle_error_code(cleanup_error))
                        # driver가 이미 닫은 연결도 재사용 대상에서 제외된 상태다.
                        if oracle_error_code(cleanup_error) != "DPY-1001":
                            raise error from cleanup_error
                    finally:
                        connection = None
                if attempt == 2 or code not in _DISCONNECT_CODES or cancelled.is_set():
                    if first_error is not None:
                        raise error from first_error
                    raise
                first_error = error
            finally:
                if connection is not None:
                    try:
                        pool.release(connection)
                    except Exception as cleanup_error:
                        logger.warning("checkpoint_db phase=release code=%s",
                                       oracle_error_code(cleanup_error))
                        if not failed:
                            raise
        raise AssertionError("checkpoint retry exhausted")

    task = asyncio.create_task(asyncio.to_thread(save))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancelled.set()
        # 호출자 취소는 실행 중인 DB 스레드를 종료하지 않는다. 완료 예외만 회수한다.
        task.add_done_callback(
            lambda finished: None if finished.cancelled() else finished.exception()
        )
        raise


async def check_database() -> None:
    def _check(connection: oracledb.Connection) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM DUAL")
            cursor.fetchone()

    await run_db(_check)


def dispose_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
    _pool = None
