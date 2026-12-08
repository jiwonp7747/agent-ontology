/*
 * ?mock=1 전용 메모리 서버. 백엔드 없이 화면 흐름(검토 대기·충돌·범위 오류)을 확인한다.
 * &auth=on 이면 인증 사용 모드(쓰기 결과가 검토 대기)를 흉내 낸다. 실제 서버 계약의 근거가 아니다.
 */
(function () {
  "use strict";

  const params = new URLSearchParams(location.search);
  const AUTH_ON = params.get("auth") === "on";
  const RDF_MODE = params.get("rdfApproval") === "immediate" ? "immediate" : "manual";
  const READY = params.get("ready") !== "down";
  // 연결 쓰기 실패 재현: connKey=missing|invalid(암호화 키), connDeny=1(승인 권한 없음)
  const CONN_KEY = params.get("connKey");
  const CONN_DENY = params.get("connDeny") === "1";

  let seq = 100;
  const uid = (prefix) => prefix + "-" + (++seq).toString(16).padStart(4, "0");

  const connections = [
    { id: "c-sales", apiName: "SALES_ORACLE", name: "판매 운영 DB", dbType: "oracle" },
    { id: "c-dw", apiName: "SALES_DW", name: "판매 분석 DW", dbType: "sqream" },
  ];

  const p = (id, typeId, apiName, name, dataType, column, extra) => Object.assign({
    id, objectTypeId: typeId, apiName, name, dataType, datasourceColumn: column,
    required: false, isTitle: false, isPrimaryKey: false, isVisible: true, isDeleted: false, description: null,
  }, extra || {});

  const types = [
    {
      id: "t-event", apiName: "ShipmentEvent", name: "배송 이벤트",
      description: "배송 중 생긴 상태 변경 이벤트. 하루 수십만 건이 쌓여 기간 없이 조회하면 위험하다.",
      datasourceConnectionId: "c-dw", datasourceSchema: "LOGI", datasourceTable: "SHIPMENT_EVENT_HIST",
      revision: 4, isVisible: true, isDeleted: false,
      queryRangePropertyId: "p-ev-time", queryMaxRangeDays: 7,
    },
    {
      id: "t-cust", apiName: "Customer", name: "고객",
      description: "지역별 고객 마스터.",
      datasourceConnectionId: "c-sales", datasourceSchema: "SALES", datasourceTable: "CUSTOMER_MASTER",
      revision: 2, isVisible: true, isDeleted: false,
      queryRangePropertyId: null, queryMaxRangeDays: null,
    },
    {
      id: "t-order", apiName: "Order", name: "주문",
      description: "주문 단위.",
      datasourceConnectionId: "c-sales", datasourceSchema: "SALES", datasourceTable: "ORDER_STATUS",
      revision: 7, isVisible: true, isDeleted: false,
      queryRangePropertyId: "p-order-created", queryMaxRangeDays: 31,
    },
    {
      id: "t-payraw", apiName: "PaymentLogRaw", name: "결제 원시 로그",
      description: "결제 대행사 원시 응답. 에이전트에는 노출하지 않는다.",
      datasourceConnectionId: "c-dw", datasourceSchema: "PAY", datasourceTable: "PAYMENT_LOG_RAW",
      revision: 3, isVisible: false, isDeleted: false,
      queryRangePropertyId: null, queryMaxRangeDays: null,
    },
    {
      id: "t-line", apiName: "OrderLine", name: "주문 품목",
      description: "주문별 품목 행. PK가 두 개(orderId, lineNo)인 복합 키 타입.",
      datasourceConnectionId: "c-sales", datasourceSchema: "SALES", datasourceTable: "ORDER_LINE",
      revision: 1, isVisible: true, isDeleted: false,
      queryRangePropertyId: null, queryMaxRangeDays: null,
    },
  ];

  const properties = [
    p("p-ev-id", "t-event", "eventId", "이벤트 ID", "string", "EVENT_ID", { required: true, isPrimaryKey: true }),
    p("p-ev-name", "t-event", "eventName", "이벤트명", "string", "EVENT_NAME", { required: true, isTitle: true }),
    p("p-ev-cust", "t-event", "customerId", "고객 ID", "string", "CUST_ID", { required: true }),
    p("p-ev-time", "t-event", "eventTime", "발생 시각", "datetime", "EVENT_DTTM", { required: true }),
    p("p-ev-sev", "t-event", "severity", "심각도", "integer", "SEVERITY_LVL"),
    p("p-ev-val", "t-event", "shippedQty", "출고 수량", "decimal", "SHIP_QTY"),
    p("p-ev-ack", "t-event", "acknowledged", "확인 여부", "boolean", "ACK_YN"),
    p("p-ev-memo", "t-event", "staffMemo", "담당자 메모(내부)", "string", "STAFF_MEMO_TXT", { isVisible: false }),
    p("p-ev-day", "t-event", "workDate", "작업일", "date", "WORK_YMD"),
    p("p-cust-id", "t-cust", "customerId", "고객 ID", "string", "CUST_ID", { required: true, isPrimaryKey: true }),
    p("p-cust-name", "t-cust", "customerName", "고객명", "string", "CUST_NM", { required: true, isTitle: true }),
    p("p-cust-region", "t-cust", "regionCode", "지역", "string", "REGION_CD"),
    p("p-cust-joined", "t-cust", "joinedDate", "가입일", "date", "JOIN_YMD"),
    p("p-order-id", "t-order", "orderId", "주문 ID", "string", "ORDER_ID", { required: true, isPrimaryKey: true }),
    p("p-order-name", "t-order", "orderName", "주문명", "string", "ORDER_NM", { required: true, isTitle: true }),
    p("p-order-created", "t-order", "createdDate", "생성일", "date", "CREATE_YMD", { required: true }),
    p("p-order-qty", "t-order", "quantity", "수량", "decimal", "QTY"),
    p("p-order-hold", "t-order", "isOnHold", "보류 여부", "boolean", "HOLD_YN"),
    p("p-line-order", "t-line", "orderId", "주문 ID", "string", "ORDER_ID", { required: true, isPrimaryKey: true }),
    p("p-line-no", "t-line", "lineNo", "품목 번호", "integer", "LINE_NO", { required: true, isPrimaryKey: true }),
    p("p-line-name", "t-line", "productName", "상품명", "string", "PRODUCT_NM", { required: true, isTitle: true }),
    p("p-pay-id", "t-payraw", "paymentId", "결제 ID", "string", "PAYMENT_ID", { required: true, isPrimaryKey: true }),
    p("p-pay-code", "t-payraw", "approvalCode", "승인 코드", "string", "APPROVAL_CD", { required: true, isTitle: true }),
    p("p-pay-time", "t-payraw", "loggedAt", "기록 시각", "datetime", "LOG_DTTM"),
  ];

  const links = [
    {
      id: "l-ev-cust", apiName: "eventCustomer", name: "이벤트 고객", cardinality: "many_to_one",
      inverseApiName: "events", inverseName: "배송 이벤트 목록", description: "이벤트의 고객.",
      sourceTypeId: "t-event", targetTypeId: "t-cust", viaPropertyId: "p-ev-cust",
    },
  ];

  const revisions = {};
  const changes = [];
  const now = () => new Date().toISOString();
  types.forEach((t) => {
    revisions[t.id] = [];
    for (let r = 1; r <= t.revision; r += 1) {
      revisions[t.id].push({
        objectTypeId: t.id, revision: r, operation: r === 1 ? "create_type" : "update_type",
        actor: r % 2 ? "ops.kim" : "auth-disabled", reason: r === 1 ? "최초 등록" : "속성 정리",
        restoredFromRevision: null,
        createdAt: new Date(Date.now() - (t.revision - r) * 86400000 * 3).toISOString(),
      });
    }
  });

  class MockError extends Error {
    constructor(status, body) {
      super(body.message || "");
      this.status = status;
      this.body = body;
    }
  }

  // 서버 오류 형식: {code, message} 또는 구조화 사유가 있으면 {code, message, data: {reason, ...}}
  const fail = (status, message, data) => {
    throw new MockError(status, data ? { code: status, message, data } : { code: status, message });
  };
  const clone = (v) => JSON.parse(JSON.stringify(v));
  const typeById = (id) => types.find((t) => t.id === id) || fail(404, "온톨로지 타입을 찾을 수 없습니다");
  const propsOf = (id) => properties.filter((x) => x.objectTypeId === id && !x.isDeleted);

  function detail(id) {
    const t = typeById(id);
    const rel = links.filter((l) => !l.isDeleted && (l.sourceTypeId === id || l.targetTypeId === id)).map((l) => {
      const s = typeById(l.sourceTypeId);
      const g = typeById(l.targetTypeId);
      const via = properties.find((x) => x.id === l.viaPropertyId);
      const pairs = (l.viaKeys || []).map((k) => {
        const v = properties.find((x) => x.id === k.via);
        const g2 = properties.find((x) => x.id === k.target);
        return { viaPropertyId: k.via, viaPropertyApiName: v.apiName, sourceColumn: v.datasourceColumn,
          targetPropertyId: k.target, targetPropertyApiName: g2.apiName, targetColumn: g2.datasourceColumn };
      });
      return Object.assign({}, l, pairs.length ? { joinKeys: pairs } : {}, {
        sourceTypeApiName: s.apiName, sourceTypeName: s.name,
        targetTypeApiName: g.apiName, targetTypeName: g.name,
        viaPropertyApiName: via ? via.apiName : null,
      });
    });
    return { objectType: clone(t), properties: clone(propsOf(id)), links: clone(rel) };
  }

  function lockReason(t, prop) {
    if (prop.isPrimaryKey) return "PK";
    if (prop.isTitle) return "제목";
    if (t.queryRangePropertyId === prop.id) return "조회 범위";
    if (links.some((l) => !l.isDeleted && l.viaPropertyId === prop.id)) return "관계 연결";
    return null;
  }

  function validate(t) {
    const range = t.queryRangePropertyId;
    if (range) {
      const prop = propsOf(t.id).find((x) => x.id === range);
      if (!prop) fail(422, "조회 범위 속성은 같은 타입의 삭제되지 않은 속성이어야 합니다");
      if (!["date", "datetime"].includes(prop.dataType)) fail(422, "조회 범위 속성은 date 또는 datetime이어야 합니다");
      if (!prop.isVisible) fail(422, "숨김 속성은 조회 범위 속성으로 지정할 수 없습니다");
      if (!t.queryMaxRangeDays) fail(422, "조회 범위 속성을 지정하면 최대 일수가 필요합니다");
    } else if (t.queryMaxRangeDays) {
      fail(422, "최대 일수만 지정할 수 없습니다. 조회 범위 속성을 함께 지정하세요");
    }
    if (t.queryMaxRangeDays != null && (t.queryMaxRangeDays < 1 || t.queryMaxRangeDays > 3660)) {
      fail(422, "최대 일수는 1~3660 사이여야 합니다");
    }
    if (t.queryMaxHops != null && ![0, 1].includes(t.queryMaxHops)) fail(422, "관계 홉 수는 0 또는 1이어야 합니다");
  }

  // 인증 on이면 검토 대기, off면 즉시 반영 + revision(계획 §3.4)
  function stage(operation, targetId, apply) {
    const change = { changeId: crypto.randomUUID ? crypto.randomUUID() : uid("chg"), operation, targetId, createdAt: now() };
    if (AUTH_ON) {
      change.status = "pending";
      changes.push(change);
      return change;
    }
    const result = apply();
    change.status = "applied";
    change.result = result;
    changes.push(change);
    return change;
  }

  function bump(t, operation, reason) {
    t.revision += 1;
    revisions[t.id].push({
      objectTypeId: t.id, revision: t.revision, operation, actor: "auth-disabled",
      reason: reason || "", restoredFromRevision: null, createdAt: now(),
    });
    return { objectType: clone(t) };
  }

  function checkRevision(t, expected) {
    if (t.revision !== expected) fail(409, "기준 revision이 다릅니다", { reason: "REVISION_CONFLICT", latestRevision: t.revision });
  }

  const tools = {
    list_ontology_types(body) {
      return clone(types.filter((t) => !t.isDeleted && (body.includeHidden || t.isVisible))).map((t) => { delete t.queryGuide; return t; });
    },
    get_ontology_type(body) {
      return detail(body.objectTypeId);
    },
    list_ontology_source_tables(body) {
      const all = { SALES: [["CUSTOMER", "table", 4200], ["ORDER_HIST", "table", 9800000], ["V_CUSTOMER", "view", null]], LOGI: [["SHIPMENT", "table", 120]] };
      if (!body.schema) return { connection: { id: "sales", apiName: "SALES_ORACLE", dbType: "oracle" }, schemas: Object.keys(all).map((name) => ({ name, tableCount: all[name].length })), truncated: false };
      const rows = (all[body.schema] || []).filter((t) => !body.query || t[0].includes(String(body.query).toUpperCase()));
      return { connection: { id: "sales", apiName: "SALES_ORACLE", dbType: "oracle" }, schema: body.schema, truncated: false,
        tables: rows.map(([name, kind, n]) => Object.assign({ name, kind }, n === null ? {} : { rowCountEstimate: n })) };
    },
    list_ontology_source_columns(body) {
      const cols = [["ORDER_ID", "VARCHAR2", "string", 1], ["LINE_NO", "NUMBER", "integer", 2], ["NAME", "VARCHAR2", "string", null], ["ORDERED_AT", "DATE", "datetime", null], ["RAW", "BLOB", null, null]];
      return { connection: { id: "sales", apiName: "SALES_ORACLE", dbType: "oracle" }, schema: body.schema, table: body.table, truncated: false,
        columns: cols.map(([name, sourceType, suggestedDataType, pk], i) => ({ position: i + 1, name, sourceType, nullable: pk === null, isPrimaryKey: pk !== null, suggestedDataType,
          ...(suggestedDataType ? {} : { note: "표에 없는 자료형이다. 추측하지 말고 등록에서 빼고 자료형 확인 필요로 알린다" }) })),
        primaryKey: ["ORDER_ID", "LINE_NO"], compositePrimaryKey: true };
    },
    get_ontology_revision(body) {
      // mock은 revision별 snapshot을 보관하지 않아 현재 상세에서 revision 번호만 바꿔 돌려준다(화면 확인용).
      const d = detail(body.objectTypeId);
      d.objectType.revision = body.revision;
      return { objectType: d.objectType, properties: d.properties, links: d.links || [] };
    },
    list_ontology_revisions(body) {
      typeById(body.objectTypeId);
      const items = revisions[body.objectTypeId].slice().reverse();
      const limit = body.limit || 10;
      return { items: clone(items.slice(0, limit)), hasMore: items.length > limit, limit, offset: 0 };
    },
    create_ontology_type(body) {
      if (!/^[A-Za-z_][A-Za-z0-9_$#]*$/.test(body.apiName || "")) fail(422, "입력 항목을 확인해 주세요");
      if (types.some((t) => t.apiName === body.apiName)) fail(409, "같은 api_name의 타입은 삭제 후에도 재사용할 수 없습니다");
      const props = body.properties || [];
      if (props.filter((x) => x.isPrimaryKey).length < 1) fail(422, "PK 속성은 1개 이상이 필요합니다");
      if (props.filter((x) => x.isTitle).length !== 1) fail(422, "제목 속성이 정확히 1개 필요합니다");
      return stage("create_type", null, () => {
        const t = {
          id: uid("t"), apiName: body.apiName, name: body.name, description: body.description || "",
          datasourceConnectionId: body.datasourceConnectionId, datasourceSchema: body.datasourceSchema,
          datasourceTable: body.datasourceTable, revision: 0, isVisible: true, isDeleted: false,
          queryRangePropertyId: null, queryMaxRangeDays: null,
        };
        types.push(t);
        revisions[t.id] = [];
        props.forEach((x) => properties.push(p(uid("p"), t.id, x.apiName, x.name, x.dataType, x.datasourceColumn, x)));
        return bump(t, "create_type", "최초 등록");
      });
    },
    update_ontology_type(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const next = Object.assign({}, t, body.changes);
      validate(next);
      return stage("update_type", t.id, () => {
        Object.assign(t, body.changes);
        return bump(t, "update_type", body.reason);
      });
    },
    create_ontology_property(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const x = body.property || {};
      if (propsOf(t.id).some((y) => y.apiName === x.apiName)) fail(409, "같은 apiName의 속성이 이미 있습니다");
      return stage("create_property", t.id, () => {
        properties.push(p(uid("p"), t.id, x.apiName, x.name, x.dataType, x.datasourceColumn, { required: !!x.required, description: x.description || null }));
        return bump(t, "create_property", body.reason);
      });
    },
    update_ontology_property(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const prop = propsOf(t.id).find((x) => x.id === body.propertyId) || fail(404, "속성을 찾을 수 없습니다");
      const c = body.changes || {};
      if (c.isVisible === false) {
        const reason = lockReason(t, prop);
        if (reason) fail(422, reason + " 속성은 숨길 수 없습니다");
      }
      if (c.dataType && t.queryRangePropertyId === prop.id && !["date", "datetime"].includes(c.dataType)) {
        fail(422, "조회 범위 속성의 타입은 date 또는 datetime이어야 합니다. 제약을 먼저 해제하세요");
      }
      return stage("update_property", t.id, () => {
        Object.assign(prop, c);
        return bump(t, "update_property", body.reason);
      });
    },
    set_ontology_visibility(body) {
      if (!body.propertyId) {
        const t = typeById(body.objectTypeId);
        checkRevision(t, body.expectedRevision);
        return stage("set_ontology_visibility", t.id, () => {
          t.isVisible = body.visible;
          return bump(t, "update_type", body.reason);
        });
      }
      return tools.update_ontology_property({
        objectTypeId: body.objectTypeId, propertyId: body.propertyId, expectedRevision: body.expectedRevision,
        changes: { isVisible: body.visible }, reason: body.reason,
      });
    },
    // 세 값이 제약 전체 상태다. 생략·null은 해제.
    set_ontology_query_constraint(body) {
      return tools.update_ontology_type({
        objectTypeId: body.objectTypeId, expectedRevision: body.expectedRevision, reason: body.reason,
        changes: {
          queryRangePropertyId: body.rangePropertyId ?? null,
          queryMaxRangeDays: body.maxRangeDays ?? null,
          queryMaxHops: body.maxHops ?? null,
          // guide는 생략하면 유지, null이면 삭제
          ...("guide" in body ? { queryGuide: body.guide } : {}),
          ...("rangeCondition" in body ? { queryRangeCondition: body.rangeCondition } : {}),
        },
      });
    },
    create_ontology_link(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const x = body.link || {};
      const target = types.find((y) => y.id === x.targetTypeId && !y.isDeleted) || fail(422, "link " + x.apiName + "의 target_type이 없습니다");
      const pairs = (x.joinKeys || []).map((k) => ({ via: k.viaPropertyId, target: k.targetPropertyId }));
      if (pairs.length) {
        const family = (t0) => (["integer", "decimal"].includes(t0) ? "number" : t0);
        const targetPks = propsOf(target.id).filter((y) => y.isPrimaryKey);
        if (pairs.length !== targetPks.length || !targetPks.every((k) => pairs.some((q) => q.target === k.id))) fail(422, "link " + x.apiName + "의 join_keys는 대상 타입 PK 전체를 한 번씩 짝지어야 합니다");
        pairs.forEach((q) => {
          const v = propsOf(t.id).find((y) => y.id === q.via) || fail(422, "link " + x.apiName + "의 via_property는 source_type의 property여야 합니다");
          const k = targetPks.find((y) => y.id === q.target);
          if (family(v.dataType) !== family(k.dataType)) fail(422, "연결 속성 " + v.apiName + "과 대상 PK " + k.apiName + "의 data_type 계열이 같아야 합니다");
        });
        x.viaPropertyId = pairs[0].via;
      }
      const via = propsOf(t.id).find((y) => y.id === x.viaPropertyId) || fail(422, "link " + x.apiName + "의 via_property는 source_type의 property여야 합니다");
      if (!via.isVisible) fail(422, "PK·제목·조회 범위·관계 연결 속성은 숨길 수 없습니다");
      const pk = propsOf(target.id).find((y) => y.isPrimaryKey);
      const family = (t0) => (["integer", "decimal"].includes(t0) ? "number" : t0);
      if (!pairs.length && pk && family(pk.dataType) !== family(via.dataType)) fail(422, "연결 속성과 대상 타입 PK의 data_type 계열이 같아야 합니다(integer·decimal은 서로 허용)");
      if (links.some((l) => l.sourceTypeId === t.id && l.apiName === x.apiName)) fail(422, "같은 source_type에 중복 link api_name이 있습니다: " + x.apiName);
      if (links.some((l) => l.targetTypeId === target.id && l.inverseApiName === x.inverseApiName)) fail(422, "같은 target_type에 중복 inverse_api_name이 있습니다: " + x.inverseApiName);
      return stage("create_link", t.id, () => {
        links.push({
          id: uid("l"), apiName: x.apiName, name: x.name, inverseApiName: x.inverseApiName, inverseName: x.inverseName,
          sourceTypeId: t.id, targetTypeId: target.id, viaPropertyId: via.id, cardinality: x.cardinality,
          viaKeys: pairs.length ? pairs : null, description: x.description || null, isDeleted: false,
        });
        return bump(t, "create_link", body.reason);
      });
    },
    update_ontology_link(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const link = links.find((l) => l.id === body.linkId && l.sourceTypeId === t.id && !l.isDeleted) || fail(404, "관계를 찾을 수 없습니다");
      return stage("update_link", t.id, () => {
        Object.assign(link, body.changes || {});
        return bump(t, "update_link", body.reason);
      });
    },
    delete_ontology_link(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const link = links.find((l) => l.id === body.linkId && l.sourceTypeId === t.id && !l.isDeleted) || fail(404, "관계를 찾을 수 없습니다");
      return stage("delete_link", t.id, () => {
        link.isDeleted = true;
        return bump(t, "delete_link", body.reason);
      });
    },
    delete_ontology_property(body) {
      const t = typeById(body.objectTypeId);
      checkRevision(t, body.expectedRevision);
      const prop = propsOf(t.id).find((x) => x.id === body.propertyId) || fail(404, "속성을 찾을 수 없습니다");
      const reason = lockReason(t, prop);
      if (reason) fail(422, reason + " 속성은 삭제할 수 없습니다");
      return stage("delete_property", t.id, () => {
        prop.isDeleted = true;
        return bump(t, "delete_property", body.reason);
      });
    },
  };

  function parseDate(value) {
    const d = new Date(value);
    return isNaN(d.getTime()) ? null : d;
  }

  function query(apiName, body) {
    const t = types.find((x) => x.apiName === apiName && !x.isDeleted && x.isVisible);
    if (!t) fail(404, "온톨로지 타입을 찾을 수 없습니다");
    const props = propsOf(t.id).filter((x) => x.isVisible);
    const filters = body.filters || [];
    filters.forEach((f) => {
      if (!props.some((x) => x.apiName === f.property)) fail(422, "등록되지 않은 속성입니다: " + f.property);
    });
    if (t.queryRangePropertyId) {
      const range = props.find((x) => x.id === t.queryRangePropertyId);
      const on = filters.filter((f) => f.property === range.apiName);
      const lower = on.filter((f) => f.op === "gte" || f.op === "gt");
      const upper = on.filter((f) => f.op === "lte" || f.op === "lt");
      const eq = on.filter((f) => f.op === "eq");
      const sampleFrom = range.dataType === "date" ? "2026-01-01" : "2026-01-01T00:00:00";
      const sampleTo = range.dataType === "date" ? "2026-01-02" : "2026-01-02T00:00:00";
      const info = {
        rangeProperty: range.apiName, maxRangeDays: t.queryMaxRangeDays,
        example: { filters: [
          { property: range.apiName, op: "gte", value: sampleFrom },
          { property: range.apiName, op: "lt", value: sampleTo },
        ] },
      };
      const okPair = lower.length === 1 && upper.length === 1;
      if (!okPair && !(eq.length === 1 && on.length === 1)) {
        fail(422, range.apiName + " 범위 조건(하한·상한)이 필요합니다", Object.assign({ reason: "RANGE_REQUIRED" }, info));
      }
      if (okPair) {
        const from = parseDate(lower[0].value);
        const to = parseDate(upper[0].value);
        if (!from || !to) fail(422, "범위 값의 날짜 형식이 올바르지 않습니다");
        if (from > to) fail(422, "범위 하한이 상한보다 늦습니다", Object.assign({ reason: "RANGE_INVALID" }, info));
        // 서버와 같게 date의 lte는 그날을 포함해 하루를 더한다.
        const inclusive = range.dataType === "date" && upper[0].op === "lte" ? 86400000 : 0;
        if ((to - from + inclusive) / 86400000 > t.queryMaxRangeDays) {
          fail(422, "조회 기간이 최대 " + t.queryMaxRangeDays + "일을 넘습니다", Object.assign({ reason: "RANGE_TOO_WIDE" }, info));
        }
      }
    }
    const limit = body.limit || 50;
    const total = 137;
    const items = [];
    const offset = Math.max(0, Number(body.offset) || 0);
    const count = Math.max(0, Math.min(limit, total - offset));
    for (let i = offset; i < offset + count; i += 1) {
      const values = {};
      props.forEach((x, j) => {
        values[x.apiName] = sample(x, i, j);
      });
      const pk = props.find((x) => x.isPrimaryKey);
      const title = props.find((x) => x.isTitle);
      items.push({ typeApiName: t.apiName, id: String(values[pk.apiName]), title: values[title.apiName], properties: values });
    }
    const out = { items, limit, offset, hasMore: total > offset + limit };
    return out;
  }

  function sample(prop, i, j) {
    switch (prop.dataType) {
      case "integer": return (i * 7 + j) % 5;
      case "decimal": return Math.round(((i * 13.37 + j) % 100) * 1000) / 1000;
      case "boolean": return i % 3 === 0;
      case "date": return new Date(Date.now() - i * 86400000).toISOString().slice(0, 10);
      case "datetime": return new Date(Date.now() - i * 3600000).toISOString().slice(0, 19);
      default: return prop.isPrimaryKey ? "EV" + String(240000 + i) : prop.isTitle ? "STATUS-" + String(i % 9) + " 배송 출발" : prop.apiName.toUpperCase().slice(0, 6) + "_" + i;
    }
  }

  // RDF 행 모델: 행마다 tripleId·분류·출처(종류 포함), 행 이력, 정의서. 그래프 응답(추론·어휘)의 행에
  // tripleId가 있다(서버 F1). 화면은 tripleId가 없는 응답에서도 이력·대상 고르기를 끄고 버틴다.
  const XSD = "http://www.w3.org/2001/XMLSchema#";
  const RDFS_NS = "http://www.w3.org/2000/01/rdf-schema#";
  const OBJ = "https://ontology.local/object/";
  const AIP_NS = "https://ontology.local/vocab#";
  const rdfSources = [{ sourceId: "manual:demo", title: "RDF 데모", sourceType: "manual", sourceRef: "demo" }];
  const metaSource = (ref, title) => ({ sourceId: "metadata:" + ref, title, sourceType: "metadata", sourceRef: ref });
  // 지금 메타데이터에 있는 항목. 여기에 없는 metadata 출처는 "원본 없음"이다.
  const liveMetadata = new Set(["type:t-cust"]);
  let tripleSeq = 0;
  const tripleId = () => "00000000-0000-4000-9000-" + String(++tripleSeq).padStart(12, "0");
  const iri = (value) => ({ type: "iri", value });
  const lit = (value) => ({ type: "literal", value, datatype: XSD + "string" });
  const rdfTriples = [
    { tripleId: tripleId(), subject: iri("urn:demo:Customer"), predicate: iri(RDFS_NS + "label"), object: lit("고객"), kind: "data", origin: "extracted", sources: [clone(rdfSources[0])] },
    { tripleId: tripleId(), subject: iri("urn:demo:Party"), predicate: iri("http://www.w3.org/1999/02/22-rdf-syntax-ns#type"), object: iri("http://www.w3.org/2002/07/owl#Class"), kind: "vocabulary", origin: "extracted", sources: [clone(rdfSources[0])] },
    { tripleId: tripleId(), subject: iri(OBJ + "Customer"), predicate: iri(RDFS_NS + "subClassOf"), object: iri("urn:demo:Party"), kind: "vocabulary", origin: "extracted", sources: [clone(rdfSources[0])] },
    { tripleId: tripleId(), subject: iri(OBJ + "Customer"), predicate: iri(AIP_NS + "mappedTable"), object: iri(OBJ + "~ds/SALES_ORACLE/SALES/CUSTOMER_MASTER"), kind: "metadata", origin: "extracted", sources: [metaSource("type:t-cust", "메타데이터: 고객 타입")] },
    { tripleId: tripleId(), subject: iri(OBJ + "~prop/Customer/oldCode"), predicate: iri(AIP_NS + "mappedColumn"), object: iri(OBJ + "~ds/SALES_ORACLE/SALES/CUSTOMER_MASTER/OLD_CODE"), kind: "metadata", origin: "extracted", sources: [metaSource("property:demo-old-code", "메타데이터: 옛 코드 속성")] },
    { tripleId: tripleId(), subject: iri(OBJ + "~prop/Customer/oldCode"), predicate: iri(RDFS_NS + "label"), object: lit("옛 코드"), kind: "metadata", origin: "extracted", sources: [metaSource("property:demo-old-code", "메타데이터: 옛 코드 속성")] },
  ];
  const deletedTriples = [];
  let graphVersion = 1;
  // 메타데이터 변경마다 서버가 남기는 자동 반영 기록(사람 승인 없음, applied).
  const rdfChanges = [{ changeId: "00000000-0000-4000-a000-000000000001", operation: "rdf_metadata_sync", targetId: null, arguments: { metadataChangeId: "00000000-0000-4000-b000-000000000001" }, preview: null, digest: "d".repeat(64), status: "applied", approvalMode: "immediate", createUserId: "auth-disabled", createdAt: now(), result: { graphVersion: "1", assertedCount: 6, inferredCount: 0 } }];
  const rdfHistory = {};
  const rdfDefs = [];
  const rdfDefRevs = {};
  const tripleKey = (t) => JSON.stringify([typeof t.subject === "string" ? t.subject : t.subject.value, typeof t.predicate === "string" ? t.predicate : t.predicate.value, t.object]);
  function remember(row, action, extra) {
    const snapshot = { subject: row.subject, predicate: row.predicate, object: row.object, kind: row.kind, isDeleted: !!row.isDeleted, sources: row.sources.map((s) => ({ sourceId: s.sourceId, type: s.sourceType || "document", ref: s.sourceRef || null })) };
    (rdfHistory[row.tripleId] = rdfHistory[row.tripleId] || []).push({ histId: crypto.randomUUID(), tripleId: row.tripleId, graphVersion: String(graphVersion), action, snapshot: clone(snapshot), definitionId: null, changeId: null, createUserId: "auth-disabled", createdAt: now(), ...(extra || {}) });
  }
  rdfTriples.forEach((row) => remember(row, "baseline"));
  function sourceOf(sourceId, type, ref, title) {
    let source = rdfSources.find((r) => r.sourceId === sourceId);
    if (!source) { source = { sourceId, title: title || sourceId, sourceType: type, sourceRef: ref }; rdfSources.push(source); }
    return source;
  }
  function dropTriple(row, action, extra) {
    row.isDeleted = true;
    row.deletedVersion = graphVersion;
    rdfTriples.splice(rdfTriples.indexOf(row), 1);
    deletedTriples.push(row);
    remember(row, action, extra);
  }
  function applyRdf(row) {
    if (row.operation === "rdf_definition_apply") { applyDefinition(row); return; }
    if (row.arguments.expectedGraphVersion !== String(graphVersion)) fail(409, "기준 그래프 버전이 다릅니다", { reason: "RDF_GRAPH_STALE" });
    const args = row.arguments;
    graphVersion++;
    for (const t of args.remove) {
      const current = rdfTriples.find((r) => tripleKey(r) === tripleKey(t));
      if (!current) continue;
      current.sources = current.sources.filter((source) => source.sourceId !== args.sourceId);
      if (current.sources.length) remember(current, "source_remove", { changeId: row.changeId });
      else dropTriple(current, "remove", { changeId: row.changeId });
    }
    for (const t of args.add) {
      const source = rdfSources.find((r) => r.sourceId === args.sourceId);
      const current = rdfTriples.find((r) => tripleKey(r) === tripleKey(t));
      if (current) { if (!current.sources.some((r) => r.sourceId === source.sourceId)) { current.sources.push(clone(source)); remember(current, "source_add", { changeId: row.changeId }); } }
      else {
        const added = { ...clone(t), tripleId: tripleId(), subject: iri(t.subject), predicate: iri(t.predicate), kind: args.kind, origin: "extracted", sources: [clone(source)] };
        rdfTriples.push(added);
        remember(added, "add", { changeId: row.changeId });
      }
    }
    row.status = "applied";
    row.result = { graphVersion: String(graphVersion), assertedCount: rdfTriples.length, inferredCount: 0 };
  }

  // ── 정의서 ──
  const DEF_ID = /^\/api\/ontology\/rdf\/definitions\/([0-9a-f-]{36})(?:\/(items|review|revisions))?$/;
  const READONLY = "메타데이터 자동 행은 정의서로 수정·삭제할 수 없습니다. 메타데이터를 바꾸세요";
  const isMetadataRow = (row) => row.sources.some((s) => s.sourceType === "metadata");
  function defItems(items) {
    if (!Array.isArray(items)) fail(422, "items가 필요합니다");
    return items.map((item, index) => {
      const value = { itemId: crypto.randomUUID(), seqNo: index + 1, action: item.action, kind: item.kind || null, tripleId: item.tripleId || null, baseHash: null };
      if (!["add", "update", "remove", "remove_all"].includes(item.action)) fail(422, "action은 add·update·remove·remove_all입니다", { reason: "VALIDATION_ERROR", fieldIssues: [{ path: "body.items." + index + ".action" }] });
      if (item.action === "add" || item.action === "update") {
        if (!item.subject || !item.predicate || !item.object || !item.object.value) fail(422, "add·update는 subject·predicate·object가 필요합니다", { reason: "VALIDATION_ERROR", fieldIssues: [{ path: "body.items." + index }] });
        Object.assign(value, { subject: item.subject, predicate: item.predicate, object: clone(item.object) });
      }
      if (item.action === "add") { value.kind = value.kind || "data"; value.tripleId = null; return value; }
      const row = rdfTriples.find((r) => r.tripleId === item.tripleId);
      if (!row) fail(409, "대상 행이 없거나 이미 삭제되었습니다", { reason: "RDF_TRIPLE_NOT_FOUND" });
      value.baseHash = "b".repeat(64);
      value.kind = value.kind || (row.kind === "metadata" ? "data" : row.kind);
      return value;
    });
  }
  function defSnapshot(def) { return clone(def); }
  function defRevise(def, actor) {
    def.revision += 1;
    def.updatedAt = now();
    def.updateUserId = actor;
    rdfDefRevs[def.definitionId].push({ definitionId: def.definitionId, revision: def.revision, snapshot: defSnapshot(def), createUserId: actor, createdAt: now() });
  }
  function defSourceCheck(body) {
    if ((body.sourceType == null) !== (body.sourceRef == null)) fail(422, "sourceType과 sourceRef는 함께 지정합니다", { reason: "VALIDATION_ERROR" });
    if (body.sourceType != null && !["chat_session", "skill", "manual", "document"].includes(body.sourceType)) fail(422, "출처 종류가 올바르지 않습니다", { reason: "VALIDATION_ERROR" });
  }
  // 서버처럼 상세·생성·저장 응답에 복제 원본(copiedFrom)과, 반려된 정의서면 복제본 목록(copies)을 준다.
  function withCopyLinks(def) {
    const copies = def.status === "rejected" ? rdfDefs.filter((d) => d.copiedFrom === def.definitionId).map((d) => ({ definitionId: d.definitionId, title: d.title })) : [];
    return { ...clone(def), copiedFrom: def.copiedFrom || null, copies };
  }
  function defById(id) { return rdfDefs.find((d) => d.definitionId === id) || fail(404, "정의서를 찾을 수 없습니다", { reason: "DEFINITION_NOT_FOUND" }); }
  function applyDefinition(change) {
    const def = defById(change.targetId);
    // manual이거나 출처가 없으면 작성자로 기록한다(서버와 같음).
    const own = !def.sourceType || def.sourceType === "manual";
    const sourceId = own ? "manual:auth-disabled" : def.sourceType === "document" ? def.sourceRef : def.sourceType + ":" + def.sourceRef;
    // 서버처럼 바꾸기 전에 출처 연결 상태를 확인한다(실패하면 아무것도 반영하지 않음).
    // remove는 이 정의서 출처가 연결된 행만, add는 같은 사실에 이 출처가 아직 없을 때만 된다.
    const linked = (row) => !!row && row.sources.some((s) => s.sourceId === sourceId);
    for (const item of def.items) {
      const row = item.action === "add"
        ? rdfTriples.find((r) => tripleKey(r) === tripleKey({ subject: item.subject, predicate: item.predicate, object: item.object }))
        : rdfTriples.find((r) => r.tripleId === item.tripleId);
      if ((item.action === "add" && linked(row)) || (item.action === "remove" && row && !linked(row))) {
        fail(409, "출처 연결의 현재 상태가 다릅니다", { reason: "RDF_SOURCE_LINK_CONFLICT" });
      }
    }
    const source = sourceOf(sourceId, own ? "manual" : def.sourceType, own ? "auth-disabled" : def.sourceRef, def.title);
    graphVersion++;
    const extra = { definitionId: def.definitionId, changeId: change.changeId };
    for (const item of def.items) {
      if (item.action === "add") {
        const t = { subject: item.subject, predicate: item.predicate, object: item.object };
        const current = rdfTriples.find((r) => tripleKey(r) === tripleKey(t));
        // 서버처럼 승인된 추가 항목에 반영된 행 ID를 남긴다.
        if (current) { current.sources.push(clone(source)); item.tripleId = current.tripleId; remember(current, "source_add", extra); continue; }
        // 같은 내용의 삭제된 행은 같은 행 ID로 되살린다(서버 restore).
        const gone = deletedTriples.find((r) => tripleKey(r) === tripleKey(t));
        if (gone) {
          deletedTriples.splice(deletedTriples.indexOf(gone), 1);
          Object.assign(gone, { isDeleted: false, kind: item.kind, sources: [clone(source)] });
          rdfTriples.push(gone);
          item.tripleId = gone.tripleId;
          remember(gone, "restore", extra);
          continue;
        }
        const added = { tripleId: tripleId(), subject: iri(item.subject), predicate: iri(item.predicate), object: clone(item.object), kind: item.kind, origin: "extracted", sources: [clone(source)] };
        rdfTriples.push(added);
        item.tripleId = added.tripleId;
        remember(added, "add", extra);
        continue;
      }
      const row = rdfTriples.find((r) => r.tripleId === item.tripleId);
      if (!row) fail(409, "대상 행이 없거나 이미 삭제되었습니다", { reason: "RDF_TRIPLE_NOT_FOUND" });
      if (item.action === "update") {
        Object.assign(row, { subject: iri(item.subject), predicate: iri(item.predicate), object: clone(item.object) });
        if (!row.sources.some((s) => s.sourceId === source.sourceId)) row.sources.push(clone(source));
        remember(row, "update", extra);
      } else if (item.action === "remove") {
        row.sources = row.sources.filter((s) => s.sourceId !== source.sourceId);
        if (row.sources.length) remember(row, "source_remove", extra);
        else dropTriple(row, "remove", extra);
      } else {
        row.sources = [];
        dropTriple(row, "remove", extra);
      }
    }
    change.status = "applied";
    change.result = { graphVersion: String(graphVersion), assertedCount: rdfTriples.length, inferredCount: 0 };
    def.status = "approved";
    def.appliedGraphVersion = String(graphVersion);
    defRevise(def, "auth-disabled");
  }
  function definitionHandle(method, url, payload) {
    const offset = Number(url.searchParams.get("offset") || 0);
    const limit = Number(url.searchParams.get("limit") || 20);
    const deletedRows = () => deletedTriples.filter((r) => r.origin !== "inferred").slice().reverse()
      .map((r) => {
        // 서버처럼 삭제 전 마지막 이력 스냅샷의 출처를 준다.
        const before = (rdfHistory[r.tripleId] || []).filter((h) => !h.snapshot.isDeleted).slice(-1)[0];
        const sources = before ? before.snapshot.sources.map((s) => ({ sourceId: s.sourceId, sourceType: s.type || "document" })) : [];
        return { tripleId: r.tripleId, subject: r.subject, predicate: r.predicate, object: r.object, kind: r.kind, origin: "extracted", deleted: true, graphVersion: String(r.deletedVersion || graphVersion), sources };
      });
    if (url.pathname === "/api/ontology/rdf/triples/deleted") {
      const rows = deletedRows();
      return { items: clone(rows.slice(offset, offset + limit)), limit, offset, hasMore: rows.length > offset + limit, total: rows.length };
    }
    // 트리플 목록·건수(서버 GET /triples, /triples/count와 같은 조건): 주어·술어·목적어는 값 전체 정확 일치.
    if (url.pathname === "/api/ontology/rdf/triples" || url.pathname === "/api/ontology/rdf/triples/count") {
      const q = (key) => url.searchParams.get(key) || "";
      const view = q("view") || "current";
      const rows = (view === "deleted" ? deletedRows() : rdfTriples.map((r) => ({ ...r, deleted: false, graphVersion: String(graphVersion) })))
        .filter((r) => (!q("origin") || r.origin === q("origin")) && (!q("kind") || r.kind === q("kind"))
          && (!q("subject") || r.subject.value === q("subject")) && (!q("predicate") || r.predicate.value === q("predicate"))
          && (!q("object") || r.object.value === q("object")) && (!q("sourceId") || r.sources.some((x) => x.sourceId === q("sourceId"))));
      if (url.pathname.endsWith("/count")) return { count: rows.length, graphVersion: String(graphVersion) };
      const size = Number(q("limit") || 50);
      const result = { items: clone(rows.slice(offset, offset + size)), limit: size, offset, hasMore: rows.length > offset + size, graphVersion: String(graphVersion) };
      if (view === "deleted" || q("sourceId")) result.total = rows.length;
      return result;
    }
    const history = url.pathname.match(/^\/api\/ontology\/rdf\/triples\/([0-9a-f-]{36})\/history$/);
    if (history) {
      const rows = rdfHistory[history[1]];
      if (!rows) fail(404, "행을 찾을 수 없습니다", { reason: "RDF_TRIPLE_NOT_FOUND" });
      return { tripleId: history[1], items: clone(rows.slice(offset, offset + limit)), limit, offset, hasMore: rows.length > offset + limit };
    }
    if (url.pathname === "/api/ontology/rdf/definitions") {
      if (method === "POST") {
        const title = String(payload.title || "").trim();
        if (!title) fail(422, "제목이 필요합니다", { reason: "VALIDATION_ERROR", fieldIssues: [{ path: "body.title" }] });
        defSourceCheck(payload);
        const def = { definitionId: crypto.randomUUID(), title, status: "drafting", sourceType: payload.sourceType || null, sourceRef: payload.sourceRef || null, revision: 1, baseGraphVersion: null, appliedGraphVersion: null, changeId: null, createUserId: "auth-disabled", createdAt: now(), updateUserId: "auth-disabled", updatedAt: now(), items: defItems(payload.items || []) };
        if (payload.copiedFrom) {
          // 서버처럼 반려된 정의서만 복제 원본이 된다.
          const origin = defById(payload.copiedFrom);
          if (origin.status !== "rejected") fail(409, "반려된 정의서만 복제해 다시 쓸 수 있습니다", { reason: "DEFINITION_NOT_REJECTED" });
          def.copiedFrom = origin.definitionId;
        }
        rdfDefs.unshift(def);
        rdfDefRevs[def.definitionId] = [{ definitionId: def.definitionId, revision: 1, snapshot: defSnapshot(def), createUserId: "auth-disabled", createdAt: now() }];
        return withCopyLinks(def);
      }
      const status = url.searchParams.get("status");
      const rows = rdfDefs.filter((d) => !status || d.status === status).map(({ items, ...rest }) => rest);
      return { items: clone(rows.slice(offset, offset + limit)), limit, offset, hasMore: rows.length > offset + limit };
    }
    const one = url.pathname.match(DEF_ID);
    if (!one) return null;
    const def = defById(one[1]);
    if (!one[2]) return withCopyLinks(def);
    if (one[2] === "revisions") {
      const rows = rdfDefRevs[def.definitionId].slice().reverse();
      return { items: clone(rows.slice(offset, offset + limit)), limit, offset, hasMore: rows.length > offset + limit };
    }
    if (def.status !== "drafting") fail(409, "검토 요청·승인·반려 뒤에는 수정할 수 없습니다", { reason: "DEFINITION_NOT_DRAFTING" });
    if (payload.expectedRevision !== def.revision) fail(409, "최신 변경과 차이를 확인하세요", { reason: "REVISION_CONFLICT", latestRevision: def.revision });
    if (one[2] === "items") {
      const items = defItems(payload.items);
      if (payload.title !== undefined && payload.title !== null) {
        if (!String(payload.title).trim()) fail(422, "제목이 필요합니다", { reason: "VALIDATION_ERROR", fieldIssues: [{ path: "body.title" }] });
        def.title = String(payload.title).trim();
      }
      if ("sourceType" in payload || "sourceRef" in payload) { defSourceCheck(payload); def.sourceType = payload.sourceType || null; def.sourceRef = payload.sourceRef || null; }
      def.items = items;
      defRevise(def, "auth-disabled");
      return withCopyLinks(def);
    }
    // 검토 요청: 변경 목록에 rdf_definition_apply 항목을 만든다(승인·반려는 변경 검토 경로).
    const prior = rdfChanges.find((c) => c.requestId === payload.requestId);
    if (prior) return clone(prior);
    if (!def.items.length) fail(422, "변경할 트리플이 없습니다", { reason: "RDF_NO_CHANGE" });
    for (const item of def.items) {
      if (item.action === "add") continue;
      const row = rdfTriples.find((r) => r.tripleId === item.tripleId);
      if (!row) fail(409, "대상 행이 없거나 이미 삭제되었습니다", { reason: "RDF_TRIPLE_NOT_FOUND" });
      // 원본 없음 자동 행(출처 메타데이터가 모두 지워짐)은 remove_all로만 지울 수 있다.
      const orphan = item.action === "remove_all" && row.sources.filter((s) => s.sourceType === "metadata").every((s) => !liveMetadata.has(s.sourceRef));
      if (isMetadataRow(row) && !orphan) fail(422, READONLY, { reason: "RDF_METADATA_ROW_READONLY" });
    }
    const change = { changeId: crypto.randomUUID(), requestId: payload.requestId, targetId: def.definitionId, operation: "rdf_definition_apply", arguments: { definitionId: def.definitionId, definitionRevision: def.revision },
      preview: { definitionId: def.definitionId, definitionRevision: def.revision, title: def.title, sourceType: def.sourceType, sourceRef: def.sourceRef, currentGraphVersion: String(graphVersion), itemCount: def.items.length, items: clone(def.items), changesInferenceRules: def.items.some((i) => i.kind === "vocabulary") },
      digest: "c".repeat(64), status: "pending", approvalMode: RDF_MODE, createUserId: "auth-disabled", createdAt: now() };
    rdfChanges.unshift(change);
    def.status = "review";
    def.baseGraphVersion = String(graphVersion);
    def.changeId = change.changeId;
    defRevise(def, "auth-disabled");
    if (RDF_MODE === "immediate") applyRdf(change);
    return clone(change);
  }
  // 반려: 정의서를 rejected로 남긴다.
  function rejectRdf(row) {
    row.status = "rejected";
    if (row.operation !== "rdf_definition_apply") return;
    const def = defById(row.targetId);
    def.status = "rejected";
    defRevise(def, "auth-disabled");
  }
  // 원본 없음: metadata 출처의 식별자가 지금 메타데이터에 없다(서버 GET /rdf/dangling과 같은 모양).
  function danglingReferences() {
    const found = new Map();
    for (const row of rdfTriples) {
      for (const s of row.sources) {
        if (s.sourceType !== "metadata" || liveMetadata.has(s.sourceRef)) continue;
        const item = found.get(s.sourceId) || { sourceId: s.sourceId, sourceRef: s.sourceRef, kind: s.sourceRef.split(":", 1)[0], tripleCount: 0, iris: [] };
        item.tripleCount += 1;
        if (!item.iris.includes(row.subject.value)) item.iris.push(row.subject.value);
        found.set(s.sourceId, item);
      }
    }
    return [...found.values()];
  }
  function rdfHandle(method, path, payload) {
    const url = new URL(path, "http://localhost");
    const offset = Number(url.searchParams.get("offset") || 0);
    const page = (rows) => ({ items: clone(rows.slice(offset, offset + 20)), offset, limit: 20, hasMore: rows.length > offset + 20 });
    const definitionResult = definitionHandle(method, url, payload);
    if (definitionResult) return definitionResult;
    if (url.pathname === "/api/ontology/rdf/sources") {
      if (method === "POST") {
        const old = rdfSources.find((r) => r.requestId === payload.requestId);
        if (old) return { ...clone(old), created: false, similarSources: [] };
        const sourceId = payload.sourceId || (payload.namespace || "local") + ":" + crypto.randomUUID();
        if (rdfSources.some((r) => r.sourceId === sourceId)) fail(409, "출처 식별자가 이미 있습니다");
        const row = { sourceId, title: payload.title, requestId: payload.requestId, sourceType: "document" };
        const similarSources = rdfSources.filter((r) => r.title.includes(payload.title));
        rdfSources.push(row);
        return { sourceId, title: row.title, created: true, similarSources: clone(similarSources) };
      }
      // 서버처럼 메타데이터 자동 출처도 출처 목록에 있다(직접 트리플 수가 전체 보기와 맞게).
      const known = new Set(rdfSources.map((r) => r.sourceId));
      const automatic = [...new Map(rdfTriples.flatMap((t) => t.sources).filter((s) => !known.has(s.sourceId)).map((s) => [s.sourceId, s])).values()];
      return page(rdfSources.concat(automatic).filter((r) => r.title.includes(url.searchParams.get("query") || "")).map(({ sourceId, title, sourceType, sourceRef }) => ({ sourceId, title, sourceType: sourceType || "document", ...(sourceRef ? { sourceRef } : {}) })));
    }
    // 어휘 목록 데모(서버 AGENT-400 모양): 출처·사용 횟수는 목록에 없고, query는 이름·IRI 전체 정확 일치다.
    const AIP = "https://ontology.local/vocab#";
    const vocabulary = [
      { iri: AIP + "mappedTable", kind: "serverProperty", origin: "server", label: "mappedTable", altLabels: [], description: "타입 클래스 → 테이블" },
      { iri: OBJ + "Customer", kind: "class", origin: "table_type", label: "고객", altLabels: ["거래처"] },
      { iri: OBJ + "~ds/SALES_ORACLE/SALES/CUSTOMER_MASTER", kind: "table", origin: "table_mapping", label: "SALES.CUSTOMER_MASTER", altLabels: [] },
      { iri: "urn:demo:Party", kind: "class", origin: "user", label: "거래 당사자", altLabels: [] },
      { iri: OBJ + "~prop/Customer/customerId", kind: "property", origin: "table_mapping", label: "고객 ID", altLabels: [] },
    ];
    if (url.pathname === "/api/ontology/rdf/vocabulary") {
      const q = (url.searchParams.get("query") || "").trim();
      const exact = url.searchParams.get("iri") || "";
      const rows = vocabulary.filter((e) => (!exact || e.iri === exact) && (!url.searchParams.get("kind") || e.kind === url.searchParams.get("kind"))
        && (!url.searchParams.get("origin") || e.origin === url.searchParams.get("origin"))
        && (!q || e.iri === q || e.label === q || e.altLabels.includes(q)));
      const limit = Number(url.searchParams.get("limit") || 500);
      return { graphVersion: String(graphVersion), terms: clone(rows.slice(offset, offset + limit)), termTotal: rows.length, termLimit: limit, termOffset: offset };
    }
    if (url.pathname === "/api/ontology/rdf/vocabulary/term" || url.pathname === "/api/ontology/rdf/vocabulary/term/usage") {
      const target = url.searchParams.get("iri") || "";
      const live = rdfTriples;
      if (url.pathname.endsWith("/usage")) {
        return { graphVersion: String(graphVersion), iri: target, asSubject: live.filter((r) => r.subject.value === target).length,
          asPredicate: live.filter((r) => r.predicate.value === target).length, asObject: live.filter((r) => r.object.value === target).length };
      }
      const entry = vocabulary.find((e) => e.iri === target);
      const item = (r) => ({ tripleId: r.tripleId, subject: r.subject.value, predicate: r.predicate.value, object: clone(r.object), kind: r.kind, sources: clone(r.sources) });
      const own = live.filter((r) => r.subject.value === target);
      const values = (p) => own.filter((r) => r.predicate.value === p).map((r) => ({ value: r.object.value, ...item(r) }));
      const shown = [RDFS_NS + "label", RDFS_NS + "comment"];
      const result = { graphVersion: String(graphVersion), iri: target, declared: !!entry, label: entry ? entry.label : target.replace(/^.*[#/]/, ""),
        labels: values(RDFS_NS + "label"), altLabels: [], descriptions: values(RDFS_NS + "comment"), declarations: [],
        outgoing: own.filter((r) => !shown.includes(r.predicate.value)).map(item), incoming: live.filter((r) => r.object.value === target && r.predicate.value === RDFS_NS + "subClassOf").map(item),
        instances: [], predicateUses: live.filter((r) => r.predicate.value === target).slice(0, 10).map(item), truncated: { outgoing: false, incoming: false } };
      if (entry) Object.assign(result, { kind: entry.kind, origin: entry.origin });
      if (entry && entry.description) result.descriptions.push({ value: entry.description, kind: "server", sources: [] });
      if (target === OBJ + "Customer") result.typeClass = { iri: target, apiName: "Customer", name: "고객", source: "table_type", table: { iri: OBJ + "~ds/SALES_ORACLE/SALES/CUSTOMER_MASTER", datasource: "SALES_ORACLE", schema: "SALES", table: "CUSTOMER_MASTER" } };
      return result;
    }
    if (url.pathname === "/api/ontology/rdf/dangling") return { graphVersion: String(graphVersion), danglingReferences: danglingReferences(), legacyMappingSources: [] };
    if (url.pathname === "/api/ontology/rdf/inference") return { graphVersion: String(graphVersion), asserted: clone(rdfTriples), inferred: [], assertedCount: rdfTriples.length, inferredCount: 0, engine: "rdflib-owlrl-demo", profile: "rdfs", importsFollowed: false, omittedGeneralizedCount: 0 };
    if (url.pathname === "/api/ontology/rdf/proposals" && method === "POST") {
      const prior = rdfChanges.find((c) => c.requestId === payload.requestId);
      if (prior) return clone(prior);
      if (payload.expectedGraphVersion !== String(graphVersion)) fail(409, "기준 그래프 버전이 다릅니다", { reason: "RDF_GRAPH_STALE" });
      const source = rdfSources.find((r) => r.sourceId === payload.sourceId);
      if (!source) fail(422, "출처를 먼저 등록하세요", { reason: "RDF_SOURCE_NOT_FOUND" });
      const change = { changeId: crypto.randomUUID(), requestId: payload.requestId, targetId: payload.sourceId, operation: "rdf_propose", arguments: clone(payload), preview: { ...clone(payload), title: source.title, currentGraphVersion: String(graphVersion), newSource: !rdfTriples.some((r) => r.sources.some((v) => v.sourceId === source.sourceId)), similarSources: clone(rdfSources.filter((r) => r.sourceId !== source.sourceId && r.title.includes(source.title))), changesInferenceRules: payload.kind === "vocabulary" }, digest: "a".repeat(64), status: "pending", approvalMode: RDF_MODE, createdAt: new Date().toISOString() };
      rdfChanges.unshift(change);
      if (RDF_MODE === "immediate") applyRdf(change);
      return clone(change);
    }
    if (url.pathname === "/api/ontology/changes") {
      const status = url.searchParams.get("status");
      const operation = url.searchParams.get("operation");
      return page(rdfChanges.filter((c) => (!status || c.status === status) && (!operation || c.operation === operation)));
    }
    const decision = url.pathname.match(/^\/api\/ontology\/changes\/([^/]+)(?:\/(apply|reject))?$/);
    if (decision) {
      const row = rdfChanges.find((c) => c.changeId === decision[1]);
      if (!row) fail(404, "변경이 없습니다");
      if (decision[2]) {
        if (row.status !== "pending") fail(409, "이미 처리된 변경입니다", { reason: "CHANGE_TERMINAL" });
        if (payload.digest !== row.digest) fail(409, "미리보기 digest가 다릅니다", { reason: "CHANGE_DIGEST_CONFLICT" });
        if (decision[2] === "apply") applyRdf(row);
        else rejectRdf(row);
        // 서버처럼 결정 기록(사유 포함)을 변경에 남긴다.
        row.decision = { requestId: payload.requestId, actor: "auth-disabled", action: decision[2], reason: payload.reason, digest: payload.digest, channel: payload.channel };
      }
      return clone(row);
    }
    return null;
  }


  // ── CQ(역량 질문) 모의 서버. &cqConfirm=deny 이면 사람 확인 권한이 없는 계정을 흉내 낸다. ──
  const CQ_DENY = params.get("cqConfirm") === "deny";
  const cqRows = [];
  const cqId = () => "00000000-0000-4000-8000-" + String(cqRows.length + 1).padStart(12, "0");
  function cqSeed(question, status, extra) {
    const exploration = status === "unexplored" ? null : Object.assign({
      status, procedure: [], relatedTypes: [], relatedProperties: [], relatedLinks: [], answerSummary: "",
      unanswerable: null, verifiedAt: "2026-11-18T09:00:00Z", metadataVersion: "m".repeat(16), graphVersion: "3",
      exploredBy: "agent-demo", needsRecheck: { metadata: false, graph: false },
    }, (extra && extra.exploration) || {});
    cqRows.push({ questionId: cqId(), question, purpose: (extra && extra.purpose) || "", criteria: (extra && extra.criteria) || "", revision: 1,
      methodRevision: status === "unexplored" ? 0 : status === "human_confirmed" ? 2 : 1, updatedAt: new Date(Date.now() - cqRows.length * 3600000).toISOString(), exploration });
  }
  cqSeed("지난 7일 동안 배송 이벤트가 가장 많은 고객은?", "agent_found", { purpose: "배송 문의 대응 우선순위", criteria: "고객 이름과 건수를 함께 답한다", exploration: {
    answerSummary: "ShipmentEvent를 최근 7일로 조회해 customerId별로 센 결과 CUST-07이 가장 많았다.",
    procedure: [
      { kind: "tool", purpose: "이벤트 타입의 조회 제약을 확인한다", tool: "get_ontology_type", arguments: { objectTypeId: "ShipmentEvent" } },
      { kind: "tool", purpose: "최근 7일 이벤트를 조회한다", tool: "ontology_query", arguments: { apiName: "ShipmentEvent", limit: 100 } },
      { kind: "source_sql", purpose: "원본에서 건수를 직접 센다", connection: "SALES_DW", sql: "SELECT CUST_ID, COUNT(*) FROM LOGI.SHIPMENT_EVENT_HIST GROUP BY CUST_ID" },
      { kind: "note", purpose: "범위를 넘으면 조회가 거절되므로 7일로 고정" }],
    relatedTypes: [{ id: "t-event", apiName: "ShipmentEvent" }], relatedProperties: [{ id: "p-ev-time", apiName: "occurredAt", typeApiName: "ShipmentEvent" }], relatedLinks: [] } });
  cqSeed("고객 마스터와 배송 이벤트는 어떻게 연결되나?", "human_confirmed", { exploration: { answerSummary: "Customer 1:N ShipmentEvent 관계(customerId)로 연결된다.",
    procedure: [{ kind: "rdf_traverse", purpose: "관계 IRI를 따라간다", start_iri: "urn:demo:Customer", direction: "out", depth: 2, path: ["urn:demo:hasEvent"] }],
    relatedTypes: [{ id: "t-cust", apiName: "Customer" }], relatedProperties: [], relatedLinks: [{ id: "l-1", apiName: "events", typeApiName: "Customer" }],
    confirmedBy: "reviewer-demo", confirmedAt: "2026-11-18T12:00:00Z" } });
  cqSeed("협력사별 납기 준수율은?", "unanswerable", { exploration: { answerSummary: "납기 관련 타입을 찾지 못했다.",
    unanswerable: { kind: "concept", missing: ["협력사 개념이 온톨로지에 없다", "납기 개념이 온톨로지에 없다"] }, procedure: [{ kind: "tool", purpose: "타입 목록에서 납기를 찾는다", tool: "list_ontology_types", arguments: {} }] } });
  cqSeed("지역별 반품률 추이는?", "unexplored");
  cqSeed("메타데이터가 바뀐 뒤의 질문 예시", "agent_found", { exploration: { answerSummary: "저장된 방법", needsRecheck: { metadata: true, graph: false }, procedure: [{ kind: "note", purpose: "예시" }] } });
  // 실행 예시가 있는 방법(AGENT-462). 23건이라 예시 표가 두 페이지다.
  const REGIONS = ["서울", "부산", "대구", "인천", "광주"];
  const orderExamples = Array.from({ length: 23 }, (_, i) => ({
    inputs: "지역 = " + REGIONS[i % 5] + ", 상태 = 배송중" + (i === 0 ? "\n\n- 기간: 최근 7일\n- 반품 제외" : ""),
    observations: [
      { step: 1, result: "Order 타입의 조회 제약: 기간 31일 이내" },
      { step: 3, result: "**" + (i + 3) + "건**. 대표 행: ORD-" + (1000 + i) + " (" + REGIONS[i % 5] + "), ORD-" + (2000 + i) + (i === 0 ? ". " + "긴 관찰 결과를 두 줄로 줄여 보이는지 확인하는 문장입니다. ".repeat(4) : "") },
    ],
    conclusion: REGIONS[i % 5] + " 지역 배송 중 주문은 " + (i + 3) + "건이다.",
    observedAt: "2026-12-0" + (1 + (i % 5)),
  }));
  cqSeed("지역별 배송 중 주문은 몇 건인가?", "agent_found", { purpose: "배송 지연 점검", exploration: {
    answerSummary: "지역별로 Order를 상태 = 배송중으로 세면 된다.", methodId: "m-orders", methodNo: 2, exampleCount: orderExamples.length,
    // 20건일 때 사람이 확인했고, 이후 3건을 덧붙여 확인이 풀린 상태다.
    previousConfirmation: { confirmedBy: "reviewer-demo", confirmedAt: "2026-12-03T09:00:00Z", confirmedExampleCount: 20 },
    procedure: [
      { kind: "tool", purpose: "주문 타입의 조회 제약을 확인한다", tool: "get_ontology_type", arguments: { objectTypeId: "Order" } },
      { kind: "note", purpose: "기간 조건이 없으면 조회가 거절된다" },
      { kind: "source_sql", purpose: "원본에서 지역별 건수를 센다", connection: "sales", sql: "SELECT REGION, COUNT(*) FROM SALES.ORDERS WHERE STATUS = 'SHIPPING' GROUP BY REGION" }],
    relatedTypes: [{ id: "t-order", apiName: "Order" }] } });
  cqRows[cqRows.length - 1].examples = orderExamples;
  // 지난 판(1판): 원본 SQL 없이 도구 하나로 세던 방법. 바뀌지 않는다.
  cqRows[cqRows.length - 1].versions = [{
    methodId: "m-orders-1", methodNo: 1, status: "human_confirmed", exampleCount: 2, question: "지역별 배송 중 주문은 몇 건인가?",
    answerSummary: "Order 목록을 지역별로 센다.", verifiedAt: "2026-11-28T08:00:00Z", exploredBy: "agent-demo",
    confirmedBy: "reviewer-demo", confirmedAt: "2026-11-29T09:00:00Z", archivedAt: "2026-12-02T10:00:00Z", archivedReason: "replaced",
    procedure: [{ kind: "tool", purpose: "주문을 지역별로 조회한다", tool: "ontology_query", arguments: { apiName: "Order", limit: 100 } }],
    relatedTypes: [{ id: "t-order", apiName: "Order" }], relatedProperties: [], relatedLinks: [],
    examples: [
      { inputs: "지역 = 서울", observations: [{ step: 1, result: "4건" }], conclusion: "서울 4건", observedAt: "2026-11-28" },
      { inputs: "지역 = 부산", observations: [{ step: 1, result: "2건" }], conclusion: "부산 2건", observedAt: "2026-11-28" }],
  }];
  const cqPublic = (row) => ({ questionId: row.questionId, question: row.question, status: row.exploration ? row.exploration.status : "unexplored",
    revision: row.revision, methodRevision: row.methodRevision, updatedAt: row.updatedAt });
  function cqHandle(method, path, payload) {
    const url = new URL(path, "http://localhost");
    const base = "/api/ontology/questions";
    if (!url.pathname.startsWith(base)) return null;
    if (url.pathname === base + "/methods" && method === "GET") {
      const statuses = url.searchParams.getAll("status");
      const q = (url.searchParams.get("q") || "").toLowerCase();
      const offset = Number(url.searchParams.get("offset") || 0);
      const limit = Number(url.searchParams.get("limit") || 20);
      const rows = cqRows.filter((r) => (!statuses.length || statuses.includes(cqPublic(r).status)) && r.question.toLowerCase().includes(q));
      return { items: rows.slice(offset, offset + limit).map(cqPublic), limit, offset, hasMore: rows.length > offset + limit };
    }
    if (url.pathname === base + "/register" && method === "POST") {
      const question = String(payload.question || "").split(/\s+/).filter(Boolean).join(" ");
      if (!question) fail(422, "질문을 입력해 주세요", { reason: "INVALID_INPUT" });
      const old = cqRows.find((r) => r.question.toLowerCase() === question.toLowerCase());
      if (old) return { ...cqPublic(old), created: false };
      cqSeed(question, "unexplored", { purpose: payload.purpose, criteria: payload.criteria });
      cqRows[cqRows.length - 1].updatedAt = new Date().toISOString();
      return { ...cqPublic(cqRows[cqRows.length - 1]), created: true };
    }
    const ver = url.pathname.match(/^\/api\/ontology\/questions\/([0-9a-f-]{36})\/method\/versions(?:\/([^/]+))?$/);
    if (ver && method === "GET") {
      const row = cqRows.find((r) => r.questionId === ver[1]);
      if (!row) fail(404, "질문을 찾을 수 없습니다", { reason: "QUESTION_NOT_FOUND" });
      const all = row.versions || [];
      if (ver[2]) {
        const v = all.find((x) => x.methodId === decodeURIComponent(ver[2]));
        if (!v) fail(404, "이 질문의 재현 방법 판이 아닙니다", { reason: "CQ_METHOD_NOT_FOUND" });
        const { examples, ...body } = v;
        return clone(body);
      }
      const offset = Number(url.searchParams.get("offset") || 0);
      const limit = Number(url.searchParams.get("limit") || 20);
      const keys = ["methodId", "methodNo", "status", "exampleCount", "question", "verifiedAt", "confirmedBy", "confirmedAt", "archivedAt", "archivedReason"];
      const items = all.slice(offset, offset + limit).map((v) => Object.fromEntries(keys.map((k) => [k, v[k] ?? null])));
      return clone({ items, total: all.length, limit, offset, hasMore: offset + items.length < all.length });
    }
    const one = url.pathname.match(/^\/api\/ontology\/questions\/([0-9a-f-]{36})\/(method|history|confirm|examples)$/);
    if (!one) return null;
    const row = cqRows.find((r) => r.questionId === one[1]);
    if (!row) fail(404, "질문을 찾을 수 없습니다", { reason: "QUESTION_NOT_FOUND" });
    if (one[2] === "history") return { items: row.exploration && row.exploration.status === "agent_found" && row.question.startsWith("지난") ? [{ validationId: "11111111-1111-4111-8111-111111111111", status: "approved", startedAt: "2026-11-18T08:00:00Z", validatedAt: "2026-11-18T08:05:00Z" }] : [], limit: 20, offset: 0, hasMore: false };
    if (one[2] === "method") return clone({ ...cqPublic(row), purpose: row.purpose, criteria: row.criteria, previousMethodCount: (row.versions || []).length,
      exploration: row.exploration && { methodNo: 1, exampleCount: 0, ...row.exploration } });
    if (one[2] === "examples") {
      const offset = Number(url.searchParams.get("offset") || 0);
      const limit = Number(url.searchParams.get("limit") || 20);
      const wanted = url.searchParams.get("methodId");
      const latest = !wanted || (row.exploration && wanted === row.exploration.methodId);
      const version = latest ? null : (row.versions || []).find((v) => v.methodId === wanted);
      if (!latest && !version) fail(404, "이 질문의 재현 방법 판이 아닙니다", { reason: "CQ_METHOD_NOT_FOUND" });
      const all = (latest ? row.examples : version.examples) || [];
      const items = all.slice(offset, offset + limit).map((e, i) => ({ exampleNo: offset + i + 1, ...e }));
      const shown = latest ? row.exploration : version;
      return clone({ items, total: all.length, limit, offset, hasMore: offset + items.length < all.length,
        methodId: shown && shown.methodId || null, methodNo: shown ? shown.methodNo || 1 : null, latest, methodRevision: row.methodRevision });
    }
    if (CQ_DENY) fail(403, "이 변경에 대한 사람의 최종 확인이 필요합니다");
    if (payload.expectedMethodRevision !== row.methodRevision) fail(409, "다른 변경이 있습니다", { reason: "REVISION_CONFLICT", latestRevision: row.methodRevision });
    if (!row.exploration || !["agent_found", "unanswerable"].includes(row.exploration.status)) fail(409, "에이전트가 찾은 방법만 확인할 수 있습니다", { reason: "CQ_NOT_CONFIRMABLE" });
    delete row.exploration.previousConfirmation;
    Object.assign(row.exploration, { status: "human_confirmed", confirmedBy: "demo-user", confirmedAt: new Date().toISOString(),
      confirmedExampleCount: row.exploration.exampleCount || 0 });
    row.methodRevision += 1;
    return { questionId: row.questionId, revision: row.revision, methodRevision: row.methodRevision, status: "human_confirmed" };
  }

  // 연결 쓰기 mock. 접속 정보(config)는 검증에만 쓰고 보관하지 않는다.
  const CONN_FIELDS = {
    oracle: [["user", "str", 1], ["password", "str", 1], ["dsn", "str", 1], ["timeout_s", "int", 0]],
    sqream: [["host", "str", 1], ["port", "int", 1], ["database", "str", 1], ["username", "str", 1], ["password", "str", 1],
      ["service", "str", 1], ["clustered", "bool", 0], ["use_ssl", "bool", 0], ["timeout_s", "int", 0]],
  };
  function connectionHandle(method, id, body) {
    if (method === "GET") return clone(connections);
    if (CONN_DENY) fail(403, "Permission denied");
    if (method === "DELETE") {
      const at = connections.findIndex((c) => c.id === id);
      if (at < 0) fail(422, "데이터 소스를 찾을 수 없습니다", { reason: "INVALID_INPUT" });
      if (types.some((t) => t.datasourceConnectionId === id)) {
        fail(422, "객체 타입이 참조 중이거나 참조를 확인할 수 없는 데이터 소스입니다. 참조를 해제한 뒤 삭제하세요.", { reason: "CONNECTION_IN_USE" });
      }
      connections.splice(at, 1);
      return null;
    }
    const old = id ? connections.find((c) => c.id === id) : null;
    if (id && !old) fail(422, "데이터 소스를 찾을 수 없습니다", { reason: "INVALID_INPUT" });
    if (connections.some((c) => c.apiName === body.apiName && c.id !== id)) {
      fail(422, "같은 API 이름의 데이터 소스가 있습니다", { reason: "CONNECTION_NAME_DUPLICATE", fieldIssues: [{ path: "body.apiName", message: "이미 사용 중인 API 이름입니다" }] });
    }
    if (body.config) {
      const spec = CONN_FIELDS[body.dbType] || [];
      const issues = [];
      Object.keys(body.config).forEach((k) => { if (!spec.some((s) => s[0] === k)) issues.push({ path: "body.config." + k, message: "허용되지 않는 접속 설정 필드: " + k }); });
      spec.forEach(([k, kind, req]) => {
        const v = body.config[k];
        if (v === undefined) { if (req) issues.push({ path: "body.config." + k, message: "접속 설정 필드 누락: " + k }); return; }
        const ok = kind === "str" ? typeof v === "string" && v.trim() : kind === "int" ? Number.isInteger(v) : typeof v === "boolean";
        if (!ok) issues.push({ path: "body.config." + k, message: "접속 설정 필드 형식 오류: " + k });
      });
      if (issues.length) fail(422, issues[0].message, { reason: "INVALID_INPUT", fieldIssues: issues });
      if (CONN_KEY) fail(503, CONN_KEY === "invalid" ? "온톨로지 데이터소스 키 형식이 올바르지 않습니다" : "온톨로지 데이터소스 키가 설정되지 않았습니다", { reason: CONN_KEY === "invalid" ? "CREDENTIAL_KEY_INVALID" : "CREDENTIAL_KEY_MISSING" });
    } else if (!id) {
      fail(422, "새 데이터 소스의 접속 정보를 입력하세요", { reason: "INVALID_INPUT" });
    }
    if (old) {
      old.name = body.name;
      return clone(old);
    }
    const created = { id: uid("c"), apiName: body.apiName, name: body.name, dbType: body.dbType };
    connections.push(created);
    return clone(created);
  }

  async function handle(method, path, payload, ctx) {
    await new Promise((r) => setTimeout(r, 120 + Math.random() * 380));
    try {
      if (AUTH_ON && path !== "/healthz" && !ctx.token) fail(401, "유효한 서비스 인증이 필요합니다");
      if (path === "/healthz") return { status: "ok", service: "ontology", authEnabled: AUTH_ON, rdfApprovalMode: RDF_MODE };
      if (path === "/readyz") {
        if (!READY) fail(503, "unavailable");
        return { status: "ready" };
      }
      const conn = path.match(/^\/api\/ontology\/connections(?:\/([^/]+))?$/);
      if (conn) return connectionHandle(method, conn[1] && decodeURIComponent(conn[1]), payload || {});
      const rdfResult = rdfHandle(method, path, payload || {});
      if (rdfResult) return rdfResult;
      const cqResult = cqHandle(method, path, payload || {});
      if (cqResult) return clone(cqResult);
      const tool = path.match(/^\/api\/ontology\/metadata\/(\w+)$/);
      if (tool && tools[tool[1]]) return tools[tool[1]](payload || {});
      const one = path.match(/^\/api\/ontology\/instances\/([^/?]+)\?instanceId=([^&]*)/);
      if (one) {
        const t = types.find((x) => x.apiName === decodeURIComponent(one[1]) && !x.isDeleted && x.isVisible) || fail(404, "온톨로지 타입을 찾을 수 없습니다");
        const props = propsOf(t.id).filter((x) => x.isVisible);
        const values = {};
        props.forEach((x, j) => { values[x.apiName] = sample(x, 0, j); });
        const pk = props.find((x) => x.isPrimaryKey);
        const title = props.find((x) => x.isTitle);
        values[pk.apiName] = decodeURIComponent(one[2]);
        return { instance: { typeApiName: t.apiName, id: values[pk.apiName], title: values[title.apiName], properties: values }, links: [] };
      }
      const q = path.match(/^\/api\/ontology\/objects\/([^/]+)\/query$/);
      if (q) return query(decodeURIComponent(q[1]), payload || {});
      fail(404, "알 수 없는 경로");
    } catch (error) {
      if (!(error instanceof MockError)) throw error;
      const Api = window.OntologyApi;
      const body = error.body;
      throw new Api.ApiError(error.status, ctx.errorCode(body, error.status), body.message || "", body);
    }
    return null;
  }

  window.OntologyMock = { handle, authOn: AUTH_ON };
})();
