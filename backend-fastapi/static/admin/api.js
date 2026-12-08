/*
 * 관리 화면의 서버 호출을 한 곳에 모은다. 경로·필드는 app/api/ontology.py와
 * app/service/ontology_tool_catalog.py(METADATA_TOOLS)의 실제 계약을 따른다.
 * 루프백 주소에서 ?mock=1 이면 mock.js의 메모리 서버를 사용한다(백엔드 없이 화면 확인용).
 */
(function () {
  "use strict";

  const PATH = {
    health: "/healthz",
    ready: "/readyz",
    connections: "/api/ontology/connections",
    metadata: (tool) => "/api/ontology/metadata/" + tool,
    query: (apiName) => "/api/ontology/objects/" + encodeURIComponent(apiName) + "/query",
  };

  // 공개 응답(camelCase)과 변경 입력(camelCase alias) 필드 이름
  const FIELD = {
    visible: "isVisible",
    rangeProperty: "queryRangePropertyId",
    maxRangeDays: "queryMaxRangeDays",
    maxHops: "queryMaxHops",
    guide: "queryGuide",
    rangeCondition: "queryRangeCondition",
    includeHidden: "includeHidden",
  };

  const RANGE_CODES = ["RANGE_REQUIRED", "RANGE_TOO_WIDE", "RANGE_INVALID"];

  class ApiError extends Error {
    constructor(status, code, message, body) {
      super(message);
      this.status = status;
      this.code = code;
      this.body = body || {};
    }
  }

  let token = ""; // 메모리에만 보관한다(새로고침하면 사라짐)

  function setToken(value) {
    token = (value || "").trim();
  }

  function hasToken() {
    return token.length > 0;
  }

  // 서버 오류 본문: {code, message, data: {reason, ...}}(범위·조회 시간 초과·revision 충돌·자동 반영 실패·입력 오류),
  // {code, message}(불변식 등), 인증 계층의 {detail}.
  function errorCode(body, status) {
    const data = body.data || {};
    const candidates = [data.reason, body.error, body.code];
    for (const value of candidates) {
      if (typeof value === "string" && /^[A-Z][A-Z_]+$/.test(value)) return value;
    }
    const text = String(body.message || body.detail || "");
    const found = text.match(/RANGE_(REQUIRED|TOO_WIDE|INVALID)/);
    if (found) return found[0];
    return String(status);
  }

  async function request(method, path, payload) {
    if (mockEnabled()) return window.OntologyMock.handle(method, path, payload, { token, errorCode });
    const headers = { Accept: "application/json" };
    if (payload !== undefined) headers["Content-Type"] = "application/json";
    // 상대 경로(동일 출처) 요청에만 토큰을 붙인다.
    if (token && path.startsWith("/")) headers.Authorization = "Bearer " + token;
    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        credentials: "same-origin",
        body: payload === undefined ? undefined : JSON.stringify(payload),
      });
    } catch (error) {
      throw new ApiError(0, "NETWORK", "서버에 연결할 수 없습니다", {});
    }
    let body = {};
    try {
      body = await response.json();
    } catch (error) {
      body = {};
    }
    if (!response.ok) {
      const message = typeof body.message === "string" ? body.message
        : typeof body.detail === "string" ? body.detail : "";
      throw new ApiError(response.status, errorCode(body, response.status), message, body);
    }
    return Object.prototype.hasOwnProperty.call(body, "data") ? body.data : body;
  }

  function mockEnabled() {
    // 실제 서버 화면에서 가짜 응답으로 오인하지 않도록 루프백 주소에서만 허용한다.
    const loopback = ["127.0.0.1", "localhost", "[::1]", "::1"].includes(location.hostname);
    return loopback && new URLSearchParams(location.search).get("mock") === "1" && !!window.OntologyMock;
  }

  // 쓰기 결과: 인증 on은 pending 변경, 인증 off는 applied(같은 changeId, revision 기록)
  function normalizeWrite(data) {
    const value = data || {};
    const status = String(value.status || "").toLowerCase();
    const result = value.result || value.applied || {};
    return {
      state: status === "pending" ? "pending" : status === "applied" ? "applied" : "unknown",
      changeId: value.changeId || null,
      revision: result.revision || (result.objectType && result.objectType.revision) || null,
      raw: value,
    };
  }

  function writeTool(tool, body) {
    return request("POST", PATH.metadata(tool), body).then(normalizeWrite);
  }

  // 트리플 목록·건수 공통 조건. 빈 값은 보내지 않는다(서버가 빈 문자열을 조건으로 보지 않게).
  function tripleParams(filter) {
    const params = new URLSearchParams();
    for (const key of ["view", "origin", "kind", "subject", "predicate", "object", "sourceId", "limit", "offset"]) {
      if (filter[key] !== undefined && filter[key] !== "" && filter[key] !== null) params.set(key, String(filter[key]));
    }
    return params.toString();
  }

  const api = {
    FIELD,
    RANGE_CODES,
    ApiError,
    setToken,
    hasToken,
    isMock: mockEnabled,

    rdfSources: (offset = 0, query = "") => request("GET", "/api/ontology/rdf/sources?limit=20&offset=" + offset + "&query=" + encodeURIComponent(query)),
    rdfRegisterSource: (payload) => request("POST", "/api/ontology/rdf/sources", payload),
    rdfSnapshot: () => request("POST", "/api/ontology/rdf/inference", {}),
    rdfVocabulary: (filter = {}) => {
      const params = new URLSearchParams();
      for (const key of ["kind", "origin", "query", "iri", "limit", "offset"]) if (filter[key] !== undefined && filter[key] !== "" && filter[key] !== null) params.set(key, String(filter[key]));
      return request("GET", "/api/ontology/rdf/vocabulary" + (params.toString() ? "?" + params.toString() : ""));
    },
    // AGENT-400: 어휘 상세·위치별 사용 수·원본 없음, 트리플 목록(서버 페이징)·건수(누를 때만).
    rdfVocabularyTerm: (iri) => request("GET", "/api/ontology/rdf/vocabulary/term?iri=" + encodeURIComponent(iri)),
    rdfVocabularyUsage: (iri) => request("GET", "/api/ontology/rdf/vocabulary/term/usage?iri=" + encodeURIComponent(iri)),
    rdfDangling: () => request("GET", "/api/ontology/rdf/dangling"),
    rdfTriples: (filter = {}) => request("GET", "/api/ontology/rdf/triples?" + tripleParams(filter)),
    rdfTripleCount: (filter = {}) => request("GET", "/api/ontology/rdf/triples/count?" + tripleParams(filter)),
    rdfPropose: (payload) => request("POST", "/api/ontology/rdf/proposals", payload),
    // 정의서(RDF 변경 묶음): 목록·상세·생성·항목 저장·검토 요청·이력, 행 이력. 승인·반려는 변경 검토 경로.
    rdfDefinitions: ({ status, offset, limit } = {}) => {
      const params = new URLSearchParams({ limit: String(limit || 20), offset: String(offset || 0) });
      if (status) params.set("status", status);
      return request("GET", "/api/ontology/rdf/definitions?" + params.toString());
    },
    rdfDefinition: (id) => request("GET", "/api/ontology/rdf/definitions/" + encodeURIComponent(id)),
    rdfDefinitionCreate: (payload) => request("POST", "/api/ontology/rdf/definitions", payload),
    rdfDefinitionSave: (id, payload) => request("PUT", "/api/ontology/rdf/definitions/" + encodeURIComponent(id) + "/items", payload),
    rdfDefinitionReview: (id, payload) => request("POST", "/api/ontology/rdf/definitions/" + encodeURIComponent(id) + "/review", payload),
    rdfDefinitionRevisions: (id, offset = 0) => request("GET", "/api/ontology/rdf/definitions/" + encodeURIComponent(id) + "/revisions?limit=20&offset=" + offset),
    rdfDeletedTriples: (offset = 0) => request("GET", "/api/ontology/rdf/triples/deleted?limit=50&offset=" + offset),
    rdfTripleHistory: (tripleId, offset = 0) => request("GET", "/api/ontology/rdf/triples/" + encodeURIComponent(tripleId) + "/history?limit=50&offset=" + offset),
    changesList: (offset = 0, status = "", operation = "") => request("GET", "/api/ontology/changes?limit=20&offset=" + offset + (status ? "&status=" + encodeURIComponent(status) : "") + (operation ? "&operation=" + encodeURIComponent(operation) : "")),
    changeRead: (id) => request("GET", "/api/ontology/changes/" + encodeURIComponent(id)),
    // 결정 경로는 서버 기록용이다(권한 판단에 쓰지 않음).
    changeDecide: (id, action, payload) => request("POST", "/api/ontology/changes/" + encodeURIComponent(id) + "/" + action, { ...payload, channel: "admin_screen" }),
    // CQ(역량 질문): 목록·읽기·등록·사람 확인. 재현 방법 저장은 에이전트(MCP) 몫이라 화면은 쓰지 않는다.
    cqList: ({ status, q, offset, limit }) => {
      const params = new URLSearchParams({ limit: String(limit || 20), offset: String(offset || 0) });
      if (status) params.append("status", status);
      if (q) params.set("q", q);
      return request("GET", "/api/ontology/questions/methods?" + params.toString());
    },
    cqMethod: (id) => request("GET", "/api/ontology/questions/" + encodeURIComponent(id) + "/method"),
    cqExamples: (id, offset, limit, methodId) =>
      request("GET", "/api/ontology/questions/" + encodeURIComponent(id) + "/examples?limit=" + limit + "&offset=" + offset
        + (methodId ? "&methodId=" + encodeURIComponent(methodId) : "")),
    cqMethodVersions: (id, offset, limit) =>
      request("GET", "/api/ontology/questions/" + encodeURIComponent(id) + "/method/versions?limit=" + limit + "&offset=" + offset),
    cqMethodVersion: (id, methodId) =>
      request("GET", "/api/ontology/questions/" + encodeURIComponent(id) + "/method/versions/" + encodeURIComponent(methodId)),
    cqHistory: (id) => request("GET", "/api/ontology/questions/" + encodeURIComponent(id) + "/history?limit=20"),
    cqRegister: (payload) => request("POST", "/api/ontology/questions/register", payload),
    cqConfirm: (id, methodRevision) =>
      request("POST", "/api/ontology/questions/" + encodeURIComponent(id) + "/confirm", { expectedMethodRevision: methodRevision }),
    health: () => request("GET", PATH.health),
    ready: () => request("GET", PATH.ready),
    connections: () => request("GET", PATH.connections),
    // 접속 정보(config)는 저장 요청에만 싣고 응답·URL·저장소에 남기지 않는다. id가 없으면 등록, 있으면 수정.
    connectionSave: (id, body) => request(id ? "PUT" : "POST", id ? PATH.connections + "/" + encodeURIComponent(id) : PATH.connections, body),
    connectionDelete: (id) => request("DELETE", PATH.connections + "/" + encodeURIComponent(id)),

    listTypes: (includeHidden) =>
      request("POST", PATH.metadata("list_ontology_types"), { [FIELD.includeHidden]: !!includeHidden }),
    // 관리 화면은 숨김 속성도 다시 켤 수 있어야 하므로 상세는 항상 숨김 포함으로 읽는다.
    typeDetail: (typeId) =>
      request("POST", PATH.metadata("get_ontology_type"), {
        objectTypeId: typeId,
        [FIELD.includeHidden]: true,
      }),
    sourceTables: (connection, schema, query, limit) =>
      request("POST", PATH.metadata("list_ontology_source_tables"), {
        connection, ...(schema ? { schema } : {}), ...(query ? { query } : {}), limit: limit || 100,
      }),
    sourceColumns: (connection, schema, table) =>
      request("POST", PATH.metadata("list_ontology_source_columns"), { connection, schema, table }),
    revision: (typeId, revision) =>
      request("POST", PATH.metadata("get_ontology_revision"), { objectTypeId: typeId, revision }),
    revisions: (typeId, limit) =>
      request("POST", PATH.metadata("list_ontology_revisions"), { objectTypeId: typeId, limit: limit || 10 }),

    createType: (payload) => writeTool("create_ontology_type", payload),
    updateType: (typeId, revision, changes, reason) =>
      writeTool("update_ontology_type", { objectTypeId: typeId, expectedRevision: revision, changes, reason: reason || "" }),
    createProperty: (typeId, revision, property, reason) =>
      writeTool("create_ontology_property", { objectTypeId: typeId, expectedRevision: revision, property, reason: reason || "" }),
    updateProperty: (typeId, propertyId, revision, changes, reason) =>
      writeTool("update_ontology_property", {
        objectTypeId: typeId, propertyId, expectedRevision: revision, changes, reason: reason || "",
      }),
    deleteProperty: (typeId, propertyId, revision, reason) =>
      writeTool("delete_ontology_property", { objectTypeId: typeId, propertyId, expectedRevision: revision, reason: reason || "" }),

    // 관계는 source 타입(typeId)에 속하고 revision도 source 타입 기준이다.
    createLink: (typeId, revision, link, reason) =>
      writeTool("create_ontology_link", { objectTypeId: typeId, expectedRevision: revision, link, reason: reason || "" }),
    updateLink: (typeId, linkId, revision, changes, reason) =>
      writeTool("update_ontology_link", {
        objectTypeId: typeId, linkId, expectedRevision: revision, changes, reason: reason || "",
      }),
    deleteLink: (typeId, linkId, revision, reason) =>
      writeTool("delete_ontology_link", { objectTypeId: typeId, linkId, expectedRevision: revision, reason: reason || "" }),

    setTypeVisible: (typeId, revision, visible) =>
      writeTool("set_ontology_visibility", {
        objectTypeId: typeId, visible, expectedRevision: revision, reason: visible ? "타입 표시" : "타입 숨김",
      }),
    setPropertyVisible: (typeId, propertyId, revision, visible) =>
      writeTool("set_ontology_visibility", {
        objectTypeId: typeId, propertyId, visible, expectedRevision: revision, reason: visible ? "속성 표시" : "속성 숨김",
      }),
    // 세 값이 제약 전체 상태다. null은 해제를 뜻한다(maxHops null은 1홉).
    // guide는 서버가 생략 시 유지하므로 화면이 바꿀 때만(undefined가 아닐 때) 보낸다.
    setConstraint: (typeId, revision, constraint, reason) =>
      writeTool("set_ontology_query_constraint", {
        objectTypeId: typeId,
        expectedRevision: revision,
        rangePropertyId: constraint.rangePropertyId,
        maxRangeDays: constraint.maxRangeDays,
        maxHops: constraint.maxHops,
        ...(constraint.guide === undefined ? {} : { guide: constraint.guide }),
        // 범위 조건 상태. null은 저장 상태를 지워 범위 속성 유무로 정하게 한다.
        ...(constraint.rangeCondition === undefined ? {} : { rangeCondition: constraint.rangeCondition }),
        reason: reason || "",
      }),

    // 키(PK) 값 하나로 한 건을 읽는다. 서버는 이 경로에 조회 범위 제약을 적용하지 않는다.
    instance: (apiName, id) =>
      request("GET", "/api/ontology/instances/" + encodeURIComponent(apiName) + "?instanceId=" + encodeURIComponent(id) + "&hops=0"),
    queryObjects: (apiName, filters, limit, offset = 0) =>
      request("POST", PATH.query(apiName), { filters, limit, offset }),
  };

  window.OntologyApi = api;
})();
