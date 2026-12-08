-- AGENT-402 승인 추론 결과를 바뀐 행만 반영하기 위한 세션 전용 임시 표 1개. 기존 테이블·행은 바꾸지 않는다.
-- 적용 대상: 온톨로지 서버가 접속하는 Oracle 스키마(ORACLE_USER 소유 스키마).
-- 신규 설치: L1 → L9 → L10 → L11 → L12 → L13. 기존 설치: 이 파일만 추가 적용한다(L11·L12 다음).
-- 새 이미지는 /readyz에서 이 표를 확인하고 승인 때 쓰므로 이미지 교체 전에 적용한다. 앱은 DDL을 실행하지 않는다.
--
-- 전역 임시 표(GLOBAL TEMPORARY)는 정의만 스키마에 남고 행은 세션·트랜잭션마다 따로다(ON COMMIT DELETE ROWS:
-- commit·rollback하면 비워진다). 그래서 replica 여러 개가 동시에 승인해도 서로의 행을 보지 않고, 사용자 데이터 공간을
-- 차지하지 않는다(임시 테이블스페이스 사용).
--
-- 되돌리기: `DROP TABLE PJT_ONTOLOGY_RDF_INFER_STAGE`(데이터 없음). 이전 서버는 이 표를 읽지 않는다.
-- 재실행: 첫 PL/SQL 블록이 표가 이미 있으면 ORA-20001로 멈춘다(중복 적용 방지).
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_TABLES WHERE TABLE_NAME = 'PJT_ONTOLOGY_RDF_INFER_STAGE';
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'RDF inference stage table already exists; inspect schema first');
    END IF;
END;
/

-- 한 승인에서 도출된 추론 행(저장 형식). TRIPLE_HASH가 같은 도출은 한 행만 남긴다.
CREATE GLOBAL TEMPORARY TABLE PJT_ONTOLOGY_RDF_INFER_STAGE (
    TRIPLE_HASH     RAW(32)       NOT NULL,
    TRIPLE_ID       VARCHAR2(36)  NOT NULL,
    SUBJECT_IRI     CLOB          NOT NULL,
    SUBJECT_HASH    RAW(32)       NOT NULL,
    PREDICATE_IRI   CLOB          NOT NULL,
    PREDICATE_HASH  RAW(32)       NOT NULL,
    OBJECT_TERM     CLOB          NOT NULL,
    OBJECT_IRI_HASH RAW(32)       NOT NULL,
    KIND            VARCHAR2(10)  NOT NULL,
    OBJECT_NAME_KEY VARCHAR2(800 BYTE),
    CONSTRAINT PK_PORDFINFERSTAGE PRIMARY KEY (TRIPLE_HASH)
) ON COMMIT DELETE ROWS
/
