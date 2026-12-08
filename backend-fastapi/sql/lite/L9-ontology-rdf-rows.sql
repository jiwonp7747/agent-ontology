-- AGENT-383 0.2.0 RDF 행 모델: 출처 종류·식별자 컬럼 2개, 행 이력·정의서(RDF 변경 묶음)·정의서 항목·정의서 이력 테이블 4개.
-- 설계: docs/work/AGENT-383/rdf-row-model.md §2. 적용 대상: 온톨로지 서버가 접속하는 Oracle 스키마(ORACLE_USER 소유 스키마).
-- 신규 설치: L1 → L9. 기존 lite 설치(0.1.x): 이 파일만 추가 적용한다. 새 이미지는 /readyz에서 이 컬럼·테이블을 확인하므로
-- 이미지 교체 전에 적용한다. 앱은 DDL을 실행하지 않는다. 기존 행은 보존하며 기존 출처의 SOURCE_TYPE은 기본값 'document'다.
-- 옛 정의서(L8) 테이블이 있는 스키마도 그대로 둔다(삭제는 별도 결정). 이 파일은 그 테이블을 읽거나 바꾸지 않는다.
-- 값 목록(SOURCE_TYPE·STATUS·ACTION·KIND)은 애플리케이션이 검증하므로 CHECK를 두지 않는다. FK도 두지 않는다(논리 참조).
--
-- 재실행: 첫 PL/SQL 블록이 대상 컬럼·테이블이 하나라도 있으면 ORA-20001로 멈춘다(중복 적용 방지).
-- SQL*Plus는 아래 `WHENEVER SQLERROR EXIT FAILURE`로 첫 오류에서 멈춘다. 다른 도구는 첫 오류에서 멈추도록 설정한다.
-- 부분 실패 복구: Oracle DDL은 문장마다 자동 commit되어 자동 rollback이 없다. 이미 만든 객체와 행은 보존하고,
-- USER_TAB_COLUMNS(PJT_ONTOLOGY_RDF_SOURCE의 SOURCE_TYPE·SOURCE_REF), USER_TABLES(아래 4개), USER_INDEXES(아래 5개)로
-- 만들어진 것을 확인한 뒤 남은 문장만 검토해 실행한다(첫 가드 블록은 건너뛴다). 만든 객체를 지우고 다시 실행하는 방법은
-- 새 테이블이 비어 있을 때만 쓴다.
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    found NUMBER;
BEGIN
    SELECT COUNT(*) INTO found FROM USER_TAB_COLUMNS
    WHERE TABLE_NAME = 'PJT_ONTOLOGY_RDF_SOURCE' AND COLUMN_NAME IN ('SOURCE_TYPE', 'SOURCE_REF');
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'PJT_ONTOLOGY_RDF_SOURCE.SOURCE_TYPE/SOURCE_REF already exist; inspect schema first');
    END IF;
    SELECT COUNT(*) INTO found FROM USER_OBJECTS
    WHERE OBJECT_NAME IN (
        'PJT_ONTOLOGY_RDF_TRIPLE_HIST', 'PJT_ONTOLOGY_RDF_DEFINITION',
        'PJT_ONTOLOGY_RDF_DEF_ITEM', 'PJT_ONTOLOGY_RDF_DEF_REV'
    );
    IF found <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'RDF row model tables already exist; inspect schema first');
    END IF;
END;
/

-- 출처 종류(metadata·chat_session·skill·manual·document)와 종류별 식별자. 기존 출처는 document이며 SOURCE_ID가 식별자다.
ALTER TABLE PJT_ONTOLOGY_RDF_SOURCE ADD (
    SOURCE_TYPE VARCHAR2(40 BYTE) DEFAULT 'document' NOT NULL,
    SOURCE_REF VARCHAR2(512 BYTE)
)
/
-- 원본 없음 점검(metadata 출처의 식별자를 메타데이터와 대조)과 종류별 조회
CREATE INDEX IX_PORDFSOURCE_TYPE
    ON PJT_ONTOLOGY_RDF_SOURCE (SOURCE_TYPE, SOURCE_REF)
/

