"""SQLite 자체 저장소 파일의 단일 인스턴스 보장과 기동 시 자동 migration(AGENT-418).

SQLite 모드는 컨테이너 하나가 로컬에 마운트한 디렉터리의 파일 하나를 쓴다. 같은 파일을 두 프로세스가
열지 않도록 데이터 디렉터리의 잠금 파일에 flock을 걸고 프로세스가 끝날 때까지 쥔다.
"""

import fcntl
import hashlib
import logging
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DB_FILE = "ontology.sqlite"
LOCK_FILE = "ontology.lock"
BACKUP_DIR = "backups"
# SQLite 임시 파일과 추론 입력 등 반영 작업 파일을 두는 하위 디렉터리. 기동 때 비운다.
TMP_DIR = "tmp"
MIGRATIONS_DIR = Path(__file__).parent / "migrations"
VERSION_TABLE = "PJT_STORE_MIGRATION"
BUSY_TIMEOUT_MS = 10000
# 지원하는 최저 SQLite 버전. sqlite_schema 별칭(3.33+)을 쓰고,
# 3.35+ 기능(RETURNING·DROP COLUMN 등)은 쓰지 않는다.
MIN_SQLITE_VERSION = (3, 34, 0)
# RDF 저장소가 쓰는 JSON 함수(json_extract). 3.38 전에는 빌드 옵션이라 기동 때 확인한다.
JSON1_PROBE = "SELECT json_extract('{\"a\":1}','$.a')"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class SqliteStoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


@dataclass
class SqliteStore:
    path: Path
    lock: object

    def close(self):
        self.lock.close()


def load_migrations(directory=MIGRATIONS_DIR):
    migrations = []
    for path in sorted(Path(directory).glob("*.sql")):
        match = _NAME.match(path.name)
        if match is None:
            raise SqliteStoreError(f"migration 파일 이름 형식이 아닙니다: {path.name}")
        sql = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        migrations.append(Migration(int(match.group(1)), path.name, sql, checksum))
    if [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise SqliteStoreError("migration 번호는 0001부터 빈 번호 없이 이어져야 합니다")
    return migrations


def connect(path, *, create=False):
    """자동 commit 모드 연결. 트랜잭션은 호출한 쪽이 BEGIN으로 연다.

    create가 아니면 파일이 이미 있어야 한다(준비 확인이 빈 파일을 만들지 않게).
    """
    uri = f"{Path(path).resolve().as_uri()}?mode={'rwc' if create else 'rw'}"
    connection = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False)
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    # 승인 반영의 임시 표·정렬이 프로세스 메모리(RDF_PROCESS_MEMORY_MB 검사)가 아니라 임시 파일을
    # 쓰게 한다. 페이지 캐시는 기본값(약 2MiB)을 그대로 둔다.
    connection.execute("PRAGMA temp_store=FILE")
    return connection


def _statements(sql):
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    rest = "\n".join(
        line for line in buffer.splitlines() if not line.strip().startswith("--")
    ).strip()
    if rest:
        raise SqliteStoreError("migration 끝에 완결되지 않은 문장이 있습니다")


def _applied(connection):
    exists = connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (VERSION_TABLE,)
    ).fetchone()
    if not exists:
        other = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()
        if other:
            raise SqliteStoreError(
                f"버전 표({VERSION_TABLE}) 없이 다른 표가 있는 파일입니다. 이 서버가 만든 파일인지 "
                "확인하세요"
            )
        return {}
    return dict(connection.execute(f"SELECT VERSION, CHECKSUM FROM {VERSION_TABLE}").fetchall())


