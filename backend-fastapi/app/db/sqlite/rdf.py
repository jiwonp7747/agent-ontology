"""SQLite RDF 저장소: 트리플·어휘·출처·정의서(AGENT-418 조각 4).

Oracle 구현(app/db/ontology_rdf_*_repository.py)과 같은 표·컬럼·행 모양·순서를 쓴다. 옮긴 것:
- RAW(32)·HEXTORAW → BLOB에 해시 bytes를 그대로 바인드한다.
- JSON_TABLE 배열 바인드 → `IN (:p0,:p1,...)` 바인드를 CHUNK개씩 나눠 실행한다.
- ROWNUM·ROWID 늦은 행 조회 → 인덱스만 읽는 안쪽 질의의 rowid를 LIMIT/OFFSET으로 고른 뒤
  그 행만 읽는다.
- MERGE → INSERT ... ON CONFLICT / UPDATE ... FROM, JSON_VALUE → json_extract.
- CASE 식 인덱스(L10 삭제 행, L11 이름 키) → 부분 인덱스. 질의가 같은 WHERE 조건을 쓴다.
- 이름 키·출처 제목의 LIKE '%키%' → instr(대소문자 구분, Oracle LIKE와 같은 결과).
- L13 전역 임시 표 → 연결마다 TEMP 표(승인 Session이 처음 쓸 때 만든다).
- call_timeout → progress handler 중단(session.Session.limited).
"""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from time import monotonic
from uuid import NAMESPACE_URL, uuid5

from app.db.ontology_rdf_definition_repository import _definition, _item
from app.db.ontology_rdf_triple_repository import (
    COLUMNS,
    FETCH_ARRAY_SIZE,
    name_key,
    term_hash,
)
from app.db.ontology_rdf_vocabulary_repository import (
    DECLARING_KINDS,
    RDF_TYPE,
    RDFS_COMMENT,
    SUBJECT_CHUNK,
)
from app.db.rows import all_mappings, one_mapping
from app.db.sqlite.repositories import oracle_nulls
from app.db.sqlite.session import (
    RDF_LOCK,
    RDF_LOCK_WAIT_SECONDS,
    SqliteRepository,
    translate_errors,
)
from app.service.ontology_common import DefinitionError

TABLE = "PJT_ONTOLOGY_RDF_TRIPLE"
STAGE = "PJT_ONTOLOGY_RDF_INFER_STAGE"
# 한 질의의 IN 바인드 수. SQLite 바인드 상한(32766)보다 충분히 작게 둔다.
CHUNK = 500
ROW_COLUMNS = ",".join("t." + name for name in COLUMNS.split(","))
WRITE_NAMES = [c.strip().lower() for c in COLUMNS.split(",")] + ["object_name_key"]
# 삭제된 직접 행 목록. IX_PORDFTRIPLE_DELETED(부분 인덱스)와 같은 조건이다.
DELETED = "t.IS_DELETED='Y' AND t.IS_INFERRED='N'"
LIVE_NAME = "t.IS_DELETED='N' AND t.IS_INFERRED='N' AND t.OBJECT_NAME_KEY IS NOT NULL"


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _chunks(values):
    for start in range(0, len(values), CHUNK):
        yield values[start : start + CHUNK]


def _bind(prefix, values, binds):
    names = []
    for index, value in enumerate(values):
        binds[f"{prefix}{index}"] = value
        names.append(f":{prefix}{index}")
    return ",".join(names)


def _kinds(values):
    # SQL에 글자로 넣으므로 코드 상수만 받는다(사용자 입력 아님).
    unknown = set(values) - {"data", "vocabulary", "metadata"}
    if unknown:
        raise ValueError(f"알 수 없는 KIND입니다: {sorted(unknown)}")
    return ",".join(f"'{value}'" for value in values)


def _utc(text):
    return None if text is None else datetime.fromisoformat(text)


def _interrupted(error):
    code = getattr(error, "sqlite_errorcode", None)
    return code is not None and code & 0xFF == sqlite3.SQLITE_INTERRUPT


def listing_where(filters):
    """Oracle listing_where와 같은 조건. 해시는 bytes로 바인드한다."""
    if filters.get("view") == "deleted":
        clauses, params = [DELETED], {}
    else:
        clauses, params = ["t.IS_DELETED='N'"], {}
    if filters.get("origin") is not None:
        clauses.append("t.IS_INFERRED=:inferred")
        params["inferred"] = "Y" if filters["origin"] == "inferred" else "N"
    if filters.get("kind") is not None:
        clauses.append("t.KIND=:kind")
        params["kind"] = filters["kind"]
    for key, column in (
        ("subject", "SUBJECT_HASH"),
        ("predicate", "PREDICATE_HASH"),
        ("object", "OBJECT_IRI_HASH"),
    ):
        if filters.get(key) is not None:
            clauses.append(f"t.{column}=:{key}_hash")
            params[f"{key}_hash"] = term_hash(filters[key])
    for key, path in (
        ("objectType", "type"),
        ("objectLanguage", "language"),
        ("objectDatatype", "datatype"),
    ):
        if filters.get(key) is not None:
            clauses.append(f"json_extract(t.OBJECT_TERM,'$.{path}')=:{key.lower()}")
            params[key.lower()] = filters[key]
    if filters.get("sourceId") is not None:
        clauses.append(
            "t.TRIPLE_ID IN (SELECT l.TRIPLE_ID FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l "
            "WHERE l.SOURCE_ID=:source_id AND l.IS_DELETED='N')"
        )
        params["source_id"] = filters["sourceId"]
    return " AND ".join(clauses), params


def listing_index(filters):
    """Oracle 옵티마이저가 고르는 인덱스(L10 주석)를 직접 지정한다.

    통계가 없는 SQLite 계획기는 정렬을 피하려고 목록 인덱스를 골라 주어·목적어 조건에서도
    표 전체를 훑었다(측정: scripts/measure_sqlite_rdf)."""
    if filters.get("subject") is not None:
        return "IX_PORDFTRIPLE_SUBJ"
    if filters.get("object") is not None:
        return "IX_PORDFTRIPLE_OBJ"
    if filters.get("predicate") is not None:
        return "IX_PORDFTRIPLE_PRED"
    if filters.get("view") == "deleted":
        return "IX_PORDFTRIPLE_DELETED"
    return "IX_PORDFTRIPLE_LIST"


def listing_order(filters):
    if filters.get("view") == "deleted":
        return "t.GRAPH_VERSION DESC,t.TRIPLE_ID DESC"
    return "t.TRIPLE_ID"


