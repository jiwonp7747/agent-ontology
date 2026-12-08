-- AGENT-488. L14까지 적용한 온톨로지 스키마에서 이미지 교체 전에 한 번 실행한다.
-- 기존 행을 보존한다. 이미 컬럼이 있으면 실행하지 말고 타입과 기본값을 확인한다.
WHENEVER SQLERROR EXIT FAILURE
ALTER TABLE PJT_ONTOLOGY_CQ ADD (IS_DELETED CHAR(1) DEFAULT 'N')
/
