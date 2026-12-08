-- 0.1.4 -> 0.1.5 증분: CQ 테이블 2개. L1 신규 설치 뒤에는 실행하지 않는다(L1에 같은 DDL이 있다).
-- 기존 객체와 행을 보존한다. 실행 전 대상 schema와 이름 충돌을 확인한다. 중복 적용 금지. 자동 DDL/기존 데이터 이관 없음.
-- 실패 시 객체와 데이터를 보존하고 누락 단계를 확인한다. 자동 rollback을 가정하지 않는다.
-- 개발 중이던 sql/legacy/B3의 CQ 테이블이 이미 있으면(이름 충돌) 아래 검사가 중단한다. 구조를 대조한 뒤 사람이 결정한다.
DECLARE
    object_count NUMBER;
BEGIN
    SELECT COUNT(*) INTO object_count FROM USER_OBJECTS
    WHERE OBJECT_NAME IN ('PJT_ONTOLOGY_CQ', 'PJT_ONTOLOGY_CQ_HISTORY', 'PK_POCQ', 'PK_POCQH', 'IX_POCQ_STATUS', 'IX_POCQH_Q');
    IF object_count <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'CQ objects already exist; inspect schema first');
    END IF;
END;
/
-- 온톨로지 CQ(역량 질문)와 평가 이력. 질문의 재현 방법은 PAYLOAD JSON(exploration)에 두고, 상태만 필터를 위해 EXPLORATION_STATUS 컬럼에 둔다.
-- EXPLORATION_STATUS: unexplored(질문만 등록) / agent_found(에이전트가 찾음) / human_confirmed(사람이 확인함) / unanswerable(찾지 못함).
-- QUESTION_ID는 PJT_ONTOLOGY_CQ_HISTORY.QUESTION_ID가 논리 참조한다(FK 없음). 이력 테이블은 기존 REST 조회 호환용이다.
CREATE TABLE PJT_ONTOLOGY_CQ (
    QUESTION_ID        VARCHAR2(36)   NOT NULL,
    QUESTION           VARCHAR2(4000) NOT NULL,
    REVISION           NUMBER(19)     NOT NULL,
    EXPLORATION_STATUS VARCHAR2(20)   DEFAULT 'unexplored' NOT NULL,
    PAYLOAD            CLOB           NOT NULL,
    CREATE_USER_ID     VARCHAR2(500)  NOT NULL,
    CREATE_DATETIME    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    UPDATE_USER_ID     VARCHAR2(500)  NOT NULL,
    UPDATE_DATETIME    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_POCQ PRIMARY KEY (QUESTION_ID)
)
/
CREATE INDEX IX_POCQ_STATUS ON PJT_ONTOLOGY_CQ (EXPLORATION_STATUS, UPDATE_DATETIME)
/
CREATE TABLE PJT_ONTOLOGY_CQ_HISTORY (
    VALIDATION_ID   VARCHAR2(36)   NOT NULL,
    QUESTION_ID     VARCHAR2(36)   NOT NULL,
    EXECUTION_ID    VARCHAR2(36)   NOT NULL,
    STATUS          VARCHAR2(40)   NOT NULL,
    PAYLOAD         CLOB           NOT NULL,
    CREATE_USER_ID  VARCHAR2(500)  NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_POCQH PRIMARY KEY (VALIDATION_ID)
)
/
CREATE INDEX IX_POCQH_Q ON PJT_ONTOLOGY_CQ_HISTORY (QUESTION_ID, CREATE_DATETIME)
/