@translate_errors
class SqliteTripleRepository(SqliteRepository):
    def __init__(self, path, connection=None, deadline=None):
        super().__init__(path, connection)
        self.deadline = deadline
        self.control = None
        self.check = None

    def _scoped(self, current):
        scoped = type(self)(self.path, current, self.deadline)
        scoped.control, scoped.check = self.control, self.check
        return scoped

    def _check(self, deadline=None):
        from app.service.ontology_rdf_graph import check_resource

        check_resource(deadline=deadline if deadline is not None else self.deadline)
        if self.control is not None:
            self.control.check()
        if self.check is not None:
            self.check()

    def _effective(self, deadline):
        effective = deadline if deadline is not None else self.deadline
        if effective is not None and effective - monotonic() <= 0:
            raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 시간 제한입니다")
        return effective

    def _decode(self, cursor, deadline):
        columns = [str(col[0]).lower() for col in cursor.description]
        rows = []
        while True:
            self._check(deadline)
            batch = cursor.fetchmany(FETCH_ARRAY_SIZE)
            if not batch:
                return rows
            for values in batch:
                row = dict(zip(columns, values, strict=True))
                if "object_term" in row:
                    try:
                        row["object_term"] = json.loads(row["object_term"])
                    except (ValueError, TypeError):
                        raise DefinitionError(
                            503, "RDF_GRAPH_UNAVAILABLE", "저장 트리플 형식이 잘못되었습니다"
                        ) from None
                rows.append(row)

    def _read(self, sql, params=None, *, many=True, deadline=None, timeout_reason=None):
        self._check(deadline)
        effective = self._effective(deadline)
        try:
            with self._session() as current, current.limited(effective):
                try:
                    rows = self._decode(current.connection.execute(sql, params or {}), deadline)
                except sqlite3.Error as error:
                    current.stopped(error)
                    raise
        except sqlite3.Error as error:
            if timeout_reason and _interrupted(error):
                raise DefinitionError(
                    503, timeout_reason, "시간 안에 조회하지 못했습니다. 다시 시도하세요"
                ) from None
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프를 확인할 수 없습니다"
            ) from None
        return rows if many else (rows[0] if rows else None)

    def _read_chunks(self, sql, values, params=None, **options):
        """sql의 {ids}를 values 묶음(CHUNK개)의 바인드로 바꿔 차례로 읽어 합친다."""
        rows = []
        for chunk in _chunks(list(values)):
            binds = dict(params or {})
            rows += self._read(sql.format(ids=_bind("v", chunk, binds)), binds, **options)
        return rows

    def _write(self, sql, rows):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        self.connection.write()
        with self.connection.limited(self.deadline):
            try:
                cursor = self.connection.connection.executemany(
                    sql, [oracle_nulls(r) for r in rows]
                )
            except sqlite3.OperationalError as error:
                self.connection.stopped(error)
                raise
        self._check()
        return cursor.rowcount

    def version(self, *, deadline=None):
        row = self._read(
            f"SELECT COALESCE(MAX(GRAPH_VERSION),0) GRAPH_VERSION FROM {TABLE}",
            many=False,
            deadline=deadline,
        )
        if row is None or type(row["graph_version"]) is not int or row["graph_version"] < 0:
            raise DefinitionError(503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프 버전이 잘못되었습니다")
        return row["graph_version"]

    def all_rows(self, include_deleted=False, *, asserted_only=False):
        filters = [] if include_deleted else ["IS_DELETED='N'"]
        if asserted_only:
            filters.append("IS_INFERRED='N'")
        return self._read(
            f"SELECT {COLUMNS} FROM {TABLE}"
            + (" WHERE " + " AND ".join(filters) if filters else "")
            + " ORDER BY TRIPLE_ID"
        )

    def rows_for_hashes(self, hashes):
        hashes = [bytes(value) for value in dict.fromkeys(hashes)]
        rows = self._read_chunks(
            f"SELECT {COLUMNS} FROM {TABLE} WHERE TRIPLE_HASH IN ({{ids}})", hashes
        )
        return sorted(rows, key=lambda row: row["triple_id"])

    def rows_for_ids(self, triple_ids):
        rows = self._read_chunks(
            f"SELECT {COLUMNS} FROM {TABLE} WHERE TRIPLE_ID IN ({{ids}})", list(triple_ids)
        )
        return sorted(rows, key=lambda row: row["triple_id"])

    def has_source_history(self, source_id):
        return (
            self._read(
                "SELECT 1 AS FOUND FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC WHERE SOURCE_ID=:source_id "
                "LIMIT 1",
                {"source_id": source_id},
                many=False,
            )
            is not None
        )

    def source_links(self, include_deleted=False):
        return self._read(
            "SELECT l.TRIPLE_ID,l.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF,l.IS_DELETED "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID"
            + ("" if include_deleted else " WHERE l.IS_DELETED='N'")
            + " ORDER BY l.TRIPLE_ID,l.SOURCE_ID"
        )

    @contextmanager
    def read_snapshot(self, *, deadline=None):
        if self.connection is not None:
            yield self
            return
        with self._session() as current:
            current.read()
            scoped = type(self)(self.path, current, deadline)
            scoped.control, scoped.check = self.control, self.check
            yield scoped

    def get(self, *, deadline=None, check=None):
        with self.read_snapshot(deadline=deadline) as scoped:
            previous_check = scoped.check
            scoped.check = check or previous_check
            try:
                version = scoped.version()
                rows, sources = scoped.all_rows(), scoped.source_links()
                return {
                    "version": version,
                    "rows": rows,
                    "sources": sources,
                    "stats": scoped.graph_stats(version),
                }
            finally:
                scoped.check = previous_check

    def graph_stats(self, version):
        """그 그래프 버전을 만든 승인의 추론 통계(엔진·프로필). 버전 0은 빈 사전."""
        if not version:
            return {}
        applied = self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE WHERE STATUS='applied' "
            "AND json_extract(PAYLOAD,'$.operation') IN "
            "('rdf_propose','rdf_definition_apply','rdf_metadata_sync') "
            "AND json_extract(PAYLOAD,'$.result.graphVersion')=:graph_version LIMIT 2",
            {"graph_version": str(version)},
        )
        try:
            matches = [json.loads(row["payload"]).get("result", {}) for row in applied]
            matches = [value for value in matches if value.get("graphVersion") == str(version)]
            if len(matches) != 1:
                raise ValueError()
            return matches[0]
        except (TypeError, KeyError, ValueError):
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "그래프 승인 통계를 확인할 수 없습니다"
            ) from None

    # --- 탐색 ------------------------------------------------------------------

    def edges(self, direction, nodes, predicates, limit):
        """노드마다·술어마다 TRIPLE_ID 순 앞 limit행(삭제 안 된 행)."""
        if not nodes:
            return []
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        params, where = {"limit_rows": limit}, ""
        if predicates is not None:
            names = _bind("p", [term_hash(value) for value in predicates], params)
            where = f" AND t.PREDICATE_HASH IN ({names})"
        rows = self._read_chunks(
            f"SELECT {ROW_COLUMNS} FROM (SELECT t.rowid rid,"
            f"ROW_NUMBER() OVER (PARTITION BY t.{column},t.PREDICATE_HASH ORDER BY t.TRIPLE_ID) rn "
            f"FROM {TABLE} t WHERE t.{column} IN ({{ids}}) AND t.IS_DELETED='N'{where}) p "
            f"JOIN {TABLE} t ON t.rowid=p.rid WHERE p.rn<=:limit_rows",
            [term_hash(node) for node in nodes],
            params,
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )
        hash_column = column.lower()
        return sorted(
            rows, key=lambda r: (r[hash_column] or b"", r["predicate_hash"], r["triple_id"])
        )

    def edge_page(self, direction, node, predicate, offset, limit):
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        iri_only = (
            "" if direction == "outgoing" else " AND json_extract(t.OBJECT_TERM,'$.type')='iri'"
        )
        return self._read(
            f"SELECT {ROW_COLUMNS} FROM {TABLE} t WHERE t.{column}=:node_hash "
            f"AND t.PREDICATE_HASH=:predicate_hash AND t.IS_DELETED='N'{iri_only} "
            "ORDER BY t.TRIPLE_ID LIMIT :limit OFFSET :offset",
            {
                "node_hash": term_hash(node),
                "predicate_hash": term_hash(predicate),
                "limit": limit,
                "offset": offset,
            },
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )

    def edge_count(self, direction, node, predicate, cap):
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        iri_only = (
            "" if direction == "outgoing" else " AND json_extract(t.OBJECT_TERM,'$.type')='iri'"
        )
        row = self._read(
            f"SELECT COUNT(*) EDGE_COUNT FROM (SELECT 1 FROM {TABLE} t "
            f"WHERE t.{column}=:node_hash AND t.PREDICATE_HASH=:predicate_hash "
            f"AND t.IS_DELETED='N'{iri_only} LIMIT :cap_rows)",
            {
                "node_hash": term_hash(node),
                "predicate_hash": term_hash(predicate),
                "cap_rows": cap,
            },
            many=False,
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )
        return row["edge_count"]

    def metadata_subject_sources(self, iris):
        rows = self._read_chunks(
            # 괄호 조인 안의 같은 이름 컬럼을 SQLite가 SOURCE_ID:1로 이름 붙이므로 별칭을 고정한다.
            "SELECT t.SUBJECT_IRI,t.TRIPLE_ID,s.SOURCE_ID AS SOURCE_ID,"
            "s.SOURCE_TYPE AS SOURCE_TYPE,s.SOURCE_REF AS SOURCE_REF "
            f"FROM {TABLE} t LEFT JOIN (PJT_ONTOLOGY_RDF_TRIPLE_SRC l "
            "JOIN PJT_ONTOLOGY_RDF_SOURCE s ON s.SOURCE_ID=l.SOURCE_ID) "
            "ON l.TRIPLE_ID=t.TRIPLE_ID AND l.IS_DELETED='N' "
            "WHERE t.SUBJECT_HASH IN ({ids}) "
            "AND t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N'",
            [term_hash(iri) for iri in iris],
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )
        return sorted(rows, key=lambda row: row["triple_id"])

    def metadata_object_iris(self, iris):
        by_hash = {term_hash(iri): iri for iri in iris}
        rows = self._read_chunks(
            f"SELECT DISTINCT t.OBJECT_IRI_HASH H FROM {TABLE} t WHERE t.OBJECT_IRI_HASH IN "
            "({ids}) AND t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N' "
            "AND json_extract(t.OBJECT_TERM,'$.type')='iri'",
            sorted(by_hash),
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )
        return {by_hash[row["h"]] for row in rows}

    @contextmanager
    def lock(self, *, deadline=None):
        """RDF 쓰기 직렬화(Oracle LOCK TABLE ... WAIT 5). 승인 Session에 이름 잠금을 잡는다."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        self._check()
        if not self.connection.lock(RDF_LOCK, RDF_LOCK_WAIT_SECONDS):
            raise DefinitionError(409, "RDF_GRAPH_BUSY", "그래프 승인 잠금 대기 제한입니다")
        yield self

    # --- 쓰기 ------------------------------------------------------------------

    def _row_params(self, value):
        self._check()
        params = {n: value[n] for n in WRITE_NAMES if n != "object_name_key"}
        for name in ("triple_hash", "subject_hash", "predicate_hash"):
            params[name] = bytes(params[name])
        # DB에서 읽어 다시 쓰는 옛 글자 값 행(해시 NULL)도 쓰는 시점에 채운다.
        params["object_iri_hash"] = term_hash(value["object_term"]["value"])
        params["object_name_key"] = name_key(value["predicate_iri"], value["object_term"])
        params["object_term"] = _dumps(value["object_term"])
        return params

    def save_triple(self, value, create=False, *, inferred_only=False):
        self.save_triples([value], create=create, inferred_only=inferred_only)

    def save_triples(self, values, create=False, *, inferred_only=False):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        batch = [self._row_params(value) for value in values]
        if not batch:
            return
        if create:
            self._write(
                f"INSERT INTO {TABLE} ({','.join(WRITE_NAMES).upper()}) "
                f"VALUES ({','.join(':' + n for n in WRITE_NAMES)})",
                batch,
            )
            return
        only = " AND IS_INFERRED='Y'" if inferred_only else ""
        if len(batch) > 1:
            # Oracle MERGE는 문장 끝에서 유일 제약을 보지만 SQLite는 행마다 본다. 행끼리 해시를
            # 맞바꾸는 갱신이 막히지 않게 먼저 겹치지 않는 임시 값(TRIPLE_ID bytes)으로 비운다.
            self._write(
                f"UPDATE {TABLE} SET TRIPLE_HASH=CAST(TRIPLE_ID AS BLOB) "
                f"WHERE TRIPLE_ID=:triple_id{only}",
                [{"triple_id": params["triple_id"]} for params in batch],
            )
        assignments = ",".join(f"{n.upper()}=:{n}" for n in WRITE_NAMES if n != "triple_id")
        self._write(f"UPDATE {TABLE} SET {assignments} WHERE TRIPLE_ID=:triple_id{only}", batch)

    def set_source_link(self, triple_id, source_id, deleted=False):
        self.set_source_links(
            [
                {
                    "triple_id": triple_id,
                    "source_id": source_id,
                    "is_deleted": "Y" if deleted else "N",
                }
            ]
        )

    def set_source_links(self, values):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not values:
            return
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_TRIPLE_SRC (TRIPLE_ID,SOURCE_ID,IS_DELETED) "
            "VALUES (:triple_id,:source_id,:is_deleted) "
            "ON CONFLICT(TRIPLE_ID,SOURCE_ID) DO UPDATE SET IS_DELETED=excluded.IS_DELETED",
            [{k: value[k] for k in ("triple_id", "source_id", "is_deleted")} for value in values],
        )

    # --- 승인 ------------------------------------------------------------------

    def links_for(self, triple_ids):
        rows = self._read_chunks(
            "SELECT l.TRIPLE_ID,l.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF,l.IS_DELETED "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID WHERE l.TRIPLE_ID IN ({ids})",
            sorted(triple_ids),
        )
        return sorted(rows, key=lambda row: (row["triple_id"], row["source_id"]))

    def metadata_term_iris(self, iris, exclude_ids=()):
        if not iris:
            return set()
        by_hash = {term_hash(iri): iri for iri in iris}
        excluded = set(exclude_ids)
        live = "t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N'"
        found = set()
        # 제외 행은 Python에서 거른다(제외 목록이 승인 크기만큼 길 수 있다).
        for column, extra in (
            ("SUBJECT_HASH", ""),
            ("OBJECT_IRI_HASH", " AND json_extract(t.OBJECT_TERM,'$.type')='iri'"),
        ):
            for row in self._read_chunks(
                f"SELECT t.{column} H,t.TRIPLE_ID FROM {TABLE} t WHERE t.{column} IN ({{ids}}) "
                f"AND {live}{extra}",
                sorted(by_hash),
            ):
                if row["triple_id"] not in excluded:
                    found.add(by_hash[row["h"]])
        return found

    def iter_direct(self, kinds=None):
        """현재 직접 행(삭제 안 됨)을 묶음으로 읽어 하나씩 돌려준다. 순서는 정하지 않는다."""
        sql = (
            f"SELECT TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,KIND FROM {TABLE} "
            "WHERE IS_INFERRED='N' AND IS_DELETED='N'"
        )
        params = {}
        if kinds is not None:
            sql += f" AND KIND IN ({_bind('k', sorted(kinds), params)})"
        with self._session() as current, current.limited(self.deadline):
            cursor = current.connection.execute(sql, params)
            columns = [str(col[0]).lower() for col in cursor.description]
            while True:
                self._check()
                try:
                    batch = cursor.fetchmany(FETCH_ARRAY_SIZE)
                except sqlite3.OperationalError as error:
                    current.stopped(error)
                    raise
                if not batch:
                    return
                for values in batch:
                    row = dict(zip(columns, values, strict=True))
                    try:
                        row["object_term"] = json.loads(row["object_term"])
                    except (ValueError, TypeError):
                        raise DefinitionError(
                            503, "RDF_GRAPH_UNAVAILABLE", "저장 트리플 형식이 잘못되었습니다"
                        ) from None
                    yield row

    def count_direct(self):
        row = self._read(
            f"SELECT COUNT(*) TRIPLE_COUNT FROM {TABLE} WHERE IS_DELETED='N' AND IS_INFERRED='N'",
            many=False,
        )
        return row["triple_count"]

    def _stage(self):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        # 연결마다 따로인 TEMP 표(Oracle L13 전역 임시 표 대응). 연결을 닫으면 사라진다.
        self.connection.connection.execute(
            f"CREATE TEMP TABLE IF NOT EXISTS {STAGE} ("
            "TRIPLE_HASH BLOB NOT NULL PRIMARY KEY, TRIPLE_ID TEXT NOT NULL, "
            "SUBJECT_IRI TEXT NOT NULL, SUBJECT_HASH BLOB NOT NULL, PREDICATE_IRI TEXT NOT NULL, "
            "PREDICATE_HASH BLOB NOT NULL, OBJECT_TERM TEXT NOT NULL, "
            "OBJECT_IRI_HASH BLOB NOT NULL, KIND TEXT NOT NULL, OBJECT_NAME_KEY TEXT)"
        )

    def stage_inferred(self, values):
        """도출된 추론 행(row_for 형식)을 임시 표에 넣는다. 같은 해시는 처음 것만 남는다."""
        self._stage()
        batch = []
        for value in values:
            self._check()
            batch.append(
                {
                    "triple_hash": bytes(value["triple_hash"]),
                    "triple_id": value["triple_id"],
                    "subject_iri": value["subject_iri"],
                    "subject_hash": bytes(value["subject_hash"]),
                    "predicate_iri": value["predicate_iri"],
                    "predicate_hash": bytes(value["predicate_hash"]),
                    "object_term": _dumps(value["object_term"]),
                    "object_iri_hash": bytes(value["object_iri_hash"]),
                    "kind": value["kind"],
                    "object_name_key": name_key(value["predicate_iri"], value["object_term"]),
                }
            )
        if batch:
            self._write(
                f"INSERT OR IGNORE INTO {STAGE} (TRIPLE_HASH,TRIPLE_ID,SUBJECT_IRI,SUBJECT_HASH,"
                "PREDICATE_IRI,PREDICATE_HASH,OBJECT_TERM,OBJECT_IRI_HASH,KIND,OBJECT_NAME_KEY) "
                "VALUES (:triple_hash,:triple_id,:subject_iri,:subject_hash,:predicate_iri,"
                ":predicate_hash,:object_term,:object_iri_hash,:kind,:object_name_key)",
                batch,
            )

    def clear_staged(self):
        self._stage()
        self._write(f"DELETE FROM {STAGE}", [{}])

    def count_staged_inferred(self):
        self._stage()
        row = self._read(
            f"SELECT COUNT(*) TRIPLE_COUNT FROM {STAGE} s WHERE NOT EXISTS "
            f"(SELECT 1 FROM {TABLE} t WHERE t.TRIPLE_HASH=s.TRIPLE_HASH "
            "AND t.IS_INFERRED='N' AND t.IS_DELETED='N')",
            many=False,
        )
        return row["triple_count"]

    def apply_inferred(self, version):
        """임시 표의 도출 결과로 저장된 추론 행을 맞춘다(Oracle MERGE와 같은 세 단계)."""
        self._stage()
        params = [{"version": version}]
        self._write(
            f"UPDATE {TABLE} SET IS_DELETED='Y',GRAPH_VERSION=:version "
            "WHERE IS_INFERRED='Y' AND IS_DELETED='N' AND NOT EXISTS (SELECT 1 FROM "
            f"{STAGE} s WHERE s.TRIPLE_HASH={TABLE}.TRIPLE_HASH)",
            params,
        )
        self._write(
            f"UPDATE {TABLE} SET IS_INFERRED='Y',IS_DELETED='N',KIND=s.KIND,"
            "OBJECT_IRI_HASH=s.OBJECT_IRI_HASH,OBJECT_NAME_KEY=s.OBJECT_NAME_KEY,"
            f"GRAPH_VERSION=:version FROM {STAGE} s WHERE {TABLE}.TRIPLE_HASH=s.TRIPLE_HASH "
            f"AND ({TABLE}.IS_DELETED='Y' OR ({TABLE}.IS_INFERRED='Y' AND "
            f"({TABLE}.KIND<>s.KIND OR {TABLE}.OBJECT_IRI_HASH IS NULL)))",
            params,
        )
        self._write(
            f"INSERT INTO {TABLE} (TRIPLE_ID,TRIPLE_HASH,SUBJECT_IRI,SUBJECT_HASH,PREDICATE_IRI,"
            "PREDICATE_HASH,OBJECT_TERM,OBJECT_IRI_HASH,KIND,OBJECT_NAME_KEY,IS_INFERRED,"
            "IS_DELETED,GRAPH_VERSION) SELECT s.TRIPLE_ID,s.TRIPLE_HASH,s.SUBJECT_IRI,"
            "s.SUBJECT_HASH,s.PREDICATE_IRI,s.PREDICATE_HASH,s.OBJECT_TERM,s.OBJECT_IRI_HASH,"
            f"s.KIND,s.OBJECT_NAME_KEY,'Y','N',:version FROM {STAGE} s WHERE NOT EXISTS "
            f"(SELECT 1 FROM {TABLE} t WHERE t.TRIPLE_HASH=s.TRIPLE_HASH)",
            params,
        )
        row = self._read(
            f"SELECT COUNT(*) TRIPLE_COUNT FROM {TABLE} WHERE IS_INFERRED='Y' AND IS_DELETED='N'",
            many=False,
        )
        return row["triple_count"]

    def rows_without_history(self):
        return self._read(
            f"SELECT {COLUMNS} FROM {TABLE} t "
            "WHERE t.IS_INFERRED='N' AND t.IS_DELETED='N' AND NOT EXISTS "
            "(SELECT 1 FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST h WHERE h.TRIPLE_ID=t.TRIPLE_ID) "
            "ORDER BY t.TRIPLE_ID"
        )

    def append_history(self, values):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not values:
            return
        batch = []
        for value in values:
            self._check()
            batch.append(
                {
                    **{k: value.get(k) for k in ("hist_id", "triple_id", "graph_version")},
                    **{k: value.get(k) for k in ("action", "definition_id", "change_id")},
                    "create_user_id": value["create_user_id"],
                    "snapshot": _dumps(value["snapshot"]),
                }
            )
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_TRIPLE_HIST (HIST_ID,TRIPLE_ID,GRAPH_VERSION,ACTION,"
            "SNAPSHOT,DEFINITION_ID,CHANGE_ID,CREATE_USER_ID) VALUES (:hist_id,:triple_id,"
            ":graph_version,:action,:snapshot,:definition_id,:change_id,:create_user_id)",
            batch,
        )

    # --- 목록 ------------------------------------------------------------------

    def list_rows(self, filters, limit, offset=0):
        """조건에 맞는 한 쪽. 인덱스에서 rowid만 세어 고르고 그 쪽 행만 읽는다."""
        where, params = listing_where(filters)
        order = listing_order(filters)
        return self._read(
            f"SELECT {ROW_COLUMNS} FROM (SELECT t.rowid rid FROM {TABLE} t "
            f"INDEXED BY {listing_index(filters)} WHERE {where} "
            f"ORDER BY {order} LIMIT :limit OFFSET :offset) p "
            f"JOIN {TABLE} t ON t.rowid=p.rid ORDER BY {order}",
            {**params, "limit": limit, "offset": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )

    def count_rows(self, filters):
        where, params = listing_where(filters)
        row = self._read(
            f"SELECT COUNT(*) TRIPLE_COUNT FROM {TABLE} t INDEXED BY {listing_index(filters)} "
            f"WHERE {where}",
            params,
            many=False,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return row["triple_count"]

    def active_links(self, triple_ids):
        rows = self._read_chunks(
            "SELECT l.TRIPLE_ID,l.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID WHERE l.IS_DELETED='N' AND l.TRIPLE_ID IN ({ids})",
            list(triple_ids),
        )
        return sorted(rows, key=lambda row: (row["triple_id"], row["source_id"]))

    def sources_for(self, source_ids):
        return self._read_chunks(
            "SELECT SOURCE_ID,TITLE,SOURCE_TYPE,SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE SOURCE_ID IN ({ids})",
            sorted(source_ids),
        )

    def last_active_sources(self, triple_ids):
        rows = self._read_chunks(
            "SELECT TRIPLE_ID,SNAPSHOT FROM (SELECT h.TRIPLE_ID,h.SNAPSHOT,ROW_NUMBER() OVER ("
            "PARTITION BY h.TRIPLE_ID ORDER BY h.GRAPH_VERSION DESC,h.CREATE_DATETIME DESC,"
            "h.HIST_ID DESC) rn FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST h WHERE h.TRIPLE_ID IN ({ids}) "
            "AND json_extract(h.SNAPSHOT,'$.isDeleted')=0) WHERE rn=1",
            list(triple_ids),
        )
        return {row["triple_id"]: json.loads(row["snapshot"]).get("sources", []) for row in rows}

    def history(self, triple_id, limit=50, offset=0):
        rows = self._read(
            "SELECT HIST_ID,TRIPLE_ID,GRAPH_VERSION,ACTION,SNAPSHOT,DEFINITION_ID,CHANGE_ID,"
            "CREATE_USER_ID,CREATE_DATETIME FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST "
            "WHERE TRIPLE_ID=:triple_id ORDER BY GRAPH_VERSION,CREATE_DATETIME,HIST_ID "
            "LIMIT :limit OFFSET :offset",
            {"triple_id": triple_id, "limit": limit, "offset": offset},
        )
        return [
            {
                "histId": row["hist_id"],
                "tripleId": row["triple_id"],
                "graphVersion": str(row["graph_version"]),
                "action": row["action"],
                "snapshot": json.loads(row["snapshot"]),
                "definitionId": row["definition_id"],
                "changeId": row["change_id"],
                "createUserId": row["create_user_id"],
                "createdAt": _utc(row["create_datetime"]).isoformat(),
            }
            for row in rows
        ]


@translate_errors
class SqliteVocabularyRepository(SqliteTripleRepository):
    """어휘 목록·상세·원본 없음. read_snapshot()으로 한 스냅샷에서 여러 질의를 읽는다."""

    @staticmethod
    def _part(index, part, missing_description, binds, columns):
        """구간 하나(유형 × KIND)의 SELECT(목적어+술어 인덱스의 등호 조건 뒤 TRIPLE_ID 순)."""
        _order, type_iri, kind, earlier = part
        binds["rdf_type"] = term_hash(RDF_TYPE)
        binds[f"t{index}"] = term_hash(type_iri)
        sql = (
            f"SELECT {columns} FROM {TABLE} t "
            f"WHERE t.OBJECT_IRI_HASH=:t{index} AND t.PREDICATE_HASH=:rdf_type "
            f"AND t.IS_DELETED='N' AND t.IS_INFERRED='N' AND t.KIND={_kinds((kind,))}"
        )
        if earlier:
            names = _bind(f"e{index}_", [term_hash(other) for other in earlier], binds)
            sql += (
                f" AND NOT EXISTS (SELECT 1 FROM {TABLE} e "
                "WHERE e.SUBJECT_HASH=t.SUBJECT_HASH AND e.PREDICATE_HASH=:rdf_type "
                "AND e.IS_DELETED='N' AND e.IS_INFERRED='N' "
                f"AND e.KIND IN ({_kinds(DECLARING_KINDS)}) AND e.OBJECT_IRI_HASH IN ({names}))"
            )
        if missing_description:
            binds["comment_hash"] = term_hash(RDFS_COMMENT)
            sql += (
                f" AND NOT EXISTS (SELECT 1 FROM {TABLE} c "
                "WHERE c.SUBJECT_HASH=t.SUBJECT_HASH AND c.PREDICATE_HASH=:comment_hash "
                "AND c.IS_DELETED='N' AND c.IS_INFERRED='N')"
            )
        return sql

    def declaration_counts(self, parts, missing_description=False):
        if not parts:
            return []
        binds = {}
        union = " UNION ALL ".join(
            self._part(i, part, missing_description, binds, f"{i} PART")
            for i, part in enumerate(parts)
        )
        rows = self._read(
            f"SELECT PART,COUNT(*) TERM_COUNT FROM ({union}) GROUP BY PART",
            binds,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        found = {int(row["part"]): int(row["term_count"]) for row in rows}
        return [found.get(i, 0) for i in range(len(parts))]

    def declaration_page(self, parts, limit, offset, missing_description=False, counts=None):
        """선언 행 한 쪽: 구간 순서 → TRIPLE_ID 순. 행마다 ord(유형 순번)를 단다."""
        if not parts or limit <= 0:
            return []
        if counts is None:
            return self._union_page(parts, limit, offset, missing_description)
        rows, skip, remaining = [], offset, limit
        for index, (part, count) in enumerate(zip(parts, counts, strict=True)):
            if remaining <= 0:
                break
            if skip >= count:
                skip -= count
                continue
            take = min(count - skip, remaining)
            remaining -= take
            binds = {}
            sql = self._part(index, part, missing_description, binds, "t.rowid RID")
            found = self._read(
                f"SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.KIND FROM ({sql} ORDER BY t.TRIPLE_ID "
                f"LIMIT :take OFFSET :skip) p JOIN {TABLE} t ON t.rowid=p.RID ORDER BY t.TRIPLE_ID",
                {**binds, "take": take, "skip": skip},
                timeout_reason="RDF_LIST_TIMEOUT",
            )
            rows += [{"ord": part[0], **row} for row in found]
            skip = 0
        return rows

    def _union_page(self, parts, limit, offset, missing_description):
        binds = {"last_row": offset + limit}
        union = " UNION ALL ".join(
            "SELECT * FROM ("
            + self._part(i, part, missing_description, binds, f"{i} PART,t.TRIPLE_ID,t.rowid RID")
            + " ORDER BY t.TRIPLE_ID LIMIT :last_row)"
            for i, part in enumerate(parts)
        )
        rows = self._read(
            "SELECT p.PART,t.TRIPLE_ID,t.SUBJECT_IRI,t.KIND FROM ("
            f"SELECT PART,TRIPLE_ID,RID FROM ({union}) ORDER BY PART,TRIPLE_ID "
            f"LIMIT :limit OFFSET :offset) p JOIN {TABLE} t ON t.rowid=p.RID "
            "ORDER BY p.PART,t.TRIPLE_ID",
            {**binds, "limit": limit, "offset": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [{"ord": parts[int(row.pop("part"))][0], **row} for row in rows]

    def subjects_named(self, text, predicates, cap):
        binds = {"name": term_hash(text), "cap": cap}
        names = _bind("p", [term_hash(p) for p in predicates], binds)
        rows = self._read(
            f"SELECT t.SUBJECT_IRI FROM {TABLE} t WHERE t.OBJECT_IRI_HASH=:name "
            f"AND t.PREDICATE_HASH IN ({names}) AND t.IS_DELETED='N' AND t.IS_INFERRED='N' "
            "ORDER BY t.TRIPLE_ID LIMIT :cap",
            binds,
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row["subject_iri"] for row in rows]

    def subjects_containing(self, key, cap):
        """이름 일부: 이름 키(IX_PORDFTRIPLE_NAMEKEY 부분 인덱스)에 key가 든 서로 다른 주어."""
        hashes = self._read(
            f"SELECT DISTINCT t.SUBJECT_HASH H FROM {TABLE} t INDEXED BY IX_PORDFTRIPLE_NAMEKEY "
            f"WHERE {LIVE_NAME} "
            "AND instr(t.OBJECT_NAME_KEY,:key)>0 LIMIT :cap",
            {"key": key, "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        if not hashes:
            return []
        rows = self._read_chunks(
            f"SELECT t.SUBJECT_IRI FROM {TABLE} t WHERE t.TRIPLE_ID IN (SELECT MIN(x.TRIPLE_ID) "
            f"FROM {TABLE} x WHERE x.SUBJECT_HASH IN ({{ids}}) GROUP BY x.SUBJECT_HASH)",
            [row["h"] for row in hashes],
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row["subject_iri"] for row in rows]

    def rows_by_subject(self, subjects, predicates):
        wanted = sorted(set(subjects or ()))
        rows = []
        for start in range(0, len(wanted), SUBJECT_CHUNK):
            chunk = wanted[start : start + SUBJECT_CHUNK]
            binds = {}
            subject_names = _bind("s", [term_hash(s) for s in chunk], binds)
            names = _bind("p", [term_hash(p) for p in predicates], binds)
            rows += self._read(
                "SELECT t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND,t.TRIPLE_ID FROM "
                f"{TABLE} t WHERE t.SUBJECT_HASH IN ({subject_names}) "
                f"AND t.PREDICATE_HASH IN ({names}) AND t.IS_DELETED='N' AND t.IS_INFERRED='N' "
                "ORDER BY t.TRIPLE_ID",
                binds,
                timeout_reason="RDF_LIST_TIMEOUT",
            )
        found = set(wanted)
        rows = [row for row in rows if row["subject_iri"] in found]  # 해시 충돌 방어
        return sorted(rows, key=lambda row: row["triple_id"])

    def subject_rows(self, iri, cap):
        rows = self._read(
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.SUBJECT_HASH=:subject AND t.IS_DELETED='N' "
            "AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID LIMIT :cap",
            {"subject": term_hash(iri), "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row for row in rows if row["subject_iri"] == iri]

    def object_rows(self, iri, predicates, cap):
        binds = {"object": term_hash(iri), "cap": cap}
        names = _bind("p", [term_hash(p) for p in predicates], binds)
        rows = self._read(
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.OBJECT_IRI_HASH=:object AND t.PREDICATE_HASH IN ({names}) "
            "AND json_extract(t.OBJECT_TERM,'$.type')='iri' "
            "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID LIMIT :cap",
            binds,
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [
            row
            for row in rows
            if row["object_term"]["type"] == "iri" and row["object_term"]["value"] == iri
        ]

    def predicate_rows(self, iri, cap):
        rows = self._read(
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.PREDICATE_HASH=:predicate AND t.IS_DELETED='N' "
            "AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID LIMIT :cap",
            {"predicate": term_hash(iri), "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row for row in rows if row["predicate_iri"] == iri]

    def triple_sources(self, triple_ids):
        rows = self._read_chunks(
            "SELECT l.TRIPLE_ID,s.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID WHERE l.IS_DELETED='N' AND l.TRIPLE_ID IN ({ids})",
            sorted(set(triple_ids)),
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        found = {}
        for row in sorted(rows, key=lambda r: (r["triple_id"], r["source_id"])):
            found.setdefault(row["triple_id"], []).append(
                {
                    "sourceId": row["source_id"],
                    "title": row["title"],
                    "sourceType": row.get("source_type") or "document",
                    **({"sourceRef": row["source_ref"]} if row.get("source_ref") else {}),
                }
            )
        return found

    def usage_counts(self, iri):
        value = term_hash(iri)
        counts = {}
        for name, column, extra in (
            ("asSubject", "SUBJECT_HASH", ""),
            ("asPredicate", "PREDICATE_HASH", ""),
            ("asObject", "OBJECT_IRI_HASH", " AND json_extract(OBJECT_TERM,'$.type')='iri'"),
        ):
            row = self._read(
                f"SELECT COUNT(*) USAGE_COUNT FROM {TABLE} WHERE {column}=:term "
                f"AND IS_DELETED='N' AND IS_INFERRED='N'{extra}",
                {"term": value},
                many=False,
                timeout_reason="RDF_COUNT_TIMEOUT",
            )
            counts[name] = int(row["usage_count"]) if row else 0
        return counts

    def metadata_source_refs(self):
        """SOURCE_TYPE='metadata' 출처의 식별자 전부(IX_PORDFSOURCE_TYPE 인덱스만 읽는다)."""
        rows = self._read(
            "SELECT SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE SOURCE_TYPE='metadata' AND SOURCE_REF IS NOT NULL",
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return {row["source_ref"] for row in rows}

    def metadata_sources_by_ref(self, refs):
        rows = self._read_chunks(
            "SELECT s.SOURCE_ID,s.SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE s "
            "WHERE s.SOURCE_TYPE='metadata' AND s.SOURCE_REF IN ({ids})",
            sorted(set(refs)),
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return sorted(rows, key=lambda row: (row["source_ref"], row["source_id"]))

    def source_rows(self, source_ids, kinds, cap):
        if not source_ids:
            return {}
        found = {}
        for chunk in _chunks(sorted(set(source_ids))):
            binds = {}
            names = _bind("s", chunk, binds)
            base = (
                "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_TRIPLE t "
                f"ON t.TRIPLE_ID=l.TRIPLE_ID WHERE l.IS_DELETED='N' AND l.SOURCE_ID IN ({names}) "
                f"AND t.IS_DELETED='N' AND t.IS_INFERRED='N' AND t.KIND IN ({_kinds(kinds)})"
            )
            for row in self._read(
                f"SELECT l.SOURCE_ID,COUNT(*) ROW_COUNT {base} GROUP BY l.SOURCE_ID",
                binds,
                timeout_reason="RDF_COUNT_TIMEOUT",
            ):
                found[row["source_id"]] = {"count": int(row["row_count"]), "subjects": []}
            for row in self._read(
                "SELECT SOURCE_ID,SUBJECT_IRI FROM (SELECT l.SOURCE_ID,t.SUBJECT_IRI,"
                f"ROW_NUMBER() OVER (PARTITION BY l.SOURCE_ID ORDER BY t.TRIPLE_ID) RN {base}) "
                "WHERE RN<=:cap ORDER BY SOURCE_ID,RN",
                {**binds, "cap": cap},
                timeout_reason="RDF_LIST_TIMEOUT",
            ):
                found[row["source_id"]]["subjects"].append(row["subject_iri"])
        return found

    def predicate_sources(self, predicates, kinds):
        binds = {}
        names = _bind("p", [term_hash(p) for p in predicates], binds)
        rows = self._read(
            f"SELECT l.SOURCE_ID,COUNT(*) ROW_COUNT FROM {TABLE} t "
            "JOIN PJT_ONTOLOGY_RDF_TRIPLE_SRC l ON l.TRIPLE_ID=t.TRIPLE_ID "
            f"WHERE t.PREDICATE_HASH IN ({names}) AND t.IS_DELETED='N' AND t.IS_INFERRED='N' "
            f"AND t.KIND IN ({_kinds(kinds)}) AND l.IS_DELETED='N' "
            "GROUP BY l.SOURCE_ID ORDER BY l.SOURCE_ID",
            binds,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return {row["source_id"]: int(row["row_count"]) for row in rows}


@translate_errors
class SqliteSourceRepository(SqliteTripleRepository):
    def get(self, source_id):
        return self._read(
            "SELECT SOURCE_ID,TITLE,TITLE_KEY,REGISTER_REQUEST_ID,REGISTER_DIGEST,"
            "SOURCE_TYPE,SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE WHERE SOURCE_ID=:source_id",
            {"source_id": source_id},
            many=False,
        )

    def find_request(self, request_id):
        return self._read(
            "SELECT SOURCE_ID,TITLE,TITLE_KEY,REGISTER_REQUEST_ID,REGISTER_DIGEST "
            "FROM PJT_ONTOLOGY_RDF_SOURCE WHERE REGISTER_REQUEST_ID=:request_id",
            {"request_id": request_id},
            many=False,
        )

    def search(self, query, limit=20, offset=0):
        """제목 중간 일치. IX_PORDFSOURCE_TITLE(TITLE_KEY, SOURCE_ID)만 훑어 쪽 위치를 찾는다."""
        return self._read(
            "SELECT s.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF FROM (SELECT rowid rid "
            "FROM PJT_ONTOLOGY_RDF_SOURCE WHERE instr(TITLE_KEY,:query)>0 "
            "ORDER BY TITLE_KEY,SOURCE_ID LIMIT :limit OFFSET :offset) p "
            "JOIN PJT_ONTOLOGY_RDF_SOURCE s ON s.rowid=p.rid ORDER BY s.TITLE_KEY,s.SOURCE_ID",
            {"query": query, "limit": limit, "offset": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )

    def count(self, query):
        row = self._read(
            "SELECT COUNT(*) SOURCE_COUNT FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE instr(TITLE_KEY,:query)>0",
            {"query": query},
            many=False,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return row["source_count"]

    def has_history(self, source_id):
        return self.has_source_history(source_id)

    def register(self, value):
        """출처 예약은 독립 트랜잭션으로 바로 저장한다."""
        with self._session() as current:
            scoped = type(self)(self.path, current)
            scoped._write(
                "INSERT INTO PJT_ONTOLOGY_RDF_SOURCE "
                "(SOURCE_ID,TITLE,TITLE_KEY,REGISTER_REQUEST_ID,REGISTER_DIGEST) VALUES "
                "(:source_id,:title,:title_key,:register_request_id,:register_digest)",
                [{**value, "register_digest": bytes(value["register_digest"])}],
            )
        return value

    def ensure_sources(self, values):
        """종류 지정 출처를 없으면 만든다(승인·자동 반영 트랜잭션 안, commit하지 않음)."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not values:
            return {}
        from app.service.ontology_rdf import title_key

        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_SOURCE (SOURCE_ID,TITLE,TITLE_KEY,REGISTER_REQUEST_ID,"
            "REGISTER_DIGEST,SOURCE_TYPE,SOURCE_REF) VALUES (:source_id,:title,:title_key,"
            ":register_request_id,:register_digest,:source_type,:source_ref) "
            "ON CONFLICT(SOURCE_ID) DO NOTHING",
            [
                {
                    "source_id": value["source_id"],
                    "title": value["title"],
                    "title_key": title_key(value["title"]),
                    "register_request_id": str(
                        uuid5(NAMESPACE_URL, "rdf-source:" + value["source_id"])
                    ),
                    "register_digest": hashlib.sha256(value["source_id"].encode()).digest(),
                    "source_type": value["source_type"],
                    "source_ref": value.get("source_ref"),
                }
                for value in values
            ],
        )
        rows = self.sources_for({value["source_id"] for value in values})
        return {row["source_id"]: row for row in rows}

    def update_metadata_titles(self, titles):
        """메타데이터 출처 제목을 지금 이름으로 고친다. 바뀐 행 수를 돌려준다."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not titles:
            return 0
        from app.service.ontology_rdf import title_key

        def fit(title):
            # Oracle TITLE(VARCHAR2 800 BYTE)과 같은 길이로 자른다.
            return title.encode("utf-8")[:800].decode("utf-8", "ignore")

        return self._write(
            "UPDATE PJT_ONTOLOGY_RDF_SOURCE SET TITLE=:title,TITLE_KEY=:title_key "
            "WHERE SOURCE_ID=:source_id AND SOURCE_TYPE='metadata' "
            "AND (TITLE<>:title OR TITLE_KEY<>:title_key)",
            [
                {"source_id": sid, "title": fit(title), "title_key": title_key(fit(title))}
                for sid, title in sorted(titles.items())
            ],
        )


_DEFINITION_COLUMNS = (
    "DEFINITION_ID,TITLE,STATUS,SOURCE_TYPE,SOURCE_REF,REVISION,BASE_GRAPH_VERSION,"
    "APPLIED_GRAPH_VERSION,CHANGE_ID,CREATE_USER_ID,CREATE_DATETIME,UPDATE_USER_ID,"
    "UPDATE_DATETIME"
)


def _definition_row(row):
    return _definition(
        {
            **row,
            "create_datetime": _utc(row["create_datetime"]),
            "update_datetime": _utc(row["update_datetime"]),
        }
    )


@translate_errors
class SqliteDefinitionRepository(SqliteRepository):
    @contextmanager
    def transaction(self):
        with self._session() as current:
            yield self._scoped(current)

    def _rows(self, sql, params, many=True):
        with self._session() as current:
            cursor = current.connection.execute(sql, params)
            return all_mappings(cursor) if many else one_mapping(cursor)

    def _write(self, sql, params, many=False):
        if self.connection is None:
            raise RuntimeError("정의서 쓰기는 transaction 안에서만 수행합니다")
        self.connection.write()
        connection = self.connection.connection
        if many:
            return connection.executemany(sql, [oracle_nulls(p) for p in params]).rowcount
        return connection.execute(sql, oracle_nulls(params)).rowcount

    def get(self, definition_id, *, lock=False):
        if lock and self.connection is not None:
            # Oracle SELECT ... FOR UPDATE WAIT 10
            self.connection.require_lock(f"definition:{definition_id}")
        row = self._rows(
            f"SELECT {_DEFINITION_COLUMNS} FROM PJT_ONTOLOGY_RDF_DEFINITION "
            "WHERE DEFINITION_ID=:definition_id",
            {"definition_id": definition_id},
            many=False,
        )
        return _definition_row(row) if row else None

    def list(self, limit, offset, status=None):
        rows = self._rows(
            f"SELECT {_DEFINITION_COLUMNS} FROM PJT_ONTOLOGY_RDF_DEFINITION "
            "WHERE (:status IS NULL OR STATUS=:status) ORDER BY UPDATE_DATETIME DESC,DEFINITION_ID "
            "LIMIT :limit OFFSET :offset",
            {"status": status, "limit": limit, "offset": offset},
        )
        return [_definition_row(row) for row in rows]

    def items(self, definition_id):
        rows = self._rows(
            "SELECT ITEM_ID,SEQ_NO,ACTION,KIND,TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,"
            "BASE_HASH FROM PJT_ONTOLOGY_RDF_DEF_ITEM WHERE DEFINITION_ID=:definition_id "
            "ORDER BY SEQ_NO",
            {"definition_id": definition_id},
        )
        return [_item(row) for row in rows]

    def create(self, value):
        from app.db.sqlite.session import NOW

        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEFINITION (DEFINITION_ID,TITLE,STATUS,SOURCE_TYPE,"
            "SOURCE_REF,REVISION,BASE_GRAPH_VERSION,APPLIED_GRAPH_VERSION,CHANGE_ID,CREATE_USER_ID,"
            "CREATE_DATETIME,UPDATE_USER_ID,UPDATE_DATETIME) VALUES (:definition_id,:title,:status,"
            ":source_type,:source_ref,:revision,:base_graph_version,:applied_graph_version,"
            f":change_id,:actor,{NOW},:actor,{NOW})",
            {
                "definition_id": value["definitionId"],
                "title": value["title"],
                "status": value["status"],
                "source_type": value["sourceType"],
                "source_ref": value["sourceRef"],
                "revision": value["revision"],
                "base_graph_version": value.get("baseGraphVersion"),
                "applied_graph_version": value.get("appliedGraphVersion"),
                "change_id": value.get("changeId"),
                "actor": value["createUserId"],
            },
        )

    def update(self, value, expected_revision):
        """낙관적 잠금: 기준 revision이 같을 때만 바꾼다. 바뀐 행 수(0 또는 1)를 돌려준다."""
        from app.db.sqlite.session import NOW

        return self._write(
            "UPDATE PJT_ONTOLOGY_RDF_DEFINITION SET TITLE=:title,STATUS=:status,"
            "SOURCE_TYPE=:source_type,SOURCE_REF=:source_ref,REVISION=:revision,"
            "BASE_GRAPH_VERSION=:base_graph_version,APPLIED_GRAPH_VERSION=:applied_graph_version,"
            f"CHANGE_ID=:change_id,UPDATE_USER_ID=:actor,UPDATE_DATETIME={NOW} "
            "WHERE DEFINITION_ID=:definition_id AND REVISION=:expected_revision",
            {
                "definition_id": value["definitionId"],
                "title": value["title"],
                "status": value["status"],
                "source_type": value["sourceType"],
                "source_ref": value["sourceRef"],
                "revision": value["revision"],
                "base_graph_version": value["baseGraphVersion"],
                "applied_graph_version": value["appliedGraphVersion"],
                "change_id": value["changeId"],
                "actor": value["updateUserId"],
                "expected_revision": expected_revision,
            },
        )

    def replace_items(self, definition_id, items):
        self._write(
            "DELETE FROM PJT_ONTOLOGY_RDF_DEF_ITEM WHERE DEFINITION_ID=:definition_id",
            {"definition_id": definition_id},
        )
        if not items:
            return
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEF_ITEM (ITEM_ID,DEFINITION_ID,SEQ_NO,ACTION,KIND,"
            "TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,BASE_HASH) VALUES (:item_id,"
            ":definition_id,:seq_no,:action,:kind,:triple_id,:subject_iri,:predicate_iri,"
            ":object_term,:base_hash)",
            [
                {
                    "item_id": item["itemId"],
                    "definition_id": definition_id,
                    "seq_no": item["seqNo"],
                    "action": item["action"],
                    "kind": item["kind"],
                    "triple_id": item.get("tripleId"),
                    "subject_iri": item.get("subject"),
                    "predicate_iri": item.get("predicate"),
                    "object_term": _dumps(item["object"])
                    if item.get("object") is not None
                    else None,
                    "base_hash": bytes.fromhex(item["baseHash"]) if item.get("baseHash") else None,
                }
                for item in items
            ],
            many=True,
        )

    def append_revision(self, definition_id, revision, snapshot, actor):
        self._write(
            "INSERT INTO PJT_ONTOLOGY_RDF_DEF_REV (DEFINITION_ID,REVISION,SNAPSHOT,"
            "CREATE_USER_ID) VALUES (:definition_id,:revision,:snapshot,:actor)",
            {
                "definition_id": definition_id,
                "revision": revision,
                "snapshot": json.dumps(snapshot, ensure_ascii=False),
                "actor": actor,
            },
        )

    def copy_links(self, definition_id, *, with_copies=False):
        row = self._rows(
            "SELECT json_extract(SNAPSHOT,'$.copiedFrom') COPIED_FROM "
            "FROM PJT_ONTOLOGY_RDF_DEF_REV WHERE DEFINITION_ID=:definition_id AND REVISION=1",
            {"definition_id": definition_id},
            many=False,
        )
        copies = []
        if with_copies:
            copies = self._rows(
                "SELECT d.DEFINITION_ID,d.TITLE FROM PJT_ONTOLOGY_RDF_DEF_REV r "
                "JOIN PJT_ONTOLOGY_RDF_DEFINITION d ON d.DEFINITION_ID=r.DEFINITION_ID "
                "WHERE r.REVISION=1 AND json_extract(r.SNAPSHOT,'$.copiedFrom')=:definition_id "
                "LIMIT 20",
                {"definition_id": definition_id},
            )
        return {
            "copiedFrom": row["copied_from"] if row else None,
            "copies": [{"definitionId": c["definition_id"], "title": c["title"]} for c in copies],
        }

    def revisions(self, definition_id, limit, offset):
        rows = self._rows(
            "SELECT DEFINITION_ID,REVISION,SNAPSHOT,CREATE_USER_ID,CREATE_DATETIME "
            "FROM PJT_ONTOLOGY_RDF_DEF_REV WHERE DEFINITION_ID=:definition_id "
            "ORDER BY REVISION DESC LIMIT :limit OFFSET :offset",
            {"definition_id": definition_id, "limit": limit, "offset": offset},
        )
        return [
            {
                "definitionId": row["definition_id"],
                "revision": int(row["revision"]),
                "snapshot": json.loads(row["snapshot"]),
                "createUserId": row["create_user_id"],
                "createdAt": _utc(row["create_datetime"]).isoformat(),
            }
            for row in rows
        ]
