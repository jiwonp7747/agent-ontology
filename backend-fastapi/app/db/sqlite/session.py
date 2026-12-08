"""SQLite 저장소의 트랜잭션 연결(Session), 잠금, 오류 변환(AGENT-418 조각 3).

잠금 설계
- SQLite는 파일 하나에 쓰기 트랜잭션 하나다. 쓰기 잠금(BEGIN IMMEDIATE)은 첫 쓰기에서 잡고
  commit까지 쥔다. 그 전 읽기는 문장마다 커밋된 값을 본다(Oracle READ COMMITTED와 같다).
- Oracle의 표·행 잠금(LOCK TABLE ... WAIT n, SELECT ... FOR UPDATE WAIT n)은 같은 이름의 프로세스 안
  잠금으로 대신한다. SQLite 모드는 프로세스 하나만 파일을 연다(migrate.py의 flock)라서 프로세스 안
  잠금이 Oracle 잠금과 같은 직렬화를 준다. 그래서 원본 DB 조회처럼 긴 작업을 잠금 안에서 해도 그
  대상 밖의 쓰기는 막지 않는다(쓰기 잠금은 첫 쓰기부터만 잡는다).
- RDF 반영(승인·메타데이터 자동 행)은 RDF 잠금을 잡고 직접 행 쓰기부터 추론·추론 행 반영·이력까지
  쓰기 잠금을 쥔다(Oracle과 같은 순서). 그동안 다른 쓰기는 기다리지 않고 바로 409 RDF_GRAPH_BUSY로
  끝난다(조각 5). 읽기는 WAL의 따로 연결로 계속된다.
- 승인 Session(watch)은 잠금 대기·쓰기 잠금 대기·긴 문장 모두 승인 기한과 취소를 따른다.
"""

import re
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from time import monotonic

from app.db.error_translation import translator
from app.db.sqlite import migrate
from app.db.sqlite.migrate import connect
from app.db.store_errors import (
    StoreBusyError,
    StoreError,
    StoreIntegrityError,
    StoreTimeoutError,
    StoreUnavailableError,
)
from app.service.ontology_common import DefinitionError

# Oracle 잠금 대기(WAIT 10, RDF 표 WAIT 5)와 같은 초.
LOCK_WAIT_SECONDS = 10
RDF_LOCK_WAIT_SECONDS = 5
RDF_LOCK = "rdf"
# 승인 기한·취소를 확인하며 잠금을 기다리는 간격(초).
WAIT_SLICE = 0.05
NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_SPACES = re.compile(r"[ \t\n\r\f\v]+")

_locks = weakref.WeakValueDictionary()
_locks_guard = threading.Lock()


class _NamedLock:
    __slots__ = ("lock", "__weakref__")

    def __init__(self):
        self.lock = threading.Lock()


def sqlite_store_error(error: sqlite3.Error) -> StoreError:
    code = getattr(error, "sqlite_errorcode", None)
    primary = None if code is None else code & 0xFF
    if isinstance(error, sqlite3.IntegrityError):
        kind = StoreIntegrityError
    elif primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        kind = StoreBusyError
    elif primary == sqlite3.SQLITE_INTERRUPT:
        kind = StoreTimeoutError
    else:
        kind = StoreUnavailableError
    return kind(str(error), code=getattr(error, "sqlite_errorname", None))


translate_errors = translator(sqlite3.Error, sqlite_store_error)


def _lower(value):
    # Oracle LOWER처럼 ASCII 밖 문자도 소문자로 바꾼다(SQLite lower()는 ASCII만 바꾼다).
    return None if value is None else value.lower()


def _spaces(value):
    # Oracle REGEXP_REPLACE(..., '\s+', ' ')와 같다(앞뒤 공백은 그대로 둔다).
    return None if value is None else _SPACES.sub(" ", value)


