-- AGENT-403 어휘 이름 부분 일치용 검색 키. nullable 컬럼 1개와 인덱스 1개를 더한다(기존 컬럼·행은 바꾸지 않는다).
-- 적용 대상: 온톨로지 서버가 접속하는 Oracle 스키마(ORACLE_USER 소유 스키마). 신규 설치: L1 → L9 → L10 → L11.
-- 기존 설치: 이 파일만 추가 적용한다. 새 이미지는 /readyz에서 이 컬럼과 인덱스를 확인하므로 이미지 교체 전에 적용한다.
--
-- OBJECT_NAME_KEY: 이름 술어(rdfs:label·skos:altLabel·aip:name·aip:apiName)의 글자 값 목적어만 채운다. NFC 정규화·
-- casefold·공백 정리한 앞 200자(UTF-8 800바이트 이하)다. 나머지 행은 NULL이라 인덱스에 들어가지 않는다.
-- 이 파일 적용 전 저장된 행은 NULL이므로 `python -m scripts.backfill_rdf_name_key`(--dry-run으로 건수 먼저 확인)로 채운다.
-- 채우기 전에는 이름 일부 검색이 그 행을 찾지 못할 뿐 다른 기능은 그대로다.
--
-- 되돌리기: 인덱스와 컬럼을 지우면 이전 서버 버전이 그대로 동작한다(이전 서버는 이 컬럼을 읽지 않는다).
-- 재실행: 첫 PL/SQL 블록이 컬럼이나 인덱스가 이미 있으면 ORA-20001로 멈춘다(중복 적용 방지).
-- SQL*Plus는 아래 `WHENEVER SQLERROR EXIT FAILURE`로 첫 오류에서 멈춘다.
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_TAB_COLUMNS
    WHERE TABLE_NAME = 'PJT_ONTOLOGY_RDF_TRIPLE' AND COLUMN_NAME = 'OBJECT_NAME_KEY';
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'OBJECT_NAME_KEY already exists; inspect schema first');
    END IF;
    SELECT COUNT(*) INTO found FROM USER_INDEXES WHERE INDEX_NAME = 'IX_PORDFTRIPLE_NAMEKEY';
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'IX_PORDFTRIPLE_NAMEKEY already exists; inspect schema first');
    END IF;
END;
/

ALTER TABLE PJT_ONTOLOGY_RDF_TRIPLE ADD (OBJECT_NAME_KEY VARCHAR2(800 BYTE))
/
-- 이름 일부 검색(LIKE '%…%')은 이 인덱스만 빠르게 훑는다(질의가 같은 식을 쓴다). 두 식이 모두 NULL인 행
-- (이름 행이 아니거나 삭제·추론 행)은 인덱스에 들어가지 않는다. 주어 해시를 함께 두어
-- 테이블을 읽지 않고 후보 주어를 고른다.
CREATE INDEX IX_PORDFTRIPLE_NAMEKEY ON PJT_ONTOLOGY_RDF_TRIPLE (
    CASE WHEN IS_DELETED='N' AND IS_INFERRED='N' THEN OBJECT_NAME_KEY END,
    CASE WHEN IS_DELETED='N' AND IS_INFERRED='N' AND OBJECT_NAME_KEY IS NOT NULL THEN SUBJECT_HASH END
)
/
BEGIN
    DBMS_STATS.GATHER_INDEX_STATS(USER, 'IX_PORDFTRIPLE_NAMEKEY');
END;
/
