"""메타데이터 → RDF 동기화 대기 표시(sql/lite/L12, AGENT-401).

표시(mark)·삭제(delete)는 호출한 쪽 트랜잭션에서 하고 commit하지 않는다.
"""

from uuid import uuid4

from app.db.ontology_rdf_triple_repository import OracleOntologyRdfTripleRepository
from app.db.oracle_errors import translate_errors

KINDS = ("type", "property", "link", "datasource")


def mark(cursor, refs):
    """메타데이터·데이터소스를 저장한 커서에서 원본 참조(`type:<ID>` 등)마다 한 행을 넣는다."""
    rows = [{"pending_id": str(uuid4()), "source_ref": ref} for ref in sorted(set(refs))]
    if rows:
        cursor.executemany(
            "INSERT INTO PJT_ONTOLOGY_RDF_SYNC_PENDING (PENDING_ID,SOURCE_REF) "
            "VALUES (:pending_id,:source_ref)",
            rows,
        )


@translate_errors
class OracleRdfSyncPendingRepository(OracleOntologyRdfTripleRepository):
    def pending_ids(self):
        rows = self._read("SELECT PENDING_ID FROM PJT_ONTOLOGY_RDF_SYNC_PENDING")
        return [row["pending_id"] for row in rows]

    def delete(self, pending_ids):
        if self.connection is None:
            raise RuntimeError("동기화 대기 표시 삭제는 동기화 트랜잭션 연결이 필요합니다")
        if not pending_ids:
            return
        with self.connection.cursor() as cursor:
            self._execute(
                cursor,
                self.connection,
                "DELETE FROM PJT_ONTOLOGY_RDF_SYNC_PENDING WHERE PENDING_ID=:pending_id",
                [{"pending_id": pending_id} for pending_id in pending_ids],
                many=True,
            )

    def status(self):
        """맞지 않는 원본 수(같은 원본의 여러 표시는 하나로 센다)와 종류별·타입별 수."""
        by_kind = dict.fromkeys(KINDS, 0)
        for row in self._read(
            "SELECT SUBSTR(SOURCE_REF,1,INSTR(SOURCE_REF,':')-1) REF_KIND,"
            "COUNT(DISTINCT SOURCE_REF) REF_COUNT FROM PJT_ONTOLOGY_RDF_SYNC_PENDING "
            "GROUP BY SUBSTR(SOURCE_REF,1,INSTR(SOURCE_REF,':')-1)"
        ):
            by_kind[row["ref_kind"]] = int(row["ref_count"])
        # 타입·속성 표시만 타입으로 묶는다(속성은 기본키로 소속 타입을 찾는다). 지워진 속성 행은
        # 남아 있으므로(soft delete) 찾을 수 있다. 관계·데이터소스는 타입 하나로 묶이지 않는다.
        by_type = self._read(
            "SELECT x.TYPE_ID,t.API_NAME,COUNT(DISTINCT x.SOURCE_REF) REF_COUNT FROM ("
            "SELECT s.SOURCE_REF,CASE WHEN s.SOURCE_REF LIKE 'type:%' "
            "THEN SUBSTR(s.SOURCE_REF,6) ELSE p.OBJECT_TYPE_ID END TYPE_ID "
            "FROM PJT_ONTOLOGY_RDF_SYNC_PENDING s LEFT JOIN PJT_ONTOLOGY_PROPERTY p "
            "ON s.SOURCE_REF LIKE 'property:%' AND p.PROPERTY_ID=SUBSTR(s.SOURCE_REF,10) "
            "WHERE s.SOURCE_REF LIKE 'type:%' OR s.SOURCE_REF LIKE 'property:%') x "
            "LEFT JOIN PJT_ONTOLOGY_OBJECT_TYPE t ON t.OBJECT_TYPE_ID=x.TYPE_ID "
            "WHERE x.TYPE_ID IS NOT NULL GROUP BY x.TYPE_ID,t.API_NAME ORDER BY x.TYPE_ID"
        )
        return {
            "pending": sum(by_kind.values()),
            "byKind": by_kind,
            "byType": [
                {
                    "typeId": row["type_id"],
                    "apiName": row["api_name"],
                    "pending": int(row["ref_count"]),
                }
                for row in by_type
            ],
        }