class Session:
    """한 트랜잭션이 쓰는 연결. 저장소의 connection 인자로 넘겨 같은 트랜잭션을 나눠 쓴다."""

    def __init__(self, path):
        self.connection = connect(path)
        self.connection.create_function("ONT_LOWER", 1, _lower, deterministic=True)
        self.connection.create_function("ONT_SPACES", 1, _spaces, deterministic=True)
        self.held = {}
        self.control = None
        self.deadline = None
        # True면 첫 쓰기 전에 RDF 잠금을 잡는다(메타데이터 트랜잭션, repositories.py).
        self.rdf_before_write = False

    def lock(self, name, wait=None):
        """이름 잠금을 잡는다. 이 Session이 이미 쥐었으면 그대로 둔다. 못 잡으면 False."""
        if name in self.held:
            return True
        with _locks_guard:
            named = _locks.get(name)
            if named is None:
                named = _locks[name] = _NamedLock()
        limit = monotonic() + (LOCK_WAIT_SECONDS if wait is None else wait)
        while True:
            remaining = limit - monotonic()
            if self.control is not None:
                remaining = min(remaining, self.control.deadline - monotonic(), WAIT_SLICE)
            if named.lock.acquire(timeout=max(remaining, 0)):
                self.held[name] = named
                return True
            if self.control is not None:
                # 기한이 지났거나 취소됐으면 승인 시간 제한·취소 오류로 끝낸다.
                self.control.check()
            if monotonic() >= limit:
                return False

    def require_lock(self, name):
        if not self.lock(name):
            raise StoreBusyError(f"잠금 대기 제한입니다: {name.split(':')[0]}")

    def require_rdf_lock(self):
        if not self.lock(RDF_LOCK, RDF_LOCK_WAIT_SECONDS):
            raise DefinitionError(409, "RDF_GRAPH_BUSY", "그래프 승인 잠금 대기 제한입니다")

    def write(self):
        if self.connection.in_transaction:
            return
        if self.rdf_before_write:
            self.require_rdf_lock()
        with _locks_guard:
            rdf = _locks.get(RDF_LOCK)
        if rdf is not None and rdf.lock.locked() and RDF_LOCK not in self.held:
            raise DefinitionError(
                409, "RDF_GRAPH_BUSY", "RDF 반영이 진행 중입니다. 잠시 뒤 다시 시도해 주세요"
            )
        if self.control is None:
            self.connection.execute("BEGIN IMMEDIATE")
            return
        # 쓰기 잠금 대기도 승인 기한·취소를 따르도록 짧게 나눠 기다린다.
        limit = monotonic() + migrate.BUSY_TIMEOUT_MS / 1000
        self.connection.execute(f"PRAGMA busy_timeout={int(WAIT_SLICE * 1000)}")
        try:
            while True:
                try:
                    self.connection.execute("BEGIN IMMEDIATE")
                    return
                except sqlite3.OperationalError as error:
                    if (getattr(error, "sqlite_errorcode", 0) & 0xFF) != sqlite3.SQLITE_BUSY:
                        raise
                    self.control.check()
                    if monotonic() >= limit:
                        raise
        finally:
            self.connection.execute(f"PRAGMA busy_timeout={migrate.BUSY_TIMEOUT_MS}")

    def stopped(self, error):
        """승인 기한·취소로 중단된 문장이면 승인 시간 제한·취소 오류를 낸다(Oracle과 같은 오류)."""
        code = getattr(error, "sqlite_errorcode", None)
        if code is not None and code & 0xFF == sqlite3.SQLITE_INTERRUPT and self.control:
            self.control.check()

    def watch(self, control):
        """승인 시간 제한·취소를 문장 실행 중에도 지킨다(Oracle call_timeout 대응)."""
        control.check()
        self.control = control
        self._install()

    def _install(self):
        control, deadline = self.control, self.deadline

        def expired():
            now = monotonic()
            if deadline is not None and now >= deadline:
                return 1
            return int(
                control is not None and (control.cancelled.is_set() or now >= control.deadline)
            )

        self.connection.set_progress_handler(
            expired if deadline is not None or control is not None else None, 1000
        )

    @contextmanager
    def limited(self, deadline):
        """이 안의 문장은 deadline(monotonic)이 지나면 중단된다(SQLITE_INTERRUPT)."""
        if deadline is None:
            yield
            return
        # 겹쳐 쓰면 더 이른 기한을 따르고, 나올 때 바깥 기한으로 되돌린다.
        outer = self.deadline
        self.deadline = deadline if outer is None else min(outer, deadline)
        self._install()
        try:
            yield
        finally:
            self.deadline = outer
            self._install()

    def read(self):
        """읽기 전용 일관 스냅샷(Oracle SET TRANSACTION READ ONLY): 첫 읽기 시점에 고정된다."""
        if not self.connection.in_transaction:
            self.connection.execute("BEGIN")

    def finish(self, commit):
        try:
            if self.connection.in_transaction:
                self.connection.execute("COMMIT" if commit else "ROLLBACK")
        finally:
            for named in self.held.values():
                named.lock.release()
            self.held.clear()
            self.connection.close()


@contextmanager
def session(path):
    current = Session(path)
    try:
        yield current
    except BaseException:
        current.finish(commit=False)
        raise
    current.finish(commit=True)


class SqliteRepository:
    """connection이 있으면 그 Session(호출한 쪽 트랜잭션)을, 없으면 작업마다 새 Session을 쓴다."""

    def __init__(self, path, connection=None):
        self.path, self.connection = path, connection

    @contextmanager
    def _session(self):
        if self.connection is not None:
            yield self.connection
            return
        with session(self.path) as current:
            yield current

    def _scoped(self, current):
        return self if self.connection is not None else type(self)(self.path, current)

    def _require_connection(self, message):
        if self.connection is None:
            raise RuntimeError(message)
        self.connection.write()
        return self.connection.connection
