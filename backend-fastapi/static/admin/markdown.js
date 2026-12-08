/*
 * 읽기 화면용 마크다운 표시. 에이전트·사용자가 쓴 긴 글을 DOM 요소로만 만든다.
 * HTML 문자열을 해석하지 않으므로(innerHTML 미사용) 원시 HTML·스크립트는 글자 그대로 보인다.
 *
 * 허용 문법: 제목(#~######), 목록(-, *, +, 1. 1), 들여쓰기 중첩), 굵게(** __), 기울임(* _),
 * 인라인 코드(`), 코드 블록(``` ~~~), 표(GFM), 인용(>), 링크([글](주소), <주소>, 맨 주소), 줄바꿈.
 * 줄바꿈 한 번은 줄바꿈으로, 빈 줄은 문단 구분으로 보인다. 링크 주소는 http·https·mailto만 받고
 * 나머지(javascript: 등)는 링크 없이 원문 글자로 둔다. 링크는 새 탭에서 연다(noopener noreferrer).
 * 이미지·원시 HTML·각주 등 목록 밖 문법은 글자 그대로 보인다.
 */
(function () {
  "use strict";

  const SAFE_URL = /^(https?:\/\/|mailto:)[^\s<>"'`]+$/i;
  const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
  const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$/;
  const QUOTE = /^ {0,3}> ?(.*)$/;
  const ITEM = /^( *)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
  const TABLE_SEP = /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;
  // 구분선(--- *** ___)은 목록으로 보지 않고 글자로 둔다.
  const BREAK = /^ {0,3}([-*_])([ \t]*\1){2,}[ \t]*$/;
  const MAX_DEPTH = 8;

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, value);
    for (const child of children || []) node.append(typeof child === "string" ? document.createTextNode(child) : child);
    return node;
  }

  function link(url, children) {
    return el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, children);
  }

  // ── 인라인 ─────────────────────────────
  function isWord(ch) { return !!ch && /[\p{L}\p{N}]/u.test(ch); }

  function findClosing(text, from, delim) {
    for (let j = from; j <= text.length - delim.length; j++) {
      if (text[j] === "\\") { j++; continue; }
      if (text[j] === "`") {
        // 코드 안의 기호는 닫는 표시로 보지 않는다.
        const run = text.slice(j).match(/^`+/)[0];
        const end = text.indexOf(run, j + run.length);
        if (end > 0) { j = end + run.length - 1; continue; }
      }
      if (text.startsWith(delim, j) && text[j - 1] !== " " && j > from) {
        if (delim.length === 1 && text[j + 1] === delim) { j++; continue; }
        if (delim[0] === "_" && isWord(text[j + delim.length])) continue;
        return j;
      }
    }
    return -1;
  }

  function inline(text, depth, noLinks) {
    const out = [];
    let buf = "";
    const flush = () => { if (buf) { out.push(buf); buf = ""; } };
    if (depth > MAX_DEPTH) return [text];
    let i = 0;
    while (i < text.length) {
      const ch = text[i];
      const rest = text.slice(i);
      if (ch === "\\" && /^[\\`*_[\]()#+\-.!|>~<]/.test(text[i + 1] || "")) { buf += text[i + 1]; i += 2; continue; }
      if (ch === "`") {
        const run = rest.match(/^`+/)[0];
        const end = text.indexOf(run, i + run.length);
        if (end > 0) {
          flush();
          const code = text.slice(i + run.length, end);
          out.push(el("code", null, [code.length > 2 && code[0] === " " && code[code.length - 1] === " " ? code.slice(1, -1) : code]));
          i = end + run.length;
          continue;
        }
        buf += run; i += run.length; continue;
      }
      if (ch === "!" && text[i + 1] === "[") {
        // 이미지는 넣지 않는다: ![글](주소) 전체를 글자로 둔다.
        const m = rest.match(/^!\[[^\[\]]*\]\([^()\s]*\)/);
        if (m) { buf += m[0]; i += m[0].length; continue; }
      }
      if (!noLinks && ch === "[") {
        const m = rest.match(/^\[([^\[\]]*)\]\(([^()\s]*)\)/);
        if (m) {
          if (SAFE_URL.test(m[2])) { flush(); out.push(link(m[2], inline(m[1], depth + 1, true))); }
          else buf += m[0];
          i += m[0].length;
          continue;
        }
      }
      if (!noLinks && ch === "<") {
        const m = rest.match(/^<((?:https?:\/\/|mailto:)[^\s<>]+)>/i);
        if (m && SAFE_URL.test(m[1])) { flush(); out.push(link(m[1], [m[1]])); i += m[0].length; continue; }
      }
      // 원시 HTML 속성 값(href="…") 안의 주소는 링크로 바꾸지 않는다.
      if (!noLinks && (ch === "h" || ch === "H") && !isWord(text[i - 1]) && !/["'=]/.test(text[i - 1] || "")) {
        const m = rest.match(/^https?:\/\/[^\s<>"'`]+/i);
        if (m) {
          let url = m[0].replace(/[.,;:!?'"]+$/, "");
          // 괄호로 감싼 주소의 닫는 괄호는 주소에 넣지 않는다.
          let open = (url.match(/\(/g) || []).length;
          let close = (url.match(/\)/g) || []).length;
          // 괄호와 문장부호가 섞여 끝나면("…/a.)") 둘 다 떼어 낸다.
          for (let changed = true; changed;) {
            changed = false;
            if (url.endsWith(")") && open < close) { url = url.slice(0, -1); close--; changed = true; }
            const trimmed = url.replace(/[.,;:!?'"]+$/, "");
            if (trimmed !== url) { url = trimmed; changed = true; }
          }
          flush(); out.push(link(url, [url])); i += url.length; continue;
        }
      }
      if (ch === "*" || ch === "_") {
        const strong = text[i + 1] === ch;
        const delim = strong ? ch + ch : ch;
        const opens = text[i + delim.length] && text[i + delim.length] !== " " && !(ch === "_" && isWord(text[i - 1]));
        const close = opens ? findClosing(text, i + delim.length, delim) : -1;
        if (close > 0) {
          flush();
          out.push(el(strong ? "strong" : "em", null, inline(text.slice(i + delim.length, close), depth + 1, noLinks)));
          i = close + delim.length;
          continue;
        }
        buf += delim; i += delim.length; continue;
      }
      buf += ch; i++;
    }
    flush();
    return out;
  }

  // 문단 안의 줄바꿈 한 번은 <br>로 남긴다.
  function inlineLines(lines, depth) {
    const out = [];
    lines.forEach((line, index) => {
      if (index) out.push(el("br"));
      // 문단 첫 줄 앞 0~3칸은 지우고, 이어지는 줄의 들여쓰기는 남긴다(.md p가 공백을 보존).
      out.push(...inline((index ? line : line.replace(/^ {0,3}/, "")).trimEnd(), depth));
    });
    return out;
  }

  // ── 블록 ─────────────────────────────
  function splitRow(line) {
    let row = line.trim();
    if (row.startsWith("|")) row = row.slice(1);
    if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
    const cells = [];
    let cell = "";
    for (let i = 0; i < row.length; i++) {
      if (row[i] === "\\" && row[i + 1] === "|") { cell += "|"; i++; continue; }
      if (row[i] === "`") {
        const end = row.indexOf("`", i + 1);
        if (end > 0) { cell += row.slice(i, end + 1); i = end; continue; }
      }
      if (row[i] === "|") { cells.push(cell.trim()); cell = ""; continue; }
      cell += row[i];
    }
    cells.push(cell.trim());
    return cells;
  }

  function isTableStart(lines, i) {
    return lines[i].includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes("-")
      && splitRow(lines[i + 1]).length === splitRow(lines[i]).length;
  }

  // 목록 항목(들여쓰기 0~3칸은 같은 단계). 구분선·빈 항목은 항목이 아니다.
  function itemAt(line) {
    const m = ITEM.exec(line);
    return m && m[1].length <= 3 && m[3].trim() && !BREAK.test(line) ? m : null;
  }

  // 문단 안에서는 1로 시작하는 번호만 목록을 연다("2026. 12. 3."처럼 숫자로 시작하는 줄은 문단에 남는다).
  function startsBlock(lines, i, inParagraph) {
    const line = lines[i];
    if (FENCE.test(line) || HEADING.test(line) || QUOTE.test(line) || isTableStart(lines, i)) return true;
    const m = itemAt(line);
    return !!m && !(inParagraph && /\d/.test(m[2]) && parseInt(m[2], 10) !== 1);
  }

  function blocks(lines, depth) {
    const out = [];
    if (depth > MAX_DEPTH) return [el("p", null, inlineLines(lines, depth))];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      let m = FENCE.exec(line);
      if (m) {
        const fence = m[1];
        const body = [];
        i++;
        while (i < lines.length && !(lines[i].trim().startsWith(fence[0].repeat(fence.length)) && /^[`~]+\s*$/.test(lines[i].trim()))) body.push(lines[i++]);
        i++;
        out.push(el("pre", null, [el("code", null, [body.join("\n")])]));
        continue;
      }
      m = HEADING.exec(line);
      if (m) {
        // 화면 제목(h1)·절 제목(h2) 아래에 들어가므로 h3부터 쓴다.
        out.push(el("h" + Math.min(m[1].length + 2, 6), { class: "md-h" }, inline(m[2] || "", depth)));
        i++;
        continue;
      }
      if (QUOTE.test(line)) {
        const body = [];
        while (i < lines.length && QUOTE.test(lines[i])) body.push(QUOTE.exec(lines[i++])[1].replace(/^ +/, ""));
        out.push(el("blockquote", null, blocks(body, depth + 1)));
        continue;
      }
      if (isTableStart(lines, i)) {
        const head = splitRow(lines[i]);
        const align = splitRow(lines[i + 1]).map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : ""));
        // CSP가 인라인 style을 막으므로 정렬은 클래스로 준다.
        const cell = (tag, text, k) => el(tag, align[k] ? { class: "md-" + align[k] } : null, inline(text, depth));
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          const cells = splitRow(lines[i++]);
          rows.push(el("tr", null, head.map((_, k) => cell("td", cells[k] || "", k))));
        }
        // 가로로 넘치면 키보드로도 스크롤하도록 초점을 받는 영역으로 둔다.
        out.push(el("div", { class: "md-table", tabindex: "0", role: "region", "aria-label": "표: " + head.join(", ").slice(0, 60) }, [el("table", null, [
          el("thead", null, [el("tr", null, head.map((text, k) => cell("th", text, k)))]),
          el("tbody", null, rows)])]));
        continue;
      }
      m = itemAt(line);
      if (m) {
        const ordered = /\d/.test(m[2]);
        const items = [];
        while (i < lines.length) {
          const im = itemAt(lines[i]);
          if (!im || /\d/.test(im[2]) !== ordered) break;
          const indent = im[1].length;
          const content = [im[3]];
          const inner = indent + im[2].length + 1;
          i++;
          while (i < lines.length) {
            const next = lines[i];
            if (!next.trim()) {
              // 빈 줄 뒤가 같은 항목의 들여쓴 줄이면 항목에 포함한다.
              const after = lines[i + 1];
              if (after !== undefined && after.trim() && after.length - after.trimStart().length > indent) { content.push(""); i++; continue; }
              // 빈 줄 뒤에 같은 종류의 항목이 오면 같은 목록으로 잇는다.
              let k = i + 1;
              while (k < lines.length && !lines[k].trim()) k++; // 빈 줄이 여러 개여도 같은 목록으로 잇는다
              const nextItem = k < lines.length && itemAt(lines[k]);
              if (nextItem && /\d/.test(nextItem[2]) === ordered) i = k;
              break;
            }
            const lead = next.length - next.trimStart().length;
            // 하위 항목은 이 항목의 내용 들여쓰기만큼 들어가야 한다(1~3칸 들여쓴 항목은 형제 항목).
            if (lead > indent && !(lead < inner && itemAt(next))) { content.push(next.slice(Math.min(lead, inner))); i++; continue; }
            if (startsBlock(lines, i)) break; // 같은 단계의 다음 항목(번호와 무관)도 여기서 끊는다
            content.push(next); i++; // 이어지는 줄(들여쓰기 없음)
          }
          const parts = blocks(content, depth + 1);
          // 짧은 항목은 문단 대신 글자만 넣는다.
          const first = parts[0];
          items.push(el("li", null, first && first.tagName === "P" ? [...first.childNodes, ...parts.slice(1)] : parts));
        }
        const start = ordered ? parseInt(m[2], 10) : 1;
        out.push(el(ordered ? "ol" : "ul", ordered && start !== 1 ? { start: String(start) } : null, items));
        continue;
      }
      const para = [];
      while (i < lines.length && lines[i].trim() && !(para.length && startsBlock(lines, i, true))) para.push(lines[i++]);
      out.push(el("p", null, inlineLines(para, depth)));
    }
    return out;
  }

  function render(text) {
    const lines = String(text == null ? "" : text).replace(/\r\n?/g, "\n").split("\n");
    return el("div", { class: "md" }, blocks(lines, 0));
  }

  window.OntologyMarkdown = { render };
})();
