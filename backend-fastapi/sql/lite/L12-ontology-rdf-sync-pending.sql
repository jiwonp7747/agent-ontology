-- AGENT-401 메타데이터 → RDF 불일치 표시: 동기화가 필요한 메타데이터 원본을 기록하는 표 1개. 기존 테이블·행은 바꾸지 않는다.
-- 적용 대상: 온톨로지 서버가 접속하는 Oracle 스키마(ORACLE_USER 소유 스키마).
-- 신규 설치: L1 → L9 → L10 → L11 → L12 → L13. 기존 설치: 이 파일만 추가 적용한다(L11 → L12 → L13).
-- 새 이미지는 /readyz에서 이 표를 확인하고 메타데이터 저장 때 쓰므로 이미지 교체 전에 적용한다. 앱은 DDL을 실행하지 않는다.
--
-- 메타데이터 변경 적용·CLI 가져오기·데이터소스 이름 변경이 같은 트랜잭션에서 바뀐 원본 참조
-- (`type:<ID>`·`property:<ID>`·`link:<ID>`·`datasource:<ID>`)마다 한 행을 넣는다. 같은 원본이 여러 번 바뀌면 행도 여럿이다.
-- 메타데이터 자동 행 반영(전체 동기화)이 성공하면 RDF 잠금을 잡은 뒤 읽어 둔 행만 지운다. 비어 있으면 메타데이터와 RDF가 맞는다.
-- SOURCE_REF 값 형식은 애플리케이션이 정하므로 CHECK를 두지 않는다. FK도 두지 않는다(원본이 지워져도 표시는 남아야 한다).
--
-- 되돌리기: `DROP TABLE PJT_ONTOLOGY_RDF_SYNC_PENDING`. 이전 서버는 이 표를 읽지 않는다(남은 표시만 사라진다).
-- 재실행: 첫 PL/SQL 블록이 표가 이미 있으면 ORA-20001로 멈춘다(중복 적용 방지).
-- SQL*Plus는 아래 `WHENEVER SQLERROR EXIT FAILURE`로 첫 오류에서 멈춘다.
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_TABLES WHERE TABLE_NAME = 'PJT_ONTOLOGY_RDF_SYNC_PENDING';
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'RDF sync pending table already exists; inspect schema first');
    END IF;
END;
/

CREATE TABLE PJT_ONTOLOGY_RDF_SYNC_PENDING (
    PENDING_ID      VARCHAR2(36)   NOT NULL,
    SOURCE_REF      VARCHAR2(512)  NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_PORDFSYNCPENDING PRIMARY KEY (PENDING_ID)
)
/
