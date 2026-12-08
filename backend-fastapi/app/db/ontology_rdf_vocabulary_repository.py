"""어휘 목록·상세·원본 없음을 트리플 테이블 해시 인덱스로 읽는다(AGENT-400 §2.6·§2.9·§2.13).

그래프 전체를 읽지 않는다. 쓰는 인덱스(sql/lite/L10):
- IX_PORDFTRIPLE_OBJ(OBJECT_IRI_HASH, PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND,
  SUBJECT_HASH)
- IX_PORDFTRIPLE_SUBJ(SUBJECT_HASH, PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND,
  OBJECT_IRI_HASH)
- IX_PORDFTRIPLE_PRED(PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND)
해시는 저장 때와 같은 sha256(문자열 UTF-8)이다(row_for).
"""

import hashlib
from time import monotonic

import oracledb

from app.db.ontology_rdf_triple_repository import (
    OracleOntologyRdfTripleRepository,
    is_timeout,
    mark_timed_out,
)
from app.db.oracle_errors import translate_errors
from app.service.ontology_common import DefinitionError

TABLE = "PJT_ONTOLOGY_RDF_TRIPLE"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_COMMENT = "http://www.w3.org/2000/01/rdf-schema#comment"
DECLARING_KINDS = ("vocabulary", "metadata")
SUBJECT_CHUNK = 100  # rows_by_subject 질의 하나에 넣는 주어 수
REF_FETCH_SIZE = 20_000  # metadata 출처 식별자 전체를 받을 때 한 번에 받는 행 수
_HASH_LIST = (
    "(SELECT HEXTORAW(h) FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR "
    "COLUMNS (h VARCHAR2(64) PATH '$' ERROR ON ERROR)))"
)
_ID_LIST = (
    "(SELECT i FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR "
    "COLUMNS (i VARCHAR2(512) PATH '$' ERROR ON ERROR)))"
)


# 이름 일부 검색 식. sql/lite/L11의 IX_PORDFTRIPLE_NAMEKEY 식과 글자까지 같아야 인덱스를 탄다.
# 종류(KIND)로 거르지 않는다: 정의서·Turtle의 기본 종류가 data라 사용자 어휘 이름도 data일 수 있다.
_LIVE_NAME = "t.IS_DELETED='N' AND t.IS_INFERRED='N'"
NAME_KEY = f"CASE WHEN {_LIVE_NAME} THEN t.OBJECT_NAME_KEY END"
NAME_SUBJECT = (
    f"CASE WHEN {_LIVE_NAME} AND t.OBJECT_NAME_KEY IS NOT NULL THEN t.SUBJECT_HASH END"
)


def _hex(value):
    """저장 해시(row_for)와 같은 sha256을 HEXTORAW bind용 16진 문자열로."""
    return hashlib.sha256(value.encode()).hexdigest()


def _in(values):
    # KIND 값은 코드 상수만 온다(사용자 입력 아님).
    assert all(value in {"data", "vocabulary", "metadata"} for value in values)
    return ",".join(f"'{value}'" for value in values)


def _predicates(binds, predicates, prefix="p"):
    names = []
    for i, predicate in enumerate(predicates):
        binds[f"{prefix}{i}"] = _hex(predicate)
        names.append(f"HEXTORAW(:{prefix}{i})")
    return ",".join(names)