-- 직접 사실 행의 변경 이력. 바뀐 뒤 행 전체 상태를 SNAPSHOT JSON으로 남긴다(추론 행은 남기지 않는다).
-- ACTION: baseline·add·update·remove·restore·source_add·source_remove·metadata_sync·rename_reference
-- SNAPSHOT: {"subject","predicate","object","kind","isDeleted","sources":[{"sourceId","type","ref"}]}
CREATE TABLE PJT_ONTOLOGY_RDF_TRIPLE_HIST (
    HIST_ID         VARCHAR2(36 BYTE)  NOT NULL,
    TRIPLE_ID       VARCHAR2(36 BYTE)  NOT NULL,
    GRAPH_VERSION   NUMBER(19,0)       NOT NULL,
    ACTION          VARCHAR2(40 BYTE)  NOT NULL,
    SNAPSHOT        CLOB               NOT NULL,
    DEFINITION_ID   VARCHAR2(36 BYTE),
    CHANGE_ID       VARCHAR2(36 BYTE),
    CREATE_USER_ID  VARCHAR2(500)      NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_PORDFTRIPLEHIST PRIMARY KEY (HIST_ID)
)
/
CREATE INDEX IX_PORDFTRIPLEHIST_TRIPLE
    ON PJT_ONTOLOGY_RDF_TRIPLE_HIST (TRIPLE_ID, GRAPH_VERSION)
/

-- 정의서(RDF 변경 묶음). STATUS: drafting → review → approved/rejected. REVISION은 낙관적 잠금용 현재 revision이다.
CREATE TABLE PJT_ONTOLOGY_RDF_DEFINITION (
    DEFINITION_ID         VARCHAR2(36 BYTE)  NOT NULL,
    TITLE                 VARCHAR2(800 BYTE) NOT NULL,
    STATUS                VARCHAR2(40 BYTE)  NOT NULL,
    SOURCE_TYPE           VARCHAR2(40 BYTE),
    SOURCE_REF            VARCHAR2(512 BYTE),
    REVISION              NUMBER(19,0)       NOT NULL,
    BASE_GRAPH_VERSION    NUMBER(19,0),
    APPLIED_GRAPH_VERSION NUMBER(19,0),
    CHANGE_ID             VARCHAR2(36 BYTE),
    CREATE_USER_ID        VARCHAR2(500)      NOT NULL,
    CREATE_DATETIME       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    UPDATE_USER_ID        VARCHAR2(500)      NOT NULL,
    UPDATE_DATETIME       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_PORDFDEF PRIMARY KEY (DEFINITION_ID)
)
/

-- 정의서 항목(변경 한 건). ACTION: add·update·remove, KIND: data·vocabulary.
-- update·remove는 TRIPLE_ID 대상 행과 작성 시점 해시(BASE_HASH), add·update는 새 값(OBJECT_TERM은 JSON)을 가진다.
CREATE TABLE PJT_ONTOLOGY_RDF_DEF_ITEM (
    ITEM_ID       VARCHAR2(36 BYTE) NOT NULL,
    DEFINITION_ID VARCHAR2(36 BYTE) NOT NULL,
    SEQ_NO        NUMBER(10,0)      NOT NULL,
    ACTION        VARCHAR2(40 BYTE) NOT NULL,
    KIND          VARCHAR2(10 BYTE) NOT NULL,
    TRIPLE_ID     VARCHAR2(36 BYTE),
    SUBJECT_IRI   CLOB,
    PREDICATE_IRI CLOB,
    OBJECT_TERM   CLOB,
    BASE_HASH     RAW(32),
    CONSTRAINT PK_PORDFDEFITEM PRIMARY KEY (ITEM_ID)
)
/
CREATE INDEX IX_PORDFDEFITEM_DEF
    ON PJT_ONTOLOGY_RDF_DEF_ITEM (DEFINITION_ID, SEQ_NO)
/

-- 정의서 저장마다 정의서+항목 전체 스냅샷(JSON) 한 건.
CREATE TABLE PJT_ONTOLOGY_RDF_DEF_REV (
    DEFINITION_ID   VARCHAR2(36 BYTE) NOT NULL,
    REVISION        NUMBER(19,0)      NOT NULL,
    SNAPSHOT        CLOB              NOT NULL,
    CREATE_USER_ID  VARCHAR2(500)     NOT NULL,
    CREATE_DATETIME TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT PK_PORDFDEFREV PRIMARY KEY (DEFINITION_ID, REVISION)
)
/