def _acquire_lock(data_dir):
    # 닫으면 잠금이 풀리므로 프로세스가 끝날 때까지(SqliteStore.close) 열어 둔다.
    handle = open(data_dir / LOCK_FILE, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise SqliteStoreError(
            f"다른 프로세스가 같은 데이터 디렉터리({data_dir})를 쓰고 있습니다. SQLite 모드는 "
            "컨테이너 하나만 실행합니다"
        ) from None
    return handle


def _backup(connection, data_dir, version):
    directory = data_dir / BACKUP_DIR
    directory.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = directory / f"ontology-v{version:04d}-{stamp}.sqlite"
    backup = sqlite3.connect(target)
    try:
        connection.backup(backup)
    except BaseException:
        backup.close()
        target.unlink(missing_ok=True)
        raise
    backup.close()
    logger.info("SQLite 저장소 migration 전 백업 path=%s", target)
    return target


def migrate(connection, data_dir, migrations):
    """적용하지 않은 migration을 번호 순서로 하나씩 트랜잭션 안에서 적용한다."""
    applied = _applied(connection)
    known = {m.version: m for m in migrations}
    if applied and max(applied) > len(migrations):
        raise SqliteStoreError(
            f"저장소 파일의 스키마 버전({max(applied)})이 이 서버가 아는 버전"
            f"({len(migrations)})보다 높습니다. 더 새 서버로 실행하거나 백업에서 복원하세요"
        )
    if sorted(applied) != list(range(1, len(applied) + 1)):
        raise SqliteStoreError("저장소 파일의 migration 기록에 빈 번호가 있습니다")
    for version, checksum in applied.items():
        if known[version].checksum != checksum:
            raise SqliteStoreError(
                f"이미 적용한 migration {known[version].name}의 내용이 바뀌었습니다. 적용한 파일은 "
                "고치지 않고 새 번호로 더합니다"
            )
    pending = [m for m in migrations if m.version not in applied]
    backup = _backup(connection, data_dir, max(applied)) if pending and applied else None
    for migration in pending:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {VERSION_TABLE} (VERSION INTEGER NOT NULL, "
                "NAME TEXT NOT NULL, CHECKSUM TEXT NOT NULL, APPLIED_AT TEXT NOT NULL, "
                f"CONSTRAINT PK_{VERSION_TABLE} PRIMARY KEY (VERSION))"
            )
            for statement in _statements(migration.sql):
                connection.execute(statement)
            connection.execute(
                f"INSERT INTO {VERSION_TABLE} (VERSION,NAME,CHECKSUM,APPLIED_AT) VALUES "
                "(?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                (migration.version, migration.name, migration.checksum),
            )
            connection.execute("COMMIT")
        except BaseException:
            # SQLITE_FULL·IOERR 등은 SQLite가 이미 rollback했다. 원래 오류를 가리지 않는다.
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            # 첫 migration이 실패하면 파일은 백업과 같다. 재시도마다 백업이 쌓이지 않게 지운다.
            # 앞서 적용에 성공한 migration이 있으면 백업을 남긴다.
            if backup is not None and migration is pending[0]:
                backup.unlink(missing_ok=True)
            raise
        logger.info("SQLite 저장소 migration 적용 name=%s", migration.name)
    return len(migrations)


def _prepare_tmp(directory):
    """작업 파일 디렉터리를 비운다(단일 인스턴스 잠금을 쥔 뒤라 남의 파일은 지우지 않는다).

    SQLite 임시 파일을 여기에 두는 SQLITE_TMPDIR은 sqlite3를 import하기 전에 정해야 하므로
    진입점(app/__main__.py)이 지정한다.
    """
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir()


def scratch_dir():
    """sqlite 모드의 작업 파일 디렉터리(데이터 디렉터리 아래). Oracle 모드는 None(시스템 기본)."""
    from app.config.settings import get_settings

    settings = get_settings()
    if settings.store_backend != "sqlite":
        return None
    return str(Path(settings.ontology_data_dir) / TMP_DIR)


def open_store(data_dir, migrations=None):
    """기동 시 한 번: 디렉터리 확인 → 단일 인스턴스 잠금 → WAL 설정 → migration."""
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise SqliteStoreError(
            f"SQLite {sqlite3.sqlite_version}은 지원하지 않습니다(최소 "
            f"{'.'.join(map(str, MIN_SQLITE_VERSION))})"
        )
    probe = sqlite3.connect(":memory:")
    try:
        probe.execute(JSON1_PROBE).fetchone()
    except sqlite3.OperationalError:
        raise SqliteStoreError(
            f"SQLite {sqlite3.sqlite_version}에 JSON 함수(JSON1)가 없습니다. JSON1을 포함해 빌드한 "
            "SQLite가 필요합니다"
        ) from None
    finally:
        probe.close()
    data_dir = Path(data_dir)
    if not data_dir.is_dir():
        raise SqliteStoreError(f"ONTOLOGY_DATA_DIR 디렉터리가 없습니다: {data_dir}")
    if not os.access(data_dir, os.W_OK | os.X_OK):
        raise SqliteStoreError(f"ONTOLOGY_DATA_DIR에 쓸 수 없습니다: {data_dir}")
    lock = _acquire_lock(data_dir)
    try:
        _prepare_tmp(data_dir / TMP_DIR)
        connection = connect(data_dir / DB_FILE, create=True)
        try:
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise SqliteStoreError(f"WAL 모드를 켤 수 없습니다(journal_mode={mode})")
            migrate(connection, data_dir, load_migrations() if migrations is None else migrations)
        finally:
            connection.close()
    except BaseException:
        lock.close()
        raise
    return SqliteStore(data_dir / DB_FILE, lock)
