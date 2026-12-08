"""불변 출처 예약과 제목 검색. 출처 예약만 독립 트랜잭션으로 저장한다."""

import hashlib
from uuid import NAMESPACE_URL, uuid5

import oracledb

from app.db.ontology_rdf_triple_repository import OracleOntologyRdfTripleRepository, unusable
from app.db.oracle_errors import translate_errors


def _contains(query):
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return "%" + escaped + "%"


@translate_errors
class OracleOntologyRdfSourceRepository(OracleOntologyRdfTripleRepository):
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
        """제목 중간 일치. IX_PORDFSOURCE_TITLE(TITLE_KEY, SOURCE_ID)만 훑어 쪽 위치를 찾고
        그 쪽 행만 테이블에서 읽는다(늦은 행 조회, sql/lite/L10)."""
        return self._read(
            "SELECT s.SOURCE_ID,s.TITLE,s.SOURCE_TYPE,s.SOURCE_REF FROM "
            "(SELECT x.rid,ROWNUM rn FROM (SELECT ROWID rid FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE TITLE_KEY LIKE :query ESCAPE '!' ORDER BY TITLE_KEY,SOURCE_ID) x "
            "WHERE ROWNUM<=:last_row) p JOIN PJT_ONTOLOGY_RDF_SOURCE s ON s.ROWID=p.rid "
            "WHERE p.rn>:skip_rows ORDER BY p.rn",
            {"query": _contains(query), "last_row": offset + limit, "skip_rows": offset},
            timeout_reason="RDF_LIST_TIMEOUT",
        )

    def count(self, query):
        row = self._read(
            "SELECT COUNT(*) SOURCE_COUNT FROM PJT_ONTOLOGY_RDF_SOURCE "
            "WHERE TITLE_KEY LIKE :query ESCAPE '!'",
            {"query": _contains(query)},
            many=False,
            timeout_reason="RDF_COUNT_TIMEOUT",
        )
        return row["source_count"]

    def has_history(self, source_id):
        row = self._read(
            "SELECT COUNT(*) LINK_COUNT FROM PJT_ONTOLOGY_RDF_TRIPLE_SRC "
            "WHERE SOURCE_ID=:source_id",
            {"source_id": source_id},
            many=False,
        )
        return bool(row and row["link_count"])

    def register(self, value):
        with self._connection() as connection:
            try:
                with connection.cursor() as cursor:
                    self._execute(
                        cursor,
                        connection,
                        "INSERT INTO PJT_ONTOLOGY_RDF_SOURCE "
                        "(SOURCE_ID,TITLE,TITLE_KEY,REGISTER_REQUEST_ID,REGISTER_DIGEST) VALUES "
                        "(:source_id,:title,:title_key,:register_request_id,:register_digest)",
                        value,
                    )
                connection.commit()
            except BaseException:
                # 시간 초과한 연결은 rollback 없이 버린다(_connection).
                if not unusable(connection):
                    connection.rollback()
                raise
        return value

    def ensure_sources(self, values):
        """종류 지정 출처를 없으면 만든다(승인·자동 반영 트랜잭션 안, commit하지 않음).

        values: [{"source_id", "source_type", "source_ref", "title"}]. 등록 요청 ID·지문은
        출처 ID에서 결정적으로 만들어 다시 만들 때도 같은 값이 된다. 반환: {출처 ID: 저장 행}.
        """
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not values:
            return {}
        from app.service.ontology_rdf import title_key

        batch = [
            {
                **value,
                "title_key": title_key(value["title"]),
                "register_request_id": str(
                    uuid5(NAMESPACE_URL, "rdf-source:" + value["source_id"])
                ),
                "register_digest": hashlib.sha256(value["source_id"].encode()).hexdigest(),
            }
            for value in values
        ]
        sql = (
            "MERGE INTO PJT_ONTOLOGY_RDF_SOURCE d USING (SELECT j.SOURCE_ID,j.TITLE,j.TITLE_KEY,"
            "j.REGISTER_REQUEST_ID,HEXTORAW(j.REGISTER_DIGEST) REGISTER_DIGEST,j.SOURCE_TYPE,"
            "j.SOURCE_REF FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS ("
            "SOURCE_ID VARCHAR2(512) PATH '$.source_id' ERROR ON ERROR,"
            "TITLE VARCHAR2(800) PATH '$.title' ERROR ON ERROR,"
            "TITLE_KEY VARCHAR2(2400) PATH '$.title_key' ERROR ON ERROR,"
            "REGISTER_REQUEST_ID VARCHAR2(36) PATH '$.register_request_id' ERROR ON ERROR,"
            "REGISTER_DIGEST VARCHAR2(64) PATH '$.register_digest' ERROR ON ERROR,"
            "SOURCE_TYPE VARCHAR2(40) PATH '$.source_type' ERROR ON ERROR,"
            "SOURCE_REF VARCHAR2(512) PATH '$.source_ref' NULL ON ERROR)) j) s "
            "ON (d.SOURCE_ID=s.SOURCE_ID) WHEN NOT MATCHED THEN INSERT (SOURCE_ID,TITLE,"
            "TITLE_KEY,REGISTER_REQUEST_ID,REGISTER_DIGEST,SOURCE_TYPE,SOURCE_REF) "
            "VALUES (s.SOURCE_ID,s.TITLE,s.TITLE_KEY,s.REGISTER_REQUEST_ID,s.REGISTER_DIGEST,"
            "s.SOURCE_TYPE,s.SOURCE_REF)"
        )
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            self._execute(cursor, self.connection, sql, [{"payload": self._json(batch)}], many=True)
        rows = self.sources_for({value["source_id"] for value in values})
        return {row["source_id"]: row for row in rows}

    def update_metadata_titles(self, titles):
        """메타데이터 출처의 제목을 지금 이름으로 고친다(AGENT-401). 바뀐 행 수를 돌려준다.

        titles: {출처 ID: 제목}. 메타데이터 출처(SOURCE_TYPE='metadata') 중 제목이 다른 행만
        고치므로 다시 실행해도 같다. 트랜잭션 안에서 부르고 commit하지 않는다."""
        if self.connection is None:
            raise RuntimeError("RDF 쓰기는 변경 큐 transaction 연결이 필요합니다")
        if not titles:
            return 0
        from app.service.ontology_rdf import title_key

        def fit(title):
            # TITLE은 VARCHAR2(800 BYTE)다. 글자 단위로 자르면 한글이 바이트 한도를 넘을 수 있다.
            return title.encode("utf-8")[:800].decode("utf-8", "ignore")

        batch = [
            {"source_id": sid, "title": fit(title), "title_key": title_key(fit(title))}
            for sid, title in sorted(titles.items())
        ]
        sql = (
            "MERGE INTO PJT_ONTOLOGY_RDF_SOURCE d USING (SELECT j.SOURCE_ID,j.TITLE,j.TITLE_KEY "
            "FROM JSON_TABLE(:payload, '$[*]' ERROR ON ERROR COLUMNS ("
            "SOURCE_ID VARCHAR2(512) PATH '$.source_id' ERROR ON ERROR,"
            "TITLE VARCHAR2(800) PATH '$.title' ERROR ON ERROR,"
            "TITLE_KEY VARCHAR2(2400) PATH '$.title_key' ERROR ON ERROR)) j) s "
            "ON (d.SOURCE_ID=s.SOURCE_ID AND d.SOURCE_TYPE='metadata') "
            "WHEN MATCHED THEN UPDATE SET d.TITLE=s.TITLE, d.TITLE_KEY=s.TITLE_KEY "
            "WHERE d.TITLE <> s.TITLE OR d.TITLE_KEY <> s.TITLE_KEY"
        )
        with self.connection.cursor() as cursor:
            cursor.setinputsizes(payload=oracledb.DB_TYPE_CLOB)
            self._execute(cursor, self.connection, sql, [{"payload": self._json(batch)}], many=True)
            return cursor.rowcount or 0
