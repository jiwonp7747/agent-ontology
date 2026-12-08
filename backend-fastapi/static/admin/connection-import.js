/*
 * python-executor database-connections.json 연결 항목을 온톨로지 연결 입력으로 바꾼다(AGENT-307).
 * 순수 함수라 DOM·네트워크를 쓰지 않고, 비밀번호는 결과 config에만 담는다(로그·예외 문구에 넣지 않는다).
 * 필드 대응은 README "원본 연결 config 필드(python-executor 대응)"와 app/service/ontology_service.py
 * _CONFIG_FIELDS를 따른다.
 */
(function () {
  "use strict";

  const API_NAME = /^[A-Za-z_][A-Za-z0-9_$#]*$/;
  const NAME_MAX_BYTES = 200;
  // 온톨로지 config 허용 필드(_CONFIG_FIELDS)
  const ALLOWED = {
    mysql: ["host", "port", "database", "username", "password", "use_ssl", "ssl_ca", "timeout_s"],
    oracle: ["user", "password", "dsn", "timeout_s"],
    sqream: ["host", "port", "database", "username", "password", "service", "clustered", "use_ssl", "timeout_s"],
  };
  // python-executor 이름 → 온톨로지 이름(DB 종류별)
  const RENAME = { oracle: {}, mysql: { name: "database", user: "username" }, sqream: { name: "database", user: "username" } };
  const SUPPORTED = Object.keys(ALLOWED);

  const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const byteLength = (text) => new TextEncoder().encode(text).length;

  function convertEntry(key, raw) {
    const result = { key, apiName: "", name: "", dbType: "", config: {}, changes: [], notices: [], errors: [] };
    if (!isObject(raw)) {
      result.errors.push("연결 항목이 JSON object가 아닙니다");
      return result;
    }
    const declared = raw.type === undefined ? "oracle" : raw.type;
    const dbType = typeof declared === "string" ? declared.trim().toLowerCase() : "";
    if (!SUPPORTED.includes(dbType)) {
      result.errors.push("지원하지 않는 DB 종류입니다: " + (typeof declared === "string" ? declared : "문자열이 아님")
        + " (oracle·sqream·mysql만 등록할 수 있습니다)");
      return result;
    }
    result.dbType = dbType;
    if (raw.type === undefined) result.changes.push("type이 없어 oracle로 처리했습니다(python-executor 기본값)");

    if (key !== null) {
      const fixed = key.replace(/[^A-Za-z0-9_$#]/g, "_");
      result.apiName = fixed;
      result.changes.push(fixed === key
        ? "연결 키 " + key + " → API 이름"
        : "연결 키 " + key + " → API 이름 " + fixed + "(허용되지 않는 문자를 _로 바꿨습니다)");
      if (!API_NAME.test(fixed)) result.notices.push("API 이름은 영문자 또는 _로 시작해야 합니다. 직접 고쳐 주세요.");
    }

    const allowed = ALLOWED[dbType];
    const renames = RENAME[dbType];
    const unsupported = [];
    for (const [field, value] of Object.entries(raw)) {
      if (field === "type") {
        if (raw.type !== undefined) result.changes.push("type → DB 종류 " + dbType);
        continue;
      }
      if (field === "description") continue;
      const target = renames[field] || field;
      if (!allowed.includes(target)) {
        unsupported.push(field);
        continue;
      }
      if (target in result.config) {
        result.errors.push("같은 값이 두 이름으로 들어 있습니다: " + target);
        continue;
      }
      if ((target === "clustered" || target === "use_ssl") && typeof value !== "boolean") {
        result.errors.push(target + ": true 또는 false여야 합니다");
        continue;
      }
      if (target !== field) result.changes.push(field + " → " + target);
      result.config[target] = value;
    }
    if (unsupported.length) {
      result.notices.push("지원하지 않는 필드는 저장하지 않습니다: " + unsupported.join(", "));
    }

    if (raw.description !== undefined) {
      const description = typeof raw.description === "string" ? raw.description.trim() : "";
      if (description && byteLength(description) <= NAME_MAX_BYTES) {
        result.name = description;
        result.changes.push("description → 표시 이름 초안(연결에는 설명 필드가 없어 표시 이름으로 옮겼습니다. 필요하면 고치세요)");
      } else {
        result.notices.push("description은 저장하지 않습니다(온톨로지 연결에는 설명 필드가 없고 표시 이름은 200바이트 이내여야 합니다)");
      }
    }
    return result;
  }

  // text: 붙여넣은 JSON 문자열. 반환: { error?: string, entries: [...] }
  function convert(text) {
    let root;
    try {
      root = JSON.parse(String(text || ""));
    } catch (error) {
      // 파싱 오류 문구에는 입력 일부가 들어 있을 수 있어 일반 문구만 돌려준다.
      return { error: "JSON 형식이 올바르지 않습니다", entries: [] };
    }
    if (!isObject(root)) return { error: "JSON object가 필요합니다", entries: [] };

    let map = null;
    const notices = [];
    if (isObject(root.connections)) {
      map = root.connections;
      const others = Object.keys(root).filter((k) => k !== "connections");
      if (others.length) notices.push("connections 밖의 필드는 사용하지 않습니다: " + others.join(", "));
    } else if (Object.keys(root).length && Object.values(root).every(isObject)) {
      map = root;
    }
    if (map) {
      const entries = Object.entries(map).map(([key, value]) => convertEntry(key, value));
      if (!entries.length) return { error: "연결 항목이 없습니다", entries: [] };
      return { entries, notices };
    }
    // 연결 항목 하나만 붙여 넣은 경우: 키가 없어 API 이름은 직접 입력한다.
    return { entries: [convertEntry(null, root)], notices };
  }

  window.OntologyConnectionImport = { convert };
})();
