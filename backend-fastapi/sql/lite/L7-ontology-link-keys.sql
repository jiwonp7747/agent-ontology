-- 0.1.7 -> 다음 버전 증분: PJT_ONTOLOGY_LINK에 복합 PK 대상 관계의 연결 속성 짝(VIA_KEYS) 컬럼 1개를 더한다(AGENT-346).
-- L1 신규 설치 뒤에는 실행하지 않는다(L1에 같은 컬럼이 있다). 기존 행·객체는 보존하며 값은 NULL(단일 키 관계)이다.
-- 중복 적용 금지. 자동 DDL/기존 데이터 이관 없음. 실패 시 컬럼 유무를 확인한다. 자동 rollback을 가정하지 않는다.
-- 새 이미지를 올리기 전에 먼저 적용한다(새 이미지는 /readyz에서 이 컬럼을 확인한다).
-- VIA_KEYS: JSON 배열 [{"via": "<source 속성 id>", "target": "<대상 PK 속성 id>"}, ...] (복합 PK 대상 관계만, 그 밖은 NULL)
WHENEVER SQLERROR EXIT FAILURE
DECLARE
    column_count NUMBER;
BEGIN
    SELECT COUNT(*) INTO column_count FROM USER_TAB_COLUMNS
    WHERE TABLE_NAME = 'PJT_ONTOLOGY_LINK' AND COLUMN_NAME = 'VIA_KEYS';
    IF column_count <> 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'VIA_KEYS already exists; inspect schema first');
    END IF;
END;
/
ALTER TABLE PJT_ONTOLOGY_LINK ADD (VIA_KEYS CLOB)
/
