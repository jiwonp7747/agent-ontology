-- AGENT-400 대규모 트리플 목록·건수·위치별 정확 일치용 인덱스 6개. 새 테이블·컬럼은 없다.
-- 설계: seed 저장소 docs/work/AGENT-400/large-triple-listing-design.md §2.7. 적용 대상: 온톨로지 서버가 접속하는 Oracle
-- 스키마(ORACLE_USER 소유 스키마). 신규 설치: L1 → L9 → L10. 기존 설치(0.2.2 이하): 이 파일만 추가 적용한다.
-- 새 이미지는 /readyz에서 이 인덱스(USER_INDEXES)를 확인하므로 이미지 교체 전에 적용한다. 앱은 DDL을 실행하지 않는다.
-- 기존 행은 바꾸지 않는다. 500만 건에서 인덱스 하나에 수십 초~수 분(추정)이 걸린다. ONLINE은 Enterprise Edition
-- 기능이라 쓰지 않으므로, 생성 중에는 해당 테이블 쓰기가 막힌다(짧은 점검 시간에 적용).
--
-- OBJECT_IRI_HASH의 뜻은 "목적어 값 해시"로 넓어졌다(AGENT-400 U21): 새 서버는 IRI와 글자 값 모두 값 문자열만
-- sha256으로 채운다(언어·자료형 제외). 이 파일 적용 전 저장된 글자 값 행은 NULL이므로, 글자 값 목적어 검색에 기대기 전에
-- `python -m scripts.backfill_rdf_object_hash`(--dry-run으로 건수 먼저 확인)로 채운다. 컬럼 이름은 바꾸지 않는다.
--
-- 되돌리기: 이 인덱스 6개를 지우면 이전 서버 버전이 그대로 동작한다(이전 서버는 이 인덱스를 읽지 않는다).
-- 재실행: 첫 PL/SQL 블록이 대상 인덱스가 하나라도 있으면 ORA-20001로 멈춘다(중복 적용 방지).
-- SQL*Plus는 아래 `WHENEVER SQLERROR EXIT FAILURE`로 첫 오류에서 멈춘다. 다른 도구는 첫 오류에서 멈추도록 설정한다.
-- 부분 실패 복구: Oracle DDL은 문장마다 자동 commit된다. USER_INDEXES로 아래 6개 중 만들어진 것을 확인한 뒤
-- 남은 CREATE INDEX만 검토해 실행한다(첫 가드 블록은 건너뛴다). 인덱스는 데이터가 아니므로 만든 것을 지우고 다시 실행해도 된다.
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_INDEXES
    WHERE INDEX_NAME IN (
        'IX_PORDFTRIPLE_LIST', 'IX_PORDFTRIPLE_DELETED', 'IX_PORDFTRIPLE_SUBJ',
        'IX_PORDFTRIPLE_PRED', 'IX_PORDFTRIPLE_OBJ', 'IX_PORDFSOURCE_TITLE'
    );
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'RDF listing indexes already exist; inspect schema first');
    END IF;
END;
/

-- 현재 목록·필터 조합·건수. TRIPLE_ID 순서로 읽으며 유래·종류는 인덱스 안에서 거른다.
-- TRIPLE_ID 순서가 인덱스 순서와 같으려면 세션 NLS_SORT가 BINARY(기본값)여야 한다.
CREATE INDEX IX_PORDFTRIPLE_LIST
    ON PJT_ONTOLOGY_RDF_TRIPLE (IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND)
/
-- 삭제된 직접 행 목록·건수(최근 삭제 순). 질의의 WHERE·ORDER BY도 이 CASE 식을 그대로 쓰고
-- 두 열 모두 DESC로 정렬해 이 인덱스를 거꾸로 훑는다. 식에 DESC를 붙인 인덱스는 500만 건 검증에서
-- 힌트로도 쓰이지 않아(전체 스캔·정렬, 10초 초과) 오름차순으로 만든다.
CREATE INDEX IX_PORDFTRIPLE_DELETED
    ON PJT_ONTOLOGY_RDF_TRIPLE (
        CASE WHEN IS_DELETED='Y' AND IS_INFERRED='N' THEN GRAPH_VERSION END,
        CASE WHEN IS_DELETED='Y' AND IS_INFERRED='N' THEN TRIPLE_ID END
    )
/
-- 주어, 주어+술어 정확 일치
CREATE INDEX IX_PORDFTRIPLE_SUBJ
    ON PJT_ONTOLOGY_RDF_TRIPLE (SUBJECT_HASH, PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND, OBJECT_IRI_HASH)
/
-- 끝 열(주어 인덱스의 OBJECT_IRI_HASH, 목적어 인덱스의 SUBJECT_HASH)은 어휘 목록의 선언 중복 거르기·설명 없음
-- NOT EXISTS가 테이블을 읽지 않고 인덱스만으로 끝나게 한다.
-- 술어 정확 일치
CREATE INDEX IX_PORDFTRIPLE_PRED
    ON PJT_ONTOLOGY_RDF_TRIPLE (PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND)
/
-- 목적어(IRI·글자 값), 목적어+술어 정확 일치(예: ? rdf:type X)
CREATE INDEX IX_PORDFTRIPLE_OBJ
    ON PJT_ONTOLOGY_RDF_TRIPLE (OBJECT_IRI_HASH, PREDICATE_HASH, IS_DELETED, TRIPLE_ID, IS_INFERRED, KIND, SUBJECT_HASH)
/
-- 출처 목록 정렬·offset·제목 중간 일치·건수
CREATE INDEX IX_PORDFSOURCE_TITLE
    ON PJT_ONTOLOGY_RDF_SOURCE (TITLE_KEY, SOURCE_ID)
/
-- 삭제된 행 인덱스의 식(숨은 가상 컬럼) 통계. 없으면 옵티마이저가 그 인덱스 대신 전체 스캔을 고를 수 있다.
BEGIN
    DBMS_STATS.GATHER_TABLE_STATS(
        USER, 'PJT_ONTOLOGY_RDF_TRIPLE',
        method_opt => 'FOR ALL HIDDEN COLUMNS SIZE 1', cascade => FALSE, no_invalidate => FALSE
    );
END;
/
