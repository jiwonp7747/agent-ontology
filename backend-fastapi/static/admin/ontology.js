/*
 * 온톨로지 관리 화면(AGENT-233). 빌드 없는 정적 스크립트이며 CSP(default-src 'self') 아래에서 동작한다.
 * 서버 문자열은 textContent로만 넣는다. 선택 타입·탭·숨김 포함은 URL과 history에 남긴다.
 */
(function () {
  "use strict";

  const api = window.OntologyApi;
  const F = api.FIELD;

  function createRequestId() {
    if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
    // randomUUID는 보안 컨텍스트 전용이지만 getRandomValues는 HTTP에서도 제공된다.
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0"));
    return [hex.slice(0, 4), hex.slice(4, 6), hex.slice(6, 8), hex.slice(8, 10), hex.slice(10)].map((part) => part.join("")).join("-");
  }

  // ── 요소 생성 ─────────────────────────────
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === undefined || value === null || value === false) continue;
        if (key === "class") el.className = value;
        else if (key === "text") el.textContent = value;
        else if (key === "dataset") Object.assign(el.dataset, value);
        // 네이티브 title 툴팁은 Windows에서 OS 글꼴로 뜨므로 화면 툴팁(data-tip)으로 통일한다.
        else if (key === "title") el.dataset.tip = String(value);
        else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2), value);
        else if (key in el && typeof value !== "string") el[key] = value;
        else el.setAttribute(key, value === true ? "" : String(value));
      }
    }
    append(el, children);
    return el;
  }

  function append(el, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  // 에이전트가 길게 쓰는 글(목적·기준·사유·설명·조회 안내)은 읽기 화면에서 마크다운으로 보인다(markdown.js, DOM만 사용).
  function mdView(value) {
    if (value === null || value === undefined || value === "") return "–";
    const md = typeof window !== "undefined" && window.OntologyMarkdown;
    return md ? md.render(String(value)) : String(value);
  }

  const ICONS = {
    plus: "M12 5v14M5 12h14",
    pencil: "M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4",
    trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
    eye: "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
    eyeOff: "M3 3l18 18M10.6 5.1A10 10 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.2 4.1M6.6 6.6C3.8 8.3 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6M9.9 9.9a3 3 0 0 0 4.2 4.2",
    lock: "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3",
    refresh: "M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4",
    x: "M6 6l12 12M18 6L6 18",
    chevronDown: "M6 9l6 6 6-6",
    chevronUp: "M18 15l-6-6-6 6",
    shield: "M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6l7-3zM9 12l2 2 4-4",
    shieldOff: "M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6l7-3z",
    check: "M5 12.5l4.5 4.5L19 7.5",
    info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01",
    alert: "M12 3l10 18H2L12 3zM12 10v4M12 17.5h.01",
    clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
    play: "M7 5l12 7-12 7V5z",
    db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
    copy: "M9 9h11v11H9zM5 15H4V4h11v1",
    link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  };

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.75");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", ICONS[name]);
    svg.append(path);
    return svg;
  }

  // 표·도구 모음 공통 아이콘 버튼(ghost). 비활성은 aria-disabled로 두어 focus와 이유 설명을 유지한다.
  function iconButton({ icon: name, label, tip, onClick, danger, on, disabled, size, key, dirty }) {
    const cls = ["icon-btn", danger && "icon-btn--danger", on && "icon-btn--on", size === "md" && "icon-btn--md"]
      .filter(Boolean).join(" ");
    const btn = h("button", { class: cls, type: "button", "aria-label": label, dataset: { tip: tip || label } }, icon(name));
    if (disabled) btn.setAttribute("aria-disabled", "true");
    if (key) btn.dataset.key = key;
    if (dirty) btn.dataset.dirty = "true"; // 대화상자 값을 바꾸는 버튼(행 삭제 등): 눌렀다면 입력이 바뀐 것으로 본다
    btn.addEventListener("click", (event) => {
      if (btn.getAttribute("aria-disabled") === "true") return;
      onClick(event);
    });
    return btn;
  }

  function badge(text, kind, iconName) {
    return h("span", { class: "badge" + (kind ? " badge--" + kind : "") }, iconName ? icon(iconName) : null, text);
  }

  const TYPE_KIND = { string: "string", integer: "number", decimal: "number", date: "date", datetime: "date", boolean: "bool" };
  const DATA_TYPES = ["string", "integer", "decimal", "boolean", "date", "datetime"];
  // 자료형 선택지는 업무어와 원어를 함께 보여 준다. 서버로 보내는 값은 원어 그대로다.
  const DATA_TYPE_LABEL = { string: "문자 (string)", integer: "정수 (integer)", decimal: "소수 (decimal)", boolean: "참/거짓 (boolean)", date: "날짜 (date)", datetime: "날짜·시각 (datetime)" };
  // 변경 이력(update_type)과 변경 검토(update_ontology_type)가 같은 작업 이름을 쓰도록 한 곳에서 정한다.
  const OPERATION_LABELS = {
    create_type: "타입 등록", update_type: "타입 수정", delete_type: "타입 삭제", restore_type: "타입 복원", restore: "타입 복원",
    create_property: "속성 등록", update_property: "속성 수정", delete_property: "속성 삭제",
    create_link: "관계 등록", update_link: "관계 수정", delete_link: "관계 삭제",
    set_visibility: "표시 여부 변경", set_query_constraint: "조회 제약 변경",
    rdf_propose: "트리플 제안", rdf_definition_apply: "정의서 반영", rdf_metadata_sync: "메타데이터 자동 반영", cq_create: "CQ 등록", cq_update: "CQ 수정", cq_assessment_publish: "CQ 평가 게시",
    definition_create: "정의서 등록", definition_update: "정의서 수정", definition_review: "정의서 검토 요청",
    definition_confirm: "정의서 확정", definition_reopen: "정의서 재개", definition_apply: "정의서 제안 반영", definition_dismiss: "정의서 제안 기각",
  };
  // 변경 이력은 표시 여부·조회 제약 변경도 update_*로 기록하므로, 화면이 남기는 사유 머리말로 구별한다.
  function operationLabel(operation, reason) {
    const key = String(operation || "").replace("_ontology_", "_");
    const text = String(reason || "");
    if ((key === "update_type" || key === "update_property") && /^(타입|속성) (숨김|표시)/.test(text)) return "표시 여부 변경";
    if (key === "update_type" && /^조회 제약 (변경|해제)/.test(text)) return "조회 제약 변경";
    // 이력은 작업 종류를 구별해 주지 않으므로, 다른 경로(에이전트·직접 호출)가 남긴 사유의 제약 용어로 추정한다.
    if (key === "update_type" && /조회 ?제약|범위 속성|최대 일수|최대 건수|LIMIT 상한/.test(text)) return "조회 제약 변경";
    return OPERATION_LABELS[key] || String(operation || "–");
  }

  // ── 툴팁 ─────────────────────────────
  const tooltip = document.getElementById("tooltip");
  let tipOwner = null;

  // 모달 대화상자는 최상위 레이어에 그려져 body의 요소를 가리므로, 열려 있으면 알림·툴팁을 그 안으로 옮긴다.
  // front가 true면 대화상자 맨 앞(흐름 위쪽)에, 아니면 뒤에 붙인다. 열린 대화상자가 없으면 body로 돌려보낸다.
  function moveToTopLayer(el, front) {
    const open = document.querySelectorAll("dialog[open]");
    const host = open.length ? open[open.length - 1] : document.body;
    if (el.parentNode === host) return;
    if (host !== document.body && front) host.prepend(el);
    else host.append(el);
  }

  function showTip(target) {
    const text = target.dataset.tip;
    if (!text) return;
    moveToTopLayer(tooltip, false);
    tipOwner = target;
    tooltip.textContent = text;
    tooltip.hidden = false;
    const rect = target.getBoundingClientRect();
    const tipRect = tooltip.getBoundingClientRect();
    let left = rect.left + rect.width / 2 - tipRect.width / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - tipRect.width - 8));
    let top = rect.bottom + 6;
    if (top + tipRect.height > window.innerHeight - 8) top = rect.top - tipRect.height - 6;
    tooltip.style.left = left + "px";
    tooltip.style.top = top + "px";
  }

  function hideTip() {
    tipOwner = null;
    tooltip.hidden = true;
  }

  // 대화상자의 잘릴 수 있는 선택 상자는 고른 항목 전문을 설명으로 준다(목록을 펼치지 않아도 "(자료형 다름)" 같은 끝부분을 읽도록).
  function tipSelectedOption(select) {
    const option = select.selectedOptions && select.selectedOptions[0];
    const text = option ? option.textContent : "";
    if (text && text.length * 7 > select.clientWidth - 28) select.dataset.tip = text;
    else delete select.dataset.tip;
  }
  document.addEventListener("pointerover", (event) => {
    if (tipOwner && !tipOwner.isConnected) hideTip(); // 표를 다시 그려 설명 대상이 사라졌으면 남은 말풍선도 거둔다
    if (event.target.tagName === "SELECT" && event.target.closest && event.target.closest("dialog")) tipSelectedOption(event.target);
    const target = event.target.closest && event.target.closest("[data-tip]");
    if (target && target !== tipOwner) showTip(target);
    else if (!target && tipOwner) hideTip();
  });
  // 마우스가 설명이 달린 요소를 벗어나면(창 밖으로 나가는 경우 포함) 말풍선을 거둔다.
  document.addEventListener("pointerout", (event) => {
    if (tipOwner && !(event.relatedTarget && tipOwner.contains(event.relatedTarget)) && !tipOwner.matches(":focus-visible")) hideTip();
  });
  document.addEventListener("focusin", (event) => {
    if (event.target.tagName === "SELECT" && event.target.closest && event.target.closest("dialog")) tipSelectedOption(event.target);
    const target = event.target.closest && event.target.closest("[data-tip]");
    if (target && target.matches(":focus-visible")) showTip(target);
  });
  document.addEventListener("focusout", hideTip);
  document.addEventListener("scroll", hideTip, true);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && tipOwner) hideTip();
  });

  // ── 토스트 ─────────────────────────────
  function toast(kind, text, ms) {
    const item = h("div", { class: "toast toast--" + kind }, icon(kind === "ok" ? "check" : kind === "danger" ? "alert" : "info"), h("span", { text }));
    // 모달 대화상자는 최상위 레이어에 그려지므로, 열려 있으면 알림 영역을 그 안으로 옮겨 가려지지 않게 한다.
    const region = document.getElementById("toast-region");
    moveToTopLayer(region, true); // 대화상자 안에서는 맨 위에 흐름대로 놓아 아래쪽 버튼을 가리지 않는다.
    region.append(item);
    setTimeout(() => item.remove(), ms || 4200);
  }

  // ── 오류 해석 ─────────────────────────────
  // 서버 문구에 섞인 개발 용어를 업무 용어로 바꾼다. 바뀌었으면 원문은 "자세히 보기"에 남긴다.
  const SERVER_TERMS = [
    [/\bobject_type\b/g, "타입"], [/\bprimary key\b/gi, "기본 키(PK)"], [/\btitle property\b/gi, "제목 속성"],
    [/\bdata_type\b/g, "자료형"], [/\bmany_to_one\b/g, "여러 개 → 하나"], [/\bone_to_one\b/g, "하나 → 하나"],
    [/\bjoin_?keys\b/gi, "연결 속성 짝"], [/\brevision\b/gi, "변경 번호"], [/\bdatasource\b/gi, "데이터 소스"],
  ];
  function softenServerText(text) {
    const value = String(text || "");
    const softened = SERVER_TERMS.reduce((out, [pattern, word]) => out.replace(pattern, word), value);
    return { text: softened, changed: softened !== value };
  }

  function describeError(error) {
    if (!(error instanceof api.ApiError)) {
      return { kind: "danger", title: "화면 처리 중 오류가 발생했습니다", text: String(error && error.message || error) };
    }
    const body = error.body || {};
    const data = body.data || {};
    const server = error.message;
    const prop = data.rangeProperty;
    const days = data.maxRangeDays;
    switch (error.code) {
      case "RANGE_REQUIRED":
        return {
          kind: "warn", code: error.code, title: "범위 조건이 필요합니다",
          text: (prop ? prop + " 속성에 " : "범위 속성에 ") + "하한(이상)과 상한(이하)을 함께 지정하거나 같음(=) 조건 하나를 지정하세요."
            + (days ? " 최대 " + days + "일까지 조회할 수 있습니다." : ""),
          server,
        };
      case "RANGE_TOO_WIDE":
        return {
          kind: "warn", code: error.code, title: "조회 기간이 허용 범위를 넘습니다",
          text: "하한과 상한 사이를 " + (days ? days + "일" : "최대 일수") + " 이내로 줄이세요.", server,
        };
      case "RANGE_INVALID":
        return { kind: "warn", code: error.code, title: "범위가 거꾸로 지정되었습니다", text: "하한이 상한보다 앞서야 합니다.", server };
      case "QUERY_TIMEOUT":
        return {
          kind: "warn", code: error.code, title: "데이터 소스 조회 시간이 초과되었습니다",
          text: (data.timeoutSeconds ? data.timeoutSeconds + "초 안에 " : "") + "조회가 끝나지 않아 대기를 중단했습니다. 조회 범위를 좁히거나 나중에 다시 시도하세요.",
          server,
        };
      case "CREDENTIAL_KEY_MISSING":
        return {
          kind: "danger", code: error.code, title: "데이터 소스 암호화 키가 설정되지 않았습니다",
          text: "서버에 암호화 키가 없어 데이터 소스 접속 정보를 쓰거나 읽을 수 없습니다(연결 저장 중이었다면 입력한 값은 저장되지 않았습니다). 서버 운영자가 키를 설정한 뒤 다시 시도하세요.",
          detail: "서버 환경 변수 DATASOURCE_CREDENTIAL_KEY가 비어 있습니다.", server,
        };
      case "CREDENTIAL_KEY_INVALID":
        return {
          kind: "danger", code: error.code, title: "데이터 소스 암호화 키 형식이 올바르지 않습니다",
          text: "서버의 암호화 키 형식이 올바르지 않아 접속 정보를 쓰거나 읽을 수 없습니다(연결 저장 중이었다면 입력한 값은 저장되지 않았습니다). 서버 운영자가 키를 고친 뒤 다시 시도하세요.",
          detail: "서버 환경 변수 DATASOURCE_CREDENTIAL_KEY가 Fernet 키 형식(32바이트 url-safe base64)이 아닙니다.", server,
        };
      case "DUPLICATE_API_NAME":
        return { kind: "danger", code: error.code, title: "이미 쓰인 API 이름입니다", text: "삭제된 타입을 포함해 같은 API 이름은 다시 쓸 수 없습니다. 다른 API 이름을 입력하세요.", server, duplicateApi: true };
      case "CONNECTION_NAME_DUPLICATE":
        return { kind: "danger", code: error.code, title: "이미 사용 중인 API 이름입니다", text: "다른 API 이름을 입력하거나 기존 연결을 수정하세요.", server };
      case "CONNECTION_IN_USE":
        return {
          kind: "warn", code: error.code, title: "사용 중인 연결은 삭제할 수 없습니다",
          text: "객체 타입(삭제된 타입의 복원용 참조 포함)이 이 연결을 쓰고 있습니다. 참조를 해제한 뒤 삭제하세요.", server,
        };
      case "RDF_METADATA_ROW_READONLY":
        // 서버 문구를 그대로 보여 준다(정의서 화면 계약).
        return { kind: "danger", code: error.code, title: "메타데이터 자동 행은 정의서로 고칠 수 없습니다", text: server || METADATA_READONLY, server };
      case "RDF_TRIPLE_NOT_FOUND":
      case "RDF_TRIPLE_CHANGED":
      case "RDF_TRIPLE_DUPLICATE":
      case "RDF_SOURCE_LINK_CONFLICT":
      case "RDF_SOURCE_TYPE_CONFLICT":
      case "RDF_NO_CHANGE":
      case "RDF_KIND_CONFLICT":
      case "RDF_DEFINITION_DUPLICATE_TARGET":
      case "DEFINITION_NOT_DRAFTING":
        return { kind: "warn", code: error.code, title: "정의서 항목을 확인하세요", text: server || "정의서를 처리하지 못했습니다.", server, conflict: error.code === "DEFINITION_NOT_DRAFTING" || error.code === "RDF_TRIPLE_CHANGED" };
      case "RDF_GRAPH_BUSY":
        // 다른 RDF 반영(승인·자동 행 반영·추론)이 끝나면 같은 요청이 된다. 서버 문구를 그대로 보이고
        // 최신 상태 다시 불러오기를 권하지 않는다(입력한 값은 대화상자에 그대로 둔다).
        return {
          kind: "warn", code: error.code, title: "RDF 반영이 진행 중입니다. 잠시 뒤 다시 시도해 주세요",
          text: (server && server !== "RDF 반영이 진행 중입니다. 잠시 뒤 다시 시도해 주세요" ? server + " " : "")
            + "입력한 내용은 그대로 있습니다. 잠시 뒤 같은 작업을 다시 실행하세요.",
          server,
        };
      default:
        break;
    }
    // 인증 off 즉시 반영 실패(AUTO_APPLY_FAILED)는 대기 상태로 남은 changeId를 함께 준다.
    const changeId = data.changeId || null;
    if (error.status === 0) return { kind: "danger", title: "서버에 연결할 수 없습니다", text: "서버가 실행 중인지, 주소가 맞는지 확인하세요." };
    if (error.status === 401) {
      const tokenForm = document.getElementById("token-form");
      // 인증이 꺼진 서버에서는 토큰 입력란이 숨겨져 있다. 입력할 수 없는 안내를 하지 않는다.
      if (tokenForm && tokenForm.hidden) return { kind: "warn", title: "서버가 인증을 요구합니다", text: "이 화면에는 토큰 입력란이 없는 상태입니다. 서버의 인증 설정과 접속 주소를 확인하세요.", detail: "인증 설정 이름: AUTH_ENABLED" };
      return { kind: "warn", title: "인증이 필요합니다", text: "상단에 Bearer 토큰을 입력한 뒤 다시 시도하세요.", auth: true };
    }
    if (error.status === 403) return { kind: "danger", title: "권한이 없거나 허용되지 않은 접근입니다", text: server || "이 작업을 수행할 권한이 없습니다." };
    if (error.status === 404) return { kind: "warn", title: "대상을 찾을 수 없습니다", text: server || "삭제되었거나 숨김 처리된 대상일 수 있습니다.", changeId };
    if (error.status === 409 && /api_name/.test(server) && !data.latestRevision) {
      // 서버가 reason을 주기 전의 응답도 같은 중복으로 본다.
      return { kind: "danger", title: "이미 쓰인 API 이름입니다", text: "삭제된 타입을 포함해 같은 API 이름은 다시 쓸 수 없습니다. 다른 API 이름을 입력하세요.", server, serverFolded: true, duplicateApi: true };
    }
    // 변경 번호(revision)·기준 그래프 버전이 바뀐 충돌만 "다른 변경이 먼저 반영" 안내로 보인다. reason이 없는
    // 옛 응답은 revision 문구일 때만 같은 충돌로 본다.
    const staleReasons = ["REVISION_CONFLICT", "CHANGE_STALE", "RDF_GRAPH_STALE", "ASSESSMENT_STALE", "CHANGE_DIGEST_CONFLICT"];
    const stale = staleReasons.includes(error.code) || data.latestRevision
      || (error.code === "409" && /revision/i.test(server));
    if (error.status === 409 && stale) {
      const latest = data.latestRevision ? " 최신 변경 번호는 " + data.latestRevision + "입니다." : "";
      return { kind: "warn", title: "다른 변경이 먼저 반영되었습니다", text: "그 사이 다른 변경이 반영되어 변경 번호가 바뀌었습니다." + latest + " 최신 상태를 다시 불러온 뒤 저장하세요.", conflict: true, changeId, server, serverFolded: true };
    }
    if (error.status === 409) {
      // 그 밖의 409(이미 처리된 변경, 같은 요청 ID, 참조 충돌 등)는 서버 문구를 그대로 보인다. 이미 처리됐거나
      // 상태가 바뀐 경우는 화면이 옛 상태이므로 최신 상태 다시 불러오기 단추를 함께 둔다.
      const changedState = ["CHANGE_TERMINAL", "DEFINITION_NOT_IN_REVIEW", "DEFINITION_NOT_REJECTED"].includes(error.code);
      return { kind: "warn", code: error.code === "409" ? undefined : error.code, title: "요청을 처리할 수 없습니다", text: server || "다른 작업과 충돌해 처리하지 못했습니다.", changeId, server, conflict: changedState || undefined };
    }
    if (error.status === 422) {
      const fields = (data.fieldIssues || []).map((i) => String(i.path || "").replace(/^body\./, "")).filter(Boolean);
      const soft = softenServerText(server || "서버가 입력을 거절했습니다.");
      const text = soft.text + (fields.length ? " (" + fields.join(", ") + ")" : "");
      return { kind: "danger", title: "입력 값을 확인하세요", text, changeId, server, serverFolded: soft.changed };
    }
    // 503은 서버 저장소와 원본 DB 연결 실패를 모두 뜻한다. 원인은 서버 문구로 구분한다.
    if (error.status === 503) return { kind: "danger", title: "저장소 또는 데이터 소스에 연결할 수 없습니다", text: server || "Oracle 또는 데이터 소스 연결을 확인하세요." };
    const soft = softenServerText(server || "HTTP " + error.status);
    return { kind: "danger", title: "요청을 처리하지 못했습니다", text: soft.text, changeId, server, serverFolded: soft.changed };
  }

  // 자세히 보기 안의 오류 코드 옆에 업무 문구를 함께 적는다.
  const CODE_LABEL = {
    DUPLICATE_API_NAME: "이미 쓰인 API 이름", RANGE_REQUIRED: "조회 기간 필요", RANGE_TOO_WIDE: "조회 기간 초과", RANGE_INVALID: "기간이 거꾸로 지정됨",
    QUERY_TIMEOUT: "조회 시간 초과", CONNECTION_NAME_DUPLICATE: "이미 쓰인 연결 API 이름", CONNECTION_IN_USE: "사용 중인 연결",
    CREDENTIAL_KEY_MISSING: "암호화 키 없음", CREDENTIAL_KEY_INVALID: "암호화 키 형식 오류",
    RDF_METADATA_ROW_READONLY: "메타데이터 자동 행(읽기 전용)", RDF_TRIPLE_NOT_FOUND: "대상 행 없음", RDF_TRIPLE_CHANGED: "작성 뒤 대상 행이 바뀜",
    RDF_TRIPLE_DUPLICATE: "같은 내용의 행이 이미 있음", RDF_SOURCE_LINK_CONFLICT: "출처 연결 충돌", RDF_NO_CHANGE: "항목 없음", DEFINITION_NOT_DRAFTING: "작성 중이 아님",
    RDF_KIND_CONFLICT: "대상 행과 분류가 다름", RDF_DEFINITION_DUPLICATE_TARGET: "같은 행을 두 항목이 대상으로 함",
    RDF_GRAPH_BUSY: "RDF 반영 진행 중(잠시 뒤 다시 시도)",
  };

  function notice(kind, title, text, extra) {
    const iconName = kind === "ok" ? "check" : kind === "info" ? "info" : kind === "warn" ? "alert" : "alert";
    return h("div", { class: "notice notice--" + kind, role: kind === "danger" ? "alert" : "status" },
      icon(iconName),
      h("div", { class: "notice__body" },
        h("div", { class: "notice__title", text: title }),
        text ? h("div", { class: "notice__text" }, text) : null,
        extra || null));
  }

  function errorNotice(error, actions) {
    const info = describeError(error);
    const text = [info.text];
    if (info.changeId) text.push(" 남은 변경은 검토 대기 상태입니다. 변경 화면의 검토 대기에서 확인하세요.");
    const buttons = [];
    if (info.conflict) buttons.push(h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => {
      // 대화상자의 입력은 이전 revision 기준이므로 닫고 최신 상태를 다시 읽는다.
      document.querySelectorAll("dialog[open]").forEach((d) => d.close());
      reloadSelected();
    } }, icon("refresh"), "최신 상태 다시 불러오기"));
    if (info.auth) buttons.push(h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => document.getElementById("token-input").focus() }, "토큰 입력"));
    (actions || []).forEach((a) => buttons.push(a));
    const extra = [];
    // 업무 문구는 "자세히 보기", 오류 코드·서버 원문은 그 안의 "원문 보기"에만 둔다.
    const detailLines = [];
    if (info.code && CODE_LABEL[info.code]) detailLines.push(h("div", null, "분류: " + CODE_LABEL[info.code]));
    if (info.changeId) detailLines.push(h("div", null, "변경 ID ", h("span", { class: "code-chip", text: info.changeId })));
    if (info.detail) detailLines.push(h("div", { class: "muted", text: info.detail }));
    const rawLines = [];
    if (info.code) rawLines.push(h("div", null, "오류 코드 ", h("span", { class: "code-chip", text: info.code })));
    if (info.server && (info.code || info.serverFolded)) rawLines.push(h("div", { class: "muted", text: "서버 원문: " + info.server }));
    const rawBox = rawLines.length ? h("details", { class: "notice__raw" }, h("summary", { text: "원문 보기" }), rawLines) : null;
    if (detailLines.length) extra.push(h("details", { class: "notice__raw" }, h("summary", { text: "자세히 보기" }), detailLines, rawBox));
    else if (rawBox) extra.push(rawBox);
    if (buttons.length) extra.push(h("div", { class: "notice__actions" }, buttons));
    return notice(info.kind, info.title, text, extra.length ? extra : null);
  }

  // ── 상태 ─────────────────────────────
  const state = {
    health: null, healthError: null, ready: null,
    connections: [], connectionsError: null,
    types: [], typesError: null, typesLoading: true,
    includeHidden: false, search: "",
    vocab: { query: "", kind: "", origin: "", offset: 0, open: null }, vocabData: null, vocabError: null, vocabLoading: false,
    // 정의서 화면: 필터·페이지·정의서 ID·펼친 항목 순번은 주소에 남는다. drafts는 저장하지 않은 작업본(정의서 ID별).
    defs: { status: "", offset: 0, id: null, openSeq: null, seq: 0, list: null, listError: null, listLoading: false,
      detail: null, detailError: null, detailLoading: false, snapshot: null, drafts: {}, notice: null, pendingEditor: null, saving: false, extras: {} },
    cq: { status: "", q: "", offset: 0, id: null, pendingIds: null, list: null, listError: null, listLoading: false, listSeq: 0,
      detail: null, detailError: null, detailLoading: false, detailSeq: 0, history: null, historyError: null, confirmDenied: false,
      examples: null, examplesError: null, examplesLoading: false, examplesOffset: 0, examplesSeq: 0, examplesOpen: new Set(),
      // 지난 판: 접힌 목록과 고른 판 하나(읽기 전용).
      versionsOpen: false, versions: null, versionsError: null, versionsSeq: 0, version: null, versionError: null, versionSeq: 0,
      versionExamples: null, versionExamplesError: null, versionExamplesLoading: false, versionExamplesSeq: 0, versionExamplesOpen: new Set() },
    page: "types", collection: null, collectionError: null, collectionLoading: false, collectionOffset: 0, collectionSeq: 0, collectionDetailSeq: 0,
    selectedId: null, tab: "properties",
    detail: null, detailError: null, detailLoading: false,
    revisions: null, revisionsError: null,
    banner: null, // { typeId, node }
    preview: null, urlPreview: null,
    // 목록 응답에는 조회 안내 본문이 없어, 상세를 읽을 때 알게 된 "안내 있음"을 기억해 사이드바에 보여 준다.
    guideKnown: {},
    changesFilter: { status: null, operation: "", target: "" }, pendingInfo: null, openChangeId: null, urlCollectionOffset: 0,
    constraintDirty: null,
    seq: { types: 0, detail: 0, server: 0, write: 0 },
  };

  const TABS = [
    { id: "properties", label: "속성" },
    { id: "links", label: "관계" },
    { id: "constraint", label: "조회 제약" },
    { id: "preview", label: "조회 미리보기" },
    { id: "history", label: "변경 이력" },
  ];

  // 받침 유무로 조사를 붙인다: withJosa("측정값", "이/가") → "측정값이". 숫자·영문은 읽는 소리 기준(예: 3 삼, L 엘)이다.
  function withJosa(word, pair) {
    const text = String(word || "");
    const last = text.slice(-1);
    const code = last.charCodeAt(0);
    let final = false;
    let rieul = false;
    if (code >= 0xac00 && code <= 0xd7a3) {
      const tail = (code - 0xac00) % 28;
      final = tail !== 0;
      rieul = tail === 8;
    } else if (/[0136-8]/.test(last)) {
      final = true;
      rieul = last === "1" || last === "7" || last === "8"; // 일·칠·팔
    } else if (/[lLmMnN]/.test(last) || (/[rR]/.test(last) && text.length === 1)) {
      // 엘·엠·엔, 한 글자 R(알). "order"의 r처럼 단어 끝 r은 받침으로 읽지 않는다.
      final = true;
      rieul = /[lLrR]/.test(last);
    }
    const [withFinal, without] = pair.split("/");
    const particle = pair === "으로/로" ? (final && !rieul ? withFinal : without) : final ? withFinal : without;
    return text + particle;
  }

  const shortId = (id) => String(id || "").slice(0, 8);
  const isVisible = (row) => row && row[F.visible] !== false;
  // 값이 없을 때 "null"·"undefined"가 글자로 조립되지 않게 한다.
  const orDash = (value) => (value === null || value === undefined || value === "" ? "–" : String(value));
  const constraintOf = (type) => ({
    rangePropertyId: type[F.rangeProperty] || null,
    maxRangeDays: type[F.maxRangeDays] ?? null,
    maxHops: type[F.maxHops] ?? null,
    guide: type[F.guide] ?? null,
    // 상태를 저장하지 않은 기존 타입은 서버와 같이 범위 속성 유무로 해석한다.
    rangeCondition: type[F.rangeCondition] || (type[F.rangeProperty] ? "required" : "unconfirmed"),
  });
  const RANGE_CONDITIONS = [
    ["unconfirmed", "미확인", "아직 확인하지 않았습니다. 에이전트는 기간 조건을 임의로 붙이지 않고 조회 조건 미확인을 알립니다."],
    ["not_needed", "필요 없음", "기간 조건 없이 식별자와 행 상한만으로 조회합니다."],
    ["optional", "선택", "질문에 기간이 있을 때만 범위 속성에 조건을 겁니다."],
    ["required", "필수", "범위 속성에 기간 조건을 반드시 겁니다. 질문에 기간이 없으면 부족한 조건을 설명합니다."],
  ];
  const RANGE_CONDITION_LABEL = Object.fromEntries(RANGE_CONDITIONS.map(([id, label]) => [id, label]));
  // 범위 조건 상태를 아직 정하지 않은 타입 표시(조회 제약과 따로 보인다).
  const unconfirmedBadge = (type) => (!type.queryConstraintError && constraintOf(type).rangeCondition === "unconfirmed"
    ? h("span", { class: "badge badge--outline", title: "조회 조건 미확인" },
      h("span", { class: "visually-hidden", text: "조회 조건 " }), "미확인")
    : null);

  // 어휘 목록 필터 선택지
  const VOCAB_PAGE = 100;
  const VOCAB_IRI_INPUT = /^(?:[A-Za-z][A-Za-z0-9+.-]*:\/\/|[Uu][Rr][Nn]:|(?:rdf|rdfs|owl|skos|xsd|aip):[^\s/])\S*$/;
  const RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type";
  const VOCAB_KINDS = [["", "모든 종류"], ["class", "클래스"], ["relation", "테이블 관계"], ["property", "속성·술어"], ["table", "테이블"], ["column", "컬럼"], ["schema", "스키마"], ["datasource", "데이터소스"], ["keyPart", "PK 구성"], ["joinKey", "조인 키"], ["term", "기타 사용자 어휘"], ["serverClass", "서버 클래스"], ["serverProperty", "서버 술어"], ["standardClass", "표준 클래스(RDF·OWL)"], ["standardProperty", "표준 술어(RDF·RDFS·OWL·SKOS)"]];
  const VOCAB_KIND_LABEL = Object.fromEntries(VOCAB_KINDS.filter(([id]) => id));
  const VOCAB_ORIGINS = [["", "모든 출처"], ["user", "사용자 정의"], ["table_type", "메타데이터: 타입"], ["table_link", "메타데이터: 관계"], ["table_mapping", "메타데이터: 테이블·컬럼·속성"], ["server", "서버 기본 어휘"]];
  const VOCAB_ORIGIN_LABEL = Object.fromEntries(VOCAB_ORIGINS.filter(([id]) => id));
  const ORPHAN_KIND_LABEL = { type: "타입", property: "속성", link: "관계", datasource: "데이터소스" };

  // ── URL·history ─────────────────────────────
  function readUrl() {
    const params = new URLSearchParams(location.search);
    state.page = ["rdf", "vocabulary", "definitions", "changes", "cq"].includes(params.get("page")) ? params.get("page") : "types";
    // "변경" 한 화면: 작성 중 탭(ctab=drafting)과 정의서 상세(def)는 내부적으로 정의서 화면이다.
    // 옛 주소 page=definitions(dstatus)는 같은 의미의 새 탭으로 옮긴다.
    const oldStatus = params.get("dstatus");
    const legacy = state.page === "definitions" && !params.get("def") && ["review", "approved", "rejected"].includes(oldStatus);
    if (legacy) {
      state.page = "changes";
      params.set("status", { review: "pending", approved: "applied", rejected: "rejected" }[oldStatus]);
    } else if (state.page === "changes" && (params.get("ctab") === "drafting" || UUID.test(params.get("def") || ""))) state.page = "definitions";
    if (state.page === "definitions") {
      // 정의서의 상태 필터·페이지·열린 정의서·펼친 항목은 주소에서 복원한다(뒤로/앞으로·새로고침).
      const doff = Number(params.get("doff"));
      const dseq = Number(params.get("dseq"));
      const def = params.get("def") || "";
      Object.assign(state.defs, {
        status: "drafting",
        offset: Number.isInteger(doff) && doff >= 0 ? doff : 0,
        id: UUID.test(def) ? def.toLowerCase() : null,
        openSeq: Number.isInteger(dseq) && dseq > 0 ? dseq : null,
      });
    }
    if (state.page === "vocabulary") {
      // 어휘 목록의 검색·필터·펼친 항목·페이지는 주소에서 복원한다(뒤로/앞으로·새로고침).
      const voff = Number(params.get("voff"));
      state.vocab = {
        query: (params.get("vq") || "").slice(0, 200),
        kind: (params.get("vk") || "").slice(0, 40),
        origin: VOCAB_ORIGINS.some(([id]) => id === params.get("vo")) ? params.get("vo") : "",
        offset: Number.isInteger(voff) && voff >= 0 ? voff : 0,
        open: params.get("vterm") || null,
      };
    }
    const cqStatus = params.get("status");
    const cqOffset = Number(params.get("offset"));
    const cqId = params.get("cq") || "";
    state.cq.status = ["unexplored", "agent_found", "human_confirmed", "unanswerable"].includes(cqStatus) ? cqStatus : "";
    state.cq.q = (params.get("q") || "").slice(0, 200);
    state.cq.offset = Number.isInteger(cqOffset) && cqOffset >= 0 ? cqOffset : 0;
    state.cq.id = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(cqId) ? cqId.toLowerCase() : null;
    // 변경 검토의 상태 탭: 없으면 처음 열 때처럼 대기 건부터(null), all은 전체(""). 작업·대상 필터는 주소에 남기지 않는다.
    if (state.page === "changes") {
      const status = params.get("status");
      const op = params.get("op") || "";
      const coff = Number(params.get("coff"));
      // 처리 완료 탭은 반영됨·반려됨 중 하나다. 옛 주소의 전체(all)는 반영됨으로 연다.
      state.changesFilter = { status: ["pending", "applied", "rejected"].includes(status) ? status : status === "all" ? "applied" : null, operation: CHANGE_OPERATIONS.includes(op) ? op : "", target: "" };
      const change = params.get("change") || "";
      state.openChangeId = UUID.test(change) ? change.toLowerCase() : null;
      state.urlCollectionOffset = Number.isInteger(coff) && coff > 0 && coff % 20 === 0 ? coff : 0;
    }
    state.selectedId = params.get("type") || null;
    state.tab = TABS.some((t) => t.id === params.get("tab")) ? params.get("tab") : "properties";
    state.includeHidden = params.get("hidden") === "1";
    // 조회 미리보기 조건은 주소에서 복원한다(탭이 조회 미리보기일 때만).
    state.urlPreview = state.selectedId && state.tab === "preview" ? readPreviewUrl(params) : null;
  }

  function writeUrl(replace) {
    const params = new URLSearchParams(location.search);
    const set = (key, value) => (value ? params.set(key, value) : params.delete(key));
    set("page", state.page === "types" ? null : state.page === "definitions" ? "changes" : state.page);
    set("type", state.selectedId);
    set("tab", state.selectedId && state.tab !== "properties" ? state.tab : null);
    set("hidden", state.includeHidden ? "1" : null);
    const onCq = state.page === "cq";
    const onChanges = state.page === "changes";
    set("status", onCq ? state.cq.status : onChanges && state.changesFilter.status ? state.changesFilter.status : null);
    set("change", onChanges ? state.openChangeId : null);
    set("op", onChanges ? state.changesFilter.operation || null : null);
    set("coff", onChanges && state.collectionOffset ? String(state.collectionOffset) : null);
    set("q", onCq ? state.cq.q : null);
    set("offset", onCq && !state.cq.id && state.cq.offset ? String(state.cq.offset) : null);
    set("cq", onCq ? state.cq.id : null);
    const onVocab = state.page === "vocabulary";
    set("vq", onVocab ? state.vocab.query : null);
    set("vk", onVocab ? state.vocab.kind : null);
    set("vo", onVocab ? state.vocab.origin : null);
    set("voff", onVocab && state.vocab.offset ? String(state.vocab.offset) : null);
    set("vterm", onVocab ? state.vocab.open : null);
    const onDefs = state.page === "definitions";
    set("ctab", onDefs && !state.defs.id ? "drafting" : null);
    set("dstatus", null);
    set("doff", onDefs && state.defs.offset ? String(state.defs.offset) : null);
    set("def", onDefs ? state.defs.id : null);
    set("dseq", onDefs && state.defs.id && state.defs.openSeq ? String(state.defs.openSeq) : null);
    const pp = state.page === "types" && state.selectedId && state.tab === "preview" ? previewParams() : null;
    set("pf", pp && pp.from);
    set("pt", pp && pp.to);
    set("pl", pp && pp.limit !== 20 ? String(pp.limit) : null);
    set("po", pp && pp.offset ? String(pp.offset) : null);
    set("pw", pp && pp.filters.length ? JSON.stringify(pp.filters) : null);
    set("pr", pp && pp.run ? "1" : null);
    const url = location.pathname + (params.toString() ? "?" + params.toString() : "");
    if (url === location.pathname + location.search) return;
    const snapshot = { type: state.selectedId, tab: state.tab, hidden: state.includeHidden, cq: { ...state.cq.id ? { id: state.cq.id } : {}, status: state.cq.status, offset: state.cq.offset }, cqFromList: state.page === "cq" && !!state.cq.id && state.cq.fromList === true };
    if (replace) history.replaceState(snapshot, "", url);
    else history.pushState(snapshot, "", url);
  }

  // 저장하지 않은 정의서 작업본은 메모리에만 있으므로 페이지를 떠나기 전에 브라우저 확인을 띄운다.
  window.addEventListener("beforeunload", (event) => {
    if (!Object.values(state.defs.drafts).some((draft) => draft.dirty)) return;
    event.preventDefault();
    event.returnValue = "";
  });

  window.addEventListener("popstate", () => {
    // 뒤로/앞으로로 화면이 바뀌면 열린 대화상자를 닫는다. 남겨 두면 보이지 않는 정의서·타입을 고치게 된다.
    // 주소는 이미 바뀌었으므로 입력 버림 확인 없이 닫는다.
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    const before = { id: state.selectedId, hidden: state.includeHidden };
    readUrl();
    if (state.page === "cq") { loadCq(); renderTypeList(); return; }
    if (state.page === "vocabulary") { loadVocabulary(); renderTypeList(); return; }
    if (state.page === "definitions") { loadDefinitions(); return; }
    if (state.page !== "types") { loadCollection(state.page === "changes" ? state.urlCollectionOffset || 0 : 0); renderTypeList(); return; }
    document.getElementById("include-hidden").checked = state.includeHidden;
    if (before.hidden !== state.includeHidden) loadTypes();
    if (before.id !== state.selectedId) {
      state.preview = null;
      state.banner = null;
      if (state.selectedId) loadDetail(state.selectedId);
      else renderMain();
    } else {
      // 같은 타입에서 조회 조건이 담긴 기록으로 돌아가면 그 조건으로 다시 연다.
      if (state.tab === "preview" && state.urlPreview) state.preview = null;
      state.banner = null;
      renderMain();
    }
    renderTypeList();
  });

  // ── 상단 연결 영역 ─────────────────────────────
  function statusItem(kind, text, tip) {
    return h("span", { class: "status-item" + (kind ? " status-item--" + kind : ""), dataset: tip ? { tip } : undefined, tabindex: tip ? "0" : undefined },
      h("span", { class: "dot", "aria-hidden": "true" }), text);
  }

  function renderStatus() {
    const box = document.getElementById("server-status");
    box.replaceChildren();
    box.append(h("span", { class: "status-addr", text: location.host || "local" }));
    if (state.healthError) {
      box.append(statusItem("danger", "서버 응답 없음", describeError(state.healthError).text));
    } else if (!state.health) {
      box.append(statusItem(null, "서버 확인 중"));
    } else if (state.health.authEnabled === false) {
      box.append(statusItem("warn", "인증 꺼짐 · 메타데이터 즉시 반영", "인증이 꺼져 있어 메타데이터 변경이 바로 반영되고 변경 이력이 기록됩니다. 접근 제어 없이 외부 접속도 받으므로 신뢰된 내부망에서만 사용하세요."));
    } else if (state.health.authEnabled === true) {
      box.append(statusItem("accent", "인증 사용 · 검토 후 반영", "쓰기는 검토 대기 변경으로 만들어지고 승인 권한자가 반영해야 적용됩니다."));
    } else {
      box.append(statusItem(null, "인증 모드 미확인", "서버 상태 응답에서 인증 설정을 확인하지 못했습니다."));
    }
    const mode = state.health && state.health.rdfApprovalMode;
    box.append(statusItem(null, mode === "manual" ? "RDF: 사람 승인 후 반영" : mode === "immediate" ? "RDF: 바로 반영" : "RDF 승인 방식 미확인"));
    if (mode === "manual" && state.health.authEnabled === false) box.append(statusItem("warn", "승인자 신원이 보장되지 않습니다"));
    const ready = state.ready;
    if (ready === "ready") box.append(statusItem("ok", "저장소 준비"));
    else if (ready === "auth") box.append(statusItem("warn", "준비 상태: 인증 필요"));
    else if (ready === "down") box.append(statusItem("danger", "저장소 불가", "저장소 준비 상태 확인이 실패했습니다. 데이터베이스 연결과 필요한 컬럼 적용 여부를 확인하세요."));
    else if (ready === "error") box.append(statusItem("danger", "준비 상태 확인 실패"));
    else box.append(statusItem(null, "준비 상태 확인 중"));

    const tokenForm = document.getElementById("token-form");
    const tokenFormWasHidden = tokenForm.hidden;
    tokenForm.hidden = !(state.health && state.health.authEnabled !== false);
    document.getElementById("mock-flag").hidden = !api.isMock();
    if (tokenFormWasHidden !== tokenForm.hidden) {
      // 목록의 401이 상태 응답보다 먼저 도착하면 입력란이 숨겨진 상태의 안내를 이미 그렸을 수 있다.
      const typesNeedAuth = state.typesError?.status === 401;
      if (typesNeedAuth) renderTypeList();
      if (state.page === "types" && !state.selectedId
        && (typesNeedAuth || state.connectionsError?.status === 401)) renderMain();
    }
  }

  async function loadServer() {
    const seq = ++state.seq.server;
    try {
      const health = await api.health();
      if (seq !== state.seq.server) return;
      state.health = health;
      state.healthError = null;
    } catch (error) {
      if (seq !== state.seq.server) return;
      state.healthError = error;
    }
    renderStatus();
    let ready;
    try {
      await api.ready();
      ready = "ready";
    } catch (error) {
      ready = error.status === 401 || error.status === 403 ? "auth" : error.status === 503 ? "down" : "error";
    }
    // 토큰을 연달아 적용해도 늦게 도착한 이전 응답이 최신 상태를 덮어쓰지 않는다.
    if (seq !== state.seq.server) return;
    state.ready = ready;
    renderStatus();
  }

  // ── 목록 ─────────────────────────────
  async function loadTypes() {
    const seq = ++state.seq.types;
    state.typesLoading = true;
    renderTypeList();
    // 한쪽이 실패해도 다른 쪽 결과는 버리지 않는다(타입 목록 실패 때 연결 목록이 빈 것처럼 보이던 문제).
    const [typesResult, connectionsResult] = await Promise.allSettled([api.listTypes(state.includeHidden), api.connections()]);
    if (seq !== state.seq.types) return;
    if (connectionsResult.status === "fulfilled") {
      state.connections = connectionsResult.value || [];
      state.connectionsError = null;
    } else {
      state.connectionsError = connectionsResult.reason;
    }
    if (typesResult.status === "fulfilled") {
      state.types = (typesResult.value || []).slice().sort((a, b) => String(a.name).localeCompare(String(b.name), "ko"));
      state.typesError = null;
    } else {
      state.typesError = typesResult.reason;
      state.types = [];
    }
    state.typesLoading = false;
    renderTypeList();
    // 상세 머리의 연결 이름도 목록과 같은 응답을 쓰므로 다시 그린다.
    if (!state.selectedId || state.detail) renderMain();
  }

  function guardSummary(type) {
    const c = constraintOf(type);
    const guide = !!c.guide || type.hasQueryGuide === true || state.guideKnown[type.id] === true;
    const limited = !!c.rangePropertyId || c.maxHops === 0;
    if (!limited && !guide) return null;
    const parts = [];
    if (c.rangePropertyId) parts.push("범위 " + RANGE_CONDITION_LABEL[c.rangeCondition] + " " + (c.maxRangeDays ? c.maxRangeDays + "일" : "기간 미정"));
    if (c.maxHops === 0) parts.push("관계 탐색 안 함");
    if (guide) parts.push("조회 안내");
    return (limited ? "조회 제약: " : "") + parts.join(" · ");
  }

  function renderTypeList() {
    // 좁은 화면에서 타입 목록 펼치기는 객체 타입 화면에서만 보인다(CSS가 이 표시를 쓴다).
    document.body.dataset.page = state.page;
    const list = document.getElementById("type-list");
    const count = document.getElementById("type-count");
    const focused = document.activeElement && document.activeElement.closest ? document.activeElement.closest("#type-list [role=option]") : null;
    const focusedId = focused ? focused.dataset.id : null;
    list.replaceChildren();
    if (state.typesLoading && !state.types.length) {
      for (let i = 0; i < 6; i += 1) {
        list.append(h("li", { class: "type-item", "aria-hidden": "true" }, h("span", { class: "skeleton" })));
      }
      count.textContent = "";
      return;
    }
    if (state.typesError) {
      list.append(h("li", { class: "type-list__empty" }, errorNotice(state.typesError, [
        h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadTypes }, "다시 시도"),
      ])));
      count.textContent = "";
      return;
    }
    const term = state.search.trim().toLowerCase();
    const rows = state.types.filter((t) => !term || String(t.name).toLowerCase().includes(term) || String(t.apiName).toLowerCase().includes(term));
    count.textContent = term ? rows.length + "/" + state.types.length : String(state.types.length);
    count.setAttribute("aria-label", "타입 " + count.textContent + "개");
    if (!rows.length) {
      list.append(h("li", { class: "type-list__empty", text: term ? "검색 결과가 없습니다" : "등록된 타입이 없습니다" }));
      return;
    }
    rows.forEach((type) => {
      const hidden = !isVisible(type);
      const guard = guardSummary(type);
      const item = h("li", {
        class: "type-item" + (hidden ? " type-item--hidden" : ""),
        role: "option",
        "aria-selected": type.id === state.selectedId ? "true" : "false",
        dataset: { id: type.id },
        onclick: () => selectType(type.id),
        onkeydown: (event) => onTypeKey(event, type.id),
      },
      h("span", { class: "type-item__name", text: type.name }),
      h("span", { class: "type-item__api", text: type.apiName }),
      h("span", { class: "type-item__flags" },
        hidden ? badge("숨김", "hidden") : null,
        unconfirmedBadge(type),
        guard ? h("span", { class: "badge badge--guard", dataset: { tip: guard }, "aria-label": guard }, icon("shield")) : null));
      list.append(item);
    });
    // 목록은 Tab 한 번으로 들어오고 화살표로 이동한다(선택 항목 또는 첫 항목만 tabindex=0).
    const options = Array.from(list.querySelectorAll("[role=option]"));
    const current = options.find((o) => o.getAttribute("aria-selected") === "true") || options[0];
    options.forEach((o) => o.setAttribute("tabindex", o === current ? "0" : "-1"));
    // 목록을 통째로 다시 그려도 키보드 사용자가 같은 항목에 머문다.
    const again = focusedId && options.find((o) => o.dataset.id === focusedId);
    if (again) again.focus({ preventScroll: true });
  }

  function onTypeKey(event, id) {
    const items = Array.from(document.querySelectorAll("#type-list [role=option]"));
    const index = items.indexOf(event.currentTarget);
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      selectType(id);
    } else if (event.key === "ArrowDown" && items[index + 1]) {
      event.preventDefault();
      items[index + 1].focus();
    } else if (event.key === "ArrowUp" && items[index - 1]) {
      event.preventDefault();
      items[index - 1].focus();
    }
  }

  function closeSidebarList() {
    const sidebar = document.querySelector(".sidebar");
    if (!sidebar || !sidebar.classList.contains("sidebar--open")) return;
    sidebar.classList.remove("sidebar--open");
    const toggle = document.getElementById("sidebar-toggle");
    toggle.setAttribute("aria-expanded", "false");
    toggle.textContent = "타입 목록 펼치기";
  }

  function selectType(id, tab = "properties") {
    closeSidebarList();
    if (id === state.selectedId && state.page === "types") return;
    state.page = "types";
    state.collectionSeq++;
    state.selectedId = id;
    state.tab = tab;
    state.preview = null;
    state.urlPreview = null;
    state.banner = null;
    writeUrl(false);
    renderTypeList();
    if (id) loadDetail(id);
    else renderMain();
  }

  // ── 상세 로드 ─────────────────────────────
  async function loadDetail(id, keepBanner) {
    const seq = ++state.seq.detail;
    state.detailLoading = true;
    state.detailError = null;
    if (!keepBanner) state.banner = null;
    if (!state.detail || state.detail.objectType.id !== id) state.detail = null;
    state.revisions = null;
    targetPkCache.clear();
    renderMain();
    try {
      const detail = await api.typeDetail(id);
      // 늦게 도착한 이전 타입 응답은 버린다.
      if (seq !== state.seq.detail || state.selectedId !== id) return;
      state.detail = detail;
      const knownGuide = !!detail.objectType[F.guide];
      if (state.guideKnown[detail.objectType.id] !== knownGuide) {
        state.guideKnown[detail.objectType.id] = knownGuide;
        renderTypeList();
      }
      // ?type=apiName 딥링크는 id로 바꿔 사이드바 선택 표시와 주소를 맞춘다.
      if (detail.objectType.id !== state.selectedId) {
        state.selectedId = detail.objectType.id;
        writeUrl(true);
        renderTypeList();
      }
    } catch (error) {
      if (seq !== state.seq.detail || state.selectedId !== id) return;
      state.detail = null;
      state.detailError = error;
    }
    state.detailLoading = false;
    renderMain();
    if (state.detail) loadRevisions(id, seq);
  }

  async function loadRevisions(id, seq) {
    try {
      const data = await api.revisions(id, 10);
      if (seq !== state.seq.detail) return;
      state.revisions = data;
      state.revisionsError = null;
    } catch (error) {
      if (seq !== state.seq.detail) return;
      state.revisionsError = error;
    }
    if (state.tab === "history") renderMain();
  }

  function reloadSelected() {
    if (state.page === "cq") { loadCq(); return; }
    if (state.page === "vocabulary") { loadVocabulary(); return; }
    // 정의서 충돌 뒤 "최신 상태 다시 불러오기": 이전 revision 기준 작업본을 버리고 서버 상태를 읽는다.
    if (state.page === "definitions") { if (state.defs.id) delete state.defs.drafts[state.defs.id]; loadDefinitions(); return; }
    if (state.page !== "types") { loadCollection(state.collectionOffset); return; }
    if (state.selectedId) loadDetail(state.selectedId, false);
    loadTypes();
  }

  // ── 쓰기 결과 처리 ─────────────────────────────
  function typeNameOf(id) {
    if (state.detail && state.detail.objectType.id === id) return state.detail.objectType.name;
    const found = (state.types || []).find((t) => t.id === id);
    return found ? found.name : "";
  }

  async function runWrite(action, label) {
    const typeId = state.selectedId;
    // 저장하는 동안 다른 타입으로 옮겨도 알림에는 저장한 타입의 이름이 붙는다.
    const subject = typeNameOf(typeId);
    const named = subject ? subject + " · " + label : label;
    const result = await action();
    if (result.state === "pending") {
      toast("info", named + ": 검토 대기 변경이 만들어졌습니다. 승인 권한자가 반영하기 전까지 화면 값은 바뀌지 않습니다." + (result.changeId ? " (" + shortId(result.changeId) + ")" : ""), 8000);
      loadPendingCount();
      if (typeId) renderMain();
      return result;
    }
    // 저장하는 동안 다른 타입으로 옮겼다면 그 타입의 로딩을 끊지 않는다(응답이 서로의 seq를 무효로 만들어 화면이 멈추던 문제).
    if (typeId && state.selectedId === typeId) await loadDetail(typeId, true);
    await loadTypes();
    if (state.detail && state.selectedId === state.detail.objectType.id && !isVisible(state.detail.objectType) && !state.includeHidden) {
      // 보고 있던 타입을 숨기면 목록에서 사라져 위치를 잃으므로 숨김 포함을 켠다.
      state.includeHidden = true;
      document.getElementById("include-hidden").checked = true;
      writeUrl(true);
      toast("info", "숨긴 타입이 목록에 계속 보이도록 '숨김 포함'을 켰습니다");
      await loadTypes();
    }
    const revision = result.revision || (state.detail && state.selectedId === state.detail.objectType.id && state.detail.objectType.revision);
    state.banner = null;
    renderMain();
    toast("ok", named + " — 반영했습니다" + (revision ? " (변경 번호 " + revision + ")" : ""));
    return result;
  }

  async function inlineWrite(action, label) {
    try {
      await runWrite(action, label);
    } catch (error) {
      state.banner = { typeId: state.selectedId, node: errorNotice(error) };
      renderMain();
    }
  }

  // ── 본문 렌더 ─────────────────────────────
  const main = document.getElementById("main");

  function renderMain() {
    hideTip();
    // 정의서(작성 중·상세)와 변경 목록은 한 메뉴 "변경"의 화면이다.
    const current = state.page === "definitions" ? "changes" : state.page;
    for (const [id, page] of [["home-link", "types"], ["rdf-link", "rdf"], ["vocab-link", "vocabulary"], ["changes-link", "changes"], ["cq-link", "cq"]]) {
      const link = document.getElementById(id);
      if (current === page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    // 다시 그린 뒤에도 키보드 사용자가 같은 컨트롤에 머물게 한다.
    // 다시 불러오는 동안(로딩 표) 컨트롤이 사라지면 키를 남겨 두었다가 같은 화면의 다음 렌더에서 되찾는다.
    const active = main.contains(document.activeElement) ? document.activeElement : null;
    const activeKey = active && (active.dataset.key || active.id || active.getAttribute("aria-label"));
    // 보류 키는 사용자가 다른 컨트롤로 옮겨 가지 않았을 때만 쓰고, 다시 남기는 것은 한 번만 한다.
    const idle = !document.activeElement || document.activeElement === document.body || document.activeElement === main;
    const pendingKey = idle && pendingFocus && pendingFocus.page === state.page ? pendingFocus.key : null;
    const focusKey = activeKey || pendingKey;
    pendingFocus = null;
    renderMainContent();
    if (focusKey) {
      const again = Array.from(main.querySelectorAll("[data-key]")).find((el) => el.dataset.key === focusKey)
        || document.getElementById(focusKey)
        || Array.from(main.querySelectorAll("[aria-label]")).find((el) => el.getAttribute("aria-label") === focusKey);
      if (again) again.focus({ preventScroll: true });
      else if (activeKey) pendingFocus = { key: focusKey, page: state.page };
    }
  }
  let pendingFocus = null;

  function renderMainContent() {
    main.replaceChildren();
    main.classList.remove("main--pv-collapsed");
    main.classList.remove("main--fit"); // 표가 남은 화면 높이를 쓰는 화면(조회 결과·목록)만 다시 켠다
    if (state.page === "cq") { renderCq(); return; }
    if (state.page === "vocabulary") { renderVocabulary(); return; }
    if (state.page === "definitions") { renderDefinitions(); return; }
    if (state.page !== "types") { renderCollection(); return; }
    if (!state.selectedId) {
      renderOverview();
      return;
    }
    if (state.detailError) {
      main.append(h("div", { class: "page-head" }, h("div", { class: "page-head__text" }, h("h1", { class: "page-title", text: "타입 상세" }))));
      main.append(errorNotice(state.detailError, [
        h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => loadDetail(state.selectedId) }, "다시 시도"),
        h("button", { class: "btn btn--ghost btn--sm", type: "button", onclick: () => selectType(null) }, "목록으로"),
      ]));
      return;
    }
    if (!state.detail) {
      main.append(h("div", { class: "detail-skeleton", "aria-busy": "true", role: "status", "aria-label": "타입 상세 불러오는 중" },
        h("span", { class: "skeleton skeleton--title" }),
        h("span", { class: "skeleton skeleton--line" }),
        h("div", { class: "table-box table-box--fill" })));
      return;
    }
    renderDetail();
  }

  function renderOverview() {
    const types = state.types;
    const hiddenCount = types.filter((t) => !isVisible(t)).length;
    const guarded = types.filter((t) => guardSummary(t)).length;
    main.append(
      h("div", { class: "page-head" },
        h("div", { class: "page-head__text" },
          h("h1", { class: "page-title", text: "객체 타입" }),
          h("div", { class: "page-sub", text: "메타데이터만 관리합니다. 외부 DB 행은 변경하지 않습니다." })),
        h("div", { class: "toolbar" },
          iconButton({ icon: "refresh", label: "목록 새로고침", onClick: () => { loadServer(); loadTypes(); }, size: "md" }),
          h("span", { class: "toolbar__sep", "aria-hidden": "true" }),
          h("button", { class: "btn btn--primary", type: "button", onclick: () => openTypeDialog() }, icon("plus"), "타입 등록"))),
      h("dl", { class: "summary" },
        stat("타입", state.typesLoading || state.typesError ? "–" : types.length, state.includeHidden ? "숨김 포함" : null),
        stat("숨김", state.includeHidden ? hiddenCount : "–", state.includeHidden ? null : "사이드바에서 숨김 포함을 켜면 집계됩니다"),
        stat("조회 제약", state.typesLoading || state.typesError ? "–" : guarded),
        stat("데이터 소스 연결", state.typesLoading || state.connectionsError ? "–" : state.connections.length)),
    );

    main.append(h("section", { class: "section", "aria-labelledby": "types-h" },
      h("div", { class: "section__head" }, h("h2", { class: "section__title", id: "types-h", text: "타입 목록" })),
      state.typesError
        ? errorNotice(state.typesError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadTypes }, "다시 시도")])
        : typesTable()));

    main.append(h("section", { class: "section", "aria-labelledby": "conn-h" },
      h("div", { class: "section__head" },
        h("h2", { class: "section__title", id: "conn-h", text: "데이터 소스 연결" }),
        h("span", { class: "section__hint", text: "접속 정보는 저장 후 다시 표시하지 않습니다" }),
        h("span", { class: "spacer" }),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "conn-create" }, onclick: () => openConnectionDialog() }, icon("plus"), "연결 등록")),
      state.connectionsError
        ? errorNotice(state.connectionsError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadTypes }, "다시 시도")])
        : connectionsTable()));
  }

  function stat(label, value, hint) {
    return h("div", { class: "summary__item" },
      h("dt", { text: label }),
      h("dd", null, h("span", { class: "summary__value", text: String(value) }), hint ? h("span", { class: "summary__hint", text: hint }) : null));
  }

  function connectionName(id) {
    const c = state.connections.find((x) => x.id === id);
    if (c) return c.name + " (" + c.apiName + ")";
    return id ? "(연결 정보를 불러오지 못함)" : "–";
  }

  function typesTable() {
    const rows = state.types;
    const table = h("table", { class: "table table--wide" },
      colgroup(["21%", "17%", "30%", "22%", "10%"]),
      h("thead", null, h("tr", null, th("표시 이름"), th("API 이름"), th("데이터 소스"), th("조회 제약"), th("상태"))));
    const body = h("tbody");
    if (state.typesLoading) fillSkeleton(body, 5, 4);
    else if (state.typesError) body.append(emptyRow(5, "타입 목록을 불러오지 못했습니다"));
    else if (!rows.length) body.append(emptyRow(5, "등록된 타입이 없습니다. 타입 등록으로 시작하세요."));
    rows.forEach((t) => {
      const guard = guardSummary(t);
      body.append(h("tr", { class: "row-2" + (isVisible(t) ? "" : " is-hidden") },
        h("td", null, h("button", { class: "link-btn", type: "button", text: t.name, title: t.name, onclick: () => selectType(t.id) })),
        tdText(t.apiName, "mono"),
        h("td", { class: "cell-wrap", title: connectionName(t.datasourceConnectionId) + (t.datasourceTable ? " · " + (t.datasourceSchema ? t.datasourceSchema + "." : "") + t.datasourceTable : "") },
          h("span", { class: "cell-name cell-code", text: t.datasourceTable ? (t.datasourceSchema ? t.datasourceSchema + "." : "") + t.datasourceTable : "–" }),
          h("span", { class: "cell-desc", text: connectionName(t.datasourceConnectionId) })),
        h("td", { title: guard ? guard.replace("조회 제약: ", "") : null }, guard ? badge(guard.replace("조회 제약: ", ""), "guard", "shield") : h("span", { class: "muted", text: "없음" }), unconfirmedBadge(t)),
        h("td", null, isVisible(t) ? badge("표시", "outline") : badge("숨김", "hidden", "eyeOff"))));
    });
    table.append(body);
    return h("div", { class: "table-box", tabindex: "0", "aria-label": "타입 목록 표" }, table);
  }

  // 타입 목록을 못 읽었으면 사용 수를 0으로 단정하지 않는다(삭제 가능한 것처럼 보이던 문제).
  function connectionUsage(types, typesError, connectionId) {
    if (typesError) return null;
    return types.filter((t) => t.datasourceConnectionId === connectionId).length;
  }

  function connectionsTable() {
    const table = h("table", { class: "table table--wide" },
      colgroup(["28%", "30%", "104px", "14%", "88px"]),
      h("thead", null, h("tr", null, th("API 이름"), th("이름"), th("DB"), th("타입 수", "num"),
        h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))));
    const body = h("tbody");
    if (state.typesLoading) fillSkeleton(body, 5, 2);
    else if (!state.connections.length) body.append(emptyRow(5, state.typesLoading ? "불러오는 중" : "등록된 연결이 없습니다. 연결 등록으로 시작하세요."));
    state.connections.forEach((c) => {
      const used = connectionUsage(state.types, state.typesError, c.id);
      const unknown = used === null;
      body.append(h("tr", null, tdText(c.apiName, "mono"), tdText(c.name), h("td", null, badge(String(c.dbType || "").toUpperCase(), "outline")),
        unknown ? h("td", { class: "num", title: "타입 목록을 불러오지 못해 확인할 수 없습니다" }, h("span", { class: "cell-null", text: "확인 불가" })) : tdText(String(used), "num"),
        h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
          iconButton({ icon: "pencil", label: "연결 편집: " + c.name, key: "conn-edit:" + c.apiName, onClick: () => openConnectionDialog(c) }),
          iconButton({
            icon: "trash", danger: true, label: "연결 삭제: " + c.name, key: "conn-delete:" + c.apiName,
            tip: unknown ? "타입 목록을 불러오지 못해 사용 여부를 확인할 수 없어 삭제할 수 없습니다" : used ? "사용 중인 타입 " + used + "개가 있어 삭제할 수 없습니다" : "연결 삭제",
            disabled: unknown || used > 0, onClick: () => confirmDeleteConnection(c),
          })))));
    });
    table.append(body);
    return h("div", { class: "table-box", tabindex: "0", "aria-label": "데이터 소스 연결 표" }, table);
  }

  function colgroup(widths) {
    return h("colgroup", null, widths.map((w) => h("col", { width: w })));
  }
  function thTip(text, tip, cls) {
    return h("th", { scope: "col", class: cls, tabindex: "0", dataset: { tip }, text });
  }
  function th(text, cls) {
    return h("th", { scope: "col", class: cls, text });
  }
  function tdText(text, cls) {
    const value = text === null || text === undefined || text === "" ? "–" : String(text);
    return h("td", { class: cls, title: value, text: value });
  }
  function emptyRow(span, text) {
    return h("tr", { class: "table-empty" }, h("td", { colspan: String(span), class: "table-empty" }, h("span", { class: "table-empty__text", text })));
  }
  // 로딩 행은 tbody에 직접 채운다. 배열을 돌려주는 함수는 네이티브 append에 넘기면
  // "[object HTMLTableRowElement]"로 찍히므로 이 형태만 쓴다(AGENT-345).
  function fillSkeleton(tbody, cols, rows) {
    for (let r = 0; r < rows; r += 1) {
      const tr = h("tr", { "aria-hidden": "true" });
      for (let c = 0; c < cols; c += 1) tr.append(h("td", null, h("span", { class: "skeleton" })));
      tbody.append(tr);
    }
    tbody.setAttribute("aria-busy", "true");
  }

  // ── 상세 ─────────────────────────────
  // 숨길 수 없는 이유를 표에 바로 보이는 짧은 글자로 적는다(자세한 설명은 마우스·키보드 설명).
  function lockShort(prop) {
    const type = state.detail.objectType;
    if (prop.isPrimaryKey) return "PK 고정";
    if (prop.isTitle) return "제목 고정";
    if (type[F.rangeProperty] === prop.id) return "범위 고정";
    return "관계 고정";
  }

  function lockReason(prop) {
    const type = state.detail.objectType;
    if (prop.isPrimaryKey) return "기본 키(PK) 속성은 숨길 수 없습니다";
    if (prop.isTitle) return "제목 속성은 숨길 수 없습니다";
    if (type[F.rangeProperty] === prop.id) return "조회 범위 속성은 숨길 수 없습니다. 조회 제약을 먼저 해제하세요";
    if ((state.detail.links || []).some((l) => l.viaPropertyId === prop.id)) return "관계 연결 속성은 숨길 수 없습니다";
    return null;
  }

  function renderDetail() {
    const { objectType: type, properties } = state.detail;
    const hidden = !isVisible(type);
    const visibleProps = properties.filter(isVisible).length;
    state.constraintDirty = null;

    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" },
        h("h1", { class: "page-title" }, h("span", { text: type.name }), hidden ? badge("숨김 타입", "hidden", "eyeOff") : null),
        h("div", { class: "page-sub" },
          h("span", { class: "mono", text: type.apiName, dataset: { tip: "API 이름은 변경할 수 없습니다" }, tabindex: "0" }),
          h("span", { text: "변경 번호 " + type.revision, dataset: { tip: "타입·속성·관계를 바꿀 때마다 1씩 올라갑니다" }, tabindex: "0" }),
          h("span", { text: connectionName(type.datasourceConnectionId) }),
          h("span", { class: "mono", text: (type.datasourceSchema ? type.datasourceSchema + "." : "") + (type.datasourceTable || "") })),
        type.description ? h("div", { class: "page-desc page-desc--md" }, mdView(type.description)) : null),
      h("div", { class: "toolbar" },
        iconButton({ icon: "pencil", label: "타입 정보 편집", onClick: () => openTypeDialog(type), size: "md" }),
        iconButton({
          icon: hidden ? "eye" : "eyeOff", size: "md", key: "type-vis",
          label: hidden ? "타입 다시 표시" : "타입 숨기기",
          tip: hidden ? "타입 다시 표시: 에이전트 조회 목록에 다시 나타납니다" : "타입 숨기기: 에이전트 조회에서 제외됩니다(관리 화면에는 남음)",
          onClick: () => inlineWrite(() => api.setTypeVisible(type.id, type.revision, hidden), hidden ? "타입 표시" : "타입 숨김"),
        }),
        h("span", { class: "toolbar__sep", "aria-hidden": "true" }),
        iconButton({ icon: "refresh", label: "상세 새로고침", onClick: () => loadDetail(type.id, false), size: "md" }))));

    main.append(guardLine(type));

    if (state.banner && state.banner.typeId === type.id) {
      main.append(h("div", { class: "banner-slot" }, state.banner.node));
    }

    const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "타입 상세" });
    TABS.forEach((t) => {
      const selected = t.id === state.tab;
      tabs.append(h("button", {
        class: "tab", role: "tab", type: "button", id: "tab-" + t.id,
        "aria-selected": selected ? "true" : "false", "aria-controls": "panel",
        tabindex: selected ? "0" : "-1",
        onclick: () => setTab(t.id),
        onkeydown: onTabKey,
      }, t.label,
      t.id === "properties" ? h("span", { class: "count", text: visibleProps + "/" + properties.length }) : null,
      // 자기 참조 관계는 정방향·역방향 두 행으로 보이므로 행 수로 센다.
      t.id === "links" ? h("span", { class: "count", text: String((state.detail.links || []).reduce((n, l) => n + (l.sourceTypeId === type.id ? 1 : 0) + (l.targetTypeId === type.id ? 1 : 0), 0)) }) : null));
    });
    main.append(tabs);

    const panel = h("div", { class: "tab-panel", role: "tabpanel", id: "panel", "aria-labelledby": "tab-" + state.tab, tabindex: "-1" });
    if (state.tab === "properties") renderProperties(panel);
    else if (state.tab === "links") renderLinks(panel);
    else if (state.tab === "constraint") renderConstraint(panel);
    else if (state.tab === "preview") renderPreview(panel);
    else renderHistory(panel);
    main.append(panel);
  }

  function onTabKey(event) {
    const ids = TABS.map((t) => t.id);
    const index = ids.indexOf(state.tab);
    let next = null;
    if (event.key === "ArrowRight") next = ids[(index + 1) % ids.length];
    if (event.key === "ArrowLeft") next = ids[(index - 1 + ids.length) % ids.length];
    if (event.key === "Home") next = ids[0];
    if (event.key === "End") next = ids[ids.length - 1];
    if (!next) return;
    event.preventDefault();
    if (setTab(next)) document.getElementById("tab-" + next).focus();
  }

  // 저장하지 않은 조회 제약 입력이 있으면 확인을 받고 이동한다. 이동했으면 true.
  function setTab(id) {
    if (id === state.tab) return true;
    if (state.tab === "constraint" && state.constraintDirty && state.constraintDirty()) {
      openDialog({
        title: "저장하지 않은 변경이 있습니다", danger: true, submitLabel: "버리고 이동",
        body: h("p", { text: "조회 제약 탭에서 입력한 내용이 아직 저장되지 않았습니다. 이동하면 입력한 내용이 사라집니다." }),
        onSubmit: async () => { switchTab(id); return false; },
      });
      return false;
    }
    switchTab(id);
    return true;
  }

  // "제약 설정"으로 탭을 바꾸면 누른 단추가 다시 그려져 사라지므로 포커스를 조회 제약 탭으로 옮긴다.
  function focusConstraintTab() {
    if (setTab("constraint")) { const tab = document.getElementById("tab-constraint"); if (tab) tab.focus(); }
  }

  function switchTab(id) {
    state.tab = id;
    state.banner = null;
    writeUrl(false);
    renderMain();
  }

  function guardLine(type) {
    const c = constraintOf(type);
    const range = state.detail.properties.find((p) => p.id === c.rangePropertyId);
    if (!c.rangePropertyId && c.maxHops !== 0) {
      // 조회 안내만 있는 타입을 "제약 없음"으로 보이지 않게 한다(안내 글 자체는 조회 제약 탭에서 본다).
      const conditionText = type.queryConstraintError
        ? "저장된 조회 제약을 읽을 수 없습니다 · 다시 설정하세요"
        : c.rangeCondition === "unconfirmed"
          ? "조회 조건 미확인 · 기간 조건이 필요한지 아직 정하지 않았습니다"
          : "기간 조건 필요 없음";
      return h("div", { class: "guard-line guard-line--off", "aria-label": "조회 제약 요약" },
        h("span", { class: "guard-line__icon" }, icon("shieldOff")),
        conditionText + (c.guide ? " · 조회 안내 있음" : "") + " · 관계 탐색 제한은 없습니다",
        h("span", { class: "spacer" }),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: focusConstraintTab }, "제약 설정"));
    }
    const tokens = [];
    if (c.rangePropertyId) {
      tokens.push(h("span", { class: "guard-token" }, "범위 " + RANGE_CONDITION_LABEL[c.rangeCondition], h("span", { class: "mono", text: range ? range.apiName : c.rangePropertyId })));
      tokens.push(h("span", { class: "guard-sep", "aria-hidden": "true", text: "/" }));
      tokens.push(h("span", { class: "guard-token" }, "최대", h("b", { text: orDash(c.maxRangeDays) }), "일"));
    }
    if (c.maxHops === 0) {
      if (tokens.length) tokens.push(h("span", { class: "guard-sep", "aria-hidden": "true", text: "/" }));
      tokens.push(h("span", { class: "guard-token" }, "관계 탐색", h("b", { text: "안 함" })));
    }
    if (c.guide) {
      tokens.push(h("span", { class: "guard-sep", "aria-hidden": "true", text: "/" }));
      tokens.push(h("span", { class: "guard-token" }, "조회 안내", h("b", { text: "있음" })));
    }
    return h("div", { class: "guard-line", "aria-label": "조회 제약 요약" },
      h("span", { class: "guard-line__icon" }, icon("shield")),
      tokens,
      h("span", { class: "spacer" }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: focusConstraintTab }, "제약 설정"));
  }

  // 속성 탭
  function renderProperties(panel) {
    const { objectType: type, properties } = state.detail;
    panel.append(h("div", { class: "section__head" },
      h("span", { class: "section__hint", text: "숨김 속성은 에이전트 조회 결과와 필터 대상에서 빠집니다. 관리 화면에서는 계속 보이며 다시 켤 수 있습니다." }),
      h("span", { class: "spacer" }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => openPropertyDialog(type) }, icon("plus"), "속성 등록")));

    const table = h("table", { class: "table table--wide" },
      colgroup(["21%", "19%", "104px", "14%", "19%", "112px", "108px"]),
      h("thead", null, h("tr", null, th("이름"), th("API 이름"), th("자료형"), th("역할"), th("물리 컬럼"), th("표시"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))));
    const body = h("tbody");
    if (!properties.length) body.append(emptyRow(7, "속성이 없습니다"));
    properties.forEach((prop) => {
      const visible = isVisible(prop);
      const lock = lockReason(prop);
      const roles = [];
      if (prop.isPrimaryKey) roles.push(badge("PK", "pk"));
      if (prop.isTitle) roles.push(badge("제목", "title"));
      if (type[F.rangeProperty] === prop.id) roles.push(h("span", { class: "badge badge--guard", dataset: { tip: "조회 범위 속성" }, tabindex: "0", "aria-label": "조회 범위 속성" }, icon("clock"), "범위"));
      if ((state.detail.links || []).some((l) => l.viaPropertyId === prop.id)) roles.push(badge("관계", "outline"));
      if (!roles.length && prop.required) roles.push(badge("필수", "outline"));
      const visCell = lock
        ? h("span", { class: "vis-state vis-state--locked", dataset: { tip: lock }, tabindex: "0", "aria-label": "고정: " + lock }, icon("lock"), lockShort(prop))
        : visible
          ? h("span", { class: "vis-state" }, icon("eye"), "표시")
          : h("span", { class: "vis-state vis-state--hidden" }, icon("eyeOff"), "숨김");
      body.append(h("tr", { class: visible ? "" : "is-hidden" },
        nameCell(prop.name, prop.description),
        tdText(prop.apiName, "mono"),
        h("td", null, badge(prop.dataType, TYPE_KIND[prop.dataType])),
        h("td", null, h("span", { class: "cell-badges" }, roles)),
        tdText(prop.datasourceColumn, "mono"),
        h("td", null, visCell),
        h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
          iconButton({
            icon: visible ? "eyeOff" : "eye",
            label: (visible ? "숨기기: " : "다시 표시: ") + prop.name,
            tip: lock ? lock : visible ? "속성 숨기기" : "속성 다시 표시",
            disabled: !!lock && visible,
            key: "vis-" + prop.id,
            onClick: () => inlineWrite(() => api.setPropertyVisible(type.id, prop.id, type.revision, !visible), (visible ? "속성 숨김 " : "속성 표시 ") + prop.name),
          }),
          iconButton({ icon: "pencil", label: "속성 편집: " + prop.name, tip: "속성 편집", key: "prop-edit-" + prop.id, onClick: () => openPropertyDialog(type, prop) }),
          iconButton({
            icon: "trash", danger: true, label: "속성 삭제: " + prop.name,
            tip: lock ? lock.replace("숨길", "삭제할") : "속성 삭제",
            disabled: !!lock,
            onClick: () => confirmDeleteProperty(type, prop),
          })))));
    });
    table.append(body);
    panel.append(h("div", { class: "table-box table-box--fill", tabindex: "0", "aria-label": "속성 표" }, table));
  }

  // 이름 아래에 설명을 한 줄로 보여 준다(전체 내용은 title).
  function nameCell(name, description) {
    return h("td", { title: description ? name + " — " + description : name },
      h("span", { class: "cell-name", text: name }),
      description ? h("span", { class: "cell-desc", text: description }) : null);
  }

  // 관계 탭. 수정·삭제는 현재 타입이 source인 관계만 가능하다(revision이 source 타입 기준).
  const CARDINALITIES = [["many_to_one", "여러 개 → 하나"], ["one_to_one", "하나 → 하나"]];
  const INVERSE_CARDINALITY = { many_to_one: "하나 → 여러 개" };
  const INVERSE_LOCK = "역방향 관계입니다. 수정·삭제는 관계를 시작하는 쪽 타입에서 합니다";

  // ── 복합 PK 대상 관계 도우미(AGENT-346). 순수 함수이며 테스트가 이 구간을 잘라 Node로 실행한다 ──
  function joinPairs(link) {
    return link && link.joinKeys && link.joinKeys.length ? link.joinKeys : null;
  }

  // 연결 속성 짝 표기 규칙(LITE-UI-36): 화살표 왼쪽은 언제나 지금 보는 화면 타입의 속성이다.
  // 정방향은 "내 속성 → 대상 PK", 역방향은 "내 PK ← 상대 타입.상대 연결 속성"이다. 짝마다 한 줄을 돌려준다.
  // extra.targetPk: 단일 키 정방향의 대상 PK apiName(모르면 연결 속성만), extra.ownPk: 단일 키 역방향의 이 타입 PK apiName.
  function pairLines(link, forward, extra, prefix) {
    const ex = extra || {};
    const pre = prefix || "";
    const pairs = joinPairs(link) || [{ viaPropertyApiName: link.viaPropertyApiName, targetPropertyApiName: forward ? ex.targetPk : ex.ownPk }];
    return pairs.map((k) => {
      const via = k.viaPropertyApiName;
      const target = k.targetPropertyApiName;
      if (forward) return target ? pre + via + " → " + target : pre + via;
      return (target || "(PK)") + " ← " + (link.sourceTypeName || link.sourceTypeApiName || "상대 타입") + "." + via;
    });
  }

  // 연결 속성 표시: 짝 표기 규칙(pairLines)을 ", "로 잇는다.
  function viaText(link, prefix, forward, extra) {
    return pairLines(link, forward !== false, extra, prefix).join(", ");
  }

  // 결과 행에서 복합 관계의 모든 연결 값을 대상 PK별 eq 조건으로 만든다. 값 하나라도 없으면 대상이 없으므로 null.
  function compositeFilters(link, row) {
    const pairs = joinPairs(link);
    const values = (row && row.properties) || {};
    if (!pairs) return null;
    const filters = [];
    for (const k of pairs) {
      const v = values[k.viaPropertyApiName];
      if (v === undefined || v === null || v === "") return null;
      filters.push([k.targetPropertyApiName, "eq", String(v)]);
    }
    // 서버의 PK 순서(api_name 오름차순)로 맞춘다: shipId = SH-2, lineNo = 2.
    return filters.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  }

  // 키 값 하나를 서버 instance_id 규칙(Python quote safe="")대로 인코딩한다.
  function encodeKeyPart(text) {
    return encodeURIComponent(String(text)).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());
  }

  // PK 전체를 eq로 지정한 조건이면 단건 조회용 instance_id를 만든다(PK api_name 오름차순, 복합은 "/"로 이음). 아니면 null.
  // 값은 서버 정규형(instance_id_text)으로 맞춘다: 소수·정수는 끝자리 0과 앞자리 0을 떼고, date는 날짜 부분만, datetime은 날짜뿐이면 T00:00:00을 붙인다.
  function canonicalKeyText(value, dataType) {
    const text = String(value);
    if (dataType === "integer" || dataType === "decimal") {
      const m = /^(-?)([0-9]+)(?:\.([0-9]+))?$/.exec(text);
      if (!m) return text;
      const whole = m[2].replace(/^0+(?=[0-9])/, "");
      const frac = (m[3] || "").replace(/0+$/, "");
      if (!frac) return whole === "0" ? "0" : m[1] + whole;
      return m[1] + whole + "." + frac;
    }
    if (dataType === "date" && /^\d{4}-\d{2}-\d{2}T/.test(text)) return text.slice(0, 10);
    if (dataType === "datetime" && /^\d{4}-\d{2}-\d{2}$/.test(text)) return text + "T00:00:00";
    return text;
  }

  // pks: [{apiName, dataType}]
  function instanceKeyId(filters, pks) {
    const types = new Map(pks.map((p) => [p.apiName, p.dataType]));
    const names = [...types.keys()].sort();
    if (!names.length || filters.length !== names.length) return null;
    const byName = new Map();
    for (const f of filters) {
      if (f[1] !== "eq" || byName.has(f[0]) || !names.includes(f[0]) || f[2] === null || f[2] === undefined || String(f[2]) === "") return null;
      byName.set(f[0], String(f[2]));
    }
    const texts = names.map((n) => canonicalKeyText(byName.get(n), types.get(n)));
    return names.length === 1 ? texts[0] : texts.map(encodeKeyPart).join("/");
  }

  // 복합 관계의 값 링크에 보이는 글자: 연결 값을 " / "로 잇는다(예: SH-2 / 2).
  function compositeLabel(filters) {
    return filters.map((f) => f[2]).join(" / ");
  }

  // 대상 PK와 apiName이 같고 자료형이 맞는 연결 속성 후보(isUsed로 이미 쓴 속성은 뺄 수 있다). 없으면 undefined.
  // 단일 PK 대상의 연결 속성 기본값: 같은 이름(이 타입 자신의 PK는 제외 — 보통 외래키가 아니다) → 없으면
  // 이름이 `{대상 타입 이름의 앞부분}{PK 이름}`꼴(customerId ↔ Customer.id)인 속성. 무리하면 제안하지 않는다.
  function guessVia(vias, pk, targetApiName, ownPkIds) {
    const ok = (p) => !pairProblem(p, pk) && !(ownPkIds && ownPkIds.has(p.id));
    const exact = vias.find((p) => p.apiName === pk.apiName && ok(p));
    if (exact) return exact;
    const suffix = String(pk.apiName || "").toLowerCase();
    const type = String(targetApiName || "").toLowerCase();
    // 접두가 가장 긴 후보가 더 정확한 외래키다(customerId vs customerTypeId). 길이가 같은 후보가 둘 이상이면 제안하지 않는다.
    let best = null;
    let tie = false;
    for (const p of vias) {
      const name = p.apiName.toLowerCase();
      if (!ok(p) || !suffix || !name.endsWith(suffix)) continue;
      const stem = name.slice(0, name.length - suffix.length);
      if (stem.length < 3 || !type.startsWith(stem)) continue;
      if (!best || stem.length > best.len) { best = { p, len: stem.length }; tie = false; } else if (stem.length === best.len) tie = true;
    }
    return best && !tie ? best.p : undefined;
  }

  function sameNameVia(vias, pk, isUsed) {
    return vias.find((p) => p.apiName === pk.apiName && !pairProblem(p, pk) && !(isUsed && isUsed(p)));
  }

  // 자료형 계열: integer·decimal은 서로 허용한다.
  function typeFamily(dataType) {
    return dataType === "integer" || dataType === "decimal" ? "number" : dataType;
  }

  const KIND_LABEL = { string: "문자", number: "숫자", boolean: "참/거짓", date: "날짜", datetime: "날짜·시각" };

  // 연결 속성(via)과 대상 PK 속성의 짝이 맞지 않는 이유(맞으면 빈 문자열).
  function pairProblem(via, pk) {
    if (!via || !pk) return "";
    const a = typeFamily(via.dataType);
    const b = typeFamily(pk.dataType);
    if (a === b) return "";
    return "자료형 종류가 달라 연결할 수 없습니다: " + (KIND_LABEL[a] || a) + " ↔ " + (KIND_LABEL[b] || b);
  }
  // ── /복합 PK 대상 관계 도우미 ──

  // 연결 속성 칸: 짝마다 한 줄이고 줄 안에서는 바뀌지 않는다. 전체 목록은 툴팁(마우스·키보드 포커스)으로도 준다.
  function viaCell(link, forward, extra) {
    const lines = pairLines(link, forward, extra);
    return h("td", { class: "mono", tabindex: "0", dataset: { tip: lines.join(", ") }, "aria-label": "연결 속성 " + lines.join(", ") },
      lines.map((text) => h("div", { class: "via-pair", text })));
  }

  // 단일 키 정방향 관계의 대상 PK 이름은 응답에 없으면 대상 타입 상세에서 한 번만 읽어 둔다(타입을 다시 읽으면 비운다).
  const targetPkCache = new Map();
  function targetPkName(typeId) {
    if (!targetPkCache.has(typeId)) {
      const pending = api.typeDetail(typeId).then((d) => {
        const pks = (d.properties || []).filter((p) => p.isPrimaryKey && !p.isDeleted);
        return pks.length === 1 ? pks[0].apiName : null;
      });
      pending.catch(() => targetPkCache.delete(typeId));
      targetPkCache.set(typeId, pending);
    }
    return targetPkCache.get(typeId);
  }

  const PAIR_RULE = "화살표 왼쪽은 언제나 이 타입의 속성입니다. 정방향은 “이 타입 속성 → 대상 PK”, 역방향은 “이 타입 PK ← 상대 타입.연결 속성”으로 보입니다.";

  // 관계 탭의 연결 속성 칸. 단일 키 정방향은 대상 PK 이름을 읽어 오는 대로 "→ 대상 속성"을 덧붙인다.
  function pairCell(link, forward) {
    const own = state.detail.properties.filter((p) => p.isPrimaryKey && !p.isDeleted);
    const extra = { targetPk: link.targetPropertyApiName, ownPk: own.length === 1 ? own[0].apiName : null };
    const cell = viaCell(link, forward, extra);
    if (forward && !joinPairs(link) && !extra.targetPk) {
      targetPkName(link.targetTypeId).then((name) => {
        if (name && cell.isConnected) cell.replaceWith(viaCell(link, true, { targetPk: name }));
      }).catch(() => {});
    }
    return cell;
  }

  function renderLinks(panel) {
    const { objectType: type } = state.detail;
    const links = state.detail.links || [];
    panel.append(h("div", { class: "section__head" },
      h("span", { class: "section__hint", text: "관계는 연결 속성 값으로 대상 타입의 기본 키(PK)를 찾습니다. 이 타입에서 시작하는(정방향) 관계만 여기서 수정·삭제할 수 있습니다." }),
      h("span", { class: "spacer" }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => openLinkDialog(type) }, icon("plus"), "관계 등록")));

    const table = h("table", { class: "table table--wide" },
      colgroup(["13%", "12%", "88px", "17%", "30%", "12%", "76px"]),
      h("thead", null, h("tr", null, th("이름"), th("API 이름"), th("방향"), th("상대 타입"),
        h("th", { scope: "col", tabindex: "0", title: PAIR_RULE, text: "연결 속성 (이 타입 기준)" }), th("관계 방식"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))));
    const body = h("tbody");
    if (!links.length) body.append(emptyRow(7, "관계가 없습니다"));
    links.forEach((link) => {
      const forward = link.sourceTypeId === type.id;
      const cardinality = (CARDINALITIES.find((c) => c[0] === link.cardinality) || [null, link.cardinality])[1];
      const rows = [];
      // 자기 참조 관계는 정방향·역방향 두 행으로 보여 준다.
      if (forward) rows.push([true, link.name, link.apiName, link.targetTypeName, link.targetTypeApiName]);
      if (link.targetTypeId === type.id) rows.push([false, link.inverseName, link.inverseApiName, link.sourceTypeName, link.sourceTypeApiName]);
      rows.forEach(([isForward, name, apiName, otherName, otherApiName]) => {
        // 역방향은 같은 관계를 반대편에서 본 것이라 방식도 뒤집어 보여 준다(여러 개 → 하나 ↔ 하나 → 여러 개).
        const shown = isForward ? cardinality : (INVERSE_CARDINALITY[link.cardinality] || cardinality);
        const otherId = isForward ? link.targetTypeId : link.sourceTypeId;
        body.append(h("tr", { class: joinPairs(link) ? "row-2" : undefined },
          nameCell(name, isForward ? link.description : null),
          tdText(apiName, "mono"),
          h("td", null, badge(isForward ? "정방향" : "역방향", "outline")),
          h("td", { title: otherApiName },
            h("button", { class: "link-btn", type: "button", text: otherName, title: otherName + " 타입의 관계 열기", onclick: () => selectType(otherId, "links") }), " ", h("span", { class: "mono muted", text: otherApiName })),
          pairCell(link, isForward),
          tdText(shown),
          h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
            iconButton({
              icon: "pencil", label: "관계 편집: " + name,
              tip: isForward ? "관계 편집" : INVERSE_LOCK, disabled: !isForward,
              onClick: () => openLinkDialog(type, link),
            }),
            iconButton({
              icon: "trash", danger: true, label: "관계 삭제: " + name,
              tip: isForward ? "관계 삭제" : INVERSE_LOCK, disabled: !isForward,
              onClick: () => confirmDeleteLink(type, link),
            })))));
      });
    });
    table.append(body);
    panel.append(h("div", { class: "table-box table-box--fill", tabindex: "0", "aria-label": "관계 표" }, table));
  }

  // 조회 제약 탭
  // 저장하지 않은 입력이 있는지: 서버 값(c)과 폼 값(values)을 같은 모양으로 맞춰 비교한다.
  function constraintDirty(values, c) {
    const same = (a, b) => (a ?? null) === (b ?? null);
    return !(same(values.rangePropertyId, c.rangePropertyId) && same(values.maxRangeDays, c.maxRangeDays)
      && same(values.maxHops === 0 ? 0 : null, c.maxHops === 0 ? 0 : null)
      && same(values.guide, String(c.guide || "").trim() || null)
      && same(values.rangeCondition, c.rangeCondition));
  }

  function renderConstraint(panel) {
    const { objectType: type, properties } = state.detail;
    const c = constraintOf(type);
    const candidates = properties.filter((p) => p.dataType === "date" || p.dataType === "datetime");

    const condition = h("select", { class: "select", id: "c-condition" },
      RANGE_CONDITIONS.map(([id, label]) => h("option", { value: id, text: label, selected: id === c.rangeCondition })));
    const conditionHelp = h("span", { class: "field__help", id: "c-condition-help" });
    condition.setAttribute("aria-describedby", "c-condition-help");
    const select = h("select", { class: "select", id: "c-range" },
      h("option", { value: "", text: "지정 안 함" }),
      candidates.map((p) => h("option", {
        value: p.id,
        text: p.name + " · " + p.apiName + " (" + p.dataType + ")" + (isVisible(p) ? "" : " · 숨김"),
        disabled: !isVisible(p),
        selected: p.id === c.rangePropertyId,
      })));
    const days = h("input", { class: "input", id: "c-days", type: "number", min: "1", max: "3660", step: "1", inputmode: "numeric", value: c.maxRangeDays ?? "" });
    const hops = h("select", { class: "select", id: "c-hops" },
      h("option", { value: "", text: "1단계 (기본)", selected: c.maxHops !== 0 }),
      h("option", { value: "0", text: "0단계 · 관계를 따라가지 않음", selected: c.maxHops === 0 }));
    const guide = h("textarea", { class: "textarea", id: "c-guide", maxlength: "4000", placeholder: "예: WORK_YMD로 반드시 범위를 건다. 이유: 일 단위 파티션이라 조건이 없으면 전체를 훑는다." });
    guide.value = c.guide || "";
    const reason = h("input", { class: "input", id: "c-reason", type: "text", maxlength: "2000", placeholder: "예: 일별 적재량 증가로 7일 제한" });
    const errorSlot = h("div", { class: "dialog__error" });
    const saveBtn = h("button", { class: "btn btn--primary", type: "submit", id: "c-save" }, "제약 저장");
    // 저장 뒤 다시 그려져도 키보드 포커스가 이어지도록 비활성은 aria-disabled로 표시한다(disabled는 포커스를 잃게 한다).
    const clearable = !!c.rangePropertyId || c.maxHops === 0 || c.rangeCondition !== "unconfirmed";
    const clearBtn = h("button", { class: "btn btn--secondary", type: "button", id: "c-clear", "aria-disabled": clearable ? "false" : "true" }, "제약 모두 해제");

    const daysHelp = h("span", { class: "field__help" });
    // 범위 속성을 잠시 해제했다가 되돌리면 비웠던 최대 일수를 다시 채운다.
    let rememberedDays = c.maxRangeDays === null || c.maxRangeDays === undefined ? "" : String(c.maxRangeDays);
    const syncDays = (fromChange) => {
      const hadValue = days.value.trim() !== "";
      days.disabled = !select.value;
      days.placeholder = select.value ? "" : "범위 속성을 먼저 지정";
      if (!select.value) {
        if (hadValue) rememberedDays = days.value;
        if (fromChange === true && hadValue) {
          daysHelp.textContent = "범위 속성을 해제해서 최대 일수 " + withJosa(days.value, "을/를") + " 비웠습니다. 다시 지정하면 이 값을 되살립니다.";
        } else {
          daysHelp.textContent = "범위 속성을 지정해야 입력할 수 있습니다.";
        }
        days.value = "";
      } else {
        if (fromChange === true && days.value.trim() === "" && rememberedDays) days.value = rememberedDays;
        daysHelp.textContent = "1~3660. 범위 속성을 지정하면 필수입니다.";
      }
    };
    select.addEventListener("change", () => syncDays(true));
    // 필요 없음·미확인은 범위 속성을 쓰지 않는다(서버도 함께 오면 거절한다).
    let rememberedRange = c.rangePropertyId || "";
    const syncCondition = (fromChange) => {
      const ranged = condition.value === "required" || condition.value === "optional";
      conditionHelp.textContent = RANGE_CONDITIONS.find(([id]) => id === condition.value)[2]
        + (ranged ? " 범위 속성과 최대 일수가 필요합니다." : "");
      // 처음 그릴 때는 저장된 값을 그대로 보여 준다(어긋난 저장값도 비우지 않는다).
      if (fromChange === true) {
        if (!ranged && select.value) rememberedRange = select.value;
        if (ranged && !select.value && rememberedRange) select.value = rememberedRange;
        if (!ranged) select.value = "";
      }
      select.disabled = !ranged && !select.value;
      syncDays(fromChange);
    };
    condition.addEventListener("change", () => syncCondition(true));
    syncCondition(false);

    const form = h("form", { class: "card", novalidate: true },
      h("div", { class: "card__body" },
        h("div", { class: "form-grid" },
          h("div", { class: "field" }, h("label", { class: "field__label", for: "c-condition", text: "범위 조건 상태" }), condition, conditionHelp),
          field("조회 범위 속성", select, "date·datetime 속성만 선택할 수 있습니다. 숨김 속성은 지정할 수 없습니다.", "c-range"),
          h("div", { class: "field" }, h("label", { class: "field__label", for: "c-days", text: "최대 일수" }), days, daysHelp),
          field("관계 탐색 단계", hops, "0단계이면 이 타입의 인스턴스에서 관계를 자동으로 따라가지 않고 조회 방법만 안내합니다.", "c-hops"),
          field("조회 안내", guide, "에이전트가 원본 SQL로 조회하기 전에 읽는 글입니다. 조회 방법·주의사항·파티션 조건과 그 이유를 적습니다(4000자 이내). 타입 설명과 달리 타입 목록에는 나오지 않습니다. 다른 제약 없이 단독으로 저장할 수 있습니다.", "c-guide", true),
          field("변경 사유", reason, "변경 이력에 남습니다.", "c-reason", true)),
        errorSlot,
        h("div", { class: "form-actions" }, saveBtn, clearBtn,
          h("span", { class: "field__help", text: state.health && state.health.authEnabled ? "인증 사용 중: 저장하면 검토 대기 변경이 만들어집니다." : "저장하면 즉시 반영되고 변경 이력에 기록됩니다." }))));

    const readValues = () => {
      const toInt = (input) => (input.value.trim() === "" ? null : Number(input.value));
      return {
        rangePropertyId: select.value || null, maxRangeDays: select.value ? toInt(days) : null,
        maxHops: hops.value === "0" ? 0 : null,
        guide: guide.value.trim() || null,
        rangeCondition: condition.value,
      };
    };

    // 저장 중 중복 제출을 막고, 저장 뒤 다시 그릴 때 같은 버튼으로 포커스를 되돌린다.
    let saving = false;
    const submit = async (values, label, button) => {
      if (saving) return;
      errorSlot.replaceChildren();
      [days, select].forEach((i) => i.removeAttribute("aria-invalid"));
      const problems = [];
      if ((values.rangeCondition === "required" || values.rangeCondition === "optional") && !values.rangePropertyId) {
        problems.push("범위 조건 상태가 " + RANGE_CONDITION_LABEL[values.rangeCondition] + "이면 조회 범위 속성을 지정해야 합니다.");
        select.setAttribute("aria-invalid", "true");
      }
      if ((values.rangeCondition === "not_needed" || values.rangeCondition === "unconfirmed") && values.rangePropertyId) {
        problems.push("범위 조건 상태가 " + RANGE_CONDITION_LABEL[values.rangeCondition] + "이면 조회 범위 속성을 해제해야 합니다.");
        select.setAttribute("aria-invalid", "true");
      }
      if (values.rangePropertyId && (!Number.isInteger(values.maxRangeDays) || values.maxRangeDays < 1 || values.maxRangeDays > 3660)) {
        problems.push("최대 일수는 1~3660 사이의 정수여야 합니다.");
        days.setAttribute("aria-invalid", "true");
      }
      if (problems.length) {
        errorSlot.append(notice("danger", "입력 값을 확인하세요", problems.join(" ")));
        errorSlot.scrollIntoView({ block: "nearest" });
        return;
      }
      saving = true;
      button.setAttribute("aria-busy", "true");
      const note = reason.value.trim();
      try {
        await runWrite(() => api.setConstraint(type.id, type.revision, values, note ? label + ": " + note : label), label);
      } catch (error) {
        errorSlot.append(errorNotice(error));
        errorSlot.scrollIntoView({ block: "nearest" });
        button.removeAttribute("aria-busy");
      }
      saving = false;
    };
    state.constraintDirty = () => constraintDirty(readValues(), c);

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      submit(readValues(), "조회 제약 변경", saveBtn);
    });
    // 제약 해제는 조회 안내 글을 지우지 않는다(guide를 보내지 않으면 서버가 유지).
    clearBtn.addEventListener("click", () => {
      if (clearBtn.getAttribute("aria-disabled") === "true") return;
      // 범위 조건 상태도 지워 미확인으로 돌린다.
      submit({ rangePropertyId: null, maxRangeDays: null, maxHops: null, rangeCondition: null }, "조회 제약 해제", clearBtn);
    });

    panel.append(
      h("p", { class: "section__hint", text: "범위 조건 상태는 에이전트가 기간 조건을 어떻게 다룰지 정합니다. 필수이면 이 타입을 조회할 때 범위 속성의 하한·상한 없이는 조회되지 않고(에이전트 조회와 조회 미리보기 모두), 다른 타입에서 이 타입으로 이어지는 관계는 따라가지 않고 원본 SQL로 조회하는 방법을 안내합니다. 선택이면 기간을 지정했을 때만 최대 일수를 검사합니다. 기본키(PK) 값 하나로 찾는 조회는 제한하지 않습니다." }),
      form);
  }

  function field(label, control, help, id, wide, required) {
    return h("div", { class: "field" + (wide ? " field--wide" : "") },
      h("label", { class: "field__label", for: id }, label, required ? h("span", { class: "req", "aria-hidden": "true", text: "*" }) : null),
      control,
      help ? (help instanceof Node ? help : h("span", { class: "field__help", text: help })) : null);
  }

  // 개발 용어가 될 만한 보충 설명은 본문에서 빼고 접어 둔다.
  function moreInfo(text) {
    return h("details", { class: "notice__raw" }, h("summary", { text: "자세히" }), h("span", { class: "muted", text }));
  }

  // 조회 미리보기 탭
  const RANGE_INPUT = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?$/;
  // 하한·상한 값을 입력 종류(date / datetime-local)에 맞는 모양으로 바꾼다. 읽을 수 없거나 없는 날짜·시각이면 "".
  function rangeInput(value, withTime) {
    const m = RANGE_INPUT.exec(String(value || ""));
    if (!m) return "";
    const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])];
    const check = new Date(Date.UTC(year, month - 1, day));
    if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return "";
    const hour = m[4] === undefined ? 0 : Number(m[4]);
    const minute = m[5] === undefined ? 0 : Number(m[5]);
    if (hour > 23 || minute > 59) return "";
    const date = m[1] + "-" + m[2] + "-" + m[3];
    return withTime ? date + "T" + String(hour).padStart(2, "0") + ":" + String(minute).padStart(2, "0") : date;
  }
  // 입력칸 아래에 서버로 가는 값을 그대로 풀어 보여 준다(브라우저 언어에 따라 12시간제로 보이는 입력칸 보완).
  function rangeEcho(value, withTime, edge) {
    const v = rangeInput(value, withTime);
    if (!v) return "값을 입력하세요";
    return "= " + v.replace("T", " ") + (withTime ? " (KST), " : " (DB 기준 날짜), ") + (edge === "to" ? "이 값까지 포함" : "이 값부터 포함");
  }
  // 하한~상한 길이(일). 서버와 같이 date의 상한(이하)은 그날 하루를 포함해 센다.
  function rangeSpanDays(from, to, withTime) {
    const at = (value) => {
      const m = RANGE_INPUT.exec(value);
      return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0));
    };
    return (at(to) - at(from)) / 86400000 + (withTime ? 0 : 1);
  }
  // 입력 기본값은 화면 표시 기준과 같은 KST로 만든다(PC 시간대와 무관).
  function kstValue(date, withTime) {
    const p = Object.fromEntries(KST_PARTS.formatToParts(date).map((x) => [x.type, x.value]));
    const d = p.year + "-" + p.month + "-" + p.day;
    return withTime ? d + "T" + p.hour + ":" + p.minute : d;
  }

  const URL_OPS = new Set(["eq", "neq", "gt", "gte", "lt", "lte", "contains", "in", "isNull", "isNotNull"]);

  // 주소의 pf·pt·pl·po·pw·pr에서 조회 조건을 읽는다(새로고침·공유·뒤로 가기 복원).
  function readPreviewUrl(params) {
    const shaped = (value) => /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?$/.test(value || "");
    const clean = (value) => (shaped(value) ? value : "");
    // 값이 있는데 형식이 다르면 기간을 읽을 수 없는 주소다. 비운 뒤에는 판별할 수 없으므로 여기서 기억한다.
    const badRange = ["pf", "pt"].some((key) => !!params.get(key) && !shaped(params.get(key)));
    let filters = [];
    try {
      const parsed = JSON.parse(params.get("pw") || "[]");
      if (Array.isArray(parsed)) {
        filters = parsed.filter((f) => Array.isArray(f) && f.length === 3 && typeof f[0] === "string" && URL_OPS.has(f[1]))
          .slice(0, 49).map((f) => [f[0], f[1], String(f[2] ?? "").slice(0, 500)]);
      }
    } catch (error) { filters = []; }
    const limit = Number(params.get("pl"));
    const offset = Number(params.get("po"));
    const any = ["pf", "pt", "pl", "po", "pw", "pr"].some((key) => params.has(key));
    return any ? {
      from: clean(params.get("pf")), to: clean(params.get("pt")), filters,
      limit: Number.isInteger(limit) && limit >= 1 && limit <= 100 ? limit : 20,
      offset: Number.isInteger(offset) && offset >= 0 ? offset : 0,
      // 읽을 수 없는 기간이면 자동 조회하지 않는다(주소가 다시 쓰여도 기본 기간으로 조용히 조회되지 않게 run도 끈다).
      run: params.get("pr") === "1" && !badRange, badRange,
    } : null;
  }

  // 주소에는 화면에서 고치는 중인 값이 아니라 마지막으로 조회한 조건(pv.ran)만 남긴다.
  function ranConditions(pv, offset) {
    const key = pv.keyLookup !== null && pv.keyLookup !== undefined; // 키로 연 조회는 기간 없이 복원한다
    return { from: key ? "" : pv.from, to: key ? "" : pv.to, limit: pv.limit, offset, filters: pv.filters.map((f) => [f.property, f.op, String(f.value ?? "")]), run: true };
  }

  function previewParams() {
    const pv = state.preview;
    if (pv && state.detail && pv.typeId === state.detail.objectType.id && pv.committed && pv.ran) return pv.ran;
    return state.urlPreview || null;
  }

  function ensurePreview() {
    const { objectType: type, properties } = state.detail;
    if (state.preview && state.preview.typeId === type.id) return state.preview;
    const c = constraintOf(type);
    const range = properties.find((p) => p.id === c.rangePropertyId) || null;
    const withTime = !!range && range.dataType === "datetime";
    const to = new Date();
    // 기본 1일: date는 상한(lte)이 그날을 포함하므로 오늘 하루, datetime은 24시간 전부터다.
    const from = withTime ? new Date(to.getTime() - 86400000) : to;
    const saved = state.urlPreview;
    state.urlPreview = null;
    const known = new Set(properties.filter(isVisible).map((p) => p.apiName));
    // 주소의 기간은 이 타입의 범위 속성 종류(date / datetime)에 맞게 바꾸고, 읽을 수 없으면 기본값으로 대신한다.
    const savedFrom = range && saved ? rangeInput(saved.from, withTime) : "";
    const savedTo = range && saved ? rangeInput(saved.to, withTime) : "";
    const pkProps = properties.filter((p) => p.isPrimaryKey);
    // PK 전체가 eq로 지정되면(단일·복합) 기간 없이 단건 경로로 조회한다.
    const keyId = saved && range && !saved.from && !saved.to ? instanceKeyId(saved.filters, pkProps.map((p) => ({ apiName: p.apiName, dataType: p.dataType }))) : null;
    const unreadable = !!range && !!saved && (!!saved.badRange || (!!saved.from && !savedFrom) || (!!saved.to && !savedTo));
    state.preview = {
      typeId: type.id, range, withTime,
      from: range ? savedFrom || kstValue(from, withTime) : "",
      to: range ? savedTo || kstValue(to, withTime) : "",
      filters: saved ? saved.filters.filter((f) => known.has(f[0])).map((f) => ({ property: f[0], op: f[1], value: f[2] })) : [],
      limit: saved ? saved.limit : 20, offset: saved ? saved.offset : 0,
      result: null, error: null, loading: false, seq: 0, committed: false, ran: null,
      keyLookup: keyId,
      autorun: !!(saved && saved.run) && !unreadable,
      origin: (saved && saved.origin) || null, originFocus: !!(saved && saved.origin),
      urlNotice: unreadable ? "주소에 담긴 기간 값을 읽을 수 없어 기본 기간으로 바꿨습니다. 기간을 확인한 뒤 조회하세요." : null,
    };
    return state.preview;
  }

  const OPS = [["eq", "="], ["neq", "≠"], ["gt", ">"], ["gte", "≥"], ["lt", "<"], ["lte", "≤"], ["contains", "포함"], ["in", "목록(,)"], ["isNull", "비어 있음"], ["isNotNull", "값 있음"]];

  function castValue(raw, dataType, op) {
    if (op === "isNull" || op === "isNotNull") return null;
    if (op === "in") return raw.split(",").map((s) => castValue(s.trim(), dataType, "eq"));
    if (dataType === "integer" || dataType === "decimal") {
      const text = raw.trim();
      if (text === "") return raw;
      // 읽은 그대로 되돌려지는 숫자만 Number로 보낸다. 큰 정수·긴 소수·`+` 기호·`.0` 꼬리는 Number가 반올림하므로
      // 다듬은 문자열 그대로 보내 서버(Decimal)가 정확히 해석하게 한다.
      const n = Number(text);
      return String(n) === text ? n : text;
    }
    if (dataType === "boolean") return raw === "true" ? true : raw === "false" ? false : raw;
    if (dataType === "datetime" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(raw)) return raw + ":00";
    return raw;
  }

  // ── 표 스크롤 보조 ─────────────────────────────
  // 표가 옆으로 더 있으면 안내 문구를 보인다(좁은 화면에서 마지막 열이 잘린 줄 모르는 문제).
  function watchOverflow(box, hint) {
    if (typeof ResizeObserver !== "function") return;
    new ResizeObserver(() => { hint.hidden = !(box.scrollWidth > box.clientWidth + 1); }).observe(box);
  }

  // 결과 열 순서: PK → 제목 → 나머지(서버가 준 순서). PK가 많아도 열마다 따로 보여 주고 가로 스크롤로 끝 열까지 닿는다.
  function previewColumns(visibleProps) {
    return [
      ...visibleProps.filter((p) => p.isPrimaryKey),
      ...visibleProps.filter((p) => p.isTitle && !p.isPrimaryKey),
      ...visibleProps.filter((p) => !p.isPrimaryKey && !p.isTitle),
    ];
  }

  // 열 너비(px): 날짜·숫자는 고정, 문자열은 머리글과 값의 길이에 맞춰 100~220px. 모든 열에 너비가 있어 표 폭은 열 폭의 합이다.
  function previewColWidth(p, items = []) {
    if (p.dataType === "datetime") return 180;
    if (p.dataType === "date") return 130;
    if (p.dataType === "integer" || p.dataType === "decimal") return 110;
    const longest = items.reduce((max, item) => {
      const v = item.properties ? item.properties[p.apiName] : null;
      return Math.max(max, v === null || v === undefined ? 0 : Math.min(String(v).length, 40));
    }, 0);
    const byValue = longest * 8 + 28;
    const byHeader = String(p.name || "").length * 12 + 28;
    return Math.max(84, Math.min(220, Math.max(byValue, byHeader)));
  }
  function previewTableWidth(cols, items = []) {
    return Math.max(480, cols.reduce((sum, p) => sum + previewColWidth(p, items), 0));
  }

  function previewVisibleProps() {
    return state.detail ? state.detail.properties.filter(isVisible) : [];
  }

  const KEY_MODE_NOTE = "키로 연 한 건 · 기간 미적용";
  const isKeyMode = (pv) => pv.keyLookup !== null && pv.keyLookup !== undefined;

  // 최대 건수 입력 보정: 1~100(타입 상한이 있으면 그 값까지)로 맞추고 입력과 달라졌는지 알려 준다(순수 함수).
  function clampPreviewLimit(raw) {
    const upper = 100;
    const value = Math.max(1, Math.min(upper, Math.trunc(Number(raw)) || 1));
    return { value, upper, changed: String(value) !== String(raw).trim() };
  }

  // 키로 연 한 건은 기간이 쓰이지 않는다: 기간 칸을 비워 잠그고 "기간 필수" 안내를 숨긴 채 "키로 연 한 건"만 알린다. 아니면 되돌린다.
  function applyKeyMode(pv, ui) {
    const key = isKeyMode(pv);
    ui.fromInput.disabled = key;
    ui.toInput.disabled = key;
    ui.fromInput.value = key ? "" : pv.from;
    ui.toInput.value = key ? "" : pv.to;
    ui.echoFrom.hidden = key;
    ui.echoTo.hidden = key;
    ui.requiredNote.hidden = key;
    ui.keyNote.hidden = !key;
    if (!key) {
      ui.echoFrom.textContent = rangeEcho(pv.from, pv.withTime, "from");
      ui.echoTo.textContent = rangeEcho(pv.to, pv.withTime, "to");
    }
  }

  // 접힌 조건 카드의 한 줄 요약(순수 함수). 키로 연 한 건은 기간·최대 건수 대신 키 값을 보인다.
  function previewSummaryText(pv, c) {
    const parts = [];
    if (isKeyMode(pv)) parts.push("키 " + pv.filters.map((f) => f.property + "=" + f.value).join(", "));
    else {
      parts.push(pv.range ? (pv.range.name || pv.range.apiName) + " " + String(pv.from).replace("T", " ") + " ~ " + String(pv.to).replace("T", " ") : "기간 제한 없음");
      if (pv.filters.length) parts.push("추가 조건 " + pv.filters.length + "개");
      parts.push("최대 건수 " + pv.limit);
    }
    if (pv.result) {
      const n = pv.result.items.length;
      parts.push(pv.result.hasMore ? (pv.offset + 1) + "–" + (pv.offset + n) + "행 · 다음 있음" : n + "건");
    }
    if (pv.stale) parts.push("이전 조건의 결과");
    // 접힌 상태에서는 제약 요약 줄(.guard-line)을 숨기므로, 그 줄에만 있던 표시를 요약에 포함한다.
    if (c && c.maxHops === 0) parts.push("관계 탐색 안 함");
    if (c && c.guide) parts.push("조회 안내 있음");
    return parts.join(" · ");
  }

  // 조건 카드·요약 줄의 보임 상태를 맞춘다. 한 번 조회한 뒤에는 펼쳐도 요약 줄이 남아 접기 토글이 된다.
  // 카드 안에 있던 포커스는 접을 때 요약 버튼으로 옮긴다.
  function syncPreviewCard() {
    const pv = state.preview;
    const card = document.getElementById("pv-card");
    const summary = document.getElementById("pv-summary");
    if (!pv || !card || !summary) return;
    const collapsed = !!pv.collapsed;
    const hadFocus = card.contains(document.activeElement);
    card.hidden = collapsed;
    summary.hidden = !(collapsed || pv.committed);
    summary.setAttribute("aria-expanded", collapsed ? "false" : "true");
    main.classList.toggle("main--pv-collapsed", collapsed);
    document.getElementById("pv-summary-text").textContent = previewSummaryText(pv, constraintOf(state.detail.objectType));
    document.getElementById("pv-summary-edit").textContent = collapsed ? "조건 수정" : "조건 접기";
    if (collapsed && hadFocus) summary.focus();
  }

  function renderPreview(panel) {
    const { objectType: type } = state.detail;
    const pv = ensurePreview();
    const visibleProps = previewVisibleProps();
    const c = constraintOf(type);

    if (!isVisible(type)) {
      panel.append(notice("warn", "숨김 타입은 조회할 수 없습니다", "숨김 타입은 에이전트 조회 경로에서 제외됩니다. 미리보기가 필요하면 타입을 다시 표시하세요."));
      return;
    }

    if (pv.origin) {
      panel.append(h("div", { class: "origin-note", id: "pv-origin" },
        h("span", { text: pv.origin.text }),
        h("button", { class: "link-btn", type: "button", text: "돌아가기", title: "이전 화면으로 돌아갑니다", onclick: () => history.back() })));
      // 이동 직후에는 출발 표시의 돌아가기로 포커스를 둔다(스크린 리더가 어디서 왔는지 먼저 읽게).
      if (pv.originFocus) {
        pv.originFocus = false;
        setTimeout(() => { const back = document.querySelector("#pv-origin .link-btn"); if (back) back.focus(); }, 0);
      }
    }
    if (pv.urlNotice) panel.append(h("div", { id: "pv-url-notice" }, notice("warn", "주소의 기간 값을 바꿨습니다", pv.urlNotice)));

    const inputType = pv.withTime ? "datetime-local" : "date";
    // 조건을 고치면 이전 오류 문구를 거두고(서버 오류 포함) 입력칸 아래의 변환 값을 갱신한다.
    // 지난 결과는 지금 조건의 결과가 아니므로, 빈 결과는 거두고 행이 있는 결과는 "이전 조건의 결과"로 표시한다.
    const edited = () => {
      clearPreviewProblems();
      if (isKeyMode(pv)) { pv.keyLookup = null; syncKeyMode(); }
      // 응답을 기다리는 중에 조건을 바꾸면 응답이 오는 대로 "이전 조건의 결과"로 표시한다(runPreview).
      if (pv.loading) { pv.editedWhileLoading = true; return; }
      let changed = false;
      if (pv.error) { pv.error = null; changed = true; }
      if (pv.result && !pv.stale) {
        if (pv.result.items.length) pv.stale = true;
        else pv.result = null;
        changed = true;
      }
      if (changed) redrawPreviewResult();
      syncPreviewCard();
    };
    const echoFrom = h("span", { class: "field__help mono", id: "pv-from-echo", text: rangeEcho(pv.from, pv.withTime, "from") });
    const echoTo = h("span", { class: "field__help mono", id: "pv-to-echo", text: rangeEcho(pv.to, pv.withTime, "to") });
    // 기간 필수 안내는 상자 대신 하한 칸 도움말 줄로 둔다(요약 줄에도 같은 내용이 있다). 두 안내는 줄을 나누고 한글은 코드 글꼴 밖에 둔다.
    const requiredNote = h("span", { class: "field__help", id: "pv-range-note", text: "기간 필수 · 최대 " + orDash(c.maxRangeDays) + "일" });
    const keyNote = h("span", { class: "field__help", id: "pv-key-note", text: KEY_MODE_NOTE, hidden: true });
    const rangeHelp = h("div", { class: "range-help" }, echoFrom, requiredNote, keyNote);
    const syncKeyMode = () => applyKeyMode(pv, { fromInput, toInput, echoFrom, echoTo, requiredNote, keyNote });
    const fromInput = h("input", { class: "input", id: "pv-from", type: inputType, value: pv.from, oninput: (e) => { pv.from = e.target.value; echoFrom.textContent = rangeEcho(pv.from, pv.withTime, "from"); edited(); }, onchange: () => warnRangeEarly(pv) });
    const toInput = h("input", { class: "input", id: "pv-to", type: inputType, value: pv.to, oninput: (e) => { pv.to = e.target.value; echoTo.textContent = rangeEcho(pv.to, pv.withTime, "to"); edited(); }, onchange: () => warnRangeEarly(pv) });
    const limitHelp = h("span", { class: "field__help", id: "pv-limit-note", text: "한 번에 보는 행 수" });
    const limitInput = h("input", {
      class: "input", id: "pv-limit", type: "number", min: "1", max: "100", value: String(pv.limit),
      oninput: (e) => { pv.limit = clampPreviewLimit(e.target.value).value; limitHelp.textContent = "한 번에 보는 행 수"; },
      onchange: (e) => {
        // 허용 범위를 벗어난 입력은 말없이 바꾸지 않고 무엇으로 맞췄는지 입력 옆에 알린다.
        const fixed = clampPreviewLimit(e.target.value);
        pv.limit = fixed.value;
        e.target.value = String(fixed.value);
        limitHelp.textContent = fixed.changed ? "허용 범위(1~" + fixed.upper + ")를 벗어나 " + withJosa(String(fixed.value), "으로/로") + " 맞췄습니다" : "한 번에 보는 행 수";
      },
    });

    const limitLabel = "최대 건수 (1~100)";
    const card = h("div", { class: "card", id: "pv-card", hidden: !!pv.collapsed }, h("div", { class: "card__body" }));
    const body = card.firstChild;
    // 기간이 없는 타입은 첫 줄이 비므로 최대 건수를 조회 버튼 줄로 올린다.
    const limitField = field(limitLabel, limitInput, limitHelp, "pv-limit");
    if (pv.range) {
      body.append(h("div", { class: "range-row" },
        field("하한(이상) · " + pv.range.apiName, fromInput, rangeHelp, "pv-from"),
        field("상한(이하) · " + pv.range.apiName, toInput, echoTo, "pv-to"),
        limitField),
        h("div", { class: "form-error", id: "pv-range-error", role: "alert" }));
    } else {
      body.append(h("div", { class: "form-error", id: "pv-range-error", role: "alert" }));
    }

    const rows = h("div", { class: "filter-rows" });
    const conditionLabel = h("div", { class: "sub-label", hidden: !pv.filters.length }, "추가 조건", h("span", { class: "muted", text: "모두 만족(AND)" }));
    const drawRows = () => {
      rows.replaceChildren();
      conditionLabel.hidden = !pv.filters.length;
      pv.filters.forEach((f, index) => {
        const propSelect = h("select", { class: "select", "aria-label": "조건 " + (index + 1) + " 속성" },
          visibleProps.map((p) => h("option", { value: p.apiName, text: p.name + " · " + p.apiName, selected: p.apiName === f.property })));
        const opSelect = h("select", { class: "select", "aria-label": "조건 " + (index + 1) + " 연산자" },
          OPS.map(([v, t]) => h("option", { value: v, text: t, selected: v === f.op })));
        const valueInput = h("input", { class: "input filter-value", id: "pv-fv-" + index, "aria-label": "조건 " + (index + 1) + " 값", value: f.value, disabled: f.op === "isNull" || f.op === "isNotNull" });
        propSelect.addEventListener("change", () => { f.property = propSelect.value; edited(); });
        opSelect.addEventListener("change", () => { f.op = opSelect.value; valueInput.disabled = f.op === "isNull" || f.op === "isNotNull"; edited(); });
        valueInput.addEventListener("input", () => { f.value = valueInput.value; edited(); });
        // 오류는 해당 조건 행 바로 아래에 보인다.
        rows.append(h("div", { class: "filter-item" },
          h("div", { class: "filter-row" }, propSelect, opSelect, valueInput,
            iconButton({ icon: "x", label: "조건 " + (index + 1) + " 삭제", danger: true, onClick: () => { pv.filters.splice(index, 1); drawRows(); edited(); } })),
          h("div", { class: "form-error", id: "pv-fe-" + index, role: "alert" })));
      });
    };
    drawRows();

    body.append(
      conditionLabel,
      rows,
      h("div", { class: "preview-actions" },
        pv.range ? null : h("div", { class: "preview-actions__limit" }, limitField),
        h("button", {
          class: "btn btn--secondary btn--sm", type: "button",
          onclick: () => {
            if (pv.filters.length >= 49) return;
            pv.filters.push({ property: (visibleProps[0] || {}).apiName, op: "eq", value: "" });
            drawRows();
            rows.lastChild.querySelector("select").focus();
          },
        }, icon("plus"), "조건 추가"),
        h("span", { class: "spacer" }),
        h("button", { class: "btn btn--primary", type: "button", id: "pv-run", "aria-busy": pv.loading ? "true" : undefined, onclick: () => runPreview(0) }, icon("play"), "조회")));

    // 조회한 뒤에는 조건 카드를 한 줄 요약으로 접는다(결과가 없거나 오류면 펼친 채). 요약 줄은 펼침·접기 토글로 계속 남는다.
    const summary = h("button", {
      class: "pv-summary", type: "button", id: "pv-summary", "aria-expanded": pv.collapsed ? "false" : "true", "aria-controls": "pv-card", hidden: !(pv.collapsed || pv.committed),
      onclick: () => {
        pv.collapsed = !pv.collapsed;
        syncPreviewCard();
        if (pv.collapsed) return;
        const first = document.getElementById("pv-from");
        (first && !first.disabled ? first : document.getElementById("pv-run")).focus();
      },
    }, icon("pencil"), h("span", { class: "pv-summary__text", id: "pv-summary-text", text: previewSummaryText(pv, c) }), h("span", { class: "pv-summary__edit", id: "pv-summary-edit", text: pv.collapsed ? "조건 수정" : "조건 접기" }));
    panel.append(summary, card);
    syncKeyMode();

    main.classList.add("main--fit");
    main.classList.toggle("main--pv-collapsed", !!pv.collapsed);
    const resultSlot = h("div", { id: "preview-result", class: "preview-result", "aria-live": "polite" });
    panel.append(resultSlot);
    drawPreviewResult(resultSlot, visibleProps);
    if (pv.autorun) {
      pv.autorun = false;
      setTimeout(() => { if (state.preview === pv && state.tab === "preview") runPreview(pv.offset); }, 0);
    }
  }

  function buildFilters(pv) {
    const filters = [];
    if (pv.range) {
      const fix = (v) => (pv.withTime && /T\d{2}:\d{2}$/.test(v) ? v + ":00" : v);
      if (pv.from) filters.push({ property: pv.range.apiName, op: "gte", value: fix(pv.from) });
      if (pv.to) filters.push({ property: pv.range.apiName, op: "lte", value: fix(pv.to) });
    }
    const props = state.detail.properties;
    pv.filters.forEach((f) => {
      const prop = props.find((p) => p.apiName === f.property);
      filters.push({ property: f.property, op: f.op, value: castValue(String(f.value ?? ""), prop ? prop.dataType : "string", f.op) });
    });
    return filters;
  }

  // 요청 전에 막을 수 있는 입력 오류를 입력란에 표시한다(서버까지 보내지 않는다).
  function previewProblem(pv) {
    if (pv.range) {
      if (!pv.from || !pv.to) return { control: pv.from ? "pv-to" : "pv-from", text: "하한과 상한을 모두 지정하세요." };
      if (pv.from > pv.to) return { control: "pv-from", text: "하한이 상한보다 앞서야 합니다." };
      const max = constraintOf(state.detail.objectType).maxRangeDays;
      if (max && RANGE_INPUT.test(pv.from) && RANGE_INPUT.test(pv.to) && rangeSpanDays(pv.from, pv.to, pv.withTime) > max) {
        return { control: "pv-to", text: "조회 기간은 최대 " + max + "일입니다. 하한과 상한 사이를 줄이세요." };
      }
    }
    // 숫자 속성에 숫자가 아닌 값을 넣으면 서버에는 null로 가므로 보내기 전에 어느 조건인지 알려 준다.
    const props = state.detail.properties;
    for (let i = 0; i < pv.filters.length; i += 1) {
      const f = pv.filters[i];
      if (f.op === "isNull" || f.op === "isNotNull") continue;
      const prop = props.find((p) => p.apiName === f.property);
      const numeric = prop && (prop.dataType === "integer" || prop.dataType === "decimal");
      const parts = f.op === "in" ? String(f.value ?? "").split(",").map((x) => x.trim()) : [String(f.value ?? "").trim()];
      if (numeric && parts.some((x) => x === "" || !/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(x))) {
        return { control: "pv-fv-" + i, text: "조건 " + (i + 1) + ": " + prop.name + " 속성에는 숫자를 입력하세요.", filterIndex: i };
      }
    }
    return null;
  }

  // 지난 검증 오류 표시(입력칸 빨간 테두리와 문구)를 모두 거둔다.
  function clearPreviewProblems() {
    document.querySelectorAll("#pv-from, #pv-to, .filter-value").forEach((el) => el.removeAttribute("aria-invalid"));
    document.querySelectorAll("#pv-range-error, .filter-item .form-error").forEach((el) => { el.textContent = ""; });
  }

  // 기간을 입력하는 순간(칸을 벗어나거나 값을 고른 때) 최대 일수 초과·거꾸로 지정을 미리 알린다. 포커스는 옮기지 않는다.
  function warnRangeEarly(pv) {
    if (!pv.range || !pv.from || !pv.to) return;
    const problem = previewProblem(pv);
    if (!problem || problem.filterIndex !== undefined) return;
    clearPreviewProblems();
    const control = document.getElementById(problem.control);
    if (control) control.setAttribute("aria-invalid", "true");
    const slot = document.getElementById("pv-range-error");
    if (slot) slot.textContent = problem.text;
  }

  // 관계 링크로 이동했다가 돌아오면 눌렀던 링크로 포커스를 돌려준다.
  function restoreRelatedFocus() {
    if (!state.returnFocusKey) return;
    const target = Array.from(document.querySelectorAll("#preview-result [data-key]")).find((el) => el.dataset.key === state.returnFocusKey);
    if (!target) return;
    state.returnFocusKey = null;
    target.focus({ preventScroll: true });
  }

  function redrawPreviewResult() {
    const slot = document.getElementById("preview-result");
    const pv = state.preview;
    if (!slot || !pv || state.tab !== "preview") return;
    // 조회 중에는 이전 결과의 높이를 유지해 페이지가 줄어들며 스크롤 위치가 튀지 않게 한다.
    if (pv.loading) {
      const height = slot.offsetHeight;
      if (height) slot.style.minHeight = height + "px";
    } else {
      slot.style.minHeight = "";
    }
    slot.replaceChildren();
    slot.setAttribute("aria-busy", pv.loading ? "true" : "false");
    drawPreviewResult(slot, previewVisibleProps());
    restoreRelatedFocus();
    const run = document.getElementById("pv-run");
    if (run) {
      if (pv.loading) run.setAttribute("aria-busy", "true");
      else run.removeAttribute("aria-busy");
    }
  }

  // 서버 오류 번호: 2301은 그 키의 행이 없음, 2300은 타입이 없거나 숨김. 행이 없을 때만 빈 결과로 보고 나머지는 오류로 보인다.
  const INSTANCE_NOT_FOUND = 2301;
  const isMissingInstance = (error) => error instanceof api.ApiError && error.status === 404 && Number(error.body && error.body.code) === INSTANCE_NOT_FOUND;

  // 단건 조회 결과를 조회 결과 표와 같은 모양으로 바꾼다.
  async function readOneByKey(apiName, id) {
    try {
      const found = await api.instance(apiName, id);
      return { items: [found.instance], limit: 1, offset: 0, hasMore: false };
    } catch (error) {
      if (isMissingInstance(error)) return { items: [], limit: 1, offset: 0, hasMore: false };
      throw error;
    }
  }

  // 키 값이 PK 자료형의 형식이 아니면(정수 PK에 1.5 등) 어떤 행과도 일치할 수 없다. 서버 형식 오류 대신 "일치 없음"으로 본다.
  function keyCannotMatch(filters, props) {
    // 숫자가 아닌 값, 그리고 정수 PK에 0이 아닌 소수 값(예: 1.5)은 어떤 행과도 같을 수 없다.
    // 지수 표기(1E-7 등)처럼 숫자일 수 있는 값은 화면이 단정하지 않고 서버에 맡긴다.
    const types = new Map(props.map((p) => [p.apiName, p.dataType]));
    return filters.some((f) => {
      const type = types.get(f.property);
      if (type !== "integer" && type !== "decimal") return false;
      const text = String(f.value ?? "").trim();
      if (!/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(text)) return true;
      return type === "integer" && /^[+-]?\d+\.\d*[1-9]\d*$/.test(text);
    });
  }

  async function runPreview(offset) {
    const pv = state.preview;
    const type = state.detail.objectType;
    const problem = pv.keyLookup === null || pv.keyLookup === undefined ? previewProblem(pv) : null;
    clearPreviewProblems();
    if (problem) {
      const control = document.getElementById(problem.control);
      if (control) { control.setAttribute("aria-invalid", "true"); control.focus(); }
      const slot = document.getElementById(problem.filterIndex === undefined ? "pv-range-error" : "pv-fe-" + problem.filterIndex);
      if (slot) slot.textContent = problem.text;
      return;
    }
    if (pv.loading) return;
    const seq = ++pv.seq;
    pv.offset = offset || 0;
    pv.urlNotice = null;
    const urlNotice = document.getElementById("pv-url-notice");
    if (urlNotice) urlNotice.remove();
    pv.ran = ranConditions(pv, pv.offset);
    pv.committed = true;
    pv.loading = true;
    pv.error = null;
    pv.stale = false;
    pv.editedWhileLoading = false;
    writeUrl(true);
    redrawPreviewResult();
    try {
      const data = pv.keyLookup !== null && pv.keyLookup !== undefined
        ? (keyCannotMatch(pv.filters, state.detail.properties) ? { items: [], limit: 1, offset: 0, hasMore: false } : await readOneByKey(type.apiName, pv.keyLookup))
        : await api.queryObjects(type.apiName, buildFilters(pv), Math.max(1, Math.min(100, pv.limit)), pv.offset);
      if (seq !== pv.seq || state.preview !== pv) return;
      pv.result = data;
      if (pv.editedWhileLoading) {
        // 기다리는 사이 조건을 바꿨다면 이 응답은 지금 조건의 결과가 아니다: 행이 있으면 "이전 조건의 결과"로 두고 바꾼 입력이 보이게 펼쳐 둔다.
        pv.stale = data.items.length > 0;
        if (!pv.stale) pv.result = null;
        pv.collapsed = false;
      } else {
        // 결과가 없으면 조건을 고쳐 다시 조회해야 하므로 접지 않는다.
        pv.collapsed = data.items.length > 0;
      }
    } catch (error) {
      if (seq !== pv.seq || state.preview !== pv) return;
      pv.result = null;
      pv.error = error;
      pv.collapsed = false;
    }
    pv.editedWhileLoading = false;
    pv.loading = false;
    redrawPreviewResult();
    syncPreviewCard();
  }

  // 관계로 이어진 값을 누르면 대상 타입의 조회 미리보기를 그 값(PK = 값)으로 연다. 뒤로 가기로 돌아올 수 있다.
  // 복합 PK 대상 관계는 연결 속성 값 전부를 대상 PK별 조건으로 한 번에 걸어 정확히 한 건을 연다.
  let relatedSeq = 0;
  async function openRelated(link, value, row) {
    // 응답을 기다리는 사이 다른 타입을 고르거나 다른 링크를 누르면 이 이동은 버린다.
    const token = ++relatedSeq;
    const started = { id: state.selectedId, page: state.page, tab: state.tab };
    const originText = row && state.detail ? state.detail.objectType.name + " " + rowKeyText(row) + "의 ‘" + link.name + "’ 관계로 이동" : null;
    state.returnFocusKey = row && state.detail ? relationKey(row, link) : null;
    let detail;
    try {
      detail = await api.typeDetail(link.targetTypeId);
    } catch (error) {
      if (token === relatedSeq) toast("danger", "대상 타입을 열지 못했습니다: " + describeError(error).title);
      return;
    }
    if (token !== relatedSeq || state.selectedId !== started.id || state.page !== started.page || state.tab !== started.tab) return;
    const pk = (detail.properties || []).find((p) => p.isPrimaryKey && isVisible(p));
    const composite = !!joinPairs(link);
    const rawFilters = composite ? compositeFilters(link, row) || [] : pk ? [[pk.apiName, "eq", String(value)]] : [];
    // 조건 값도 서버 정규형으로 맞춘다(date가 JSON에서 T00:00:00으로 오거나 decimal 끝자리 0가 있어도 조건 검증·주소가 같게).
    const keyTypes = new Map((detail.properties || []).map((p) => [p.apiName, p.dataType]));
    const filters = rawFilters.map((f) => [f[0], f[1], canonicalKeyText(String(f[2]), keyTypes.get(f[0]))]);
    const visibleNames = new Set((detail.properties || []).filter(isVisible).map((p) => p.apiName));
    const complete = composite ? filters.length === link.joinKeys.length && filters.every((f) => visibleNames.has(f[0])) : !!pk;
    // 모든 키를 아는 이동은 단일·복합 모두 단건 조회 경로(기간 제약 없음)로 바로 연다. 기간 필수 타입도 마찬가지다.
    state.urlPreview = {
      from: "", to: "", limit: 20, offset: 0, filters: complete ? filters : [], run: complete,
      origin: originText ? { text: originText } : null,
    };
    state.page = "types";
    state.selectedId = link.targetTypeId;
    state.tab = "preview";
    state.preview = null;
    state.banner = null;
    writeUrl(false);
    renderTypeList();
    loadDetail(link.targetTypeId);
    if (!complete) toast("warn", "연결 값이 비어 있어 조건을 만들지 못했습니다. 직접 조건을 지정하세요.");
  }

  // 결과의 관계 링크를 알아보는 키(행 키 + 관계). 돌아왔을 때 눌렀던 링크로 포커스를 돌려주는 데 쓴다.
  function relationKey(row, link) {
    return "rel:" + rowKeyText(row) + "|" + link.apiName;
  }

  // 출발 행을 알아볼 수 있는 글자: 보이는 PK 값을 " / "로 잇는다.
  function rowKeyText(row) {
    const values = (row && row.properties) || {};
    const keys = state.detail.properties.filter((p) => p.isPrimaryKey && isVisible(p)).map((p) => values[p.apiName]).filter((v) => v !== undefined && v !== null);
    return keys.join(" / ");
  }

  function previewCell(p, item, link) {
    const value = item.properties ? item.properties[p.apiName] : undefined;
    if (value === undefined) return h("td", { title: "응답에 이 값이 없습니다" }, h("span", { class: "cell-null", text: "–" }));
    if (value === null) return h("td", null, h("span", { class: "cell-null", text: "null" }));
    if (value === "") return h("td", { title: "빈 문자열" }, h("span", { class: "cell-null", text: "(빈 문자열)" }));
    const raw = typeof value === "object" ? JSON.stringify(value) : String(value);
    const numeric = p.dataType === "integer" || p.dataType === "decimal";
    const text = p.dataType === "date" || p.dataType === "datetime" ? formatDbValue(raw, p.dataType) : raw;
    const code = p.isPrimaryKey || p.dataType === "date" || p.dataType === "datetime" || !!link;
    if (link) {
      return h("td", { class: "cell-code", title: text },
        h("button", { class: "link-btn", type: "button", text, dataset: { key: relationKey(item, link) }, title: (link.targetTypeName || "대상 타입") + " " + text + " 열기", onclick: () => openRelated(link, value, item) }));
    }
    return h("td", { class: numeric ? "num" : code ? "cell-code" : undefined, title: text, text });
  }

  // 복합 관계는 결과 표 끝에 관계 이름 열 한 칸으로 보인다(연결 속성 값 전부가 한 링크).
  function compositeCell(link, item) {
    const filters = compositeFilters(link, item);
    if (!filters) return h("td", { title: "연결 속성 값 중 비어 있는 것이 있어 대상이 없습니다" }, h("span", { class: "cell-null", text: "–" }));
    const text = compositeLabel(filters);
    return h("td", { class: "cell-code", title: link.name + " " + text },
      h("button", { class: "link-btn", type: "button", text, dataset: { key: relationKey(item, link) }, title: (link.targetTypeName || "대상 타입") + " " + text + " 열기", onclick: () => openRelated(link, null, item) }));
  }

  function drawPreviewResult(slot, visibleProps) {
    const pv = state.preview;
    if (pv.error) {
      slot.append(errorNotice(pv.error));
      return;
    }
    const type = state.detail.objectType;
    const links = state.detail.links || [];
    if (!pv.result && !pv.loading) {
      slot.append(h("div", { class: "table-box table-box--fill" }, h("table", { class: "table" }, h("tbody", null, emptyRow(1, "조건을 정한 뒤 조회를 누르세요. 결과는 저장되지 않습니다.")))));
      return;
    }
    const cols = previewColumns(visibleProps);
    const compLinks = links.filter((l) => l.sourceTypeId === type.id && joinPairs(l));
    const colCount = cols.length + compLinks.length;
    const rowsNow = pv.result ? pv.result.items : [];
    const width = (p) => previewColWidth(p, rowsNow) + "px";
    const table = h("table", { class: "table" }, h("colgroup", null, cols.map((p) => h("col", { width: width(p) })), compLinks.map(() => h("col", { width: "150px" }))));
    table.style.minWidth = (previewTableWidth(cols, rowsNow) + compLinks.length * 150) + "px";
    // 좁은 화면에서 가로로 스크롤해도 첫 열(PK)이 보이도록 고정한다.
    const headClass = (p, i) => [p.dataType === "integer" || p.dataType === "decimal" ? "num" : "", i === 0 ? "col-sticky" : ""].filter(Boolean).join(" ") || undefined;
    table.append(h("thead", null, h("tr", null, cols.map((p, i) => h("th", { scope: "col", title: p.apiName, class: headClass(p, i), text: p.name })),
      compLinks.map((l) => h("th", { scope: "col", title: l.apiName + " · " + viaText(l), text: "→ " + l.name })))));
    const body = h("tbody");
    if (pv.loading) fillSkeleton(body, colCount, 6);
    else if (!pv.result.items.length) body.append(emptyRow(colCount, "조건에 맞는 행이 없습니다"));
    else {
      pv.result.items.forEach((item) => {
        body.append(h("tr", null, cols.map((p, i) => {
          const cell = previewCell(p, item, links.find((l) => l.sourceTypeId === type.id && !joinPairs(l) && l.viaPropertyId === p.id));
          if (i === 0) cell.classList.add("col-sticky");
          return cell;
        }), compLinks.map((l) => compositeCell(l, item))));
      });
    }
    table.append(body);
    const stale = !!pv.stale && !pv.loading;
    // 조건을 바꾼 뒤에는 이 표가 지금 조건의 결과가 아님을 문구와 흐림으로 알린다.
    if (stale) slot.append(h("div", { class: "notice notice--info stale-note", role: "status" }, icon("info"), h("div", { class: "notice__body" }, "조건을 바꿨습니다. 아래는 이전 조건의 결과입니다. 조회를 눌러 새 결과를 불러오세요.")));
    const box = h("div", { class: "table-box table-box--fill table-box--page" + (stale ? " is-stale" : ""), tabindex: "0", "aria-label": "조회 결과 표" }, table);
    slot.append(box);
    if (pv.result && !pv.loading) {
      const r = pv.result;
      const first = r.items.length ? pv.offset + 1 : 0;
      const pagerOff = (disabled) => (disabled || stale ? "true" : "false");
      const hint = h("span", { class: "scroll-hint", hidden: true, text: "옆으로 밀면 더 많은 열이 있습니다 →" });
      watchOverflow(box, hint);
      slot.append(h("div", { class: "table-foot" },
        h("span", { text: r.items.length ? first + "–" + (pv.offset + r.items.length) + "행 표시" : "표시할 행 없음" }),
        isKeyMode(pv) ? null : h("span", { text: "적용 최대 건수 " + r.limit }),
        hint,
        h("span", { class: "spacer" }),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", "aria-disabled": pagerOff(pv.offset === 0), onclick: () => { if (pv.offset > 0 && !pv.stale) runPreview(Math.max(0, pv.offset - r.limit)); } }, "이전"),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", "aria-disabled": pagerOff(!r.hasMore), onclick: () => { if (r.hasMore && !pv.stale) runPreview(pv.offset + r.limit); } }, "다음"),
        r.hasMore ? null : h("span", { text: "마지막 페이지입니다" })));
    }
  }

  // ── revision별 변경 내용 보기(AGENT-345) ─────────────────────────────
  const TYPE_FIELD_LABEL = {
    name: "표시 이름", description: "설명", datasourceConnectionId: "데이터 소스 연결", datasourceSchema: "스키마", datasourceTable: "테이블",
    isVisible: "표시 여부", isDeleted: "삭제 여부", queryRangePropertyId: "조회 범위 속성", queryMaxRangeDays: "최대 일수",
    queryMaxHops: "관계 탐색 단계", queryGuide: "조회 안내",
  };
  const PROP_FIELD_LABEL = {
    name: "표시 이름", dataType: "자료형", required: "필수", isTitle: "제목 속성", isPrimaryKey: "PK", datasourceColumn: "물리 컬럼",
    isVisible: "표시 여부", isDeleted: "삭제 여부", description: "설명",
  };
  const LINK_FIELD_LABEL = {
    name: "이름", inverseName: "역방향 이름", inverseApiName: "역방향 API 이름", targetTypeId: "대상 타입", viaPropertyId: "연결 속성", viaKeys: "연결 속성 짝(이 타입 속성 → 대상 PK)",
    cardinality: "관계 방식", description: "설명", isDeleted: "삭제 여부",
  };

  // 두 revision snapshot({objectType, properties, links})을 비교한다. prev가 없으면 최초 등록으로 본다.
  function diffSnapshots(prev, cur) {
    const out = { type: [], properties: [], links: [], initial: !prev };
    const changedRows = (labels, a, b) => Object.keys(labels)
      .filter((key) => JSON.stringify(a ? a[key] ?? null : null) !== JSON.stringify(b ? b[key] ?? null : null))
      .map((key) => ({ key, label: labels[key], before: a ? a[key] ?? null : null, after: b ? b[key] ?? null : null }));
    out.type = prev ? changedRows(TYPE_FIELD_LABEL, prev.objectType, cur.objectType) : [];
    // 복합 관계는 viaKeys가 연결 속성 전부를 담고 viaPropertyId는 그 첫 쌍일 뿐이라 같이 보이면 중복이다.
    const composite = (x) => !!(x && Array.isArray(x.viaKeys) && x.viaKeys.length);
    const listDiff = (key, labels, nameOf, dropRow) => {
      const before = new Map(((prev && prev[key]) || []).map((x) => [x.id, x]));
      const after = new Map(((cur && cur[key]) || []).map((x) => [x.id, x]));
      const items = [];
      after.forEach((item, id) => {
        const old = before.get(id);
        if (!old) {
          items.push({ kind: item.isDeleted ? "deleted" : "added", label: nameOf(item), rows: changedRows(labels, null, item).filter((r) => r.after !== null && r.after !== false && !(dropRow && dropRow(r, null, item))) });
          return;
        }
        const rows = changedRows(labels, old, item).filter((r) => !(dropRow && dropRow(r, old, item)));
        if (!rows.length) return;
        const kind = !old.isDeleted && item.isDeleted ? "deleted" : old.isDeleted && !item.isDeleted ? "restored" : "changed";
        items.push({ kind, label: nameOf(item), rows: kind === "changed" ? rows : rows.filter((r) => r.key !== "isDeleted") });
      });
      before.forEach((item, id) => { if (!after.has(id)) items.push({ kind: "deleted", label: nameOf(item), rows: [] }); });
      return items;
    };
    out.properties = listDiff("properties", PROP_FIELD_LABEL, (p) => p.name + " (" + p.apiName + ")");
    out.links = listDiff("links", LINK_FIELD_LABEL, (l) => l.name + " (" + l.apiName + ")", (r, a, b) => r.key === "viaPropertyId" && (composite(a) || composite(b)));
    return out;
  }

  // 변경 표의 모양은 항목 종류가 정한다: 추가는 "항목 | 값", 삭제는 이전 값(빨강만), 수정·복원은 값을 지워도 항상 전후 비교.
  function diffTableMode(kind) {
    if (kind === "added") return "added";
    if (kind === "deleted") return "removed";
    return "changed";
  }

  const DIFF_KIND = { added: ["추가", "ok"], changed: ["수정", "accent"], deleted: ["삭제", "danger"], restored: ["복원", "outline"] };

  // 복합 관계의 연결 속성 짝을 "via → 대상PK" 목록으로 읽는다. 대상 PK 이름은 대상 타입 속성(targetNames)에서 찾는다.
  function viaKeysText(value, snapshot, targetNames) {
    const own = new Map((snapshot.properties || []).map((x) => [x.id, x.apiName]));
    const names = targetNames || new Map();
    return value.map((k) => (own.get(k.via) || "(다른 타입의 속성)") + " → " + (names.get(k.target) || own.get(k.target) || "(대상 PK)")).join(", ");
  }

  function describeRevisionValue(key, value, snapshot, targetNames) {
    if (value === null || value === undefined || value === "") return "없음";
    if (key === "description" || key === "queryGuide") return mdView(value);
    if (typeof value === "boolean") return value ? "예" : "아니오";
    if (key === "viaKeys" && Array.isArray(value)) return viaKeysText(value, snapshot, targetNames);
    if (key === "queryRangePropertyId" || key === "viaPropertyId") {
      const p = (snapshot.properties || []).find((x) => x.id === value);
      return p ? p.name + " (" + p.apiName + ")" : "(다른 타입의 속성)";
    }
    if (key === "datasourceConnectionId") return connectionName(value);
    if (key === "targetTypeId") { const t = state.types.find((x) => x.id === value); return t ? t.name + " (" + t.apiName + ")" : "(다른 타입)"; }
    if (key === "cardinality") return (CARDINALITIES.find((c) => c[0] === value) || [null, value])[1];
    return String(value);
  }

  function revisionDiffView(diff, prevSnap, curSnap, targetNames) {
    const wrap = h("div", null);
    const total = diff.type.length + diff.properties.length + diff.links.length;
    const counts = (list) => ["added", "changed", "deleted", "restored"].map((k) => [k, list.filter((x) => x.kind === k).length]).filter(([, n]) => n);
    const summary = [];
    if (diff.initial) summary.push("최초 등록입니다. 이 변경에서 만들어진 속성 " + diff.properties.length + "개·관계 " + diff.links.length + "개를 보여 줍니다.");
    else if (!total) summary.push("이 변경에서 바뀐 내용이 없습니다.");
    else {
      if (diff.type.length) summary.push("타입 정보 " + diff.type.length + "항목 수정");
      counts(diff.properties).forEach(([k, n]) => summary.push("속성 " + DIFF_KIND[k][0] + " " + n));
      counts(diff.links).forEach(([k, n]) => summary.push("관계 " + DIFF_KIND[k][0] + " " + n));
    }
    wrap.append(h("p", { class: "section__hint", text: summary.join(" · ") }));
    const emptyValue = (v) => v === null || v === undefined || v === "";
    const rowsTable = (rows, kind) => {
      const mode = diffTableMode(kind);
      const body = h("tbody");
      if (mode !== "changed") {
        const isAdd = mode === "added";
        rows.forEach((r) => body.append(h("tr", null, h("td", { text: r.label }),
          h("td", { class: isAdd ? "" : "diff__before" }, describeRevisionValue(r.key, isAdd ? r.after : r.before, isAdd ? curSnap : prevSnap || curSnap, targetNames)))));
        return h("table", { class: "diff" }, h("thead", null, h("tr", null, h("th", { text: "항목" }), h("th", { text: isAdd ? "값" : "이전 값" }))), body);
      }
      rows.forEach((r) => body.append(h("tr", { class: "is-changed" }, h("td", { text: r.label }),
        h("td", { class: emptyValue(r.before) ? "diff__none" : "diff__before" }, describeRevisionValue(r.key, r.before, prevSnap || curSnap, targetNames)),
        h("td", { class: emptyValue(r.after) ? "diff__none" : "diff__after" }, describeRevisionValue(r.key, r.after, curSnap, targetNames)))));
      return h("table", { class: "diff" }, h("thead", null, h("tr", null, h("th", { text: "항목" }), h("th", { text: "변경 전" }), h("th", { text: "변경 후" }))), body);
    };
    // 최초 등록: 속성·관계를 행으로 하는 표 하나씩으로 줄인다.
    const initialTables = () => {
      const props = ((curSnap && curSnap.properties) || []).filter((p) => !p.isDeleted);
      const links = ((curSnap && curSnap.links) || []).filter((l) => !l.isDeleted);
      if (props.length) {
        const body = h("tbody");
        props.forEach((p) => body.append(h("tr", null,
          h("td", null, p.name, h("span", { class: "muted mono", text: " " + p.apiName })), h("td", { text: p.dataType }),
          h("td", { text: [p.isPrimaryKey ? "PK" : "", p.isTitle ? "제목" : ""].filter(Boolean).join(" · ") || "–" }),
          h("td", { class: "mono", text: p.datasourceColumn || "–" }), h("td", { text: p.isVisible === false ? "숨김" : "표시" }))));
        wrap.append(h("section", { class: "section" }, h("h3", { class: "section__title", text: "속성 " + props.length + "개" }),
          h("table", { class: "diff diff--list" }, h("thead", null, h("tr", null, ["이름", "자료형", "PK·제목", "물리 컬럼", "표시"].map((t) => h("th", { text: t })))), body)));
      }
      if (links.length) {
        const body = h("tbody");
        links.forEach((l) => body.append(h("tr", null, h("td", null, l.name, h("span", { class: "muted mono", text: " " + l.apiName })),
          h("td", { text: describeRevisionValue("targetTypeId", l.targetTypeId, curSnap) }), h("td", { text: describeRevisionValue("cardinality", l.cardinality, curSnap) }))));
        wrap.append(h("section", { class: "section" }, h("h3", { class: "section__title", text: "관계 " + links.length + "개" }),
          h("table", { class: "diff diff--list" }, h("thead", null, h("tr", null, ["이름", "대상 타입", "관계 수"].map((t) => h("th", { text: t })))), body)));
      }
    };
    if (diff.type.length) wrap.append(h("section", { class: "section" }, h("h3", { class: "section__title", text: "타입 정보" }), rowsTable(diff.type, "changed")));
    const group = (title, items) => {
      if (!items.length) return;
      const section = h("section", { class: "section" }, h("h3", { class: "section__title", text: title }));
      items.forEach((item) => {
        const [kindText, kindClass] = DIFF_KIND[item.kind];
        section.append(h("div", { class: "diff__item" }, h("div", { class: "diff__head" }, badge(kindText, kindClass), h("span", { class: "cq-kv", text: item.label })),
          item.rows.length && item.kind !== "deleted" ? rowsTable(item.rows, item.kind) : null));
      });
      wrap.append(section);
    };
    if (diff.initial) initialTables();
    else { group("속성", diff.properties); group("관계", diff.links); }
    return wrap;
  }

  async function openRevisionDiff(typeId, revision) {
    const slotBody = h("div", { "aria-busy": "true" }, h("span", { class: "skeleton skeleton--line" }));
    const dialog = openDialog({ title: "변경 번호 " + revision + " 변경 내용", wide: true, readOnly: true, body: slotBody });
    try {
      const [cur, prev] = await Promise.all([api.revision(typeId, revision), revision > 1 ? api.revision(typeId, revision - 1) : Promise.resolve(null)]);
      // 복합 관계의 대상 PK 이름은 대상 타입의 속성에서 찾는다(스냅샷에는 이 타입의 속성만 있다). 못 읽으면 "(대상 PK)"로 둔다.
      const targetNames = new Map();
      const targetIds = new Set([prev, cur].flatMap((snap) => ((snap && snap.links) || []).filter((l) => Array.isArray(l.viaKeys) && l.viaKeys.length).map((l) => l.targetTypeId)));
      await Promise.all(Array.from(targetIds, async (id) => {
        try {
          const d = await api.typeDetail(id);
          (d.properties || []).forEach((x) => targetNames.set(x.id, x.apiName));
        } catch (error) { /* 이름만 못 보일 뿐이다 */ }
      }));
      slotBody.replaceChildren(revisionDiffView(diffSnapshots(prev, cur), prev, cur, targetNames));
    } catch (error) {
      slotBody.replaceChildren(errorNotice(error));
    }
    slotBody.removeAttribute("aria-busy");
    return dialog;
  }

  // 변경 이력의 "작업" 칸: 속성·관계 변경이면 바뀐 항목 이름을 snapshot 비교로 덧붙인다(이력 응답에는 대상이 없다).
  const revisionSnapshots = new Map();
  function revisionSnapshot(typeId, revision) {
    const key = typeId + ":" + revision;
    if (!revisionSnapshots.has(key)) {
      const pending = api.revision(typeId, revision);
      pending.catch(() => revisionSnapshots.delete(key));
      revisionSnapshots.set(key, pending);
    }
    return revisionSnapshots.get(key);
  }
  function revisionOperationCell(r) {
    const label = operationLabel(r.operation, r.reason);
    const key = String(r.operation || "").replace("_ontology_", "_");
    const wanted = /_property$/.test(key) ? "properties" : /_link$/.test(key) ? "links" : null;
    const td = h("td", { title: label }, h("span", { text: label }));
    const typeId = state.detail && state.detail.objectType.id;
    if (!wanted || !typeId) return td;
    const sub = h("span", { class: "cell-desc" });
    td.append(sub);
    Promise.all([revisionSnapshot(typeId, r.revision), r.revision > 1 ? revisionSnapshot(typeId, r.revision - 1) : Promise.resolve(null)])
      .then(([cur, prev]) => {
        const names = diffSnapshots(prev, cur)[wanted].map((item) => item.label);
        if (!names.length || !sub.isConnected) return;
        sub.textContent = names.slice(0, 2).join(", ") + (names.length > 2 ? " 외 " + (names.length - 2) + "개" : "");
        td.dataset.tip = label + " · " + names.join(", ");
      })
      .catch(() => {});
    return td;
  }

  // 행 클릭은 마우스 편의다. 키보드는 눈 버튼이 포커스를 받아 같은 동작을 하고, 닫으면 포커스도 눈 버튼으로 돌아온다.
  function openOnRowClick(eye) {
    return (e) => { if (e.target.closest("button, a")) return; eye.focus(); eye.click(); };
  }

  // 변경 이력 탭
  function renderHistory(panel) {
    const table = h("table", { class: "table table--wide" },
      colgroup(["9%", "15%", "17%", "31%", "20%", "64px"]),
      h("thead", null, h("tr", null, th("변경 번호", "num"), th("작업"), th("작업자"), th("사유"), th("시각(KST)"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))));
    const body = h("tbody");
    if (state.revisionsError) {
      const id = state.detail && state.detail.objectType.id;
      panel.append(errorNotice(state.revisionsError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => { state.revisionsError = null; renderMain(); loadRevisions(id, state.seq.detail); } }, "다시 시도")]));
      body.append(emptyRow(6, "이력을 불러오지 못했습니다"));
    }
    if (!state.revisions && !state.revisionsError) fillSkeleton(body, 6, 4);
    else if (state.revisions && !state.revisions.items.length) body.append(emptyRow(6, "이력이 없습니다"));
    (state.revisions ? state.revisions.items : []).forEach((r) => {
      const eye = iconButton({ icon: "eye", label: "변경 번호 " + r.revision + " 변경 내용 보기", tip: "이 변경에서 바뀐 내용 보기", key: "rev-" + r.revision,
        onClick: () => openRevisionDiff(state.detail.objectType.id, r.revision) });
      body.append(h("tr", { class: "row-click", onclick: openOnRowClick(eye) },
        tdText(r.revision, "num"),
        revisionOperationCell(r),
        tdText(actorLabel(r.actor)),
        tdText(r.reason || (r.restoredFromRevision ? "변경 번호 " + r.restoredFromRevision + "에서 복원" : "")),
        tdText(formatTime(r.createdAt), "cell-code cell-time"),
        h("td", { class: "col-actions" }, h("div", { class: "cell-actions" }, eye))));
    });
    table.append(body);
    panel.append(h("p", { class: "section__hint", text: "최근 10번의 변경입니다. 변경 번호는 변경할 때마다 1씩 올라갑니다. 눈 아이콘으로 그 변경에서 바뀐 내용을 볼 수 있습니다. 이 화면에서는 이전 상태로 되돌릴 수 없으니 필요하면 관리자에게 요청하세요." }));
    panel.append(h("div", { class: "table-box table-box--fill", tabindex: "0", "aria-label": "변경 이력 표" }, table));
  }

  // 화면의 모든 서버 시각은 KST(Asia/Seoul)로 통일해 보여 준다. 브라우저·OS 시간대에 따라 달라지지 않는다.
  // 오프셋이 없는 값은 서버가 UTC로 돌려준 것으로 본다(서버는 +00:00을 붙인다).
  const KST_PARTS = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  function parseServerTime(value) {
    if (typeof value !== "string" || !value) return null;
    const text = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value) ? value + "Z" : value;
    const d = new Date(text);
    return isNaN(d.getTime()) ? null : d;
  }
  const actorLabel = (actor) => (actor === "auth-disabled" ? "인증 꺼짐(익명)" : actor || "–");
  function formatTime(value, withSeconds) {
    const d = parseServerTime(value);
    if (!d) return value ? String(value) : "";
    const p = Object.fromEntries(KST_PARTS.formatToParts(d).map((x) => [x.type, x.value]));
    return p.year + "-" + p.month + "-" + p.day + " " + p.hour + ":" + p.minute + (withSeconds ? ":" + p.second : "");
  }
  // 원본 DB 값(시간대 없는 DB 기준 시각)은 변환하지 않고 모양만 읽기 좋게 바꾼다.
  function formatDbValue(value, dataType) {
    if (typeof value !== "string") return String(value);
    if (dataType === "date") return value.slice(0, 10);
    if (dataType === "datetime") {
      const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(\.\d+)?/.exec(value);
      return m ? m[1] + " " + m[2] + (m[3] && /[1-9]/.test(m[3]) ? m[3] : "") : value;
    }
    return value;
  }

  // ── 대화상자 ─────────────────────────────
  function focusKeyOf(el) {
    return el ? el.dataset.key || el.id || el.getAttribute("aria-label") || (el.textContent || "").trim() : "";
  }
  function refocus(opener, key) {
    if (opener && opener.isConnected) { opener.focus({ preventScroll: true }); return; }
    if (!key) return;
    const scope = [main, document.getElementById("type-panel"), document.body];
    for (const root of scope) {
      const found = Array.from(root.querySelectorAll("button, [role=option], a")).find((el) => focusKeyOf(el) === key);
      if (found) { found.focus({ preventScroll: true }); return; }
    }
  }

  // 사용자가 대화상자 안에서 입력·선택·버튼으로 내용을 바꿨는지 기억한다. 값을 비교하지 않으므로
  // 나중에 열린 고르기 창처럼 값이 늘어나는 것만으로는 "바뀜"이 되지 않는다([data-no-dirty] 안의 조작은 제외).
  function trackUserEdits(dialog) {
    let touched = false;
    const touch = (event) => {
      if (event.target && event.target.closest && (event.target.closest("[data-no-dirty]") || event.target.closest(".source-picker"))) return;
      // 값이 바뀌는 조작만 변경으로 본다: 입력·선택 이벤트, 그리고 값을 바꾸는 버튼([data-dirty]: 행 추가·삭제, 채우기).
      // 고르기 열기·접기·검색·목록 조회처럼 값을 바꾸지 않는 버튼은 세지 않는다.
      if (event.type === "click" && !(event.target.closest && event.target.closest("[data-dirty]"))) return;
      touched = true;
    };
    ["input", "change", "click"].forEach((type) => dialog.addEventListener(type, touch));
    return { isDirty: () => touched, reset: () => { touched = false; } };
  }

  // 오류 표시가 붙은 칸을 고칠 때만 그 표시를 풀고, 다른 칸에 아직 오류가 남아 있지 않을 때 위쪽 오류 상자를 거둔다.
  // 오류 칸이 없는 안내(409 충돌 등)와 다른 칸의 입력은 오류 상자를 지우지 않는다.
  function clearDialogErrors(control, slot, root) {
    if (!control || !control.getAttribute || control.getAttribute("aria-invalid") !== "true") return;
    control.removeAttribute("aria-invalid");
    if (!root.querySelector('[aria-invalid="true"]')) slot.replaceChildren();
  }

  function confirmDiscard(onDiscard) {
    let discard = false;
    const confirm = openDialog({
      title: "입력한 내용을 버릴까요?", danger: true, submitLabel: "버리고 닫기",
      body: h("p", { text: "저장하지 않은 입력이 있습니다. 닫으면 입력한 내용이 사라집니다." }),
      onSubmit: async () => { discard = true; return false; },
    });
    // 확인 창이 완전히 닫힌 뒤 원래 대화상자를 닫아야 포커스가 원래 여는 버튼으로 돌아간다.
    confirm.addEventListener("close", () => { if (discard) onDiscard(); });
  }

  function openDialog({ title, wide, body, submitLabel, danger, onSubmit, readOnly }) {
    const opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : null;
    const openerKey = focusKeyOf(opener);
    const errorSlot = h("div", { class: "dialog__error" });
    // 읽기 전용 대화상자는 확정하는 것처럼 보이는 버튼 없이 "닫기"만 둔다.
    const submit = h("button", { class: "btn " + (danger ? "btn--danger-fill" : "btn--primary"), type: "submit", hidden: !!readOnly }, submitLabel || "확인");
    const cancel = h("button", { class: "btn btn--secondary", type: "button" }, readOnly ? "닫기" : "취소");
    const form = h("form", { class: "dialog__form", novalidate: true },
      h("div", { class: "dialog__head" },
        h("h2", { class: "dialog__title", text: title }),
        iconButton({ icon: "x", label: "닫기", onClick: () => close() })),
      h("div", { class: "dialog__body" }, body),
      // 오류 띠는 스크롤되는 본문 밖, 바닥글 안(버튼 줄 위)에 두어 저장에 실패해도 항상 보이고 입력칸·표를 덮지 않는다.
      h("div", { class: "dialog__foot" }, errorSlot, cancel, submit));
    // wide: "x"는 트리플 표(주소 세 칸)가 들어가는 대화상자다.
    const dialog = h("dialog", { class: "dialog" + (wide ? " dialog--wide" : "") + (wide === "x" ? " dialog--xwide" : ""), "aria-label": title }, form);
    let busy = false;
    let downOnBackdrop = false;
    const edits = trackUserEdits(dialog);

    function close() {
      if (busy) return;
      dialog.close();
    }
    // Esc·바깥 클릭은 실수로 누르기 쉬우므로, 입력한 내용이 있으면 버릴지 먼저 묻는다.
    function requestClose() {
      if (busy) return;
      if (!readOnly && edits.isDirty()) confirmDiscard(() => dialog.close());
      else dialog.close();
    }
    // 입력을 고치면 그 칸의 오류 표시와 위쪽 오류 상자를 거둔다(고친 뒤에도 지난 오류가 남지 않게).
    const clearErrors = (event) => { if (!busy) clearDialogErrors(event.target, errorSlot, dialog); };
    dialog.addEventListener("input", clearErrors);
    dialog.addEventListener("change", clearErrors);
    dialog.addEventListener("close", () => {
      // 알림 영역이 이 대화상자 안에 있으면 지워지지 않게 문서로 되돌린다.
      const region = document.getElementById("toast-region");
      if (region && dialog.contains(region)) document.body.append(region);
      if (dialog.contains(tooltip)) { tooltip.hidden = true; document.body.append(tooltip); }
      dialog.remove();
      refocus(opener, openerKey);
    });
    dialog.addEventListener("cancel", (event) => {
      if (busy) { event.preventDefault(); return; }
      if (!readOnly && edits.isDirty()) {
        event.preventDefault();
        confirmDiscard(() => dialog.close());
      }
    });
    // 배경 클릭으로만 닫는다(내부에서 시작한 드래그는 무시).
    dialog.addEventListener("mousedown", (event) => { downOnBackdrop = event.target === dialog; });
    dialog.addEventListener("click", (event) => {
      if (downOnBackdrop && event.target === dialog) requestClose();
      downOnBackdrop = false;
    });
    cancel.addEventListener("click", close);
    // 선택 상자에서 Enter는 목록을 고르는 키라 등록·저장을 제출하지 않는다(텍스트 입력칸의 Enter 제출은 그대로).
    form.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && event.target && event.target.tagName === "SELECT") event.preventDefault();
      // 자동완성(datalist) 입력칸의 Enter는 후보 고르기에 쓰므로 제출하지 않는다.
      if (event.key === "Enter" && event.target && event.target.tagName === "INPUT" && event.target.getAttribute("list")) event.preventDefault();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy) return;
      errorSlot.replaceChildren();
      dialog.querySelectorAll("[aria-invalid]").forEach((el) => el.removeAttribute("aria-invalid"));
      busy = true;
      submit.setAttribute("aria-busy", "true");
      submit.disabled = true;
      cancel.disabled = true;
      try {
        const keepOpen = await onSubmit(errorSlot);
        busy = false;
        if (keepOpen !== true) dialog.close();
      } catch (error) {
        busy = false;
        errorSlot.append(errorNotice(error));
      } finally {
        submit.removeAttribute("aria-busy");
        submit.disabled = false;
        cancel.disabled = false;
      }
    });
    document.body.append(dialog);
    dialog.showModal();
    const first = dialog.querySelector(".dialog__body input:not([readonly]):not([disabled]), .dialog__body select, .dialog__body textarea");
    if (first) first.focus();
    return dialog;
  }

  function invalid(slot, message, control) {
    if (control) {
      control.setAttribute("aria-invalid", "true");
      control.focus();
    }
    slot.append(notice("danger", "입력 값을 확인하세요", message));
    return true;
  }

  const IDENT = /^[A-Za-z_][A-Za-z0-9_$#]*$/;
  // 도움말과 오류 문구가 같은 규칙을 말한다(IDENT와 일치).
  const API_NAME_HELP = "영문자 또는 _로 시작하고 영문·숫자·_$#만 쓸 수 있습니다.";
  // 목록에 이미 같은 apiName의 타입이 있으면 그 타입을 돌려준다(없으면 null).
  function takenApiName(types, value) {
    const text = String(value || "");
    return text ? (types || []).find((t) => t.apiName === text) || null : null;
  }
  const byteLength = (s) => new TextEncoder().encode(s).length;

  // ── 원본 DB에서 스키마·테이블·컬럼 고르기(AGENT-345) ─────────────────────
  // 컬럼 이름에서 속성 apiName 후보를 만든다: ORDER_ID → orderId (허용되지 않는 문자는 _로 바꾼다).
  function suggestApiName(column, taken) {
    const parts = String(column).replace(/[^A-Za-z0-9_$#]/g, "_").split("_").filter(Boolean);
    let base = parts.map((p, i) => (i === 0 ? p.toLowerCase() : p.charAt(0).toUpperCase() + p.slice(1).toLowerCase())).join("");
    if (!base) base = "col";
    if (!/^[A-Za-z_]/.test(base)) base = "c" + base;
    let name = base;
    for (let n = 2; taken && taken.has(name); n += 1) name = base + n;
    if (taken) taken.add(name);
    return name;
  }

  // 컬럼 목록에서 제목 속성 후보: 이름·제목·설명 계열의 문자열 컬럼, 없으면 첫 PK.
  function pickTitleIndex(items) {
    const byName = items.findIndex((r) => !r.pk && r.dataType === "string" && /NAME|TITLE|DESC/i.test(r.column));
    if (byName >= 0) return byName;
    const pk = items.findIndex((r) => r.pk);
    return pk >= 0 ? pk : 0;
  }

  // 컬럼 이름에서 사람이 읽는 표시 이름 초안을 만든다: ORDER_ID → Order Id.
  function suggestDisplayName(column) {
    const words = String(column).split(/[\s_$#]+/).filter(Boolean);
    if (!words.length) return String(column);
    return words.map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()).join(" ");
  }

  // 직접 입력한 속성 행을 지우지 않고 고른 컬럼을 합친다. 이미 같은 컬럼이 있는 행은 그대로 두고 새 컬럼만 더한다.
  // 이전에 같은 방법으로 채운 행(auto)은 다른 테이블을 고르면 새로 채운다. 내용이 없는 빈 행은 버린다.
  function mergeSourceRows(rows, picked, key) {
    const filled = (r) => r.apiName.trim() || r.name.trim() || r.datasourceColumn.trim();
    const keep = rows.filter((r) => filled(r) && !(r.auto && r.autoKey !== key));
    const have = new Set(keep.map((r) => r.datasourceColumn.trim().toUpperCase()).filter(Boolean));
    const fresh = picked.filter((c) => !have.has(String(c.column).toUpperCase()));
    const taken = new Set(keep.map((r) => r.apiName).filter(Boolean));
    const add = fresh.map((c) => ({
      apiName: suggestApiName(c.column, taken), name: suggestDisplayName(c.column), dataType: c.dataType,
      datasourceColumn: c.column, pk: c.pk, title: false, auto: true, autoKey: key,
    }));
    if (add.length && !keep.some((r) => r.title)) add[pickTitleIndex(fresh)].title = true;
    // 등록 뒤 속성 표와 같은 읽는 순서: PK(API 이름순) → 제목 → 나머지(API 이름순).
    const rank = (r) => (r.pk ? 0 : r.title ? 1 : 2);
    const ordered = [...keep, ...add].sort((a, b) => rank(a) - rank(b) || (a.apiName < b.apiName ? -1 : a.apiName > b.apiName ? 1 : 0));
    return { rows: ordered.slice(0, 500), added: add.length, skipped: picked.length - fresh.length, kept: keep.length };
  }

  // 컬럼 행의 메모: 툴팁은 대화상자 안에서 가려지므로 알려 줄 내용은 본문에 직접 쓴다.
  function columnMemo(r) {
    const isDate = /^DATE$/i.test(r.sourceType);
    const lines = [];
    if (r.current) lines.push("현재 컬럼입니다");
    else if (r.used) lines.push("이미 등록된 컬럼입니다");
    else if (!r.supported) lines.push("지원하지 않는 자료형(" + r.sourceType + ")이라 고를 수 없습니다");
    else if (isDate) lines.push("시각이 있을 수 있어 날짜·시각(datetime)으로 시작합니다");
    else if (r.note) lines.push(r.note);
    return h("td", { class: "cell-wrap" }, ...lines.map((text) => h("span", { class: "cell-desc", text })));
  }

  // 연결에서 스키마·테이블을 고르고 컬럼을 체크해 속성 후보로 채운다. fixed가 있으면 그 테이블의 컬럼만 고른다.
  // schemaInput·tableInput이 있으면 폼의 스키마·테이블 입력칸이 곧 선택값이다(한 곳에서 입력하거나 고른다).
  function sourcePicker({ getConnection, fixed, existingColumns, currentColumn, multi, onApply, applyLabel, schemaInput, tableInput, columnInput, tableOwner }) {
    const root = h("div", { class: "source-picker", hidden: true });
    const picker = { seq: 0, schemas: null, schema: fixed ? fixed.schema : "", timer: 0 };
    const message = h("div", { class: "source-picker__status field__help", role: "status" });
    const bar = h("div", { class: "source-picker__bar" });
    const list = h("div", { class: "source-picker__tables", role: "listbox", "aria-label": "원본 목록" });
    const columnsBox = h("div", { class: "source-picker__columns" });
    const search = h("input", { class: "input", id: "sp-query", type: "search", placeholder: "이름 검색(입력하면 바로 걸러집니다)", "aria-label": "이름 검색", autocomplete: "off" });
    const refresh = h("button", { class: "btn btn--secondary btn--sm", type: "button" }, icon("refresh"), "새로고침");
    const back = h("button", { class: "btn btn--ghost btn--sm", type: "button", hidden: true }, "스키마 다시 고르기");
    if (!fixed) bar.append(search, refresh, back);
    root.append(bar, message, list, columnsBox);

    const say = (text, kind) => { message.textContent = text || ""; message.className = "source-picker__status field__help" + (kind === "error" ? " form-error" : ""); };
    const sayError = (error) => say(describeError(error).title + ": " + describeError(error).text, "error");
    const currentSchema = () => (fixed ? fixed.schema : (schemaInput.value || "").trim());
    // 고르기 창은 값을 코드로 채우므로, 값이 실제로 바뀐 폼 칸에 입력 이벤트를 알려 "바뀜"으로 센다(창을 열고 닫는 것만으로는 세지 않는다).
    const markEdited = (el) => el.dispatchEvent(new Event("input", { bubbles: true }));
    const sameName = (a, b) => String(a).toUpperCase() === String(b).toUpperCase();
    const optionButton = (name, sub, onclick, owner) => h("button", { class: "source-picker__table", type: "button", role: "option", "aria-selected": "false", dataset: { name }, onclick },
      h("span", { class: "cell-code", text: name }), h("span", { class: "muted", text: sub }), owner ? badge(owner + " 타입이 사용 중", "outline") : null);
    const markSelected = () => {
      const chosen = tableInput ? (tableInput.value || "").trim() : "";
      list.querySelectorAll("[data-name]").forEach((b) => b.setAttribute("aria-selected", chosen && b.dataset.table === "1" && sameName(b.dataset.name, chosen) ? "true" : "false"));
    };

    function drawSchemas() {
      back.hidden = true;
      const q = search.value.trim().toUpperCase();
      const shown = (picker.schemas || []).filter((s) => !q || s.name.toUpperCase().includes(q));
      list.replaceChildren(...shown.map((s) => optionButton(s.name, s.tableCount !== undefined ? "테이블 " + s.tableCount + "개" : "", () => { schemaInput.value = s.name; search.value = ""; loadTables(); })));
    }

    async function loadSchemas() {
      const seq = ++picker.seq;
      const connection = getConnection();
      if (!connection) { say("먼저 데이터 소스 연결을 선택하세요. 연결을 고르면 스키마 목록이 나옵니다.", "error"); list.replaceChildren(); columnsBox.replaceChildren(); return; }
      say("스키마를 불러오는 중…");
      list.replaceChildren(); columnsBox.replaceChildren();
      try {
        const data = await api.sourceTables(connection, null, null, 200);
        if (seq !== picker.seq) return;
        picker.schemas = data.schemas;
        if (currentSchema()) { loadTables(); return; }
        say(data.schemas.length ? "스키마를 고르면 테이블 목록이 나옵니다." + (data.truncated ? " 스키마가 많아 일부만 보입니다. 위 스키마 입력칸에 직접 입력할 수 있습니다." : "") : "접근 가능한 스키마가 없습니다. 위 입력칸에 직접 입력할 수 있습니다.");
        drawSchemas();
      } catch (error) {
        if (seq !== picker.seq) return;
        sayError(error);
      }
    }

    async function loadTables() {
      const seq = ++picker.seq;
      const connection = getConnection();
      const schema = currentSchema();
      columnsBox.replaceChildren();
      if (!schema) { say("스키마를 고르거나 입력하세요."); if (picker.schemas) drawSchemas(); else list.replaceChildren(); return; }
      if (!connection) { say("먼저 데이터 소스 연결을 선택하세요.", "error"); list.replaceChildren(); return; }
      back.hidden = false;
      list.replaceChildren();
      say("테이블을 불러오는 중…");
      try {
        const data = await api.sourceTables(connection, schema, search.value.trim() || null, 100);
        if (seq !== picker.seq) return;
        say(data.tables.length ? data.schema + " · 테이블 " + data.tables.length + "개" + (data.truncated ? " 이상(검색어로 좁히세요). 고르면 컬럼이 나옵니다." : ". 고르면 컬럼이 나옵니다.") : "조건에 맞는 테이블이 없습니다.");
        list.replaceChildren(...data.tables.map((t) => {
          const button = optionButton(t.name, (t.kind === "view" ? "뷰" : "테이블") + (t.rowCountEstimate !== undefined ? " · 약 " + t.rowCountEstimate.toLocaleString("ko-KR") + "행(통계)" : ""),
            () => loadColumns(data.schema, t.name), tableOwner ? tableOwner(data.schema, t.name) : null);
          button.dataset.table = "1";
          return button;
        }));
        markSelected();
      } catch (error) {
        if (seq !== picker.seq) return;
        sayError(error);
      }
    }

    async function loadColumns(schema, table) {
      const seq = ++picker.seq;
      if (schemaInput) { schemaInput.value = schema; markEdited(schemaInput); }
      if (tableInput) { tableInput.value = table; markEdited(tableInput); }
      markSelected();
      say(schema + "." + table + " 컬럼을 불러오는 중…");
      columnsBox.replaceChildren();
      try {
        const result = await api.sourceColumns(getConnection(), schema, table);
        if (seq !== picker.seq) return;
        const available = drawColumns(result);
        say(result.schema + "." + result.table + " · 컬럼 " + result.columns.length + "개" + (result.truncated ? "(일부)" : "") + (result.primaryKey.length ? " · PK " + result.primaryKey.join(", ") : " · PK 없음")
          + (available === 0 ? " · 새로 등록할 컬럼이 없습니다" : ""), available === 0 ? "error" : undefined);
      } catch (error) {
        if (seq !== picker.seq) return;
        sayError(error);
      }
    }

    // 컬럼 표를 그리고 새로 등록할 수 있는 컬럼 수를 돌려준다.
    function drawColumns(result) {
      const registered = new Set((existingColumns ? existingColumns() : []).map((c) => String(c).toUpperCase()));
      const items = result.columns.map((c) => ({
        column: c.name, sourceType: c.sourceType, dataType: c.suggestedDataType || "string", supported: !!c.suggestedDataType,
        pk: !!c.isPrimaryKey, note: c.note || "", used: registered.has(String(c.name).toUpperCase()),
        current: !!currentColumn && String(c.name).toUpperCase() === String(currentColumn).toUpperCase(),
      }));
      items.forEach((r) => { r.checked = multi ? r.supported && !r.used : false; });
      const available = items.filter((r) => r.supported && !r.used).length;
      const apply = h("button", { class: "btn btn--secondary btn--sm", type: "button" }, icon("check"), applyLabel || "선택한 컬럼 채우기");
      const sync = () => { apply.disabled = !items.some((r) => r.checked); };
      const tbody = h("tbody");
      items.forEach((r) => {
        const check = h("input", { class: multi ? "check-input" : "radio-input", type: multi ? "checkbox" : "radio", name: "sp-col", checked: r.checked, disabled: !r.supported || r.used,
          "aria-label": r.column + " 선택" });
        check.addEventListener("change", () => { if (!multi) items.forEach((x) => { x.checked = false; }); r.checked = check.checked; sync(); });
        const type = multi ? h("select", { class: "select", "aria-label": r.column + " 자료형", disabled: !r.supported || r.used }, DATA_TYPES.map((t) => h("option", { value: t, text: DATA_TYPE_LABEL[t], selected: t === r.dataType }))) : null;
        if (type) type.addEventListener("change", () => { r.dataType = type.value; });
        const pk = multi ? h("input", { class: "check-input", type: "checkbox", checked: r.pk, disabled: !r.supported || r.used, "aria-label": r.column + " PK" }) : null;
        if (pk) pk.addEventListener("change", () => { r.pk = pk.checked; });
        tbody.append(h("tr", { class: r.supported && !r.used ? "" : "is-hidden" },
          h("td", { class: "center" }, h("label", { class: "check" }, check)),
          h("td", { class: "cell-code", text: r.column }),
          tdText(r.sourceType),
          multi ? h("td", null, type) : null,
          multi ? h("td", { class: "center" }, h("label", { class: "check" }, pk)) : null,
          columnMemo(r)));
      });
      const table = h("table", { class: "table" }, colgroup(multi ? ["8%", "28%", "18%", "16%", "8%", "22%"] : ["10%", "34%", "22%", "34%"]),
        h("thead", null, h("tr", null, th("선택", "center"), th("컬럼"), th("원본 자료형"), multi ? th("자료형") : null, multi ? th("PK", "center") : null, th("메모"))), tbody);
      apply.addEventListener("click", () => {
        const picked = items.filter((r) => r.checked);
        if (!picked.length) { say("채울 컬럼을 하나 이상 체크하세요.", "error"); return; }
        onApply(picked, result, items);
        const edited = schemaInput || columnInput;
        if (edited) markEdited(edited);
      });
      sync();
      const hasDate = items.some((r) => r.supported && /^DATE$/i.test(r.sourceType));
      columnsBox.replaceChildren(
        h("div", { class: "source-picker__grid" + (multi ? " source-picker__grid--multi prop-editor" : ""), tabindex: "0", "aria-label": "원본 컬럼 목록" }, table),
        ...(hasDate ? [h("p", { class: "field__help", text: "원본 DATE 컬럼은 시각을 가질 수 있어 날짜·시각(datetime)으로 시작합니다. 시각이 모두 00:00:00인 날짜만 쓰면 자료형을 날짜(date)로 바꾸세요." })] : []),
        h("div", { class: "preview-actions" }, apply));
      return available;
    }

    refresh.addEventListener("click", () => (picker.schemas && !currentSchema() ? loadSchemas() : loadTables()));
    back.addEventListener("click", () => { schemaInput.value = ""; search.value = ""; columnsBox.replaceChildren(); if (picker.schemas) { say("스키마를 고르면 테이블 목록이 나옵니다."); drawSchemas(); } else loadSchemas(); });
    // 검색은 입력하는 대로 걸러진다. 스키마 목록은 화면에서, 테이블 목록은 서버에서 거른다.
    search.addEventListener("input", () => {
      clearTimeout(picker.timer);
      picker.timer = setTimeout(() => { if (currentSchema()) loadTables(); else if (picker.schemas) drawSchemas(); }, 250);
    });
    search.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(picker.timer); if (currentSchema()) loadTables(); else if (picker.schemas) drawSchemas(); } });
    // 위 스키마 입력칸을 고치면 그 스키마의 테이블을 보여 준다.
    if (schemaInput) schemaInput.addEventListener("change", () => { if (!root.hidden) { search.value = ""; loadTables(); } });
    return {
      root,
      open() {
        root.hidden = false;
        if (fixed) loadColumns(fixed.schema, fixed.table);
        else loadSchemas();
      },
      close() { root.hidden = true; picker.seq += 1; clearTimeout(picker.timer); },
      isOpen: () => !root.hidden,
    };
  }

  function openTypeDialog(type) {
    const editing = !!type;
    const name = h("input", { class: "input", id: "d-name", maxlength: "200", value: editing ? type.name : "" });
    const description = h("textarea", { class: "textarea", id: "d-desc", maxlength: "20000" });
    description.value = editing ? type.description || "" : "";
    const reason = h("input", { class: "input", id: "d-reason", maxlength: "2000", placeholder: "예: 보고용 컬럼 추가" });

    if (editing) {
      openDialog({
        title: "타입 정보 편집",
        submitLabel: "저장",
        body: h("div", { class: "form-grid form-grid--2" },
          field("API 이름", h("input", { class: "input mono", id: "d-api", value: type.apiName, readonly: true }), "API 이름은 변경할 수 없습니다.", "d-api"),
          field("표시 이름", name, null, "d-name", false, true),
          field("설명", description, null, "d-desc", true),
          field("변경 사유 (선택)", reason, "비워 두면 작업 이름이 기록됩니다. 변경 이력에서 볼 수 있습니다.", "d-reason", true)),
        onSubmit: async (slot) => {
          const value = name.value.trim();
          if (!value || byteLength(value) > 200) return invalid(slot, "표시 이름은 공백이 아닌 UTF-8 200바이트 이내여야 합니다.", name);
          const changes = {};
          if (value !== type.name) changes.name = value;
          if (description.value !== (type.description || "")) changes.description = description.value;
          if (!Object.keys(changes).length) return false;
          await runWrite(() => api.updateType(type.id, type.revision, changes, reason.value.trim() || "타입 정보 수정"), "타입 정보 수정");
          return false;
        },
      });
      // 한글 조합 중 Enter로 제출되지 않게 한다.
      name.addEventListener("keydown", (e) => { if (e.isComposing && e.key === "Enter") e.preventDefault(); });
      return;
    }

    const apiName = h("input", { class: "input mono", id: "d-api", maxlength: "128", placeholder: "예: SalesOrder", spellcheck: "false" });
    const apiDuplicate = h("span", { class: "field__error", role: "alert" });
    // 이미 목록에 있는 이름이면 등록 전에 칸 옆에서 알린다(서버 거절은 저장해야만 알 수 있었다).
    apiName.addEventListener("input", () => {
      apiName.removeAttribute("aria-invalid");
      const taken = takenApiName(state.types, apiName.value);
      apiDuplicate.textContent = taken ? "이미 쓰인 API 이름입니다 (" + taken.name + ")" : "";
    });
    const connection = h("select", { class: "select", id: "d-conn" },
      h("option", { value: "", text: state.connections.length ? "선택" : "연결 없음" }),
      state.connections.map((c) => h("option", { value: c.id, text: c.name + " · " + c.apiName })));
    connection.addEventListener("change", () => { connection.removeAttribute("aria-invalid"); if (picker.isOpen()) picker.open(); });
    const schema = h("input", { class: "input mono", id: "d-schema", maxlength: "128", spellcheck: "false" });
    const table = h("input", { class: "input mono", id: "d-table", maxlength: "128", spellcheck: "false" });

    const rows = [
      { apiName: "", name: "", dataType: "string", datasourceColumn: "", pk: true, title: false },
      { apiName: "", name: "", dataType: "string", datasourceColumn: "", pk: false, title: true },
    ];
    const tbody = h("tbody");
    let drawRows = () => {};
    // 원본에서 고르기: 스키마·테이블·컬럼을 읽어 폼과 속성 후보를 채운다(손으로 입력하는 방식도 그대로 쓸 수 있다).
    const picker = sourcePicker({
      getConnection: () => connection.value,
      multi: true,
      applyLabel: "선택한 컬럼을 속성으로 채우기",
      schemaInput: schema,
      tableInput: table,
      // 이미 다른 타입이 쓰는 테이블이면 그 타입 이름을 보여 준다.
      tableOwner: (schemaName, tableName) => {
        const owner = state.types.find((t) => t.datasourceConnectionId === connection.value && t.datasourceTable
          && String(t.datasourceSchema || "").toUpperCase() === String(schemaName).toUpperCase() && t.datasourceTable.toUpperCase() === String(tableName).toUpperCase());
        return owner ? owner.name : null;
      },
      onApply: (picked, result) => {
        schema.value = result.schema;
        table.value = result.table;
        const merged = mergeSourceRows(rows, picked, result.schema + "." + result.table);
        rows.splice(0, rows.length, ...merged.rows);
        drawRows();
        picker.close();
        toast("ok", merged.added + "개 컬럼을 속성으로 채웠습니다" + (merged.skipped ? " (이미 입력한 " + merged.skipped + "개는 그대로 둠)" : "") + (merged.kept ? ". 직접 입력한 행은 지우지 않았습니다" : "") + ". 제목·PK와 표시 이름을 확인하세요");
        document.querySelector("dialog[open] .prop-editor input")?.focus();
      },
    });
    drawRows = () => {
      tbody.replaceChildren();
      rows.forEach((row, index) => {
        const n = index + 1;
        const input = (key, label, mono) => {
          const el = h("input", { class: "input" + (mono ? " mono" : ""), "aria-label": "속성 " + n + " " + label, value: row[key], spellcheck: "false" });
          el.addEventListener("input", () => { row[key] = el.value; });
          return el;
        };
        const typeSelect = h("select", { class: "select", "aria-label": "속성 " + n + " 자료형" }, DATA_TYPES.map((t) => h("option", { value: t, text: DATA_TYPE_LABEL[t], selected: t === row.dataType })));
        typeSelect.addEventListener("change", () => { row.dataType = typeSelect.value; });
        const radio = (key, label) => {
          const el = h("input", { class: "radio-input", type: "radio", name: "d-" + key, checked: row[key], "aria-label": "속성 " + n + " " + label });
          el.addEventListener("change", () => { rows.forEach((r) => { r[key] = false; }); row[key] = true; });
          return h("label", { class: "check" }, el);
        };
        // PK는 복합 키를 위해 여러 개를 고를 수 있다. 제목은 하나만 고른다.
        const pkCheck = () => {
          const el = h("input", { class: "check-input", type: "checkbox", checked: row.pk, "aria-label": "속성 " + n + " PK" });
          el.addEventListener("change", () => { row.pk = el.checked; });
          return h("label", { class: "check" }, el);
        };
        tbody.append(h("tr", null,
          h("td", null, input("apiName", "API 이름", true)),
          h("td", null, input("name", "표시 이름")),
          h("td", null, typeSelect),
          h("td", null, input("datasourceColumn", "물리 컬럼", true)),
          h("td", { class: "center" }, pkCheck()),
          h("td", { class: "center" }, radio("title", "제목")),
          h("td", { class: "center" }, iconButton({
            icon: "x", danger: true, dirty: true, label: "속성 " + n + " 행 삭제", disabled: rows.length <= 1,
            onClick: () => { rows.splice(index, 1); drawRows(); },
          }))));
      });
    };
    drawRows();

    const editor = h("div", { class: "prop-editor" },
      h("table", { class: "table" },
        colgroup(["22%", "22%", "16%", "22%", "6%", "6%", "6%"]),
        h("thead", null, h("tr", null, th("API 이름"), th("표시 이름"), th("자료형"), th("물리 컬럼"), th("PK", "center"), th("제목", "center"), h("th", { scope: "col" }, h("span", { class: "visually-hidden", text: "작업" })))),
        tbody));

    openDialog({
      title: "타입 등록",
      wide: true,
      submitLabel: "등록",
      body: h("div", null,
        h("div", { class: "form-grid form-grid--2" },
          field("API 이름", apiName, h("span", { class: "field__help" }, API_NAME_HELP + " 등록 후 변경 불가. ", apiDuplicate), "d-api", false, true),
          field("표시 이름", name, null, "d-name", false, true),
          field("데이터 소스 연결", connection, null, "d-conn", true, true),
          field("스키마", schema, null, "d-schema", false, true),
          field("테이블", table, null, "d-table", false, true),
          h("div", { class: "field field--wide" },
            h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "source-pick", noDirty: "" }, onclick: () => {
              if (picker.isOpen()) { picker.close(); return; }
              if (!connection.value) connection.focus();
              picker.open();
            } }, icon("db"), "원본에서 테이블·컬럼 고르기"),
            h("span", { class: "field__help", text: "연결을 고른 뒤 열면 스키마·테이블 목록이 나옵니다. 고르면 위 스키마·테이블 입력칸과 속성이 채워집니다. 직접 입력해도 됩니다." }),
            picker.root),
          field("설명", description, null, "d-desc", true)),
        h("div", { class: "sub-label" }, "속성", h("span", { class: "muted", text: "기본 키(PK) 속성(1개 이상, 복합 키)과 제목 속성(1개)을 지정합니다" }),
          h("span", { class: "spacer" }),
          h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { dirty: "true" }, onclick: () => { if (rows.length < 500) { rows.push({ apiName: "", name: "", dataType: "string", datasourceColumn: "", pk: false, title: false }); drawRows(); tbody.lastChild.querySelector("input").focus(); } } }, icon("plus"), "속성 행 추가")),
        editor),
      onSubmit: async (slot) => {
        if (!IDENT.test(apiName.value)) return invalid(slot, "API 이름은 영문자 또는 _로 시작하고 영문·숫자·_$#만 쓸 수 있습니다.", apiName);
        if (!name.value.trim() || byteLength(name.value.trim()) > 200) return invalid(slot, "표시 이름을 입력하세요(UTF-8 200바이트 이내).", name);
        if (!connection.value) return invalid(slot, "데이터 소스 연결을 선택하세요.", connection);
        if (!IDENT.test(schema.value)) return invalid(slot, "스키마 이름 형식이 올바르지 않습니다.", schema);
        if (!IDENT.test(table.value)) return invalid(slot, "테이블 이름 형식이 올바르지 않습니다.", table);
        for (const [i, r] of rows.entries()) {
          if (!IDENT.test(r.apiName) || !r.name.trim() || !IDENT.test(r.datasourceColumn)) {
            return invalid(slot, "속성 " + (i + 1) + "행의 API 이름·표시 이름·물리 컬럼을 확인하세요.");
          }
        }
        const pkCount = rows.filter((r) => r.pk).length;
        if (pkCount < 1 || rows.filter((r) => r.title).length !== 1) {
          return invalid(slot, "기본 키(PK) 속성은 1개 이상(복합 키), 제목 속성은 하나를 지정하세요.");
        }
        const payload = {
          apiName: apiName.value, name: name.value.trim(), datasourceConnectionId: connection.value,
          datasourceSchema: schema.value, datasourceTable: table.value,
          properties: rows.map((r) => ({
            apiName: r.apiName, name: r.name.trim(), dataType: r.dataType, datasourceColumn: r.datasourceColumn,
            required: r.pk || r.title, isPrimaryKey: r.pk, isTitle: r.title,
          })),
        };
        if (description.value.trim()) payload.description = description.value;
        let result;
        try {
          result = await api.createType(payload);
        } catch (error) {
          if (error instanceof api.ApiError && describeError(error).duplicateApi) {
            apiName.setAttribute("aria-invalid", "true");
            apiDuplicate.textContent = "이미 쓰인 API 이름입니다";
            apiName.focus();
          }
          throw error;
        }
        await loadTypes();
        if (result.state === "pending") {
          toast("ok", payload.name + " · 타입 등록: 검토 대기 변경이 만들어졌습니다" + (result.changeId ? " (" + shortId(result.changeId) + ")" : ""));
          loadPendingCount();
          return false;
        }
        const created = state.types.find((t) => t.apiName === payload.apiName);
        toast("ok", payload.name + " · 타입 등록 — 반영했습니다" + (result.revision ? " (변경 번호 " + result.revision + ")" : ""));
        if (created) selectType(created.id);
        return false;
      },
    });
  }

  function openPropertyDialog(type, prop) {
    const editing = !!prop;
    const apiName = h("input", { class: "input mono", id: "p-api", maxlength: "128", value: editing ? prop.apiName : "", readonly: editing, spellcheck: "false" });
    const name = h("input", { class: "input", id: "p-name", maxlength: "200", value: editing ? prop.name : "" });
    const dataType = h("select", { class: "select", id: "p-type" }, DATA_TYPES.map((t) => h("option", { value: t, text: DATA_TYPE_LABEL[t], selected: editing ? prop.dataType === t : t === "string" })));
    const column = h("input", { class: "input mono", id: "p-col", maxlength: "128", value: editing ? prop.datasourceColumn : "", spellcheck: "false" });
    const required = h("input", { class: "check-input", type: "checkbox", id: "p-req", checked: editing ? !!prop.required : false });
    const description = h("textarea", { class: "textarea", id: "p-desc", maxlength: "20000" });
    description.value = editing ? prop.description || "" : "";
    const reason = h("input", { class: "input", id: "p-reason", maxlength: "2000", placeholder: "예: 보고용 컬럼 추가" });
    const isRange = editing && type[F.rangeProperty] === prop.id;
    // 이 타입의 원본 테이블에서 아직 등록하지 않은 컬럼을 골라 채운다. 편집에서는 물리 컬럼만 바꾼다(자신의 컬럼은 다시 고를 수 있다).
    const ownColumn = editing ? String(prop.datasourceColumn).toUpperCase() : null;
    const picker = !type.datasourceTable ? null : sourcePicker({
      getConnection: () => type.datasourceConnectionId,
      fixed: { schema: type.datasourceSchema, table: type.datasourceTable },
      existingColumns: () => (state.detail ? state.detail.properties : []).map((p) => p.datasourceColumn).filter((c) => String(c).toUpperCase() !== ownColumn),
      currentColumn: ownColumn,
      multi: false,
      applyLabel: "이 컬럼으로 채우기",
      columnInput: column,
      onApply: ([picked]) => {
        column.value = picked.column;
        if (editing) {
          picker.close();
          toast("info", "물리 컬럼을 " + withJosa(picked.column, "으로/로") + " 바꿨습니다. 자료형이 맞는지 확인하세요");
          column.focus();
          return;
        }
        if (!apiName.value.trim() || apiName.dataset.suggested === apiName.value) {
          const taken = new Set((state.detail ? state.detail.properties : []).map((p) => p.apiName));
          apiName.value = suggestApiName(picked.column, taken);
          apiName.dataset.suggested = apiName.value;
        }
        if (!name.value.trim() || name.dataset.suggested === name.value) { name.value = suggestDisplayName(picked.column); name.dataset.suggested = name.value; }
        dataType.value = picked.dataType;
        picker.close();
        apiName.focus();
      },
    });

    openDialog({
      title: editing ? "속성 편집" : "속성 등록",
      submitLabel: editing ? "저장" : "등록",
      body: h("div", { class: "form-grid form-grid--2" },
        field("API 이름", apiName, editing ? "API 이름은 변경할 수 없습니다." : API_NAME_HELP, "p-api", false, !editing),
        field("표시 이름", name, null, "p-name", false, true),
        field("자료형", dataType, isRange ? "조회 범위 속성이라 date·datetime만 유지할 수 있습니다." : null, "p-type", false, true),
        field("물리 컬럼", column, null, "p-col", false, true),
        picker ? h("div", { class: "field field--wide" },
          h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "source-pick", noDirty: "" }, onclick: () => { if (picker.isOpen()) picker.close(); else picker.open(); } }, icon("db"), "원본 컬럼에서 고르기"),
          h("span", { class: "field__help", text: "이 타입의 원본 테이블(" + type.datasourceSchema + "." + type.datasourceTable + ")에서 " + (editing ? "다른 속성이 쓰지 않는 컬럼을 골라 물리 컬럼을 바꿉니다" : "아직 등록하지 않은 컬럼을 고릅니다") + ". 직접 입력해도 됩니다." }),
          picker.root) : null,
        h("div", { class: "field field--wide" },
          h("label", { class: "check", for: "p-req" }, required, "필수 값"),
          editing && (prop.isPrimaryKey || prop.isTitle) ? h("span", { class: "field__help", text: "PK·제목 역할의 교체는 이 화면에서 할 수 없습니다. 관리자에게 요청하세요." }) : null),
        field("설명", description, null, "p-desc", true),
        field("변경 사유 (선택)", reason, "비워 두면 작업 이름이 기록됩니다. 변경 이력에서 볼 수 있습니다.", "p-reason", true)),
      onSubmit: async (slot) => {
        if (!editing && !IDENT.test(apiName.value)) return invalid(slot, "API 이름 형식이 올바르지 않습니다.", apiName);
        if (!name.value.trim() || byteLength(name.value.trim()) > 200) return invalid(slot, "표시 이름을 입력하세요(UTF-8 200바이트 이내).", name);
        if (!IDENT.test(column.value)) return invalid(slot, "물리 컬럼 이름 형식이 올바르지 않습니다.", column);
        if (editing) {
          const changes = {};
          if (name.value.trim() !== prop.name) changes.name = name.value.trim();
          if (dataType.value !== prop.dataType) changes.dataType = dataType.value;
          if (column.value !== prop.datasourceColumn) changes.datasourceColumn = column.value;
          if (required.checked !== !!prop.required) changes.required = required.checked;
          if (description.value.trim() !== (prop.description || "")) changes.description = description.value.trim() || null;
          if (!Object.keys(changes).length) return false;
          await runWrite(() => api.updateProperty(type.id, prop.id, type.revision, changes, reason.value.trim() || "속성 수정"), "속성 " + name.value.trim() + " 수정");
          return false;
        }
        await runWrite(() => api.createProperty(type.id, type.revision, {
          apiName: apiName.value, name: name.value.trim(), dataType: dataType.value,
          datasourceColumn: column.value, required: required.checked,
          description: description.value.trim() || null,
        }, reason.value.trim() || "속성 등록"), "속성 " + name.value.trim() + " 등록");
        return false;
      },
    });
  }

  function confirmDeleteProperty(type, prop) {
    openDialog({
      title: "속성 삭제",
      danger: true,
      submitLabel: "삭제",
      body: h("div", null,
        h("p", null, h("b", { text: prop.name }), " (", h("span", { class: "mono", text: prop.apiName }), ") 속성을 삭제합니다."),
        h("p", { class: "muted", text: "삭제 처리만 하며 이전 변경 번호의 상태로 되돌릴 수 있습니다. 외부 DB 컬럼과 데이터는 변경하지 않습니다." })),
      onSubmit: async () => {
        await runWrite(() => api.deleteProperty(type.id, prop.id, type.revision, "속성 삭제"), "속성 " + prop.name + " 삭제");
        return false;
      },
    });
  }

  function openLinkDialog(type, link) {
    const editing = !!link;
    // 아래 field()·편집 짝 표시가 만들어질 때 이미 쓰이므로 가장 먼저 선언한다(뒤에 두면 편집 대화상자가 열리지 않는다).
    const fixed = "API 이름·대상 타입·연결 속성은 변경할 수 없습니다. 바꾸려면 삭제하고 다시 등록합니다.";
    const locked = "변경할 수 없습니다.";
    const targets = state.types.filter((t) => editing ? t.id === link.targetTypeId : true);
    const vias = state.detail.properties.filter((p) => isVisible(p) || (editing && p.id === link.viaPropertyId));
    const apiName = h("input", { class: "input mono", id: "l-api", maxlength: "128", value: editing ? link.apiName : "", readonly: editing, spellcheck: "false" });
    const name = h("input", { class: "input", id: "l-name", maxlength: "200", value: editing ? link.name : "" });
    const inverseApiName = h("input", { class: "input mono", id: "l-inv-api", maxlength: "128", value: editing ? link.inverseApiName : "", readonly: editing, spellcheck: "false" });
    const inverseName = h("input", { class: "input", id: "l-inv-name", maxlength: "200", value: editing ? link.inverseName : "" });
    const target = h("select", { class: "select", id: "l-target", disabled: editing },
      editing && !targets.length ? h("option", { value: link.targetTypeId, text: link.targetTypeName + " (" + link.targetTypeApiName + ")" }) : null,
      // 등록할 때는 대상을 처음부터 정해 두지 않는다(첫 타입이 말없이 잡혀 그대로 등록되지 않게).
      editing ? null : h("option", { value: "", text: "대상 타입을 선택하세요", selected: true }),
      targets.map((t) => h("option", { value: t.id, text: t.name + " (" + t.apiName + ")", selected: editing && t.id === link.targetTypeId })));
    const via = h("select", { class: "select", id: "l-via", disabled: editing },
      // 등록할 때는 연결 속성도 정해 두지 않는다(대상에 맞는 후보가 없을 때 첫 속성이 그대로 남아 틀린 관계가 등록되지 않게).
      editing ? null : h("option", { value: "", text: "연결 속성을 선택하세요", selected: true }),
      vias.map((p) => h("option", { value: p.id, text: p.name + " (" + p.apiName + ")", selected: editing && p.id === link.viaPropertyId })));
    // 대상이 복합 PK 타입이면 대상 PK 속성마다 연결 속성을 짝지어 고른다(AGENT-346).
    const pairsBox = h("div", { class: "field field--wide join-keys", hidden: true });
    const pairSelects = [];
    const pairErrors = [];
    const pairError = h("div", { class: "join-keys__error", role: "alert", tabindex: "-1" });
    let targetPks = [];
    let targetSeq = 0;
    const isComposite = () => targetPks.length > 1;
    const viaFieldEl = field("연결 속성", via, editing ? locked : "이 타입의 속성 중 대상 타입의 기본 키(PK) 값을 담은 속성입니다. 자료형이 같은 계열이어야 하며 정수와 소수는 서로 쓸 수 있습니다.", "l-via", false, !editing);
    // 사용자가 연결 속성을 직접 고른 뒤에는 대상 타입 응답이 늦게 와도 기본값으로 덮어쓰지 않는다.
    // 기본값 규칙: 사용자가 연결 속성을 건드리지 않았으면 대상을 고르거나 바꿀 때마다 대상 PK와 같은 이름의 속성을
    // 제안한다. 직접 고른 뒤에는 대상을 바꿔도 덮어쓰지 않고, 자료형이 맞지 않으면 그 줄에 안내만 한다.
    let viaTouched = false;
    const viaHint = h("div", { class: "form-error", id: "l-via-hint", role: "status" });
    viaFieldEl.append(viaHint);
    const showViaHint = () => {
      const pk = targetPks.length === 1 ? targetPks[0] : null;
      const chosen = vias.find((p) => p.id === via.value);
      viaHint.textContent = pk && chosen ? pairProblem(chosen, pk) : "";
    };
    via.addEventListener("change", () => { viaTouched = true; showViaHint(); });
    async function syncTarget() {
      if (editing) return;
      viaHint.textContent = "";
      if (!viaTouched) via.value = "";
      const seq = ++targetSeq;
      pairsBox.hidden = true;
      viaFieldEl.hidden = false;
      targetPks = [];
      pairSelects.length = 0;
      if (!target.value) return;
      let targetApi = "";
      try {
        const detail = await api.typeDetail(target.value);
        if (seq !== targetSeq) return;
        targetApi = (detail.objectType && detail.objectType.apiName) || "";
        targetPks = (detail.properties || []).filter((p) => p.isPrimaryKey && !p.isDeleted);
      } catch (error) {
        return;
      }
      if (targetPks.length === 1) {
        // 대상 PK와 같은 이름·맞는 자료형의 속성이 있으면 미리 고른다(첫 속성이 엉뚱하게 잡혀 그대로 등록되지 않게).
        const ownPkIds = new Set(state.detail.properties.filter((p) => p.isPrimaryKey).map((p) => p.id));
        const guess = guessVia(vias, targetPks[0], targetApi, ownPkIds);
        // 사용자가 건드리지 않았다면 추정이 없을 때 이전 대상에 맞춘 값이 남지 않게 비운다.
        if (!viaTouched) via.value = guess ? guess.id : "";
        showViaHint();
      }
      if (targetPks.length < 2) return;
      viaFieldEl.hidden = true;
      pairsBox.hidden = false;
      pairsBox.replaceChildren(
        h("span", { class: "field__label", text: "연결 속성 짝 (복합 PK 대상)" }),
        h("span", { class: "field__help", text: "대상 " + detail_name(target) + "의 PK " + targetPks.length + "개마다 이 타입의 연결 속성(이 타입 속성 → 대상 PK)을 하나씩 고릅니다. 같은 속성을 두 번 쓸 수 없고 자료형 종류(문자·숫자 등)가 같아야 합니다. 정수와 소수는 서로 연결할 수 있습니다. 목록에서 흐리게 보이는 항목은 자료형 종류가 달라서(자료형 다름) 또는 다른 줄에서 이미 써서 고를 수 없습니다. 잘린 항목은 칸에 마우스를 올리면 전체가 보입니다." }),
        ...targetPks.map((pk, index) => {
          const select = h("select", { class: "select", id: "l-pair-" + index, "aria-label": "대상 PK " + pk.name + "에 연결할 속성" },
            h("option", { value: "", text: "선택" }),
            vias.map((p) => h("option", { value: p.id, text: p.name + " (" + p.apiName + ") · " + p.dataType })));
          // 대상 PK와 apiName이 같은 속성이 있으면 미리 고른다(맞는 자료형이고 앞 줄에서 쓰지 않은 것만).
          const guess = sameNameVia(vias, pk, (p) => pairSelects.some((s2) => s2 && s2.value === p.id));
          if (guess) select.value = guess.id;
          pairSelects[index] = select;
          const errorEl = h("div", { class: "form-error join-key-row__error", id: "l-pair-error-" + index, role: "alert" });
          pairErrors[index] = errorEl;
          select.addEventListener("change", () => {
            refreshPairs();
            checkPair(index);
            // 짝을 고치면 이전에 떴던 등록 실패 상자를 거둔다.
            pairError.replaceChildren();
            const dialogError = pairsBox.closest ? pairsBox.closest("dialog") : null;
            const slotEl = dialogError && dialogError.querySelector(".dialog__error");
            if (slotEl) slotEl.replaceChildren();
          });
          return h("div", { class: "join-key-row" },
            select, h("span", { class: "join-key-row__arrow", "aria-hidden": "true", text: "→" }),
            h("span", { class: "join-key-row__target" }, h("span", { class: "mono", text: pk.apiName }), h("span", { class: "muted", text: "대상 PK · " + pk.name + " · " + pk.dataType })), errorEl);
        }), pairError);
      refreshPairs();
    }
    // 자료형 계열이 다른 속성과 다른 줄에서 이미 고른 속성은 고를 수 없게 막고 이유를 옵션에 적는다.
    function refreshPairs() {
      pairSelects.forEach((select, index) => {
        Array.from(select.options).forEach((option) => {
          if (!option.value) return;
          const via2 = vias.find((p) => p.id === option.value);
          const mismatch = !!pairProblem(via2, targetPks[index]);
          const usedElsewhere = pairSelects.some((other, j) => j !== index && other.value === option.value);
          option.disabled = mismatch || usedElsewhere;
          option.textContent = via2.name + " (" + via2.apiName + ") · " + via2.dataType + (mismatch ? " (자료형 다름: " + (KIND_LABEL[typeFamily(via2.dataType)] || via2.dataType) + " ≠ " + (KIND_LABEL[typeFamily(targetPks[index].dataType)] || targetPks[index].dataType) + ")" : usedElsewhere ? " (다른 줄에서 사용 중)" : "");
        });
      });
    }
    // 고른 짝이 맞지 않으면 그 줄 아래에 바로 알린다.
    function checkPair(index) {
      const select = pairSelects[index];
      const problem = select.value ? pairProblem(vias.find((p) => p.id === select.value), targetPks[index]) : "";
      pairErrors[index].textContent = problem;
      if (problem) select.setAttribute("aria-invalid", "true");
      else select.removeAttribute("aria-invalid");
      return problem;
    }
    const detail_name = (select) => (select.selectedOptions[0] ? select.selectedOptions[0].textContent : "");
    target.addEventListener("change", syncTarget);
    if (!editing) syncTarget();
    // 편집은 연결 속성을 바꿀 수 없으므로 복합 관계의 짝은 읽기 전용으로 보여 준다.
    const editPairs = editing && link.joinKeys && link.joinKeys.length
      ? h("div", { class: "field field--wide" }, h("span", { class: "field__label", text: "연결 속성 짝 (복합 PK 대상)" }),
        h("ul", { class: "join-key-list" }, link.joinKeys.map((k) => h("li", null, h("span", { class: "mono", text: k.viaPropertyApiName }), " → ", h("span", { class: "mono", text: k.targetPropertyApiName })))),
        h("span", { class: "field__help", text: locked })) : null;
    const cardinality = h("select", { class: "select", id: "l-card" },
      CARDINALITIES.map(([value, label]) => h("option", { value, text: label, selected: editing ? link.cardinality === value : value === "many_to_one" })));
    const description = h("textarea", { class: "textarea", id: "l-desc", maxlength: "20000" });
    description.value = editing ? link.description || "" : "";
    const reason = h("input", { class: "input", id: "l-reason", maxlength: "2000", placeholder: "예: 보고용 컬럼 추가" });

    openDialog({
      title: editing ? "관계 편집" : "관계 등록",
      submitLabel: editing ? "저장" : "등록",
      body: h("div", { class: "form-grid form-grid--2" },
        field("API 이름", apiName, editing ? fixed : type.apiName + "에서 대상으로 가는 이름. " + API_NAME_HELP, "l-api", false, !editing),
        field("표시 이름", name, null, "l-name", false, true),
        field("역방향 API 이름", inverseApiName, editing ? locked : "대상 타입에서 " + withJosa(type.apiName, "으로/로") + " 돌아오는 이름", "l-inv-api", false, !editing),
        field("역방향 표시 이름", inverseName, null, "l-inv-name", false, true),
        field("대상 타입", target, editing ? locked : null, "l-target", false, !editing),
        editPairs ? null : viaFieldEl,
        editPairs,
        pairsBox,
        field("관계 방식", cardinality, "‘여러 개 → 하나’는 여러 " + withJosa(type.name, "이/가") + " 대상 하나를 가리킵니다.", "l-card", false, true),
        field("설명", description, null, "l-desc", true),
        field("변경 사유 (선택)", reason, "비워 두면 작업 이름이 기록됩니다. 변경 이력에서 볼 수 있습니다.", "l-reason", true)),
      onSubmit: async (slot) => {
        pairErrors.forEach((el) => { el.textContent = ""; });
        pairError.replaceChildren();
        const label = name.value.trim();
        const inverseLabel = inverseName.value.trim();
        if (!editing && !IDENT.test(apiName.value)) return invalid(slot, "API 이름 형식이 올바르지 않습니다.", apiName);
        if (!label || byteLength(label) > 200) return invalid(slot, "표시 이름을 입력하세요(UTF-8 200바이트 이내).", name);
        if (!editing && !IDENT.test(inverseApiName.value)) return invalid(slot, "역방향 API 이름 형식이 올바르지 않습니다.", inverseApiName);
        if (!inverseLabel || byteLength(inverseLabel) > 200) return invalid(slot, "역방향 표시 이름을 입력하세요(UTF-8 200바이트 이내).", inverseName);
        if (editing) {
          const changes = {};
          if (label !== link.name) changes.name = label;
          if (inverseLabel !== link.inverseName) changes.inverseName = inverseLabel;
          if (cardinality.value !== link.cardinality) changes.cardinality = cardinality.value;
          if (description.value.trim() !== (link.description || "")) changes.description = description.value.trim() || null;
          if (!Object.keys(changes).length) return false;
          await runWrite(() => api.updateLink(type.id, link.id, type.revision, changes, reason.value.trim() || "관계 " + link.apiName + " 수정"), "관계 " + label + " 수정");
          return false;
        }
        if (!target.value) return invalid(slot, "대상 타입을 선택하세요.", target);
        const payload = {
          apiName: apiName.value, name: label, inverseApiName: inverseApiName.value, inverseName: inverseLabel,
          targetTypeId: target.value, cardinality: cardinality.value, description: description.value.trim() || null,
        };
        if (isComposite()) {
          // 틀린 짝은 모두 각 줄 아래에 보이고 첫 줄로 포커스가 간다(대화상자 맨 아래까지 스크롤하지 않아도 된다).
          const chosen = pairSelects.map((select) => select.value);
          const problems = chosen.map((v, i) => {
            if (!v) return "PK " + targetPks[i].apiName + "에 연결할 속성을 고르세요.";
            if (chosen.indexOf(v) !== i) return "같은 연결 속성을 두 번 쓸 수 없습니다.";
            return pairProblem(vias.find((x) => x.id === v), targetPks[i]);
          });
          const firstBad = problems.findIndex(Boolean);
          if (firstBad >= 0) {
            problems.forEach((message, i) => {
              pairErrors[i].textContent = message;
              if (message) pairSelects[i].setAttribute("aria-invalid", "true");
            });
            pairSelects[firstBad].focus();
            // 등록 버튼 위 상태 줄에도 이유를 보여 준다(짝 줄이 화면 밖이어도 무반응으로 보이지 않게).
            const count = problems.filter(Boolean).length;
            invalid(slot, "연결 속성 짝 " + count + "곳을 확인하세요. " + problems[firstBad]);
            return true;
          }
          payload.joinKeys = targetPks.map((pk, index) => ({ viaPropertyId: chosen[index], targetPropertyId: pk.id }));
        } else {
          if (!via.value) return invalid(slot, "연결 속성을 선택하세요.", via);
          const pairIssue = targetPks.length === 1 ? pairProblem(vias.find((x) => x.id === via.value), targetPks[0]) : "";
          if (pairIssue) return invalid(slot, pairIssue, via);
          payload.viaPropertyId = via.value;
        }
        try {
          await runWrite(() => api.createLink(type.id, type.revision, payload, reason.value.trim() || "관계 " + apiName.value + " 등록"), "관계 " + label + " 등록");
        } catch (error) {
          if (!isComposite()) throw error;
          // 복합 관계는 서버 오류도 짝 줄 근처에 보여 준다.
          pairError.replaceChildren(errorNotice(error));
          pairError.scrollIntoView({ block: "nearest" });
          return true;
        }
        return false;
      },
    });
  }

  function confirmDeleteLink(type, link) {
    openDialog({
      title: "관계 삭제",
      danger: true,
      submitLabel: "삭제",
      body: h("div", null,
        h("p", null, h("b", { text: link.name }), " (", h("span", { class: "mono", text: link.apiName }), ") 관계를 삭제합니다. 대상 타입 ",
          h("span", { class: "mono", text: link.targetTypeApiName }), "의 역방향 ", h("span", { class: "mono", text: link.inverseApiName }), "도 함께 사라집니다."),
        h("p", { class: "muted", text: "삭제 처리만 하며 이력은 남지만 타입 복원으로 되살아나지 않습니다. 같은 API 이름은 다시 쓸 수 없습니다. 외부 DB 컬럼과 데이터는 변경하지 않습니다." })),
      onSubmit: async () => {
        await runWrite(() => api.deleteLink(type.id, link.id, type.revision, "관계 " + link.apiName + " 삭제"), "관계 " + link.name + " 삭제");
        return false;
      },
    });
  }

  // ── 시작 ─────────────────────────────
  // RDF 승인 정책은 인증 설정과 독립이다.
  // ── 데이터 소스 연결 등록·수정(AGENT-307) ─────────────────────────────
  // config 필드는 서버 _CONFIG_FIELDS와 같다. 접속 정보는 저장 후 다시 받을 수 없으므로 수정은 다시 입력받는다.
  const CONNECTION_FIELDS = {
    oracle: [
      { key: "user", label: "사용자", required: true },
      { key: "password", label: "비밀번호", secret: true, required: true },
      { key: "dsn", label: "접속 주소(DSN)", required: true, help: "서버주소:포트/서비스이름 형식 (host:port/service)" },
      { key: "timeout_s", label: "조회 기한(초)", number: true, help: "비우면 서버 기본값을 씁니다" },
    ],
    mysql: [
      { key: "host", label: "호스트", required: true },
      { key: "port", label: "포트", number: true, help: "기본값 3306" },
      { key: "database", label: "데이터베이스", required: true },
      { key: "username", label: "사용자", required: true },
      { key: "password", label: "비밀번호", secret: true, required: true },
      { key: "use_ssl", label: "SSL 사용", bool: true, initial: true },
      { key: "ssl_ca", label: "CA 인증서 경로" },
      { key: "timeout_s", label: "조회 기한(초)", number: true },
    ],
    sqream: [
      { key: "host", label: "호스트", required: true },
      { key: "port", label: "포트", required: true, number: true },
      { key: "database", label: "데이터베이스", required: true },
      { key: "username", label: "사용자", required: true },
      { key: "password", label: "비밀번호", secret: true, required: true },
      { key: "service", label: "서비스(큐)", required: true, help: "빼면 드라이버 기본 큐로 붙으므로 필수입니다" },
      { key: "clustered", label: "클러스터 접속(로드밸런서 경유)", bool: true, initial: true },
      { key: "use_ssl", label: "SSL 사용", bool: true, initial: false },
      { key: "timeout_s", label: "조회 기한(초)", number: true, help: "비우면 서버 기본값을 씁니다" },
    ],
  };
  const DB_LABEL = { oracle: "Oracle", sqream: "SQream", mysql: "MySQL" };

  function focusKey(key) {
    const target = Array.from(main.querySelectorAll("[data-key]")).find((el) => el.dataset.key === key);
    if (target) target.focus();
  }

  function openConnectionDialog(conn) {
    const editing = !!conn;
    const values = {}; // config 입력값. 이 대화상자 안에서만 쓰고 닫히면 버린다.
    let dbType = editing ? conn.dbType : "oracle";
    let entries = [];
    let changed = false;
    const controls = {};

    const apiName = h("input", { class: "input mono", id: "c-api", maxlength: "128", spellcheck: "false", autocomplete: "off", readonly: editing, value: editing ? conn.apiName : "" });
    const name = h("input", { class: "input", id: "c-name", maxlength: "200", autocomplete: "off", value: editing ? conn.name : "" });
    const typeSelect = h("select", { class: "select", id: "c-type", disabled: editing },
      Object.entries(DB_LABEL).map(([id, label]) => h("option", { value: id, text: label, selected: id === dbType })));
    const reenter = h("input", { class: "check-input", type: "checkbox", id: "c-reenter" });
    const configSlot = h("div", { class: "form-grid form-grid--2" });
    const paste = h("textarea", { class: "textarea mono", id: "c-paste", rows: "4", spellcheck: "false", autocomplete: "off",
      placeholder: '{"connections": {"mes": {"user": "...", "dsn": "host:1521/SVC"}}}' });
    const report = h("div", { class: "form-report" });
    const picker = h("select", { class: "select", id: "c-pick", "aria-label": "붙여넣은 연결 항목 선택" });
    const pickerField = h("div", { class: "field field--wide", hidden: true }, h("label", { class: "field__label", for: "c-pick", text: "연결 항목 선택" }), picker);

    const rememberValues = () => {
      Object.entries(controls).forEach(([key, el]) => {
        values[key] = el.type === "checkbox" ? el.checked : el.value;
      });
    };
    function drawConfig() {
      configSlot.replaceChildren();
      Object.keys(controls).forEach((key) => delete controls[key]);
      CONNECTION_FIELDS[dbType].forEach((spec) => {
        const id = "c-cfg-" + spec.key;
        let control;
        if (spec.bool) {
          control = h("input", { class: "check-input", type: "checkbox", id, checked: spec.key in values ? values[spec.key] === true : spec.initial });
          configSlot.append(h("div", { class: "field" }, h("label", { class: "check" }, control, spec.label)));
        } else {
          control = h("input", { class: "input" + (spec.secret ? "" : " mono"), id, maxlength: "512", spellcheck: "false",
            type: spec.secret ? "password" : spec.number ? "number" : "text",
            autocomplete: spec.secret ? "new-password" : "off" });
          // value 속성이 아니라 property로 넣어 비밀번호가 DOM 직렬화(outerHTML)에 남지 않게 한다.
          if (spec.key in values) control.value = String(values[spec.key]);
          configSlot.append(field(spec.label, control, spec.help, id, false, spec.required));
        }
        controls[spec.key] = control;
      });
    }
    function syncReenter() {
      configSlot.hidden = editing && !reenter.checked;
    }
    // 변환이 채운 표시 이름 초안. 사용자가 고치지 않았다면 다음 변환 때 새 값으로 바꾸거나 비운다(이전 값이 남지 않게).
    let draftName = "";
    function setDraftName(value) {
      if (value) {
        name.value = value;
        draftName = value;
      } else if (draftName && name.value === draftName) {
        name.value = editing ? conn.name : "";
        draftName = "";
      }
    }
    function applyEntry(entry) {
      report.replaceChildren();
      const notes = [];
      if (entry.errors.length) {
        // 이전 항목의 값이 남아 잘못 등록되지 않게 접속 입력을 비운다.
        Object.keys(values).forEach((key) => delete values[key]);
        drawConfig();
        report.append(notice("danger", "이 항목은 채울 수 없습니다", h("ul", { class: "form-report__list" }, entry.errors.map((t) => h("li", { text: t })))));
        return;
      }
      if (editing && entry.dbType !== conn.dbType) {
        report.append(notice("danger", "DB 종류가 다릅니다", "수정 중인 연결은 " + DB_LABEL[conn.dbType] + "입니다. DB 종류는 바꿀 수 없어 " + DB_LABEL[entry.dbType] + " 항목은 적용하지 않았습니다."));
        return;
      }
      if (!editing) {
        dbType = entry.dbType;
        typeSelect.value = dbType;
        if (entry.apiName) apiName.value = entry.apiName;
        setDraftName(entry.name);
      } else {
        if (entry.apiName && entry.apiName !== conn.apiName) notes.push("연결 키 " + entry.apiName + "는 수정 중인 연결의 API 이름(" + conn.apiName + ")과 달라 사용하지 않았습니다.");
        setDraftName(entry.name);
        reenter.checked = true;
        syncReenter();
      }
      Object.keys(values).forEach((key) => delete values[key]);
      Object.assign(values, entry.config);
      drawConfig();
      report.append(notice("info", "붙여넣은 내용을 폼에 채웠습니다",
        h("ul", { class: "form-report__list" }, entry.changes.concat(["비밀번호 등 접속 정보는 입력란으로 옮기고 붙여넣은 원문은 비웠습니다. 값은 저장 전까지 이 대화상자에만 있습니다."]).map((t) => h("li", { text: t })))));
      const warn = entry.notices.concat(notes);
      if (warn.length) report.append(notice("warn", "확인이 필요한 항목", h("ul", { class: "form-report__list" }, warn.map((t) => h("li", { text: t })))));
    }
    function runConvert() {
      report.replaceChildren();
      const result = window.OntologyConnectionImport.convert(paste.value);
      if (result.error) {
        report.append(notice("danger", "붙여넣은 JSON을 읽지 못했습니다", result.error));
        paste.setAttribute("aria-invalid", "true");
        return;
      }
      paste.removeAttribute("aria-invalid");
      entries = result.entries;
      paste.value = ""; // 비밀번호가 평문 입력란에 남지 않게 변환 즉시 비운다.
      picker.replaceChildren(...entries.map((e, i) => h("option", { value: String(i), text: e.key === null ? "(키 없음)" : e.key })));
      pickerField.hidden = entries.length < 2;
      applyEntry(entries[0]);
      if (result.notices && result.notices.length) report.append(notice("warn", "확인이 필요한 항목", h("ul", { class: "form-report__list" }, result.notices.map((t) => h("li", { text: t })))));
      if (entries.length > 1) report.prepend(notice("info", entries.length + "개 연결이 들어 있습니다", "한 번에 하나씩 등록합니다. 아래에서 항목을 고르면 폼이 바뀝니다. " + (entries[0].errors.length ? "첫 항목은 채울 수 없어 비워 두었습니다." : "지금은 첫 항목을 채웠습니다.")));
    }
    picker.addEventListener("change", () => applyEntry(entries[Number(picker.value)]));
    typeSelect.addEventListener("change", () => {
      rememberValues();
      dbType = typeSelect.value;
      Object.keys(values).forEach((key) => { if (!CONNECTION_FIELDS[dbType].some((s) => s.key === key)) delete values[key]; });
      drawConfig();
    });
    reenter.addEventListener("change", syncReenter);
    [apiName, name].forEach((el) => el.addEventListener("keydown", (e) => { if (e.isComposing && e.key === "Enter") e.preventDefault(); }));
    drawConfig();
    syncReenter();

    const pasteBlock = h("div", { class: "field field--wide" },
      h("label", { class: "field__label", for: "c-paste", text: "연결 설정 JSON" }),
      paste,
      h("span", { class: "field__help", text: "기존 연결 설정 파일의 항목을 붙여넣으면 이름이 다른 필드를 맞춰 폼에 채웁니다. 지원하지 않는 필드는 알려 드립니다." }),
      moreInfo("python-executor의 database-connections.json 연결 항목을 읽습니다. 필드 이름 변환: name→database, user→username."),
      h("div", null, h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { dirty: "true" }, onclick: runConvert }, "변환해서 채우기")));

    const pasteDetails = h("details", { class: "field--wide paste-details" },
      h("summary", { text: "기존 연결 설정(JSON)에서 채우기 (선택)" }), pasteBlock);
    const body = h("div", { class: "form-grid form-grid--2" },
      pasteDetails, report, pickerField,
      field("API 이름", apiName, editing ? "API 이름과 DB 종류는 바꿀 수 없습니다." : "타입이 참조하는 고정 이름입니다. 영문자·_로 시작, 영문·숫자·_$#.", "c-api", false, true),
      field("표시 이름", name, null, "c-name", false, true),
      field("DB 종류", typeSelect, null, "c-type", false, true),
      editing ? h("div", { class: "field field--wide" }, h("label", { class: "check" }, reenter, "접속 정보를 다시 입력해 바꾸기"),
        h("span", { class: "field__help", text: "저장된 접속 정보는 다시 보여 줄 수 없습니다. 체크하지 않으면 표시 이름만 바꾸고 접속 정보는 그대로 둡니다." })) : null,
      configSlot);

    const dialog = openDialog({
      title: editing ? "연결 편집" : "연결 등록", wide: true, body,
      submitLabel: editing ? "저장" : "등록",
      onSubmit: async (slot) => {
        const bad = (message, control) => invalid(slot, message, control);
        const nameText = name.value.trim();
        if (!editing && !IDENT.test(apiName.value)) return bad("API 이름은 영문자 또는 _로 시작하고 영문·숫자·_$#만 쓸 수 있습니다.", apiName);
        if (!nameText || byteLength(nameText) > 200) return bad("표시 이름은 공백이 아닌 UTF-8 200바이트 이내여야 합니다.", name);
        const payload = { apiName: editing ? conn.apiName : apiName.value, name: nameText, dbType };
        if (!editing || reenter.checked) {
          const config = {};
          for (const spec of CONNECTION_FIELDS[dbType]) {
            const control = controls[spec.key];
            if (spec.bool) { config[spec.key] = control.checked; continue; }
            const raw = spec.secret ? control.value : control.value.trim();
            if (!raw) {
              if (spec.required) return bad(withJosa(spec.label, "을/를") + " 입력하세요.", control);
              continue;
            }
            if (spec.number) {
              const n = Number(raw);
              if (!Number.isInteger(n)) return bad(withJosa(spec.label, "은/는") + " 정수여야 합니다.", control);
              if (spec.key === "port" && (n < 1 || n > 65535)) return bad("포트는 1~65535 범위여야 합니다.", control);
              if (spec.key === "timeout_s" && n < 1) return bad("조회 기한은 1초 이상이어야 합니다.", control);
              config[spec.key] = n;
            } else {
              config[spec.key] = raw;
            }
          }
          payload.config = config;
        }
        try {
          await api.connectionSave(editing ? conn.id : null, payload);
        } catch (error) {
          return showConnectionError(slot, error, { apiName, controls });
        }
        changed = true;
        toast("ok", editing ? "연결을 저장했습니다" : "연결을 등록했습니다");
        return false;
      },
    });
    // JSON 붙여넣기는 접혀 있으므로 첫 입력란에 포커스를 둔다.
    (editing ? name : apiName).focus();
    dialog.addEventListener("close", async () => {
      Object.keys(values).forEach((key) => delete values[key]);
      entries = [];
      if (changed) await loadTypes();
      focusKey(editing ? "conn-edit:" + conn.apiName : "conn-create");
    });
  }

  // 서버 오류를 원인별로 안내한다. 필드 단위 입력 오류는 해당 입력란에 표시한다.
  function showConnectionError(slot, error, { apiName, controls }) {
    if (error instanceof api.ApiError) {
      if (error.status === 403) {
        slot.append(notice("danger", "연결을 저장할 권한이 없습니다",
          "인증이 켜진 서버에서 연결 등록·수정·삭제는 승인 권한이 있는 사용자 토큰이 필요합니다. 상단에 승인 권한 토큰을 입력한 뒤 다시 시도하세요."));
        return true;
      }
      if (error.code === "CONNECTION_NAME_DUPLICATE") {
        apiName.setAttribute("aria-invalid", "true");
        slot.append(errorNotice(error));
        apiName.focus();
        return true;
      }
      const issues = ((error.body && error.body.data && error.body.data.fieldIssues) || []);
      if (error.status === 422 && issues.length) {
        let focused = false;
        issues.forEach((issue) => {
          const field = String(issue.path || "").replace(/^body\.config\./, "");
          const control = controls[field];
          if (control) {
            control.setAttribute("aria-invalid", "true");
            if (!focused) { control.focus(); focused = true; }
          }
        });
        slot.append(notice("danger", "입력 값을 확인하세요", issues.map((i) => String(i.message || "")).filter(Boolean).join(" · ") || error.message));
        return true;
      }
    }
    slot.append(errorNotice(error));
    return true;
  }

  function confirmDeleteConnection(conn) {
    let changed = false;
    const dialog = openDialog({
      title: "연결 삭제", danger: true, submitLabel: "삭제",
      body: h("div", null,
        h("p", null, h("b", { text: conn.name }), " (", h("span", { class: "mono", text: conn.apiName }), ") 연결을 삭제합니다."),
        h("p", { class: "muted", text: "암호화되어 저장된 접속 정보가 함께 지워지며 복구할 수 없습니다. 다시 쓰려면 접속 정보를 다시 입력해 등록해야 합니다." }),
        h("p", { class: "muted", text: "객체 타입(삭제된 타입의 복원용 참조 포함)이 이 연결을 쓰면 삭제되지 않습니다. 외부 DB와 타입·속성 메타데이터는 변경하지 않습니다." })),
      onSubmit: async (slot) => {
        try {
          await api.connectionDelete(conn.id);
        } catch (error) {
          if (error instanceof api.ApiError && error.status === 403) return showConnectionError(slot, error, { controls: {} });
          slot.append(errorNotice(error));
          return true;
        }
        changed = true;
        toast("ok", "연결을 삭제했습니다");
        return false;
      },
    });
    dialog.addEventListener("close", async () => {
      if (changed) await loadTypes();
      // 삭제되면 행이 사라지므로 등록 버튼으로, 취소·실패면 같은 행의 삭제 버튼으로 돌아간다.
      focusKey(changed ? "conn-create" : "conn-delete:" + conn.apiName);
    });
  }

  function selectPage(page) {
    state.page = page;
    state.selectedId = null;
    state.seq.detail++;
    if (page === "cq") Object.assign(state.cq, { status: "", q: "", offset: 0, id: null });
    if (page === "changes") state.changesFilter = { status: null, operation: "", target: "" };
    if (page === "vocabulary") state.vocab = { query: "", kind: "", origin: "", offset: 0, open: null };
    if (page === "definitions") Object.assign(state.defs, { status: "drafting", offset: 0, id: null, openSeq: null, notice: null });
    writeUrl(false);
    renderTypeList();
    if (page === "cq") loadCq();
    else if (page === "vocabulary") loadVocabulary();
    else if (page === "definitions") loadDefinitions();
    else loadCollection(0);
  }

  // 왼쪽 메뉴의 "변경" 옆에 검토 대기 건수를 보여 준다(20건 넘으면 "20+").
  function renderNavBadge() {
    const link = document.getElementById("changes-link");
    const chip = document.getElementById("changes-count");
    const info = state.pendingInfo;
    const count = info && info.count ? String(info.count) + (info.more ? "+" : "") : "";
    chip.hidden = !count;
    chip.textContent = count;
    link.setAttribute("aria-label", count ? "변경, 검토 대기 " + count + "건" : "변경");
  }

  async function loadPendingCount() {
    try {
      const pending = await api.changesList(0, "pending");
      state.pendingInfo = { count: pending.items.length, more: !!pending.hasMore };
    } catch (error) {
      // 건수를 못 읽어도 화면은 그대로 둔다(이전 값을 유지).
    }
    renderNavBadge();
  }

  // 변경 검토의 페이지 이동은 주소 기록을 남겨 뒤로/앞으로로 돌아온다.
  function pageCollection(offset) {
    state.collectionOffset = offset;
    if (state.page === "changes") writeUrl(false);
    loadCollection(offset);
  }

  async function loadCollection(offset) {
    const seq = ++state.collectionSeq;
    const page = state.page;
    state.collectionOffset = offset;
    state.collection = null;
    state.collectionError = null;
    state.collectionLoading = true;
    renderMain();
    try {
      const result = page === "rdf"
        ? await api.rdfSources(offset, state.sourceQuery || "")
        : await loadChanges(offset);
      if (seq !== state.collectionSeq || page !== state.page) return;
      state.collection = result;
      if (page === "changes") {
        renderNavBadge();
        writeUrl(true); // 처음 열 때 정해진 상태 탭(대기 건부터)도 주소에 남긴다.
        // 주소에 열린 변경이 있으면(새로고침·뒤로/앞으로) 다시 연다.
        if (state.openChangeId && !document.querySelector("dialog[open]")) openRemoteDetail(false, state.openChangeId);
      }
    } catch (error) {
      if (seq !== state.collectionSeq || page !== state.page) return;
      state.collectionError = error;
    }
    state.collectionLoading = false;
    renderMain();
  }


  // 변경 검토 목록. 상태 필터는 서버에서 거르고, 처음 열 때는 검토 대기가 있으면 대기부터 보여 준다.
  async function loadChanges(offset) {
    const filter = state.changesFilter;
    let pending = null;
    try {
      pending = await api.changesList(0, "pending");
    } catch (error) {
      pending = null; // 대기 건수를 못 읽어도 목록 자체는 보여 준다.
    }
    const status = filter.status === null ? (pending && pending.items.length ? "pending" : "applied") : filter.status;
    filter.status = status;
    state.pendingInfo = pending ? { count: pending.items.length, more: !!pending.hasMore } : null;
    if (status === "pending" && offset === 0 && pending && !filter.operation) return pending;
    return api.changesList(offset, status, filter.operation);
  }

  // 작업 종류·대상은 불러온 페이지 안에서 거른다.
  function filterChanges(items, filter) {
    return items.filter((row) => !filter.target || changeTarget(row).name === filter.target);
  }
  // 변경 목록 서버 필터(operation)에 쓰는 작업 종류. 서버 메타데이터 쓰기 도구·RDF·CQ 작업 이름이다.
  const CHANGE_OPERATIONS = ["create_ontology_type", "update_ontology_type", "delete_ontology_type", "restore_ontology_type", "create_ontology_property", "update_ontology_property", "delete_ontology_property",
    "create_ontology_link", "update_ontology_link", "delete_ontology_link", "set_ontology_visibility", "set_ontology_query_constraint", "rdf_propose", "rdf_definition_apply", "rdf_metadata_sync", "cq_create", "cq_update", "cq_assessment_publish"];

  function changeBadge(status) {
    const map = { pending: ["검토 대기", "accent", "clock"], applied: ["반영됨", "outline", "check"], rejected: ["반려됨", "outline", "x"] };
    const [text, kind, iconName] = map[status] || [status || "–", "outline", null];
    return badge(text, kind, iconName);
  }

  // 변경 한 건이 무엇을 대상으로 하는지 사람이 읽는 이름으로 돌려준다.
  function changeTarget(row) {
    const before = row.before || {};
    const args = row.arguments || {};
    const preview = row.preview || {};
    if (before.objectType) return { name: before.objectType.name, sub: before.objectType.apiName };
    if (row.operation === "create_ontology_type" && args.apiName) return { name: args.name || args.apiName, sub: args.apiName };
    if (row.operation === "rdf_propose") return { name: preview.title || args.sourceId || "트리플", sub: args.sourceId || "" };
    if (row.operation === "rdf_metadata_sync") return { name: "메타데이터 변경 " + (args.metadataChangeId ? shortId(args.metadataChangeId) : "(가져오기·채우기)"), sub: "그래프 버전 " + orDash((row.result || {}).graphVersion) };
    if (row.operation === "rdf_definition_apply") return { name: preview.title || "정의서", sub: "정의서 " + shortId(args.definitionId || row.targetId) };
    const question = before.question || args.question;
    if (question) return { name: question, sub: "CQ " + shortId(row.targetId) };
    const type = state.types.find((t) => t.id === row.targetId);
    if (type) return { name: type.name, sub: type.apiName };
    return { name: row.targetId ? shortId(row.targetId) : "–", sub: "" };
  }

  // 정의 제안 검토: 새로 선언하는 어휘와 이름이 비슷한 기존 어휘를 함께 보여 준다(중복 개념 방지).
  function similarVocabulary(additions) {
    const box = h("section", { class: "section" }, h("h3", { class: "section__title", text: "비슷한 이름의 기존 어휘" }),
      h("p", { class: "section__hint", text: "같은 뜻이면 새로 만들지 말고 기존 어휘를 재사용하거나 owl:equivalentProperty·skos 매치로 이으세요. 테이블 매핑·조인은 타입·속성·관계(메타데이터)로 등록합니다." }));
    const declared = [...new Set(additions.filter((t) => t.predicate === RDF_TYPE).map((t) => typeof t.subject === "string" ? t.subject : t.subject.value))];
    const names = [...new Set(declared.map((iri) => iri.replace(/^.*[#/:]/, "")).filter((name) => name.length >= 2))].slice(0, 5);
    if (!names.length) { box.append(h("p", { class: "muted", text: "새로 선언하는 어휘가 없습니다." })); return box; }
    const list = h("ul", null, h("li", { class: "muted", text: "찾는 중…" }));
    box.append(list);
    Promise.all(names.map((name) => api.rdfVocabulary({ query: name, limit: 10 }).then((data) => data.terms).catch(() => null))).then((results) => {
      const found = new Map();
      results.forEach((terms) => (terms || []).forEach((term) => { if (!declared.includes(term.iri)) found.set(term.iri, term); }));
      list.replaceChildren(...(found.size
        ? [...found.values()].map((term) => h("li", null, h("span", { text: (term.label || term.iri) + " · " + (VOCAB_ORIGIN_LABEL[term.origin] || term.origin) + " · " }), uriNode(term.iri)))
        : [h("li", { class: "muted", text: results.some((r) => r === null) ? "기존 어휘를 조회하지 못했습니다." : "비슷한 이름의 기존 어휘가 없습니다." })]));
    });
    return box;
  }

  // ── 어휘 목록 ───────────────────────────────────────────
  // 서버 기본 어휘·메타데이터 출처(타입·관계·데이터소스·테이블·컬럼·속성)·사용자 정의 어휘를 한 목록으로 본다.
  // 새 어휘를 선언하기 전에 같은 뜻의 어휘가 있는지 찾는 용도다. 읽기 화면이며 편집은 트리플 제안으로만 한다.
  async function loadVocabulary() {
    const seq = ++state.collectionSeq;
    const filter = state.vocab;
    state.vocabData = null;
    state.vocabError = null;
    state.vocabLoading = true;
    renderMain();
    try {
      // 원본 없음은 어휘 응답에서 빠져 별도 조회다(GET /rdf/dangling). 못 읽어도 목록은 보인다.
      // 절대 IRI·접두사 IRI처럼 보이는 입력은 iri 조건(정확 일치, 접두사는 서버가 펼침)으로 보낸다.
      const asIri = VOCAB_IRI_INPUT.test(filter.query);
      const [data, dangling] = await Promise.all([
        api.rdfVocabulary({ query: asIri ? "" : filter.query, iri: asIri ? filter.query : "", kind: filter.kind, origin: filter.origin, limit: VOCAB_PAGE, offset: filter.offset }),
        api.rdfDangling().catch(() => null)]);
      if (seq !== state.collectionSeq || state.page !== "vocabulary") return;
      state.vocabData = { ...data, ...(dangling ? { danglingReferences: dangling.danglingReferences, legacyMappingSources: dangling.legacyMappingSources } : {}) };
    } catch (error) {
      if (seq !== state.collectionSeq || state.page !== "vocabulary") return;
      state.vocabError = error;
    }
    state.vocabLoading = false;
    renderMain();
  }

  function setVocabFilter(changes, push) {
    Object.assign(state.vocab, changes);
    writeUrl(!push);
    loadVocabulary();
  }

  function renderVocabulary() {
    main.classList.add("main--fit");
    const filter = state.vocab;
    const data = state.vocabData;
    const loading = state.vocabLoading;
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, h("h1", { class: "page-title", text: "어휘" }),
        h("p", { class: "page-desc", text: "지금 쓰이는 클래스·관계·속성·테이블·컬럼과 사용자가 선언한 어휘를 봅니다. 새 어휘를 만들기 전에 같은 뜻의 어휘가 있는지 먼저 찾아 재사용하세요. 테이블 매핑·조인은 타입·속성·관계(메타데이터)로 등록합니다." })),
      h("div", { class: "toolbar" }, iconButton({ icon: "refresh", label: "어휘 새로고침", disabled: loading, onClick: () => loadVocabulary(), size: "md" }))));
    if (state.vocabError) main.append(errorNotice(state.vocabError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => loadVocabulary() }, "다시 조회")]));
    const search = h("input", { class: "input", id: "vocab-query", value: filter.query, placeholder: "이름 또는 IRI 전체", maxlength: "4000" });
    const kind = h("select", { class: "select", id: "vocab-kind" }, ...VOCAB_KINDS.map(([id, label]) => h("option", { value: id, text: label, selected: filter.kind === id })));
    const origin = h("select", { class: "select", id: "vocab-origin" }, ...VOCAB_ORIGINS.map(([id, label]) => h("option", { value: id, text: label, selected: filter.origin === id })));
    // 종류·출처를 바꾸면 입력 중인 검색어도 함께 적용한다(다시 그려도 검색어가 사라지지 않게).
    kind.addEventListener("change", () => setVocabFilter({ kind: kind.value, query: search.value.trim(), offset: 0, open: null }, true));
    origin.addEventListener("change", () => setVocabFilter({ origin: origin.value, query: search.value.trim(), offset: 0, open: null }, true));
    main.append(h("form", { class: "toolbar toolbar--form", onsubmit: (event) => { event.preventDefault(); setVocabFilter({ query: search.value.trim(), offset: 0, open: null }, true); } },
      field("검색", search, "이름(동의어 포함) 또는 IRI 전체가 같은 어휘만 찾습니다. 일부만 넣으면 찾지 않습니다.", "vocab-query"), field("종류", kind, null, "vocab-kind"), field("출처", origin, null, "vocab-origin"),
      h("button", { class: "btn btn--secondary", type: "submit", text: "검색" })));
    if (data && data.danglingReferences && data.danglingReferences.length) {
      // 원본 없음: metadata 출처의 식별자(타입·속성·링크·데이터소스 ID)가 지금 메타데이터에 없다. 행은 남아 있다.
      const refs = data.danglingReferences;
      main.append(notice("warn", "원본 없음 " + refs.length + "건",
        "자동 행을 만든 메타데이터 항목(타입·속성·링크·데이터소스)이 지금 메타데이터에 없습니다. 행은 남아 있으니 행 이력을 확인하고 정의서로 다른 항목에 다시 연결하거나 지우세요.",
        orphanList(refs)));
    }
    if (data && data.legacyMappingSources && data.legacyMappingSources.length) {
      main.append(h("p", { class: "notice", role: "status", text: "테이블 매핑 어휘(R2RML 등)를 쓴 과거 출처: " + data.legacyMappingSources.map((s) => s.sourceId + "(" + s.tripleCount + "건)").join(", ") + ". 테이블 매핑의 원본은 메타데이터이므로 출처 단위로 정리하세요." }));
    }
    const body = h("tbody");
    if (loading) fillSkeleton(body, 4, 10);
    const items = data ? data.terms : [];
    if (!loading && !items.length) body.append(emptyRow(4, state.vocabError ? "목록을 불러오지 못했습니다" : filter.query || filter.kind || filter.origin ? "조건에 맞는 어휘가 없습니다. 조건을 바꿔 보세요." : "어휘가 없습니다"));
    if (!loading) items.forEach((term) => {
      const open = filter.open === term.iri;
      const toggle = () => setVocabFilter({ open: open ? null : term.iri }, true);
      body.append(h("tr", { class: "row-click" + (open ? " is-selected" : ""), onclick: toggle },
        h("td", null, h("button", { class: "link-btn", type: "button", title: term.label || term.iri, "aria-expanded": open ? "true" : "false", dataset: { key: "vocab-" + term.iri }, onclick: (event) => { event.stopPropagation(); toggle(); } }, term.label || term.iri),
          (term.altLabels || []).length ? h("div", { class: "muted", title: "다른 이름: " + term.altLabels.join(", "), text: "다른 이름: " + term.altLabels.join(", ") }) : null,
          term.description ? h("div", { class: "muted", title: term.description, text: term.description }) : null),
        tdText(VOCAB_KIND_LABEL[term.kind] || term.kind),
        tdText(VOCAB_ORIGIN_LABEL[term.origin] || term.origin),
        h("td", { title: term.iri }, uriNode(term.iri))));
      if (open) body.append(h("tr", null, h("td", { colspan: "4" }, vocabDetail(term))));
    });
    main.append(h("div", { class: "table-box table-box--fill" }, h("table", { class: "table table--vocab table--wide" },
      colgroup(["30%", "14%", "16%", "40%"]),
      h("thead", null, h("tr", null, ...["이름", "종류", "출처", "IRI"].map((text) => h("th", { scope: "col", text })))), body)));
    const total = data ? data.termTotal : 0;
    main.append(h("div", { class: "table-foot" },
      h("span", { text: loading ? "불러오는 중…" : total ? (filter.offset + 1) + "–" + (filter.offset + items.length) + " / " + total + "개" : "표시할 어휘 없음" }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "vocab-prev" }, "aria-disabled": loading || filter.offset === 0 ? "true" : "false", onclick: () => { if (!loading && filter.offset > 0) setVocabFilter({ offset: Math.max(0, filter.offset - VOCAB_PAGE), open: null }, true); } }, "이전"),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "vocab-next" }, "aria-disabled": loading || filter.offset + items.length >= total ? "true" : "false", onclick: () => { if (!loading && filter.offset + items.length < total) setVocabFilter({ offset: filter.offset + VOCAB_PAGE, open: null }, true); } }, "다음")));
  }

  // 펼친 어휘: 어휘 상세(GET /vocabulary/term)의 설명(출처별)·스키마 연결·테이블·조인 키 요약.
  // 위치별 사용 수는 누를 때만 센다(GET /vocabulary/term/usage). 늦게 온 응답은 열린 어휘가 같을 때만 그린다.
  function vocabDetail(term) {
    const box = h("div", { class: "vocab-detail" }, h("p", { class: "muted", text: "상세를 불러오는 중…" }));
    const usage = h("span", { class: "muted" });
    const still = () => state.page === "vocabulary" && state.vocab.open === term.iri;
    const countButton = h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "vocab-usage" }, onclick: async () => {
      countButton.setAttribute("aria-disabled", "true");
      usage.textContent = "세는 중…";
      try {
        const found = await api.rdfVocabularyUsage(term.iri);
        usage.textContent = "주어로 " + found.asSubject + "건 · 술어로 " + found.asPredicate + "건 · 목적어로 " + found.asObject + "건";
      } catch (error) {
        usage.textContent = describeError(error).title;
      }
      countButton.setAttribute("aria-disabled", "false");
    } }, "사용 수 세기");
    const sourcesText = (row) => (row.sources || []).map((x) => x.title || x.sourceId).join(", ") || (row.kind === "server" ? "서버 기본 어휘" : "출처 없음");
    const rowsOf = (label, rows, more) => rows.length ? tripleTable(label + (more ? " (일부)" : ""), rows.map((r) => ({ ...r, subject: { type: "iri", value: r.subject }, predicate: { type: "iri", value: r.predicate }, origin: "extracted" })), false, { history: true }) : null;
    api.rdfVocabularyTerm(term.iri).then((d) => {
      if (!still()) return;
      box.replaceChildren(h("div", null,
        h("p", null, h("strong", { text: d.label || term.label || term.iri }), d.declared ? null : h("span", { class: "muted", text: " · 어휘 선언(rdf:type)이 없는 주소" })),
        ...(d.descriptions || []).map((x) => h("p", null, x.value, h("span", { class: "muted", text: " — " + sourcesText(x) }))),
        (d.descriptions || []).length ? null : h("p", { class: "muted", text: "설명이 없습니다." }),
        (d.altLabels || []).length ? h("p", { class: "muted", text: "다른 이름: " + d.altLabels.map((x) => x.value).join(", ") }) : null,
        d.typeClass && d.typeClass.table ? h("p", { text: "타입 " + d.typeClass.apiName + " · 테이블: " + d.typeClass.table.datasource + " / " + d.typeClass.table.schema + "." + d.typeClass.table.table }) : null,
        d.relation ? h("p", { text: (d.relation.direction === "inverse" ? "역방향 관계 · " : "관계 · ") + d.relation.sourceType + " → " + d.relation.targetType
          + ((d.relation.joinKeys || []).length ? " · 조인 키 " + d.relation.joinKeys.map((k) => k.sourceColumn + " = " + k.targetColumn).join(", ") : "") }) : null,
        h("p", null, countButton, " ", usage),
        rowsOf("이 어휘가 주어인 정의·사실", d.outgoing || [], d.truncated && d.truncated.outgoing),
        rowsOf("이 어휘를 가리키는 정의(상위·하위·동치·유사)", d.incoming || [], d.truncated && d.truncated.incoming),
        rowsOf("인스턴스 예", d.instances || [], false),
        rowsOf("술어로 쓰인 예", d.predicateUses || [], false)));
    }).catch((error) => { if (still()) box.replaceChildren(errorNotice(error)); });
    return box;
  }

  function renderCollection() {
    main.classList.add("main--fit");
    const rdf = state.page === "rdf";
    const title = rdf ? "출처·트리플" : "변경";
    const loading = state.collectionLoading;
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, h("h1", { class: "page-title", text: title }),
        h("p", { class: "page-desc", text: rdf ? "출처별 직접 사실과 출처 없는 추론 결과를 확인합니다." : "정의서 작성부터 검토 대기 변경의 승인·반려, 처리된 변경까지 한 곳에서 봅니다. 정의서 반영 변경은 정의서 상세에서 항목을 보고 결정합니다." })),
      h("div", { class: "toolbar" },
        iconButton({ icon: "refresh", label: title + " 새로고침", disabled: loading, onClick: () => loadCollection(state.collectionOffset), size: "md" }),
        rdf ? h("span", { class: "toolbar__sep", "aria-hidden": "true" }) : null,
        rdf ? h("button", { class: "btn btn--secondary", type: "button", onclick: openSourceRegister }, icon("db"), "출처 등록") : null,
        rdf ? h("button", { class: "btn btn--primary", type: "button", onclick: () => openRdfProposal() }, icon("plus"), "트리플 제안") : null)));
    if (state.collectionError) main.append(errorNotice(state.collectionError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => loadCollection(state.collectionOffset) }, "다시 조회")]));
    const loaded = state.collection ? state.collection.items : [];
    if (!rdf) main.append(changeFilterBar(loaded));
    if (rdf) {
      const search = h("input", { class: "input", id: "source-query", value: state.sourceQuery || "", placeholder: "기존 출처 제목 검색" });
      main.append(h("form", { class: "toolbar toolbar--form", onsubmit: (event) => { event.preventDefault(); state.sourceQuery = search.value; loadCollection(0); } }, field("출처 제목 검색", search, null, "source-query"), h("button", { class: "btn btn--secondary", type: "submit", text: "검색" })));
      // 트리플은 그래프 전체를 받지 않고 서버 페이징 목록으로 본다(AGENT-400). 출처별 행 수는 출처 행을 열어 본다.
      main.append(h("p", { class: "section__hint collection-summary" },
        state.collection && state.collection.total !== undefined ? "출처 " + state.collection.total + "개 " : "",
        h("button", { class: "btn btn--ghost btn--sm", type: "button", dataset: { key: "triple-list-open" }, onclick: () => openTripleList() }, icon("eye"), "트리플 목록")));
    }
    const body = h("tbody");
    if (loading) fillSkeleton(body, rdf ? 4 : 6, 10);
    const items = rdf ? loaded : filterChanges(loaded, state.changesFilter);
    const colspan = rdf ? 4 : 6;
    const filteredOut = !rdf && loaded.length > 0 && !items.length;
    if (!loading && !items.length) body.append(emptyRow(colspan, state.collectionError ? "목록을 불러오지 못했습니다" : filteredOut ? "고른 대상에 맞는 변경이 이 페이지에 없습니다. 필터를 바꿔 보세요." : !rdf && state.changesFilter.operation ? "고른 작업 종류의 변경이 없습니다. 필터를 바꿔 보세요." : (rdf ? (state.sourceQuery ? "검색 조건에 맞는 출처가 없습니다. 검색어를 바꿔 보세요." : "등록된 출처가 없습니다. 출처 등록으로 시작하세요.") : "변경 항목이 없습니다")));
    items.forEach((row) => {
      if (rdf) {
        body.append(h("tr", { class: "row-2" },
          h("td", { title: row.title + " (" + row.sourceId + ")" },
            h("span", { class: "cell-name", text: row.title }), h("span", { class: "cell-desc cell-code", text: shortSourceId(row.sourceId) })),
          h("td", { class: "cell-code", title: row.sourceId, text: row.sourceId }),
          h("td", { title: (row.sourceType || "document") + (row.sourceRef ? " · " + row.sourceRef : "") }, badge(SOURCE_TYPE_LABEL[row.sourceType || "document"] || row.sourceType, row.sourceType === "metadata" ? "outline" : "accent")),
          h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
            iconButton({ icon: "eye", label: row.title + " 트리플 보기", tip: "이 출처의 트리플 보기(행 수 포함)", onClick: () => openTripleList({ sourceId: row.sourceId, title: row.title }) })))));
      } else {
        const target = changeTarget(row);
        // 정의서 반영 변경은 정의서 상세 하나에서 항목 확인과 승인·반려를 한다.
        const definitionId = row.operation === "rdf_definition_apply" ? changeDefinitionId(row) : null;
        const eye = iconButton({ icon: "eye", label: operationLabel(row.operation) + (definitionId ? " 정의서 열기" : " 변경 보기"), tip: definitionId ? "정의서에서 항목 보기·결정" : "변경 내용 보기·검토",
          onClick: () => (definitionId ? openDefinitionById(definitionId) : openChange(row.changeId)) });
        body.append(h("tr", { class: "row-2 row-click", onclick: openOnRowClick(eye) },
          h("td", { title: row.status === "rejected" && row.decision ? "반려 사유: " + (row.decision.reason || "–") : "" }, changeBadge(row.status),
            row.status === "rejected" && row.decision && row.decision.reason ? h("span", { class: "cell-desc", text: row.decision.reason }) : null),
          tdText(operationLabel(row.operation)),
          h("td", { title: target.name + (target.sub ? " (" + target.sub + ")" : "") },
            h("span", { class: "cell-name", text: target.name }), target.sub ? h("span", { class: "cell-desc cell-code", text: target.sub }) : null),
          tdText(actorLabel(row.createUserId)),
          tdText(formatTime(row.createdAt), "cell-code cell-time"),
          h("td", { class: "col-actions" }, h("div", { class: "cell-actions" }, eye))));
      }
    });
    const heads = rdf
      ? [th("제목"), th("출처 식별자"), th("출처 종류"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" }))]
      : [th("상태"), th("작업"), th("대상"), th("요청자"), th("생성(KST)"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" }))];
    const box = h("div", { class: "table-box table-box--fill table-box--page", tabindex: "0", "aria-label": title + " 표" },
      h("table", { class: "table table--wide" },
        colgroup(rdf ? ["34%", "36%", "18%", "64px"] : ["110px", "15%", "31%", "15%", "168px", "64px"]),
        h("thead", null, h("tr", null, heads)), body));
    main.append(box,
      h("div", { class: "table-foot" },
        h("span", { text: loading ? "불러오는 중…" : pageRangeLabel(state.collectionOffset, loaded.length, items.length, rdf ? "출처" : "변경") }),
        h("button", { class: "btn btn--secondary btn--sm", dataset: { key: "collection-prev" }, "aria-label": title + " 이전 페이지", "aria-disabled": loading || state.collectionOffset === 0 ? "true" : "false", onclick: () => {
          if (!state.collectionLoading && state.collectionOffset > 0) pageCollection(Math.max(0, state.collectionOffset - 20));
        } }, "이전"),
        h("button", { class: "btn btn--secondary btn--sm", dataset: { key: "collection-next" }, "aria-label": title + " 다음 페이지", "aria-disabled": loading || !state.collection || !state.collection.hasMore ? "true" : "false", onclick: () => {
          if (!state.collectionLoading && state.collection && state.collection.hasMore) pageCollection(state.collectionOffset + 20);
        } }, "다음")));
  }

  // 같은 제목의 출처를 구별하도록 제목 아래에 보이는 짧은 식별자(전체는 title과 식별자 열).
  function shortSourceId(id) {
    const text = String(id || "");
    return text.length > 24 ? text.slice(0, 20) + "…" + text.slice(-4) : text;
  }

  // 목록 바닥글: 불러온 구간("1–20번째 변경"). 작업·대상 필터로 줄었으면 몇 건을 보여 주는지 덧붙인다.
  function pageRangeLabel(offset, loaded, shown, noun) {
    if (!loaded) return "표시할 " + noun + " 없음";
    const range = (offset + 1) + "–" + (offset + loaded) + "번째 " + noun;
    return shown === loaded ? range : range + " 중 " + shown + "건 표시";
  }

  // "변경" 화면의 탭: 작성 중(정의서) · 검토 대기 · 처리 완료(반영됨/반려됨). 정의서·변경 API는 그대로다.
  function changeTabs() {
    const onDrafting = state.page === "definitions";
    const status = state.changesFilter.status;
    const current = onDrafting ? "drafting" : status === "pending" ? "pending" : "done";
    const info = state.pendingInfo;
    const count = info ? String(info.count) + (info.more ? "+" : "") : null;
    // 다른 화면의 필터 탭과 같은 패턴(버튼 묶음 + aria-pressed). 누르면 목록을 다시 읽는다.
    const group = h("div", { class: "tabs", role: "group", "aria-label": "변경 보기" });
    [["drafting", "작성 중"], ["pending", "검토 대기"], ["done", "처리 완료"]].forEach(([id, label]) => group.append(h("button", {
      class: "tab", type: "button", "aria-pressed": current === id ? "true" : "false", dataset: { key: "change-tab-" + id },
      onclick: () => { if (current !== id) goChangesTab(id); },
    }, label, id === "pending" && info && info.count ? h("span", { class: "count", text: count }) : null)));
    return group;
  }

  function goChangesTab(tab, status) {
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    if (tab === "drafting") { selectPage("definitions"); return; }
    state.page = "changes";
    state.selectedId = null;
    state.openChangeId = null;
    state.changesFilter = { status: tab === "pending" ? "pending" : status || "applied", operation: "", target: "" };
    state.collectionOffset = 0;
    writeUrl(false);
    renderTypeList();
    loadCollection(0);
  }

  function returnToChanges(view) {
    state.page = "changes";
    state.selectedId = null;
    state.openChangeId = null;
    state.changesFilter = { ...view.filter };
    state.collectionOffset = view.offset;
    writeUrl(false);
    renderTypeList();
    loadCollection(view.offset);
  }

  function changeFilterBar(items) {
    const filter = state.changesFilter;
    const group = changeTabs();
    // 처리 완료 탭은 반영됨·반려됨으로 나눠 서버에서 거른다.
    const done = filter.status !== "pending" ? h("div", { class: "tabs tabs--sub", role: "group", "aria-label": "처리 결과" },
      ...[["applied", "반영됨"], ["rejected", "반려됨"]].map(([id, label]) => h("button", { class: "tab", type: "button", "aria-pressed": filter.status === id ? "true" : "false", dataset: { key: "change-filter-" + id },
        onclick: () => { if (filter.status !== id) { Object.assign(filter, { status: id, target: "" }); pageCollection(0); } } }, label))) : null;
    const options = (values, current) => [...new Set(current && !values.includes(current) ? values.concat(current) : values)];
    const select = (id, label, values, current, onChange, text) => {
      const control = h("select", { class: "select", id, "aria-label": label }, h("option", { value: "", text: "전체" }),
        options(values, current).map((v) => h("option", { value: v, text: text ? text(v) : v, selected: v === current })));
      control.addEventListener("change", () => onChange(control.value));
      return field(label, control, null, id);
    };
    const targets = items.map((row) => changeTarget(row).name);
    return h("div", null, group, done,
      h("div", { class: "toolbar toolbar--form" },
        // 작업 종류는 서버에서 거른다(전체 페이지 대상). 대상 이름은 화면이 만든 이름이라 이 페이지 안에서만 거른다.
        select("change-operation", "작업 종류", CHANGE_OPERATIONS, filter.operation, (value) => { Object.assign(filter, { operation: value, target: "" }); pageCollection(0); }, (v) => operationLabel(v)),
        select("change-target", "대상(이 페이지)", targets, filter.target, (value) => { filter.target = value; renderMain(); }),
        h("span", { class: "section__hint", text: "작업 종류는 모든 페이지에서, 대상은 지금 보이는 페이지 안에서 거릅니다." })));
  }

  function changeStatus(status) {
    return ({ pending: "검토 대기", applied: "반영됨", rejected: "반려됨" })[status] || status;
  }

  function rawBlock(label, value) {
    return h("section", { class: "section" }, h("h3", { class: "section__title", text: label }),
      h("pre", { class: "rdf-raw", text: typeof value === "string" ? value : JSON.stringify(value, null, 2) }));
  }

  // 변경 검토 상세가 속성 id를 이름으로 풀 수 있도록 대상 타입의 속성을 미리 읽어 둔다.
  const knownPropertyNames = new Map();
  async function learnPropertyNames(value) {
    const args = (value && value.arguments) || {};
    // 수정 요청은 {linkId, changes}라 대상 타입을 변경 전 관계에서 찾는다.
    const before = (value && value.before) || {};
    const oldLink = args.linkId ? (before.links || []).find((l) => l.id === args.linkId) : null;
    const ids = [args.link && args.link.targetTypeId, args.targetTypeId, args.changes && args.changes.targetTypeId, oldLink && oldLink.targetTypeId].filter(Boolean);
    await Promise.all(ids.map(async (typeId) => {
      try {
        const d = await api.typeDetail(typeId);
        (d.properties || []).forEach((x) => knownPropertyNames.set(x.id, x.apiName));
      } catch (error) { /* 이름을 못 풀면 "(알 수 없음)"으로 보인다 */ }
    }));
  }

  async function openRemoteDetail(rdf, id) {
    const page = state.page;
    const seq = state.collectionSeq;
    const detailSeq = ++state.collectionDetailSeq;
    try {
      if (rdf) { openTripleList({ sourceId: id }); return; }
      const value = await api.changeRead(id);
      if (page !== state.page || seq !== state.collectionSeq || detailSeq !== state.collectionDetailSeq) return;
      if (value.operation === "rdf_propose") {
        // 제거 대상의 지금 출처: 행마다 주어·술어·목적어 정확 일치로 찾는다(그래프 전체를 받지 않음).
        const term = (v) => typeof v === "string" ? v : v.value;
        const same = (a, b) => ["type", "value", "datatype", "language"].every((k) => (a[k] || "") === (b[k] || ""));
        value.preview.remove = await Promise.all((value.preview.remove || []).map(async (t) => {
          const found = await api.rdfTriples({ subject: term(t.subject), predicate: term(t.predicate), object: t.object.value, origin: "extracted", limit: 20 }).catch(() => ({ items: [] }));
          return { ...t, sources: ((found.items || []).find((r) => same(r.object, t.object)) || {}).sources || [] };
        }));
        if (page !== state.page || seq !== state.collectionSeq || detailSeq !== state.collectionDetailSeq) return;
      }
      if (value.operation === "rdf_definition_apply") {
        // 정의서 반영은 정의서 상세에서 본다(옛 주소 change=… 포함).
        // 주소의 change=…를 정의서 주소로 바꿔 놓는다(뒤로 가기가 같은 변경으로 다시 오지 않게).
        state.openChangeId = null;
        openDefinitionById(changeDefinitionId(value), true);
        return;
      }
      if (!value.operation || !String(value.operation).includes("link")) { openChangeReview(value); return; }
      await learnPropertyNames(value);
      if (page !== state.page || seq !== state.collectionSeq || detailSeq !== state.collectionDetailSeq) return;
      openChangeReview(value);
    } catch (error) {
      if (page === state.page && seq === state.collectionSeq && detailSeq === state.collectionDetailSeq) { state.collectionError = error; renderMain(); }
    }
  }

  // URI는 구별되는 끝부분(마지막 / 또는 # 뒤)을 항상 보이게 하고 앞부분만 줄인다.
  function uriNode(value) {
    const text = String(value);
    const cut = Math.max(text.lastIndexOf("/"), text.lastIndexOf("#"));
    if (!/^[a-z][a-z0-9+.-]*:/i.test(text) || cut < 0 || cut === text.length - 1) return h("span", { class: "uri" }, h("span", { class: "uri__name", text }));
    return h("span", { class: "uri" }, h("span", { class: "uri__base", text: text.slice(0, cut + 1) }), h("span", { class: "uri__name", text: text.slice(cut + 1) }));
  }

  // options.history: 행마다 "이력" 아이콘(행 ID가 응답에 있을 때만 열림). 마지막 앞 열은 출처 종류다.
  // options.orphan: 원본 없음 출처 ID 집합(어휘 응답의 danglingReferences). 해당 출처가 붙은 행에 배지를 단다.
  function tripleTable(label, triples, removals = false, options = {}) {
    const withHistory = !!options.history;
    const orphan = options.orphan || new Set();
    const body = h("tbody");
    if (!triples.length) body.append(emptyRow(withHistory ? 7 : 6, "트리플 없음"));
    triples.forEach((triple) => {
      const term = (value) => typeof value === "string" ? value : value.value;
      const obj = triple.object;
      const inferred = triple.origin === "inferred";
      const origin = inferred ? "추론됨 · 읽기 전용 · 출처 없음" : removals ? "이 출처의 연결 제거 · " + ((triple.sources || []).length > 1 ? "다른 출처가 남음" : "마지막 출처 연결이면 사실 삭제") : "직접 사실";
      const historyTip = inferred ? "추론 행은 이력을 남기지 않습니다" : triple.tripleId ? "행 이력" : "응답에 행 ID가 없어 이력을 열 수 없습니다";
      const orphaned = (triple.sources || []).some((s) => orphan.has(s.sourceId));
      // data-label: 좁은 화면 카드형에서 칸 이름으로 보인다.
      const kindText = obj.type === "literal" ? String(obj.datatype || "").replace(/^.*[#/]/, "") + (obj.language ? " @" + obj.language : "") : "주소(IRI)";
      body.append(h("tr", null,
        h("td", { title: term(triple.subject), class: "cell-wrap", "data-label": "주어" }, uriNode(term(triple.subject))),
        h("td", { title: term(triple.predicate), class: "cell-wrap", "data-label": "술어" }, uriNode(term(triple.predicate))),
        h("td", { title: obj.value, class: "cell-wrap", "data-label": "목적어" }, obj.type === "iri" ? uriNode(obj.value) : h("span", { text: obj.value })),
        h("td", { title: kindText, "data-label": "자료형·언어", text: kindText }),
        orphaned ? h("td", { title: origin, "data-label": "출처·구분" }, h("span", { class: "cell-line cell-line--wrap" }, badge("원본 없음", "warn", "alert"), origin)) : h("td", { title: origin, "data-label": "출처·구분", text: origin }),
        h("td", { "data-label": "출처 종류" }, (triple.sources || []).length ? sourceTypeBadges(triple) : h("span", { class: "muted", text: "–" })),
        withHistory ? h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
          iconButton({ icon: "clock", label: "행 이력", tip: historyTip, disabled: inferred || !triple.tripleId, onClick: () => openTripleHistory(triple.tripleId) }),
          options.pick ? iconButton({ icon: "check", label: "이 행 고르기", tip: isMetadataRow(triple) ? METADATA_READONLY : inferred ? "추론 행은 고를 수 없습니다" : "이 행을 대상으로 고르기",
            disabled: inferred || isMetadataRow(triple) || !triple.tripleId, onClick: () => options.pick(triple) }) : null)) : null));
    });
    return h("section", { class: "section" }, h("h3", { class: "section__title", text: label }),
      h("div", { class: "table-box", tabindex: "0", "aria-label": label }, h("table", { class: "table table--wide table--wrap-iri table--cards" },
        colgroup(withHistory ? ["23%", "16%", "22%", "9%", "13%", "17%", options.pick ? "88px" : "56px"] : ["24%", "17%", "24%", "9%", "13%", "13%"]),
        h("thead", null, h("tr", null, ["주어", "술어", "목적어", "자료형·언어", "출처·구분", "출처 종류"].map((text) => th(text)),
          withHistory ? h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })) : null)), body)));
  }

  // 트리플 목록(GET /rdf/triples): 서버 페이징(이전·다음), 출처 구분·분류 필터, 주어·술어·목적어 전체 정확 일치.
  // 전체 건수는 "건수 세기"를 누를 때만 센다(출처를 고른 목록은 응답의 total). 그래프 전체를 받지 않는다.
  // options: sourceId(그 출처의 행만, 고정), title, orphan(원본 없음 배지), pick(행 고르기, 직접 행만).
  const TRIPLE_PAGE = 50;
  const TRIPLE_ORIGINS = [["", "직접·추론 모두"], ["extracted", "직접 사실"], ["inferred", "추론됨"]];
  const TRIPLE_KINDS = [["", "모든 분류"], ["data", "사실"], ["vocabulary", "정의"], ["metadata", "메타데이터 자동"]];
  function tripleBrowser(options = {}) {
    const filter = { origin: options.pick ? "extracted" : "", kind: "", subject: "", predicate: "", object: "", offset: 0 };
    const select = (id, rows, key) => h("select", { class: "select", id, disabled: key === "origin" && !!options.pick }, ...rows.map(([value, label]) => h("option", { value, text: label, selected: filter[key] === value })));
    const origin = select("triple-origin", TRIPLE_ORIGINS, "origin");
    const kind = select("triple-kind", TRIPLE_KINDS, "kind");
    const input = (id, placeholder) => h("input", { class: "input mono", id, placeholder, maxlength: "4000", autocomplete: "off" });
    const subject = input("triple-subject", "주어 IRI 전체");
    const predicate = input("triple-predicate", "술어 IRI 전체");
    const object = input("triple-object", "목적어 IRI 또는 글자 값 전체");
    const slot = h("div");
    const status = h("span", { text: "불러오는 중…" });
    const count = h("span", { class: "muted" });
    const prev = h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "triple-prev" } }, "이전");
    const next = h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "triple-next" } }, "다음");
    const countButton = h("button", { class: "btn btn--ghost btn--sm", type: "button", dataset: { key: "triple-count" } }, "건수 세기");
    let seq = 0;
    let page = null;
    const query = () => ({ view: "current", origin: filter.origin, kind: filter.kind, subject: filter.subject, predicate: filter.predicate, object: filter.object, sourceId: options.sourceId });
    const load = async () => {
      const mine = ++seq;
      status.textContent = "불러오는 중…";
      count.textContent = "";
      prev.setAttribute("aria-disabled", "true");
      next.setAttribute("aria-disabled", "true");
      try {
        page = await api.rdfTriples({ ...query(), limit: TRIPLE_PAGE, offset: filter.offset });
        if (mine !== seq) return;
        const items = page.items || [];
        slot.replaceChildren(tripleTable(options.sourceId ? "이 출처의 트리플" : "트리플", items, false, { history: true, orphan: options.orphan ? new Set([options.sourceId]) : undefined, pick: options.pick }));
        status.textContent = items.length ? (filter.offset + 1) + "–" + (filter.offset + items.length) + (page.total !== undefined ? " / " + page.total + "건" : "") + " · 그래프 버전 " + page.graphVersion : "조건에 맞는 트리플이 없습니다";
        prev.setAttribute("aria-disabled", filter.offset === 0 ? "true" : "false");
        next.setAttribute("aria-disabled", page.hasMore ? "false" : "true");
      } catch (error) {
        if (mine === seq) { slot.replaceChildren(errorNotice(error)); status.textContent = ""; }
      }
    };
    prev.addEventListener("click", () => { if (prev.getAttribute("aria-disabled") !== "true") { filter.offset = Math.max(0, filter.offset - TRIPLE_PAGE); load(); } });
    next.addEventListener("click", () => { if (next.getAttribute("aria-disabled") !== "true") { filter.offset += TRIPLE_PAGE; load(); } });
    countButton.addEventListener("click", async () => {
      const mine = seq;
      count.textContent = "세는 중…";
      try {
        const found = await api.rdfTripleCount(query());
        if (mine === seq) count.textContent = "전체 " + found.count + "건";
      } catch (error) {
        if (mine === seq) count.textContent = describeError(error).title;
      }
    });
    // 대화상자 안의 폼이므로 제출 이벤트가 바깥 대화상자 폼으로 올라가지 않게 막는다.
    const form = h("form", { class: "toolbar toolbar--form", onsubmit: (event) => {
      event.preventDefault();
      event.stopPropagation();
      Object.assign(filter, { origin: origin.value, kind: kind.value, subject: subject.value.trim(), predicate: predicate.value.trim(), object: object.value.trim(), offset: 0 });
      load();
    } },
      field("출처 구분", origin, null, "triple-origin"), field("분류", kind, null, "triple-kind"),
      field("주어", subject, null, "triple-subject"), field("술어", predicate, null, "triple-predicate"), field("목적어", object, "값 전체가 같은 행만 찾습니다(부분 일치 없음).", "triple-object"),
      h("button", { class: "btn btn--secondary", type: "submit", text: "조회" }));
    load();
    return h("div", null, form, slot, h("div", { class: "table-foot" }, status, prev, next, countButton, count));
  }

  function openTripleList(options = {}) {
    const title = options.title || (options.sourceId ? "출처 트리플 · " + options.sourceId : "트리플 목록");
    if (options.sourceId) {
      openDialog({ title, wide: "x", readOnly: true,
        body: h("div", null, h("p", { class: "section__hint" }, "출처 식별자 ", h("span", { class: "mono", text: options.sourceId })), tripleBrowser(options),
          options.orphan ? null : h("button", { class: "btn btn--secondary", type: "button", onclick: () => openRdfProposal(options.sourceId) }, icon("plus"), "이 출처의 트리플 제안")) });
      return;
    }
    // 현재 행 / 삭제된 행. 원본 없음은 어휘 화면의 원본 없음 목록에서 출처별로 본다.
    let view = "current";
    const slot = h("div");
    const tabs = h("div", { class: "tabs", role: "group", "aria-label": "트리플 보기" });
    const draw = () => {
      tabs.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === view ? "true" : "false"));
      if (view === "deleted") slot.replaceChildren(deletedTriplesSection());
      else slot.replaceChildren(tripleBrowser(options));
    };
    [["current", "현재 행"], ["deleted", "삭제된 행"]].forEach(([id, label]) => tabs.append(
      h("button", { class: "tab", type: "button", dataset: { view: id, key: "triple-view-" + id }, onclick: () => { if (view !== id) { view = id; draw(); } } }, label)));
    openDialog({ title, wide: "x", readOnly: true, body: h("div", null, tabs, slot) });
    draw();
  }

  // 삭제된 직접 사실. 행 이력은 남아 있고, 같은 내용의 추가 항목을 담은 정의서가 승인되면 같은 행 ID로 되살아난다.
  function deletedTriplesSection() {
    const body = h("tbody");
    const more = h("button", { class: "btn btn--secondary btn--sm", type: "button", hidden: true, dataset: { key: "deleted-more" } }, "더 보기");
    const status = h("p", { class: "section__hint", text: "불러오는 중…" });
    let offset = 0;
    const load = async () => {
      more.setAttribute("aria-disabled", "true");
      try {
        const page = await api.rdfDeletedTriples(offset);
        (page.items || []).forEach((row) => {
          const metadata = row.kind === "metadata";
          body.append(h("tr", null,
            h("td", { title: termValue(row.subject), class: "cell-wrap", "data-label": "주어" }, uriNode(termValue(row.subject))),
            h("td", { title: termValue(row.predicate), class: "cell-wrap", "data-label": "술어" }, uriNode(termValue(row.predicate))),
            h("td", { title: objectText(row.object), class: "cell-wrap", "data-label": "목적어" }, row.object.type === "iri" ? uriNode(row.object.value) : h("span", { text: objectText(row.object) })),
            h("td", { "data-label": "분류", text: ROW_KIND_LABEL[row.kind] || row.kind }),
            h("td", { "data-label": "삭제 전 출처" }, (row.sources || []).length ? sourceTypeBadges(row) : h("span", { class: "muted", text: "–" })),
            h("td", { class: "num", "data-label": "삭제 버전", text: row.graphVersion }),
            h("td", { class: "col-actions" }, h("div", { class: "cell-actions" },
              iconButton({ icon: "clock", label: "삭제된 행 이력", tip: "행 이력(삭제 뒤에도 남음)", onClick: () => openTripleHistory(row.tripleId) }),
              iconButton({ icon: "refresh", label: "되살리기 정의서 시작", key: "restore-" + row.tripleId, disabled: metadata,
                tip: metadata ? "메타데이터 자동 행은 메타데이터를 다시 만들면 되살아납니다" : "같은 내용을 추가하는 정의서를 시작합니다(승인되면 같은 행 ID로 되살아남)",
                onClick: () => startRestoreDefinition(row) })))));
        });
        offset += (page.items || []).length;
        more.hidden = !page.hasMore;
        status.textContent = offset ? "삭제된 직접 사실 " + offset + "건" + (page.hasMore ? " (더 있음)" : "") : "삭제된 직접 사실이 없습니다.";
      } catch (error) {
        status.replaceChildren(errorNotice(error));
      }
      more.setAttribute("aria-disabled", "false");
    };
    more.addEventListener("click", () => { if (more.getAttribute("aria-disabled") !== "true") load(); });
    load();
    return h("section", { class: "section" }, status,
      h("div", { class: "table-box", tabindex: "0", "aria-label": "삭제된 직접 사실" }, h("table", { class: "table table--wide table--wrap-iri table--cards" },
        colgroup(["22%", "17%", "21%", "64px", "14%", "80px", "72px"]),
        h("thead", null, h("tr", null, th("주어"), th("술어"), th("목적어"), th("분류"), thTip("삭제 전 출처", "삭제되기 직전 행 이력의 출처"), th("삭제 버전", "num"), h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))), body)),
      more);
  }

  function startRestoreDefinition(row) {
    document.querySelectorAll("dialog[open]").forEach((d) => d.close());
    const item = { action: "add", kind: row.kind, subject: termValue(row.subject), predicate: termValue(row.predicate), object: row.object };
    openDefinitionCreate({ title: "되살리기: " + iriName(item.subject) + " " + iriName(item.predicate), items: [item],
      note: ["되살리기", "삭제된 행과 같은 내용을 추가합니다. 승인되면 같은 행 ID로 되살아나고 행 이력에 '되살림'이 남습니다."] });
  }

  // 변경 전·후를 나란히 보여 주는 표. rows: [이름, 전, 후, 마크다운 여부]
  function diffTable(rows) {
    const show = (value) => (value === null || value === undefined || value === "" ? "없음" : typeof value === "object" ? JSON.stringify(value) : String(value));
    const body = h("tbody");
    rows.forEach(([label, before, after, md]) => {
      const changed = show(before) !== show(after);
      const cell = (value) => (md && show(value) !== "없음" ? mdView(value) : show(value));
      // 바뀐 행은 전·후 칸에 각각 diff__before/diff__after를 붙여 강조한다(바뀌지 않은 칸은 연하게).
      body.append(h("tr", { class: changed ? "is-changed" : "" }, h("td", { text: label }),
        h("td", { class: changed ? "diff__before" : "diff__none" }, cell(before)),
        h("td", { class: changed ? "diff__after" : "diff__none" }, cell(after))));
    });
    return h("table", { class: "diff" }, h("thead", null, h("tr", null, h("th", { text: "항목" }), h("th", { text: "변경 전" }), h("th", { text: "변경 후" }))), body);
  }

  const CQ_FIELD_LABEL = { question: "질문", purpose: "목적", criteria: "판단 기준" };
  const REQUEST_LABEL = {
    reason: "변경 사유", expectedRevision: "기준 변경 번호", rangePropertyId: "범위 속성", maxRangeDays: "최대 일수", maxHops: "관계 탐색 단계",
    guide: "조회 안내", metadataChangeId: "메타데이터 변경 ID", name: "표시 이름", apiName: "API 이름", description: "설명", isVisible: "표시 여부", visible: "표시 여부",
  };

  // 변경 내용: CQ 수정은 전후 차이, 조회 제약은 전후 값, 그 밖에는 요청 내용을 항목별로 보여 준다.
  function changeContent(value) {
    const args = value.arguments || {};
    const before = value.before || {};
    if (value.operation === "cq_update") {
      return diffTable(Object.keys(CQ_FIELD_LABEL).map((key) => [CQ_FIELD_LABEL[key], before[key], (value.preview || {})[key] ?? args[key], key !== "question"]));
    }
    if (value.operation === "set_ontology_query_constraint" && before.objectType) {
      const old = before.objectType;
      const propName = (id) => { const p = (before.properties || []).find((x) => x.id === id); return p ? p.name + " (" + p.apiName + ")" : id; };
      return diffTable([
        ["범위 속성", old.queryRangePropertyId ? propName(old.queryRangePropertyId) : null, "rangePropertyId" in args ? (args.rangePropertyId ? propName(args.rangePropertyId) : null) : (old.queryRangePropertyId ? propName(old.queryRangePropertyId) : null)],
        ["최대 일수", old.queryMaxRangeDays, "maxRangeDays" in args ? args.maxRangeDays : old.queryMaxRangeDays],
        ["관계 탐색 단계", old.queryMaxHops, "maxHops" in args ? args.maxHops : old.queryMaxHops],
        ["조회 안내", old.queryGuide, "guide" in args ? args.guide : old.queryGuide, true],
      ]);
    }
    const lookup = {
      type: (id) => { const t = state.types.find((x) => x.id === id); return t ? t.name + " (" + t.apiName + ")" : null; },
      property: (id) => { const p = (before.properties || []).find((x) => x.id === id); return p ? p.name + " (" + p.apiName + ")" : null; },
      // 연결 속성 짝은 이름만 보인다: 이 타입의 속성, 지금 열린 타입의 속성, 미리 읽어 둔 대상 타입의 속성 순으로 찾는다.
      propertyApi: (id) => {
        const own = (before.properties || []).concat(state.detail ? state.detail.properties : []).find((x) => x.id === id);
        return own ? own.apiName : knownPropertyNames.get(id) || null;
      },
      connection: (id) => { const c = state.connections.find((x) => x.id === id); return c ? c.name + " (" + c.apiName + ")" : null; },
    };
    const { rows, tables } = humanizeRequest(args, lookup);
    if (!rows.length && !tables.length) return null;
    const requestTable = rows.length ? h("table", { class: "diff" }, h("thead", null, h("tr", null, h("th", { text: "항목" }), h("th", { text: "요청 내용" }))),
      h("tbody", null, rows.map(([label, text]) => h("tr", null, h("td", { text: label }),
        h("td", null, MD_REQUEST_LABELS.has(label.split(" · ").pop()) && text !== "없음" ? mdView(text) : text))))) : null;
    return h("div", null, requestTable, tables.map((t) => h("div", { class: "request-sub" }, h("h4", { class: "sub-label", text: t.label }),
      h("table", { class: "diff diff--list" }, h("thead", null, h("tr", null, t.columns.map((c) => h("th", { text: c })))),
        h("tbody", null, t.rows.map((r) => h("tr", null, r.map((cell) => h("td", { text: cell })))))))));
  }

  // 요청 내용을 JSON 없이 항목/값으로 푼다. 중첩 객체(link·property·changes)는 "그룹 · 항목" 행으로, 속성 목록은 표로 낸다.
  const REQUEST_FIELD_LABEL = {
    apiName: "API 이름", name: "표시 이름", description: "설명", dataType: "자료형", datasourceColumn: "물리 컬럼", required: "필수",
    isPrimaryKey: "PK", isTitle: "제목", inverseApiName: "역방향 API 이름", inverseName: "역방향 표시 이름", targetTypeId: "대상 타입",
    viaPropertyId: "연결 속성", joinKeys: "연결 속성 짝(이 타입 속성 → 대상 PK)", targetPropertyId: "대상 PK", cardinality: "관계 방식", datasourceConnectionId: "데이터 소스 연결", datasourceSchema: "스키마", datasourceTable: "테이블",
  };
  const UNKNOWN = "(알 수 없음)";
  // 요청 내용 가운데 긴 글 항목(마크다운으로 보인다). 라벨은 REQUEST_LABEL·REQUEST_FIELD_LABEL과 같다.
  const MD_REQUEST_LABELS = new Set(["변경 사유", "설명", "조회 안내"]);
  const REQUEST_GROUP_LABEL = { link: "관계", property: "속성", changes: "변경 항목" };
  const REQUEST_HIDDEN = new Set(["objectTypeId", "propertyId", "linkId"]);

  function humanizeRequest(args, lookup) {
    const label = (key) => REQUEST_LABEL[key] || REQUEST_FIELD_LABEL[key] || key;
    const text = (key, value) => {
      if (value === null || value === undefined || value === "") return "없음";
      if (typeof value === "boolean") return value ? "예" : "아니오";
      if (key === "targetTypeId") return lookup.type(value) || UNKNOWN;
      if (key === "viaPropertyId") return lookup.property(value) || UNKNOWN;
      if (key === "datasourceConnectionId") return lookup.connection(value) || UNKNOWN;
      if (key === "targetPropertyId") return (lookup.propertyApi && lookup.propertyApi(value)) || UNKNOWN;
      if (key === "joinKeys" && Array.isArray(value)) {
        const name = (id) => (lookup.propertyApi && lookup.propertyApi(id)) || UNKNOWN;
        return value.map((k) => name(k.viaPropertyId) + " → " + name(k.targetPropertyId)).join(", ");
      }
      if (key === "cardinality") return (CARDINALITIES.find((c) => c[0] === value) || [null, value])[1];
      if (Array.isArray(value)) return value.length ? value.map((v) => text(key, v)).join(" / ") : "없음";
      if (typeof value === "object") return Object.entries(value).map(([k, v]) => label(k) + ": " + text(k, v)).join(", ");
      return String(value);
    };
    const rows = [];
    const tables = [];
    for (const [key, value] of Object.entries(args || {})) {
      if (REQUEST_HIDDEN.has(key)) continue;
      if (key === "properties" && Array.isArray(value) && value.every((v) => v && typeof v === "object")) {
        tables.push({
          label: "속성 목록 (" + value.length + "개)",
          columns: ["API 이름", "표시 이름", "자료형", "PK", "제목", "물리 컬럼"],
          rows: value.map((v) => [text("apiName", v.apiName), text("name", v.name), text("dataType", v.dataType), text("isPrimaryKey", !!v.isPrimaryKey), text("isTitle", !!v.isTitle), text("datasourceColumn", v.datasourceColumn)]),
        });
      } else if (value && typeof value === "object" && !Array.isArray(value)) {
        const group = REQUEST_GROUP_LABEL[key] || label(key);
        Object.entries(value).forEach(([k, v]) => rows.push([group + " · " + label(k), text(k, v)]));
      } else {
        rows.push([label(key), text(key, value)]);
      }
    }
    return { rows, tables };
  }

  function openChangeReview(value) {
    const rdf = value.operation === "rdf_propose";
    const defApply = value.operation === "rdf_definition_apply";
    const reason = h("textarea", { class: "textarea", rows: "3", maxlength: "2000", id: "review-reason" });
    const pending = value.status === "pending";
    const preview = value.preview || {};
    const target = changeTarget(value);
    const content = rdf || defApply ? null : changeContent(value);
    const summary = h("dl", { class: "summary summary--compact" },
      h("div", { class: "summary__item" }, h("dt", { text: "상태" }), h("dd", null, changeBadge(value.status))),
      h("div", { class: "summary__item" }, h("dt", { text: "작업" }), h("dd", { text: operationLabel(value.operation) })),
      h("div", { class: "summary__item" }, h("dt", { text: "대상" }), h("dd", null, h("span", { class: "cq-kv", text: target.name }), target.sub ? h("span", { class: "summary__hint mono", text: target.sub }) : null)),
      h("div", { class: "summary__item" }, h("dt", { text: "생성(KST)" }), h("dd", { class: "mono", text: formatTime(value.createdAt, true) })),
      h("div", { class: "summary__item" }, h("dt", { text: "변경 ID" }), h("dd", { class: "mono", title: value.changeId, text: shortId(value.changeId) + "…" })));
    // 결정·검토 사유는 긴 미리보기 위에 두어 스크롤 없이 보이게 한다(제출은 아래 openDialog의 같은 흐름).
    const action = h("select", { class: "select", id: "review-action" }, h("option", { value: "", text: "결정을 선택하세요" }), h("option", { value: "apply", text: "승인 후 반영" }), h("option", { value: "reject", text: "반려" }));
    // 결정 경로는 하나: 결정·사유를 고르고 "검토 결정 제출" → 확인 창에서 한 번 더 확인한다.
    const decision = pending ? h("div", { class: "form-grid form-grid--2 review-fields" },
      field("결정", action, null, "review-action", true, true),
      field("검토 사유", reason, null, "review-reason", true, true))
      : value.decision ? h("dl", { class: "summary summary--compact" }, kv("결정", value.decision.action === "apply" ? "승인" : "반려"), h("div", { class: "summary__item summary__item--wide" }, h("dt", { text: "결정 사유" }), h("dd", null, mdView(value.decision.reason))), kv("결정한 사람", actorLabel(value.decision.actor))) : null;
    const body = h("div", null,
      summary,
      decision,
      (rdf || defApply) && preview.changesInferenceRules ? h("p", { class: "notice notice--danger", role: "alert", text: "정의 변경: 추론 규칙이 바뀐다" }) : null,
      defApply ? definitionReviewSection(value) : null,
      value.operation === "rdf_metadata_sync" ? notice("info", "메타데이터 변경으로 자동 반영된 RDF입니다", "사람 승인 없이 메타데이터 변경과 같은 트랜잭션에서 자동 행을 반영하고 추론했습니다. 결과 그래프 버전 " + orDash((value.result || {}).graphVersion) + ". 자세한 행 변화는 각 행의 이력(동작: 메타데이터 자동 반영)에서 봅니다.") : null,
      // 자동 반영 기록에는 행별 변화가 없고 결과 통계만 있다(서버 payload 범위).
      value.operation === "rdf_metadata_sync" && value.result ? h("dl", { class: "summary summary--compact" },
        kv("결과 그래프 버전", value.result.graphVersion, true), kv("직접 사실 수", value.result.assertedCount, true), kv("추론 사실 수", value.result.inferredCount, true),
        kv("메타데이터 변경 ID", (value.arguments || {}).metadataChangeId, true)) : null,
      rdf && preview.newSource ? h("p", { class: "notice", text: "새 출처가 만들어집니다 (등록 출처의 첫 트리플 연결)." }) : null,
      rdf && (preview.similarSources || []).length ? rawBlock("비슷한 제목의 출처가 이미 있음 — 기존 ID를 확인하고 필요하면 다시 제안하세요", preview.similarSources) : null,
      rdf ? tripleTable("추가할 트리플", preview.add || []) : null,
      rdf && preview.kind === "vocabulary" ? similarVocabulary(preview.add || []) : null,
      rdf ? tripleTable("뺄 트리플", preview.remove || [], true) : null,
      rdf ? h("p", { class: "section__hint", text: "삭제는 이 출처의 연결만 제거합니다. 다른 출처가 남으면 사실을 유지하며 마지막 연결이면 삭제 표시합니다." }) : null,
      content ? h("section", { class: "section" }, h("h3", { class: "section__title", text: "변경 내용" }), content) : null,
      (rdf || defApply) && state.health && state.health.authEnabled === false && state.health.rdfApprovalMode === "manual" ? h("p", { role: "alert", text: "승인자 신원이 보장되지 않습니다" }) : null,
      h("details", { class: "section raw-details" }, h("summary", { text: "원문 보기 (JSON·감사 정보)" }),
        rdf ? rawBlock("변경 정보", { changeId: value.changeId, status: changeStatus(value.status), operation: value.operation, sourceId: preview.sourceId, title: preview.title, expectedGraphVersion: preview.expectedGraphVersion, currentGraphVersion: preview.currentGraphVersion }) : null,
        !rdf ? rawBlock("요청 내용", value.arguments || {}) : null,
        !rdf ? rawBlock("변경 전", value.before) : null,
        !rdf ? rawBlock("서버 미리보기", preview) : null,
        rawBlock("감사·반영 결과", { approvalMode: value.approvalMode, identityVerified: value.identityVerified, identityWarning: value.identityWarning, actor: value.actor, result: value.result })),
      // 이미 처리된 변경에는 결정을 요구하지 않는다.
      pending ? h("p", { class: "section__hint", text: "변경 내용과 기준 버전을 확인하고 제안 전체를 결정하세요. 충돌이 나면 변경과 현재 그래프를 다시 조회하세요." }) : null);
    // 결정은 처음에 비워 두어 실수로 승인하지 않게 한다(위의 승인·반려 버튼도 사유 확인을 거친다).
    const requestId = createRequestId();
    let confirmed = false;
    const reviewDialog = openDialog({ title: operationLabel(value.operation) + " 변경", wide: "x", body, readOnly: !pending, submitLabel: "검토 결정 제출", onSubmit: async (slot) => {
      if (!pending) return;
      if (!action.value) { invalid(slot, "결정을 선택하세요", action); return true; }
      if (!reason.value.trim()) { invalid(slot, "검토 사유를 입력하세요", reason); return true; }
      if (!confirmed) {
        // 확정 전 확인 한 번. 확인하면 같은 제출을 다시 실행한다.
        confirmDecision(action.value === "apply", operationLabel(value.operation) + " · " + target.name, reason.value.trim(), () => { confirmed = true; reviewDialog.querySelector("form").requestSubmit(); });
        return true;
      }
      // 확인은 이번 제출 한 번에만 쓴다. 결정이 실패해도 다음 제출은 다시 확인 창을 거친다.
      confirmed = false;
      const result = await api.changeDecide(value.changeId, action.value, { requestId, digest: value.digest, reason: reason.value.trim() });
      const checked = await api.changeRead(value.changeId);
      if (checked.status !== result.status) throw new Error("결정 상태 재확인에 실패했습니다. 변경을 다시 읽으세요.");
      if (checked.status === "applied" && (rdf || defApply)) await api.rdfSnapshot();
      toast("ok", changeStatus(checked.status));
      if (state.openChangeId === value.changeId) { state.openChangeId = null; writeUrl(true); }
      loadPendingCount();
      loadCollection(state.collectionOffset);
      loadTypes();
    } });
    reviewDialog.addEventListener("close", () => {
      if (state.page === "changes" && state.openChangeId === value.changeId) { state.openChangeId = null; writeUrl(true); }
    });
  }

  // 검토 결정 확인 창(변경 상세·정의서 상세 공용). 확인하면 onConfirm을 부른다.
  function confirmDecision(apply, subject, reasonText, onConfirm) {
    let ok = false;
    const confirm = openDialog({ title: apply ? "승인 후 반영할까요?" : "반려할까요?", danger: !apply, submitLabel: apply ? "승인 후 반영" : "반려",
      body: h("div", null, h("p", { text: subject }), h("p", { class: "muted", text: "검토 사유: " + reasonText }),
        h("p", { text: apply ? "승인하면 바로 반영되고 되돌릴 수 없습니다." : "반려하면 이 변경은 반영되지 않습니다." })),
      onSubmit: async () => { ok = true; } });
    // 확인 창이 완전히 닫힌 뒤 이어서 결정해야 포커스·오류 표시가 원래 화면으로 돌아간다.
    confirm.addEventListener("close", () => { if (ok) onConfirm(); });
  }

  // 변경 검토의 정의서 반영(rdf_definition_apply): 정의서 제목·출처와 항목 표를 사람이 읽게 보여 준다.
  function definitionReviewSection(value) {
    const preview = value.preview || {};
    const items = preview.items || [];
    const definitionId = preview.definitionId || (value.arguments || {}).definitionId || value.targetId;
    const declared = items.filter((item) => item.action === "add" && item.predicate === RDF_TYPE);
    return h("section", { class: "section" },
      h("h3", { class: "section__title", text: "정의서 · " + (preview.title || "–") }),
      h("p", { class: "section__hint" },
        "출처 " + defSourceText(preview.sourceType, preview.sourceRef) + " · 항목 " + (preview.itemCount ?? items.length) + "건 · 검토 요청 때 변경 번호 r" + orDash(preview.definitionRevision) + " · 요청 때 그래프 버전 " + orDash(preview.currentGraphVersion) + " ",
        h("button", { class: "btn btn--ghost btn--sm", type: "button", onclick: () => { document.querySelectorAll("dialog[open]").forEach((d) => d.close()); openDefinitionById(definitionId); } }, icon("eye"), "정의서 열기")),
      defItemsTable(items, { index: snapshotIndex(value.currentSnapshot) }),
      h("p", { class: "section__hint", text: "삭제는 정의서 출처의 연결만 떼고(남은 출처가 없으면 행 삭제), 모든 출처 떼기는 행의 모든 출처 연결을 떼고 지웁니다. 승인하면 항목 전체가 한 번에 반영되고 하나라도 실패하면 아무것도 반영되지 않습니다." }),
      declared.length ? similarVocabulary(declared) : null);
  }

  function openRdfProposal(sourceId = "") {
    const source = h("input", { class: "input mono", id: "rdf-source", value: sourceId, maxlength: "512" });
    const add = h("textarea", { class: "textarea mono rdf-input", id: "rdf-add", rows: "8" });
    const remove = h("textarea", { class: "textarea mono rdf-input", id: "rdf-remove", rows: "8" });
    add.value = "[]";
    remove.value = "[]";
    const version = h("input", { class: "input mono", id: "rdf-version", value: state.collection && state.collection.snapshot ? state.collection.snapshot.graphVersion : "" });
    const kind = h("select", { class: "select", id: "rdf-kind" }, h("option", { value: "data", text: "사실" }), h("option", { value: "vocabulary", text: "정의 (추론 규칙 변경)" }));
    const requestId = createRequestId();
    openDialog({ title: "JSON 트리플 제안", wide: true,
      body: h("div", { class: "form-grid form-grid--2" }, field("출처 식별자", source, "등록된 출처의 식별자입니다. 출처가 없으면 먼저 출처를 등록하세요.", "rdf-source"),
        field("기준 그래프 버전", version, "현재 그래프를 조회한 버전입니다.", "rdf-version"), field("종류", kind, null, "rdf-kind"),
        field("추가할 트리플 JSON 배열", add, h("span", { class: "field__help" }, "사실 종류는 승인된 어휘만 쓸 수 있습니다.", moreInfo("주어(subject)와 술어(predicate)는 전체 IRI로, 목적어(object)는 type·value·datatype·language 필드로 적습니다. 정의 종류는 새 어휘를 선언할 수 있습니다. 이름 없는 노드(blank node)는 쓸 수 없습니다.")), "rdf-add", true),
        field("뺄 트리플 JSON 배열", remove, "이 출처의 연결을 제거할 정확한 트리플을 지정합니다.", "rdf-remove", true)),
      submitLabel: "제안 제출", onSubmit: async (slot) => {
        let additions, removals;
        try { additions = JSON.parse(add.value); removals = JSON.parse(remove.value); if (!Array.isArray(additions) || !Array.isArray(removals)) throw new Error(); }
        catch (error) { invalid(slot, "추가·삭제 목록은 JSON 배열이어야 합니다", add); return true; }
        if (!source.value || !/^(0|[1-9][0-9]*)$/.test(version.value)) { invalid(slot, "출처 식별자와 기준 그래프 버전이 필요합니다", source); return true; }
        const result = await api.rdfPropose({ requestId, sourceId: source.value, kind: kind.value, expectedGraphVersion: version.value, add: additions, remove: removals });
        toast("ok", result.status === "applied" ? "바로 반영됨 · 그래프 버전 " + (result.result || {}).graphVersion : "검토 대기 변경 " + shortId(result.changeId) + " — 사람 승인 후 반영됩니다");
        selectPage("changes");
      } });
  }

  function openSourceRegister() {
    const source = h("input", { class: "input mono", id: "source-id" });
    const title = h("input", { class: "input", id: "source-title", maxlength: "200" });
    const requestId = createRequestId();
    openDialog({ title: "출처 등록", body: h("div", { class: "form-grid" }, field("제목", title, "먼저 목록에서 제목으로 기존 출처를 검색하세요.", "source-title", true),
      field("출처 식별자", source, h("span", { class: "field__help" }, "고정 식별자가 있으면 입력하고, 없으면 비워 두세요. 비우면 서버가 임시 식별자를 발급합니다.", moreInfo("식별자 형식: 이름공간:고정ID. 비워 두면 local 이름공간의 ID가 발급됩니다.")), "source-id", true)), submitLabel: "등록", onSubmit: async (slot) => {
      if (!title.value.trim()) { invalid(slot, "출처 제목이 필요합니다", title); return true; }
      const result = await api.rdfRegisterSource({ requestId, title: title.value.trim(), ...(source.value ? { sourceId: source.value } : { namespace: "local" }) });
      toast("ok", "출처 등록됨 " + result.sourceId);
      loadCollection(0);
    } });
  }


  // ── 정의서(RDF 변경 묶음) ─────────────────────────────
  // 작성 중(drafting) → 검토 요청(review) → 승인(approved)/반려(rejected). 승인·반려는 "변경" 화면의 정의서 상세에서 한다.
  // 항목 편집은 화면의 작업본(draft)에서 하고 "저장"이 항목 전체를 expectedRevision과 함께 보낸다(낙관적 잠금).
  const DEF_PAGE = 20;
  const DEF_STATUS = [["", "전체"], ["drafting", "작성 중"], ["review", "검토 요청"], ["approved", "승인"], ["rejected", "반려"]];
  const DEF_STATUS_LABEL = Object.fromEntries(DEF_STATUS.filter(([id]) => id));
  const DEF_BADGE = { drafting: ["accent", "pencil"], review: ["warn", "clock"], approved: ["title", "check"], rejected: ["outline", "x"] };
  const DEF_ACTIONS = [["add", "추가"], ["update", "수정"], ["remove", "삭제(이 정의서 출처 연결 떼기)"], ["remove_all", "모든 출처 떼기(행 삭제)"]];
  const DEF_ACTION_LABEL = { add: "추가", update: "수정", remove: "삭제", remove_all: "모든 출처 떼기" };
  const DEF_ACTION_BADGE = { add: "ok", update: "accent", remove: "danger", remove_all: "danger" };
  // manual은 서버가 항상 작성자로 기록하므로(다른 사용자 지정 불가) 식별자 없이 기본값("")으로 둔다.
  // 출처 종류는 화면 어디서나 같은 한글 이름을 쓰고 원어는 설명·선택지 괄호에 둔다.
  const SOURCE_TYPE_LABEL = { metadata: "메타데이터 자동", chat_session: "대화 세션", skill: "스킬", manual: "직접 작성", document: "문서" };
  const DEF_SOURCE_TYPES = [["", "직접 작성(작성자) (manual · 기본)"], ["chat_session", "대화 세션 (chat_session)"], ["skill", "스킬 (skill)"], ["document", "문서 (document)"]];
  const defSourceText = (type, ref) => (!type || type === "manual" ? "직접 작성(작성자)" : (SOURCE_TYPE_LABEL[type] || type) + " · " + ref);
  // 서버가 정의서 출처를 행에 연결할 때 쓰는 출처 ID(source_id_for). manual은 작성자로 고정된다.
  const defSourceId = (type, ref, author) => (!type || type === "manual" ? (author ? "manual:" + author : null) : type === "document" ? ref : type + ":" + ref);
  const HIST_ACTION_LABEL = {
    baseline: "시작점(이관)", add: "추가", update: "수정", remove: "삭제", restore: "되살림", source_add: "출처 연결 추가",
    source_remove: "출처 연결 제거", metadata_sync: "메타데이터 자동 반영", rename_reference: "주소 변경 반영",
  };
  const XSD_STRING = "http://www.w3.org/2001/XMLSchema#string";
  const ROW_KIND_LABEL = { data: "사실", vocabulary: "정의", metadata: "메타데이터 자동" };
  // IRI의 구별되는 끝부분(마지막 / 또는 # 뒤).
  const iriName = (value) => String(value || "").replace(/^.*[#/]/, "") || String(value || "");
  const RDF_LANG_STRING = "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString";
  const METADATA_READONLY = "메타데이터 자동 행은 정의서로 수정·삭제할 수 없습니다. 메타데이터를 바꾸세요";
  const NOT_LINKED = "이 정의서는 이 행의 출처가 아니어서 '삭제'로는 지워지지 않습니다. 행 자체를 지우려면 '모든 출처 떼기'(행의 모든 출처 연결을 떼고 행을 지움)를 고르세요";
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const ABSOLUTE_IRI = /^[A-Za-z][A-Za-z0-9+.-]*:\S+$/;

  function defBadge(status) {
    const [kind, iconName] = DEF_BADGE[status] || ["outline", "info"];
    return badge(DEF_STATUS_LABEL[status] || String(status || "–"), kind, iconName);
  }

  const termValue = (value) => (value && typeof value === "object" ? value.value : value);
  const sourceTypesOf = (row) => [...new Set((row.sources || []).map((s) => s.sourceType || "document"))];
  const isMetadataRow = (row) => !!row && sourceTypesOf(row).includes("metadata");

  // 출처 종류(metadata·chat_session·skill·manual·document)를 한글 배지로. 설명에 원어 종류와 출처 식별자를 둔다.
  function sourceTypeBadges(row) {
    const sources = row.sources || [];
    if (!sources.length) return h("span", { class: "muted", text: "출처 없음" });
    // 출처가 여럿이면 출처마다 배지(같은 종류도 각각)를 단다.
    const unique = [...new Map(sources.map((s) => [s.sourceId, s])).values()];
    return h("span", { class: "cell-line cell-line--wrap", tabindex: "0", dataset: { tip: unique.map((s) => (s.sourceType || "document") + " · " + s.sourceId).join("\n") } },
      ...unique.map((s) => badge(SOURCE_TYPE_LABEL[s.sourceType || "document"] || s.sourceType, s.sourceType === "metadata" ? "outline" : "accent")));
  }

  function objectText(object) {
    if (!object) return "–";
    if (object.type === "iri") return object.value;
    const datatype = String(object.datatype || "").replace(/^.*[#/]/, "");
    return JSON.stringify(object.value) + (object.language ? "@" + object.language : datatype ? "^^" + datatype : "");
  }

  // 스냅샷의 직접 사실을 tripleId로 찾는다. 서버 스냅샷에 tripleId가 없으면 빈 색인이다.
  function snapshotIndex(snapshot) {
    const map = new Map();
    ((snapshot && snapshot.asserted) || []).forEach((row) => { if (row.tripleId) map.set(row.tripleId, row); });
    return map;
  }

  function defNavigate(patch, replace) {
    if ("id" in patch && patch.id !== state.defs.id) state.defs.notice = null;
    Object.assign(state.defs, patch);
    writeUrl(!!replace);
    loadDefinitions();
  }

  async function loadDefinitions() {
    renderTypeList();
    const defs = state.defs;
    const seq = ++defs.seq;
    if (defs.id) {
      const id = defs.id;
      if (!defs.detail || defs.detail.definitionId !== id) defs.detail = null;
      defs.detailError = null;
      defs.detailLoading = true;
      renderMain();
      const [detail, snapshot] = await Promise.allSettled([api.rdfDefinition(id), api.rdfSnapshot()]);
      if (seq !== defs.seq || state.page !== "definitions" || defs.id !== id) return;
      defs.detailLoading = false;
      // 조회에 실패하면 같은 정의서의 이전 상세·작업본을 그대로 둔다(작업본은 "최신 상태 다시 불러오기"로만 버린다).
      if (detail.status === "fulfilled") defs.detail = detail.value;
      else { defs.detailError = detail.reason; if (defs.detail && defs.detail.definitionId !== id) defs.detail = null; }
      if (snapshot.status === "fulfilled") defs.snapshot = snapshot.value;
      const draft = defs.drafts[id];
      if (draft && detail.status === "fulfilled") {
        const d = defs.detail;
        if (d.status !== "drafting" || (!draft.dirty && draft.revision !== d.revision)) delete defs.drafts[id];
        else if (draft.revision !== d.revision) {
          // 다른 곳에서 저장되어 변경 번호가 바뀌었다: 작업본은 남기고 충돌을 알린다.
          defs.detailError = new api.ApiError(409, "REVISION_CONFLICT", "다른 곳에서 이 정의서가 저장되었습니다", { data: { reason: "REVISION_CONFLICT", latestRevision: d.revision } });
        }
      }
      renderMain();
      if (defs.detail && defs.detail.definitionId === id) loadDefinitionExtras(defs.detail);
      if (defs.detail && defs.pendingEditor && defs.detail.status === "drafting") {
        const preset = defs.pendingEditor;
        defs.pendingEditor = null;
        openDefItemDialog(null, preset);
      }
      return;
    }
    defs.list = null;
    defs.listError = null;
    defs.listLoading = true;
    renderMain();
    try {
      const result = await api.rdfDefinitions({ status: defs.status, offset: defs.offset, limit: DEF_PAGE });
      if (seq !== defs.seq || state.page !== "definitions") return;
      defs.list = result;
    } catch (error) {
      if (seq !== defs.seq || state.page !== "definitions") return;
      defs.listError = error;
    }
    defs.listLoading = false;
    renderMain();
  }

  function renderDefinitions() {
    if (state.defs.id) renderDefinitionDetail();
    else renderDefinitionList();
  }

  function renderDefinitionList() {
    const defs = state.defs;
    const busy = defs.listLoading;
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, h("h1", { class: "page-title", text: "변경" }),
        h("p", { class: "page-desc", text: "정의서는 RDF 사실 추가·수정·삭제를 묶은 변경입니다. 작성 중에 항목을 고치고 검토 요청하면 검토 대기에서 승인할 때 전부 반영됩니다." })),
      h("div", { class: "toolbar" },
        iconButton({ icon: "refresh", label: "정의서 새로고침", disabled: busy, onClick: loadDefinitions, size: "md" }),
        h("span", { class: "toolbar__sep", "aria-hidden": "true" }),
        h("button", { class: "btn btn--primary", type: "button", dataset: { key: "def-create" }, onclick: () => openDefinitionCreate() }, icon("plus"), "새 정의서"))));
    main.append(changeTabs());
    if (defs.listError) main.append(errorNotice(defs.listError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadDefinitions }, "다시 조회")]));
    const items = defs.list ? defs.list.items : [];
    const body = h("tbody");
    if (busy) fillSkeleton(body, 6, 8);
    else if (!items.length) body.append(emptyRow(6, defs.listError ? "목록을 불러오지 못했습니다" : defs.offset > 0 ? "이 페이지에는 정의서가 없습니다. 이전 페이지로 돌아가세요." : defs.status === "drafting" ? "작성 중인 정의서가 없습니다. 새 정의서로 시작하세요." : defs.status ? "이 상태의 정의서가 없습니다." : "정의서가 없습니다. 새 정의서로 시작하세요."));
    items.forEach((row) => {
      const open = () => defNavigate({ id: row.definitionId, openSeq: null });
      const eye = iconButton({ icon: "eye", label: row.title + " 정의서 열기", tip: "정의서 열기", key: "def-open-" + row.definitionId, onClick: open });
      body.append(h("tr", { class: "row-2 row-click", onclick: openOnRowClick(eye) },
        h("td", { title: row.title }, h("span", { class: "cell-name cell-name--2", text: row.title }), h("span", { class: "cell-desc cell-code", text: shortId(row.definitionId) })),
        h("td", null, defBadge(row.status)),
        tdText("r" + row.revision, "num"),
        tdText(defSourceText(row.sourceType, row.sourceRef), "cell-code"),
        tdText(formatTime(row.updatedAt || row.createdAt), "cell-code cell-time"),
        h("td", { class: "col-actions" }, h("div", { class: "cell-actions" }, eye))));
    });
    main.append(h("div", { class: "table-box table-box--fill table-box--page", tabindex: "0", "aria-label": "정의서 표" },
      h("table", { class: "table table--wide" }, colgroup(["auto", "110px", "72px", "24%", "168px", "64px"]),
        h("thead", null, h("tr", null, th("제목"), th("상태"), thTip("변경 번호", "정의서를 저장하거나 상태가 바뀔 때마다 1씩 올라가는 번호입니다", "num"), th("출처"), th("갱신(KST)"),
          h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })))), body)));
    main.append(h("div", { class: "table-foot" },
      h("span", { text: busy ? "불러오는 중…" : items.length ? (defs.offset + 1) + "–" + (defs.offset + items.length) + "번째 정의서" : "표시할 정의서 없음" }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-prev" }, "aria-label": "정의서 이전 페이지", "aria-disabled": busy || defs.offset === 0 ? "true" : "false",
        onclick: () => { if (!busy && defs.offset > 0) defNavigate({ offset: Math.max(0, defs.offset - DEF_PAGE) }); } }, "이전"),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-next" }, "aria-label": "정의서 다음 페이지", "aria-disabled": busy || !defs.list || !defs.list.hasMore ? "true" : "false",
        onclick: () => { if (!busy && defs.list && defs.list.hasMore) defNavigate({ offset: defs.offset + DEF_PAGE }); } }, "다음")));
  }

  // 화면에서 고치는 작업본. 저장 전까지 서버에 보내지 않는다.
  function defDraft(detail) {
    const drafts = state.defs.drafts;
    if (!drafts[detail.definitionId]) {
      drafts[detail.definitionId] = { revision: detail.revision, title: detail.title, sourceType: detail.sourceType || null, sourceRef: detail.sourceRef || null, items: JSON.parse(JSON.stringify(detail.items || [])), dirty: false };
    }
    return drafts[detail.definitionId];
  }

  // 서버 입력 모양(RdfDefinitionItem): add는 새 값, update는 tripleId와 새 값, remove·remove_all은 tripleId만.
  function itemPayload(item) {
    const value = { action: item.action };
    if (item.kind) value.kind = item.kind;
    if (item.action !== "add") value.tripleId = item.tripleId;
    if (item.action === "add" || item.action === "update") Object.assign(value, { subject: item.subject, predicate: item.predicate, object: item.object });
    return value;
  }

  function renderDefinitionDetail() {
    const defs = state.defs;
    // 목록으로: 정의서 상태에 맞는 "변경" 탭으로 돌아간다.
    const backTo = () => {
      const st = defs.detail && defs.detail.status;
      const back = state.changesReturn;
      if (back && st !== "drafting") { returnToChanges(back); return; }
      if (st === "review") goChangesTab("pending");
      else if (st === "approved" || st === "rejected") goChangesTab("done", st === "approved" ? "applied" : "rejected");
      else defNavigate({ id: null, openSeq: null });
    };
    const back = h("button", { class: "btn btn--ghost btn--sm", type: "button", dataset: { key: "def-back" }, onclick: backTo }, "← 변경 목록");
    if (defs.detailError && !defs.detail) {
      main.append(h("div", { class: "page-head" }, h("div", { class: "page-head__text" }, back, h("h1", { class: "page-title", text: "정의서 상세" }))));
      main.append(errorNotice(defs.detailError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadDefinitions }, "다시 시도")]));
      return;
    }
    const d = defs.detail;
    if (!d) {
      main.append(h("div", { class: "detail-skeleton", "aria-busy": "true", role: "status", "aria-label": "정의서 불러오는 중" },
        h("span", { class: "skeleton skeleton--title" }), h("span", { class: "skeleton skeleton--line" }), h("div", { class: "table-box table-box--fill" })));
      return;
    }
    const drafting = d.status === "drafting";
    const draft = drafting ? defDraft(d) : null;
    const items = draft ? draft.items : d.items || [];
    const index = snapshotIndex(defs.snapshot);
    const reviewBlocked = drafting && (draft.dirty || defs.saving || !items.length);
    const reviewTip = !drafting ? "" : draft.dirty ? "저장하지 않은 변경이 있습니다. 먼저 저장하세요" : !items.length ? "항목이 없습니다. 항목을 추가하세요" : "항목 전체를 검토 대기에 올립니다. 이후에는 수정할 수 없습니다";
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, back,
        h("h1", { class: "page-title" }, h("span", { class: "cq-title", text: draft ? draft.title : d.title }), defBadge(d.status), draft && draft.dirty ? badge("저장 안 함", "warn", "alert") : null)),
      h("div", { class: "toolbar" },
        iconButton({ icon: "refresh", label: "정의서 새로고침", disabled: defs.detailLoading, onClick: loadDefinitions }),
        iconButton({ icon: "clock", label: "정의서 이력", tip: "정의서 이력(변경 번호별 스냅샷)", key: "def-revisions", onClick: () => openDefinitionRevisions(d) }),
        drafting ? h("button", { class: "btn btn--secondary", type: "button", dataset: { key: "def-edit-head" }, onclick: () => openDefHeadDialog(d, draft) }, icon("pencil"), "제목·출처") : null,
        drafting ? h("button", { class: "btn btn--secondary", type: "button", dataset: { key: "def-save" }, "aria-disabled": draft.dirty && !defs.saving ? "false" : "true", "aria-busy": defs.saving ? "true" : null,
          "data-tip": defs.saving ? "저장 중입니다" : draft.dirty ? "항목 전체를 저장합니다" : "바뀐 내용이 없습니다", onclick: () => { if (draft.dirty && !defs.saving) saveDefinition(d, draft); } }, icon("check"), defs.saving ? "저장 중…" : "저장") : null,
        drafting ? h("button", { class: "btn btn--primary", type: "button", dataset: { key: "def-review", tip: reviewTip }, "aria-disabled": !draft.dirty && !defs.saving && items.length ? "false" : "true",
          onclick: () => { if (!draft.dirty && !defs.saving && items.length) openDefinitionReview(d); } }, icon("play"), "검토 요청") : null)));
    // 머리: 상태 배지는 제목 옆 한 번, 그 아래 한 줄 메타 정보. 그래프 버전·ID 같은 값은 "자세히"로 접는다.
    main.append(h("p", { class: "page-meta" }, "변경 번호 r" + d.revision + " · 출처 " + defSourceText(draft ? draft.sourceType : d.sourceType, draft ? draft.sourceRef : d.sourceRef)
      + " · 작성 " + actorLabel(d.createUserId) + " · 갱신 " + formatTime(d.updatedAt || d.createdAt, true)));
    if (drafting && reviewBlocked) main.append(h("p", { class: "section__hint review-blocked", role: "status", text: "검토 요청을 할 수 없습니다: " + reviewTip }));
    if (defs.detailError) main.append(errorNotice(defs.detailError));
    if (defs.notice) main.append(defs.notice);
    // 정의서 반영 변경은 이 상세가 곧 변경 화면이므로 ID만 보인다.
    const changeLink = d.changeId ? h("span", { class: "mono", dataset: { key: "def-change" }, text: d.changeId }) : "–";
    main.append(h("details", { class: "raw-details def-more" }, h("summary", { text: "자세히(그래프 버전·ID)" }),
      h("dl", { class: "summary summary--compact" },
        h("div", { class: "summary__item" }, h("dt", { text: "변경 ID" }), h("dd", null, changeLink)),
        kv("기준 그래프 버전", d.baseGraphVersion, true),
        kv("반영 그래프 버전", d.appliedGraphVersion, true),
        kv("정의서 ID", d.definitionId, true))));
    const extra = defs.extras[d.definitionId] || {};
    if (d.copiedFrom) {
      const origin = extra.origin;
      main.append(notice("info", "반려된 정의서를 복제해 다시 쓰는 중입니다",
        origin ? ["원본: " + origin.title, origin.reason ? h("div", { class: "notice__reason" }, h("span", { class: "muted", text: "원본 반려 사유" }), mdView(origin.reason)) : null] : "원본 정의서 " + shortId(d.copiedFrom),
        h("div", { class: "notice__actions" }, h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-origin" }, onclick: () => openDefinitionById(d.copiedFrom) }, "원본 정의서 열기"))));
    }
    const notLinkedSeq = drafting ? unlinkedRemoveItems(d, draft, index) : [];
    if (notLinkedSeq.length) main.append(notice("warn", "삭제 항목 " + notLinkedSeq.join(", ") + "번은 이 정의서 출처가 아닌 행입니다", NOT_LINKED + ". 다른 사람의 정의서를 복제했다면 출처(작성자)가 바뀌어 생깁니다."));
    if (d.status === "review") main.append(notice("info", "검토 대기 중입니다", "아래 항목을 확인하고 이 화면 맨 아래 \"검토 결정\"에서 승인·반려합니다. 승인되면 항목이 한 번에 반영됩니다."));
    // 반려 사유는 연결된 변경의 결정 기록(decision.reason)에서 읽는다.
    if (d.status === "rejected") main.append(notice("warn", "반려되었습니다", ["반영되지 않았습니다. 다시 반영하려면 복제해서 다시 작성하세요.", extra.reason ? h("div", { class: "notice__reason" }, h("span", { class: "muted", text: "반려 사유" }), mdView(extra.reason)) : null],
      h("div", null,
        (d.copies || []).length ? h("ul", { class: "plain-list" }, ...(d.copies || []).map((c) => h("li", null, h("button", { class: "link-btn", type: "button", dataset: { key: "def-copy-" + c.definitionId }, onclick: () => openDefinitionById(c.definitionId) }, "복제본: " + c.title)))) : null,
        h("div", { class: "notice__actions" },
          h("button", { class: "btn btn--primary btn--sm", type: "button", dataset: { key: "def-clone" }, onclick: (event) => cloneDefinition(d, event.currentTarget) }, icon("copy"), "복제해서 다시 작성")))));
    if (!defs.snapshot || !index.size) main.append(h("p", { class: "section__hint", text: "현재 그래프 응답에 행 ID가 없어 수정·삭제 대상의 현재 값을 보여 줄 수 없습니다. 대상 행 값은 행 이력에서 확인하세요." }));
    main.append(h("div", { class: "section-head" },
      h("h2", { class: "section__title", text: "항목 " + items.length + "건" }),
      drafting ? h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-item-add" }, onclick: () => openDefItemDialog(null) }, icon("plus"), "항목 추가") : null));
    main.append(defItemsTable(items, {
      index, openSeq: defs.openSeq, editable: drafting, deleted: extra.deleted,
      onToggle: (seq) => { defs.openSeq = defs.openSeq === seq ? null : seq; writeUrl(false); renderMain(); },
      onEdit: (i) => openDefItemDialog(i),
      onDelete: (i) => confirmDeleteDefItem(i),
    }));
    const declared = items.filter((item) => item.action === "add" && item.predicate === RDF_TYPE);
    if (declared.length) main.append(similarVocabulary(declared));
    if (d.status === "review") main.append(definitionDecision(d, extra));
  }

  // 검토 대기 정의서의 승인·반려(기존 변경 결정 API, 사유 필수, 확인 한 번). 정의서 상세에서 끝낸다.
  function definitionDecision(d, extra) {
    const section = h("section", { class: "section def-decision", "aria-labelledby": "def-decision-title" }, h("h2", { class: "section__title", id: "def-decision-title", text: "검토 결정" }));
    const change = extra.change;
    if (extra.changeError) { section.append(errorNotice(extra.changeError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => loadDefinitionExtras(d) }, "다시 조회")])); return section; }
    if (!change) { section.append(h("p", { class: "section__hint", text: d.changeId ? "검토 정보를 불러오는 중…" : "연결된 변경이 없습니다." })); return section; }
    if (change.status !== "pending") { section.append(h("p", { class: "section__hint", text: "이미 " + changeStatus(change.status) + " 변경입니다. 새로고침하세요." })); return section; }
    const preview = change.preview || {};
    if (preview.changesInferenceRules) section.append(notice("danger", "정의 변경", "추론 규칙이 바뀝니다. 정의 항목을 꼭 확인하세요."));
    if (state.health && state.health.authEnabled === false && state.health.rdfApprovalMode === "manual") section.append(notice("warn", "승인자 신원이 보장되지 않습니다", "인증이 꺼져 있어 누가 결정했는지 검증되지 않습니다."));
    section.append(h("p", { class: "section__hint", text: "검토 요청 때 변경 번호 r" + orDash(preview.definitionRevision) + " · 그래프 버전 " + orDash(preview.currentGraphVersion) + ". 승인하면 항목 전체가 한 번에 반영되고 하나라도 실패하면 아무것도 반영되지 않습니다." }));
    const action = h("select", { class: "select", id: "def-decision-action" }, h("option", { value: "", text: "결정을 선택하세요" }), h("option", { value: "apply", text: "승인 후 반영" }), h("option", { value: "reject", text: "반려" }));
    const reason = h("textarea", { class: "textarea", id: "def-decision-reason", rows: "3", maxlength: "2000" });
    // 상세를 다시 그려도(보조 정보 도착·새로고침) 입력한 결정·사유가 남게 extra에 둔다.
    action.value = extra.decisionAction || "";
    reason.value = extra.decisionReason || "";
    action.addEventListener("change", () => { extra.decisionAction = action.value; });
    reason.addEventListener("input", () => { extra.decisionReason = reason.value; });
    const slot = h("div", { class: "dialog__error" });
    const submit = h("button", { class: "btn btn--primary", type: "button", dataset: { key: "def-decide" } }, "검토 결정 제출");
    extra.requestId = extra.requestId || createRequestId();
    submit.addEventListener("click", () => {
      if (submit.getAttribute("aria-busy") === "true") return;
      slot.replaceChildren();
      if (!action.value) return void invalid(slot, "결정을 선택하세요", action);
      if (!reason.value.trim()) return void invalid(slot, "검토 사유를 입력하세요", reason);
      confirmDecision(action.value === "apply", "정의서 반영 · " + d.title, reason.value.trim(), async () => {
        submit.setAttribute("aria-busy", "true");
        try {
          const result = await api.changeDecide(change.changeId, action.value, { requestId: extra.requestId, digest: change.digest, reason: reason.value.trim() });
          const checked = await api.changeRead(change.changeId);
          if (checked.status !== result.status) throw new Error("결정 상태 재확인에 실패했습니다. 새로고침하세요.");
          extra.decisionAction = extra.decisionReason = "";
          toast("ok", changeStatus(checked.status));
          if (result.status === "applied") await api.rdfSnapshot().catch(() => null);
          loadPendingCount();
          loadDefinitions();
        } catch (error) {
          slot.replaceChildren(errorNotice(error));
        } finally {
          submit.removeAttribute("aria-busy");
        }
      });
    });
    section.append(h("div", { class: "form-grid form-grid--2" }, field("결정", action, null, "def-decision-action", true, true), field("검토 사유", reason, null, "def-decision-reason", true, true)),
      slot, h("div", { class: "toolbar" }, submit));
    return section;
  }

  // 항목 표. openSeq가 같은 순번의 항목은 펼쳐서 전체 값·대상 행을 보여 준다(주소에 남는다).
  function defItemsTable(items, { index, openSeq, editable, onToggle, onEdit, onDelete, deleted } = {}) {
    const rows = index || new Map();
    const body = h("tbody");
    // 작업 열 폭은 행에 놓일 아이콘 수(펼치기·이력·편집·삭제)로 정하고, 아이콘이 없으면 열을 두지 않는다.
    const iconCount = (onToggle ? 1 : 0) + (items.some((item) => item.tripleId) ? 1 : 0) + (editable ? 2 : 0);
    const columns = iconCount ? 8 : 7;
    if (!items.length) body.append(emptyRow(columns, editable ? "항목이 없습니다. 항목 추가로 시작하세요." : "항목 없음"));
    items.forEach((item, i) => {
      const seq = i + 1;
      const target = item.tripleId ? rows.get(item.tripleId) : null;
      const content = item.action === "add" || item.action === "update" ? item : target;
      const open = openSeq === seq;
      const show = (value, isObject) => (isObject && value.type !== "iri" ? h("span", { text: objectText(value) }) : uriNode(isObject ? value.value : termValue(value)));
      const cell = (value, isObject, key) => {
        if (!content) return h("td", { class: "muted", text: item.action === "add" ? "–" : "(현재 값 모름)" });
        const text = isObject ? objectText(value) : termValue(value);
        // 수정 항목은 대상 행의 현재 값을 알면 바뀌는 칸에 "이전 → 새" 값을 함께 보인다.
        const before = item.action === "update" && target ? target[key] : null;
        const prev = before ? (isObject ? objectText(before) : termValue(before)) : null;
        if (prev !== null && prev !== text) {
          return h("td", { title: "이전 " + prev + " → 새 " + text, class: "cell-wrap" },
            h("span", { class: "cell-desc" }, "이전 ", show(before, isObject)), h("span", { class: "cell-new" }, "→ 새 ", show(value, isObject)));
        }
        return h("td", { title: text, class: "cell-wrap" + (content === target ? " muted" : "") }, show(value, isObject));
      };
      const toggle = onToggle ? iconButton({ icon: "info", label: seq + "번 항목 " + (open ? "접기" : "펼치기"), tip: open ? "접기" : "전체 값 펼치기", key: "def-item-open-" + seq, on: open, onClick: () => onToggle(seq) }) : null;
      if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
      const actions = h("div", { class: "cell-actions" },
        toggle,
        item.tripleId ? iconButton({ icon: "clock", label: seq + "번 항목 대상 행 이력", tip: "대상 행 이력", key: "def-item-hist-" + seq, onClick: () => openTripleHistory(item.tripleId) }) : null,
        editable ? iconButton({ icon: "pencil", label: seq + "번 항목 편집", key: "def-item-edit-" + seq, onClick: () => onEdit(i) }) : null,
        editable ? iconButton({ icon: "trash", label: seq + "번 항목 삭제", tip: "항목 삭제(저장해야 반영)", danger: true, key: "def-item-del-" + seq, onClick: () => onDelete(i) }) : null);
      body.append(h("tr", { class: open ? "is-selected" : "" },
        tdText(String(seq), "num"),
        h("td", null, badge(DEF_ACTION_LABEL[item.action] || item.action, DEF_ACTION_BADGE[item.action]), isMetadataRow(target) && item.action !== "add" ? h("span", { class: "cell-desc", text: "메타데이터 자동 행" }) : null),
        // 대상 행은 UUID 대신 사실 요약(주어 · 술어 끝부분)으로 보이고 행 ID는 설명에 둔다.
        h("td", { class: "cell-wrap", title: item.tripleId ? "행 ID " + item.tripleId : "" }, !item.tripleId ? (restoredId(item, deleted) ? "삭제된 행 되살림(행 ID " + shortId(restoredId(item, deleted)) + "…)" : "새 행") : target ? iriName(termValue(target.subject)) + " · " + iriName(termValue(target.predicate)) : h("span", { class: "cell-code", text: shortId(item.tripleId) + "…" })),
        cell(content && content.subject, false, "subject"),
        cell(content && content.predicate, false, "predicate"),
        cell(content && content.object, true, "object"),
        tdText(item.kind === "vocabulary" ? "정의" : item.kind === "data" ? "사실" : "자동"),
        iconCount ? h("td", { class: "col-actions" }, actions) : null));
      if (open) {
        body.append(h("tr", null, h("td", { colspan: String(columns) }, h("div", { class: "vocab-detail" },
          isMetadataRow(target) && item.action !== "add" ? notice("warn", "메타데이터 자동 행입니다", item.action === "remove_all" ? "원본 없음(메타데이터가 삭제된) 자동 행만 모든 출처 떼기로 지울 수 있습니다. 원본이 있으면 서버가 거절합니다: " + METADATA_READONLY : METADATA_READONLY + " (검토 요청 때 서버가 거절합니다)") : null,
          item.action === "update" && target ? h("p", { class: "muted mono", text: "이전 값: " + termValue(target.subject) + "  " + termValue(target.predicate) + "  " + objectText(target.object) }) : null,
          content ? h("p", { class: "mono", text: (item.action === "update" ? "새 값: " : item.action === "add" ? "" : "대상 값: ") + termValue(content.subject) + "  " + termValue(content.predicate) + "  " + objectText(content.object) }) : h("p", { class: "muted", text: "대상 행의 현재 값은 행 이력에서 확인하세요." }),
          h("p", { class: "muted", text: "대상 행 ID: " + (item.tripleId || "새 행") + (item.baseHash ? " · 작성 시점 해시 " + item.baseHash.slice(0, 12) + "…(작성 뒤 대상 행이 바뀌었는지 서버가 확인하는 값)" : "") }),
          target ? sourceTypeBadges(target) : null))));
      }
    });
    return h("div", { class: "table-box", tabindex: "0", "aria-label": "정의서 항목 표" }, h("table", { class: "table table--wide table--def-items" },
      colgroup(["44px", "112px", "88px", "auto", "auto", "auto", "52px"].concat(iconCount ? [iconCount * 30 + 24 + "px"] : [])),
      h("thead", null, h("tr", null, th("순번", "num"), th("동작"), thTip("대상 행", "수정·삭제하는 기존 행(주어 · 술어 끝부분). 행 ID는 설명에 있습니다"), th("주어"), th("술어"), th("목적어"),
        thTip("분류", "사실(data): 일반 데이터 사실 · 정의(vocabulary): 클래스·관계 정의로 추론 규칙에 영향 · 자동: 서버가 대상 행에 맞춰 정함"),
        iconCount ? h("th", { scope: "col", class: "num col-actions" }, h("span", { class: "visually-hidden", text: "작업" })) : null)), body));
  }

  function markDraft(draft) {
    draft.dirty = true;
    state.defs.notice = null;
    state.defs.detailError = null;
    renderMain();
  }

  function confirmDeleteDefItem(i) {
    const draft = defDraft(state.defs.detail);
    const item = draft.items[i];
    openDialog({ title: "항목 삭제", danger: true, submitLabel: "삭제",
      body: h("p", { text: (i + 1) + "번 항목(" + (DEF_ACTION_LABEL[item.action] || item.action) + ")을 작업본에서 뺍니다. 저장해야 서버에 반영됩니다." }),
      onSubmit: () => { draft.items.splice(i, 1); if (state.defs.openSeq && state.defs.openSeq > draft.items.length) state.defs.openSeq = null; markDraft(draft); } });
  }

  function openDefHeadDialog(d, draft) {
    const title = h("input", { class: "input", id: "def-head-title", value: draft.title, maxlength: "200" });
    const current = draft.sourceType && draft.sourceType !== "manual" ? draft.sourceType : "";
    const { type, ref, fields } = sourceFields("def-head", current, current ? draft.sourceRef : "");
    openDialog({ title: "제목·출처", submitLabel: "작업본에 적용",
      body: h("div", { class: "form-grid form-grid--2" }, field("제목", title, null, "def-head-title", true, true), fields),
      onSubmit: (slot) => {
        const problem = defHeadProblem(title, type, ref);
        if (problem) return invalid(slot, problem[0], problem[1]);
        Object.assign(draft, { title: title.value.trim(), sourceType: type.value || null, sourceRef: type.value ? ref.value.trim() : null });
        markDraft(draft);
      } });
  }

  function defHeadProblem(title, type, ref) {
    if (!title.value.trim()) return ["제목을 입력하세요", title];
    if (!type.value) return null; // manual: 식별자 없이 작성자로 기록
    if (!ref.value.trim()) return ["출처 종류를 고르면 식별자도 입력하세요", ref];
    if (/\s/.test(ref.value.trim())) return ["출처 식별자에는 공백을 쓸 수 없습니다", ref];
    return null;
  }

  // 출처 종류·식별자 입력. manual(기본)을 고르면 식별자 칸을 숨기고 "작성자로 기록"을 안내한다.
  function sourceFields(prefix, typeValue, refValue) {
    const type = h("select", { class: "select", id: prefix + "-source-type" }, ...DEF_SOURCE_TYPES.map(([id, label]) => h("option", { value: id, text: label, selected: typeValue === id })));
    const ref = h("input", { class: "input mono", id: prefix + "-source-ref", value: refValue || "", maxlength: "400" });
    const refField = field("출처 식별자", ref, "세션·스킬·문서 출처 ID. 공백 없이 씁니다.", prefix + "-source-ref");
    const typeHelp = h("span", { class: "field__help" });
    const sync = () => {
      refField.hidden = !type.value;
      typeHelp.textContent = type.value ? "에이전트·문서가 만든 근거를 남깁니다." : "승인 때 서버가 작성자(로그인 사용자)를 manual 출처로 기록합니다. 다른 사용자를 지정할 수 없습니다.";
    };
    type.addEventListener("change", sync);
    sync();
    return { type, ref, fields: [field("출처 종류", type, typeHelp, prefix + "-source-type"), refField] };
  }

  async function saveDefinition(d, draft) {
    const defs = state.defs;
    if (defs.saving) return;
    const payload = { expectedRevision: draft.revision, title: draft.title, sourceType: draft.sourceType, sourceRef: draft.sourceRef, items: draft.items.map(itemPayload) };
    const sent = JSON.stringify(payload);
    defs.saving = true;
    renderMain();
    try {
      const saved = await api.rdfDefinitionSave(d.definitionId, payload);
      const current = defs.drafts[d.definitionId];
      // 저장 중에 더 고친 내용은 남기고 기준 변경 번호만 올린다.
      if (current && JSON.stringify({ ...payload, items: current.items.map(itemPayload), title: current.title, sourceType: current.sourceType, sourceRef: current.sourceRef }) !== sent) current.revision = saved.revision;
      else delete defs.drafts[d.definitionId];
      if (defs.id !== d.definitionId) return;
      defs.detail = saved;
      defs.detailError = null;
      toast("ok", "저장됨 r" + saved.revision);
    } catch (error) {
      // 입력(작업본)은 그대로 두고 오류만 보여 준다. revision 충돌이면 최신 상태 다시 불러오기를 안내한다.
      if (defs.id === d.definitionId) defs.detailError = error;
    } finally {
      defs.saving = false;
    }
    if (state.page === "definitions") renderMain();
  }

  function openDefinitionReview(d) {
    const requestId = createRequestId();
    openDialog({ title: "검토 요청", submitLabel: "검토 요청",
      body: h("div", null,
        h("p", { text: "항목 " + (d.items || []).length + "건을 검토 대기에 올립니다. 검토 요청 뒤에는 이 정의서를 고칠 수 없고, 승인되면 한 번에 반영됩니다." }),
        state.health && state.health.rdfApprovalMode === "immediate" ? notice("warn", "바로 반영 모드입니다", "서버가 즉시 반영(immediate)으로 설정되어 검토 요청과 함께 반영될 수 있습니다.") : null),
      onSubmit: async () => {
        // 즉시 반영이 실패해도 서버는 정의서를 검토 요청 상태로 남길 수 있으므로 실패 때도 다시 읽는다.
        const result = await api.rdfDefinitionReview(d.definitionId, { requestId, expectedRevision: d.revision }).catch((error) => { loadDefinitions(); throw error; });
        // 검토 대기는 다시 읽은 상세의 "검토 대기 중입니다" 알림 하나로 안내한다(변경 ID·이동 포함).
        const applied = String(result.status || "").toLowerCase() === "applied";
        state.defs.notice = applied ? notice("ok", "반영되었습니다", "바로 반영됨 · 그래프 버전 " + ((result.result || {}).graphVersion || "–")) : null;
        loadDefinitions();
        loadPendingCount();
      } });
  }

  // 작성 중 정의서의 삭제 항목 중 대상 행에 이 정의서 출처가 없는 것(서버가 승인 때 RDF_SOURCE_LINK_CONFLICT로 거절).
  function unlinkedRemoveItems(d, draft, index) {
    const own = defSourceId(draft.sourceType, draft.sourceRef, d.createUserId);
    if (!own) return [];
    return draft.items.map((item, i) => {
      const row = item.action === "remove" ? index.get(item.tripleId) : null;
      return row && !(row.sources || []).some((s) => s.sourceId === own) ? i + 1 : null;
    }).filter(Boolean);
  }

  // 같은 내용의 삭제된 행이 있으면 그 행 ID(추가 항목이 승인되면 그 행이 되살아난다).
  const contentKey = (s, p, o) => JSON.stringify([termValue(s), termValue(p), objectText(o)]);
  function restoredId(item, deleted) {
    if (!deleted || item.action !== "add") return null;
    return deleted.get(contentKey(item.subject, item.predicate, item.object)) || null;
  }

  // 상세 보조 정보: 반려 사유(연결된 변경의 결정), 복제 원본 제목·반려 사유, 되살림 표시용 삭제된 행.
  async function loadDefinitionExtras(d) {
    const reasonOf = (changeId) => (changeId ? api.changeRead(changeId).then((c) => (c.decision && c.decision.reason) || null).catch(() => null) : Promise.resolve(null));
    // 다시 읽어도 입력 중인 검토 결정(결정·사유·요청 ID)은 이어 쓴다.
    const before = state.defs.extras[d.definitionId] || {};
    const extra = { decisionAction: before.decisionAction, decisionReason: before.decisionReason, requestId: before.requestId };
    const jobs = [];
    if (d.status === "rejected") jobs.push(reasonOf(d.changeId).then((reason) => { extra.reason = reason; }));
    if (d.status === "review" && d.changeId) jobs.push(api.changeRead(d.changeId).then((c) => { extra.change = c; }).catch((error) => { extra.changeError = error; }));
    if (d.copiedFrom) jobs.push(api.rdfDefinition(d.copiedFrom).then(async (o) => { extra.origin = { title: o.title, reason: o.status === "rejected" ? await reasonOf(o.changeId) : null }; }).catch(() => {}));
    if (d.status === "drafting" || d.status === "review") jobs.push(api.rdfDeletedTriples(0).then((page) => {
      extra.deleted = new Map((page.items || []).map((row) => [contentKey(row.subject, row.predicate, row.object), row.tripleId]));
    }).catch(() => {}));
    await Promise.all(jobs);
    // 읽는 동안 사용자가 결정·사유를 더 입력했으면 그 최신 값을 쓴다.
    const latest = state.defs.extras[d.definitionId] || {};
    for (const key of ["decisionAction", "decisionReason", "requestId"]) if (key in latest) extra[key] = latest[key];
    state.defs.extras[d.definitionId] = extra;
    if (state.page === "definitions" && state.defs.id === d.definitionId) renderMain();
  }

  // 반려된 정의서의 제목·출처·항목을 복사해 새 작성 중 정의서를 만든다.
  async function cloneDefinition(d, button) {
    if (button.getAttribute("aria-busy") === "true") return;
    button.setAttribute("aria-busy", "true");
    try {
      const own = !d.sourceType || d.sourceType === "manual";
      const created = await api.rdfDefinitionCreate({ title: (d.title + " (다시 작성)").slice(0, 200), ...(own ? {} : { sourceType: d.sourceType, sourceRef: d.sourceRef }), items: (d.items || []).map(itemPayload), copiedFrom: d.definitionId });
      toast("ok", "복제한 정의서를 만들었습니다");
      state.defs.detail = created;
      defNavigate({ id: created.definitionId, status: "", offset: 0, openSeq: null });
    } catch (error) {
      state.defs.notice = errorNotice(error);
      renderMain();
    } finally {
      button.removeAttribute("aria-busy");
    }
  }

  const changeDefinitionId = (value) => (value.preview || {}).definitionId || (value.arguments || {}).definitionId || value.targetId;

  // 변경 한 건으로 간다: 정의서 반영이면 그 정의서 상세, 아니면 "변경" 화면에서 변경 상세를 연다.
  async function goToChange(changeId) {
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    let value = null;
    try { value = await api.changeRead(changeId); } catch (error) { toast("danger", describeError(error).title); return; }
    if (value.operation === "rdf_definition_apply") { openDefinitionById(changeDefinitionId(value)); return; }
    goChangesTab(value.status === "pending" ? "pending" : "done", value.status === "pending" ? null : value.status);
    openChange(changeId);
  }

  // 변경 상세를 열고 주소에 남긴다(뒤로/앞으로·새로고침 복원). 닫으면 주소에서 뺀다.
  function openChange(changeId) {
    state.openChangeId = changeId;
    writeUrl(false);
    openRemoteDetail(false, changeId);
  }

  // 새 정의서. preset: { title, items, note, editor } — editor가 있으면 만든 뒤 그 값으로 항목 추가 창을 연다.
  function openDefinitionCreate(preset = {}) {
    const title = h("input", { class: "input", id: "def-new-title", value: preset.title || "", maxlength: "200" });
    const { type, ref, fields } = sourceFields("def-new", "", "");
    const items = preset.items || [];
    openDialog({ title: "새 정의서", wide: items.length > 0, submitLabel: "만들기",
      body: h("div", null,
        preset.note ? notice("info", preset.note[0], preset.note[1]) : null,
        h("div", { class: "form-grid form-grid--2" }, field("제목", title, null, "def-new-title", true, true), fields),
        items.length ? h("section", { class: "section" }, h("h3", { class: "section__title", text: "미리 채운 항목 " + items.length + "건" }), defItemsTable(items, { index: snapshotIndex(preset.snapshot) })) : null),
      onSubmit: async (slot) => {
        const problem = defHeadProblem(title, type, ref);
        if (problem) return invalid(slot, problem[0], problem[1]);
        const created = await api.rdfDefinitionCreate({ title: title.value.trim(), ...(type.value ? { sourceType: type.value, sourceRef: ref.value.trim() } : {}), items: items.map(itemPayload) });
        toast("ok", "정의서를 만들었습니다");
        state.defs.pendingEditor = preset.editor || null;
        state.defs.detail = created;
        if (state.page !== "definitions") { state.page = "definitions"; state.selectedId = null; }
        defNavigate({ id: created.definitionId, status: "", offset: 0, openSeq: null });
      } });
  }

  // 항목 추가·편집. index가 null이면 추가. preset: { action, tripleId, subject } 미리 채울 값.
  function openDefItemDialog(index, preset = {}) {
    const detail = state.defs.detail;
    const draft = defDraft(detail);
    const old = index === null ? Object.assign({ action: "add" }, preset) : draft.items[index];
    const rows = snapshotIndex(state.defs.snapshot);
    // "삭제"(remove)는 이 정의서 출처의 연결만 뗀다. 대상 행에 이 출처가 없으면 서버가 승인 때 RDF_SOURCE_LINK_CONFLICT로 거절한다.
    // 출처 ID를 알 수 없거나(작성자 미상) 대상 행을 응답에서 못 찾으면 서버에 맡긴다.
    const ownSource = defSourceId(draft.sourceType, draft.sourceRef, detail.createUserId);
    const notLinked = (row) => !!row && !!ownSource && !(row.sources || []).some((s) => s.sourceId === ownSource);
    const action = h("select", { class: "select", id: "def-item-action" }, ...DEF_ACTIONS.map(([id, label]) => h("option", { value: id, text: label, selected: old.action === id })));
    const kind = h("select", { class: "select", id: "def-item-kind" }, h("option", { value: "", text: "자동 (추가는 사실, 수정·삭제는 대상 행 분류)" }), h("option", { value: "data", text: "사실 (data)", selected: old.kind === "data" }), h("option", { value: "vocabulary", text: "정의 (vocabulary · 추론 규칙 변경)", selected: old.kind === "vocabulary" }));
    const tripleId = h("input", { class: "input mono", id: "def-item-triple", value: old.tripleId || "", placeholder: "00000000-0000-0000-0000-000000000000", maxlength: "36" });
    const targetInfo = h("div", { class: "field__help" });
    const subject = h("input", { class: "input mono", id: "def-item-subject", "aria-required": "true", value: termValue(old.subject) || "", placeholder: "https://… 전체 IRI" });
    const predicate = h("input", { class: "input mono", id: "def-item-predicate", "aria-required": "true", value: termValue(old.predicate) || "", placeholder: "https://… 전체 IRI" });
    const objectType = h("select", { class: "select", id: "def-item-object-type" }, h("option", { value: "iri", text: "주소 (IRI)", selected: !old.object || old.object.type === "iri" }), h("option", { value: "literal", text: "값 (문자열 + 자료형/언어)", selected: !!old.object && old.object.type === "literal" }));
    // 목적어: 주소(IRI)는 자동완성이 되는 한 줄 입력, 값은 여러 줄 입력. 보이는 칸 하나만 쓴다.
    const objectValue = h("textarea", { class: "textarea mono", id: "def-item-object", rows: "2", "aria-required": "true" });
    const objectIri = h("input", { class: "input mono", id: "def-item-object-iri", "aria-required": "true", placeholder: "https://… 전체 IRI" });
    objectValue.value = old.object && old.object.type !== "iri" ? old.object.value : "";
    objectIri.value = old.object && old.object.type === "iri" ? old.object.value : "";
    const objectInput = () => (objectType.value === "iri" ? objectIri : objectValue);
    const datatype = h("input", { class: "input mono", id: "def-item-datatype", value: (old.object && old.object.datatype) || XSD_STRING });
    const language = h("input", { class: "input mono", id: "def-item-language", value: (old.object && old.object.language) || "", placeholder: "ko" });
    const similar = h("div");
    const pick = h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-item-pick" }, onclick: () => openRowPicker((row) => {
      tripleId.value = row.tripleId;
      if (row.tripleId !== old.tripleId) kind.value = "";
      if (action.value === "update" && !subject.value && !predicate.value) fillContent(row);
      sync();
    }) }, icon("db"), "대상 행 고르기");
    const fillContent = (row) => {
      subject.value = termValue(row.subject);
      predicate.value = termValue(row.predicate);
      objectType.value = row.object.type;
      (row.object.type === "iri" ? objectIri : objectValue).value = row.object.value;
      datatype.value = row.object.datatype || XSD_STRING;
      language.value = row.object.language || "";
    };
    const targetField = field("대상 행 ID", h("div", { class: "cell-line" }, tripleId, pick), targetInfo, "def-item-triple", true);
    const suggestions = [subject, predicate, objectIri].map((input) => iriSuggest(input));
    const objectIriField = field("목적어", objectIri, "주소(IRI). 두 글자 이상 입력하면 기존 어휘를 제안합니다(Enter로는 제출하지 않음).", "def-item-object-iri", true, true);
    const objectValueField = field("목적어", objectValue, null, "def-item-object", true, true);
    const contentFields = h("div", { class: "form-grid form-grid--2" },
      field("주어", subject, "전체 IRI. 이름 없는 노드(blank node)는 쓸 수 없습니다.", "def-item-subject", true, true),
      field("술어", predicate, "전체 IRI. 서버가 테이블 매핑에 쓰는 구조 어휘(rr: R2RML 매핑, aip: 내부 매핑)는 쓸 수 없습니다.", "def-item-predicate", true, true),
      field("목적어 종류", objectType, null, "def-item-object-type"),
      objectIriField,
      objectValueField,
      field("자료형", datatype, "값일 때만. 언어가 있으면 rdf:langString입니다.", "def-item-datatype"),
      field("언어", language, "rdf:langString일 때만(예: ko).", "def-item-language"),
      suggestions);
    function sync() {
      const needsTarget = action.value !== "add";
      const needsContent = action.value === "add" || action.value === "update";
      targetField.hidden = !needsTarget;
      contentFields.hidden = !needsContent;
      datatype.disabled = objectType.value !== "literal";
      objectIriField.hidden = objectType.value !== "iri";
      objectValueField.hidden = objectType.value === "iri";
      language.disabled = objectType.value !== "literal" || datatype.value.trim() !== RDF_LANG_STRING;
      const id = tripleId.value.trim();
      const row = id ? rows.get(id) : null;
      const unlinked = action.value === "remove" && notLinked(row);
      targetInfo.replaceChildren(...(unlinked ? [notice("warn", "삭제로는 지워지지 않습니다", NOT_LINKED,
        h("div", { class: "notice__actions" }, h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "def-item-to-remove-all", dirty: "true" }, onclick: () => { action.value = "remove_all"; sync(); } }, "모든 출처 떼기로 바꾸기")))] : []), ...(row
        ? [h("span", { text: "현재 값: " + termValue(row.subject) + " " + termValue(row.predicate) + " " + objectText(row.object) + " · 출처 종류 " + sourceTypesOf(row).join(", ") })]
          .concat(isMetadataRow(row) ? [h("strong", { class: "field__error", role: "alert", text: " " + METADATA_READONLY })] : [])
        : [h("span", { text: id ? "현재 그래프 응답에서 이 행을 찾지 못했습니다(행 ID가 응답에 없거나 삭제된 행). 저장할 때 서버가 확인합니다." : "현재 그래프의 직접 사실을 고르거나 행 ID를 입력하세요." })]));
      const declares = needsContent && predicate.value.trim() === RDF_TYPE && subject.value.trim();
      similar.replaceChildren(...(declares ? [similarVocabulary([{ subject: subject.value.trim(), predicate: RDF_TYPE }])] : []));
    }
    // 목적어 종류를 바꾸면 입력한 값을 새 칸으로 옮긴다.
    objectType.addEventListener("change", () => { const to = objectInput(); const from = to === objectIri ? objectValue : objectIri; if (!to.value && from.value) to.value = from.value; });
    [action, objectType, datatype, tripleId].forEach((el) => el.addEventListener("change", sync));
    // 대상 행을 바꾸면 이전 행에 맞춰 채워진 분류를 자동으로 돌린다(분류 충돌 방지).
    tripleId.addEventListener("change", () => { if (tripleId.value.trim() !== (old.tripleId || "")) kind.value = ""; });
    tripleId.addEventListener("input", sync);
    predicate.addEventListener("change", sync);
    subject.addEventListener("change", sync);
    sync();
    openDialog({ title: index === null ? "항목 추가" : (index + 1) + "번 항목 편집", wide: true, submitLabel: index === null ? "작업본에 추가" : "작업본에 적용",
      body: h("div", { class: "form-grid form-grid--2" }, field("동작", action, "삭제는 이 정의서 출처의 연결만 뗍니다. 다른 출처가 붙인 사실을 지우려면 모든 출처 떼기를 고르세요.", "def-item-action"), field("분류", kind, null, "def-item-kind"), targetField, contentFields, h("div", { class: "field--wide" }, similar)),
      onSubmit: (slot) => {
        const item = { action: action.value };
        if (kind.value) item.kind = kind.value;
        if (action.value !== "add") {
          const id = tripleId.value.trim().toLowerCase();
          if (!UUID.test(id)) return invalid(slot, "대상 행 ID를 고르거나 UUID로 입력하세요", tripleId);
          // 행 고르기와 같은 규칙: 자동 행은 수정·삭제할 수 없다. 원본 없음 자동 행의 remove_all과 응답에 없는 행은 서버가 판단한다.
          if (action.value !== "remove_all" && isMetadataRow(rows.get(id))) return invalid(slot, METADATA_READONLY, tripleId);
          if (action.value === "remove" && notLinked(rows.get(id))) return invalid(slot, NOT_LINKED, action);
          item.tripleId = id;
        }
        if (action.value === "add" || action.value === "update") {
          if (!ABSOLUTE_IRI.test(subject.value.trim())) return invalid(slot, "주어는 전체 IRI여야 합니다", subject);
          if (!ABSOLUTE_IRI.test(predicate.value.trim())) return invalid(slot, "술어는 전체 IRI여야 합니다", predicate);
          if (!objectInput().value.length) return invalid(slot, "목적어를 입력하세요", objectInput());
          item.subject = subject.value.trim();
          item.predicate = predicate.value.trim();
          if (objectType.value === "iri") {
            if (!ABSOLUTE_IRI.test(objectIri.value.trim())) return invalid(slot, "목적어 주소는 전체 IRI여야 합니다", objectIri);
            item.object = { type: "iri", value: objectIri.value.trim() };
          } else {
            if (!ABSOLUTE_IRI.test(datatype.value.trim())) return invalid(slot, "자료형은 전체 IRI여야 합니다", datatype);
            item.object = { type: "literal", value: objectValue.value, datatype: datatype.value.trim() };
            if (datatype.value.trim() === RDF_LANG_STRING) {
              if (!/^[a-zA-Z]+(-[a-zA-Z0-9]+)*$/.test(language.value.trim())) return invalid(slot, "언어 태그를 입력하세요(예: ko)", language);
              item.object.language = language.value.trim().toLowerCase();
            }
          }
        }
        if (index === null) draft.items.push(item);
        else draft.items[index] = item;
        markDraft(draft);
      } });
  }

  // IRI 입력 자동완성: 기존 어휘 검색(디바운스)을 브라우저 기본 datalist로 보여 준다(키보드 탐색·보조 기술 지원).
  function iriSuggest(input) {
    const list = h("datalist", { id: input.id + "-list" });
    input.setAttribute("list", list.id);
    input.setAttribute("autocomplete", "off");
    let timer = null;
    let seq = 0;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const text = input.value.trim();
      // 전체 IRI를 붙여 넣었거나 너무 짧으면 검색하지 않는다.
      if (text.length < 2 || /\s/.test(text) || list.querySelector('option[value="' + CSS.escape(text) + '"]')) return;
      timer = setTimeout(async () => {
        const mine = ++seq;
        try {
          const page = await api.rdfVocabulary({ query: text, limit: 20 });
          if (mine !== seq) return;
          list.replaceChildren(...(page.terms || []).map((t) => h("option", { value: t.iri, label: (t.label || iriName(t.iri)) + " · " + (VOCAB_KIND_LABEL[t.kind] || t.kind) })));
        } catch (error) {
          if (mine === seq) list.replaceChildren();
        }
      }, 250);
    });
    return list;
  }

  // 대상 행 고르기: 트리플 목록(서버 페이징, 위치별 정확 일치)의 직접 사실에서 고른다. 메타데이터 자동 행·추론 행은 고를 수 없다.
  function openRowPicker(onPick) {
    let dialog = null;
    dialog = openDialog({ title: "대상 행 고르기", wide: "x", readOnly: true,
      body: h("div", null,
        h("p", { class: "section__hint", text: "주어·술어·목적어 값 전체로 좁혀 직접 사실을 고릅니다." }),
        tripleBrowser({ pick: (row) => { onPick(row); if (dialog) dialog.close(); } })) });
  }

  // 행 이력: 그래프 버전·동작·삭제 여부·출처·정의서/변경 ID·작업자·시각과 스냅샷 원문.
  async function openTripleHistory(tripleId) {
    const body = h("tbody");
    const more = h("button", { class: "btn btn--secondary btn--sm", type: "button", hidden: true }, "더 보기");
    const status = h("p", { class: "section__hint", text: "불러오는 중…" });
    const fact = h("p", { class: "mono history-fact" });
    let offset = 0;
    let previous = null;
    const titles = new Map();
    const load = async () => {
      more.setAttribute("aria-disabled", "true");
      try {
        const page = await api.rdfTripleHistory(tripleId, offset);
        // 이력은 오래된 것부터 오므로 지금까지 불러온 마지막 기록의 값을 대상 사실로 보인다.
        const last = (page.items || []).slice(-1)[0];
        if (last && last.snapshot && last.snapshot.subject) {
          const snap = last.snapshot;
          fact.textContent = "대상 사실: " + termValue(snap.subject) + "  " + termValue(snap.predicate) + "  " + objectText(snap.object);
        }
        (page.items || []).forEach((entry) => {
          const snap = entry.snapshot || {};
          // 스냅샷 원문은 표 아래 전체 폭 줄로 펼친다(좁은 칸에 JSON을 넣지 않는다).
          const snapRow = h("tr", { hidden: true }, h("td", { colspan: "8", class: "cell-wrap" }, snapshotView(snap)));
          const toggle = h("button", { class: "btn btn--ghost btn--sm", type: "button", "aria-expanded": "false", "aria-label": "그래프 버전 " + entry.graphVersion + " 스냅샷 펼치기",
            onclick: () => { snapRow.hidden = !snapRow.hidden; toggle.setAttribute("aria-expanded", String(!snapRow.hidden)); toggle.textContent = snapRow.hidden ? "펼치기" : "접기"; } }, "펼치기");
          const changed = previous ? snapshotDiff(previous, snap) : [];
          previous = snap;
          const diffRow = changed.length ? h("tr", { class: "history-diff" }, h("td", { colspan: "8", class: "cell-wrap" }, "직전 대비: " + changed.join(" · "))) : null;
          body.append(h("tr", null,
            tdText(entry.graphVersion, "num"),
            tdText(HIST_ACTION_LABEL[entry.action] || entry.action),
            tdText(snap.isDeleted ? "삭제됨" : "활성"),
            h("td", { class: "cell-wrap" }, (snap.sources || []).length ? h("ul", { class: "plain-list" }, ...(snap.sources || []).map((s) => h("li", { class: "mono", text: (s.type || "document") + " · " + s.sourceId }))) : h("span", { class: "muted", text: "없음" })),
            h("td", { class: "cell-wrap" },
              entry.definitionId ? h("button", { class: "link-btn", type: "button", title: entry.definitionId, dataset: { definitionTitle: entry.definitionId }, onclick: () => { document.querySelectorAll("dialog[open]").forEach((d) => d.close()); openDefinitionById(entry.definitionId); } }, "정의서 " + shortId(entry.definitionId)) : null,
              entry.changeId ? h("div", null, h("button", { class: "link-btn mono", type: "button", title: entry.changeId, onclick: () => goToChange(entry.changeId) }, "변경 " + shortId(entry.changeId))) : null,
              !entry.definitionId && !entry.changeId ? "–" : null),
            tdText(actorLabel(entry.createUserId)),
            tdText(formatTime(entry.createdAt, true), "cell-code cell-wrap"),
            h("td", null, toggle)));
          if (diffRow) body.append(diffRow);
          body.append(snapRow);
        });
        // 정의서 ID 옆에 제목을 보인다(읽을 수 있을 때만, 같은 정의서는 한 번만 읽음).
        body.querySelectorAll("[data-definition-title]").forEach(async (button) => {
          const id = button.dataset.definitionTitle;
          if (!titles.has(id)) titles.set(id, api.rdfDefinition(id).then((d) => d.title).catch(() => null));
          const title = await titles.get(id);
          if (title) button.textContent = "정의서 " + (title.length > 24 ? title.slice(0, 24) + "…" : title);
        });
        offset += (page.items || []).length;
        more.hidden = !page.hasMore;
        status.textContent = offset ? "변경 " + offset + "건" + (page.hasMore ? " (더 있음)" : "") : "이력이 없습니다(추론 행은 이력을 남기지 않습니다).";
      } catch (error) {
        status.replaceChildren(errorNotice(error));
      }
      more.setAttribute("aria-disabled", "false");
    };
    more.addEventListener("click", () => { if (more.getAttribute("aria-disabled") !== "true") load(); });
    openDialog({ title: "행 이력", wide: "x", readOnly: true,
      body: h("div", null,
        h("p", { class: "section__hint" }, "행 ID ", h("span", { class: "mono", text: tripleId })),
        fact,
        status,
        h("div", { class: "table-box", tabindex: "0", "aria-label": "행 이력 표" }, h("table", { class: "table table--wide table--history" },
          colgroup(["80px", "104px", "76px", "auto", "104px", "96px", "144px", "84px"]),
          h("thead", null, h("tr", null, th("그래프 버전", "num"), th("동작"), th("삭제 여부"), th("출처"), th("정의서·변경"), th("작업자"), th("시각(KST)"), th("스냅샷"))), body)),
        more) });
    load();
  }

  // 행 스냅샷을 사람이 읽는 라벨·값 목록으로. JSON 원문은 접어 둔다.
  function snapshotView(snap) {
    const sources = (snap.sources || []).map((s) => (SOURCE_TYPE_LABEL[s.type] || s.type || "문서") + " · " + s.sourceId).join(", ") || "없음";
    return h("div", { class: "vocab-detail" },
      h("dl", { class: "kv-list" },
        h("dt", { text: "주어" }), h("dd", { class: "mono", text: termValue(snap.subject) || "–" }),
        h("dt", { text: "술어" }), h("dd", { class: "mono", text: termValue(snap.predicate) || "–" }),
        h("dt", { text: "목적어" }), h("dd", { class: "mono", text: snap.object ? objectText(snap.object) : "–" }),
        h("dt", { text: "분류" }), h("dd", { text: ROW_KIND_LABEL[snap.kind] || snap.kind || "–" }),
        h("dt", { text: "상태" }), h("dd", { text: snap.isDeleted ? "삭제됨" : "활성" }),
        h("dt", { text: "출처" }), h("dd", { text: sources })),
      h("details", { class: "raw-details" }, h("summary", { text: "JSON 원문" }), h("pre", { class: "rdf-raw", text: JSON.stringify(snap, null, 2) })));
  }

  // 행 스냅샷 두 개의 바뀐 필드를 "필드: 전 → 후"로 요약한다.
  function snapshotDiff(before, after) {
    const sources = (snap) => (snap.sources || []).map((s) => (SOURCE_TYPE_LABEL[s.type] || s.type || "문서") + " " + s.sourceId);
    const out = [];
    [["주어", (x) => termValue(x.subject)], ["술어", (x) => termValue(x.predicate)], ["목적어", (x) => (x.object ? objectText(x.object) : "")],
      ["분류", (x) => ROW_KIND_LABEL[x.kind] || x.kind || ""], ["상태", (x) => (x.isDeleted ? "삭제됨" : "활성")]].forEach(([label, read]) => {
      const a = read(before);
      const b = read(after);
      if (a !== b) out.push(label + " " + (a || "없음") + " → " + (b || "없음"));
    });
    const was = sources(before);
    const now = sources(after);
    const added = now.filter((x) => !was.includes(x));
    const removed = was.filter((x) => !now.includes(x));
    if (added.length) out.push("출처 추가 " + added.join(", "));
    if (removed.length) out.push("출처 제거 " + removed.join(", "));
    return out;
  }

  function openDefinitionById(id, replace) {
    // 변경 목록에서 열면 돌아갈 때 같은 탭·작업 종류·페이지로 간다.
    state.changesReturn = state.page === "changes" ? { filter: { ...state.changesFilter, target: "" }, offset: state.collectionOffset } : null;
    if (state.page !== "definitions") { state.page = "definitions"; state.selectedId = null; }
    defNavigate({ id, openSeq: null }, replace);
  }

  // 정의서 이력: 저장·상태 전환마다 남은 정의서+항목 스냅샷.
  async function openDefinitionRevisions(d) {
    const list = h("div", null, h("p", { class: "section__hint", text: "불러오는 중…" }));
    openDialog({ title: "정의서 이력 · " + d.title, wide: true, readOnly: true, body: list });
    try {
      const page = await api.rdfDefinitionRevisions(d.definitionId);
      const items = page.items || [];
      list.replaceChildren(...(items.length ? items.map((rev, i) => {
        const snap = rev.snapshot || {};
        // 목록은 최신순이므로 다음 항목이 직전 변경 번호다.
        const older = items[i + 1] ? items[i + 1].snapshot || {} : null;
        const changed = older ? revisionDiff(older, snap) : [];
        return h("details", { class: "section raw-details" },
          h("summary", { text: "r" + rev.revision + " · " + (DEF_STATUS_LABEL[snap.status] || snap.status || "–") + " · 항목 " + (snap.items || []).length + "건 · " + actorLabel(rev.createUserId) + " · " + formatTime(rev.createdAt, true) + (changed.length ? " — " + changed.join(" · ") : "") }),
          h("p", { class: "muted", text: "제목: " + (snap.title || "–") + " · 출처: " + defSourceText(snap.sourceType, snap.sourceRef) + (snap.changeId ? " · 변경 " + shortId(snap.changeId) : "") }),
          defItemsTable(snap.items || [], { index: snapshotIndex(state.defs.snapshot) }),
          h("details", { class: "raw-details" }, h("summary", { text: "스냅샷 JSON 원문" }), h("pre", { class: "rdf-raw", text: JSON.stringify(snap, null, 2) })));
      }) : [h("p", { class: "muted", text: "이력이 없습니다." })]).concat(page.hasMore ? [h("p", { class: "section__hint", text: "최근 20건만 보여 줍니다." })] : []));
    } catch (error) {
      list.replaceChildren(errorNotice(error));
    }
  }

  // 정의서 스냅샷 두 개의 바뀐 점(상태·제목·출처·항목 수와 바뀐 순번)을 요약한다.
  function revisionDiff(before, after) {
    const out = [];
    const status = (x) => DEF_STATUS_LABEL[x.status] || x.status || "–";
    if (before.status !== after.status) out.push("상태 " + status(before) + " → " + status(after));
    if (before.title !== after.title) out.push("제목 " + (before.title || "–") + " → " + (after.title || "–"));
    const source = (x) => defSourceText(x.sourceType, x.sourceRef);
    if (source(before) !== source(after)) out.push("출처 " + source(before) + " → " + source(after));
    const a = before.items || [];
    const b = after.items || [];
    if (a.length !== b.length) out.push("항목 " + a.length + " → " + b.length + "건");
    const changedSeq = b.map((item, i) => (JSON.stringify(itemPayload(item)) !== JSON.stringify(a[i] ? itemPayload(a[i]) : null) ? i + 1 : null)).filter(Boolean);
    if (changedSeq.length && changedSeq.length <= 10) out.push("바뀐 항목 " + changedSeq.join(", ") + "번");
    else if (changedSeq.length) out.push("바뀐 항목 " + changedSeq.length + "건");
    return out;
  }

  // 원본 없음 출처 목록(어휘 화면·전체 트리플 원본 없음 보기 공용): 행 보기·다시 연결·지우기.
  function orphanList(refs) {
    return h("ul", { class: "plain-list orphan-list" }, ...refs.slice(0, 20).map((d) => h("li", null,
      h("span", { class: "orphan-list__head" }, h("span", { class: "mono", text: d.sourceRef || d.sourceId }),
        h("span", { text: (ORPHAN_KIND_LABEL[d.kind] || d.kind || "") + " · 행 " + d.tripleCount + "건" })),
      h("span", { class: "orphan-list__iris" }, ...(d.iris || []).slice(0, 2).map((iri) => uriNode(iri))),
      h("span", { class: "cell-actions" },
        iconButton({ icon: "eye", label: (d.sourceRef || d.sourceId) + " 행과 이력 보기", tip: "이 출처의 행과 행 이력 보기", key: "orphan-rows-" + d.sourceId, onClick: () => openSourceRows(d.sourceId) }),
        iconButton({ icon: "link", label: (d.sourceRef || d.sourceId) + " 다시 연결 정의서 시작", tip: "정의서로 다른 항목에 다시 연결", key: "orphan-relink-" + d.sourceId, onClick: () => startOrphanDefinition(d, "relink") }),
        iconButton({ icon: "trash", danger: true, label: (d.sourceRef || d.sourceId) + " 지우기 정의서 시작", tip: "정의서로 지우기(모든 출처 떼기) — 만들기 전에 항목을 확인합니다", key: "orphan-remove-" + d.sourceId, onClick: () => startOrphanDefinition(d, "remove") })))));
  }

  // 원본 없음 출처의 현재 행(GET /rdf/triples?sourceId=, 쪽 단위로 모두 읽되 상한 2,000행).
  async function sourceRows(sourceId) {
    const rows = [];
    let page = { hasMore: true, graphVersion: "" };
    while (page.hasMore && rows.length < 2000) {
      page = await api.rdfTriples({ sourceId, origin: "extracted", limit: 200, offset: rows.length });
      rows.push(...(page.items || []));
    }
    return { asserted: rows, graphVersion: page.graphVersion, truncated: page.hasMore };
  }

  // 원본 없음 → 정의서 시작. 지우기는 그 출처의 행을 remove_all 항목으로 미리 채우고, 다시 연결은 빈 정의서를 만든 뒤 주어를 채운 추가 창을 연다.
  async function startOrphanDefinition(ref, mode) {
    let snapshot = null;
    try {
      snapshot = await sourceRows(ref.sourceId);
    } catch (error) {
      toast("danger", describeError(error).title);
      return;
    }
    const rows = snapshot.asserted;
    if (mode === "relink") {
      openRelinkPicker(ref, snapshot);
      return;
    }
    const items = rows.filter((row) => row.tripleId).map((row) => ({ action: "remove_all", tripleId: row.tripleId }));
    openDefinitionCreate({ title: "원본 없음 정리: " + ref.sourceRef, items, snapshot,
      note: items.length
        ? ["모든 출처 떼기 " + items.length + "건" + (snapshot.truncated ? " (앞 2,000행만)" : ""), "원본 없음 자동 행을 지웁니다. 그 사이 원본 메타데이터가 다시 생기면 검토 요청 때 서버가 거절합니다(" + METADATA_READONLY + ")."]
        : ["행 ID를 찾지 못했습니다", "이 출처의 현재 행을 찾지 못해 항목을 미리 채우지 못했습니다. 만든 뒤 항목 추가에서 행 ID를 입력하세요."] });
  }

  // 다시 연결: 지금 메타데이터에 있는 같은 종류의 어휘(타입 클래스·속성 등)를 고르면 잇는 항목을 미리 채운 정의서를 시작한다.
  const RELINK_KIND = { type: "class", property: "property", link: "relation", datasource: "datasource" };
  const RELINK_PREDICATES = [["http://www.w3.org/2004/02/skos/core#closeMatch", "skos:closeMatch · 비슷한 개념"], ["http://www.w3.org/2000/01/rdf-schema#subClassOf", "rdfs:subClassOf · 하위 클래스"]];
  function openRelinkPicker(ref, snapshot) {
    const iris = ref.iris || [];
    const subject = h("select", { class: "select", id: "relink-subject" }, ...iris.map((value) => h("option", { value, text: value })));
    const search = h("input", { class: "input", id: "relink-query", type: "search", placeholder: "이름 또는 IRI 전체", autocomplete: "off" });
    const target = h("select", { class: "select", id: "relink-target", size: "8" });
    const predicate = h("select", { class: "select", id: "relink-predicate" }, ...RELINK_PREDICATES.map(([value, label]) => h("option", { value, text: label })));
    const status = h("span", { class: "field__help" });
    let seq = 0;
    let timer = null;
    const load = async () => {
      const mine = ++seq;
      status.textContent = "불러오는 중…";
      try {
        const page = await api.rdfVocabulary({ kind: RELINK_KIND[ref.kind] || "", query: search.value.trim(), limit: 50 });
        if (mine !== seq) return;
        // 원본 없음 주소 자신과 메타데이터 출처(table_*)가 아닌 어휘는 고르지 않는다(지금 메타데이터에 있는 항목만).
        const terms = (page.terms || []).filter((t) => !iris.includes(t.iri) && String(t.origin || "").startsWith("table_"));
        const keep = target.value;
        target.replaceChildren(...terms.map((t) => h("option", { value: t.iri, text: (t.label || iriName(t.iri)) + " · " + t.iri })));
        // 보이는 선택이 곧 값이 되게: 이전 선택을 유지하고, 없으면 첫 후보를 고른다.
        target.value = terms.some((t) => t.iri === keep) ? keep : terms.length ? terms[0].iri : "";
        status.textContent = terms.length ? "지금 메타데이터에 있는 " + (VOCAB_KIND_LABEL[RELINK_KIND[ref.kind]] || "어휘") + " " + terms.length + "건" + (page.termTotal > page.terms.length ? " (이름 또는 IRI 전체로 좁히세요)" : "") : "고를 수 있는 항목이 없습니다. 이름 또는 IRI 전체를 넣어 보세요.";
      } catch (error) {
        if (mine === seq) status.textContent = describeError(error).title;
      }
    };
    search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 250); });
    let chosen = null;
    const dialog = openDialog({ title: "다시 연결 · " + (ref.sourceRef || ref.sourceId), wide: true, submitLabel: "정의서 시작",
      body: h("div", { class: "form-grid form-grid--2" },
        field("주어", subject, "원본을 찾을 수 없는 기존 주소입니다.", "relink-subject", true, true),
        field("술어", predicate, "주어와 목적어를 어떻게 이을지 고릅니다.", "relink-predicate"),
        field("검색", search, null, "relink-query", true),
        field("목적어", target, status, "relink-target", true, true)),
      onSubmit: (slot) => {
        if (!subject.value) return invalid(slot, "주어로 쓸 원본 없음 주소가 없습니다", subject);
        if (!target.value) return invalid(slot, "목적어로 쓸 어휘를 고르세요", target);
        chosen = { action: "add", subject: subject.value, predicate: predicate.value, object: { type: "iri", value: target.value } };
      } });
    // 고른 창이 완전히 닫힌 뒤 새 정의서 창을 연다(포커스 복원 순서).
    dialog.addEventListener("close", () => {
      if (chosen) openDefinitionCreate({ title: "원본 없음 다시 연결: " + (ref.sourceRef || ref.sourceId), items: [chosen], snapshot,
        note: ["다시 연결", "고른 주어·술어·목적어를 항목에 미리 채웠습니다. 만든 뒤 항목을 더 고칠 수 있습니다."] });
    });
    load();
  }

  // 원본 없음 행 보기: 그 출처가 붙은 현재 행(서버 페이징)과 행마다 이력.
  function openSourceRows(sourceId) {
    openTripleList({ sourceId, title: "원본 없음 행 · " + sourceId, orphan: true });
  }

  // ── 역량 질문(CQ) ─────────────────────────────
  const CQ_PAGE = 20;
  const CQ_STATUS = [
    { id: "", label: "전체" },
    { id: "unexplored", label: "미탐색" },
    { id: "agent_found", label: "에이전트가 찾음" },
    { id: "human_confirmed", label: "사람이 확인함" },
    { id: "unanswerable", label: "답할 수 없음" },
  ];
  const CQ_LABEL = Object.fromEntries(CQ_STATUS.filter((s) => s.id).map((s) => [s.id, s.label]));
  const CQ_BADGE = { unexplored: ["outline", "clock"], agent_found: ["accent", "info"], human_confirmed: ["title", "check"], unanswerable: ["warn", "alert"] };
  const STEP_LABEL = { tool: "도구 호출", source_sql: "원본 SQL", rdf_traverse: "RDF 순회", note: "메모" };
  const MISSING_LABEL = {
    concept: ["개념 없음", "질문에 필요한 개념이 온톨로지에 없습니다. 정의 보강이 필요합니다."],
    value: ["값 없음", "개념은 있지만 답이 될 값이 데이터에 없습니다. 데이터 적재·범위를 확인합니다."],
  };

  function cqBadge(status) {
    const [kind, iconName] = CQ_BADGE[status] || ["outline", "info"];
    return badge(CQ_LABEL[status] || String(status), kind, iconName);
  }

  function cqNavigate(patch) {
    if (!state.cq.id && patch.id) state.cq.focusIn = true;
    state.cq.fromList = !state.cq.id && !!patch.id;
    Object.assign(state.cq, patch);
    writeUrl(false);
    loadCq();
  }

  async function loadCq() {
    renderTypeList();
    if (state.cq.id) return loadCqDetail();
    const seq = ++state.cq.listSeq;
    state.cq.detailSeq++;
    state.cq.list = null;
    state.cq.listError = null;
    state.cq.listLoading = true;
    renderMain();
    const pendingRequest = fetchCqPending();
    try {
      const result = await api.cqList({ status: state.cq.status, q: state.cq.q, offset: state.cq.offset, limit: CQ_PAGE });
      const pendingIds = await pendingRequest;
      if (seq !== state.cq.listSeq || state.page !== "cq") return;
      state.cq.pendingIds = pendingIds;
      state.cq.list = result;
    } catch (error) {
      if (seq !== state.cq.listSeq || state.page !== "cq") return;
      state.cq.listError = error;
    }
    state.cq.listLoading = false;
    renderMain();
  }

  async function loadCqDetail() {
    const seq = ++state.cq.detailSeq;
    const id = state.cq.id;
    state.cq.listSeq++;
    state.cq.detail = null;
    state.cq.detailError = null;
    state.cq.history = null;
    state.cq.historyError = null;
    state.cq.examples = null;
    state.cq.examplesError = null;
    state.cq.examplesOpen = new Set();
    state.cq.examplesSeq++;
    Object.assign(state.cq, { versionsOpen: false, versions: null, versionsError: null, version: null, versionError: null,
      versionExamples: null, versionExamplesError: null, versionExamplesOpen: new Set() });
    state.cq.versionsSeq++;
    state.cq.versionSeq++;
    state.cq.versionExamplesSeq++;
    state.cq.detailLoading = true;
    renderMain();
    const [method, history] = await Promise.allSettled([api.cqMethod(id), api.cqHistory(id)]);
    // 늦게 도착한 이전 질문 응답이 지금 화면을 덮어쓰지 않게 한다.
    if (seq !== state.cq.detailSeq || id !== state.cq.id || state.page !== "cq") return;
    state.cq.detailLoading = false;
    if (method.status === "fulfilled") state.cq.detail = method.value;
    else state.cq.detailError = method.reason;
    if (history.status === "fulfilled") state.cq.history = history.value;
    else state.cq.historyError = history.reason;
    renderMain();
    const ex = state.cq.detail && state.cq.detail.exploration;
    if (ex && ex.exampleCount) loadCqExamples(0);
  }

  // 예시는 서버가 페이지로 나눠 준다(한 방법에 최대 200개). 늦게 온 이전 페이지·질문 응답은 버린다.
  const CQ_EXAMPLE_PAGE = 20;
  async function loadCqExamples(offset, focusKey) {
    const cq = state.cq;
    const seq = ++cq.examplesSeq;
    const id = cq.id;
    cq.examplesOffset = offset;
    cq.examplesLoading = true;
    cq.examplesError = null;
    renderMain();
    let page = null;
    let failure = null;
    try {
      page = await api.cqExamples(id, offset, CQ_EXAMPLE_PAGE);
    } catch (error) {
      failure = error;
    }
    if (seq !== cq.examplesSeq || id !== cq.id || state.page !== "cq") return;
    cq.examplesLoading = false;
    if (failure) cq.examplesError = failure;
    else cq.examples = page;
    // 상세를 읽은 뒤 방법이 다시 저장됐으면 단계 열과 예시가 다른 판이므로 상세부터 다시 읽는다.
    const shown = cq.detail && cq.detail.exploration;
    if (page && shown && page.methodId !== (shown.methodId || null)) {
      loadCqDetail();
      return;
    }
    renderMain();
    if (focusKey) restoreCqFocus(focusKey);
  }

  const CQ_VERSION_PAGE = 20;
  async function loadCqVersions(offset) {
    const cq = state.cq;
    const seq = ++cq.versionsSeq;
    const id = cq.id;
    cq.versionsError = null;
    try {
      const page = await api.cqMethodVersions(id, offset, CQ_VERSION_PAGE);
      if (seq !== cq.versionsSeq || id !== cq.id) return;
      cq.versions = page;
    } catch (error) {
      if (seq !== cq.versionsSeq || id !== cq.id) return;
      cq.versionsError = error;
    }
    if (state.page === "cq") renderMain();
  }

  // 지난 판 하나를 본문과 첫 예시 페이지까지 읽는다. 지난 판은 바뀌지 않는다.
  async function openCqVersion(methodId) {
    const cq = state.cq;
    const seq = ++cq.versionSeq;
    const id = cq.id;
    Object.assign(cq, { version: { methodId, loading: true }, versionError: null, versionExamples: null, versionExamplesError: null, versionExamplesOpen: new Set() });
    cq.versionExamplesSeq++;
    renderMain();
    try {
      const body = await api.cqMethodVersion(id, methodId);
      if (seq !== cq.versionSeq || id !== cq.id || state.page !== "cq") return;
      cq.version = body;
    } catch (error) {
      if (seq !== cq.versionSeq || id !== cq.id || state.page !== "cq") return;
      cq.version = { methodId };
      cq.versionError = error;
    }
    renderMain();
    restoreCqFocus("cq-version-close");
    if (cq.version && cq.version.exampleCount) loadCqVersionExamples(0);
  }

  async function loadCqVersionExamples(offset, focusKey) {
    const cq = state.cq;
    const seq = ++cq.versionExamplesSeq;
    const id = cq.id;
    const methodId = cq.version && cq.version.methodId;
    cq.versionExamplesLoading = true;
    cq.versionExamplesError = null;
    renderMain();
    let page = null;
    let failure = null;
    try {
      page = await api.cqExamples(id, offset, CQ_EXAMPLE_PAGE, methodId);
    } catch (error) {
      failure = error;
    }
    if (seq !== cq.versionExamplesSeq || id !== cq.id || state.page !== "cq") return;
    cq.versionExamplesLoading = false;
    if (failure) cq.versionExamplesError = failure;
    else cq.versionExamples = page;
    renderMain();
    if (focusKey) restoreCqFocus(focusKey);
  }

  function closeCqVersion() {
    const cq = state.cq;
    cq.versionSeq++;
    cq.versionExamplesSeq++;
    Object.assign(cq, { version: null, versionError: null, versionExamples: null, versionExamplesError: null });
    renderMain();
    restoreCqFocus("cq-versions");
  }

  // 칸에는 두 줄까지만 보이므로 마크다운 기호를 걷어 평문으로 보인다(펼친 줄은 마크다운 그대로).
  function plainText(value) {
    return String(value ?? "").replace(/[`*_#>|]/g, "").replace(/\s+/g, " ").trim();
  }

  // view: { page, error, loading, open(Set), load(offset, focusKey), key, afterConfirm(확인 때 예시 수 또는 null), archived(지난 판) }
  function cqExamplesSection(ex, sectionHead, view) {
    const count = ex.exampleCount || 0;
    const section = h("section", { class: "section cq-section" }, sectionHead("실행 예시", h("span", { class: "count", text: count + "건" })));
    if (!count) {
      section.append(h("p", { class: "muted", text: "예시 없음" }),
        h("p", { class: "section__hint", text: ex.status === "unanswerable"
          ? "답할 수 없음으로 저장한 방법에는 실행 예시가 없습니다."
          : "예시를 함께 저장하기 전에 저장된 방법입니다. 에이전트가 이 절차로 예시를 덧붙이거나 새 판을 저장하면 예시가 생깁니다." }));
      return section;
    }
    section.append(h("p", { class: "section__hint", text: "에이전트가 위 재현 절차를 실제로 실행해 본 기록이며 실제 데이터 값이 들어 있습니다. 칸은 두 줄까지 보이고, 행을 펼치면 전체 글을 봅니다." }));
    const after = view.afterConfirm;
    if (after !== null && after !== undefined && count > after) {
      section.append(notice("warn", "사람 확인 뒤 예시 " + (count - after) + "건이 더해졌습니다",
        "확인할 때는 예시가 " + after + "건이었습니다. 더해진 예시에는 '확인 뒤 추가' 표시가 있습니다." + (view.archived ? " 이 판은 지난 판이라 다시 확인할 수 없습니다." : " 다시 확인해야 합니다.")));
    }
    if (view.error) {
      section.append(errorNotice(view.error, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => view.load(view.page ? view.page.offset || 0 : 0) }, icon("refresh"), "다시 조회")]));
      return section;
    }
    // 실행 단계(note 제외)마다 열 하나. 단계 번호는 재현 절차의 번호와 같다.
    const steps = (ex.procedure || []).map((step, index) => ({ step, no: index + 1 })).filter((s) => s.step.kind !== "note");
    const span = 5 + steps.length;
    const page = view.page;
    const body = h("tbody");
    const marked = (no) => after !== null && after !== undefined && no > after;
    if (!page) fillSkeleton(body, span, 3);
    const items = page ? page.items || [] : [];
    if (page && !items.length) body.append(emptyRow(span, "이 페이지에 예시가 없습니다"));
    items.forEach((item) => {
      const byStep = new Map((item.observations || []).map((o) => [o.step, o.result]));
      const open = view.open.has(item.exampleNo);
      const full = h("tr", { class: "cq-example-full", hidden: !open }, h("td", { colspan: String(span), class: "cell-wrap" },
        h("dl", { class: "kv-list cq-example-kv" },
          h("dt", { text: "입력 조건" }), h("dd", null, mdView(item.inputs)),
          ...steps.flatMap((s) => [h("dt", { text: "단계 " + s.no + " · " + (STEP_LABEL[s.step.kind] || s.step.kind) }), h("dd", null, mdView(byStep.get(s.no)))]),
          h("dt", { text: "결론" }), h("dd", null, mdView(item.conclusion)),
          h("dt", { text: "관찰일" }), h("dd", { text: orDash(item.observedAt) }))));
      const label = () => "예시 " + item.exampleNo + (view.open.has(item.exampleNo) ? " 접기" : " 전체 보기");
      const toggle = iconButton({ icon: open ? "chevronUp" : "chevronDown", label: label(), key: view.key + "-" + item.exampleNo, onClick: () => {
        if (view.open.has(item.exampleNo)) view.open.delete(item.exampleNo);
        else view.open.add(item.exampleNo);
        const now = view.open.has(item.exampleNo);
        full.hidden = !now;
        toggle.replaceChildren(icon(now ? "chevronUp" : "chevronDown"));
        toggle.setAttribute("aria-label", label());
        toggle.dataset.tip = label();
        toggle.setAttribute("aria-expanded", String(now));
      } });
      toggle.setAttribute("aria-expanded", String(open));
      const clamp = (text) => h("td", { title: plainText(text) || "–" }, h("span", { class: "cell-name--2", text: plainText(text) || "–" }));
      body.append(h("tr", { class: "cq-example-row" },
        h("td", null, toggle),
        marked(item.exampleNo)
          ? h("td", { class: "num" }, h("span", { class: "cq-example-no", text: item.exampleNo }), badge("확인 뒤 추가", "warn"))
          : tdText(item.exampleNo, "num"),
        clamp(item.inputs),
        ...steps.map((s) => clamp(byStep.get(s.no))),
        clamp(item.conclusion),
        tdText(item.observedAt)), full);
    });
    const head = h("tr", null, h("th", { scope: "col", "aria-label": "펼치기" }), th("#", "num"), th("입력 조건"),
      ...steps.map((s) => thTip("단계 " + s.no + " · " + (STEP_LABEL[s.step.kind] || s.step.kind), plainText(s.step.purpose) || "단계 " + s.no)),
      th("결론"), th("관찰일"));
    const noWidth = after !== null && after !== undefined && count > after ? 120 : 56;
    const widths = ["48px", noWidth + "px", "220px", ...steps.map(() => "220px"), "240px", "112px"];
    const minWidth = 48 + noWidth + 220 + steps.length * 220 + 240 + 112;
    const box = h("div", { class: "table-box", tabindex: "0", "aria-label": view.label || "실행 예시 표(가로로 넘겨 단계별 관찰을 봅니다)" },
      h("table", { class: "table cq-examples", style: "min-width:" + minWidth + "px" }, colgroup(widths), h("thead", null, head), body));
    const hint = h("span", { class: "scroll-hint", hidden: true, text: "옆으로 밀면 더 많은 단계가 있습니다 →" });
    watchOverflow(box, hint);
    section.append(box, hint);
    if (page) {
      const busy = view.loading;
      const offset = page.offset || 0;
      const shown = items.length ? (offset + 1) + "–" + (offset + items.length) + " / " + page.total + "건" : page.total + "건";
      section.append(h("div", { class: "table-foot" },
        h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: view.key + "-prev" }, "aria-label": "실행 예시 이전 페이지", "aria-disabled": busy || offset === 0 ? "true" : "false",
          onclick: () => { if (!busy && offset > 0) view.load(Math.max(0, offset - CQ_EXAMPLE_PAGE), view.key + "-prev"); } }, "이전"),
        h("span", { class: "muted", text: shown }),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: view.key + "-next" }, "aria-label": "실행 예시 다음 페이지", "aria-disabled": busy || !page.hasMore ? "true" : "false",
          onclick: () => { if (!busy && page.hasMore) view.load(offset + CQ_EXAMPLE_PAGE, view.key + "-next"); } }, "다음")));
    }
    return section;
  }

  // 검토 대기 중인 질문 수정(cq_*)의 대상 질문 id를 모은다. 못 읽어도 목록은 그대로 보여 주므로 오류는 삼킨다.
  function cqPendingIds(items) {
    return new Set((items || []).filter((row) => String(row.operation || "").startsWith("cq_") && row.targetId).map((row) => row.targetId));
  }

  async function fetchCqPending() {
    try {
      const rows = [];
      for (let offset = 0, more = true; more && offset < 100; offset += 20) {
        const page = await api.changesList(offset, "pending");
        rows.push(...page.items);
        more = !!page.hasMore;
      }
      return cqPendingIds(rows);
    } catch (error) {
      return null;
    }
  }

  function renderCq() {
    if (state.cq.id) renderCqDetail();
    else renderCqList();
  }

  function cqFilterRow() {
    const group = h("div", { class: "tabs", role: "group", "aria-label": "탐색 상태 필터" });
    CQ_STATUS.forEach((item) => {
      group.append(h("button", { class: "tab", type: "button", "aria-pressed": state.cq.status === item.id ? "true" : "false", dataset: { key: "cq-filter-" + (item.id || "all") },
        onclick: () => { if (state.cq.status !== item.id) cqNavigate({ status: item.id, offset: 0 }); } }, item.label));
    });
    return group;
  }

  function renderCqList() {
    const cq = state.cq;
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, h("h1", { class: "page-title", text: "역량 질문(CQ)" }),
        h("p", { class: "page-desc", text: "에이전트가 질문을 탐색해 저장한 재현 방법을 확인합니다. 재현 방법은 에이전트가 저장하며 이 화면에서는 읽기만 합니다. 사람 확인과 질문 등록만 할 수 있습니다." })),
      h("div", { class: "toolbar" },
        iconButton({ icon: "refresh", label: "역량 질문 새로고침", disabled: cq.listLoading, onClick: loadCq, size: "md" }),
        h("span", { class: "toolbar__sep", "aria-hidden": "true" }),
        h("button", { class: "btn btn--primary", type: "button", onclick: openCqRegister }, icon("plus"), "질문 등록"))));
    main.append(cqFilterRow());
    const search = h("input", { class: "input", id: "cq-query", type: "search", value: cq.q, maxlength: "200", placeholder: "질문 문구 검색", autocomplete: "off" });
    main.append(h("form", { class: "toolbar toolbar--form", onsubmit: (event) => { event.preventDefault(); const q = search.value.trim(); if (q !== cq.q) cqNavigate({ q, offset: 0 }); } },
      field("질문 문구 검색", search, null, "cq-query"), h("button", { class: "btn btn--secondary", type: "submit", text: "검색" })));
    if (cq.listError) main.append(errorNotice(cq.listError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadCq }, "다시 조회")]));
    const items = cq.list ? cq.list.items : [];
    const filtered = !!(cq.status || cq.q);
    const body = h("tbody");
    if (cq.listLoading) fillSkeleton(body, 4, 8);
    else if (!items.length) {
      const text = cq.listError ? "목록을 불러오지 못했습니다"
        : cq.offset > 0 ? "이 페이지에는 질문이 없습니다. 이전 페이지로 돌아가세요."
        : cq.q ? "검색어에 맞는 질문이 없습니다. 검색어를 바꿔 보세요."
        : filtered ? "이 상태의 질문이 없습니다."
        : "등록된 질문이 없습니다. 질문 등록 또는 에이전트의 질문 등록으로 시작하세요.";
      body.append(emptyRow(4, text));
    }
    items.forEach((row) => {
      body.append(h("tr", null,
        h("td", { title: row.question }, h("div", { class: "cell-line" },
          h("button", { class: "link-btn", type: "button", text: row.question, dataset: { key: "cq-open-" + row.questionId }, onclick: () => cqNavigate({ id: row.questionId }) }),
          cq.pendingIds && cq.pendingIds.has(row.questionId) ? badge("수정 검토 대기", "accent", "clock") : null)),
        h("td", null, cqBadge(row.status)),
        tdText(String(row.methodRevision || 0), "num"),
        tdText(formatTime(row.updatedAt), "cell-code")));
    });
    main.append(h("div", { class: "table-box table-box--fill", tabindex: "0", "aria-label": "역량 질문 표" },
      h("table", { class: "table table--wide" }, colgroup(["auto", "150px", "112px", "160px"]),
        h("thead", null, h("tr", null, th("질문"), th("탐색 상태"), thTip("탐색 저장 횟수", "에이전트가 재현 방법을 저장하거나 사람이 확인할 때마다 1씩 올라가는 번호입니다", "num"), th("갱신(KST)"))), body)));
    const range = cq.listLoading ? "불러오는 중…" : items.length ? (cq.offset + 1) + "–" + (cq.offset + items.length) + "번째 질문" : "표시할 질문 없음";
    const busy = cq.listLoading;
    main.append(h("div", { class: "table-foot" }, h("span", { text: range }),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "cq-prev" }, "aria-label": "이전 페이지", "aria-disabled": busy || cq.offset === 0 ? "true" : "false",
        onclick: () => { if (!busy && cq.offset > 0) cqNavigate({ offset: Math.max(0, cq.offset - CQ_PAGE) }); } }, "이전"),
      h("button", { class: "btn btn--secondary btn--sm", type: "button", dataset: { key: "cq-next" }, "aria-label": "다음 페이지", "aria-disabled": busy || !cq.list || !cq.list.hasMore ? "true" : "false",
        onclick: () => { if (!busy && cq.list && cq.list.hasMore) cqNavigate({ offset: cq.offset + CQ_PAGE }); } }, "다음")));
    if (cq.focusAfter && !cq.listLoading) { const key = cq.focusAfter; cq.focusAfter = null; restoreCqFocus(key); }
  }

  // 앱이 만든 history 항목에서 왔을 때만 뒤로 간다. 상세 URL을 직접 연 경우에는 목록으로 이동한다.
  function backToCqList() {
    state.cq.focusAfter = state.cq.id ? "cq-open-" + state.cq.id : null;
    if (history.state && history.state.cqFromList) history.back();
    else cqNavigate({ id: null });
  }

  function kv(label, value, mono) {
    const text = value === null || value === undefined || value === "" ? "–" : String(value);
    return h("div", { class: "summary__item" }, h("dt", { text: label }), h("dd", null, h("span", { class: "cq-kv" + (mono ? " mono" : ""), title: text, text })));
  }

  // 단계 본문: 도구 인자·SQL은 기본 접기(details/summary는 키보드·보조 기술이 펼침 상태를 안다).
  function stepBody(step) {
    if (step.kind === "tool") {
      return [h("div", null, h("span", { class: "code-chip", text: step.tool })),
        step.arguments ? h("details", { class: "raw-details cq-fold" }, h("summary", { text: "인자 JSON 보기" }), h("pre", { class: "rdf-raw cq-pre", text: JSON.stringify(step.arguments, null, 2) })) : null];
    }
    if (step.kind === "source_sql") {
      return [h("div", { class: "muted", text: "연결 " + orDash(step.connection) }), h("details", { class: "raw-details cq-fold" }, h("summary", { text: "SQL 보기" }), h("pre", { class: "rdf-raw cq-pre", text: step.sql }))];
    }
    if (step.kind === "rdf_traverse") {
      return [h("div", { class: "mono cq-wrap", text: step.startIri ?? step.start_iri }),
        h("div", { class: "muted", text: [step.direction && "방향 " + step.direction, step.depth && "깊이 " + step.depth, (step.path || []).length && "경로 " + step.path.join(" → ")].filter(Boolean).join(" · ") })];
    }
    return null;
  }

  function chips(label, values) {
    return h("div", { class: "cq-chips" }, h("span", { class: "sub-label", text: label }),
      values.length ? values.map((v) => h("span", { class: "code-chip", text: v })) : h("span", { class: "muted", text: "없음" }));
  }

  function restoreCqFocus(key) {
    const target = key ? Array.from(main.querySelectorAll("[data-key]")).find((el) => el.dataset.key === key) : null;
    if (target) target.focus({ preventScroll: true });
    else main.focus({ preventScroll: true });
  }

  function renderCqDetail() {
    const cq = state.cq;
    const back = h("button", { class: "btn btn--ghost btn--sm", type: "button", dataset: { key: "cq-back" }, onclick: backToCqList }, "← 목록으로");
    if (cq.detailError) {
      main.append(h("div", { class: "page-head" }, h("div", { class: "page-head__text" }, back, h("h1", { class: "page-title", text: "역량 질문 상세" }))));
      main.append(errorNotice(cq.detailError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: loadCqDetail }, "다시 시도")]));
      return;
    }
    const d = cq.detail;
    if (!d) {
      main.append(h("div", { class: "detail-skeleton", "aria-busy": "true", role: "status", "aria-label": "질문 불러오는 중" },
        h("span", { class: "skeleton skeleton--title" }), h("span", { class: "skeleton skeleton--line" }), h("div", { class: "table-box table-box--fill" })));
      return;
    }
    const ex = d.exploration || null;
    const confirmable = d.status === "agent_found" || d.status === "unanswerable";
    const denied = cq.confirmDenied;
    const confirmTip = denied ? "이 계정에는 사람 확인 권한이 없습니다"
      : d.status === "unexplored" ? "에이전트가 방법을 저장한 뒤에 확인할 수 있습니다"
      : d.status === "human_confirmed" ? "이미 사람이 확인했습니다" : "에이전트가 찾은 방법을 사람이 확인합니다";
    main.append(h("div", { class: "page-head" },
      h("div", { class: "page-head__text" }, back,
        h("h1", { class: "page-title" }, h("span", { class: "cq-title", text: d.question }), cqBadge(d.status))),
      h("div", { class: "toolbar" },
        iconButton({ icon: "refresh", label: "질문 새로고침", disabled: cq.detailLoading, onClick: loadCqDetail }),
        h("button", {
          class: "btn btn--primary", type: "button", dataset: { key: "cq-confirm", tip: confirmTip }, "aria-disabled": !confirmable || denied ? "true" : "false",
          onclick: () => { if (confirmable && !denied) openCqConfirm(d); },
        }, icon("check"), "사람 확인"))));
    // 머리 아래 한 줄 메타 정보(상태는 제목 옆 배지 한 번만).
    main.append(h("p", { class: "page-meta", text: (ex ? "재현 방법 " + (ex.methodNo || 1) + "판 · " : "") + "질문 수정 " + orDash(d.revision) + "회 · 탐색 저장 " + (d.methodRevision || 0) + "회 · 갱신 " + formatTime(d.updatedAt) }));
    if (denied) main.append(notice("warn", "사람 확인 권한이 없습니다", "이 계정으로는 확인할 수 없습니다. 승인 권한이 있는 계정의 토큰으로 다시 시도하세요." + (cq.denyReason ? " (서버: " + cq.denyReason + ")" : "")));
    if (d.status === "unexplored") {
      main.append(notice("info", "아직 탐색되지 않았습니다", "에이전트가 질문을 읽고 탐색한 뒤 재현 방법을 저장합니다."));
    }
    const recheck = ex && ex.needsRecheck;
    if (recheck && (recheck.metadata || recheck.graph)) {
      const what = [recheck.metadata && "메타데이터(타입·속성·관계)", recheck.graph && "RDF 그래프"].filter(Boolean).join("와 ");
      main.append(notice("warn", "저장 뒤 " + what + "가 바뀌었습니다", "저장된 방법이 지금도 맞는지 에이전트가 다시 확인해야 합니다. 확인 전에 이 방법을 사람이 확정하지 마세요."));
    } else if (recheck && (recheck.metadata === null || recheck.graph === null)) {
      main.append(notice("info", "변경 여부를 확인하지 못했습니다", "메타데이터 또는 그래프 버전을 읽지 못해 저장 뒤 변경 여부를 알 수 없습니다."));
    }
    // 읽는 순서: 확인한 답 → (답할 수 없음 사유) → 질문의 의도 → 재현 절차 → 근거 → 기록 → 이력.
    const sectionHead = (text, ...extra) => h("div", { class: "section__head" }, h("h2", { class: "section__title", text }), ...extra);
    if (ex) main.append(h("section", { class: "section cq-section" }, sectionHead("확인한 답"), h("div", { class: "cq-answer" }, mdView(ex.answerSummary))));
    if (ex && ex.status === "unanswerable" && ex.unanswerable) {
      const [kindLabel, kindHelp] = MISSING_LABEL[ex.unanswerable.kind] || [ex.unanswerable.kind, ""];
      main.append(h("section", { class: "section" }, h("div", { class: "section__head" }, h("h2", { class: "section__title", text: "답할 수 없음 사유" })),
        notice("warn", kindLabel, [h("ul", { class: "cq-missing" }, [].concat(ex.unanswerable.missing || []).map((m) => h("li", { text: m }))), kindHelp ? h("div", { class: "muted", text: kindHelp }) : null])));
    }
    const kvList = (pairs) => h("dl", { class: "kv-list" }, ...pairs.flatMap(([label, value, mono]) => [h("dt", { text: label }), h("dd", { class: mono ? "mono" : "", text: value === null || value === undefined || value === "" ? "–" : String(value) })]));
    main.append(h("section", { class: "section cq-section" }, sectionHead("질문의 의도"),
      h("dl", { class: "kv-list" }, h("dt", { text: "목적" }), h("dd", null, mdView(d.purpose)), h("dt", { text: "판단 기준" }), h("dd", null, mdView(d.criteria)))));
    if (ex) {
      const steps = ex.procedure || [];
      main.append(h("section", { class: "section cq-section" }, sectionHead("재현 절차", h("span", { class: "count", text: steps.length + "단계" })),
        h("p", { class: "section__hint", text: "서버는 이 절차를 실행하지 않고 기록만 합니다. 도구 인자·SQL은 펼쳐서 봅니다." }),
        steps.length ? h("ol", { class: "cq-steps" }, steps.map((step) => h("li", { class: "cq-step" },
          h("div", { class: "cq-step__head" }, badge(STEP_LABEL[step.kind] || step.kind, "outline"), h("div", { class: "cq-step__purpose" }, mdView(step.purpose))),
          stepBody(step)))) : h("p", { class: "muted", text: "절차가 없습니다." })));
      const prev = ex.previousConfirmation;
      main.append(cqExamplesSection(ex, sectionHead, { page: cq.examples, error: cq.examplesError, loading: cq.examplesLoading, open: cq.examplesOpen,
        load: loadCqExamples, key: "cq-ex", afterConfirm: prev ? prev.confirmedExampleCount || 0 : null }));
      main.append(h("section", { class: "section cq-section" }, sectionHead("근거가 된 온톨로지 항목"),
        chips("타입", (ex.relatedTypes || []).map((t) => t.apiName)),
        chips("속성", (ex.relatedProperties || []).map((p) => p.typeApiName + "." + p.apiName)),
        chips("관계", (ex.relatedLinks || []).map((l) => l.typeApiName + "." + l.apiName))));
      main.append(h("section", { class: "section cq-section" }, sectionHead("탐색·확인 기록"),
        kvList([["탐색한 주체", actorLabel(ex.exploredBy), true], ["탐색 시점(KST)", formatTime(ex.verifiedAt)],
          ["메타데이터 버전", ex.metadataVersion, true], ["그래프 버전", ex.graphVersion, true],
          ["확인한 사람", ex.confirmedAt || ex.confirmedBy ? actorLabel(ex.confirmedBy) : "", true], ["확인 시점(KST)", ex.confirmedAt ? formatTime(ex.confirmedAt) : ""],
          ...(ex.previousConfirmation ? [["직전 확인(풀림)", actorLabel(ex.previousConfirmation.confirmedBy) + " · " + formatTime(ex.previousConfirmation.confirmedAt), true]] : [])])));
    }
    const versions = cqVersionsSection(d, sectionHead, kvList);
    if (versions) main.append(versions);
    main.append(cqHistorySection());
    if (cq.focusIn) { cq.focusIn = false; restoreCqFocus("cq-back"); }
  }

  const ARCHIVE_REASON = { replaced: "새 판 저장", question_changed: "질문 문구 변경" };

  // 지난 판: 접힌 목록에서 하나를 골라 읽기 전용으로 본다. 지난 판은 바뀌거나 지워지지 않는다.
  function cqVersionsSection(d, sectionHead, kvList) {
    const cq = state.cq;
    const total = d.previousMethodCount || 0;
    if (!total) return null;
    const details = h("details", { class: "section cq-section cq-versions", open: cq.versionsOpen,
      ontoggle: (event) => {
        cq.versionsOpen = event.currentTarget.open;
        if (cq.versionsOpen && !cq.versions && !cq.versionsError) loadCqVersions(0);
      } },
    h("summary", { class: "section__title", dataset: { key: "cq-versions" }, text: "지난 판 " + total + "개" }));
    if (!cq.versionsOpen) return details;
    details.append(h("p", { class: "section__hint", text: "절차를 바꾸거나 질문 문구를 고치기 전의 방법입니다. 읽기만 할 수 있으며 지우지 않습니다." }));
    if (cq.versionsError) {
      details.append(errorNotice(cq.versionsError, [h("button", { class: "btn btn--secondary btn--sm", type: "button", onclick: () => loadCqVersions(cq.versions ? cq.versions.offset : 0) }, icon("refresh"), "다시 조회")]));
      return details;
    }
    const page = cq.versions;
    const body = h("tbody");
    if (!page) fillSkeleton(body, 6, 2);
    (page ? page.items : []).forEach((v) => {
      const selected = cq.version && cq.version.methodId === v.methodId;
      body.append(h("tr", { class: selected ? "is-selected" : "" },
        tdText(v.methodNo + "판", "num"),
        h("td", null, cqBadge(v.status)),
        tdText((v.exampleCount || 0) + "건", "num"),
        tdText(ARCHIVE_REASON[v.archivedReason] || v.archivedReason),
        tdText(formatTime(v.archivedAt)),
        h("td", null, iconButton({ icon: "eye", label: v.methodNo + "판 보기", key: "cq-version-" + v.methodId, onClick: () => openCqVersion(v.methodId) }))));
    });
    details.append(h("div", { class: "table-box", tabindex: "0", "aria-label": "지난 판 표" },
      h("table", { class: "table" }, colgroup(["12%", "22%", "12%", "20%", "24%", "10%"]),
        h("thead", null, h("tr", null, th("판", "num"), th("상태"), th("예시", "num"), th("보관 사유"), th("보관 시점(KST)"), h("th", { scope: "col", "aria-label": "작업" }))), body)));
    if (page && (page.offset > 0 || page.hasMore)) {
      details.append(h("div", { class: "table-foot" },
        h("button", { class: "btn btn--secondary btn--sm", type: "button", "aria-disabled": page.offset === 0 ? "true" : "false",
          onclick: () => { if (page.offset > 0) loadCqVersions(Math.max(0, page.offset - CQ_VERSION_PAGE)); } }, "이전"),
        h("span", { class: "muted", text: (page.offset + 1) + "–" + (page.offset + page.items.length) + " / " + page.total + "개" }),
        h("button", { class: "btn btn--secondary btn--sm", type: "button", "aria-disabled": page.hasMore ? "false" : "true",
          onclick: () => { if (page.hasMore) loadCqVersions(page.offset + CQ_VERSION_PAGE); } }, "다음")));
    }
    if (cq.version) details.append(cqVersionView(sectionHead, kvList));
    return details;
  }

  function cqVersionView(sectionHead, kvList) {
    const cq = state.cq;
    const v = cq.version;
    const close = iconButton({ icon: "x", label: "지난 판 닫기", key: "cq-version-close", onClick: closeCqVersion });
    const box = h("div", { class: "cq-version", role: "region", "aria-label": (v.methodNo ? v.methodNo + "판" : "지난 판") + " (읽기 전용)" },
      h("div", { class: "section__head" }, h("h3", { class: "section__title", text: (v.methodNo ? v.methodNo + "판" : "지난 판") + " · 읽기 전용" }), v.status ? cqBadge(v.status) : null, close));
    if (cq.versionError) { box.append(errorNotice(cq.versionError)); return box; }
    if (v.loading) { box.append(h("p", { class: "muted", role: "status", text: "불러오는 중" })); return box; }
    if (v.question && v.question !== cq.detail.question) box.append(h("p", { class: "section__hint", text: "당시 질문: " + v.question }));
    box.append(h("h4", { class: "sub-label", text: "확인한 답" }), h("div", { class: "cq-answer" }, mdView(v.answerSummary)));
    const steps = v.procedure || [];
    const stepList = steps.length ? h("ol", { class: "cq-steps" }, steps.map((step) => h("li", { class: "cq-step" },
      h("div", { class: "cq-step__head" }, badge(STEP_LABEL[step.kind] || step.kind, "outline"), h("div", { class: "cq-step__purpose" }, mdView(step.purpose))),
      stepBody(step)))) : h("p", { class: "muted", text: "절차가 없습니다." });
    box.append(h("h4", { class: "sub-label", text: "재현 절차 " + steps.length + "단계" }), stepList);
    box.append(cqExamplesSection(v, sectionHead, { page: cq.versionExamples, error: cq.versionExamplesError, loading: cq.versionExamplesLoading,
      open: cq.versionExamplesOpen, load: loadCqVersionExamples, key: "cq-vex",
      afterConfirm: v.previousConfirmation ? v.previousConfirmation.confirmedExampleCount || 0 : null, archived: true, label: "지난 판 실행 예시 표(가로로 넘겨 단계별 관찰을 봅니다)" }));
    box.append(chips("타입", (v.relatedTypes || []).map((t) => t.apiName)),
      chips("속성", (v.relatedProperties || []).map((p) => p.typeApiName + "." + p.apiName)),
      chips("관계", (v.relatedLinks || []).map((l) => l.typeApiName + "." + l.apiName)));
    box.append(kvList([["탐색한 주체", actorLabel(v.exploredBy), true], ["탐색 시점(KST)", formatTime(v.verifiedAt)],
      ["확인한 사람", v.confirmedBy ? actorLabel(v.confirmedBy) : "", true], ["확인 시점(KST)", v.confirmedAt ? formatTime(v.confirmedAt) : ""],
      ...(v.previousConfirmation ? [["직전 확인(풀림)", actorLabel(v.previousConfirmation.confirmedBy) + " · " + formatTime(v.previousConfirmation.confirmedAt) + " · 예시 " + (v.previousConfirmation.confirmedExampleCount || 0) + "건", true]] : []),
      ["보관 사유", ARCHIVE_REASON[v.archivedReason] || v.archivedReason], ["보관 시점(KST)", formatTime(v.archivedAt)]]));
    return box;
  }

  function cqHistorySection() {
    const cq = state.cq;
    const section = h("section", { class: "section" }, h("div", { class: "section__head" }, h("h2", { class: "section__title", text: "이력" })));
    section.append(h("p", { class: "section__hint", text: "재현 방법은 저장·확인할 때마다 탐색 저장 횟수가 올라갑니다. 절차를 바꾼 이전 방법은 '지난 판'에서 봅니다. 아래는 별도로 기록된 평가 실행 이력입니다." }));
    if (cq.historyError) { section.append(errorNotice(cq.historyError)); return section; }
    const rows = cq.history ? cq.history.items : [];
    const body = h("tbody");
    if (!cq.history) fillSkeleton(body, 3, 2);
    else if (!rows.length) body.append(emptyRow(3, "기록된 평가 실행이 없습니다"));
    rows.forEach((r) => body.append(h("tr", null, tdText(r.status || r.verificationStatus), tdText(r.validationId, "mono"), tdText(formatTime(r.validatedAt || r.startedAt)))));
    section.append(h("div", { class: "table-box", tabindex: "0", "aria-label": "평가 실행 이력 표" },
      h("table", { class: "table" }, colgroup(["24%", "48%", "28%"]), h("thead", null, h("tr", null, th("상태"), th("실행 ID"), th("시각(KST)"))), body)));
    return section;
  }

  function openCqConfirm(d) {
    const id = d.questionId;
    const revision = d.methodRevision;
    const body = h("div", null,
      h("p", { text: "에이전트가 저장한 재현 방법(탐색 저장 " + revision + "회째)을 사람이 확인합니다." }),
      h("p", { class: "cq-summary", text: d.question }),
      d.exploration && d.exploration.needsRecheck && (d.exploration.needsRecheck.metadata || d.exploration.needsRecheck.graph)
        ? notice("warn", "저장 뒤 메타데이터 또는 그래프가 바뀌었습니다", "에이전트가 다시 확인하기 전에는 확정하지 않는 편이 안전합니다.")
        : null,
      d.status === "unanswerable"
        ? notice("warn", "이 질문은 '답할 수 없음'으로 저장되어 있습니다", "확인하면 부족한 개념·값이 맞다고 사람이 인정한 것으로 기록됩니다.")
        : null,
      h("p", { class: "muted", text: "확인 뒤 에이전트가 방법을 다시 저장하면 확인이 해제되고 다시 '에이전트가 찾음'이 됩니다." }));
    openDialog({ title: "재현 방법 사람 확인", body, submitLabel: "확인", onSubmit: async () => {
      try {
        await api.cqConfirm(id, revision);
      } catch (error) {
        if (error instanceof api.ApiError && error.status === 403) { state.cq.confirmDenied = true; state.cq.denyReason = error.message || ""; renderMain(); }
        throw error;
      }
      toast("ok", "사람 확인을 기록했습니다");
      if (state.cq.id === id) loadCqDetail();
    } });
  }

  function openCqRegister() {
    const question = h("textarea", { class: "textarea", id: "cq-question", rows: "3", maxlength: "1000" });
    const purpose = h("textarea", { class: "textarea", id: "cq-purpose", rows: "2", maxlength: "2000" });
    const criteria = h("textarea", { class: "textarea", id: "cq-criteria", rows: "2", maxlength: "2000" });
    openDialog({ title: "질문 등록", wide: true,
      body: h("div", { class: "form-grid" },
        field("질문", question, "에이전트가 답할 수 있어야 하는 역량 질문입니다. 같은 질문이 있으면 새로 만들지 않습니다.", "cq-question", true, true),
        field("목적", purpose, "무엇을 알기 위한 질문인지 (선택).", "cq-purpose", true),
        field("판단 기준", criteria, "답이 충분한지 판단하는 기준 (선택).", "cq-criteria", true)),
      submitLabel: "등록", onSubmit: async (slot) => {
        const text = question.value.trim();
        if (!text) return invalid(slot, "질문을 입력하세요", question);
        const result = await api.cqRegister({ question: text, purpose: purpose.value.trim(), criteria: criteria.value.trim() });
        toast(result.created ? "ok" : "warn", result.created ? "질문을 등록했습니다" : "이미 등록된 질문입니다. 기존 질문을 엽니다");
        cqNavigate({ id: result.questionId, status: "", q: "", offset: 0 });
      } });
  }

  function init() {
    readUrl();
    history.replaceState({ type: state.selectedId, tab: state.tab, hidden: state.includeHidden }, "");
    writeUrl(true);
    const loadPage = () => (state.page === "cq" ? loadCq() : state.page === "vocabulary" ? loadVocabulary() : state.page === "definitions" ? loadDefinitions() : loadCollection(state.page === "changes" ? state.urlCollectionOffset || 0 : 0));
    const hiddenToggle = document.getElementById("include-hidden");
    hiddenToggle.checked = state.includeHidden;
    hiddenToggle.addEventListener("change", () => {
      state.includeHidden = hiddenToggle.checked;
      writeUrl(false);
      loadTypes();
    });
    document.getElementById("type-search").addEventListener("input", (event) => {
      state.search = event.target.value;
      renderTypeList();
    });
    const sidebar = document.querySelector(".sidebar");
    const sidebarToggle = document.getElementById("sidebar-toggle");
    sidebarToggle.addEventListener("click", () => {
      const open = sidebar.classList.toggle("sidebar--open");
      sidebarToggle.setAttribute("aria-expanded", open ? "true" : "false");
      sidebarToggle.textContent = open ? "타입 목록 접기" : "타입 목록 펼치기";
    });
    document.getElementById("rdf-link").addEventListener("click", () => selectPage("rdf"));
    document.getElementById("vocab-link").addEventListener("click", () => selectPage("vocabulary"));
    document.getElementById("changes-link").addEventListener("click", () => selectPage("changes"));
    document.getElementById("cq-link").addEventListener("click", () => selectPage("cq"));
    document.getElementById("home-link").addEventListener("click", () => selectType(null));
    document.getElementById("create-type-slot").append(iconButton({ icon: "plus", label: "타입 등록", onClick: () => openTypeDialog() }));
    document.getElementById("token-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const input = document.getElementById("token-input");
      api.setToken(input.value);
      state.cq.confirmDenied = false;
      input.value = "";
      input.placeholder = api.hasToken() ? "토큰 적용됨 (메모리)" : "Bearer 토큰 (메모리에만 보관)";
      toast("ok", api.hasToken() ? "토큰을 적용했습니다" : "토큰을 지웠습니다");
      loadServer();
      loadTypes();
      loadPendingCount();
      if (state.page !== "types") loadPage();
      else if (state.selectedId) loadDetail(state.selectedId);
    });

    renderStatus();
    renderMain();
    loadServer();
    loadTypes();
    loadPendingCount();
    if (state.page !== "types") loadPage();
    else if (state.selectedId) loadDetail(state.selectedId);
  }

  init();
})();