@translate_errors
class OracleOntologyRdfVocabularyRepository(OracleOntologyRdfTripleRepository):
    """read_snapshot()으로 읽기 전용 transaction 하나에서 여러 질의를 읽는다."""

    # --- 목록 ------------------------------------------------------------------

    @staticmethod
    def _part(index, part, missing_description, binds, columns):
        """구간 하나(유형 × KIND)의 SELECT. part: (유형 순번, 유형 IRI, KIND, 앞선 유형들).

        목적어+술어 인덱스의 등호 조건(유형·rdf:type·IS_DELETED) 뒤 TRIPLE_ID 순서로 읽는다.
        """
        _order, type_iri, kind, earlier = part
        binds["rdf_type"] = _hex(RDF_TYPE)
        binds[f"t{index}"] = _hex(type_iri)
        sql = (
            f"SELECT {columns} FROM {TABLE} t "
            f"WHERE t.OBJECT_IRI_HASH=HEXTORAW(:t{index}) "
            "AND t.PREDICATE_HASH=HEXTORAW(:rdf_type) "
            f"AND t.IS_DELETED='N' AND t.IS_INFERRED='N' AND t.KIND={_in((kind,))}"
        )
        if earlier:
            names = []
            for i, other in enumerate(earlier):
                binds[f"e{index}_{i}"] = _hex(other)
                names.append(f"HEXTORAW(:e{index}_{i})")
            sql += (
                f" AND NOT EXISTS (SELECT 1 FROM {TABLE} e "
                "WHERE e.SUBJECT_HASH=t.SUBJECT_HASH AND e.PREDICATE_HASH=HEXTORAW(:rdf_type) "
                f"AND e.IS_DELETED='N' AND e.IS_INFERRED='N' "
                f"AND e.KIND IN ({_in(DECLARING_KINDS)}) "
                f"AND e.OBJECT_IRI_HASH IN ({','.join(names)}))"
            )
        if missing_description:
            # COMMENT는 Oracle 예약어라 바인드 이름으로 쓸 수 없다(ORA-01745)
            binds["comment_hash"] = _hex(RDFS_COMMENT)
            sql += (
                f" AND NOT EXISTS (SELECT 1 FROM {TABLE} c "
                "WHERE c.SUBJECT_HASH=t.SUBJECT_HASH "
                "AND c.PREDICATE_HASH=HEXTORAW(:comment_hash) "
                "AND c.IS_DELETED='N' AND c.IS_INFERRED='N')"
            )
        return sql

    def declaration_counts(self, parts, missing_description=False):
        """구간별 선언 수(질의 하나, 구간 번호로 GROUP BY). 목록 쪽 위치 계산과 termTotal에 쓴다."""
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
        """선언 행 한 쪽: 구간 순서 → TRIPLE_ID 순. 행마다 ord(유형 순번)를 단다.

        counts(구간별 건수)가 있으면 [offset, offset+limit)에 걸친 구간만 그 구간 안의 offset으로
        읽는다(깊은 쪽도 구간 하나의 인덱스 범위만 훑는다). 없으면("설명 없음") 모든 구간을
        offset+limit까지 읽어 합친다(첫 쪽은 빠르고 깊은 쪽은 느리다).
        """
        if not parts or limit <= 0:
            return []
        if counts is None:
            return self._union_page(parts, limit, offset, missing_description)
        # 같은 읽기 전용 transaction의 건수이므로 구간별로 읽을 행 수가 정확하다.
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
            sql = self._part(index, part, missing_description, binds, "t.ROWID RID")
            found = self._read(
                "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.KIND FROM ("
                f"SELECT x.RID,ROWNUM RN FROM ({sql} ORDER BY t.TRIPLE_ID) x "
                "WHERE ROWNUM<=:last_row) p "
                f"JOIN {TABLE} t ON t.ROWID=p.RID WHERE p.RN>:skip_rows ORDER BY p.RN",
                {**binds, "last_row": skip + take, "skip_rows": skip},
                timeout_reason="RDF_LIST_TIMEOUT",
            )
            rows += [{"ord": part[0], **row} for row in found]
            skip = 0
        return rows

    def _union_page(self, parts, limit, offset, missing_description):
        binds = {}
        # 구간마다 TRIPLE_ID 순 상한을 걸어 합친 뒤 정렬할 행 수를 구간 수 × 상한으로 묶는다.
        union = " UNION ALL ".join(
            "SELECT * FROM ("
            + self._part(i, part, missing_description, binds, f"{i} PART,t.TRIPLE_ID,t.ROWID RID")
            + " ORDER BY t.TRIPLE_ID) WHERE ROWNUM<=:last_row"
            for i, part in enumerate(parts)
        )
        rows = self._read(
            "SELECT p.PART,t.TRIPLE_ID,t.SUBJECT_IRI,t.KIND FROM ("
            "SELECT x.PART,x.RID,ROWNUM RN FROM ("
            f"SELECT PART,TRIPLE_ID,RID FROM ({union}) ORDER BY PART,TRIPLE_ID"
            ") x WHERE ROWNUM<=:last_row) p "
            f"JOIN {TABLE} t ON t.ROWID=p.RID WHERE p.RN>:skip_rows ORDER BY p.RN",
            {**binds, "last_row": offset + limit, "skip_rows": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [{"ord": parts[int(row.pop("part"))][0], **row} for row in rows]

    def subjects_named(self, text, predicates, cap):
        """이름 전체 정확 일치: 글자 값 목적어 해시(언어·자료형 무시)로 주어를 찾는다."""
        binds = {"name": _hex(text), "cap": cap}
        names = _predicates(binds, predicates)
        rows = self._read(
            "SELECT SUBJECT_IRI FROM (SELECT t.SUBJECT_IRI FROM "
            f"{TABLE} t WHERE t.OBJECT_IRI_HASH=HEXTORAW(:name) AND t.PREDICATE_HASH IN ({names}) "
            "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID) WHERE ROWNUM<=:cap",
            binds,
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row["subject_iri"] for row in rows]

    def subjects_containing(self, key, cap):
        """이름 일부(AGENT-403): 검색 키에 key가 든 현재 직접 행의 주어(선언 여부는 호출부가 거름).

        IX_PORDFTRIPLE_NAMEKEY(L11) 식과 같은 식으로 인덱스만 훑어 서로 다른 주어 해시를 cap개까지
        고른 뒤(중복 제거 후 상한), 주어마다 행 하나에서 IRI를 읽는다. 순서는 없다."""
        escaped = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        hashes = self._read(
            "SELECT RAWTOHEX(h) h FROM (SELECT /*+ INDEX_FFS(t IX_PORDFTRIPLE_NAMEKEY) */ "
            f"DISTINCT {NAME_SUBJECT} h FROM {TABLE} t WHERE {NAME_KEY} LIKE :pattern "
            "ESCAPE '\\') WHERE ROWNUM<=:cap",
            {"pattern": f"%{escaped}%", "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        if not hashes:
            return []
        rows = self._read(
            f"SELECT t.SUBJECT_IRI FROM {TABLE} t WHERE t.TRIPLE_ID IN (SELECT MIN(x.TRIPLE_ID) "
            f"FROM {TABLE} x WHERE x.SUBJECT_HASH IN {_HASH_LIST} GROUP BY x.SUBJECT_HASH)",
            {"payload": self._json([row["h"].lower() for row in hashes])},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row["subject_iri"] for row in rows]

    def rows_by_subject(self, subjects, predicates):
        """주어 집합 × 술어 집합의 현재 직접 행 전부(주어+술어 인덱스).

        행 수 상한으로 자르지 않는다(자르면 표시값이 일부 어휘에서 빠진다). 대신 주어를
        SUBJECT_CHUNK개씩 나눠 질의 하나가 읽는 범위를 묶는다.
        """
        wanted = sorted(set(subjects or ()))
        rows = []
        for start in range(0, len(wanted), SUBJECT_CHUNK):
            chunk = wanted[start : start + SUBJECT_CHUNK]
            binds = {"payload": self._json([_hex(s) for s in chunk])}
            names = _predicates(binds, predicates)
            rows += self._read(
                "SELECT t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND,t.TRIPLE_ID FROM "
                f"{TABLE} t WHERE t.SUBJECT_HASH IN {_HASH_LIST} AND t.PREDICATE_HASH IN ({names}) "
                "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID",
                binds,
                timeout_reason="RDF_LIST_TIMEOUT",
            )
        found = set(wanted)
        rows = [row for row in rows if row["subject_iri"] in found]  # 해시 충돌 방어
        return sorted(rows, key=lambda row: row["triple_id"])

    # --- 상세 ------------------------------------------------------------------

    def subject_rows(self, iri, cap):
        rows = self._read(
            "SELECT TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,KIND FROM ("
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.SUBJECT_HASH=HEXTORAW(:subject) "
            "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID) WHERE ROWNUM<=:cap",
            {"subject": _hex(iri), "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row for row in rows if row["subject_iri"] == iri]

    def object_rows(self, iri, predicates, cap):
        """그 주소를 목적어로 쓰는 행(목적어+술어 인덱스)."""
        binds = {"object": _hex(iri), "cap": cap}
        names = _predicates(binds, predicates)
        rows = self._read(
            "SELECT TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,KIND FROM ("
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.OBJECT_IRI_HASH=HEXTORAW(:object) "
            f"AND t.PREDICATE_HASH IN ({names}) "
            # 목적어 해시는 글자 값에도 채워지므로 IRI 목적어만 센다(같은 글자의 글자 값 제외).
            "AND JSON_VALUE(t.OBJECT_TERM,'$.type')='iri' "
            "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID) WHERE ROWNUM<=:cap",
            binds,
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [
            row
            for row in rows
            if row["object_term"]["type"] == "iri" and row["object_term"]["value"] == iri
        ]

    def predicate_rows(self, iri, cap):
        """그 주소를 술어로 쓰는 행 예(술어 인덱스)."""
        rows = self._read(
            "SELECT TRIPLE_ID,SUBJECT_IRI,PREDICATE_IRI,OBJECT_TERM,KIND FROM ("
            "SELECT t.TRIPLE_ID,t.SUBJECT_IRI,t.PREDICATE_IRI,t.OBJECT_TERM,t.KIND FROM "
            f"{TABLE} t WHERE t.PREDICATE_HASH=HEXTORAW(:predicate) "
            "AND t.IS_DELETED='N' AND t.IS_INFERRED='N' ORDER BY t.TRIPLE_ID) WHERE ROWNUM<=:cap",
            {"predicate": _hex(iri), "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        return [row for row in rows if row["predicate_iri"] == iri]

    def triple_sources(self, triple_ids):
        """행마다 현재 출처 {TRIPLE_ID: [출처]}(TRIPLE_SRC PK + RDF_SOURCE PK)."""
        if not triple_ids:
            return {}
        rows = self._read(
            "SELECT l.TRIPLE_ID,s.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF "
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_SOURCE s "
            f"ON s.SOURCE_ID=l.SOURCE_ID WHERE l.IS_DELETED='N' AND l.TRIPLE_ID IN {_ID_LIST} "
            "ORDER BY l.TRIPLE_ID,s.SOURCE_ID",
            {"payload": self._json(sorted(set(triple_ids)))},
            timeout_reason="RDF_LIST_TIMEOUT",
        )
        found = {}
        for row in rows:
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
        """위치별 현재 직접 행 수. 주어·술어는 해시 인덱스만, 목적어는 IRI 판별 때문에 행도 읽는다
        (연결 call_timeout이 상한)."""
        value = _hex(iri)
        counts = {}
        for name, column, extra in (
            ("asSubject", "SUBJECT_HASH", ""),
            ("asPredicate", "PREDICATE_HASH", ""),
            # 목적어 해시는 글자 값에도 채워진다: IRI 목적어만 센다(이 COUNT만 행을 읽는다).
            ("asObject", "OBJECT_IRI_HASH", " AND JSON_VALUE(OBJECT_TERM,'$.type')='iri'"),
        ):
            row = self._read(
                f"SELECT COUNT(*) USAGE_COUNT FROM {TABLE} WHERE {column}=HEXTORAW(:term) "
                f"AND IS_DELETED='N' AND IS_INFERRED='N'{extra}",
                {"term": value},
                many=False,
                timeout_reason="RDF_COUNT_TIMEOUT",
            )
            counts[name] = int(row["usage_count"]) if row else 0
        return counts

    # --- 원본 없음 ---------------------------------------------------------------

    def metadata_source_refs(self):
        """SOURCE_TYPE='metadata' 출처의 식별자 전부(IX_PORDFSOURCE_TYPE 인덱스만 읽는다).

        500만 건 추정에서 약 51만 개라 행마다 dict를 만들지 않고 묶음(arraysize)으로 받아 집합에
        넣는다. 지금 메타데이터와의 비교(anti-join)는 호출한 쪽이 Python에서 한다(51만 개 식별자를
        CLOB bind로 보내는 NOT IN은 500만 건 검증에서 시간 제한을 넘었다).
        """
        refs = set()
        try:
            with self._connection() as connection, connection.cursor() as cursor:
                # 왕복 수를 줄인다: 51만 행을 1,000행씩 받으면 왕복 510번(RTT 50ms에서 26초),
                # 20,000행씩이면 26번(약 2초). 식별자는 512바이트 이하라 묶음 메모리가 작다.
                cursor.arraysize = REF_FETCH_SIZE
                cursor.prefetchrows = REF_FETCH_SIZE
                self._execute(
                    cursor,
                    connection,
                    "SELECT SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE "
                    "WHERE SOURCE_TYPE='metadata' AND SOURCE_REF IS NOT NULL",
                )
                while True:
                    self._check()
                    # _read처럼 묶음마다 남은 시간으로 호출 제한을 다시 건다.
                    if self.deadline is not None:
                        remaining = self.deadline - monotonic()
                        if remaining <= 0:
                            raise DefinitionError(
                                503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 처리 시간 제한입니다"
                            )
                        connection.call_timeout = max(1, int(remaining * 1000))
                    if self.control is not None:
                        connection.call_timeout = self.control.remaining_ms()
                    try:
                        batch = cursor.fetchmany()
                    except oracledb.Error as error:
                        mark_timed_out(connection, error)
                        raise
                    if not batch:
                        return refs
                    refs.update(row[0] for row in batch)
        except oracledb.Error as error:
            if is_timeout(error):
                raise DefinitionError(
                    503, "RDF_LIST_TIMEOUT", "시간 안에 조회하지 못했습니다. 다시 시도하세요"
                ) from None
            raise DefinitionError(
                503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프를 확인할 수 없습니다"
            ) from None

    def metadata_sources_by_ref(self, refs):
        """식별자로 metadata 출처 행(SOURCE_ID·SOURCE_REF)을 찾는다(IX_PORDFSOURCE_TYPE 범위)."""
        if not refs:
            return []
        return self._read(
            "SELECT s.SOURCE_ID,s.SOURCE_REF FROM PJT_ONTOLOGY_RDF_SOURCE s "
            f"WHERE s.SOURCE_TYPE='metadata' AND s.SOURCE_REF IN {_ID_LIST} "
            "ORDER BY s.SOURCE_REF,s.SOURCE_ID",
            {"payload": self._json(sorted(set(refs)))},
            timeout_reason="RDF_LIST_TIMEOUT",
        )

    def source_rows(self, source_ids, kinds, cap):
        """출처별 현재 직접 행(TRIPLE_SRC 출처 인덱스) {출처 ID: {"count", "subjects"}}.

        subjects는 출처마다 TRIPLE_ID 순 앞쪽 cap개 행의 주어다.
        """
        if not source_ids:
            return {}
        payload = self._json(sorted(set(source_ids)))
        base = (
            "FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC l JOIN PJT_ONTOLOGY_RDF_TRIPLE t "
            f"ON t.TRIPLE_ID=l.TRIPLE_ID WHERE l.IS_DELETED='N' AND l.SOURCE_ID IN {_ID_LIST} "
            f"AND t.IS_DELETED='N' AND t.IS_INFERRED='N' AND t.KIND IN ({_in(kinds)})"
        )
        found = {}
        for row in self._read(
            f"SELECT l.SOURCE_ID,COUNT(*) ROW_COUNT {base} GROUP BY l.SOURCE_ID",
            {"payload": payload},
            timeout_reason="RDF_COUNT_TIMEOUT",
        ):
            found[row["source_id"]] = {"count": int(row["row_count"]), "subjects": []}
        for row in self._read(
            "SELECT SOURCE_ID,SUBJECT_IRI FROM (SELECT l.SOURCE_ID,t.SUBJECT_IRI,"
            f"ROW_NUMBER() OVER (PARTITION BY l.SOURCE_ID ORDER BY t.TRIPLE_ID) RN {base}) "
            "WHERE RN<=:cap ORDER BY SOURCE_ID,RN",
            {"payload": payload, "cap": cap},
            timeout_reason="RDF_LIST_TIMEOUT",
        ):
            found[row["source_id"]]["subjects"].append(row["subject_iri"])
        return found

    def predicate_sources(self, predicates, kinds):
        """그 술어들을 쓰는 현재 직접 행 수를 출처별로 센다(술어 인덱스)."""
        binds = {}
        names = _predicates(binds, predicates)
        rows = self._read(
            "SELECT l.SOURCE_ID,COUNT(*) ROW_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE t "
            "JOIN PJT_ONTOLOGY_RDF_TRIPLE_SRC l ON l.TRIPLE_ID=t.TRIPLE_ID "
            f"WHERE t.PREDICATE_HASH IN ({names}) AND t.IS_DELETED='N' AND t.IS_INFERRED='N' "
            f"AND t.KIND IN ({_in(kinds)}) AND l.IS_DELETED='N' "
            "GROUP BY l.SOURCE_ID ORDER BY l.SOURCE_ID",
            binds,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return {row["source_id"]: int(row["row_count"]) for row in rows}
