// Release notes are written by strangers. This turns a small part of Markdown into elements, never into HTML text:
// whatever is not understood stays visible as plain text, and nothing in it can run.
export function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "class") e.className = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...kids.flat(9).filter((x) => x !== null && x !== undefined && x !== false && x !== ""));
  return e;
}

const web = (url) => { try { const u = new URL(url); return u.protocol === "https:" ? u.href : null; } catch { return null; } };
export const link = (url, ...kids) => (web(url) ? h("a", { href: web(url), rel: "noopener noreferrer nofollow", target: "_blank" }, ...kids) : h("span", null, ...kids));

const INLINE = /(`+)([^`]+?)\1|\*\*([^*]+)\*\*|__([^_]+)__|!?\[([^\]]*)\]\(\s*<?([^\s)>]+)>?[^)]*\)|(https:\/\/[^\s<>)\]]+)/g;

export function inline(text) {
  const out = [];
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    out.push(text.slice(at, m.index));
    if (m[2] !== undefined) out.push(h("code", null, m[2]));
    else if (m[3] || m[4]) out.push(h("strong", null, ...inline(m[3] || m[4])));
    else if (m[6] !== undefined) out.push(m[5] ? link(m[6], ...inline(m[5])) : "");
    else out.push(link(m[7], m[7].replace(/^https:\/\/github\.com\/[^/]+\/[^/]+\/(pull|issues)\/(\d+)$/, "#$2").replace(/^https:\/\/(www\.)?/, "")));
    at = m.index + m[0].length;
  }
  out.push(text.slice(at));
  return out;
}

export function markdown(text) {
  const out = h("div", { class: "prose" });
  const lines = text.replace(/\r/g, "").replace(/<!--[\s\S]*?-->/g, "").replace(/<\/?[a-z][^>]*>/gi, "").split("\n");
  let list = null, para = [];
  const flush = () => { if (para.length) out.append(h("p", null, ...inline(para.join(" ")))); para = []; };
  for (let i = 0; i < lines.length; i++) {
    const t = lines[i];
    let m;
    if (/^\s*(```|~~~)/.test(t)) {
      flush(); list = null;
      const code = [];
      while (++i < lines.length && !/^\s*(```|~~~)/.test(lines[i])) code.push(lines[i]);
      out.append(h("pre", null, h("code", null, code.join("\n"))));
    } else if ((m = t.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*$/))) {
      flush(); list = null;
      out.append(h(m[1].length < 3 ? "h3" : m[1].length === 3 ? "h4" : "h5", null, ...inline(m[2])));
    } else if ((m = t.match(/^\s*(?:([-*+])|(\d+)[.)])\s+(.*)/))) {
      flush();
      const kind = m[1] ? "UL" : "OL";
      if (!list || list.tagName !== kind) { list = document.createElement(kind); out.append(list); }
      list.append(h("li", null, ...inline(m[3])));
    } else if (!t.trim() || /^\s*([-*_])(\s*\1){2,}\s*$/.test(t)) {
      flush();
      if (!t.trim() && list && !/^\s*([-*+]|\d+[.)])\s/.test(lines[i + 1] || "")) list = null;
    } else if (list && /^\s{2,}/.test(t)) {
      list.lastChild.append(" ", ...inline(t.trim()));
    } else { list = null; para.push(t.trim()); }
  }
  flush();
  return out;
}
