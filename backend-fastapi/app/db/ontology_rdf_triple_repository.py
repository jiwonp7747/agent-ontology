"""트리플 행 저장소. 승인 연결의 commit/rollback은 변경 큐가 소유한다."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC
from time import monotonic
from uuid import uuid4

import oracledb

from app.db.database import get_connection_pool
from app.db.oracle_errors import TIMEOUT_CODES, is_timeout, translate_errors
from app.db.rows import one_mapping
from app.service.ontology_common import DefinitionError

FETCH_ARRAY_SIZE = 1000


def mark_timed_out(connection, error):
    """call_timeout으로 끊긴 연결은 다시 쓰지 않는다(AGENT-400 500만 건 검증).

    thin 모드에서 시간 초과 뒤 같은 연결을 쓰면 같은 SQL 재실행이 ORA-01002·TypeError로,
    rollback이 `DPY-5000 unknown protocol message type`(프로토콜 어긋남)으로 실패했다.
    표시만 해 두고 `_connection`이 rollback 없이 풀에서 버린다(pool.drop).
    """
    if is_timeout(error):
        connection.rdf_unusable = True


def unusable(connection):
    return getattr(connection, "rdf_unusable", False) is True


def discard(pool, connection):
    """쓸 수 없게 된 연결을 풀에서 버린다. 실패해도 원래 오류를 가리지 않는다.

    drop이 실패하면 close를 부른다. 풀 연결의 close는 드라이버가 풀에 되돌리므로(버리지 않음) 이때는
    풀의 연결 상태 확인에 맡긴다. close도 실패하면 원래 오류를 우선한다.
    """
    try:
        pool.drop(connection)
    except Exception:  # noqa: BLE001
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass


COLUMNS = (
    "TRIPLE_ID,TRIPLE_HASH,SUBJECT_IRI,SUBJECT_HASH,PREDICATE_IRI,PREDICATE_HASH,"
    "OBJECT_TERM,OBJECT_IRI_HASH,KIND,IS_INFERRED,IS_DELETED,GRAPH_VERSION"
)


def triple_hash(subject, predicate, obj):
    identity = [
        subject,
        predicate,
        obj["type"],
        obj["value"],
        obj.get("datatype"),
        obj.get("language"),
    ]
    return hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()
    ).digest()


def term_hash(text):
    """주어·술어·목적어 값의 정확 일치 해시. 목록 필터도 같은 규칙으로 해시한다."""
    return hashlib.sha256(text.encode()).digest()


# 이름 일부 검색 키를 채우는 술어(AGENT-403). service의 NAME_PREDICATES와 같다.
NAME_KEY_PREDICATES = frozenset(
    {
        "http://www.w3.org/2000/01/rdf-schema#label",
        "http://www.w3.org/2004/02/skos/core#altLabel",
        "https://ontology.local/vocab#name",
        "https://ontology.local/vocab#apiName",
    }
)


def name_key(predicate, obj):
    """이름 술어의 글자 값만 검색 키로 만든다(NFC·casefold·공백 정리, 앞 200자·800바이트 이하)."""
    if predicate not in NAME_KEY_PREDICATES or obj.get("type") != "literal":
        return None
    import unicodedata

    text = " ".join(unicodedata.normalize("NFC", str(obj["value"])).casefold().split())[:200]
    return text.encode("utf-8")[:800].decode("utf-8", "ignore") or None


def row_for(triple, version, *, inferred=True):
    subject = triple.get("subject_iri", triple.get("subject"))
    predicate = triple.get("predicate_iri", triple.get("predicate"))
    if isinstance(subject, dict):
        subject = subject["value"]
    if isinstance(predicate, dict):
        predicate = predicate["value"]
    obj = triple.get("object_term", triple.get("object"))
    return {
        "triple_id": triple.get("triple_id", str(uuid4())),
        "triple_hash": triple_hash(subject, predicate, obj),
        "subject_iri": subject,
        "subject_hash": term_hash(subject),
        "predicate_iri": predicate,
        "predicate_hash": term_hash(predicate),
        "object_term": obj,
        # 컬럼 이름은 유지하되 뜻은 "목적어 값 해시"다: IRI와 글자 값 모두 value만 해시한다
        # (언어·자료형 제외, AGENT-400 U21).
        "object_iri_hash": term_hash(obj["value"]),
        "kind": triple["kind"],
        "is_inferred": "Y" if inferred else "N",
        "is_deleted": "N",
        "graph_version": version,
    }


ROW_COLUMNS = ",".join("t." + name for name in COLUMNS.split(","))
# 삭제된 직접 행 목록은 IX_PORDFTRIPLE_DELETED(sql/lite/L10)와 똑같은 식을 써야 인덱스를 탄다.
DELETED_VERSION = "CASE WHEN t.IS_DELETED='Y' AND t.IS_INFERRED='N' THEN t.GRAPH_VERSION END"
DELETED_ID = "CASE WHEN t.IS_DELETED='Y' AND t.IS_INFERRED='N' THEN t.TRIPLE_ID END"


def listing_where(filters):
    """목록·건수 공통 조건. filters: view·origin·kind·subject·predicate·object·objectType·
    objectLanguage·objectDatatype·sourceId(값이 None이면 걸지 않는다).

    주어·술어·목적어는 저장 때와 같은 해시로 정확 일치한다. 인덱스는 옵티마이저가 고른다
    (주어 → SUBJ, 목적어 → OBJ, 술어만 → PRED, 그 밖 → LIST). 목적어 종류·언어·자료형은
    목적어 해시로 좁힌 행에서 OBJECT_TERM JSON으로 더 거른다.
    """
    if filters.get("view") == "deleted":
        clauses, params = [f"{DELETED_VERSION} IS NOT NULL"], {}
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
            clauses.append(f"JSON_VALUE(t.OBJECT_TERM,'$.{path}')=:{key.lower()}")
            params[key.lower()] = filters[key]
    if filters.get("sourceId") is not None:
        clauses.append(
            "t.TRIPLE_ID IN (SELECT l.TRIPLE_ID FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l "
            "WHERE l.SOURCE_ID=:source_id AND l.IS_DELETED='N')"
        )
        params["source_id"] = filters["sourceId"]
    return " AND ".join(clauses), params


def listing_order(filters):
    # TRIPLE_ID(VARCHAR2) 순서가 인덱스 순서와 같으려면 세션 NLS_SORT가 BINARY(기본값)여야 한다.
    # 풀 세션은 NLS를 바꾸지 않는다. 언어 정렬 환경이면 결과는 같고 정렬 단계만 생긴다.
    if filters.get("view") == "deleted":
        # 오름차순 함수 기반 인덱스를 거꾸로 훑도록 두 열 모두 DESC(L10 주석 참고)
        return f"{DELETED_VERSION} DESC,{DELETED_ID} DESC"
    return "t.TRIPLE_ID"


@translate_errors
class OracleOntologyRdfTripleRepository:
    def __init__(self, pool=None, connection=None, deadline=None):
        self.pool, self.connection, self.deadline = pool, connection, deadline
        self.control = None
        self.check = None

    def _check(self, deadline=None):
        from app.service.ontology_rdf_graph import check_resource

        check_resource(deadline=deadline if deadline is not None else self.deadline)
        if self.control is not None:
            self.control.check()
        if self.check is not None:
            self.check()

    def _json(self, value):
        chunks = []
        self._check()
        for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(value):
            self._check()
            chunks.append(chunk)
        result = "".join(chunks)
        self._check()
        return result

    def _execute(self, cursor, connection, sql, params=None, *, many=False):
        self._check()
        if self.deadline is not None:
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 시간 제한입니다")
            connection.call_timeout = max(1, int(remaining * 1000))
        if self.control is not None:
            connection.call_timeout = self.control.remaining_ms()
        try:
            if many:
                cursor.executemany(sql, params)
            else:
                cursor.execute(sql, params)
        except oracledb.Error as error:
            mark_timed_out(connection, error)
            raise
        self._check()

    @contextmanager
    def _connection(self, deadline=None):
        if self.connection is not None:
            yield self.connection
            return
        pool = self.pool or get_connection_pool()
        with pool.acquire() as connection:
            previous = getattr(connection, "call_timeout", 0)
            try:
                if deadline is not None:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise DefinitionError(
                            503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 시간 제한입니다"
                        )
                    connection.call_timeout = max(1, int(remaining * 1000))
                yield connection
            finally:
                if unusable(connection):
                    # 시간 초과한 연결은 rollback·반환 없이 버린다(mark_timed_out).
                    discard(pool, connection)
                elif connection.is_healthy():
                    connection.call_timeout = previous

    def _read(self, sql, params=None, *, many=True, deadline=None, timeout_reason=None):
        try:
            with self._connection(deadline) as connection, connection.cursor() as cursor:
                cursor.arraysize = FETCH_ARRAY_SIZE
                cursor.prefetchrows = FETCH_ARRAY_SIZE
                if params and "payload" in params:
                    cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
                self._check(deadline)
                self._execute(cursor, connection, sql, params)
                rows = []
                while True:
                    self._check(deadline)
                    effective_deadline = deadline if deadline is not None else self.deadline
                    if effective_deadline is not None:
                        connection.call_timeout = max(
                            1, int((effective_deadline - monotonic()) * 1000)
                        )
                    if self.control is not None:
                        connection.call_timeout = self.control.remaining_ms()
                    try:
                        row = one_mapping(cursor)
                    except oracledb.Error as error:
                        mark_timed_out(connection, error)
                        raise
                    self._check(deadline)
                    if row is None:
                        return rows if many else None
                    if "object_term" in row:
                        try:
                            row["object_term"] = json.loads(row["object_term"])
                        except (ValueError, TypeError):
                            raise DefinitionError(
                                503, "RDF_GRAPH_UNAVAILABLE", "저장 트리플 형식이 잘못되었습니다"
                            ) from None
                        self._check(deadline)
                    if not many:
                        return row
                    rows.append(row)
        except oracledb.Error as error:
            if timeout_reason and any(code in str(error) for code in TIMEOUT_CODES):
                raise DefinitionError(
                    503, timeout_reason, "시간 안에 조회하지 못했습니다. 다시 시도하세요"
                ) from None
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프를 확인할 수 없습니다"
            ) from None

    def version(self, *, deadline=None):
        row = self._read(
            "SELECT COALESCE(MAX(GRAPH_VERSION),0) GRAPH_VERSION FROM PJT_ONTOLOGY_RDF_TRIPLE",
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
        rows = self._read(
            f"SELECT {COLUMNS} FROM PJT_ONTOLOGY_RDF_TRIPLE"
            + (" WHERE " + " AND ".join(filters) if filters else "")
            + " ORDER BY TRIPLE_ID"
        )
        return rows

    def rows_for_hashes(self, hashes):
        hashes = list(dict.fromkeys(hashes))
        if not hashes:
            return []
        return self._read(
            f"SELECT {COLUMNS} FROM PJT_ONTOLOGY_RDF_TRIPLE "
            "WHERE TRIPLE_HASH IN (SELECT HEXTORAW(h) FROM "
            "JSON_TABLE(:payload, '$[*]' ERROR ON ERROR "
            "COLUMNS (h VARCHAR2(64) PATH '$' ERROR ON ERROR))) ORDER BY TRIPLE_ID",
            {"payload": self._json([bytes(value).hex() for value in hashes])},
        )

    def rows_for_ids(self, triple_ids):
        if not triple_ids:
            return []
        return self._read(
            f"SELECT {COLUMNS} FROM PJT_ONTOLOGY_RDF_TRIPLE WHERE TRIPLE_ID IN (SELECT t FROM "
            "JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS "
            "(t VARCHAR2(36) PATH '$' ERROR ON ERROR))) ORDER BY TRIPLE_ID",
            {"payload": self._json(list(triple_ids))},
        )

    def has_source_history(self, source_id):
        return (
            self._read(
                "SELECT 1 AS FOUND FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC "
                "WHERE SOURCE_ID=:source_id AND ROWNUM<=1",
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
        with self._connection(deadline) as connection:
            failed = False
            try:
                scoped = type(self)(connection=connection, deadline=deadline)
                scoped.control = self.control
                scoped.check = self.check
                try:
                    with connection.cursor() as cursor:
                        scoped._execute(cursor, connection, "SET TRANSACTION READ ONLY")
                except oracledb.Error:
                    raise DefinitionError(
                        503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프를 확인할 수 없습니다"
                    ) from None
                yield scoped
            except BaseException:
                failed = True
                raise
            finally:
                # 시간 초과한 연결은 rollback하지 않는다(_connection이 버린다).
                if not unusable(connection) and connection.is_healthy():
                    try:
                        connection.rollback()
                    except oracledb.Error:
                        # 되돌리기 실패한 연결도 버린다. 원래 오류가 있으면 그것을 그대로 올린다.
                        connection.rdf_unusable = True
                        if not failed:
                            raise DefinitionError(
                                503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프를 확인할 수 없습니다"
                            ) from None

    def get(self, *, deadline=None, check=None):
        with self.read_snapshot(deadline=deadline) as scoped:
            previous_check = scoped.check
            scoped.check = check or previous_check
            try:
                return scoped._get_snapshot()
            finally:
                scoped.check = previous_check

    def _get_snapshot(self):
        version = self.version()
        rows, sources = self.all_rows(), self.source_links()
        return {
            "version": version,
            "rows": rows,
            "sources": sources,
            "stats": self.graph_stats(version),
        }

    def graph_stats(self, version):
        """그 그래프 버전을 만든 승인의 추론 통계(엔진·프로필). 버전 0은 빈 사전."""
        if not version:
            return {}
        # 그래프 버전을 올리는 모든 경로(RDF 제안·정의서 승인·메타데이터 자동 반영)는 반영한
        # 변경 목록 행의 result에 같은 모양의 추론 통계를 남긴다.
        applied = self._read(
            "SELECT PAYLOAD FROM PJT_ONTOLOGY_CHANGE WHERE STATUS='applied' "
            "AND JSON_VALUE(PAYLOAD,'$.operation') IN "
            "('rdf_propose','rdf_definition_apply','rdf_metadata_sync') "
            "AND JSON_VALUE(PAYLOAD,'$.result.graphVersion')=:graph_version "
            "AND ROWNUM<=2",
            {"graph_version": str(version)},
        )
        try:
            matches = []
            for row in applied:
                self._check()
                matches.append(json.loads(row["payload"]).get("result", {}))
                self._check()
            matches = [value for value in matches if value.get("graphVersion") == str(version)]
            if len(matches) != 1:
                raise ValueError()
            return matches[0]
        except (TypeError, KeyError, ValueError):
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "그래프 승인 통계를 확인할 수 없습니다"
            ) from None

    # --- 탐색(AGENT-402): 방문한 노드만 인덱스로 읽는다 ---------------------------

    def edges(self, direction, nodes, predicates, limit):
        """노드마다·술어마다 TRIPLE_ID 순 앞 limit행(삭제 안 된 행).

        direction: outgoing이면 주어(SUBJ 인덱스), incoming이면 목적어 값(OBJ 인덱스)으로 찾는다.
        목적어 값 해시는 글자 값에도 채워지므로 호출자가 목적어 종류·값을 다시 확인한다.
        predicates가 None이면 술어로 거르지 않는다.
        """
        if not nodes:
            return []
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        payload = {"nodes": [term_hash(node).hex() for node in nodes]}
        where = ""
        if predicates is not None:
            payload["predicates"] = [term_hash(value).hex() for value in predicates]
            where = (
                " AND t.PREDICATE_HASH IN (SELECT HEXTORAW(p.h) FROM JSON_TABLE(:payload, "
                "'$.predicates[*]' ERROR ON ERROR COLUMNS (h VARCHAR2(64) PATH '$' "
                "ERROR ON ERROR)) p)"
            )
        return self._read(
            f"SELECT {ROW_COLUMNS} FROM (SELECT t.ROWID rid,"
            f"ROW_NUMBER() OVER (PARTITION BY t.{column},t.PREDICATE_HASH ORDER BY t.TRIPLE_ID) rn "
            f"FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE t.{column} IN (SELECT /*+ CARDINALITY(j 50) */ "
            "HEXTORAW(j.h) FROM "
            "JSON_TABLE(:payload, '$.nodes[*]' ERROR ON ERROR COLUMNS (h VARCHAR2(64) PATH '$' "
            f"ERROR ON ERROR)) j) AND t.IS_DELETED='N'{where}) p "
            f"JOIN PJT_ONTOLOGY_RDF_TRIPLE t ON t.ROWID=p.rid WHERE p.rn<=:limit_rows "
            f"ORDER BY t.{column},t.PREDICATE_HASH,p.rn",
            {"payload": self._json(payload), "limit_rows": limit},
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )

    def edge_page(self, direction, node, predicate, offset, limit):
        """한 노드·술어·방향의 관계를 TRIPLE_ID 순으로 offset부터 limit행.

        들어오는 방향은 IRI 목적어 행만 센다(같은 값의 글자 값 행은 관계가 아니다). 한 묶음의
        쪽만 읽으므로 목적어 종류를 행에서 확인하는 비용은 offset+limit행으로 제한된다.
        """
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        iri_only = (
            "" if direction == "outgoing" else " AND JSON_VALUE(t.OBJECT_TERM,'$.type')='iri'"
        )
        return self._read(
            f"SELECT {ROW_COLUMNS} FROM (SELECT x.rid,ROWNUM rn FROM ("
            f"SELECT t.ROWID rid FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE t.{column}=:node_hash "
            f"AND t.PREDICATE_HASH=:predicate_hash AND t.IS_DELETED='N'{iri_only} "
            "ORDER BY t.TRIPLE_ID) x "
            "WHERE ROWNUM<=:last_row) p JOIN PJT_ONTOLOGY_RDF_TRIPLE t ON t.ROWID=p.rid "
            "WHERE p.rn>:skip_rows ORDER BY p.rn",
            {
                "node_hash": term_hash(node),
                "predicate_hash": term_hash(predicate),
                "last_row": offset + limit,
                "skip_rows": offset,
            },
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )

    def edge_count(self, direction, node, predicate, cap):
        """edge_page와 같은 조건의 행 수. cap행에서 세기를 멈춘다(큰 관계의 전체를 세지 않는다)."""
        column = "SUBJECT_HASH" if direction == "outgoing" else "OBJECT_IRI_HASH"
        iri_only = (
            "" if direction == "outgoing" else " AND JSON_VALUE(t.OBJECT_TERM,'$.type')='iri'"
        )
        row = self._read(
            "SELECT COUNT(*) EDGE_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE t "
            f"WHERE t.{column}=:node_hash AND t.PREDICATE_HASH=:predicate_hash "
            f"AND t.IS_DELETED='N'{iri_only} AND ROWNUM<=:cap_rows",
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
        """주어가 iris인 자동 행(metadata, 직접, 삭제 안 됨)과 그 현재 출처의 종류·식별자.

        출처 연결이 없는 행도 한 줄(SOURCE_ID NULL)로 돌려준다.
        """
        if not iris:
            return []
        return self._read(
            "SELECT /*+ CARDINALITY(j 50) */ t.SUBJECT_IRI,t.TRIPLE_ID,s.SOURCE_ID,s.SOURCE_TYPE,"
            "s.SOURCE_REF "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE t LEFT JOIN (PJT_ONTOLOGY_RDF_TRIPLE_SRC l "
            "JOIN PJT_ONTOLOGY_RDF_SOURCE s ON s.SOURCE_ID=l.SOURCE_ID) "
            "ON l.TRIPLE_ID=t.TRIPLE_ID AND l.IS_DELETED='N' "
            "WHERE t.SUBJECT_HASH IN (SELECT HEXTORAW(j.h) FROM JSON_TABLE(:payload, '$[*]' "
            "ERROR ON ERROR COLUMNS (h VARCHAR2(64) PATH '$' ERROR ON ERROR)) j) "
            "AND t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N' "
            "ORDER BY t.TRIPLE_ID",
            {"payload": self._json([term_hash(iri).hex() for iri in iris])},
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )

    def metadata_object_iris(self, iris):
        """iris 가운데 자동 행(metadata, 직접, 삭제 안 됨)의 IRI 목적어로 쓰인 것."""
        if not iris:
            return set()
        by_hash = {term_hash(iri).hex().upper(): iri for iri in iris}
        rows = self._read(
            "SELECT j.h FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS "
            "(h VARCHAR2(64) PATH '$' ERROR ON ERROR)) j WHERE EXISTS (SELECT 1 FROM "
            "PJT_ONTOLOGY_RDF_TRIPLE t WHERE t.OBJECT_IRI_HASH=HEXTORAW(j.h) "
            "AND t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N' "
            "AND JSON_VALUE(t.OBJECT_TERM,'$.type')='iri')",
            {"payload": self._json(sorted(by_hash))},
            timeout_reason="RDF_TRAVERSAL_TIMEOUT",
        )
        return {by_hash[row["h"].upper()] for row in rows}

    @contextmanager
    def lock(self, *, deadline=None):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        try:
            with self.connection.cursor() as cursor:
                self._execute(
                    cursor,
                    self.connection,
                    "LOCK TABLE PJT_ONTOLOGY_RDF_TRIPLE IN EXCLUSIVE MODE WAIT 5",
                )
        except oracledb.Error as error:
            code = getattr(error.args[0], "code", None) if error.args else None
            if code in {54, 30006, 4021}:
                raise DefinitionError(
                    409, "RDF_GRAPH_BUSY", "그래프 승인 잠금 대기 제한입니다"
                ) from None
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프 잠금을 확인할 수 없습니다"
            ) from None
        yield self

    def save_triple(self, value, create=False, *, inferred_only=False):
        self.save_triples([value], create=create, inferred_only=inferred_only)

    def save_triples(self, values, create=False, *, inferred_only=False):
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        # 읽기 COLUMNS에는 없는 쓰기 전용 컬럼(L11, AGENT-403)을 더한다.
        names = [c.strip().lower() for c in COLUMNS.split(",")] + ["object_name_key"]
        raw_names = {"triple_hash", "subject_hash", "predicate_hash", "object_iri_hash"}
        types = {
            "triple_id": "VARCHAR2(36)",
            "triple_hash": "VARCHAR2(64)",
            "subject_iri": "CLOB",
            "subject_hash": "VARCHAR2(64)",
            "predicate_iri": "CLOB",
            "predicate_hash": "VARCHAR2(64)",
            "object_term": "CLOB",
            "object_iri_hash": "VARCHAR2(64)",
            "kind": "VARCHAR2(10)",
            "is_inferred": "VARCHAR2(1)",
            "is_deleted": "VARCHAR2(1)",
            "graph_version": "NUMBER(19,0)",
            "object_name_key": "VARCHAR2(800)",
        }
        columns = ",".join(f"{n} {types[n]} PATH '$.{n}' ERROR ON ERROR" for n in names)
        projection = ",".join(f"HEXTORAW(j.{n}) {n}" if n in raw_names else f"j.{n}" for n in names)
        source = (
            f"SELECT {projection} FROM JSON_TABLE(:payload, '$[*]' "
            f"ERROR ON ERROR COLUMNS ({columns})) j"
        )
        if create:
            sql = f"INSERT INTO PJT_ONTOLOGY_RDF_TRIPLE ({','.join(names).upper()}) {source}"
        else:
            sql = (
                f"MERGE INTO PJT_ONTOLOGY_RDF_TRIPLE d USING ({source}) s "
                "ON (d.TRIPLE_ID=s.TRIPLE_ID) WHEN MATCHED THEN UPDATE SET "
                + ",".join(f"d.{n}=s.{n}" for n in names if n != "triple_id")
            )
            if inferred_only:
                sql += " WHERE d.IS_INFERRED='Y'"
        with self.connection.cursor() as cursor:
            # CLOB array binds create/write a temporary LOB per cell in Thin.
            # One JSON CLOB per set preserves long text without that per-cell cost.
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            batch = []
            for value in values:
                params = {n: value[n] for n in names if n != "object_name_key"}
                for n in raw_names:
                    if params[n] is not None:
                        params[n] = bytes(params[n]).hex()
                self._check()
                # DB에서 읽어 다시 쓰는 옛 글자 값 행(해시 NULL)도 쓰는 시점에 채운다.
                params["object_iri_hash"] = term_hash(value["object_term"]["value"]).hex()
                params["object_name_key"] = name_key(value["predicate_iri"], value["object_term"])
                params["object_term"] = self._json(value["object_term"])
                batch.append(params)
            if batch:
                payload = self._json(batch)
                self._execute(cursor, self.connection, sql, [{"payload": payload}], many=True)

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
        with self.connection.cursor() as cursor:
            sql = (
                "MERGE INTO PJT_ONTOLOGY_RDF_TRIPLE_SRC d USING "
                "(SELECT TRIPLE_ID,SOURCE_ID,IS_DELETED FROM JSON_TABLE(:payload, '$[*]' "
                "ERROR ON ERROR COLUMNS (TRIPLE_ID VARCHAR2(36) PATH '$.triple_id' ERROR ON ERROR,"
                "SOURCE_ID VARCHAR2(512) PATH '$.source_id' ERROR ON ERROR,"
                "IS_DELETED VARCHAR2(1) PATH '$.is_deleted' ERROR ON ERROR)) ) s "
                "ON (d.TRIPLE_ID=s.TRIPLE_ID AND d.SOURCE_ID=s.SOURCE_ID) "
                "WHEN MATCHED THEN UPDATE SET d.IS_DELETED=s.IS_DELETED "
                "WHEN NOT MATCHED THEN INSERT (TRIPLE_ID,SOURCE_ID,IS_DELETED) "
                "VALUES (s.TRIPLE_ID,s.SOURCE_ID,s.IS_DELETED)"
            )
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            self._execute(
                cursor, self.connection, sql, [{"payload": self._json(values)}], many=True
            )

    # --- 승인(AGENT-402): 그래프 전체를 Python에 올리지 않는다 --------------------------

    def links_for(self, triple_ids):
        """행들의 출처 연결 전부(지운 연결 포함)와 출처 종류·식별자."""
        if not triple_ids:
            return []
        return self._read(
            "SELECT l.TRIPLE_ID,l.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF,l.IS_DELETED "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID WHERE l.TRIPLE_ID IN (SELECT t FROM JSON_TABLE(:payload, "
            "'$[*]' ERROR ON ERROR COLUMNS (t VARCHAR2(36) PATH '$' ERROR ON ERROR))) "
            "ORDER BY l.TRIPLE_ID,l.SOURCE_ID",
            {"payload": self._json(sorted(triple_ids))},
        )

    def metadata_term_iris(self, iris, exclude_ids=()):
        """iris 가운데 자동 행(metadata, 직접, 삭제 안 됨)의 주어나 IRI 목적어로 쓰인 것.

        exclude_ids의 행은 세지 않는다(승인이 메모리에서 바꾸는 중인 행은 호출자가 따로 본다).
        """
        if not iris:
            return set()
        by_hash = {term_hash(iri).hex().upper(): iri for iri in iris}
        payload = {"terms": sorted(by_hash), "exclude": sorted(exclude_ids)}
        exclude = (
            "AND t.TRIPLE_ID NOT IN (SELECT x.t FROM JSON_TABLE(:payload, '$.exclude[*]' "
            "ERROR ON ERROR COLUMNS (t VARCHAR2(36) PATH '$' ERROR ON ERROR)) x)"
        )
        live = "t.KIND='metadata' AND t.IS_INFERRED='N' AND t.IS_DELETED='N'"
        rows = self._read(
            "SELECT j.h FROM JSON_TABLE(:payload, '$.terms[*]' ERROR ON ERROR COLUMNS "
            "(h VARCHAR2(64) PATH '$' ERROR ON ERROR)) j WHERE EXISTS (SELECT 1 FROM "
            f"PJT_ONTOLOGY_RDF_TRIPLE t WHERE t.SUBJECT_HASH=HEXTORAW(j.h) AND {live} {exclude}) "
            "OR EXISTS (SELECT 1 FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE "
            f"t.OBJECT_IRI_HASH=HEXTORAW(j.h) AND {live} "
            f"AND JSON_VALUE(t.OBJECT_TERM,'$.type')='iri' {exclude})",
            {"payload": self._json(payload)},
        )
        return {by_hash[row["h"].upper()] for row in rows}

    def iter_direct(self, kinds=None):
        """현재 직접 행(삭제 안 됨)을 묶음으로 읽어 하나씩 돌려준다.

        승인 트랜잭션 연결이 있으면 그 연결(commit 전 반영 포함), 없으면(미리보기) 풀 연결.
        kinds가 있으면 그 분류만. 순서는 정하지 않는다.
        """
        sql = (
            "SELECT TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,KIND "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE WHERE IS_INFERRED='N' AND IS_DELETED='N'"
        )
        params = {}
        if kinds is not None:
            names = sorted(kinds)
            sql += " AND KIND IN (" + ",".join(f":k{i}" for i in range(len(names))) + ")"
            params = {f"k{i}": name for i, name in enumerate(names)}
        with self._connection(self.deadline) as connection, connection.cursor() as cursor:
            cursor.arraysize = FETCH_ARRAY_SIZE
            cursor.prefetchrows = FETCH_ARRAY_SIZE
            self._execute(cursor, connection, sql, params)
            while True:
                self._check()
                if self.deadline is not None:
                    connection.call_timeout = max(1, int((self.deadline - monotonic()) * 1000))
                if self.control is not None:
                    connection.call_timeout = self.control.remaining_ms()
                try:
                    row = one_mapping(cursor)
                except oracledb.Error as error:
                    mark_timed_out(connection, error)
                    raise
                if row is None:
                    return
                try:
                    row["object_term"] = json.loads(row["object_term"])
                except (ValueError, TypeError):
                    raise DefinitionError(
                        503, "RDF_GRAPH_UNAVAILABLE", "저장 트리플 형식이 잘못되었습니다"
                    ) from None
                yield row

    def count_direct(self):
        row = self._read(
            "SELECT COUNT(*) TRIPLE_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE "
            "WHERE IS_DELETED='N' AND IS_INFERRED='N'",
            many=False,
        )
        return row["triple_count"]

    def stage_inferred(self, values):
        """도출된 추론 행(row_for 형식)을 세션 임시 표에 넣는다. 같은 해시는 처음 것만 남는다."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        batch = []
        for value in values:
            self._check()
            batch.append(
                {
                    "triple_hash": bytes(value["triple_hash"]).hex(),
                    "triple_id": value["triple_id"],
                    "subject_iri": value["subject_iri"],
                    "subject_hash": bytes(value["subject_hash"]).hex(),
                    "predicate_iri": value["predicate_iri"],
                    "predicate_hash": bytes(value["predicate_hash"]).hex(),
                    "object_term": self._json(value["object_term"]),
                    "object_iri_hash": bytes(value["object_iri_hash"]).hex(),
                    "kind": value["kind"],
                    # save_triples와 같은 이름 검색 키(AGENT-403). 추론 행에도 채운다.
                    "object_name_key": name_key(value["predicate_iri"], value["object_term"]),
                }
            )
        if not batch:
            return
        sql = (
            "INSERT /*+ IGNORE_ROW_ON_DUPKEY_INDEX(PJT_ONTOLOGY_RDF_INFER_STAGE,"
            "PK_PORDFINFERSTAGE) */ INTO PJT_ONTOLOGY_RDF_INFER_STAGE (TRIPLE_HASH,TRIPLE_ID,"
            "SUBJECT_IRI,SUBJECT_HASH,PREDICATE_IRI,PREDICATE_HASH,OBJECT_TERM,OBJECT_IRI_HASH,"
            "KIND,OBJECT_NAME_KEY) "
            "SELECT HEXTORAW(j.triple_hash),j.triple_id,j.subject_iri,HEXTORAW(j.subject_hash),"
            "j.predicate_iri,HEXTORAW(j.predicate_hash),j.object_term,HEXTORAW(j.object_iri_hash),"
            "j.kind,j.object_name_key FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS ("
            "triple_hash VARCHAR2(64) PATH '$.triple_hash' ERROR ON ERROR,"
            "triple_id VARCHAR2(36) PATH '$.triple_id' ERROR ON ERROR,"
            "subject_iri CLOB PATH '$.subject_iri' ERROR ON ERROR,"
            "subject_hash VARCHAR2(64) PATH '$.subject_hash' ERROR ON ERROR,"
            "predicate_iri CLOB PATH '$.predicate_iri' ERROR ON ERROR,"
            "predicate_hash VARCHAR2(64) PATH '$.predicate_hash' ERROR ON ERROR,"
            "object_term CLOB PATH '$.object_term' ERROR ON ERROR,"
            "object_iri_hash VARCHAR2(64) PATH '$.object_iri_hash' ERROR ON ERROR,"
            "kind VARCHAR2(10) PATH '$.kind' ERROR ON ERROR,"
            "object_name_key VARCHAR2(800) PATH '$.object_name_key' NULL ON ERROR)) j"
        )
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            self._execute(cursor, self.connection, sql, [{"payload": self._json(batch)}], many=True)

    def clear_staged(self):
        """세션 임시 표를 비운다(한 트랜잭션에서 반영을 다시 해도 이전 도출이 섞이지 않게)."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        with self.connection.cursor() as cursor:
            self._execute(cursor, self.connection, "DELETE FROM PJT_ONTOLOGY_RDF_INFER_STAGE")

    def count_staged_inferred(self):
        """임시 표의 도출 가운데 현재 직접 행과 같지 않은 것(저장될 추론 행 수)."""
        row = self._read(
            "SELECT COUNT(*) TRIPLE_COUNT FROM PJT_ONTOLOGY_RDF_INFER_STAGE s WHERE NOT EXISTS "
            "(SELECT 1 FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE t.TRIPLE_HASH=s.TRIPLE_HASH "
            "AND t.IS_INFERRED='N' AND t.IS_DELETED='N')",
            many=False,
        )
        return row["triple_count"]

    def apply_inferred(self, version):
        """임시 표의 도출 결과로 저장된 추론 행을 맞춘다. 바뀐 행만 쓴다. 반환: 저장된 추론 행 수.

        - 더는 도출되지 않는 현재 추론 행: 지움 표시.
        - 도출됐고 같은 내용의 행이 있음: 지운 행(지운 직접 행 포함)은 추론 행으로 되살리고, 분류가
          바뀐 추론 행은 분류를 고친다. 현재 직접 행은 건드리지 않는다.
        - 같은 내용의 행이 없음: 새 추론 행.
        """
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        with self.connection.cursor() as cursor:
            self._execute(
                cursor,
                self.connection,
                "UPDATE PJT_ONTOLOGY_RDF_TRIPLE t SET t.IS_DELETED='Y',t.GRAPH_VERSION=:version "
                "WHERE t.IS_INFERRED='Y' AND t.IS_DELETED='N' AND NOT EXISTS (SELECT 1 FROM "
                "PJT_ONTOLOGY_RDF_INFER_STAGE s WHERE s.TRIPLE_HASH=t.TRIPLE_HASH)",
                {"version": version},
            )
            self._execute(
                cursor,
                self.connection,
                "MERGE INTO PJT_ONTOLOGY_RDF_TRIPLE t USING PJT_ONTOLOGY_RDF_INFER_STAGE s "
                "ON (t.TRIPLE_HASH=s.TRIPLE_HASH) WHEN MATCHED THEN UPDATE SET t.IS_INFERRED='Y',"
                "t.IS_DELETED='N',t.KIND=s.KIND,t.OBJECT_IRI_HASH=s.OBJECT_IRI_HASH,"
                "t.OBJECT_NAME_KEY=s.OBJECT_NAME_KEY,"
                "t.GRAPH_VERSION=:version WHERE t.IS_DELETED='Y' OR (t.IS_INFERRED='Y' AND "
                "(t.KIND<>s.KIND OR t.OBJECT_IRI_HASH IS NULL)) "
                "WHEN NOT MATCHED THEN INSERT (TRIPLE_ID,TRIPLE_HASH,SUBJECT_IRI,SUBJECT_HASH,"
                "PREDICATE_IRI,PREDICATE_HASH,OBJECT_TERM,OBJECT_IRI_HASH,KIND,OBJECT_NAME_KEY,"
                "IS_INFERRED,IS_DELETED,GRAPH_VERSION) VALUES (s.TRIPLE_ID,s.TRIPLE_HASH,"
                "s.SUBJECT_IRI,s.SUBJECT_HASH,s.PREDICATE_IRI,s.PREDICATE_HASH,s.OBJECT_TERM,"
                "s.OBJECT_IRI_HASH,s.KIND,s.OBJECT_NAME_KEY,'Y','N',:version)",
                {"version": version},
            )
        row = self._read(
            "SELECT COUNT(*) TRIPLE_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE "
            "WHERE IS_INFERRED='Y' AND IS_DELETED='N'",
            many=False,
        )
        return row["triple_count"]

    def rows_without_history(self):
        """이력이 없는 현재 직접 행(채우기 스크립트의 baseline 대상)."""
        return self._read(
            f"SELECT {COLUMNS} FROM PJT_ONTOLOGY_RDF_TRIPLE t "
            "WHERE t.IS_INFERRED='N' AND t.IS_DELETED='N' AND NOT EXISTS "
            "(SELECT 1 FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST h WHERE h.TRIPLE_ID=t.TRIPLE_ID) "
            "ORDER BY t.TRIPLE_ID"
        )

    def append_history(self, values):
        """행 이력 여러 건을 JSON CLOB 하나로 넣는다. values: snake_case dict(snapshot은 dict)."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not values:
            return
        batch = []
        for value in values:
            self._check()
            batch.append({**value, "snapshot": self._json(value["snapshot"])})
        sql = (
            "INSERT INTO PJT_ONTOLOGY_RDF_TRIPLE_HIST (HIST_ID,TRIPLE_ID,GRAPH_VERSION,ACTION,"
            "SNAPSHOT,DEFINITION_ID,CHANGE_ID,CREATE_USER_ID) "
            "SELECT j.HIST_ID,j.TRIPLE_ID,j.GRAPH_VERSION,j.ACTION,j.SNAPSHOT,j.DEFINITION_ID,"
            "j.CHANGE_ID,j.CREATE_USER_ID FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS ("
            "HIST_ID VARCHAR2(36) PATH '$.hist_id' ERROR ON ERROR,"
            "TRIPLE_ID VARCHAR2(36) PATH '$.triple_id' ERROR ON ERROR,"
            "GRAPH_VERSION NUMBER(19,0) PATH '$.graph_version' ERROR ON ERROR,"
            "ACTION VARCHAR2(40) PATH '$.action' ERROR ON ERROR,"
            "SNAPSHOT CLOB PATH '$.snapshot' ERROR ON ERROR,"
            "DEFINITION_ID VARCHAR2(36) PATH '$.definition_id' NULL ON ERROR,"
            "CHANGE_ID VARCHAR2(36) PATH '$.change_id' NULL ON ERROR,"
            "CREATE_USER_ID VARCHAR2(500) PATH '$.create_user_id' ERROR ON ERROR)) j"
        )
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            self._execute(cursor, self.connection, sql, [{"payload": self._json(batch)}], many=True)

    def list_rows(self, filters, limit, offset=0):
        """조건에 맞는 한 쪽(offset+limit). 인덱스에서 ROWID만 세어 고르고 그 쪽 행만 읽는다."""
        where, params = listing_where(filters)
        return self._read(
            f"SELECT {ROW_COLUMNS} FROM (SELECT x.rid,ROWNUM rn FROM ("
            f"SELECT t.ROWID rid FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE {where} "
            f"ORDER BY {listing_order(filters)}) x WHERE ROWNUM<=:last_row) p "
            "JOIN PJT_ONTOLOGY_RDF_TRIPLE t ON t.ROWID=p.rid WHERE p.rn>:skip_rows ORDER BY p.rn",
            {**params, "last_row": offset + limit, "skip_rows": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )

    def count_rows(self, filters):
        """목록과 같은 조건의 평범한 COUNT. 상한·근사 없이 연결 call_timeout에 맡긴다."""
        where, params = listing_where(filters)
        row = self._read(
            f"SELECT COUNT(*) TRIPLE_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE t WHERE {where}",
            params,
            many=False,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return row["triple_count"]

    def active_links(self, triple_ids):
        """보이는 행들의 현재 출처 연결(제목·종류·식별자 포함)."""
        if not triple_ids:
            return []
        return self._read(
            "SELECT l.TRIPLE_ID,l.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            "ON s.SOURCE_ID=l.SOURCE_ID WHERE l.IS_DELETED='N' AND l.TRIPLE_ID IN ("
            "SELECT t FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS "
            "(t VARCHAR2(36) PATH '$' ERROR ON ERROR))) ORDER BY l.TRIPLE_ID,l.SOURCE_ID",
            {"payload": self._json(list(triple_ids))},
        )

    def sources_for(self, source_ids):
        if not source_ids:
            return []
        return self._read(
            "SELECT SOURCE_ID,TITLE,SOURCE_TYPE,SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE SOURCE_ID IN (SELECT s FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR "
            "COLUMNS (s VARCHAR2(512) PATH '$' ERROR ON ERROR)))",
            {"payload": self._json(sorted(source_ids))},
        )

    def last_active_sources(self, triple_ids):
        """행마다 삭제 전 마지막 이력 스냅샷의 출처(삭제된 행 목록의 출처 종류 표시용)."""
        if not triple_ids:
            return {}
        rows = self._read(
            "SELECT TRIPLE_ID,SNAPSHOT FROM (SELECT h.TRIPLE_ID,h.SNAPSHOT,ROW_NUMBER() OVER ("
            "PARTITION BY h.TRIPLE_ID ORDER BY h.GRAPH_VERSION DESC,h.CREATE_DATETIME DESC,"
            "h.HIST_ID DESC) rn FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST h WHERE h.TRIPLE_ID IN ("
            "SELECT t FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS "
            "(t VARCHAR2(36) PATH '$' ERROR ON ERROR))) "
            "AND JSON_VALUE(h.SNAPSHOT,'$.isDeleted')='false') WHERE rn=1",
            {"payload": self._json(list(triple_ids))},
        )
        return {row["triple_id"]: json.loads(row["snapshot"]).get("sources", []) for row in rows}

    def history(self, triple_id, limit=50, offset=0):
        rows = self._read(
            "SELECT HIST_ID,TRIPLE_ID,GRAPH_VERSION,ACTION,SNAPSHOT,DEFINITION_ID,CHANGE_ID,"
            "CREATE_USER_ID,CREATE_DATETIME FROM (SELECT x.*,ROWNUM rn FROM ("
            "SELECT HIST_ID,TRIPLE_ID,GRAPH_VERSION,ACTION,SNAPSHOT,DEFINITION_ID,CHANGE_ID,"
            "CREATE_USER_ID,SYS_EXTRACT_UTC(CREATE_DATETIME) CREATE_DATETIME "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_HIST WHERE TRIPLE_ID=:triple_id "
            "ORDER BY GRAPH_VERSION,CREATE_DATETIME,HIST_ID) x WHERE ROWNUM<=:last_row) "
            "WHERE rn>:skip_rows",
            {"triple_id": triple_id, "last_row": offset + limit, "skip_rows": offset},
        )
        result = []
        for row in rows:
            created = row["create_datetime"]
            result.append(
                {
                    "histId": row["hist_id"],
                    "tripleId": row["triple_id"],
                    "graphVersion": str(row["graph_version"]),
                    "action": row["action"],
                    "snapshot": json.loads(row["snapshot"]),
                    "definitionId": row["definition_id"],
                    "changeId": row["change_id"],
                    "createUserId": row["create_user_id"],
                    # SYS_EXTRACT_UTC는 DB 시간대와 무관한 UTC 순간이다.
                    "createdAt": (
                        created.replace(tzinfo=UTC) if created.tzinfo is None else created
                    ).isoformat(),
                }
            )
        return result
