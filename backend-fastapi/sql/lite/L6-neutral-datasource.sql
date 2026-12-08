-- AGENT-336. 실행 대상은 기존 lite 테이블을 소유한 Oracle 사용자이다.
-- DDL은 각각 커밋된다. 중간 실패 시 원인을 해결하고 같은 파일을 재실행한다.
DECLARE
    old_name CONSTANT VARCHAR2(30) := 'PJT_ONTOLOGY_DATASOURCE';
    new_name CONSTANT VARCHAR2(30) := 'PJT_DATASOURCE';
    source_name VARCHAR2(30);
    pk_name VARCHAR2(128);
    idx_name VARCHAR2(128);
    n NUMBER;
    expression_text LONG;

    FUNCTION object_count(nm VARCHAR2, typ VARCHAR2 DEFAULT NULL) RETURN NUMBER IS
        cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO cnt FROM user_objects
        WHERE object_name = nm AND (typ IS NULL OR object_type = typ);
        RETURN cnt;
    END;
BEGIN
    IF SYS_CONTEXT('USERENV','CURRENT_SCHEMA') <> USER THEN
        RAISE_APPLICATION_ERROR(-20036, 'Connect as the owner of the lite schema.');
    END IF;
    IF object_count(new_name) = 0 AND object_count(old_name, 'TABLE') = 1 THEN
        source_name := old_name;
    ELSIF object_count(new_name, 'TABLE') = 1 AND object_count(old_name) = 0 THEN
        source_name := new_name;
    ELSIF object_count(new_name, 'TABLE') = 1 AND object_count(old_name, 'SYNONYM') = 1 THEN
        SELECT COUNT(*) INTO n FROM user_synonyms WHERE synonym_name = old_name
            AND table_owner = USER AND table_name = new_name AND db_link IS NULL;
        IF n <> 1 THEN
            RAISE_APPLICATION_ERROR(-20036, 'Unexpected compatibility synonym target.');
        END IF;
        source_name := new_name;
    ELSE
        RAISE_APPLICATION_ERROR(-20036, 'Missing lite table or conflicting target objects.');
    END IF;

    SELECT COUNT(*) INTO n FROM user_tab_columns WHERE table_name = source_name AND
        ((column_name IN ('DATASOURCE_ID','API_NAME','NAME','DB_TYPE') AND data_type = 'VARCHAR2')
          OR (column_name = 'CONFIG_ENCRYPTED' AND data_type = 'CLOB'));
    IF n <> 5 THEN
        RAISE_APPLICATION_ERROR(-20036, 'Unexpected datasource columns.');
    END IF;
    SELECT constraint_name, index_name INTO pk_name, idx_name FROM user_constraints
        WHERE table_name = source_name AND constraint_type = 'P' AND status = 'ENABLED';
    SELECT COUNT(*) INTO n FROM user_cons_columns WHERE constraint_name = pk_name;
    IF n <> 1 THEN RAISE_APPLICATION_ERROR(-20036, 'Unexpected datasource primary key.'); END IF;
    SELECT COUNT(*) INTO n FROM user_cons_columns WHERE constraint_name = pk_name AND column_name = 'DATASOURCE_ID';
    IF n <> 1 OR pk_name NOT IN ('PK_PODS','PK_PDSRC') OR idx_name NOT IN ('PK_PODS','PK_PDSRC') THEN
        RAISE_APPLICATION_ERROR(-20036, 'Unexpected datasource primary key or index.');
    END IF;
    SELECT COUNT(*) INTO n FROM user_constraints WHERE constraint_name = 'PK_PDSRC' AND table_name <> source_name;
    IF n <> 0 OR (idx_name <> 'PK_PDSRC' AND object_count('PK_PDSRC','INDEX') <> 0) THEN
        RAISE_APPLICATION_ERROR(-20036, 'Conflicting target constraint or index.');
    END IF;
    IF object_count('UX_PDSRC_API_NAME','INDEX') > 0 THEN
        SELECT COUNT(*) INTO n FROM user_indexes
          WHERE index_name = 'UX_PDSRC_API_NAME' AND table_name = source_name
            AND uniqueness = 'UNIQUE' AND status = 'VALID' AND funcidx_status = 'ENABLED';
        IF n <> 1 THEN RAISE_APPLICATION_ERROR(-20036, 'Unexpected API name index.'); END IF;
        SELECT COUNT(*) INTO n FROM user_ind_columns WHERE index_name = 'UX_PDSRC_API_NAME';
        IF n <> 1 THEN RAISE_APPLICATION_ERROR(-20036, 'Unexpected API name index columns.'); END IF;
        SELECT column_expression INTO expression_text FROM user_ind_expressions
          WHERE index_name = 'UX_PDSRC_API_NAME' AND column_position = 1;
        IF expression_text <> 'LOWER("API_NAME")' THEN
            RAISE_APPLICATION_ERROR(-20036, 'Unexpected API name index expression.');
        END IF;
    END IF;
    IF object_count(old_name, 'SYNONYM') = 0 THEN
        SELECT COUNT(*) INTO n FROM session_privs WHERE privilege IN ('CREATE SYNONYM','CREATE ANY SYNONYM');
        IF n = 0 THEN RAISE_APPLICATION_ERROR(-20036, 'CREATE SYNONYM privilege is required.'); END IF;
    END IF;
    EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM (SELECT LOWER(API_NAME) FROM ' || source_name ||
        ' GROUP BY LOWER(API_NAME) HAVING COUNT(*) > 1)' INTO n;
    IF n > 0 THEN RAISE_APPLICATION_ERROR(-20036, 'Resolve case-insensitive duplicate API names first.'); END IF;

    IF object_count('UX_PDSRC_API_NAME','INDEX') = 0 THEN
        EXECUTE IMMEDIATE 'CREATE UNIQUE INDEX UX_PDSRC_API_NAME ON ' || source_name || ' (LOWER(API_NAME))';
    END IF;
    IF source_name = old_name THEN
        EXECUTE IMMEDIATE 'ALTER TABLE PJT_ONTOLOGY_DATASOURCE RENAME TO PJT_DATASOURCE';
    END IF;
    IF object_count(old_name, 'SYNONYM') = 0 THEN
        EXECUTE IMMEDIATE 'CREATE SYNONYM PJT_ONTOLOGY_DATASOURCE FOR PJT_DATASOURCE';
    END IF;
    IF pk_name = 'PK_PODS' THEN
        EXECUTE IMMEDIATE 'ALTER TABLE PJT_DATASOURCE RENAME CONSTRAINT PK_PODS TO PK_PDSRC';
    END IF;
    IF object_count('PK_PODS','INDEX') = 1 AND idx_name = 'PK_PODS' THEN
        EXECUTE IMMEDIATE 'ALTER INDEX PK_PODS RENAME TO PK_PDSRC';
    END IF;
END;
/
