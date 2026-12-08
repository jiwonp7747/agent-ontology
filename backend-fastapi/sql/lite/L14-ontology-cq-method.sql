-- AGENT-462 CQ 재현 방법의 지난 판과 실행 예시를 담는 표 2개. 기존 테이블·행은 바꾸지 않는다.
-- 적용 대상: 온톨로지 서버가 접속하는 Oracle 스키마(ORACLE_USER 소유 스키마).
-- 신규 설치: L1 → L9 → L10 → L11 → L12 → L13 → L14. 기존 설치: 이 파일만 추가 적용한다(L13 다음).
-- 새 이미지는 /readyz에서 이 표를 확인하고 방법 저장 때 쓰므로 이미지 교체 전에 적용한다. 앱은 DDL을 실행하지 않는다.
--
-- 최신 판은 지금처럼 PJT_ONTOLOGY_CQ.PAYLOAD의 exploration에 있다. 절차를 바꿔 새 판을 저장하거나 질문 문구가 바뀌어
-- 최신 방법이 무효가 되면, 그때의 exploration 전체(확정자·시각 포함)를 PJT_ONTOLOGY_CQ_METHOD에 한 행으로 옮긴다.
-- 지난 판 행과 예시 행은 만든 뒤 바꾸거나 지우지 않는다(읽기 전용 이력).
-- 예시는 판(METHOD_ID = exploration.methodId)마다 EXAMPLE_NO 1부터 붙는다. 최신 판에는 예시를 덧붙일 수 있다.
-- 판 번호·예시 번호는 질문 행 잠금(FOR UPDATE)과 방법 개정 번호 검사로 직렬화하고, 아래 키가 중복을 막는다.
-- QUESTION_ID는 PJT_ONTOLOGY_CQ.QUESTION_ID를 논리 참조한다(FK 없음, CQ_HISTORY와 같은 관례).
-- 조회 경로: 질문별 지난 판 목록(QUESTION_ID, METHOD_NO 역순) → UX_POCQM_Q. 판 하나 → PK.
-- 판별 예시 페이지(METHOD_ID, EXAMPLE_NO 순) → PK_POCQEX. 그 밖의 인덱스는 두지 않는다.
--
-- 되돌리기: `DROP TABLE PJT_ONTOLOGY_CQ_EXAMPLE`·`DROP TABLE PJT_ONTOLOGY_CQ_METHOD`(저장된 예시·지난 판이 함께 사라진다).
-- 이전 서버는 이 표를 읽지 않는다.
-- 재실행: 첫 PL/SQL 블록이 표가 하나라도 있으면 ORA-20001로 멈춘다(중복 적용 방지).
-- SQL*Plus는 아래 `WHENEVER SQLERROR EXIT FAILURE`로 첫 오류에서 멈춘다.
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_TABLES
     WHERE TABLE_NAME IN ('PJT_ONTOLOGY_CQ_METHOD', 'PJT_ONTOLOGY_CQ_EXAMPLE');
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'CQ method tables already exist; inspect schema first');
    END IF;
END;
/

CREATE TABLE PJT_ONTOLOGY_CQ_METHOD (
    METHOD_ID       VARCHAR2(36)  NOT NULL,
    QUESTION_ID     VARCHAR2(36)  NOT NULL,
    METHOD_NO       NUMBER(10)    NOT NULL,
    PAYLOAD         CLOB          NOT NULL,
    CREATE_USER_ID  VARCHAR2(500) NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_POCQM PRIMARY KEY (METHOD_ID)
)
/
CREATE UNIQUE INDEX UX_POCQM_Q ON PJT_ONTOLOGY_CQ_METHOD (QUESTION_ID, METHOD_NO)
/
CREATE TABLE PJT_ONTOLOGY_CQ_EXAMPLE (
    METHOD_ID       VARCHAR2(36)  NOT NULL,
    EXAMPLE_NO      NUMBER(10)    NOT NULL,
    QUESTION_ID     VARCHAR2(36)  NOT NULL,
    PAYLOAD         CLOB          NOT NULL,
    CREATE_USER_ID  VARCHAR2(500) NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_POCQEX PRIMARY KEY (METHOD_ID, EXAMPLE_NO)
)
/
