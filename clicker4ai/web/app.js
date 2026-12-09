/* Clicker4AI — mobile SPA. No dependencies. */
"use strict";

// ---------------------------------------------------------------- utilities

const $ = (sel, root) => (root || document).querySelector(sel);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "html") node.innerHTML = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined) node.setAttribute(k, v);
    }
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined) continue;
    node.append(c.nodeType ? c : document.createTextNode(c));
  }
  return node;
}

const esc = (s) =>
  String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

function relTime(ms) {
  if (!ms) return "";
  const d = Date.now() - ms;
  if (d < 60e3) return t("time.now");
  if (d < 3600e3) return t("time.minutes_short", { n: Math.floor(d / 60e3) });
  if (d < 86400e3) return t("time.hours_short", { n: Math.floor(d / 3600e3) });
  return t("time.days_short", { n: Math.floor(d / 86400e3) });
}

// A session's last activity, green while its prompt cache is likely warm:
// the next message then reads the cache instead of rewriting the whole
// context. Assumes the 1 h TTL; in usage overage it drops to 5 min, which
// the app cannot see. `hasCtx` false (nothing sent yet) means no cache.
const CACHE_TTL_MS = 3600e3;
const isWarm = (ms) => !!ms && Date.now() - ms < CACHE_TTL_MS;

function ageSpan(ms, hasCtx) {
  const span = el("span", { class: "age", "data-ts": String(ms || 0) });
  if (hasCtx) span.dataset.cache = "1";
  return paintAge(span);
}

// the one place the text and the green are decided, at render and per tick
function paintAge(span) {
  const ms = Number(span.dataset.ts);
  span.textContent = relTime(ms);
  span.classList.toggle("warm", !!span.dataset.cache && isWarm(ms));
  return span;
}

// the times on screen age without a re-render (and the green runs out)
setInterval(() => document.querySelectorAll(".age[data-ts]").forEach(paintAge), 60e3);

// rate-limit windows as the SDK names them (string keys, see i18n.js)
const USAGE_WINDOWS = {
  five_hour: "usage.five_hour",
  seven_day: "usage.seven_day",
  seven_day_opus: "usage.seven_day_opus",
  seven_day_sonnet: "usage.seven_day_sonnet",
  overage: "usage.overage",
};

// resets_at is a unix timestamp (seconds, older payloads may send ms). Within
// a day the clock time is what you want to know; past that, add the weekday.
function fmtReset(ts) {
  if (!ts) return "";
  const d = new Date(ts < 1e12 ? ts * 1000 : ts);
  if (isNaN(d)) return "";
  const hm = d.toLocaleTimeString(I18N.lang, { hour: "2-digit", minute: "2-digit" });
  const away = d - Date.now();
  if (away <= 0) return t("time.now");
  if (away < 86400e3) return hm;
  return d.toLocaleDateString(I18N.lang, { weekday: "short" }) + " " + hm;
}

function fmtCost(v) {
  if (v === null || v === undefined) return "";
  return "$" + (v < 10 ? v.toFixed(2) : v.toFixed(0));
}

function fmtTokens(n) {
  if (n === null || n === undefined) return "";
  return n >= 1000 ? Math.round(n / 1000) + "k" : String(n);
}

function copyText(text) {
  return navigator.clipboard?.writeText(text)
    .then(() => toast(t("copy.done")), () => toast(t("copy.failed"), true))
    ?? toast(t("copy.needs_https"), true);
}

// ⧉ on a code block copies the block. One listener for every block md()
// makes (chat, plan, /btw); capture, so the tap does nothing else.
document.addEventListener("click", (e) => {
  const b = e.target.closest?.(".code-copy");
  if (!b) return;
  e.stopPropagation();
  copyText(b.parentElement.querySelector("code").textContent);
}, true);

// [text](#heading) in md() scrolls to that heading of the same text; a real
// #fragment would go through the app's hash routing. Slugs as GitHub's.
const mdSlug = (s) => s.trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s/g, "-");
document.addEventListener("click", (e) => {
  const a = e.target.closest?.("a.md-anchor");
  if (!a) return;
  e.preventDefault();
  let want = a.dataset.anchor;
  try { want = decodeURIComponent(want); } catch {}
  want = want.toLowerCase();
  const root = a.closest(".m-assist") || document;
  [...root.querySelectorAll("h1, h2, h3, h4")].find((h) => mdSlug(h.textContent) === want)
    ?.scrollIntoView({ block: "start", behavior: "smooth" });
});

// Minimal markdown renderer (escape-first, safe). codeBlocks is shared with
// a nested call (quote body), so placeholders cut out above still resolve.
function md(src, codeBlocks = []) {
  if (!src) return "";
  src = String(src).replace(/( *)```([^\n`]*)\n([\s\S]*?)[ \t]*```/g, (_, ind, lang, body) => {
    // a fence indented under a list item: its lines carry that indent too
    if (ind) body = body.replace(new RegExp(`^ {1,${ind.length}}`, "gm"), "");
    codeBlocks.push(`<div class="code-wrap"><pre><code>${esc(body.replace(/\n$/, ""))}</code></pre>`
      + `<button type="button" class="code-copy" aria-label="${esc(t("copy.label"))}"></button></div>`);
    return `${ind}\u0000B${codeBlocks.length - 1}\u0000`;
  });

  const inline = (text) => {
    const spans = [];
    text = text.replace(/`([^`]+)`/g, (_, c) => {
      spans.push(`<code>${esc(c)}</code>`);
      return `\u0000S${spans.length - 1}\u0000`;
    });
    text = esc(text)
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/&lt;br\s*\/?&gt;/gi, "<br>")
      .replace(/\[([^\]]+)\]\(#([^)\s]+)\)/g, '<a href="#" class="md-anchor" data-anchor="$2">$1</a>')
      .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener">$1</a>');
    return text.replace(/\u0000S(\d+)\u0000/g, (_, i) => spans[i]);
  };

  const lines = src.split("\n");
  const out = [];
  // open lists, outermost first: {type: "ul"|"ol", indent}; each has an
  // open <li>, so a deeper item nests inside it
  const lists = [];
  let para = [];
  const indentOf = (s) => s.match(/^[ \t]*/)[0].replace(/\t/g, "    ").length;
  const itemRe = /^([-*+]|\d+[.)])\s+(.*)$/;

  const flushPara = () => {
    // a single newline is a line break, as in the terminal: Claude Code
    // writes for it and never wraps prose by hand (measured)
    if (para.length) { out.push(`<p>${inline(para.join("\n")).replace(/\n/g, "<br>")}</p>`); para = []; }
  };
  const closeTop = () => { out.push(`</li></${lists.pop().type}>`); };
  const flushList = () => { while (lists.length) closeTop(); };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const t = line.trim();
    const indent = indentOf(line);

    if (/^\u0000B\d+\u0000$/.test(t)) {
      flushPara();
      // an indented code block stays in its list item
      if (!(lists.length && indent > 0)) flushList();
      out.push(t); continue;
    }
    if (!t) {
      flushPara();
      // a blank line between items (or before an item's indented text)
      // keeps the list, so its numbers run on
      let j = i + 1;
      while (j < lines.length && !lines[j].trim()) j++;
      const next = lines[j] ?? "";
      if (lists.length && !(itemRe.test(next.trim()) || indentOf(next) > 0)) flushList();
      continue;
    }

    // table
    if (t.startsWith("|") && lines[i + 1] && /^\|?[\s:|-]+\|?$/.test(lines[i + 1].trim())
        && lines[i + 1].includes("-")) {
      flushPara(); flushList();
      const cells = (row) => row.replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      let html = "<table><tr>" + cells(t).map((c) => `<th>${c}</th>`).join("") + "</tr>";
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        html += "<tr>" + cells(lines[i].trim()).map((c) => `<td>${c}</td>`).join("") + "</tr>";
        i++;
      }
      i--;
      out.push(html + "</table>"); continue;
    }

    const h = t.match(/^(#{1,4})\s+(.*)$/);
    if (h) { flushPara(); flushList(); out.push(`<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`); continue; }
    if (/^(-{3,}|\*{3,})$/.test(t)) { flushPara(); flushList(); out.push("<hr>"); continue; }
    if (t.startsWith(">")) {
      flushPara(); flushList();
      // the > lines in a row are one quote, rendered as markdown of its own
      // (lists, paragraphs, headings); keeps indent so nested items nest
      const q = [line.replace(/^\s*>\s?/, "")];
      while (lines[i + 1]?.trim().startsWith(">")) q.push(lines[++i].replace(/^\s*>\s?/, ""));
      out.push(`<blockquote>${md(q.join("\n"), codeBlocks)}</blockquote>`);
      continue;
    }

    const item = t.match(itemRe);
    if (item) {
      flushPara();
      const type = /^\d/.test(item[1]) ? "ol" : "ul";
      while (lists.length && lists[lists.length - 1].indent > indent) closeTop();
      const top = lists[lists.length - 1];
      if (top && top.indent === indent && top.type !== type) closeTop();
      const same = lists[lists.length - 1];
      if (same && same.indent === indent) {
        out.push("</li>");
      } else {
        // a list that starts at 3 (or goes on after text) keeps its number
        const n = parseInt(item[1], 10);
        out.push(type === "ol" && n !== 1 ? `<ol start="${n}">` : `<${type}>`);
        lists.push({ type, indent });
      }
      out.push(`<li>${inline(item[2])}`);
      continue;
    }
    // text under an item: indented, or straight after it with no blank line
    const afterBlank = !lines[i - 1]?.trim();
    if (lists.length && (indent > 0 || !afterBlank)) {
      out.push(afterBlank ? `<p>${inline(t)}</p>` : `<br>${inline(t)}`);
      continue;
    }
    flushList();
    para.push(line);
  }
  flushPara(); flushList();
  return out.join("\n").replace(/\u0000B(\d+)\u0000/g, (_, i) => codeBlocks[i]);
}

// ---------------------------------------------------------------- state

const S = {
  authed: false,
  nodes: [],           // the hub's nodes (hello, state, "nodes" pushes)
  fnode: null,         // the node whose folders the folder screens show
  projectsBy: {},      // node -> {list, at}
  libraryBy: {},       // node -> {lib, at}
  incognitoNodes: [],  // nodes this device may open its incognito chat on
  view: null,          // {name, ...params}
  sessions: [],
  tabs: [],            // sids open as tabs (insertion order)
  lastTab: null,       // sid of the most recently viewed tab
  events: {},          // sid -> [persisted events]
  seqs: {},            // sid -> last persisted seq
  meta: {},            // sid -> merged meta
  status: {},          // sid -> {state, detail}
  context: {},         // sid -> context usage
  btw: {},             // sid -> side questions (/btw), newest last
  subs: new Set(),
  wsUp: false,
  serverError: false,   // last ws close was 4503 (devices.json unreadable)
  defaults: { models: ["default", "opus", "sonnet", "haiku"], modes: ["default", "acceptEdits", "plan", "auto"],
    incognito_modes: ["default", "auto"] },
  home: "",
  library: null,
  libraryAt: 0,
  projects: null,
  projectsAt: 0,
  passkey: { available: false, has_credentials: false, device_passkey: false },
  assets: null,        // frontend stamp this page booted with (see checkAssets)
  locked: false,       // session asleep: the cookie is fine, a passkey wakes it
  passkeyGate: false,  // the device must register a passkey before anything else
  requirePasskey: false,
  elevatedUntil: 0,    // ms; a step-up confirmation is good until then
};

// Both per node: each node has its own folders, ~/.claude and MCP config.
// S.library / S.projects stay the folder node's (the drawer counts them).
const _libPromise = {};
function loadLibrary(node = folderNode()) {
  const c = S.libraryBy[node];
  if (c && Date.now() - c.at < 15000) return Promise.resolve(c.lib);
  if (!_libPromise[node]) {
    _libPromise[node] = T.rpc("library", onNode({}, node))
      .then((lib) => {
        S.libraryBy[node] = { lib, at: Date.now() };
        if (node === folderNode()) S.library = lib;
        return lib;
      })
      .finally(() => { delete _libPromise[node]; });
  }
  return _libPromise[node];
}

const _projPromise = {};
function loadProjects(node = folderNode()) {
  const c = S.projectsBy[node];
  if (c && Date.now() - c.at < 30000) return Promise.resolve(c.list);
  if (!_projPromise[node]) {
    _projPromise[node] = T.rpc("projects.recent", onNode({}, node))
      .then(({ projects }) => {
        S.projectsBy[node] = { list: projects, at: Date.now() };
        if (node === folderNode()) S.projects = projects;
        return projects;
      })
      .finally(() => { delete _projPromise[node]; });
  }
  return _projPromise[node];
}

const chatUI = {
  sid: null, byTool: {}, byReq: {}, provText: [], provThink: [], msgs: null,
  // a chunked transcript render in progress: its sid, and the live events
  // that arrived meanwhile (drawn after it, in order)
  rendering: null, pending: [],
};
// sid -> older events the server left out of a first attach (config attach_tail)
const hiddenBefore = {};

// ---------------------------------------------------------------- tabs state

function loadTabs() {
  try { S.tabs = JSON.parse(localStorage.getItem("c4ai_tabs") || "[]"); } catch { S.tabs = []; }
  if (!Array.isArray(S.tabs)) S.tabs = [];
  S.lastTab = localStorage.getItem("c4ai_tab_active") || null;
  // pinned tabs: shown first, skipped by "close all" (this device only)
  try { S.tabPins = JSON.parse(localStorage.getItem("c4ai_tab_pins") || "[]"); } catch { S.tabPins = []; }
  if (!Array.isArray(S.tabPins)) S.tabPins = [];
}

function saveTabs() {
  localStorage.setItem("c4ai_tabs", JSON.stringify(S.tabs));
  if (S.lastTab) localStorage.setItem("c4ai_tab_active", S.lastTab);
  else localStorage.removeItem("c4ai_tab_active");
  if (S.tabPins.length) localStorage.setItem("c4ai_tab_pins", JSON.stringify(S.tabPins));
  else localStorage.removeItem("c4ai_tab_pins");
}

// drop tabs whose session no longer exists, and pins of tabs gone
function pruneTabs() {
  const live = new Set(S.sessions.map((s) => s.sid));
  const next = S.tabs.filter((sid) => live.has(sid));
  const pins = S.tabPins.filter((sid) => next.includes(sid));
  if (next.length !== S.tabs.length || pins.length !== S.tabPins.length) {
    S.tabs = next; S.tabPins = pins; saveTabs();
  }
}

const tabPinned = (sid) => S.tabPins.includes(sid);

function toggleTabPin(sid) {
  S.tabPins = tabPinned(sid) ? S.tabPins.filter((t) => t !== sid) : [...S.tabPins, sid];
  saveTabs();
}

// Pinned past sessions in a project's list, { claude session_id: project
// path }. Not pruned: the list holds only the newest sessions, so one
// missing from it may still exist.
const PAST_PINS_KEY = "c4ai_past_pins";

function loadPastPins() {
  try {
    const p = JSON.parse(localStorage.getItem(PAST_PINS_KEY) || "{}");
    return p && typeof p === "object" && !Array.isArray(p) ? p : {};
  } catch { return {}; }
}

function savePastPins(p) {
  if (Object.keys(p).length) localStorage.setItem(PAST_PINS_KEY, JSON.stringify(p));
  else localStorage.removeItem(PAST_PINS_KEY);
}

// Pinned projects, first on Home and in Projects: a list of `node:path`,
// so a pin belongs to one node's folder. Ones saved before nodes are plain
// paths: migrateSids() gives them the local node's prefix (an older server
// names no node, and then they stay plain).
const PROJECT_PINS_KEY = "c4ai_project_pins";

function loadProjectPinKeys() {
  try {
    const p = JSON.parse(localStorage.getItem(PROJECT_PINS_KEY) || "[]");
    return Array.isArray(p) ? p.filter((x) => typeof x === "string") : [];
  } catch { return []; }
}

function saveProjectPinKeys(keys) {
  if (keys.length) localStorage.setItem(PROJECT_PINS_KEY, JSON.stringify(keys));
  else localStorage.removeItem(PROJECT_PINS_KEY);
}

const projectPinKey = (node, path) => (node ? `${node}:${path}` : path);

// the paths pinned on one node
function loadProjectPins(node = folderNode()) {
  const pre = node ? node + ":" : "";
  return loadProjectPinKeys()
    .filter((k) => (node ? k.startsWith(pre) : k.startsWith("/")))
    .map((k) => k.slice(pre.length));
}

function toggleProjectPin(path, node = folderNode()) {
  const keys = loadProjectPinKeys();
  const key = projectPinKey(node, path);
  saveProjectPinKeys(keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key]);
}

// The server lists the recent projects only: a pinned one outside them is
// added by its path (no activity figures); pinned ones come first, each
// group in the server's order (most recent first)
function withPinnedProjects(projects, node = folderNode()) {
  const pins = loadProjectPins(node);
  const known = new Set(projects.map((p) => p.path));
  const extra = pins.filter((path) => !known.has(path)).map((path) => ({
    path, name: path.split("/").pop() || path, exists: true, last_active_ms: null, session_count: 0 }));
  return [...projects, ...extra].sort((a, b) => pins.includes(b.path) - pins.includes(a.path));
}

// the 📌 toggle at the right of a list row (a span: the row is a button).
// It flips itself; the row keeps its place until the list is entered again,
// so a row unpinned by mistake does not jump away before it can be found.
function pinToggle(on, onToggle) {
  const pin = el("span", { class: "item-pin" + (on ? " on" : ""), role: "button",
    "aria-label": on ? t("pin.unpin") : t("pin.pin"), onclick: (e) => {
      e.stopPropagation(); onToggle();
      on = !on;
      pin.classList.toggle("on", on);
      pin.setAttribute("aria-label", on ? t("pin.unpin") : t("pin.pin"));
    } }, "📌");
  return pin;
}

// Unsent text per session, so switching tabs, a reload or iOS killing the
// app in the background loses nothing. Kept in localStorage — on this
// device only, erased on sign out — except an incognito chat's (or one not
// yet in the session list), which lives in memory only: nothing typed there
// stays on the device.
const DRAFTS_KEY = "c4ai_drafts";
const memDrafts = {};

function loadDrafts() {
  try {
    const d = JSON.parse(localStorage.getItem(DRAFTS_KEY) || "{}");
    return d && typeof d === "object" && !Array.isArray(d) ? d : {};
  } catch { return {}; }
}

function draftInMemory(sid) {
  return S.sessions.find((s) => s.sid === sid)?.incognito !== false;
}

function getDraft(sid) {
  return memDrafts[sid] ?? loadDrafts()[sid] ?? "";
}

function setDraft(sid, text) {
  const d = loadDrafts();
  delete memDrafts[sid];
  delete d[sid];
  if (text.trim()) {
    if (draftInMemory(sid)) memDrafts[sid] = text; else d[sid] = text;
  }
  try {
    if (Object.keys(d).length) localStorage.setItem(DRAFTS_KEY, JSON.stringify(d));
    else localStorage.removeItem(DRAFTS_KEY);
  } catch {}
}

// drop drafts of sessions this device no longer sees (deleted, ended,
// or outside its folders now)
function pruneDrafts() {
  const live = new Set(S.sessions.map((s) => s.sid));
  const d = loadDrafts();
  const keep = Object.keys(d).filter((sid) => live.has(sid));
  if (keep.length === Object.keys(d).length) return;
  if (keep.length) localStorage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(keep.map((k) => [k, d[k]]))));
  else localStorage.removeItem(DRAFTS_KEY);
}

// Session ids are `node:sid`. Ones saved before nodes (Tabs, pins, drafts,
// a #/chat/ or #/term/ link) have no prefix and mean the local node: they get
// its prefix once the server names it (hello, state). An older server names
// none, and then nothing changes.
function qualifySid(sid) {
  return S.localNode && typeof sid === "string" && sid && !sid.includes(":")
    ? `${S.localNode}:${sid}` : sid;
}

function migrateSids(node) {
  if (!node) return;
  S.localNode = node;
  const q = qualifySid;
  const before = JSON.stringify([S.tabs, S.tabPins, S.lastTab]);
  S.tabs = S.tabs.map(q); S.tabPins = S.tabPins.map(q); S.lastTab = q(S.lastTab);
  if (JSON.stringify([S.tabs, S.tabPins, S.lastTab]) !== before) saveTabs();
  const pinKeys = loadProjectPinKeys();
  if (pinKeys.some((k) => k.startsWith("/"))) {
    try {
      saveProjectPinKeys([...new Set(pinKeys.map((k) => (k.startsWith("/") ? projectPinKey(node, k) : k)))]);
    } catch {}
  }
  const d = loadDrafts();
  if (Object.keys(d).some((k) => q(k) !== k)) {
    try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(Object.entries(d).map(([k, v]) => [q(k), v])))); } catch {}
  }
  for (const k of Object.keys(memDrafts)) {
    if (q(k) !== k) { memDrafts[q(k)] = memDrafts[k]; delete memDrafts[k]; }
  }
  const m = (location.hash || "").match(/^#\/(chat|term)\/([^:]+)$/);
  if (m) history.replaceState(history.state, "", `#/${m[1]}/${q(m[2])}`);
  if (isSessionView(S.view)) S.view = { ...S.view, sid: q(S.view.sid) };
  // a page that stayed open over the server's restart holds chats, events
  // and seqs under the old ids: start again from what was just saved
  if ([...S.subs, ...Object.keys(S.events)].some((k) => q(k) !== k)) location.reload();
}

// A device's folders for the Devices screen: null = all; else one entry
// per node ({name, paths}, paths null = the whole node), or plain paths
// from a server older than nodes
function deviceFolders(roots) {
  if (!roots) return t("devices.folders_all");
  if (!roots.length) return t("devices.folders_none");
  const named = (S.nodes || []).length > 1;
  return roots.map((r) => typeof r === "string" ? shortPath(r)
    : (named ? r.name + ": " : "") + (r.paths ? r.paths.map(shortPath).join(", ") : t("devices.folders_all")))
    .join(named ? "; " : ", ");
}

// the node a session runs on, shown once there is more than one; while it
// is away, also since when (the card itself is greyed)
function nodeTag(s) {
  if ((S.nodes || []).length < 2 || !s.node_name) return null;
  const down = nodeDownText(nodeOf(s.sid));
  return s.node_name + (down ? " (" + down + ")" : "") + " · ";
}

// A line that never wraps or cuts: it shows in full, and when the card is too
// narrow for it, it glides to its end and back (a marquee). Lines that fit
// stay still. armMarquees measures once the card is in the page.
const MARQUEE_SPEED = 30;   // px per second
function marq(...parts) {
  return el("div", { class: "marq" }, el("span", { class: "marq-in" }, ...parts));
}

function armMarquees(root) {
  for (const m of (root || document).querySelectorAll(".marq")) {
    const inner = m.firstElementChild;
    const over = inner ? Math.ceil(inner.scrollWidth - m.clientWidth) : 0;
    if (over > 1 && m.clientWidth > 0) {
      // the glide takes a third of the cycle each way; the rest is a pause
      m.style.setProperty("--dx", -over + "px");
      m.style.setProperty("--dur", Math.max(6, over / MARQUEE_SPEED * 3) + "s");
      m.title = inner.textContent;
      m.classList.add("run");
    } else {
      m.classList.remove("run");
      m.removeAttribute("title");
    }
  }
}

// a turned phone or a resized window changes what fits
let marqueeTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(marqueeTimer);
  marqueeTimer = setTimeout(() => armMarquees(document.getElementById("view")), 150);
});

// ---- nodes (remote.py): the hub lists them in hello and state and pushes
// "nodes" when one comes, goes or changes; a remote one may be offline or
// updating ("update": connected with other code, nothing routed to it)
function nodeOf(sid) {
  const i = typeof sid === "string" ? sid.indexOf(":") : -1;
  return i > 0 ? sid.slice(0, i) : S.localNode;
}
function nodeById(id) { return (S.nodes || []).find((n) => n.id === id) || null; }
// a node the list does not know (a server older than nodes) counts as up
function nodeUp(id) {
  const n = nodeById(id);
  return !n || (n.status ? n.status === "online" : n.online !== false);
}
function nodeLocked(id, lock) { return !!nodeById(id)?.locks?.includes(lock); }
function nodeName(id) { return nodeById(id)?.name || id || ""; }
function nodeDownText(id) {
  const n = nodeById(id);
  if (!n || nodeUp(id)) return "";
  if (n.status === "update") return t("node.updating");
  if (n.status === "connecting") return t("node.connecting");
  return n.since ? t("node.offline_since", { age: relTime(n.since * 1000) }) : t("node.offline");
}
function sessionDown(sid) { return !nodeUp(nodeOf(sid)); }
// what the device may do with files on a node: its grant, unless the
// node's owner switched files (or upload) off there
function canFilesOn(node) { return S.canFiles && !nodeLocked(node, "files"); }
function canUploadOn(node) {
  return S.canUpload && !nodeLocked(node, "files") && !nodeLocked(node, "upload");
}
function canTerminalOn(node) { return S.canTerminal && !nodeLocked(node, "terminal"); }
function canTrueViewOn(node, s) { return backendCaps(node, s && s.backend).terminal; }
// move and trash: only on nodes where the device has every folder (a
// server without the list judges by the flag alone)
function canManageProjectsOn(node) {
  return S.manageProjectsNodes
    ? S.manageProjectsNodes.includes(node || S.localNode) : S.canManageProjects;
}

// The node whose folders the folder screens (projects, browse, library,
// Agent SDK) show: picked with nodeSwitch(), remembered on this device. A
// project, files or search screen carries its own (view.node).
const FNODE_KEY = "c4ai_folder_node";
function folderNode() {
  let id = S.fnode;
  if (!id) { try { id = localStorage.getItem(FNODE_KEY); } catch {} }
  return id && nodeById(id) ? id : S.localNode;
}
function setFolderNode(id) {
  S.fnode = id;
  S.projects = S.projectsBy[id]?.list || null;
  S.library = S.libraryBy[id]?.lib || null;
  try { localStorage.setItem(FNODE_KEY, id); } catch {}
}
// the node a screen works on: its own, its session's, else the local one
function viewNode(view = S.view) {
  if (view?.node) return view.node;
  if (view?.sid) return nodeOf(view.sid);
  if (view?.from) return nodeOf(view.from);
  return S.localNode;
}
// params for a call on `node`; the local one needs no "node"
function onNode(params = {}, node = folderNode()) {
  return node && node !== S.localNode ? { ...params, node } : params;
}
// a view on `node`, naming it only when it is not the local one
function withViewNode(view, node) {
  return node && node !== S.localNode ? { ...view, node } : view;
}
// One button per node, shown when there is more than one; an offline or
// updating node is greyed and cannot be picked
function nodeSwitch(current, onPick) {
  if ((S.nodes || []).length < 2) return null;
  return el("div", { class: "a-buttons node-switch" }, S.nodes.map((n) => {
    const up = nodeUp(n.id);
    return el("button", { class: "btn small" + (n.id === current ? " primary" : "") + (up ? "" : " node-off"),
      disabled: up ? null : "", onclick: () => { if (n.id !== current) onPick(n.id); } },
      n.name + (up ? "" : " · " + nodeDownText(n.id)));
  }));
}

// What depends on the nodes up (where this device may open its incognito
// chat) or may have changed on another device (the SDK dot: an update done
// there) is asked again.
let _stateRefresh = null;
function refreshState() {
  clearTimeout(_stateRefresh);
  _stateRefresh = setTimeout(() => {
    T.rpc("state").then((st) => {
      S.incognitoNodes = Array.isArray(st.incognito_nodes) ? st.incognito_nodes : [];
      S.canIncognito = !!st.can_incognito;
      setSdkAttention(!!st.sdk_attention);
      S.loginWarnings = Array.isArray(st.login_warnings) ? st.login_warnings : [];
      // model lists change as runners start (sessions.py note_models); an
      // offline node keeps the list it gave last
      if (st.defaults) S.defaults = st.defaults;
      S.nodeDefaults = { ...S.nodeDefaults, ...(st.node_defaults || {}) };
      if (S.view?.name === "home") renderHome();
    }).catch(() => {});
  }, 500);
}

// A node came, went or changed: what shows nodes is drawn again; a screen
// with typing in progress (search, files) is left alone.
function onNodesChanged() {
  refreshState();
  const v = S.view?.name;
  if (v === "home") renderHome();
  else if (v === "sessions") renderSessions();
  else if (v === "tabs") renderTabs();
  else if (v === "projects") renderProjects();
  else if (v === "sdk") renderSdk();
  else if (v === "chat") { updateChatHeader(); updateNodeBar(S.view.sid); }
  updateTabsAlert();
}

function closeTab(sid) {
  S.tabs = S.tabs.filter((t) => t !== sid);
  S.tabPins = S.tabPins.filter((t) => t !== sid);
  if (S.lastTab === sid) S.lastTab = S.tabs[S.tabs.length - 1] || null;
  saveTabs();
  unsubscribe(sid);
}

loadTabs();

// ---------------------------------------------------------------- api
// REST is only used for auth (/api/login, /api/logout).
// Everything else rides the transport as rpc over the control channel.

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  if (res.status === 401) { S.authed = false; nav({ name: "login" }); throw new Error("unauthorized"); }
  if (res.status === 423) { showLock(); throw new Error("locked"); }
  if (res.status === 428) { showPasskeyGate(); throw new Error("passkey required"); }
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// ---------------------------------------------------------------- transport

let T = null; // LocalTransport, set during boot (see transport.js)

function wsSend(obj) {
  if (T && T.send(obj)) return true;
  toast(t("conn.not_connected"), true);
  return false;
}

function onTransportStatus(st) {
  S.wsUp = !!st.up;
  updateConnUI();
  if (!st.up) restoreUnacked();
  if (st.locked) { showLock(); return; }
  if (st.passkeyRequired) { showPasskeyGate(); return; }
  if (st.authRequired) { S.authed = false; nav({ name: "login" }); return; }
  if (st.badOrigin) {
    // a proxy that rewrites Host or Origin; bringing the app back tries again
    toast(t("conn.bad_origin"), true);
    return;
  }
  if (st.serverError) {
    S.serverError = true;
    if (S.authed) renderUnreachable();   // boot shows it on its own
    return;
  }
  if (st.up && S.serverError) {
    S.serverError = false;
    if (S.authed) render();
  }
  if (st.up) {
    for (const sid of S.subs) {
      T.send({ type: "attach", session_id: sid, since_seq: S.seqs[sid] || 0 });
    }
  }
}

// Back after a longer absence the page may have been frozen past the idle
// lock: reconnect at once so the lock screen shows before the next tap,
// instead of swallowing whatever that tap was.
let hiddenAt = 0;
// In a chat every character goes into the message box (typeIntoChat);
// Esc there switches to the shortcuts until the next click or tap.
let shortcutsIn = null;   // sid of the chat in shortcut mode
let fitViewport = null;   // the iOS keyboard fit, set below
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    hiddenAt = Date.now();
    // iPadOS gives a field focused when the app went away the focus back,
    // but only sometimes its keyboard session: the caret blinks and keys go
    // nowhere. So the field lets go now, and back in a chat the first key
    // focuses the message box during the key press (typeIntoChat).
    shortcutsIn = null;
    if (APPLE_TOUCH && isTyping(document.activeElement)) {
      document.activeElement.blur();
    }
    return;
  }
  // iOS sends no viewport event on the way back, so #app may keep the
  // keyboard's old fit (caret drawn a line off, taps landing beside ☰)
  if (fitViewport) { fitViewport(); setTimeout(fitViewport, 400); }
  noteSeen();
  const away = hiddenAt ? Date.now() - hiddenAt : 0;
  hiddenAt = 0;
  if (!S.authed || !T) return;
  if (away > 20000) T.reconnect(); else T.connect();
});

// The page keeps running the app.js it loaded, so a frontend edit is
// invisible until something reloads it. The server stamps
// the frontend files in every hello; a stamp that differs from the one we
// booted with means this page is stale.
function checkAssets(stamp) {
  if (!stamp) return;
  if (!S.assets) { S.assets = stamp; return; }
  if (S.assets === stamp || $("#update-pill")) return;
  // inside #app, which follows the area above the keyboard
  $("#app").append(el("button", {
    class: "update-pill", id: "update-pill",
    onclick: () => location.reload(),
  }, t("app.new_version")));
}

function handleWS(msg) {
  switch (msg.type) {
    case "sessions":
      for (const s2 of msg.sessions || []) {
        if (s2.state === "working" || s2.state === "starting") { delete pendingSend[s2.sid]; delete pendingImages[s2.sid]; }
      }
      S.sessions = msg.sessions || [];
      for (const s of S.sessions) S.status[s.sid] = { state: s.state, detail: s.detail, asks: !!s.asks };
      if (S.view?.name === "home") renderHome();
      if (S.view?.name === "sessions") renderSessions();
      if (S.view?.name === "tabs") renderTabs();
      if (S.view?.name === "chat") { updateChatHeader(); updateStatusLine(); }
      if (S.view?.name === "term") updateTermHeader();
      updateTabsAlert();
      break;
    case "attached": {
      const sid = msg.session_id;
      if (msg.snapshot) upsertSession(msg.snapshot);
      if (msg.meta) S.meta[sid] = { ...(S.meta[sid] || {}), ...msg.meta };
      if (msg.context) S.context[sid] = msg.context;
      if (msg.status) S.status[sid] = msg.status;
      if (msg.btw) { S.btw[sid] = msg.btw; btwUI.draw?.(sid); }
      const evs = msg.events || [];
      // the first attach sends only the newest events (config attach_tail);
      // `hidden` says how many older ones the transcript still holds
      if (msg.hidden > 0) hiddenBefore[sid] = msg.hidden;
      else delete hiddenBefore[sid];
      if (!S.events[sid]) S.events[sid] = [];
      for (const ev of evs) {
        S.events[sid].push(ev);
        if (ev.seq) S.seqs[sid] = ev.seq;
        applyEventToState(sid, ev);
      }
      const rewound = evs.some((ev) => ev.kind === "rewound");
      if (S.view?.name === "chat" && S.view.sid === sid) {
        // a first attach (hidden, or the log was empty before) is a fresh
        // transcript; a later one only carries the gap, so it is appended
        if (msg.hidden > 0 || evs.length === S.events[sid].length || rewound) {
          renderChatTranscript(sid);
        } else {
          for (const ev of evs) renderLiveEvent(sid, ev);
        }
        updateChatHeader(); updateStatusLine();
      }
      break;
    }
    case "event": {
      const sid = msg.session_id;
      const ev = msg.ev || {};
      if (ev.seq) {
        if ((S.seqs[sid] || 0) >= ev.seq) break; // duplicate
        S.seqs[sid] = ev.seq;
        (S.events[sid] = S.events[sid] || []).push(ev);
      }
      applyEventToState(sid, ev);
      if (S.view?.name === "chat" && S.view.sid === sid) {
        if (ev.kind === "rewound") renderChatTranscript(sid);
        else renderLiveEvent(sid, ev);
        updateChatHeader();
      }
      break;
    }
    case "nodes": {
      S.nodes = msg.nodes || [];
      // a remote node's restart keeps the hub's socket, so no hello: it is
      // back once it went away and is online again
      const r = S.sdkRestarting;
      if (r && r.node !== S.localNode) {
        if (!nodeUp(r.node)) r.down = true;
        else if (r.down) {
          S.sdkRestarting = null;
          toast(t("sdk.server_restarted"));
          if (S.authed && S.view?.name === "sdk") renderSdk();
        }
      }
      onNodesChanged();
      break;
    }
    case "hello":
      checkAssets(msg.assets);
      S.serverVersion = msg.version || "";
      S.nodes = msg.nodes || [];
      migrateSids(msg.node);
      if (Number.isInteger(msg.rewind_max)) rewindMax = msg.rewind_max;
      // back after a restart the Agent SDK page asked for (or one it waited
      // for): say so and show the versions the new process runs
      if (S.sdkRestarting) {
        S.sdkRestarting = null;
        toast(t("sdk.server_restarted"));
      }
      if (S.authed && S.view?.name === "sdk") renderSdk();
      // a reconnect: the SDK may have been updated from another device
      if (S.authed) refreshState();
      break;
    // A page that stays connected never sees another hello, so the stamp also
    // rides the 25s keepalive: a frontend edit shows up within one ping.
    case "pong":
      checkAssets(msg.assets);
      break;
    case "error":
      // the server refused an action that needs a fresh confirmation
      if (msg.code === "stepup_required") {
        S.elevatedUntil = 0;
        // an "Always" the server refused: the request still waits, so the
        // card gets its buttons back
        const card = msg.ref && chatUI.byReq?.[msg.ref];
        if (card && !card.classList.contains("resolved")) {
          card._always = false;
          card.querySelectorAll(".a-buttons button").forEach((b) => { b.disabled = false; });
        }
      }
      if (msg.code === "runner_limit") {
        // The message goes back into the box at once, so neither "OK, I'll
        // wait" nor closing the sheet loses it. Stopping a session sends it.
        const r = restorePending(msg.ref);
        runnerLimitSheet(msg, () => resendPending(msg.ref, r));
        break;
      }
      if (msg.code === "untrusted") {
        // as with the limit: trusting the folder sends it
        const r = restorePending(msg.ref);
        trustSheet(msg, () => resendPending(msg.ref, r), nodeOf(msg.ref));
        break;
      }
      if (msg.code === "no_session") {
        // erased meanwhile (the incognito sweep, the CLI): a reconnect
        // re-attaches every chat opened before, so the stale one goes
        // quietly; only the chat on screen says so and leaves
        const sid = msg.ref;
        S.subs.delete(sid);
        delete S.events[sid]; delete S.seqs[sid]; delete S.status[sid];
        if (!(isSessionView(S.view) && S.view.sid === sid)) break;
        toast(msg.message || t("common.error"), true);
        nav({ name: "home" });
        break;
      }
      if (msg.code === "quiet_hours" || msg.code === "term_opening" || msg.code === "bad_images"
          || msg.code === "node_offline" || msg.code === "node_draining"
          || msg.code === "folder_busy" || msg.code === "unknown_command") {
        // refused before it reached Claude: the message goes back into the box
        restorePending(msg.ref);
      }
      toast(msg.message || t("common.error"), true);
      break;
  }
}

function upsertSession(snap) {
  const i = S.sessions.findIndex((s) => s.sid === snap.sid);
  if (i >= 0) S.sessions[i] = snap; else S.sessions.unshift(snap);
}

function applyEventToState(sid, ev) {
  switch (ev.kind) {
    case "status":
      S.status[sid] = { state: ev.state, detail: ev.detail, asks: !!ev.asks };
      if (S.view?.name === "chat" && S.view.sid === sid) updateStatusLine();
      updateTabsAlert();
      break;
    case "meta": S.meta[sid] = { ...(S.meta[sid] || {}), ...ev }; break;
    case "commands": S.meta[sid] = { ...(S.meta[sid] || {}), commands: ev.commands }; break;
    case "context": {
      S.context[sid] = ev;
      // an SDK figure is current: the snapshot (which ctxOf prefers) takes
      // it now rather than at the next sessions update
      const s = S.sessions.find((x) => x.sid === sid);
      if (s) { s.context_tokens = ev.total_tokens; s.context_pct = ev.percentage; }
      if (S.view?.name === "chat" && S.view.sid === sid) updateChatHeader();
      break;
    }
    case "btw": S.btw[sid] = ev.items || []; btwUI.draw?.(sid); break;
    // "edit from here": what this client holds from from_seq on is gone
    case "rewound":
      S.events[sid] = (S.events[sid] || []).filter((e) => !(e.seq >= ev.from_seq && e.seq < ev.seq));
      break;
  }
}

function subscribe(sid) {
  if (S.subs.has(sid)) return;
  S.subs.add(sid);
  // if the socket is down, T.send reconnects and onTransportStatus
  // re-attaches every S.subs entry once it is up again
  if (T) T.send({ type: "attach", session_id: sid, since_seq: S.seqs[sid] || 0 });
}

// A closed tab stops the server's stream and drops what it had here;
// opening the chat again attaches from scratch. Its status falls back to
// the session list's, which keeps coming for every session.
function unsubscribe(sid) {
  if (!S.subs.has(sid) || (isSessionView(S.view) && S.view.sid === sid)) return;
  S.subs.delete(sid);
  delete S.events[sid]; delete S.seqs[sid]; delete S.status[sid];
  T?.send({ type: "detach", session_id: sid });
}

// ---------------------------------------------------------------- router

// a session screen: its chat or its True View
const isSessionView = (v) => !!v && (v.name === "chat" || v.name === "term");

// ‹, ⌫ and the iOS edge swipe undo the last step: back goes to the previous
// screen, back again returns to where you were. History holds just those
// two entries (history.state.d: 1 = there is a previous screen under this
// one); going back swaps them. A session's chat and its True View are one
// screen. The menu, on every screen, is the way anywhere else.
const LIST_VIEWS = ["sessions", "projects", "skills", "commands", "agents", "mcp"];

S.depth = 0;
let afterRewind = null;
// The file viewer is a sheet with a history entry of its own (same URL,
// state.viewer): back closes just the viewer, the next back works as
// before. Closing it any other way drops the entry (closeSheet), and that
// history.back() must not route anywhere: popstates until this time pass.
S.viewerOpen = false;
let skipPopUntil = 0;

function viewerHistory() {
  S.depth += 1;
  history.pushState({ d: S.depth, viewer: 1 }, "");
  S.viewerOpen = true;
}

function viewHash(view) {
  // &n=: a folder screen on another node than the local one
  const n = view.node ? `&n=${encodeURIComponent(view.node)}` : "";
  return view.name === "chat" ? `#/chat/${view.sid}`
    : view.name === "term" ? `#/term/${view.sid}`
    : view.name === "project" ? `#/project?${encodeURIComponent(view.path)}${n}`
    : view.name === "files" ? `#/files?${encodeURIComponent(view.path || "")}${n}`
    : view.name === "search" ? `#/search?${encodeURIComponent(view.q || "")}`
      + (view.path ? `&p=${encodeURIComponent(view.path)}` : "") + n
    : `#/${view.name}`;
}

// "path&n=node" (the node part optional) → [path, node or undefined]
function splitNodeArg(raw) {
  const [a, n] = raw.split("&n=");
  return [a, n];
}

// view.sub: the files screen opened from a chat (/files), an entry on top
// of the chat like the viewer's: back closes it without the swap, so the
// chat's own way back stays
const histState = (view) => (view.sub ? { d: S.depth, sub: 1 } : { d: S.depth });
function histPush(view) { S.depth += 1; history.pushState(histState(view), "", viewHash(view)); }
function histReplace(view) { history.replaceState(histState(view), "", viewHash(view)); }

// go back `steps` entries, then run `then` instead of the normal popstate
// render; the timer covers a popstate that never comes
function rewind(steps, then) {
  if (steps <= 0) { then(); return; }
  const run = () => { if (afterRewind === run) { afterRewind = null; S.depth = history.state?.d ?? 0; then(); } };
  afterRewind = run;
  history.go(-steps);
  setTimeout(run, 1000);
}

function nav(view) {
  // the viewer's entry goes first, then the usual step from the screen under it
  if (S.viewerOpen) { S.viewerOpen = false; closeSheet(); rewind(1, () => nav(view)); return; }
  kbdReset();
  closeSheet();
  closeDrawer();
  // signed out: the hash stays, so signing in again lands on the same screen
  if (view.name === "login") { S.view = view; render(); return; }
  const prev = S.view;
  const show = () => { S.view = view; render(); };
  if (isSessionView(prev) && isSessionView(view) && prev.sid === view.sid) { histReplace(view); show(); return; }
  if (location.hash === viewHash(view)) { show(); return; }
  // the screen being left is the only one kept under the new one
  rewind(S.depth, () => {
    // a /files left for elsewhere is an ordinary screen under the new one
    if (prev && prev.name !== "login") histReplace(prev.sub ? { ...prev, sub: false } : prev);
    histPush(view); show();
  });
}

// ‹ and ⌫, as the edge swipe; with nothing to go back to (first screen
// after a start), home
function goBack() {
  if (S.depth > 0) { history.back(); return; }
  if (S.view?.name !== "home") nav({ name: "home" });
}

function routeFromHash() {
  const h = location.hash || "#/home";
  if (h.startsWith("#/chat/")) return { name: "chat", sid: qualifySid(h.slice(7)) };
  if (h.startsWith("#/term/")) return { name: "term", sid: qualifySid(h.slice(7)) };
  if (h.startsWith("#/tabs")) return { name: "tabs" };
  if (h.startsWith("#/devices")) return { name: "devices" };
  if (h.startsWith("#/sdk")) return { name: "sdk" };
  // a hand-edited hash may not decode; such a link falls back to home
  const decode = (s) => { try { return decodeURIComponent(s); } catch { return null; } };
  if (h.startsWith("#/project?")) {
    const [rawPath, rawN] = splitNodeArg(h.slice(10));
    const path = decode(rawPath), node = rawN ? decode(rawN) : null;
    return path === null ? { name: "home" } : withViewNode({ name: "project", path }, node);
  }
  if (h.startsWith("#/files?")) {
    const [rawPath, rawN] = splitNodeArg(h.slice(8));
    const path = decode(rawPath), node = rawN ? decode(rawN) : null;
    if (path === null) return { name: "home" };
    return withViewNode(history.state?.sub ? { name: "files", path, sub: true } : { name: "files", path }, node);
  }
  if (h.startsWith("#/search")) {
    // &p=: one project's sessions (the field on its screen)
    const [rest, rawN] = splitNodeArg(h.startsWith("#/search?") ? h.slice(9) : "");
    const [rawQ, rawP] = rest.split("&p=");
    const q = decode(rawQ), path = rawP ? decode(rawP) : null;
    return path ? withViewNode({ name: "search", q: q || "", path }, rawN ? decode(rawN) : null)
      : { name: "search", q: q || "" };
  }
  for (const name of LIST_VIEWS) if (h.startsWith("#/" + name)) return { name };
  if (h.startsWith("#/new")) return { name: "projects" };
  if (h.startsWith("#/library")) return { name: "skills" };
  return { name: "home" };
}

window.addEventListener("popstate", () => {
  if (afterRewind) { afterRewind(); return; }
  if (Date.now() < skipPopUntil) { skipPopUntil = 0; return; }
  if (S.viewerOpen) {   // back on the file viewer: close it, stay put
    S.viewerOpen = false;
    S.depth = history.state?.d ?? 0;
    kbdReset(); closeSheet();
    return;
  }
  if (history.state?.viewer) {   // forward onto a closed viewer's entry
    skipPopUntil = Date.now() + 1000;
    history.back();
    return;
  }
  const left = S.view;
  if (left?.sub && !history.state?.sub) {   // back from /files: the chat, no swap
    S.depth = history.state?.d ?? 0;
    kbdReset(); closeSheet(); closeDrawer();
    S.view = routeFromHash();
    render();
    return;
  }
  if (history.state?.sub && left?.name !== "files") {   // forward onto a closed /files
    skipPopUntil = Date.now() + 1000;
    history.back();
    return;
  }
  let to = routeFromHash();
  S.depth = history.state?.d ?? 0;
  kbdReset(); closeSheet(); closeDrawer();
  // back into a session deleted meanwhile (here or on another device)
  if (isSessionView(to) && !S.sessions.some((s) => s.sid === to.sid)) to = { name: "sessions" };
  // swap: the screen just left becomes the one to go back to
  if (S.authed && left && left.name !== "login") { histReplace(left); histPush(to); }
  else histReplace(to);
  S.view = to;
  render();
});

// ---------------------------------------------------------------- shell

function setTopbar(...nodes) {
  const tb = $("#topbar");
  tb.replaceChildren(...nodes);
}

function backBtn() {
  return el("button", { class: "tb-btn", onclick: goBack }, "‹");
}

function menuBtn() {
  return el("button", { class: "tb-btn menu", "aria-label": t("menu.open"),
    onclick: () => { if (drawerOpen()) closeDrawer(); else openDrawer(); } },
    el("span", { class: "m-glyph" }, "❯"),
    S.sdkAttention ? el("span", { class: "attn-dot" }) : null);
}

// the menu button stays on top of the open drawer, turned to ❮, and closes it
function setMenuBtn(open) {
  const b = $("#topbar .menu");
  if (!b) return;
  b.classList.toggle("open", open);
  b.setAttribute("aria-label", open ? t("menu.close") : t("menu.open"));
  b.querySelector(".m-glyph").textContent = open ? "❮" : "❯";
}

// the dot on the menu button; the drawer reads S.sdkAttention when it opens
function setSdkAttention(on) {
  S.sdkAttention = on;
  const b = $("#topbar .menu");
  if (!b) return;
  const dot = b.querySelector(".attn-dot");
  if (on && !dot) b.append(el("span", { class: "attn-dot" }));
  else if (!on && dot) dot.remove();
}

function tbTitle(text) {
  return el("div", { class: "tb-title" }, el("span", { class: "crumb" }, text));
}

// Safari-style top-right button: open-tab count in a rounded square
function tabsBtn() {
  return el("button", { class: "tb-btn tabs-btn" + (tabsAwaiting() ? " alert" : ""),
    "aria-label": t("tabs.open"),
    onclick: () => nav({ name: "tabs" }) },
    el("span", { class: "tabs-count" }, String(S.tabs.length)));
}

// A session open as a tab on this device waits for an approval, or its
// finished turn ended in a question nobody has opened yet — other than the
// one on screen, whose approval card or question is already in view
function tabAwaiting(sid) {
  const cur = isSessionView(S.view) ? S.view.sid : null;
  return sid !== cur && S.tabs.includes(sid) && !sessionDown(sid)
    && (S.status[sid]?.state === "awaiting" || asksYou(sid));
}

// The turn is over and its last text asks something (server's call: ends in "?")
function asksYou(sid) {
  const st = S.status[sid];
  return !!st?.asks && !["working", "awaiting", "starting", "compacting"].includes(st.state);
}

// The question on screen counts as read on every device: they stop pulsing.
// Not while the page is hidden or covered by the lock screen.
const seenSent = {};
function noteSeen() {
  const sid = isSessionView(S.view) ? S.view.sid : null;
  if (!sid || !asksYou(sid) || !T || document.hidden || S.locked || S.passkeyGate || !S.authed) return;
  if (Date.now() - (seenSent[sid] || 0) < 3000) return;
  seenSent[sid] = Date.now();
  T.send({ type: "seen", session_id: sid });
}

// Everything that stands for one session and pulses with it: the session
// cards (home, sessions list), the Tabs cards and a project's past sessions
// held by a runner
const SESSION_ROWS = ".s-card[data-sid], .tab-card[data-sid], .item[data-sid]";

// The Tabs button pulses for such a tab unless a row of that session is
// actually on screen — then the row pulses instead
function tabsAwaiting() {
  const seen = new Set([...document.querySelectorAll(SESSION_ROWS)]
    .filter((c) => c._seen).map((c) => c.dataset.sid));
  return S.tabs.some((sid) => tabAwaiting(sid) && !seen.has(sid));
}

function updateTabsAlert() {
  noteSeen();
  for (const c of document.querySelectorAll(SESSION_ROWS)) c.classList.toggle("alert", tabAwaiting(c.dataset.sid));
  const on = tabsAwaiting();
  for (const b of document.querySelectorAll(".tabs-btn")) b.classList.toggle("alert", on);
}

// Which session cards are on screen: scrolled into view and, in the home
// carousel, not swiped aside (the observer counts clipping by ancestors)
let cardObserver = null;
function observeCards() {
  cardObserver?.disconnect();
  cardObserver = new IntersectionObserver((entries) => {
    for (const e of entries) e.target._seen = e.isIntersecting;
    updateTabsAlert();
  }, { threshold: 0.5 });
  for (const c of document.querySelectorAll("#view :is(" + SESSION_ROWS + ")")) cardObserver.observe(c);
}

function updateConnUI() {
  const pill = $("#conn-pill");
  if (pill) pill.style.display = S.wsUp ? "none" : "block";
  if (S.view?.name === "chat") updateStatusLine();
}

function render() {
  // the lock, gate and login screens replace an open terminal too
  if (S.locked || S.passkeyGate || !S.authed || S.view?.name !== "term") disposeTerm();
  if (S.locked) { renderLock(); return; }
  if (S.passkeyGate) { renderPasskeyGate(); return; }
  if (!S.authed) { renderLogin(); return; }
  switch (S.view?.name) {
    case "chat": renderChat(S.view.sid); break;
    case "term": renderTerm(S.view.sid); break;
    case "tabs": renderTabs(); break;
    case "project": renderProject(S.view.path); break;
    case "files": renderFiles(S.view.path); break;
    case "search": renderSearch(); break;
    case "sessions": renderSessions(); break;
    case "projects": renderProjects(); break;
    case "devices": renderDevices(); break;
    case "trash": renderTrash(); break;
    case "sdk": renderSdk(); break;
    case "skills": case "commands": case "agents": case "mcp":
      renderLibraryList(S.view.name); break;
    default: renderHome();
  }
  noteSeen();
}

// ---------------------------------------------------------------- drawer

// label: a string key (see i18n.js)
const NAV_TABS = [
  { name: "sessions", label: "nav.sessions", icon: "❯" },
  { name: "projects", label: "nav.projects", icon: "▤" },
  { name: "agents", label: "nav.agents", icon: "⑃" },
  { name: "commands", label: "nav.commands", icon: "⌘" },
  { name: "mcp", label: "nav.mcp", icon: "⚡" },
  { name: "skills", label: "nav.skills", icon: "◆" },
];

function navCount(name) {
  if (name === "sessions") return S.sessions.length;
  if (name === "projects") return (S.projects || []).filter((p) => p.exists).length;
  const lib = S.library;
  if (!lib) return "";
  return { skills: lib.skills.length, commands: lib.commands.length,
    agents: lib.agents.length, mcp: lib.mcp_servers.length }[name] ?? "";
}

function openDrawer() {
  closeDrawer();
  const active = S.view?.name;
  const backdrop = el("div", { class: "drawer-backdrop",
    onclick: (e) => { if (e.target === backdrop) closeDrawer(); } });
  const items = [{ name: "home", label: "nav.home", icon: "⌂" },
    { name: "search", label: "nav.search", icon: "⌕" }, ...NAV_TABS,
    { name: "devices", label: "nav.devices", icon: "⎔" },
    // folders moved to the trash (projtrash.py): the grant's devices only
    S.canManageProjects ? { name: "trash", label: "nav.trash", icon: "✕" } : null,
    // the SDK is the server's, so only a device that manages it sees this
    S.canManage ? { name: "sdk", label: "nav.sdk", icon: "⟳", dot: S.sdkAttention } : null,
    Object.keys(I18N.languages).length > 1
      ? { name: "language", label: "nav.language", icon: "⌥", act: languageSheet,
        count: I18N.languages[I18N.lang] } : null]
    .filter(Boolean);
  backdrop.append(el("aside", { class: "drawer" },
    // the name does what Home does
    el("div", { class: "drawer-head", role: "button", onclick: () => nav({ name: "home" }) },
      "Clicker4AI"),
    el("nav", { class: "drawer-nav" },
      items.map((it) => el("button", {
        class: "nav-item" + (active === it.name ? " on" : ""),
        onclick: () => (it.act ? it.act() : nav({ name: it.name })),
      },
        el("span", { class: "n-icon" }, it.icon),
        el("span", { class: "n-label" }, t(it.label)),
        it.dot ? el("span", { class: "attn-dot" }) : null,
        el("span", { class: "n-count" }, String(it.count ?? (navCount(it.name) || "")))))),
    el("div", { class: "drawer-foot" },
      el("span", { class: S.wsUp ? "conn-ok" : "conn-bad" }, S.wsUp ? t("conn.connected") : t("conn.offline")),
      S.passkeyDevice ? el("button", { class: "foot-btn", onclick: doLock }, t("menu.lock")) : null,
      el("button", { class: "foot-btn", onclick: () => confirmSheet(t("signout.title"),
        S.passkeyDevice ? t("signout.body_passkey") : t("signout.body_code"),
        doLogout) }, t("menu.sign_out"))),
    legalLine()));
  $("#drawer-root").append(backdrop);
  setMenuBtn(true);
  loadLibrary().then(() => {
    // fill in counts once the library arrives
    if (!$("#drawer-root").children.length) return;
    backdrop.querySelectorAll(".nav-item").forEach((btn, i) => {
      const c = btn.querySelector(".n-count");
      if (c && items[i].count == null) c.textContent = String(navCount(items[i].name) || "");
    });
  }).catch(() => {});
}

// The app's language, on this device only (i18n.js); the page reloads in it
function languageSheet() {
  closeDrawer();
  sheet(t("nav.language"), Object.entries(I18N.languages).map(([code, name]) => ({
    icon: code === I18N.lang ? "✓" : " ",
    label: name,
    action: () => { if (code !== I18N.lang) setLang(code); },
  })));
}

const drawerOpen = () => $("#drawer-root").children.length > 0;
function closeDrawer() { $("#drawer-root").replaceChildren(); setMenuBtn(false); }

async function doLogout() {
  try { await api("/api/logout", { method: "POST" }); } catch {}
  localStorage.removeItem("bcrc_token"); // legacy cleanup
  localStorage.removeItem(DRAFTS_KEY);
  for (const k of Object.keys(memDrafts)) delete memDrafts[k];
  S.authed = false;
  S.locked = false;
  S.passkeyGate = false;
  closeDrawer(); closeSheet();
  try { T?.close(); } catch {}
  T = null;
  renderLogin();
}


// ---------------------------------------------------------------- agent sdk
// The server's claude-agent-sdk against the `claude` CLI its sessions run
// (clicker4ai/sdk_update.py). Installing and restarting need the manage grant
// and a fresh passkey confirmation; the server re-checks both.

async function sdkCall(method, params, reason) {
  params = onNode(params, folderNode());
  try {
    return await T.rpc(method, params);
  } catch (e) {
    if (e.code !== "stepup_required") throw e;
    S.elevatedUntil = 0;
    if (!await ensureStepUp(reason, true)) return null;
    return T.rpc(method, params);
  }
}

// Until the node is back (hello for the local one, a "nodes" message for a
// remote one → renderSdk) the page says what is going on, on that node only.
function sdkRestartingView(node) {
  if (node) S.sdkRestarting = { node, down: false };
  if (S.view?.name !== "sdk") return;
  $("#view").replaceChildren(el("div", { class: "pad sdk-page" },
    nodeSwitch(folderNode(), (id) => { setFolderNode(id); renderSdk(); }),
    el("div", { class: "empty" }, t("sdk.restarting"))));
}

async function renderSdk(check) {
  if (S.sdkRestarting?.node === folderNode()) { sdkRestartingView(); return; }
  setTopbar(menuBtn(), tbTitle(t("nav.sdk")), tabsBtn());
  const view = $("#view");
  if (!view.querySelector(".sdk-page")) {
    view.replaceChildren(el("div", { class: "pad sdk-page" }, el("div", { class: "empty" }, t("common.loading"))));
  }
  // each node has its own SDK and CLI
  const fnode = folderNode();
  const sw = () => nodeSwitch(fnode, (id) => { setFolderNode(id); view.replaceChildren(); renderSdk(); });
  let st;
  try {
    if (!nodeUp(fnode)) throw new Error(t("node.offline_named", { name: nodeName(fnode) }));
    st = await T.rpc("sdk.status", onNode(check ? { check: true } : {}, fnode));
  } catch (e) {
    if (S.view?.name === "sdk") view.replaceChildren(el("div", { class: "pad sdk-page" }, sw(), el("div", { class: "empty" }, e.message)));
    return;
  }
  if (S.view?.name !== "sdk" || folderNode() !== fnode) return;
  if (nodeLocked(fnode, "updates")) {
    view.replaceChildren(el("div", { class: "pad sdk-page" }, sw(),
      el("div", { class: "empty" }, t("node.updates_locked", { name: nodeName(fnode) }))));
    return;
  }
  const attn = st.update_available || st.cli_update_available || st.restart_pending;
  if (attn !== S.sdkAttention) {
    S.sdkAttention = attn;
    setTopbar(menuBtn(), tbTitle(t("nav.sdk")), tabsBtn());
  }
  const drift = st.system_cli && st.bundled_cli && st.system_cli !== st.bundled_cli;
  const li = st.last_install, lc = st.last_cli_update;
  const actions = [];
  // on a line of its own: inside the button row "Check now" squeezed it
  let progress = null;
  if (st.installing || st.cli_updating) {
    progress = el("div", { class: "empty" },
      st.installing ? t("sdk.installing", { v: st.installing }) : t("sdk.cli_updating", { v: st.cli_latest }));
    setTimeout(() => { if (S.view?.name === "sdk") renderSdk(); }, 2000);
  } else if (st.update_available && st.can_install) {
    // both on offer (they usually come out together): one confirmation, the
    // server runs pip and then `claude update`, the CLI only if pip worked
    if (st.cli_update_available) actions.push(el("button", { class: "btn primary", onclick: () => confirmSheet(
      t("sdk.both_title", { sdk: st.latest, cli: st.cli_latest }),
      t("sdk.both_body"),
      async () => {
        const r = await sdkCall("sdk.install", { version: st.latest, cli: st.cli_latest },
          t("sdk.reason_both"));
        if (r) renderSdk();
      }) }, t("sdk.update_both")));
    actions.push(el("button", { class: "btn primary", onclick: () => confirmSheet(
      t("sdk.install_title", { v: st.latest }),
      t("sdk.install_body"),
      async () => {
        const r = await sdkCall("sdk.install", { version: st.latest }, t("sdk.reason_sdk"));
        if (r) renderSdk();
      }) }, t("sdk.install", { v: st.latest })));
  } else if (st.update_available) {
    actions.push(el("div", { class: "empty" }, t("sdk.no_pip")),
      el("pre", { class: "sdk-cmd" }, st.hint));
  }
  if (st.cli_update_available && !st.installing && !st.cli_updating) {
    actions.push(el("button", { class: "btn primary", onclick: () => confirmSheet(
      t("sdk.cli_title", { v: st.cli_latest }),
      t("sdk.cli_body"),
      async () => {
        const r = await sdkCall("sdk.cli_update", { version: st.cli_latest }, t("sdk.reason_cli"));
        if (r) renderSdk();
      }) }, t("sdk.update_cli", { v: st.cli_latest })));
  }
  if (st.restart_pending && !st.installing && !st.cli_updating) {
    if (!st.can_restart) {
      actions.push(el("div", { class: "empty" },
        t("sdk.no_supervisor")));
    } else {
      const busy = st.busy ? t("sdk.busy", { n: st.busy }) + " " : "";
      actions.push(el("button", { class: "btn", onclick: () => confirmSheet(t("sdk.restart_title"),
        busy + t("sdk.restart_body"),
        async () => {
          const r = await sdkCall("sdk.restart", { when: "now" }, t("sdk.reason_restart"));
          if (r) sdkRestartingView(folderNode());
        }) }, t("sdk.restart_now")));
      actions.push(st.restart_when_idle
        ? el("button", { class: "btn", onclick: async () => {
            try { await T.rpc("sdk.restart", onNode({ when: "cancel" }, folderNode())); } catch (e) { toast(e.message, true); }
            renderSdk();
          } }, t("sdk.restart_idle_cancel"))
        : el("button", { class: "btn", onclick: async () => {
            try {
              if (await sdkCall("sdk.restart", { when: "idle" }, t("sdk.reason_restart"))) renderSdk();
            } catch (e) { toast(e.message, true); }
          } }, t("sdk.restart_idle")));
    }
  }
  view.replaceChildren(el("div", { class: "pad sdk-page" }, sw(),
    el("div", { class: "eyebrow" }, t("sdk.versions")),
    kvRow(t("sdk.kv_server"), S.serverVersion),
    kvRow(t("sdk.kv_cli"), st.system_cli),
    kvRow(t("sdk.kv_cli_newest", { channel: st.cli_channel }), st.cli_latest),
    kvRow(t("sdk.kv_sdk_running"), st.loaded),
    st.installed !== st.loaded ? kvRow(t("sdk.kv_sdk_installed"), st.installed) : null,
    kvRow(t("sdk.kv_sdk_tested"), st.bundled_cli),
    kvRow(t("sdk.kv_sdk_newest", { range: st.range }), st.latest),
    kvRow(t("sdk.kv_checked"), st.checked_at ? relTime(st.checked_at * 1000) : ""),
    st.error ? el("div", { class: "empty" }, st.error) : null,
    progress,
    // right under the versions: below the install messages (tall .empty
    // padding) the restart buttons fell off an iPad screen
    // no "Check now" while installing: the page refreshes itself every 2 s
    el("div", { class: "a-buttons" }, ...actions,
      st.installing || st.cli_updating ? null
        : el("button", { class: "btn", onclick: () => renderSdk(true) }, t("sdk.check_now"))),
    el("div", { class: "empty" },
      st.update_available ? t("sdk.update_available", { from: st.installed, to: st.latest }) + " "
        : st.latest ? t("sdk.up_to_date") + " " : "",
      !drift ? ""
        : st.system_cli.localeCompare(st.bundled_cli, undefined, { numeric: true }) > 0
          ? t("sdk.cli_ahead", { cli: st.system_cli, tested: st.bundled_cli })
          : t("sdk.cli_behind", { cli: st.system_cli, tested: st.bundled_cli })),
    li ? el("div", { class: li.ok ? "empty" : "empty sdk-err" }, li.message) : null,
    lc ? el("div", { class: lc.ok ? "empty" : "empty sdk-err" }, lc.message) : null,
    st.restart_when_idle ? el("div", { class: "empty" },
      t("sdk.restart_idle_note")) : null,
    el("div", { class: "empty" }, ...tn("sdk.same_cli", { cmd: el("code", null, "c4ai sdk [update|update-cli]") }))));
}

// ---------------------------------------------------------------- shared components

// Large, readable list row. side may be a string or array of lines.
// pin: a trailing control of its own (a span: a button cannot hold one)
function bigItem({ icon, title, badge, sub, extra, side, mono, onclick, key, sid, pin }) {
  const sides = side == null ? [] : (Array.isArray(side) ? side : [side]).filter(Boolean);
  // sid: the row stands for that session and pulses with it (SESSION_ROWS)
  return el("button", { class: "item" + (sid && tabAwaiting(sid) ? " alert" : ""), onclick,
    "data-kbd": key, "data-sid": sid || null },
    icon ? el("span", { class: "item-icon" }, icon) : null,
    el("div", { class: "item-main" },
      el("div", { class: "item-title" + (mono ? " mono" : "") },
        el("span", { class: "item-name" }, title), badge || null),
      sub ? el("div", { class: "item-sub" }, sub) : null, extra || null),
    sides.length ? el("div", { class: "item-side" }, sides.map((x) => el("div", null, x))) : null,
    pin || null);
}

// Search input + filtered list; filters items on every keystroke.
function searchableList({ items, keys, toNode, placeholder, empty }) {
  const input = el("input", { class: "search-input", type: "search",
    placeholder: placeholder || t("common.search"), autocapitalize: "none", autocorrect: "off" });
  const list = el("div", { class: "item-list" });
  const draw = () => {
    const f = input.value.trim().toLowerCase();
    const vis = f
      ? items.filter((it) => keys.some((k) => String(it[k] || "").toLowerCase().includes(f)))
      : items;
    list.replaceChildren(...(vis.length ? vis.map(toNode)
      : [el("div", { class: "empty" }, empty || t("common.nothing_found"))]));
  };
  input.addEventListener("input", draw);
  draw();
  return { node: el("div", null, input, list), input };
}

function scopeBadge(it) {
  return el("span", { class: "badge " + it.scope }, it.scope + (it.source ? ":" + it.source : ""));
}

function kvRow(k, v) {
  return el("div", { class: "kv" },
    el("span", { class: "kv-k" }, k),
    el("span", { class: "kv-v" }, v || "—"));
}

const shortPath = (p) => (p || "").replace(S.home, "~");

// ---------------------------------------------------------------- login

// AGPL §5(d) "Appropriate Legal Notices" for the app's own screens (menu,
// login, lock, passkey gate). A fork that runs modified code for others
// points "source code" at its own repository (§13). The version is unknown
// until the first hello.
const SOURCE_URL = "https://github.com/kosio-labs/clicker4ai";
function legalLine() {
  const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener" }, text);
  return el("div", { class: "legal-line" },
    el("div", null, "Clicker4AI" + (S.serverVersion ? " " + S.serverVersion : "") + " · © 2026 ",
      link("https://github.com/kosio-labs", "Kosio")),
    el("div", null, link(SOURCE_URL + "/blob/main/LICENSE", "AGPL-3.0"), t("legal.no_warranty"),
      link(SOURCE_URL, t("legal.source"))));
}

// A full-screen box (login, lock, gate) with the legal line at the bottom.
function gateView(box) {
  $("#view").replaceChildren(el("div", { class: "gate-screen" }, box, legalLine()));
}

function renderLogin() {
  setTopbar();
  const onEnter = (e) => { if (e.key === "Enter") doLogin(); };
  gateView(
    el("div", { class: "login-box" },
      el("div", { class: "glyph" }, "❯_"),
      el("h1", null, "Clicker4AI"),
      el("p", null, ...tn("login.intro", { cmd: el("code", null, "c4ai pair") })),
      el("input", { type: "text", placeholder: "XXXXX-XXXXX", id: "pair-code",
        autocapitalize: "characters", autocorrect: "off", autocomplete: "one-time-code",
        spellcheck: "false", maxlength: "16", onkeydown: onEnter }),
      el("input", { type: "text", placeholder: t("login.device_name"), id: "pair-name",
        autocorrect: "off", maxlength: "64", onkeydown: onEnter }),
      el("button", { class: "btn primary", onclick: doLogin }, t("login.connect")),
      el("div", { class: "login-alt", id: "login-alt" }),
      el("div", { class: "login-err", id: "login-err" })
    )
  );
  // the passkey button only appears where it can actually work
  loadPasskeyStatus().then((st) => {
    if (S.authed || !$("#login-alt")) return;
    if (!st.available || !st.has_credentials || !hasWebAuthn()) return;
    $("#login-alt").replaceChildren(
      el("div", { class: "login-or" }, t("login.or")),
      el("button", { class: "btn", onclick: doPasskeyLogin }, t("login.with_passkey")));
  }).catch(() => {});
}

async function doPasskeyLogin() {
  try {
    await passkeyLogin($("#pair-name")?.value.trim());
    S.elevatedUntil = Date.now() + 240e3;
    await boot();
  } catch (e) {
    if (e && e.name === "NotAllowedError") return;   // cancelled on the phone
    if (/unknown passkey/i.test(e.message || "")) {
      signalUnknownPasskey(e.credentialId);
      $("#login-err").textContent = t("login.passkey_removed");
      return;
    }
    $("#login-err").textContent = e.message || t("login.passkey_failed");
  }
}

// Redeem a one-time pairing code; the server sets the device cookie.
async function redeemCode(code, name) {
  const r = await fetch("/api/login", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, name: name || "" }),
  });
  if (r.ok) return;
  if (r.status === 429) throw new Error(t("login.too_many"));
  throw new Error(t("login.bad_code"));
}

async function doLogin() {
  const code = $("#pair-code").value.trim();
  if (!code) return;
  try {
    await redeemCode(code, $("#pair-name").value.trim());
    await boot();
  } catch (e) {
    $("#login-err").textContent = e.message || t("login.failed");
  }
}

// ---------------------------------------------------------------- passkeys
// WebAuthn: a second way in (login without a pairing code) and a step-up
// confirmation for risky actions. The server decides what needs one and
// answers "stepup_required"; grants never come from here.

const hasWebAuthn = () => !!(window.PublicKeyCredential && navigator.credentials);

function b64uToBuf(str) {
  const b64 = String(str).replace(/-/g, "+").replace(/_/g, "/");
  const bin = atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out.buffer;
}

function bufToB64u(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// The server sends ids and challenges base64url-encoded; WebAuthn wants buffers.
function decodeOptions(opts) {
  const o = { ...opts, challenge: b64uToBuf(opts.challenge) };
  if (o.user) o.user = { ...o.user, id: b64uToBuf(o.user.id) };
  for (const key of ["excludeCredentials", "allowCredentials"]) {
    if (Array.isArray(o[key])) o[key] = o[key].map((c) => ({ ...c, id: b64uToBuf(c.id) }));
  }
  return o;
}

function encodeCredential(cred) {
  const r = cred.response;
  const out = {
    id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
    clientExtensionResults: cred.getClientExtensionResults?.() || {},
    response: { clientDataJSON: bufToB64u(r.clientDataJSON) },
  };
  if (cred.authenticatorAttachment) out.authenticatorAttachment = cred.authenticatorAttachment;
  if (r.attestationObject) {
    out.response.attestationObject = bufToB64u(r.attestationObject);
    if (r.getTransports) out.response.transports = r.getTransports();
  } else {
    out.response.authenticatorData = bufToB64u(r.authenticatorData);
    out.response.signature = bufToB64u(r.signature);
    out.response.userHandle = r.userHandle ? bufToB64u(r.userHandle) : null;
  }
  return out;
}

async function loadPasskeyStatus() {
  try {
    S.passkey = await (await fetch("/api/passkey")).json();
  } catch { S.passkey = { available: false, has_credentials: false }; }
  return S.passkey;
}

// A server cannot delete a passkey from the keychain — it never holds the
// private key. The Signal API is the way back: we hand the system the ids
// we still accept and it drops the rest. Safari 18.4+ and Chrome 132+;
// older browsers simply lack the method and keep the manual route
// (iOS Settings -> Passwords).
async function signalAcceptedPasskeys() {
  if (!hasWebAuthn() || !PublicKeyCredential.signalAllAcceptedCredentials) return;
  try {
    const p = await api("/api/passkeys/signal");
    if (!p.rp_id || !p.user_id) return;     // nothing was ever registered
    await PublicKeyCredential.signalAllAcceptedCredentials({
      rpId: p.rp_id, userId: p.user_id,
      allAcceptedCredentialIds: p.credential_ids,
    });
  } catch {}   // best effort: never let housekeeping break a screen
}

// The counterpart for the login screen, where we are not signed in: the
// phone offered a passkey the server no longer knows, so retire just that one.
async function signalUnknownPasskey(credentialId) {
  if (!hasWebAuthn() || !PublicKeyCredential.signalUnknownCredential || !credentialId) return;
  try {
    const st = S.passkey.rp_id ? S.passkey : await loadPasskeyStatus();
    if (!st.rp_id) return;
    await PublicKeyCredential.signalUnknownCredential({
      rpId: st.rp_id, credentialId,
    });
  } catch {}
}

// Face ID / Touch ID prompts are user gestures: every caller runs inside
// a click handler, and a cancelled prompt just returns false.
async function passkeyLogin(name) {
  const opts = await api("/api/passkey/login/begin", { method: "POST", body: "{}" });
  const cred = await navigator.credentials.get({ publicKey: decodeOptions(opts) });
  if (!cred) throw new Error(t("passkey.none_chosen"));
  try {
    await api("/api/passkey/login/finish", { method: "POST",
      body: JSON.stringify({ credential: encodeCredential(cred), name: name || "" }) });
  } catch (e) {
    e.credentialId = cred.id;   // so the caller can retire an orphan
    throw e;
  }
}

async function passkeyRegister(name) {
  const opts = await api("/api/passkey/register/begin", { method: "POST", body: "{}" });
  const cred = await navigator.credentials.create({ publicKey: decodeOptions(opts) });
  if (!cred) throw new Error(t("passkey.not_created"));
  const r = await api("/api/passkey/register/finish", { method: "POST",
    body: JSON.stringify({ credential: encodeCredential(cred), name: name || "" }) });
  S.elevatedUntil = Date.now() + 240e3;
  S.passkey.device_passkey = true;
  S.passkeyDevice = true;
  return r;
}

const elevated = () => Date.now() < S.elevatedUntil;

// Ask for Face ID unless a recent confirmation still counts. Returns
// false when the user cancels, so callers can quietly drop the action.
// `force`: ask on a device without a passkey of its own too (a key synced
// from another device confirms there as well) — the SDK update does.
// `fresh`: ask even when a recent confirmation still counts — starting a
// True View terminal does.
async function ensureStepUp(reason, force, fresh) {
  if (!S.passkeyDevice && !force) return true;
  if (elevated() && !fresh) return true;
  if (!hasWebAuthn()) { toast(t("passkey.cannot_confirm"), true); return false; }
  try {
    const opts = await api("/api/passkey/stepup/begin", { method: "POST", body: "{}" });
    const cred = await navigator.credentials.get({ publicKey: decodeOptions(opts) });
    if (!cred) return false;
    await api("/api/passkey/stepup/finish", { method: "POST",
      body: JSON.stringify({ credential: encodeCredential(cred) }) });
    // keep a small margin under the server's window
    S.elevatedUntil = Date.now() + 240e3;
    return true;
  } catch (e) {
    if (e && e.name === "NotAllowedError") return false;   // cancelled
    toast(reason ? t("passkey.reason_failed", { reason, error: e.message }) : e.message, true);
    return false;
  }
}

// rpc that survives a "stepup_required": confirm once, then retry.
async function rpcConfirmed(method, params, reason) {
  try {
    return await T.rpc(method, params);
  } catch (e) {
    if (e.code !== "stepup_required") throw e;
    S.elevatedUntil = 0;
    if (!await ensureStepUp(reason)) throw new Error(t("passkey.not_confirmed"));
    return T.rpc(method, params);
  }
}

async function addPasskeyFlow() {
  if (!hasWebAuthn()) { toast(t("passkey.unsupported"), true); return; }
  if (!await ensureStepUp(t("passkey.reason_add"))) return;
  try {
    await passkeyRegister("");
    toast(t("passkey.added"));
  } catch (e) {
    if (e && e.name === "NotAllowedError") return;   // cancelled
    toast(e.message || t("passkey.add_failed"), true);
  }
  renderDevices();
}

// ---------------------------------------------------------------- lock
// "Lock" keeps the cookie and the device's grants; only a passkey wakes
// it. Getting back in therefore needs the cookie *and* the owner, and the
// passkey grants nothing it did not already have.

function showLock() {
  if (S.locked) return;
  S.locked = true;
  closeDrawer(); closeSheet();
  try { T?.close(); } catch {}
  renderLock();
}

function renderLock() {
  setTopbar();
  gateView(
    el("div", { class: "login-box" },
      el("div", { class: "glyph" }, "⚿"),
      el("h1", null, t("lock.title")),
      el("p", null, t("lock.body")),
      el("button", { class: "btn primary", onclick: doUnlock }, t("lock.unlock")),
      el("div", { class: "login-or" }, t("login.or")),
      signOutButton(),
      el("div", { class: "login-err", id: "login-err" }),
      el("p", { class: "quiet", id: "lock-help" })));
  lostKeyHelp("lock-help", (dev) => tn("lock.lost_key", {
    list: el("code", null, "c4ai passkeys"),
    remove: el("code", null, "c4ai passkeys remove <id>"),
    unlock: el("code", null, `c4ai devices unlock ${dev}`) }));
}

function signOutButton() {
  return el("button", { class: "btn", onclick: () => confirmSheet(t("signout.title"),
    t("signout.body_full"), doLogout) }, t("signout.button"));
}

// Name the device in CLI hints; the name works wherever an id does.
function lostKeyHelp(id, parts) {
  loadPasskeyStatus().then((st) => {
    const box = $("#" + id);
    if (!box) return;
    const d = st.device || {};
    const ref = d.name ? (/\s/.test(d.name) ? `"${d.name}"` : d.name) : (d.id || "<device>");
    box.replaceChildren(...parts(ref));
  }).catch(() => {});
}

// ---------------------------------------------------------------- passkey gate
// A device paired with require_passkey (the default) may do nothing but
// register a passkey until it has one; the server refuses the rest (428,
// ws close 4428). Only the CLI can lift the requirement.

function showPasskeyGate() {
  if (S.passkeyGate || S.locked) return;
  S.passkeyGate = true;
  closeDrawer(); closeSheet();
  try { T?.close(); } catch {}
  renderPasskeyGate();
}

function renderPasskeyGate() {
  setTopbar();
  const box = el("div", { class: "login-box" },
    el("div", { class: "glyph" }, "⚿"),
    el("h1", null, t("passkey.add")),
    el("p", null, t("gate.body")),
    el("div", { id: "gate-action" }),
    el("div", { class: "login-or" }, t("login.or")),
    signOutButton(),
    el("div", { class: "login-err", id: "login-err" }),
    el("p", { class: "quiet", id: "gate-help" }));
  gateView(box);
  loadPasskeyStatus().then((st) => {
    const slot = $("#gate-action");
    if (!slot) return;
    if (!st.available) {
      slot.replaceChildren(el("p", { class: "login-err" },
        t("gate.needs_https")));
    } else if (!hasWebAuthn()) {
      slot.replaceChildren(el("p", { class: "login-err" },
        t("gate.cannot_create")));
    } else {
      slot.replaceChildren(el("button", { class: "btn primary", onclick: doGateRegister },
        t("passkey.add")));
    }
  }).catch(() => {});
  lostKeyHelp("gate-help", (dev) => tn("gate.lift", {
    cmd: el("code", null, `c4ai devices set ${dev} --no-passkey`) }));
}

async function doGateRegister() {
  try {
    await passkeyRegister("");
    S.passkeyGate = false;
    toast(t("passkey.added"));
    await boot();
  } catch (e) {
    if (e && e.name === "NotAllowedError") return;   // cancelled
    const err = $("#login-err");
    if (err) err.textContent = e.message || t("passkey.add_failed");
  }
}

async function doUnlock() {
  if (!hasWebAuthn()) { toast(t("passkey.cannot_use"), true); return; }
  try {
    const opts = await api("/api/unlock/begin", { method: "POST", body: "{}" });
    const cred = await navigator.credentials.get({ publicKey: decodeOptions(opts) });
    if (!cred) return;
    await api("/api/unlock/finish", { method: "POST",
      body: JSON.stringify({ credential: encodeCredential(cred) }) });
    S.locked = false;
    S.elevatedUntil = Date.now() + 240e3;
    await boot();
  } catch (e) {
    if (e && e.name === "NotAllowedError") return;   // cancelled
    const err = $("#login-err");
    if (err) err.textContent = e.message || t("lock.unlock_failed");
  }
}

async function doLock() {
  try {
    await api("/api/lock", { method: "POST", body: "{}" });
    showLock();
  } catch (e) { toast(e.message || t("lock.failed"), true); }
}

// ---------------------------------------------------------------- devices

async function renderDevices() {
  setTopbar(menuBtn(), tbTitle(t("nav.devices")), tabsBtn());
  const view = $("#view");
  view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, t("common.loading"))));
  let res;
  try {
    res = await T.rpc("devices.list");
  } catch (e) { view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, e.message))); return; }
  if (S.view?.name !== "devices") return;
  const devs = res.devices || [];
  devs.sort((a, b) => (b.current - a.current) || (b.last_seen - a.last_seen));
  view.replaceChildren(el("div", { class: "pad" },
    el("div", { class: "eyebrow" }, res.can_manage ? t("devices.signed_in") : t("devices.this")),
    el("div", { class: "item-list" }, devs.map((d) => bigItem({
      icon: "⎔",
      title: d.name || t("devices.unknown"),
      badge: [d.current ? el("span", { class: "badge" }, t("devices.this")) : null,
        d.manage_devices ? el("span", { class: "badge" }, t("devices.badge_manager")) : null,
        d.terminal ? el("span", { class: "badge" }, t("devices.badge_terminal")) : null,
        d.files_upload ? el("span", { class: "badge" }, t("devices.badge_files_upload"))
          : d.files ? el("span", { class: "badge" }, t("devices.badge_files")) : null,
        d.require_passkey ? el("span", { class: "badge" }, t("devices.badge_passkey")) : null],
      sub: t("devices.sub", {
        folders: deviceFolders(d.roots),
        date: new Date(d.created_at * 1000).toLocaleDateString(I18N.lang), id: d.id }),
      side: relTime(d.last_seen * 1000),
      onclick: () => deviceMenu(d),
    }))),
    el("div", { class: "empty" }, res.can_manage ? "" : t("devices.others_on_server") + " ",
      ...tn("devices.set_on_server", { cmd: el("code", null, "c4ai devices") })),
    el("div", { class: "pk-section", id: "pk-section" })));
  renderPasskeys();
}

// Passkeys live under the device list: they sign this phone back in
// without a pairing code, and confirm True View, "always allow" and
// signing out another device.
async function renderPasskeys() {
  const box = $("#pk-section");
  if (!box) return;
  const st = await loadPasskeyStatus();
  if (!box.isConnected) return;
  if (!st.available) {
    box.replaceChildren(el("div", { class: "eyebrow" }, t("passkeys.title")),
      el("div", { class: "empty" }, t("passkeys.needs_https")));
    return;
  }
  let keys = [];
  try { keys = (await api("/api/passkeys")).passkeys || []; } catch {}
  if (!box.isConnected) return;
  box.replaceChildren(
    el("div", { class: "eyebrow" }, t("passkeys.title")),
    el("div", { class: "item-list" }, keys.map((k) => bigItem({
      icon: "⚿",
      title: k.name || t("passkeys.unnamed"),
      badge: [k.backed_up ? el("span", { class: "badge" }, t("passkeys.synced")) : null],
      sub: t("passkeys.sub", { date: new Date(k.created_at * 1000).toLocaleDateString(I18N.lang),
        used: relTime(k.last_used * 1000) || t("passkeys.never") }),
      onclick: () => passkeyMenu(k, keys),
    }))),
    hasWebAuthn()
      ? el("button", { class: "btn", onclick: addPasskeyFlow },
          keys.length ? t("passkeys.add_another") : t("passkey.add"))
      : null,
    el("div", { class: "empty" }, t("passkeys.note")));
}

function passkeyMenu(k, keys) {
  const name = k.name || t("passkeys.unnamed");
  // the last key of a device that must have one: it stops working until
  // a new one is added
  const lastHere = S.requirePasskey && k.current_device
    && keys.filter((x) => x.current_device).length === 1;
  sheet(name, [
    { icon: "✎", label: t("common.rename"), sub: t("passkeys.rename_sub"),
      action: () => renamePasskey(k) },
    { icon: "✕", label: t("common.remove"), sub: t("passkeys.remove_sub"),
      danger: true,
      action: () => confirmSheet(t("passkeys.remove_title", { name }),
        (lastHere ? t("passkeys.remove_last") : t("passkeys.remove_stays")) + " "
        + t("passkeys.remove_keychain"),
        async () => {
          if (!await ensureStepUp(t("passkeys.reason_remove"))) return;
          try {
            await api(`/api/passkeys/${encodeURIComponent(k.id)}`, { method: "DELETE" });
            await signalAcceptedPasskeys();   // drop it from the keychain too
          } catch (e) { toast(e.message || t("common.remove_failed"), true); }
          renderDevices();
        }) },
  ]);
}

// The label is the server's (it starts as the registering device's name,
// misleading once the key syncs to other devices). Another device's key
// needs the manage grant and a passkey confirmation, as a device rename.
async function renamePasskey(k) {
  const name = await textSheet(t("passkeys.name"), { value: k.name || "", maxlength: 64 });
  if (!name || name === k.name) return;
  if (!k.current_device && !await ensureStepUp(t("passkeys.reason_rename"))) return;
  try {
    await api(`/api/passkeys/${encodeURIComponent(k.id)}`, { method: "PATCH",
      body: JSON.stringify({ name }) });
    toast(t("common.renamed"));
  } catch (e) { toast(e.message || t("common.rename_failed"), true); }
  renderDevices();
}

function deviceMenu(d) {
  const name = d.name || t("devices.unnamed");
  sheet(name, [
    d.current && !d.require_passkey ? { icon: "⚿", label: t("devices.require"),
      sub: t("devices.require_sub"),
      action: () => confirmSheet(t("devices.require_title"),
        t("devices.require_body", { cmd: "c4ai devices set " + name + " --no-passkey" }),
        requirePasskeyHere) } : null,
    { icon: "✎", label: t("common.rename"),
      sub: d.current ? t("devices.this_cap") : t("devices.needs_manage"),
      action: () => renameDevice(d) },
    { icon: "✕", label: d.current ? t("devices.revoke_this") : t("devices.revoke"),
      sub: d.current ? t("devices.revoke_this_sub") : t("devices.revoke_sub"), danger: true,
      action: () => confirmSheet(t("devices.revoke_title", { name }),
        d.current ? t("devices.revoke_this_body") : t("devices.revoke_body"),
        async () => {
          const r = await rpcConfirmed("devices.revoke", { id: d.id },
            t("devices.reason_revoke"));
          if (r.current) { await doLogout(); return; }
          toast(t("devices.revoked"));
          renderDevices();
        }) },
  ]);
}

async function requirePasskeyHere() {
  try {
    const r = await api("/api/passkey/require", { method: "POST", body: "{}" });
    S.requirePasskey = true;
    if (r.passkey_required) { showPasskeyGate(); return; }
    toast(t("devices.require_done"));
  } catch (e) { toast(e.message || t("common.change_failed"), true); }
  renderDevices();
}

// Names are unique server-side, so a clash comes back as a plain error.
async function renameDevice(d) {
  const name = await textSheet(t("devices.name"), { value: d.name || "", maxlength: 64 });
  if (!name || name === d.name) return;
  try {
    await rpcConfirmed("devices.rename", { id: d.id, name },
      t("devices.reason_rename"));
    toast(t("common.renamed"));
  } catch (e) {
    toast(e.message || t("common.rename_failed"), true);
  }
  renderDevices();
}

// Too many sessions hold a live process. The server says which ones can
// be stopped; the choice is the user's, because stopping a long session
// means paying to rebuild its context when they come back to it.
// Tokens alone would mislead: the same context costs far more to rebuild
// on Opus than on Haiku, so the model is always named next to them.
function fmtReload(c) {
  const model = (c.model || "default").replace(/^claude-/, "");
  if (!c.resume_tokens) return t("limit.reloads_on", { model });
  const n = c.resume_tokens;
  const size = n >= 1000 ? `~${Math.round(n / 1000)}k` : `~${n}`;
  return t("limit.tokens_to_reload", { size, model });
}

function runnerLimitSheet(err, retry) {
  const list = (err.data && err.data.candidates) || [];
  if (!list.length) { toast(err.message, true); return; }
  const limit = err.data && err.data.limit;
  sheet(limit ? t("limit.title_n", { n: limit }) : t("limit.title"), list.map((c) => ({
    icon: "■",
    label: c.title,
    // a True View terminal may be mid-turn: the server cannot see it
    sub: `${shortPath(c.cwd)} · ${c.terminal ? t("limit.tv_open") : t("limit.idle", { time: relTime(c.last_active) })} · ${fmtReload(c)}`,
    action: async () => {
      try {
        await T.rpc("sessions.stop", { sid: c.sid });
        toast(t("limit.stopped"));
        if (retry) await retry();
      } catch (e) { toast(e.message || t("limit.stop_failed"), true); }
    },
  })), [
    el("button", { class: "btn primary", style: "width:100%", onclick: closeSheet }, t("limit.wait")),
    el("div", { class: "si-sub", style: "margin:12px 0 4px" }, t("limit.or_stop")),
  ]);
}

// The terminal asks "Do you trust the files in this folder?" on a first
// run; the chat's `claude` does not, so the server asks through this
// (trust.py). Items: what the folder would run, one summary line each.
function trustSheet(err, retry, node = S.localNode) {
  const d = err.data || {};
  const items = d.items || [];
  if (!d.cwd || !items.length) { toast(err.message || t("common.error"), true); return; }
  rawSheet(el("div", { class: "sheet-body" },
    el("div", { class: "sheet-title" }, t("trust.title")),
    el("div", { class: "a-desc", style: "margin-bottom:10px" }, shortPath(d.cwd)),
    // each folder is trusted on its own (trust.py); say why it asks anyway
    d.trusted_parent ? el("div", { class: "a-desc", style: "margin-bottom:10px" },
      t(d.trusted_parent.where === "app" ? "trust.parent_app" : "trust.parent_terminal",
        { path: shortPath(d.trusted_parent.path) })) : null,
    el("div", { class: "a-desc", style: "margin-bottom:14px" }, t("trust.body")),
    ...items.map((it) => el("div", { style: "margin:0 0 10px" },
      el("div", { style: "font-family:var(--mono)" }, it.path),
      el("div", { class: "si-sub" }, it.note))),
    el("div", { class: "a-buttons", style: "margin-top:14px" },
      el("button", { class: "btn primary", onclick: async () => {
        try {
          await rpcConfirmed("trust.add", onNode({ cwd: d.cwd }, node), t("trust.reason"));
        } catch (e) { toast(e.message || t("trust.failed"), true); return; }
        closeSheet();
        toast(t("trust.done"));
        if (retry) await retry();
      } }, t("trust.continue")),
      el("button", { class: "btn", onclick: closeSheet }, t("common.cancel")))));
}

// ---------------------------------------------------------------- home

function stateRank(s) {
  if (s.terminal) return 3;   // True View open: in use, like a running idle session
  return { awaiting: 0, working: 1, compacting: 1, starting: 2, idle: 3, error: 4, detached: 5 }[s.state] ?? 6;
}

function sortedSessions() {
  return [...S.sessions].sort((a, b) => stateRank(a) - stateRank(b) || b.last_active - a.last_active);
}

async function renderHome() {
  if (S.view?.name !== "home") return;
  setTopbar(menuBtn(), el("div", { class: "tb-spacer" }), tabsBtn());
  const view = $("#view");
  const prevScroll = $(".carousel")?.scrollLeft ?? 0;
  const wrap = el("div", { class: "pad home" });
  wrap.append(el("div", { class: "conn-pill", id: "conn-pill", style: S.wsUp ? "display:none" : "" }, t("conn.reconnecting")));

  // a passkey login starts with no folders — say so instead of showing
  // empty lists that look like a bug
  if (!S.hasRoots) {
    wrap.append(el("div", { class: "card home-empty" },
      el("strong", null, t("noroots.title")),
      el("div", null, t("noroots.body")),
      el("code", null, "c4ai devices set <id> --root <folder>"),
      el("div", { class: "quiet" }, t("noroots.where_id"))));
  }

  for (const w of S.loginWarnings || []) wrap.append(loginWarningCard(w));

  if (S.canIncognito) {
    const mine = sortedSessions().find((s) => s.incognito);
    const where = (S.nodes || []).length > 1
      ? (mine ? mine.node_name : nodeName(incognitoNode())) : "";
    wrap.append(el("button", { class: "btn incognito-btn", onclick: openIncognito },
      (mine ? t("home.incognito_back") : t("home.incognito")) + (where ? " · " + where : "")));
  }

  // 1 — recent sessions, swipeable
  wrap.append(el("h2", { class: "home-h home-link", onclick: () => nav({ name: "sessions" }) },
    t("home.recent_sessions"), el("span", { class: "home-more" }, " ›")));
  // the incognito chat has its own button above
  const recent = sortedSessions().filter((s) => !s.incognito).slice(0, 10);
  let carousel = null;
  if (recent.length) {
    carousel = el("div", { class: "carousel" }, recent.map((s) => sessionCard(s)));
    wrap.append(carousel);
  } else {
    wrap.append(el("div", { class: "card home-empty" },
      t("home.no_sessions")));
  }

  // 2 — projects, VS Code style
  wrap.append(el("h2", { class: "home-h home-link", onclick: () => nav({ name: "projects" }) },
    t("nav.projects"), el("span", { class: "home-more" }, " ›")));
  const fnode = folderNode();
  const sw = nodeSwitch(fnode, (id) => { setFolderNode(id); renderHome(); });
  if (sw) wrap.append(sw);
  const plist = el("div", { class: "vs-list" }, el("div", { class: "notice" }, t("common.loading")));
  wrap.append(plist, el("div", { style: "height:40px" }));
  view.replaceChildren(wrap);
  if (carousel) carousel.scrollLeft = prevScroll;
  observeCards();
  armMarquees(view);

  try {
    if (!nodeUp(fnode)) throw new Error(t("node.offline_named", { name: nodeName(fnode) }));
    const projects = await loadProjects(fnode);
    if (S.view?.name !== "home" || folderNode() !== fnode) return;
    const existing = withPinnedProjects(projects.filter((p) => p.exists), fnode);
    const rows = existing.slice(0, 10).map(vsRow);
    if (existing.length > 10) {
      rows.push(el("button", { class: "vs-row", onclick: projectQuickOpen },
        el("span", { class: "vs-name" }, t("home.more"))));
    }
    plist.replaceChildren(...rows);
    if (!existing.length) plist.replaceChildren(el("div", { class: "notice" }, t("projects.none")));
  } catch (e) {
    plist.replaceChildren(el("div", { class: "notice error" }, t("projects.load_failed", { error: e.message })));
  }
}

// The `claude` sign-in on a node ends soon or has ended (login_watch.py).
// Only a device with True View and the manage grant gets these, so /login
// in True View of any regular session there is always the way.
function loginWarningCard(w) {
  const where = (S.nodes || []).length > 1 ? nodeName(w.node) : "";
  const head = w.logged_out
    ? t(where ? "login_warn.logged_out_on" : "auth.logged_out", { name: where })
    : t(where ? "login_warn.ends_on" : "login_warn.ends",
      { name: where, date: new Date(w.expires_at).toLocaleString(I18N.lang, { dateStyle: "medium", timeStyle: "short" }) });
  return el("div", { class: "notice " + (w.logged_out ? "error" : "warn") + " login-warn" },
    head + " " + t("auth.how_other"));
}

// VS Code style recent row: accent name + dimmed full path (the parent alone
// is ambiguous for short names like "1", "2")
function vsRow(p) {
  return el("button", { class: "vs-row", "data-kbd": p.path,
    onclick: () => nav(withViewNode({ name: "project", path: p.path }, folderNode())) },
    el("span", { class: "vs-name" }, p.name),
    el("span", { class: "vs-path" }, shortPath(p.path)),
    loadProjectPins().includes(p.path) ? el("span", { class: "vs-pin", "aria-label": t("pin.pinned") }, "📌") : null);
}

// quick-open search over all projects (the "More…" behavior)
function projectQuickOpen() {
  const { node, input } = searchableList({
    items: (S.projects || []).filter((p) => p.exists),
    keys: ["name", "path"],
    placeholder: t("projects.search"),
    toNode: vsRow,
    empty: t("projects.no_match"),
  });
  const panel = el("div", { class: "qo-panel" }, node);
  const backdrop = el("div", { class: "qo-backdrop",
    onclick: (e) => { if (e.target === backdrop) closeSheet(); } }, panel);
  closeSheet();
  $("#sheet-root").append(backdrop);
  setTimeout(() => input.focus(), 60);
}

// ---------------------------------------------------------------- sessions list

function renderSessions() {
  if (S.view?.name !== "sessions") return;
  setTopbar(menuBtn(), tbTitle(t("nav.sessions")), tabsBtn());
  const view = $("#view");
  const wrap = el("div", { class: "pad" });
  wrap.append(el("div", { class: "conn-pill", id: "conn-pill", style: S.wsUp ? "display:none" : "" }, t("conn.reconnecting")));

  // a passkey login starts with no folders — say so instead of showing
  // empty lists that look like a bug
  if (!S.hasRoots) {
    wrap.append(el("div", { class: "card home-empty" },
      el("strong", null, t("noroots.title")),
      el("div", null, t("noroots.body")),
      el("code", null, "c4ai devices set <id> --root <folder>"),
      el("div", { class: "quiet" }, t("noroots.where_id"))));
  }

  // the list holds only the sessions this server knows; one used only in a
  // terminal is under its project, and opening it there adds it here
  if (S.hasRoots) {
    wrap.append(el("div", { class: "list-note" }, ...tn("sessions.terminal_note", {
      projects: el("span", { class: "link", role: "button", onclick: () => nav({ name: "projects" }) },
        t("sessions.terminal_link")) })));
  }

  const sorted = sortedSessions();
  const live = sorted.filter((s) => s.live || ["working", "awaiting", "starting", "compacting"].includes(s.state));
  const rest = sorted.filter((s) => !live.includes(s));

  if (!sorted.length) {
    wrap.append(el("div", { class: "empty" },
      el("span", { class: "glyph" }, "❯_"),
      t("sessions.none"), el("br"), t("sessions.pick_project")));
  }
  // runners whose folder was deleted or moved can never start again; offer
  // to clear them in one go (the Claude transcripts on disk are kept)
  const missing = sorted.filter((s) => s.cwd_missing);
  if (missing.length) {
    wrap.append(el("button", { class: "btn danger small", style: "margin-bottom:12px",
      onclick: () => confirmSheet(t("sessions.delete_missing_title", { n: missing.length }),
        t("sessions.delete_missing_body"),
        async () => {
          // one failure (a dropped connection) must not stop the rest;
          // what is left stays listed, so the button can be pressed again
          let done = 0, err = null;
          for (const s of missing) {
            try {
              await T.rpc("sessions.delete", { sid: s.sid });
            } catch (e) { err = err || e; continue; }
            delete S.events[s.sid]; S.subs.delete(s.sid); closeTab(s.sid);
            done++;
          }
          if (err) toast(t("sessions.deleted_some", { done, n: missing.length, error: err.message }), true);
          else toast(t("sessions.deleted_n", { n: done }));
        }) },
      t("sessions.delete_missing", { n: missing.length })));
  }
  if (live.length) {
    wrap.append(el("div", { class: "eyebrow" }, t("sessions.active")));
    live.forEach((s) => wrap.append(sessionCard(s)));
  }
  if (rest.length) {
    wrap.append(el("div", { class: "eyebrow" }, t("sessions.recent")));
    rest.forEach((s) => wrap.append(sessionCard(s)));
  }
  wrap.append(el("div", { style: "height:90px" }));
  view.replaceChildren(wrap);
  view.append(el("button", { class: "fab", onclick: () => nav({ name: "projects" }) }, "+"));
  observeCards();
  armMarquees(view);
}

function sessionCard(s) {
  const st = S.status[s.sid] || { state: s.state, detail: s.detail };
  const busy = ["working", "awaiting", "starting", "compacting"].includes(st.state);

  // body: live ticker while busy, otherwise the last exchanged message
  let body;
  if (s.incognito) {
    body = el("div", { class: "ticker quiet" },
      el("span", { class: "caret" }, "❯"),
      el("span", { class: "t-text" }, incognitoPreview(st, busy)));
  } else if (busy) {
    body = el("div", { class: "ticker" },
      el("span", { class: "caret" }, "❯"),
      el("span", { class: "t-text" }, st.detail || stateName(st.state)));
  } else if (s.last_msg?.text) {
    body = el("div", { class: "last-msg " + s.last_msg.role },
      el("span", { class: "lm-who" }, s.last_msg.role === "user" ? t("chat.you") : "claude"),
      el("span", { class: "lm-text" }, s.last_msg.text));
  } else {
    body = el("div", { class: "ticker quiet" },
      el("span", { class: "caret" }, "❯"),
      el("span", { class: "t-text" }, st.detail || t("sessions.no_messages")));
  }

  const metaBits = [procLabel(s, st), ...sizeBits(s, true)];
  metaBits.push(ageSpan(s.last_active, !!s.context_tokens));

  return el("button", { class: "card s-card" + (tabAwaiting(s.sid) ? " alert" : "")
    + (sessionDown(s.sid) ? " node-off" : ""),
    "data-kbd": s.sid, "data-sid": s.sid, onclick: () => openSession(s) },
    el("div", { class: "row1" },
      el("span", { class: "dot " + st.state }),
      el("span", { class: "title" }, sessionTitle(s)),
      el("span", { class: "menu-btn", onclick: (e) => { e.stopPropagation(); sessionMenu(s); } }, "⋯")),
    el("div", { class: "proj" }, marq(nodeTag(s), s.cwd_short || s.project, missingMark(s),
      s.pending_permissions ? "  ·  " + t("sessions.needs_approval") : null)),
    body,
    el("div", { class: "meta-row" }, marq(backendBadge(s), ...metaBits))
  );
}

// What a card shows instead of an incognito chat's content: its state only,
// never the last message or the running tool's detail (a search query), so
// the switcher and the session list can be opened in company
function incognitoPreview(st, busy) {
  return busy ? t("incognito.hidden_busy", { state: stateName(st.state) }) : t("incognito.hidden");
}

function missingMark(s) {
  return s.cwd_missing ? el("span", { class: "missing" }, "  ·  " + t("sessions.folder_missing")) : null;
}

// Model, (cost) and context size for session and tab cards. The size is
// shown for stopped sessions too: it is what a resume has to load into the
// prompt cache again.
function sizeBits(s, withCost) {
  const bits = [];
  if (s.model && s.model !== "default") bits.push(el("span", null, shortModel(s.model)));
  if (withCost && s.cost_usd) bits.push(el("span", null, fmtCost(s.cost_usd)));
  const label = ctxLabel(ctxOf(s));
  if (label) bits.push(el("span", null, label));
  return bits;
}

// The session's context. The snapshot carries the server's best figure —
// the SDK's while it is current, the transcript's once a terminal has
// driven the session or it is stopped — so it wins over the last SDK event
// this page saw, which is only the fallback until the next sessions update.
// The window size comes from that event alone.
function ctxOf(s) {
  const live = S.context[s?.sid];
  return {
    tokens: s?.context_tokens || live?.total_tokens,
    pct: s?.context_pct ?? live?.percentage,
    max: live?.max_tokens,
  };
}

// "ctx 41% · 89k", "ctx 89k", or "" with nothing known
function ctxLabel({ tokens, pct }) {
  const size = tokens ? fmtTokens(tokens) : "";
  if (pct != null) return t("ctx.label", { v: `${Math.round(pct)}%` }) + (size ? ` · ${size}` : "");
  return size ? t("ctx.label", { v: size }) : "";
}

// the server's title for a session nobody named yet; shown translated
const UNTITLED = "(new session)";
const sessionTitle = (s) => (!s.title || s.title === UNTITLED ? t("session.untitled") : s.title);

// a session state ("working", "idle"…) for display; an unknown one as is
function stateName(state) {
  const k = "state." + state;
  return k in I18N.en ? t(k) : state;
}

// the server's title for a past session without one; shown translated
const PAST_UNTITLED = "(untitled)";
const pastTitle = (ps) => (!ps.summary || ps.summary === PAST_UNTITLED ? t("session.untitled_past") : ps.summary);

// a permission mode for display; an unknown one as is
function modeName(m) {
  const k = "mode." + m;
  return k in I18N.en ? t(k) : m;
}

// The models a node offers (its account, its CLI; sessions.py clean_models);
// the local node's when it did not say (offline, an older server)
function nodeDefaults(node) {
  return (S.nodeDefaults && S.nodeDefaults[node]) || S.defaults;
}

// What each engine can do; the node's state overrides this, and an older
// server without the key keeps these defaults.
const BACKEND_CAPABILITIES = {
  claude: { terminal: true, effort: true, btw: true, cost: true, incognito: true, library: true },
  opencode: { terminal: true, effort: false, btw: false, cost: false, incognito: false, library: false },
  codex: { terminal: false, effort: true, btw: false, cost: false, incognito: false, library: false },
};
function backendCaps(node, backend) {
  const b = backend || nodeDefaults(node).backend || "claude";
  return { ...(BACKEND_CAPABILITIES[b] || BACKEND_CAPABILITIES.claude),
           ...((nodeDefaults(node).backend_capabilities || {})[b] || {}) };
}
function backendName(b) {
  return b === "opencode" ? "OpenCode" : b === "codex" ? "Codex" : "Claude Code";
}
// Where a handoff sends the conversation, said per engine. Written as plain
// calls, not a built key, so the i18n check sees each one used.
function handoffFlow(b) {
  if (b === "opencode") return t("handoff.flow_opencode");
  if (b === "codex") return t("handoff.flow_codex");
  return t("handoff.flow_claude");
}
// Which engine a session runs on, where its row or header shows it. Claude is
// the default and gets no mark (as in the past-sessions list); null means
// there is nothing to show.
function backendMark(s) {
  return s && s.backend && s.backend !== "claude" ? backendName(s.backend) : null;
}
// The engine badge on session and tab cards, shown for every engine (Claude
// too) just before the process state, so the three can be told apart at a
// glance. The .badge style upper-cases it.
function backendBadge(s) {
  const b = (s && s.backend) || "claude";
  return el("span", { class: "badge backend " + b }, b === "claude" ? "Claude" : backendName(b));
}
// The model pickers are per backend: a node may offer both Claude and
// opencode, and a session always keeps the list of the engine it runs.
function backendDefaults(node, backend) {
  const d = nodeDefaults(node);
  const by = d.models_by_backend || {};
  if (backend && by[backend]) return by[backend];
  const def = d.backend || d.default_backend || "claude";
  if (!backend || backend === def) return d;
  return { models: ["default"], model_info: [] };
}
function modelsFor(node, backend) {
  return backendDefaults(node, backend).models || ["default"];
}
function modelInfoFor(node, m, backend) {
  return (backendDefaults(node, backend).model_info || [])
    .find((x) => x.value === m) || null;
}
function modelInfo(node, m) {
  return modelInfoFor(node, m, (nodeDefaults(node).backend || "claude"));
}

// `state` carries cached lists only; selecting opencode asks the node for
// its providers once instead of starting that server for every Claude user.
const _modelFetches = {};
async function hydrateBackendModels(node, backend, after) {
  const cached = (nodeDefaults(node).models_by_backend || {})[backend];
  if (!backend || cached?.model_info?.length) return;
  const key = node + "|" + backend;
  if (_modelFetches[key]) return;
  _modelFetches[key] = true;
  try {
    const data = await T.rpc("backends.models", onNode({ backend }, node));
    S.nodeDefaults ||= {};
    const d = S.nodeDefaults[node] ||= { ...nodeDefaults(node) };
    d.models_by_backend = { ...(d.models_by_backend || {}), [backend]: data };
    after?.();
  } catch {}
  finally { delete _modelFetches[key]; }
}

function shortModel(m) {
  if (!m || m === "default") return "default";
  return m.split("/").pop().replace(/^claude-/, "").replace(/-\d{8}$/, "");
}

// Stop the session's claude process (it resumes on the next message); when
// stopped from inside the chat, return to the home screen. The tab stays.
// A running True View stops with it, so that is confirmed first; after()
// runs once the process is stopped.
async function stopSession(sid, after) {
  const stop = async () => {
    await T.rpc("sessions.stop", { sid });
    toast(t("session.stopped"));
    if (S.view?.name === "chat" && S.view.sid === sid) nav({ name: "home" });
    after?.();
  };
  const note = tvNote(sid, "tv.note_stopping");
  if (!note) return stop();
  confirmSheet(t("session.stop_title"), note + t("session.stop_body"), stop, t("session.stop"));
}

// The title is the first line ever sent, so renaming is the only way to
// label a session by what it turned into. The field starts with the current
// name, cursor at the end, so it can be amended rather than retyped.
function renameSession(s) {
  const old = s.title && s.title !== UNTITLED ? s.title : "";
  const input = el("input", { type: "text", value: old, maxlength: 64,
    autocapitalize: "sentences", enterkeyhint: "done" });
  const save = () => { closeSheet(); saveSessionName(s, input.value); };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("session.name")),
    input,
    el("div", { class: "a-buttons" },
      el("button", { class: "btn primary", onclick: save }, t("common.save")),
      el("button", { class: "btn", onclick: closeSheet }, t("common.cancel")))));
  input.focus();
  input.setSelectionRange(old.length, old.length);
}

async function saveSessionName(s, next) {
  const title = next.trim();
  if (!title || title === s.title) return;
  try {
    await T.rpc("sessions.rename", { sid: s.sid, title });
    upsertSession({ ...s, title });
    toast(t("common.renamed"));
    // the server's own sessions push follows; this just avoids the lag
    if (S.view?.name === "chat") updateChatHeader(); else render();
  } catch (e) { toast(e.message, true); }
}

// "Resume as fork" of the project screen, for a transcript that is already a
// session: a new session branching off its current conversation
// A fork's title: one " (fork)" however deep, and it fits the server's 64
function forkTitle(title) {
  return title.trim().replace(/( \(fork\))+$/, "").slice(0, 57).trimEnd() + " (fork)";
}

function forkItem(s) {
  if (s.incognito || !s.claude_session_id) return null;
  return { icon: "⑂", label: t("session.fork"), sub: t("session.fork_sub"),
    action: () => startSession(s.cwd, { model: "default", mode: "default", node: nodeOf(s.sid),
      backend: s.backend || "claude",
      resume: s.claude_session_id, fork: true, title: forkTitle(s.title || t("session.unnamed")) }) };
}

// A session of the same node as `sid`, given by the node's own id: the app
// holds a node's sessions as "node:sid" (link.py qualify_sid).
function siblingSid(sid, bare) {
  const i = typeof sid === "string" ? sid.indexOf(":") : -1;
  return i > 0 ? sid.slice(0, i + 1) + bare : bare;
}
function originSid(s) { return siblingSid(s.sid, s.origin.sid); }

// The engines a session could be continued on: the node's, minus its own.
function handoffTargets(s) {
  const d = nodeDefaults(nodeOf(s.sid));
  const all = d.available_backends || d.backends || [d.backend || "claude"];
  return all.filter((b) => b !== (s.backend || "claude"));
}

function handoffItem(s) {
  if (s.incognito || !handoffTargets(s).length) return null;
  return { icon: "⇄", label: t("handoff.item"), sub: t("handoff.item_sub"),
    action: () => handoffSheet(s) };
}

// "Continue on another engine": one sheet, an engine and a model to pick.
// The server opens a new session in the same folder with the conversation
// in front (handoff.py); this one stays as it is.
async function handoffSheet(s) {
  const node = nodeOf(s.sid);
  const targets = handoffTargets(s);
  const mode = s.mode;
  const pick = { backend: targets[0], model: "default" };
  const busy = s.state === "working" || s.state === "awaiting" || s.state === "starting"
    || s.state === "compacting" || s.pending_permissions > 0;
  const engineRow = el("div", { class: "a-buttons", style: "margin-bottom:12px" });
  const modelRow = el("div", { class: "a-buttons", style: "margin-bottom:12px" });
  const flow = el("div", { class: "a-desc", style: "margin-bottom:8px" });
  const modeNote = el("div", { class: "a-desc", style: "margin-bottom:8px" });
  const goBtn = el("button", { class: "btn primary", disabled: busy ? "" : null });
  const draw = () => {
    engineRow.replaceChildren(...targets.map((b) =>
      el("button", { class: "btn small" + (pick.backend === b ? " primary" : ""),
        onclick: () => { pick.backend = b; pick.model = "default"; draw(); hydrateBackendModels(node, b, draw); } },
      backendName(b))));
    const models = modelsFor(node, pick.backend);
    if (!models.includes(pick.model)) pick.model = "default";
    modelRow.replaceChildren(...models.map((m) =>
      el("button", { class: "btn small" + (pick.model === m ? " primary" : ""),
        onclick: () => { pick.model = m; draw(); } },
      m === "default" ? t("model.default") : shortModel(m))));
    flow.textContent = handoffFlow(pick.backend) + " " + t("handoff.lossy");
    // a permission mode the other engine does not offer falls back to default
    const modes = nodeDefaults(node).modes || [];
    modeNote.textContent = mode && mode !== "default" && modes.length && !modes.includes(mode)
      ? t("handoff.mode_note", { mode: modeName(mode) }) : "";
    goBtn.textContent = t("handoff.go", { engine: backendName(pick.backend) });
  };
  goBtn.onclick = async () => {
    closeSheet();
    // the full sid: the hub routes a session call by its node prefix
    const params = { sid: s.sid, backend: pick.backend, model: pick.model };
    const started = (snap) => { upsertSession(snap); openChat(snap.sid); };
    try {
      try {
        started(await T.rpc("sessions.handoff", params));
      } catch (e) {
        if (e.code === "untrusted") { trustSheet(e, () => handoffSheet(s), node); return; }
        if (e.code !== "runner_limit") throw e;
        runnerLimitSheet(e, async () => started(await T.rpc("sessions.handoff", params)));
      }
    } catch (e) {
      // an empty chat has nothing to carry over: say so, not the raw text
      const empty = /no conversation to hand over/i.test(e.message || "");
      toast(empty ? t("handoff.nothing") : t("handoff.failed", { error: e.message }), true);
    }
  };
  draw();
  hydrateBackendModels(node, pick.backend, draw);
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("handoff.title")),
    el("div", { class: "si-sub", style: "margin:0 0 6px" }, t("handoff.engine")),
    engineRow,
    el("div", { class: "si-sub", style: "margin:0 0 6px" }, t("handoff.model")),
    modelRow, flow, modeNote,
    busy ? el("div", { class: "notice warn" }, t("handoff.busy")) : null),
  el("div", { class: "a-buttons" }, goBtn,
    el("button", { class: "btn", onclick: closeSheet }, t("common.cancel"))));
}

function sessionMenu(s) {
  sheet(s.title || t("session.unnamed"), [
    { icon: "▶", label: t("session.open_chat"), action: () => openChat(s.sid) },
    !s.incognito && { icon: "✎", label: t("common.rename"), action: () => renameSession(s) },
    forkItem(s),
    handoffItem(s),
    { icon: "■", label: t("session.stop_process"), sub: t("session.stop_sub"),
      action: () => stopSession(s.sid) },
    canFilesOn(nodeOf(s.sid)) && !s.incognito && { icon: "▤", label: t("files.title"), sub: shortPath(s.cwd),
      action: () => nav(withViewNode({ name: "files", path: s.cwd }, nodeOf(s.sid))) },
    deleteItem(s),
  ]);
}

// ---------------------------------------------------------------- tabs view

const TABS_CLOSE_DELAY = 800;   // ms

function renderTabs() {
  if (S.view?.name !== "tabs") return;
  pruneTabs();
  const bar = [
    menuBtn(), backBtn(),
    tbTitle(S.tabs.length ? `${t("tabs.title")} · ${S.tabs.length}` : t("tabs.title")),
  ];
  // "close all" wakes up a moment after Tabs opens: a double tap on the
  // Tabs button must not land on it
  if (S.tabsView !== S.view) { S.tabsView = S.view; S.tabsSince = Date.now(); }
  if (S.tabs.length) {
    const wait = S.tabsSince + TABS_CLOSE_DELAY - Date.now();
    const btn = el("button", { class: "tb-btn tb-text", onclick: closeIdleTabs }, t("tabs.close_all"));
    if (wait > 0) { btn.disabled = true; setTimeout(() => { btn.disabled = false; }, wait); }
    bar.push(btn);
  }
  setTopbar(...bar);

  const view = $("#view");
  const wrap = el("div", { class: "pad" });
  // S.tabs ends with the most recently entered tab; show it first, after
  // the pinned ones (sort is stable: each group keeps that order)
  let open = S.tabs.map((sid) => S.sessions.find((s) => s.sid === sid)).filter(Boolean).reverse()
    .sort((a, b) => tabPinned(b.sid) - tabPinned(a.sid));
  // the order is fixed on entering Tabs (each entry is a new view object):
  // re-renders on pinning and status updates keep the cards in place; a tab
  // new since then goes first
  const view0 = S.view;
  if (view0.order) {
    const at = (s) => view0.order.indexOf(s.sid);
    open = open.sort((a, b) => at(a) - at(b));
  }
  view0.order = open.map((s) => s.sid);
  if (open.length) {
    wrap.append(el("div", { class: "tabs-grid" }, open.map(tabCard)));
  } else {
    wrap.append(el("div", { class: "empty" },
      el("span", { class: "glyph" }, "▦"),
      t("tabs.none"), el("br"), t("tabs.tap_plus")));
  }
  wrap.append(el("div", { style: "height:90px" }));
  view.replaceChildren(wrap);
  view.append(el("button", { class: "fab", onclick: () => nav({ name: "projects" }) }, "+"));
  observeCards();
  armMarquees(view);
}

// Process state label for session/tab cards: working (turn in progress),
// running (process alive, waiting), stopped (resumes on the next message).
// An open True View stays named while its turn runs: "true view · working".
function procLabel(s, st) {
  const tv = s.terminal ? "true view · " : "";
  if (["working", "awaiting", "starting", "compacting"].includes(st.state))
    return el("span", { class: "active" }, tv + t("proc.working"));
  if (asksYou(s.sid)) return el("span", { class: "active" }, tv + t("proc.asks"));
  if (st.state === "error") return el("span", { class: "error" }, tv + t("proc.error"));
  if (s.terminal) return el("span", { class: "running" }, "true view");
  return s.live ? el("span", { class: "running" }, t("proc.running"))
    : el("span", { class: "stopped" }, t("proc.stopped"));
}

function tabCard(s) {
  const st = S.status[s.sid] || { state: s.state, detail: s.detail };
  const busy = ["working", "awaiting", "starting", "compacting"].includes(st.state);
  const body = s.incognito ? incognitoPreview(st, busy)
    : busy ? (st.detail || stateName(st.state)) : (s.last_msg?.text || t("sessions.no_messages"));
  return el("button", { class: "tab-card" + (s.sid === S.lastTab ? " on" : "")
    + (tabAwaiting(s.sid) ? " alert" : "") + (sessionDown(s.sid) ? " node-off" : ""),
    "data-kbd": s.sid, "data-sid": s.sid, onclick: () => openSession(s) },
    el("div", { class: "tc-head" },
      el("span", { class: "dot " + st.state }),
      el("span", { class: "tc-title" }, sessionTitle(s)),
      el("span", { class: "tc-pin" + (tabPinned(s.sid) ? " on" : ""), role: "button",
        "aria-label": tabPinned(s.sid) ? t("tabs.unpin") : t("tabs.pin"),
        onclick: (e) => { e.stopPropagation(); toggleTabPin(s.sid); renderTabs(); } }, "📌"),
      el("span", { class: "tc-menu", role: "button", "aria-label": t("tabs.actions"),
        onclick: (e) => { e.stopPropagation(); tabMenu(s); } }, "⋯")),
    el("div", { class: "tc-proj" }, marq(nodeTag(s), s.cwd_short || s.project, missingMark(s))),
    el("div", { class: "tc-body" + (busy ? " busy" : "") }, body),
    // two lines, each in full: engine, state and age; then model and context
    el("div", { class: "tc-meta" },
      marq(backendBadge(s), procLabel(s, st), ageSpan(s.last_active, !!s.context_tokens)),
      sizeBits(s, false).length ? marq(...sizeBits(s, false)) : null));
}

// A busy tab is one whose turn is still running or waiting for an approval:
// closed, it drops out of the Tabs pulse and is easy to forget
function tabBusy(sid) {
  return ["working", "awaiting", "starting", "compacting"].includes(S.status[sid]?.state);
}

// "close all" keeps busy and pinned tabs and says how many stayed
function closeIdleTabs() {
  const idle = S.tabs.filter((sid) => !tabBusy(sid) && !tabPinned(sid));
  const kept = S.tabs.length - idle.length;
  if (!idle.length) { toast(t("tabs.all_kept", { n: kept })); return; }
  confirmSheet(kept ? t("tabs.close_idle_title", { n: idle.length }) : t("tabs.close_all_title"),
    (kept ? t("tabs.stay_open", { n: kept }) + " " : "") + t("tabs.close_all_body"),
    () => {
      for (const sid of idle) closeTab(sid);
      renderTabs();
      if (kept) toast(t("tabs.closed_kept", { closed: idle.length, n: kept }));
    });
}

// Closing a tab looks destructive but only forgets the session here, so say
// what it does and does not touch before the card disappears; a busy one
// gets a warning and a red button, a pinned one says it unpins too.
// fromMenu: an idle, unpinned tab closes at once.
function confirmCloseTab(s, fromMenu) {
  const done = () => { closeTab(s.sid); renderTabs(); };
  const keep = t("tabs.close_keep");
  const unpin = tabPinned(s.sid) ? t("tabs.close_unpins") + " " : "";
  const name = s.title || t("tabs.session");
  if (tabBusy(s.sid)) {
    confirmSheet(t(S.status[s.sid].state === "awaiting" ? "tabs.busy_awaiting" : "tabs.busy_working", { name }),
      t("tabs.close_busy_body") + " " + unpin + keep,
      done, t("tabs.close_anyway"));
  } else if (unpin) {
    confirmSheet(t("tabs.close_pinned_title", { name }), unpin + keep, done);
  } else if (fromMenu) {
    done();
  } else {
    confirmSheet(t("tabs.close_title", { name }),
      t("tabs.close_body") + " " + keep, done);
  }
}

// Same actions as the session list's ⋯ menu, so a process can be stopped from
// the tab switcher without opening the chat.
function tabMenu(s) {
  sheet(s.title || t("session.unnamed"), [
    { icon: "▶", label: t("session.open_chat"), action: () => openChat(s.sid) },
    !s.incognito && { icon: "✎", label: t("common.rename"), action: () => renameSession(s) },
    forkItem(s),
    handoffItem(s),
    s.live && { icon: "■", label: t("session.stop_process"), sub: t("session.stop_sub"),
      action: () => stopSession(s.sid, renderTabs) },
    canFilesOn(nodeOf(s.sid)) && !s.incognito && { icon: "▤", label: t("files.title"), sub: shortPath(s.cwd),
      action: () => nav(withViewNode({ name: "files", path: s.cwd }, nodeOf(s.sid))) },
    tabPinned(s.sid)
      ? { icon: "📌", label: t("pin.unpin"), sub: t("tabs.unpin_sub"),
        action: () => { toggleTabPin(s.sid); renderTabs(); } }
      : { icon: "📌", label: t("pin.pin"), sub: t("tabs.pin_sub"),
        action: () => { toggleTabPin(s.sid); renderTabs(); } },
    { icon: "▦", label: t("tabs.remove"), sub: t("tabs.close_sub"),
      action: () => confirmCloseTab(s, true) },
    deleteItem(s, renderTabs),
  ]);
}

// ---------------------------------------------------------------- projects list

async function renderProjects() {
  if (S.view?.name !== "projects") return;
  setTopbar(menuBtn(), tbTitle(t("nav.projects")), tabsBtn());
  const view = $("#view");
  view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, t("projects.loading"))));
  const fnode = folderNode();
  const sw = nodeSwitch(fnode, (id) => { setFolderNode(id); renderProjects(); });
  let projects;
  try {
    if (!nodeUp(fnode)) throw new Error(t("node.offline_named", { name: nodeName(fnode) }));
    projects = await loadProjects(fnode);
  } catch (e) { view.replaceChildren(el("div", { class: "pad" }, sw, el("div", { class: "empty" }, t("projects.load_failed", { error: e.message })))); return; }
  if (S.view?.name !== "projects" || folderNode() !== fnode) return;

  const items = withPinnedProjects(projects.filter((p) => p.exists), fnode);
  const { node } = searchableList({
    items,
    keys: ["name", "path"],
    placeholder: t("projects.search"),
    empty: t("projects.no_match"),
    toNode: (p) => bigItem({
      icon: "❯",
      title: p.name,
      sub: shortPath(p.path),
      side: [p.last_active_ms ? relTime(p.last_active_ms) : "", p.session_count ? t("projects.sessions_n", { n: p.session_count }) : ""],
      onclick: () => nav(withViewNode({ name: "project", path: p.path }, fnode)),
      key: p.path,
      pin: pinToggle(loadProjectPins(fnode).includes(p.path), () => toggleProjectPin(p.path, fnode)),
    }),
  });
  view.replaceChildren(el("div", { class: "pad" }, sw,
    bigItem({ icon: "▸", title: t("browse.title"), sub: t("browse.sub"),
      onclick: () => browseSheet((path) => nav(withViewNode({ name: "project", path }, fnode)), fnode) }),
    node));
}

async function browseSheet(pick, node = folderNode()) {
  let current = null;
  const body = el("div", { class: "sheet-body" });
  const load = async (path) => {
    const data = await T.rpc("browse", onNode(path ? { path } : {}, node));
    current = data.path; // null = list of allowed folders (several roots)
    // parent: path, "" = back to the allowed-folders list, null = top
    const up = data.parent != null;
    // replaceChildren, unlike el(), turns null into the text "null"
    body.replaceChildren(...[
      el("div", { class: "sheet-title", style: "word-break:break-all" },
        current ? current.replace(S.home, "~") : t("browse.allowed")),
      el("div", { class: "a-buttons", style: "margin-bottom:10px" },
        up ? el("button", { class: "btn small", onclick: () => load(data.parent) }, t("files.up")) : null,
        current ? el("button", { class: "btn small primary", onclick: () => { closeSheet(); pick(current); } }, t("browse.use")) : null,
        current ? el("button", { class: "btn small", onclick: () => newFolder(current) }, t("browse.new_folder")) : null,
        current && S.projectsApi ? el("button", { class: "btn small", onclick: () => folderActions(current) }, t("proj.actions")) : null),
      data.dirs.length ? null : el("div", { class: "empty" }, t("browse.none")),
      ...data.dirs.map((d) => el("button", { class: "sheet-item", onclick: () => load(d.path) },
        el("span", { class: "si-icon" }, d.is_project ? "❯" : "▸"),
        el("div", { class: "si-main" }, d.name))),
    ].filter(Boolean));
  };
  // Created folders open at once: from there "Use this folder" or another
  // level down. The name sheet replaces this one, so put it back afterwards.
  const newFolder = async (parent) => {
    const path = await makeFolder(parent, node);
    rawSheet(body);
    if (path) await load(path);
  };
  // move / trash / clear on its own sheet; this one comes back afterwards
  // at the folder's new place, or its parent once it is gone
  const folderActions = (path) => projectActions(path, node, (what, moved) => {
    rawSheet(body);
    load(what === "move" ? moved : what === "trash" ? path.slice(0, path.lastIndexOf("/")) : path);
  });
  rawSheet(body);
  await load(null);
}

// A folder inside `parent`, named on a sheet of its own (it replaces any
// open sheet, so callers put theirs back); its path, or null if cancelled
// or refused
async function makeFolder(parent, node = viewNode()) {
  const name = await textSheet(t("browse.new_folder_name"), { plain: true, maxlength: 255 });
  if (!name) return null;
  try {
    return (await T.rpc("mkdir", onNode({ parent, name }, node))).path;
  } catch (e) {
    toast(e.message || t("browse.mkdir_failed"), true);
    return null;
  }
}

// ---------------------------------------------------------------- moving folders, the trash

// What stands in the way (projtrash.blockers), one line each
const BLOCK_KEYS = {
  not_dir: "proj.block_not_dir", root: "proj.block_root", live: "proj.block_live",
  nested: "proj.block_nested", too_big: "proj.block_too_big",
  dest_missing: "proj.block_dest_missing", dest_exists: "proj.block_dest_exists",
  dest_inside: "proj.block_dest_inside", dest_parent: "proj.block_dest_parent",
  dest_data: "proj.block_dest_data", long_name: "proj.block_long_name",
  session_exists: "proj.block_session_exists", shared_data: "proj.block_shared_data",
  opencode_sessions: "proj.block_opencode_sessions",
  opencode_unknown: "proj.block_opencode_unknown",
  codex_sessions: "proj.block_codex_sessions",
  codex_unknown: "proj.block_codex_unknown",
};

function blockerText(b) {
  return t(BLOCK_KEYS[b.code] || "proj.block_other", {
    root: shortPath(b.root), dest: shortPath(b.dest), path: shortPath(b.path),
    titles: (b.titles || []).join(", "), n: b.count || 0,
    paths: (b.paths || []).map(shortPath).join(", "), code: b.code });
}

function blockedSheet(blockers) {
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("proj.cannot")),
    ...blockers.map((b) => el("div", { class: "a-desc", style: "margin-bottom:8px; word-break:break-word" }, blockerText(b))),
    el("div", { class: "a-buttons" }, el("button", { class: "btn", onclick: closeSheet }, t("common.ok")))));
}

// The confirmation's lines: what goes (or moves) along
function checkLines(r) {
  const lines = [];
  if (r.size != null) lines.push(t("proj.sum_size", { size: fmtBytes(r.size), n: r.files }));
  const g = r.git;
  if (g) {
    if (g.changes) lines.push(t("proj.sum_git_changes", { n: g.changes }));
    if (g.unpushed) lines.push(t("proj.sum_git_unpushed", { n: g.unpushed }));
    else if (g.unpushed == null) lines.push(t("proj.sum_git_no_upstream"));
    if (!g.changes && g.unpushed === 0) lines.push(t("proj.sum_git_clean"));
  }
  lines.push(t("proj.sum_transcripts", { n: r.transcripts }));
  if (r.sessions) lines.push(t("proj.sum_sessions", { n: r.sessions }));
  if (r.mcp) lines.push(t("proj.sum_mcp", { n: r.mcp }));
  return lines.map((s) => el("div", { class: "a-desc" }, "• " + s));
}

// A fresh passkey confirmation from any device (as sdkCall: forced, also on
// a device without a key of its own), and a "blocked" answer (the folder
// changed since the check) shown as such; null = not done
async function projectRpc(method, params, reason) {
  try {
    try {
      return await T.rpc(method, params);
    } catch (e) {
      if (e.code !== "stepup_required") throw e;
      S.elevatedUntil = 0;
      if (!await ensureStepUp(reason, true)) return null;
      return await T.rpc(method, params);
    }
  } catch (e) {
    if (e.code === "blocked" && e.data?.blockers) { blockedSheet(e.data.blockers); return null; }
    throw e;
  }
}

// The folder's actions (project screen, folder browser): move or rename
// and the trash need the manage-projects grant; clearing the Claude data
// is open to every device that reaches the folder. after(what, newPath)
function projectActions(path, node, after) {
  const manage = canManageProjectsOn(node);
  sheet(shortPath(path), [
    manage ? { icon: "↦", label: t("proj.move"), sub: t("proj.move_sub"),
      action: () => moveProject(path, node, after) } : null,
    manage ? { icon: "✕", label: t("proj.trash"), sub: t("proj.trash_sub", { days: S.trashDays }),
      danger: true, action: () => trashProject(path, node, "folder", after) } : null,
    { icon: "⌫", label: t("proj.clear"), sub: t("proj.clear_sub"), danger: true,
      action: () => trashProject(path, node, "data", after) },
  ]);
}

async function trashProject(path, node, kind, after) {
  const action = kind === "folder" ? "trash" : "clear";
  const r = await T.rpc("projects.check", onNode({ path, action }, node));
  if (r.blockers.length) { blockedSheet(r.blockers); return; }
  const name = path.split("/").pop();
  const run = async () => {
    const done = await projectRpc("projects.trash", onNode({ path, kind }, node), t("proj.reason_trash"));
    if (!done) return;
    toast(kind === "folder" ? t("proj.trashed", { name }) : t("proj.cleared", { name }));
    after?.(action);
  };
  const note = el("div", { class: "a-desc", style: "margin:8px 0" }, t("proj.trash_note", { days: r.trash_days }));
  if (kind === "data") {
    rawSheet(el("div", null,
      el("div", { class: "sheet-title" }, t("proj.clear_title", { name })),
      ...checkLines(r), note,
      el("div", { class: "a-buttons" },
        el("button", { class: "btn danger", onclick: async () => { closeSheet(); try { await run(); } catch (e) { toast(e.message, true); } } }, t("proj.clear_btn")),
        el("button", { class: "btn", onclick: closeSheet }, t("common.cancel")))));
    return;
  }
  // the whole folder: its name typed out first
  const input = el("input", { type: "text", placeholder: name, autocapitalize: "off",
    autocorrect: "off", spellcheck: "false", enterkeyhint: "done" });
  const ok = el("button", { class: "btn danger", onclick: async () => {
    if (input.value.trim() !== name) return;
    closeSheet();
    try { await run(); } catch (e) { toast(e.message, true); }
  } }, t("proj.trash_btn"));
  ok.disabled = true;
  input.addEventListener("input", () => { ok.disabled = input.value.trim() !== name; });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing && !ok.disabled) { e.preventDefault(); ok.click(); } });
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("proj.trash_title", { name })),
    ...checkLines(r), note,
    el("div", { class: "a-desc", style: "margin-bottom:6px" }, t("proj.type_name", { name })),
    input,
    el("div", { class: "a-buttons" }, ok, el("button", { class: "btn", onclick: closeSheet }, t("common.cancel")))));
  input.focus();
}

// A bare name renames in place; ~/… or /… is a new place
function moveTarget(path, typed) {
  if (typed.startsWith("/") || typed.startsWith("~")) return typed;
  return path.slice(0, path.lastIndexOf("/") + 1) + typed;
}

async function moveProject(path, node, after) {
  const typed = await textSheet(t("proj.move_to"), { value: shortPath(path), plain: true, maxlength: 1000 });
  if (!typed || typed === shortPath(path)) return;
  const dest = moveTarget(path, typed.replace(/\/+$/, ""));
  const r = await T.rpc("projects.check", onNode({ path, action: "move", dest }, node));
  if (r.blockers.length) { blockedSheet(r.blockers); return; }
  confirmSheet(t("proj.move_title", { name: path.split("/").pop() }),
    el("div", null, el("div", { style: "word-break:break-all; margin-bottom:6px" }, shortPath(path) + " → " + shortPath(dest)),
      ...checkLines(r)),
    async () => {
      const res = await projectRpc("projects.move", onNode({ path, dest }, node), t("proj.reason_move"));
      if (!res) return;
      toast(t("proj.moved", { path: shortPath(res.path) }));
      if (res.mcp_failed?.length) toast(t("proj.mcp_failed", { names: res.mcp_failed.map((f) => f.name).join(", ") }), true);
      after?.("move", res.path);
    }, t("proj.move_btn"));
}

async function renderTrash() {
  if (S.view?.name !== "trash") return;
  setTopbar(menuBtn(), tbTitle(t("nav.trash")), tabsBtn());
  const view = $("#view");
  view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, t("common.loading"))));
  const fnode = folderNode();
  const sw = nodeSwitch(fnode, (id) => { setFolderNode(id); renderTrash(); });
  let res;
  try {
    if (!nodeUp(fnode)) throw new Error(t("node.offline_named", { name: nodeName(fnode) }));
    res = await T.rpc("trash.list", onNode({}, fnode));
  } catch (e) { view.replaceChildren(el("div", { class: "pad" }, sw, el("div", { class: "empty" }, e.message))); return; }
  if (S.view?.name !== "trash" || folderNode() !== fnode) return;
  const entries = res.entries || [];
  view.replaceChildren(el("div", { class: "pad" }, sw,
    entries.length ? null : el("div", { class: "empty" }, t("trash.empty")),
    el("div", { class: "item-list" }, entries.map((e) => bigItem({
      icon: e.kind === "folder" ? "▤" : "⌫",
      title: e.path.split("/").pop(),
      sub: [shortPath(e.path), e.kind === "folder" ? fmtBytes(e.size) : t("trash.data_only")].filter(Boolean).join(" · "),
      side: t("trash.until", { date: new Date(e.expires_at).toLocaleDateString(I18N.lang) }),
      onclick: () => sheet(shortPath(e.path), [{ icon: "↺", label: t("trash.restore"), primary: true,
        sub: t("trash.restore_sub"),
        action: async () => {
          const done = await projectRpc("trash.restore", onNode({ id: e.id }, fnode), t("trash.reason_restore"));
          if (!done) return;
          toast(t("trash.restored", { name: e.path.split("/").pop() }));
          loadProjects(fnode).catch(() => {});
          renderTrash();
        } }]),
    }))),
    el("div", { class: "empty" }, ...tn("trash.note", { days: res.days, cmd: el("code", null, "c4ai trash") }))));
}

// ---------------------------------------------------------------- project screen

async function renderProject(path) {
  setTopbar(
    menuBtn(), backBtn(),
    el("div", { class: "tb-title" },
      el("span", { class: "crumb" }, path.split("/").pop())),
    tabsBtn()
  );
  const view = $("#view");
  const pnode = viewNode();
  const defaults = nodeDefaults(pnode);
  const backends = defaults.available_backends || defaults.backends || [defaults.backend || "claude"];
  const opts = { model: "default", mode: "default",
                 backend: defaults.backend || defaults.default_backend || backends[0] || "claude",
                 node: pnode };

  const backendRow = el("div", { class: "a-buttons", style: "margin-bottom:14px" });
  const renderBackends = () => {
    backendRow.replaceChildren(...backends.map((b) =>
      el("button", { class: "btn small" + (opts.backend === b ? " primary" : ""),
        onclick: () => {
          if (opts.backend === b) return;
          opts.backend = b;
          opts.model = "default";
          renderBackends();
          renderModels();
          hydrateBackendModels(pnode, b, renderModels);
        } }, backendName(b))));
  };
  const modelRow = el("div", { class: "a-buttons", style: "margin-bottom:14px" });
  const renderModels = () => {
    modelRow.replaceChildren(...modelsFor(pnode, opts.backend).map((m) =>
      el("button", { class: "btn small" + (opts.model === m ? " primary" : ""),
        title: modelInfoFor(pnode, m, opts.backend)?.name || null,
        onclick: () => { opts.model = m; renderModels(); } }, m === "default" ? t("model.default") : m)));
  };
  renderBackends();
  renderModels();
  if (opts.backend !== "claude") hydrateBackendModels(pnode, opts.backend, renderModels);

  const modeRow = el("div", { class: "a-buttons", style: "margin-bottom:16px" });
  const renderModes = () => {
    modeRow.replaceChildren(...S.defaults.modes.map((m) =>
      el("button", { class: "btn small" + (opts.mode === m ? " primary" : ""),
        onclick: () => { opts.mode = m; renderModes(); } }, modeName(m))));
  };
  renderModes();

  const wrap = el("div", { class: "pad" },
    el("div", { class: "card" },
      backends.length > 1
        ? el("div", { class: "eyebrow", style: "margin-top:0" }, t("project.backend")) : null,
      backends.length > 1 ? backendRow : null,
      el("div", { class: "eyebrow", style: backends.length > 1 ? null : "margin-top:0" }, t("project.model")), modelRow,
      el("div", { class: "eyebrow" }, t("project.permissions")), modeRow,
      el("button", { class: "btn primary", style: "width:100%; padding:13px",
        onclick: () => startSession(path, { ...opts, node: pnode }) }, t("project.start"))),
    canFilesOn(pnode) ? bigItem({ icon: "▤", title: t("files.title"),
      sub: canUploadOn(pnode) ? t("project.files_sub_upload") : t("project.files_sub"),
      onclick: () => nav(withViewNode({ name: "files", path }, pnode)) }) : null,
    !S.projectsApi ? null : bigItem({ icon: "⋯", title: t("proj.actions_title"),
      sub: canManageProjectsOn(pnode) ? t("proj.actions_sub_manage") : t("proj.actions_sub"),
      onclick: () => projectActions(path, pnode, (what, moved) => {
        loadProjects(pnode).catch(() => {});
        if (what === "move") nav(withViewNode({ name: "project", path: moved }, pnode));
        else if (what === "trash") nav({ name: "projects" });
        else if (S.view?.name === "project" && S.view.path === path) renderProject(path);
      }) }),
    el("div", { class: "eyebrow" }, t("project.resume")),
    projectSearchInput(path),
    el("div", { id: "past-list" }, el("div", { class: "notice" }, t("common.loading"))));
  view.replaceChildren(wrap);

  try {
    // the server lists the newest sessions only; it adds the pinned ones
    const pinnedHere = Object.entries(loadPastPins()).filter(([, cwd]) => cwd === path).map(([id]) => id);
    let { sessions, next } = await T.rpc("projects.sessions", onNode({ cwd: path, pinned: pinnedHere }, pnode));
    const list = $("#past-list");
    if (!list) return;
    const newest = (a, b) => (b.last_modified_ms || 0) - (a.last_modified_ms || 0);
    // sorted once, on entry: pinned first, each group newest first. A pin
    // toggled here and a "Show more" page leave the rows above in place.
    const pinnedNow = loadPastPins();
    sessions.sort(newest).sort((a, b) => !!pinnedNow[b.session_id] - !!pinnedNow[a.session_id]);
    // "Show more": the next page, minus what is already listed (a pinned
    // session came with the first one), appended below
    const more = async (btn) => {
      btn.disabled = true;
      try {
        const r = await T.rpc("projects.sessions", onNode({ cwd: path, offset: next }, pnode));
        const have = new Set(sessions.map((ps) => ps.session_id));
        sessions = [...sessions, ...r.sessions.filter((ps) => !have.has(ps.session_id)).sort(newest)];
        next = r.next;
        if ($("#past-list") === list) draw();
      } catch (e) {
        btn.disabled = false;
        toast(t("project.more_failed", { error: e.message }), true);
      }
    };
    const togglePin = (id) => {
      const p = loadPastPins();
      if (p[id]) delete p[id]; else p[id] = path;
      savePastPins(p);
    };
    const draw = () => {
      const pinned = loadPastPins();
      list.replaceChildren();
      if (!sessions.length) list.append(el("div", { class: "notice" }, t("project.no_past")));
      for (const ps of sessions) {
        // already a session here: open it as the session list does (fork and
        // rename are in its ⋯ menu), rather than offering to resume it again
        const held = ps.runner_sid;
        // the engine is named for every row, Claude too (as on session cards)
        const eng = ps.backend || "claude";
        const badge = [held ? t("project.in_sessions") : "",
                       eng === "claude" ? "Claude" : backendName(eng)]
          .filter(Boolean).join(" · ");
        list.append(bigItem({
          title: pastTitle(ps),
          badge: badge ? el("span", { class: "badge" }, badge) : null,
          sub: [ps.git_branch, pastSize(ps), (ps.session_id || "").slice(0, 8)].filter(Boolean).join(" · "),
          side: ageSpan(ps.last_modified_ms, !!ps.context_tokens),
          onclick: () => {
            if (!held) { pastSessionSheet(path, ps, opts); return; }
            const s = S.sessions.find((x) => x.sid === held);
            if (s) openSession(s); else openChat(held);
          },
          key: ps.session_id,
          sid: held || null,
          pin: pinToggle(!!pinned[ps.session_id], () => togglePin(ps.session_id)),
        }));
      }
      if (next != null) {
        const btn = el("button", { class: "btn", style: "width:100%", onclick: () => more(btn) }, t("common.show_more"));
        list.append(btn);
      }
      observeCards();
    };
    draw();
  } catch (e) {
    const list = $("#past-list");
    if (list) list.replaceChildren(el("div", { class: "notice error" }, t("project.list_failed", { error: e.message })));
  }
}

// the project screen's search: ⏎ opens the search screen for this project
function projectSearchInput(path) {
  const input = el("input", { class: "search-input", type: "search",
    placeholder: t("search.placeholder_project"), enterkeyhint: "search",
    autocapitalize: "none", autocorrect: "off", spellcheck: "false" });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    const q = input.value.trim();
    if (q) nav(withViewNode({ name: "search", q, path }, viewNode()));
  });
  return input;
}

// ---------------------------------------------------------------- search
// Past sessions by what was said in them (clicker4ai/search.py): names,
// your prompts and Claude's replies. The server reads every transcript per
// search (only the project's with view.path), so it runs on ⏎, not per
// keystroke. The last results stay in S.search, so back onto this screen
// does not search again. Without a project every node online is searched
// and the results come together; the nodes left out are named. Pages go
// per node (next: node -> offset).

function renderSearch() {
  if (S.view?.name !== "search") return;
  const path = S.view.path || null;
  if (path) {
    setTopbar(menuBtn(), backBtn(), el("div", { class: "tb-title" },
      el("span", { class: "crumb" }, path.split("/").pop())), tabsBtn());
  } else {
    setTopbar(menuBtn(), tbTitle(t("nav.search")), tabsBtn());
  }
  const q0 = S.view.q || "";
  const input = el("input", { class: "search-input", type: "search", value: q0,
    placeholder: t(path ? "search.placeholder_project" : "search.placeholder"), enterkeyhint: "search",
    autocapitalize: "none", autocorrect: "off", spellcheck: "false" });
  const list = el("div", { class: "item-list" });
  const view = $("#view");
  view.replaceChildren(el("div", { class: "pad" }, input,
    el("div", { class: "notice", style: "margin:-4px 0 12px" }, t("search.help")), list));

  const draw = () => {
    const r = S.search;
    list.replaceChildren();
    if (r.missing?.length) {
      list.append(el("div", { class: "notice" }, t("search.nodes_missing", { names: r.missing.join(", ") })));
    }
    if (!r.sessions.length) list.append(el("div", { class: "empty" }, t("common.nothing_found")));
    for (const ps of r.sessions) list.append(searchItem(ps));
    if (Object.values(r.next).some((n) => n != null)) {
      const btn = el("button", { class: "btn", style: "width:100%", onclick: () => more(btn) }, t("common.show_more"));
      list.append(btn);
    }
    observeCards();
  };
  const more = async (btn) => {
    const r = S.search;
    btn.disabled = true;
    try {
      const pages = await Promise.all(Object.entries(r.next).filter(([, n]) => n != null)
        .map(async ([node, offset]) => [node, await T.rpc("projects.search",
          onNode({ q: r.q, offset, ...(path ? { cwd: path } : {}) }, node))]));
      const have = new Set(r.sessions.map((ps) => (ps.node || "") + ps.session_id));
      for (const [node, page] of pages) {
        r.sessions = [...r.sessions, ...page.sessions.map((ps) => ({ ...ps, node }))
          .filter((ps) => !have.has(node + ps.session_id))];
        r.next[node] = page.next;
      }
      if (S.search === r && S.view?.name === "search" && (S.view.path || null) === path) draw();
    } catch (e) {
      btn.disabled = false;
      toast(t("search.more_failed", { error: e.message }), true);
    }
  };
  const current = (q) => S.view?.name === "search" && S.view.q === q
    && (S.view.path || null) === path;
  const run = async (q) => {
    S.view = path ? { name: "search", q, path } : { name: "search", q };
    histReplace(S.view);
    list.replaceChildren(el("div", { class: "notice" }, t("search.searching")));
    input.blur();
    try {
      // a project's sessions on its node; else every node that is up
      const all = (S.nodes || []).length ? S.nodes.map((n) => n.id) : [S.localNode];
      const nodes = path ? [viewNode()] : all.filter(nodeUp);
      const missing = path ? [] : all.filter((n) => !nodeUp(n)).map(nodeName);
      const res = await Promise.allSettled(nodes.map((node) =>
        T.rpc("projects.search", onNode(path ? { q, cwd: path } : { q }, node))));
      const sessions = [], next = {};
      res.forEach((r, i) => {
        if (r.status !== "fulfilled") {
          // a malformed query fails the same on every node: show why
          if (path || r.reason?.code === "bad_request") throw r.reason;
          missing.push(nodeName(nodes[i]));
          return;
        }
        sessions.push(...r.value.sessions.map((ps) => ({ ...ps, node: nodes[i] })));
        next[nodes[i]] = r.value.next;
      });
      if (nodes.length > 1) sessions.sort((a, b) => (b.last_modified_ms || 0) - (a.last_modified_ms || 0));
      S.search = { q, path, sessions, next, missing };
      if (current(q)) draw();
    } catch (e) {
      if (current(q))
        list.replaceChildren(el("div", { class: "notice error" }, e.message));
    }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    const q = input.value.trim();
    if (q) run(q);
  });

  if (q0 && S.search?.q === q0 && S.search.path === path) draw();
  else if (q0) run(q0);
  else if (autoFocusText()) input.focus();
}

function searchItem(ps) {
  const sn = ps.snippet;
  const held = ps.runner_sid;
  return bigItem({
    title: pastTitle(ps),
    // the engine too, Claude included, as in a project's past sessions
    badge: (() => {
      const eng = ps.backend || "claude";
      const mark = [held ? t("project.in_sessions") : "",
                    eng === "claude" ? "Claude" : backendName(eng)]
        .filter(Boolean).join(" · ");
      return mark ? el("span", { class: "badge" }, mark) : null;
    })(),
    sub: [(S.nodes || []).length > 1 ? nodeName(ps.node) : null, ps.cwd_short, pastSize(ps)]
      .filter(Boolean).join(" · "),
    extra: el("div", { class: "search-snip" },
      el("span", { class: "search-role" }, ps.role === "assistant" ? "claude: "
        : ps.role === "title" ? t("search.role_name") + ": " : t("chat.you") + ": "),
      ...(Array.isArray(sn) ? sn : []).map(([text, hit]) =>
        hit ? el("mark", { class: "find-mark" }, text) : text)),
    side: ageSpan(ps.last_modified_ms, !!ps.context_tokens),
    key: ps.session_id,
    sid: held || null,
    onclick: () => {
      if (held) {
        if (ps.find?.length) S.pendingFind = { sid: held, q: ps.find };
        const s = S.sessions.find((x) => x.sid === held);
        if (s) openSession(s); else openChat(held);
        return;
      }
      pastSessionSheet(ps.cwd, ps, { model: "default", mode: "default", find: ps.find,
        node: ps.node || S.localNode });
    },
  });
}

// ---------------------------------------------------------------- files screen
// Plain file access, no Claude (clicker4ai/files.py). Going into a folder
// replaces this screen in history, so ‹ leaves the files, not one level.

function fmtBytes(n) {
  if (n == null) return "";
  if (n < 1024) return n + " B";
  const u = ["KB", "MB", "GB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return (n < 10 ? n.toFixed(1) : Math.round(n)) + " " + u[i];
}

const fileUrl = (path, download, node = viewNode()) =>
  "/api/files/raw?path=" + encodeURIComponent(path) + (download ? "&download=1" : "")
  + (node && node !== S.localNode ? "&node=" + encodeURIComponent(node) : "");

// from: the chat that opened the view (/files), kept while going through
// folders; an upload started there returns to it, as /files upload does
function filesGo(path) {
  S.view = withViewNode({ name: "files", path: path || "", from: S.view?.from, sub: S.view?.sub },
    S.view?.node);
  histReplace(S.view);
  renderFiles(S.view.path);
}

async function renderFiles(path) {
  const view = $("#view");
  const title = (p) => p ? p.split("/").pop() || "/" : t("files.title");
  setTopbar(menuBtn(), backBtn(), tbTitle(title(path)), tabsBtn());
  const fnode = viewNode();
  if (!S.canFiles) {
    view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" },
      ...tn("files.not_allowed", { cmd: el("code", null, "c4ai devices set <device> --files") }))));
    return;
  }
  if (!canFilesOn(fnode)) {
    view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" },
      t("node.files_locked", { name: nodeName(fnode) }))));
    return;
  }
  view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, t("common.loading"))));
  let data;
  try {
    data = await T.rpc("files.list", onNode(path ? { path } : {}, fnode));
  } catch (e) {
    if (S.view?.name !== "files" || S.view.path !== path) return;
    view.replaceChildren(el("div", { class: "pad" }, el("div", { class: "empty" }, t("files.list_failed", { error: e.message }))));
    return;
  }
  if (S.view?.name !== "files" || S.view.path !== path) return;
  const dir = data.path;
  if (dir !== path && dir) { S.view.path = dir; histReplace(S.view); setTopbar(menuBtn(), backBtn(), tbTitle(title(dir)), tabsBtn()); }
  const { node } = searchableList({
    items: data.entries,
    keys: ["name"],
    placeholder: t("files.filter"),
    empty: data.entries.length ? t("files.no_match") : t("files.empty"),
    toNode: (f) => bigItem({
      icon: f.dir ? "▸" : f.image ? "◩" : "▤",
      title: f.name,
      mono: true,
      side: f.dir ? null : [fmtBytes(f.size), relTime(f.mtime)],
      onclick: () => f.dir ? filesGo(f.path) : fileSheet(f, data.entries.filter((x) => !x.dir)),
      key: f.path,
    }),
  });
  view.replaceChildren(el("div", { class: "pad" },
    dir ? el("div", { class: "notice", style: "margin-top:0" }, shortPath(dir)) : null,
    el("div", { class: "a-buttons", style: "margin-bottom:10px" },
      data.parent != null ? el("button", { class: "btn small", onclick: () => filesGo(data.parent) }, t("files.up")) : null,
      dir && canUploadOn(fnode) ? el("button", { class: "btn small", onclick: () => pickUpload(dir,
        S.view.from ? () => { if (S.view?.name === "files") goBack(); } : null) }, t("files.upload")) : null,
      dir && canUploadOn(fnode) ? el("button", { class: "btn small", onclick: async () => {
        const made = await makeFolder(dir);
        if (made && S.view?.name === "files" && S.view.path === dir) filesGo(made);
      } }, t("browse.new_folder")) : null),
    node));
}

// A file on a sheet: images as <img>, text as plain text, anything else
// just its size; every one can be downloaded.
// Keys: ↑ ↓ j k scroll, space / PgUp / PgDn a page, ← → the previous or
// next file of the folder, d downloads, ⏎ and esc close, / or ⌘F / Ctrl+F
// finds in a text file. Close holds the focus, so a stray ⏎ never starts a
// download.
// A file named in a tool card (Read, Edit, Write…), in the file viewer with
// its folder's files for ← →; the server checks it is in the device's folders.
async function openFileAt(path, cwd) {
  if (!path.startsWith("/") && cwd) path = cwd.replace(/\/$/, "") + "/" + path;
  const cut = path.lastIndexOf("/");
  const name = path.slice(cut + 1);
  let data;
  try {
    data = await T.rpc("files.list", onNode({ path: path.slice(0, cut) || "/" }, viewNode()));
  } catch (e) { toast(e.message || t("files.open_failed"), true); return; }
  const files = data.entries.filter((x) => !x.dir);
  const f = files.find((x) => x.name === name);
  if (!f) { toast(t("files.gone"), true); return; }
  fileSheet(f, files);
}

function openFiles(sid) {
  const s = S.sessions.find((x) => x.sid === sid);
  if (!s?.cwd) return;
  const view = withViewNode({ name: "files", path: s.cwd, from: sid }, nodeOf(sid));
  if (S.view?.name !== "chat" || S.view.sid !== sid || S.viewerOpen) { nav(view); return; }
  kbdReset(); closeSheet(); closeDrawer();
  S.view = { ...view, sub: true };
  histPush(S.view);
  render();
}

// An image at most 1:1 with the screen's pixels (a 1179 px iPhone
// screenshot is 590 CSS px on a 2x iPad, not the whole width) and whole on
// the sheet; a tap switches to 1:1 with scrolling and back. SVGs have no
// pixels of their own and keep their CSS size.
function imageView(f, body, src = fileUrl(f.path)) {
  const img = el("img", { class: "file-img", src, alt: f.name });
  const wrap = el("div", { class: "file-img-wrap" }, img);
  const info = el("div", { class: "notice" }, t("common.loading"));
  let fitW = 0, fullW = 0, fit = true;
  const apply = () => {
    img.style.width = (fit ? fitW : fullW) + "px";
    wrap.classList.toggle("full", !fit);
    wrap.classList.toggle("zoomable", fitW < fullW);
    info.textContent = `${img.naturalWidth}×${img.naturalHeight} · `
      + (fitW >= fullW ? "1:1" : fit ? t("image.fitted") : t("image.full"));
  };
  img.addEventListener("load", () => {
    if (!img.naturalWidth) { info.textContent = ""; return; }
    const dpr = /\.svg$/i.test(f.name) ? 1 : (window.devicePixelRatio || 1);
    fullW = img.naturalWidth / dpr;
    const fullH = img.naturalHeight / dpr;
    img.style.width = "0px";   // measure the sheet without the image
    const panel = body.closest(".sheet");
    const availH = (panel ? window.innerHeight * 0.82 - panel.offsetHeight : fullH) - 8;
    const s = Math.min(1, wrap.clientWidth / fullW, Math.max(availH, 80) / fullH);
    fitW = Math.max(1, Math.floor(fullW * s));
    apply();
  });
  img.addEventListener("error", () => { info.textContent = t("image.load_failed"); });
  img.addEventListener("click", () => { if (fitW < fullW) { fit = !fit; apply(); } });
  return [wrap, info];
}

// A find bar: the matches as <mark class="find-mark"> (case-insensitive, the
// first FIND_MAX), ⏎ / ⇧⏎ or ↓ ↑ from one to the next, esc closes the bar
// (not the viewer or the chat). search(q, terms) marks the matches of q, or
// clears them for "", and returns the marks in document order; `newestFirst`
// starts at the last one (the chat, read from the bottom), a `start` index
// on the returned list overrides that. `terms`: the words of a search
// result (show() with a list), marked each on its own until the text in
// the bar is edited.
const FIND_MAX = 2000;
function findBar({ placeholder, search, newestFirst }) {
  const input = el("input", { type: "text", placeholder, enterkeyhint: "search",
    autocapitalize: "off", autocorrect: "off", spellcheck: "false" });
  const count = el("span", { class: "ff-count" });
  const btn = (label, aria, fn) => el("button", { class: "btn small", "aria-label": aria, onclick: fn }, label);
  const bar = el("div", { class: "file-find", style: "display:none" }, input, count,
    btn("↑", t("find.prev"), () => go(-1)), btn("↓", t("find.next"), () => go(1)),
    btn("✕", t("find.close"), () => close()));
  let marks = [], cur = -1, timer = 0, terms = null;
  const label = () => {
    count.textContent = !input.value ? "" : !marks.length ? t("find.none")
      : `${cur + 1}/${marks.length}${marks.length >= FIND_MAX ? "+" : ""}`;
  };
  const go = (d) => {
    if (!marks.length) return;
    const next = (cur + d + marks.length) % marks.length;
    // re-rendered under the bar (a chat reloaded, a reply streamed in)
    if (!marks[next].isConnected) { run(); return; }
    marks[cur]?.classList.remove("cur");
    cur = next;
    marks[cur].classList.add("cur");
    marks[cur].scrollIntoView({ block: "center" });
    label();
  };
  const run = () => {
    marks = search(input.value, terms);
    cur = (marks.start ?? (newestFirst ? marks.length - 1 : 0)) - 1;
    go(1);
    label();
  };
  input.addEventListener("input", () => {
    terms = null;
    clearTimeout(timer);
    timer = setTimeout(() => { timer = 0; run(); }, 150);
  });
  input.addEventListener("keydown", (e) => {
    const act = { Enter: () => go(e.shiftKey ? -1 : 1), ArrowDown: () => go(1),
      ArrowUp: () => go(-1), Escape: close }[e.key];
    if (!act || e.isComposing) return;
    e.preventDefault();
    e.stopPropagation();   // esc and ⏎ must not reach the viewer's keys
    // ⏎ before the search ran: search now, which lands on the first match
    if (timer) { clearTimeout(timer); timer = 0; run(); if (e.key !== "Escape") return; }
    act();
  });
  function close() {
    clearTimeout(timer);
    bar.style.display = "none";
    input.value = "";
    terms = null;
    run();
    input.blur();
  }
  const open = () => {
    bar.style.display = "";
    input.focus();
    input.select();
  };
  // opened with a text already in (a search result): no focus, so a phone
  // keeps its keyboard down; a list is the result's words, each marked
  const show = (q) => {
    bar.style.display = "";
    terms = Array.isArray(q) ? q : null;
    input.value = terms ? terms.join(" ") : q;
    run();
  };
  return { bar, open, show };
}

// a RegExp with "i", not toLowerCase(): lowering may change the length of
// some characters and shift every index after them
function findRe(q) {
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // longest first: "gitea" must not lose to a shorter word it starts with
  const alt = (l) => [...l].sort((x, y) => y.length - x.length).map(esc).join("|");
  return new RegExp(Array.isArray(q) ? alt(q) : esc(q), "giu");
}

// The first mark of the newest block (paragraph, list, heading…) that
// holds every term: where the search found them all together — a later
// mention of just one of them must not win. The server's paragraph may be
// two blocks here ("Plan:" and its list), so then the newest message.
function allTermsAt(marks, terms) {
  const want = terms.map((w) => w.toLowerCase());
  const scan = (blockOf) => {
    for (let i = marks.length - 1; i >= 0;) {
      const block = blockOf(marks[i]);
      const seen = new Set();
      let j = i;
      for (; j >= 0 && blockOf(marks[j]) === block; j--) seen.add(marks[j].textContent.toLowerCase());
      if (want.every((w) => seen.has(w))) return j + 1;
      i = j;
    }
    return undefined;
  };
  return scan((mk) => mk.closest("p, li, pre, blockquote, table, h1, h2, h3, h4, h5, h6, .msg"))
    ?? scan((mk) => mk.closest(".msg"));
}

// text with its matches wrapped in marks (pushed onto `marks`); null when
// nothing matched
function markMatches(text, re, marks) {
  const frag = document.createDocumentFragment();
  let at = 0, m;
  re.lastIndex = 0;
  while (marks.length < FIND_MAX && (m = re.exec(text))) {
    frag.append(text.slice(at, m.index));
    const mark = el("mark", { class: "find-mark" }, m[0]);
    marks.push(mark);
    frag.append(mark);
    at = m.index + m[0].length;
  }
  if (!at) return null;
  frag.append(text.slice(at));
  return frag;
}

// Find in a text file on the viewer; the bar sticks to the top of the sheet
function textFinder(text, pre) {
  return findBar({ placeholder: t("find.in_file"), search: (q) => {
    const marks = [];
    const frag = q ? markMatches(text, findRe(q), marks) : null;
    if (frag) pre.replaceChildren(frag); else pre.textContent = text;
    return marks;
  } });
}

// Find in a rendered markdown file: as in the chat, a match must sit in one
// text node
function mdFinder(doc) {
  let marks = [];
  return findBar({ placeholder: t("find.in_file"), search: (q) => {
    for (const m of marks) {
      if (!m.isConnected) continue;
      const parent = m.parentNode;
      m.replaceWith(m.textContent);
      parent.normalize();
    }
    marks = [];
    if (!q) return marks;
    const re = findRe(q);
    const nodes = [];
    const walk = document.createTreeWalker(doc, NodeFilter.SHOW_TEXT);
    for (let n; (n = walk.nextNode());) nodes.push(n);
    for (const n of nodes) {
      if (marks.length >= FIND_MAX) break;
      const frag = markMatches(n.data, re, marks);
      if (frag) n.replaceWith(frag);
    }
    return marks;
  } });
}

// Find in the chat: your messages and Claude's replies, not thinking or tool
// output. A match must sit in one text node, so a phrase split by
// formatting ("foo **bar**") is not found. Older messages the server did
// not send ("… older messages not shown") are not searched either.
function chatFinder() {
  let marks = [];
  const unmark = () => {
    for (const m of marks) {
      if (!m.isConnected) continue;
      const parent = m.parentNode;
      m.replaceWith(m.textContent);
      parent.normalize();
    }
    marks = [];
  };
  return findBar({ placeholder: t("find.in_chat"), newestFirst: true, search: (q, terms) => {
    unmark();
    if (!q || !chatUI.msgs) return marks;
    const re = findRe(terms || q);
    const nodes = [];
    for (const msg of chatUI.msgs.querySelectorAll(".msg.m-user, .msg.m-assist")) {
      const walk = document.createTreeWalker(msg, NodeFilter.SHOW_TEXT);
      for (let n; (n = walk.nextNode());) if (!n.parentElement.closest(".m-edit")) nodes.push(n);
    }
    for (const n of nodes) {
      if (marks.length >= FIND_MAX) break;
      const frag = markMatches(n.data, re, marks);
      if (frag) n.replaceWith(frag);
    }
    // a hit in a folded turn opens it: a hidden mark cannot be scrolled to
    for (const mk of marks) {
      const t = mk.closest(".turn.folded");
      if (t) foldTurn(t, false, true);
    }
    if (terms) marks.start = allTermsAt(marks, terms);
    return marks;
  } });
}

async function fileSheet(f, siblings = []) {
  const body = el("div", { class: "sheet-body" });
  const dl = el("a", { class: "btn", href: fileUrl(f.path, true), download: f.name }, t("files.download"), kHint("d"));
  const i = siblings.findIndex((x) => x.path === f.path);
  const head = [
    el("div", { class: "sheet-title", style: "word-break:break-all" }, f.name),
    el("div", { class: "notice", style: "margin-top:0" }, `${fmtBytes(f.size)} · ${relTime(f.mtime)}`
      + (i >= 0 && siblings.length > 1 ? " · " + t("files.n_of", { i: i + 1, n: siblings.length }) : "")),
  ];
  const show = (...nodes) => body.replaceChildren(...head, ...nodes.filter(Boolean));
  const close = el("button", { class: "btn primary", onclick: closeSheet }, t("common.close"), kHint("⏎"));
  const foot = el("div", { class: "a-buttons" }, dl, close);
  show(...(f.image ? imageView(f, body) : [el("div", { class: "notice" }, t("common.loading"))]));
  // ← → to a sibling replaces the sheet but keeps the viewer's history entry
  const was = S.viewerOpen;
  if (!was) S.viewerSource = false;   // a markdown file opens rendered
  S.viewerOpen = false;
  rawSheet(body, foot);
  if (was) S.viewerOpen = true;
  else viewerHistory();
  document.activeElement?.blur();
  kbd.cur = close;
  if (finePointer()) close.focus({ preventScroll: true });
  const step = (d) => { const n = siblings[i + d]; if (i >= 0 && n) fileSheet(n, siblings); };
  const page = () => Math.max(40, body.clientHeight - 40);
  let toggleSource = null;
  S.sheetKeys = (key) => {
    const act = {
      ArrowDown: () => body.scrollBy(0, 48), j: () => body.scrollBy(0, 48),
      ArrowUp: () => body.scrollBy(0, -48), k: () => body.scrollBy(0, -48),
      " ": () => body.scrollBy(0, page()), PageDown: () => body.scrollBy(0, page()),
      PageUp: () => body.scrollBy(0, -page()),
      Home: () => body.scrollTo(0, 0), End: () => body.scrollTo(0, body.scrollHeight),
      ArrowRight: () => step(1), ArrowLeft: () => step(-1),
      d: () => dl.click(), Enter: closeSheet,
      "/": S.sheetFind || undefined, s: toggleSource || undefined,
    }[key];
    if (act) act();
    return !!act;
  };
  if (f.image) return;
  try {
    const r = await T.rpc("files.text", onNode({ path: f.path }, viewNode()));
    if (!body.isConnected) return;
    if (r.binary) { show(el("div", { class: "notice" }, t("files.binary"))); return; }
    const pre = el("pre", { class: "file-text" }, r.text);
    const finder = textFinder(r.text, pre);
    const cut = r.truncated ? el("div", { class: "notice warn" }, t("files.truncated", { size: fmtBytes(r.text.length) })) : null;
    foot.prepend(el("button", { class: "btn", onclick: () => S.sheetFind?.() }, t("find.button"), kHint("/")));
    if (!/\.(md|markdown)$/i.test(f.name)) {
      show(finder.bar, pre, cut);
      S.sheetFind = finder.open;
      return;
    }
    // markdown rendered, s or Source for the text; the choice holds for
    // ← → while the viewer stays open. Each view keeps its own search.
    const doc = el("div", { class: "msg m-assist", html: md(r.text) });
    const docFinder = mdFinder(doc);
    const srcBtn = el("button", { class: "btn" });
    const draw = () => {
      const src = S.viewerSource;
      show(...(src ? [finder.bar, pre] : [docFinder.bar, doc]), cut);
      S.sheetFind = src ? finder.open : docFinder.open;
      srcBtn.replaceChildren(t(src ? "files.preview" : "files.source"), kHint("s"));
      body.scrollTo(0, 0);
    };
    toggleSource = () => { S.viewerSource = !S.viewerSource; draw(); };
    srcBtn.onclick = toggleSource;
    foot.prepend(srcBtn);
    draw();
  } catch (e) {
    if (body.isConnected) show(el("div", { class: "notice error" }, e.message));
  }
}

// One or more files; onPicked runs once they are chosen (a cancelled picker
// fires nothing)
function pickUpload(dir, onPicked) {
  const input = el("input", { type: "file", multiple: "", style: "display:none" });
  input.addEventListener("change", () => {
    const files = [...(input.files || [])];
    input.remove();
    if (!files.length) return;
    onPicked?.();
    uploadFiles(dir, files);
  });
  document.body.append(input);
  input.click();
}

// One after another, so a name conflict asks about one file at a time
async function uploadFiles(dir, files, node = viewNode()) {
  const many = files.length > 1;
  let done = 0;
  for (const [i, f] of files.entries()) {
    const r = await uploadFile(dir, f, f.name, many ? `${i + 1}/${files.length} ` : "", node);
    if (r === "locked") return;
    if (r) done += 1;
  }
  if (many) toast(t("upload.done_many", { done, n: files.length, dir: shortPath(dir) }), done < files.length);
  if (done && S.view?.name === "files" && S.view.path === dir) renderFiles(dir);
}

// An existing name is never overwritten: the server says 409 before
// reading the body, and the file goes up again under a new name or not at all.
// true when it went up, false when not, "locked" when the session locked.
async function uploadFile(dir, file, name, count = "", node = S.localNode) {
  const q = `?dir=${encodeURIComponent(dir)}&name=${encodeURIComponent(name)}`
    + (node && node !== S.localNode ? `&node=${encodeURIComponent(node)}` : "");
  toast(t("upload.uploading", { name: count + name }));
  let res;
  try {
    res = await fetch("/api/files/upload" + q, { method: "PUT", body: file,
      headers: { "Content-Type": "application/octet-stream", "X-C4AI-Upload": "1" } });
  } catch (e) { toast(t("upload.failed", { error: e.message }), true); return false; }
  if (res.status === 409) {
    const next = await textSheet(t("upload.exists", { name }), { value: name, plain: true, maxlength: 255 });
    if (next && next !== name) return uploadFile(dir, file, next, count, node);
    if (next === name) toast(t("upload.taken"), true);
    return false;
  }
  if (res.status === 423) { showLock(); return "locked"; }
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    toast(t("upload.failed", { error: detail }), true);
    return false;
  }
  if (!count) toast(t("upload.done", { name }));
  return true;
}

// /files upload (or /files-upload) in a chat: the project's folders on a
// sheet over the chat, never above the session's folder; picking the files
// closes it, and the uploads report in toasts while the chat is back.
// Keys: ⏎ acts on the highlighted row, which is "Choose files…" whenever a
// folder opens, so ⏎ uploads here and ↓ ⏎ enters a folder; → enters the
// highlighted folder, ← or Backspace goes up, u chooses files wherever the
// highlight is, n makes a folder here and opens it. ⏎ waits out the grace
// period, so the ⏎ that sent the command cannot also open the picker.
async function uploadSheet(sid) {
  const base0 = S.sessions.find((x) => x.sid === sid)?.cwd;
  if (!base0) { toast(t("upload.no_folder"), true); return; }
  const body = el("div", { class: "sheet-body" });
  rawSheet(body);
  const opened = Date.now();
  // with a keyboard the keys leave the message box for the sheet at once
  if (finePointer() && isTyping(document.activeElement)) document.activeElement.blur();
  let base = null;   // the folder as the server names it (symlinks resolved)
  let choose = null, up = null;   // up: the folder above, or null at the top
  const current = () => {
    const a = document.activeElement;
    if (a && body.contains(a) && a.tagName === "BUTTON") return a;
    return kbd.cur && body.contains(kbd.cur) ? kbd.cur : null;
  };
  const keys = (key) => {
    const act = {
      Enter: () => { if (Date.now() - opened >= KBD_GRACE) current()?.click(); },
      ArrowRight: () => { const d = current()?.dataset.dir; if (d) show(d); },
      ArrowLeft: () => { if (up) show(up); },
      Backspace: () => { if (up) show(up); },
      u: () => choose?.click(),
      n: () => mk?.click(),
    }[key];
    if (act) act();
    return !!act;
  };
  S.sheetKeys = keys;
  let mk = null;   // the "new folder" button of the folder on show
  // the name sheet replaces this one: put it back, in the new folder if made
  const newFolder = async (dir) => {
    const made = await makeFolder(dir);
    rawSheet(body);
    S.sheetKeys = keys;
    show(made || dir);
  };
  const show = async (path) => {
    choose = up = mk = null;
    const head = el("div", { class: "sheet-title" }, t("upload.to"));
    body.replaceChildren(head, el("div", { class: "notice" }, t("common.loading")));
    let data;
    try {
      data = await T.rpc("files.list", onNode({ path }, nodeOf(sid)));
    } catch (e) {
      if (body.isConnected) body.replaceChildren(head, el("div", { class: "notice error" }, e.message));
      return;
    }
    if (!body.isConnected || !data.path) return;
    const dir = data.path;
    base ??= dir;
    const inside = dir !== base && dir.startsWith(base.replace(/\/$/, "") + "/");
    up = inside && data.parent ? data.parent : null;
    choose = el("button", { class: "btn primary", onclick: () => pickUpload(dir, closeSheet) },
      t("upload.choose"), kHint("u"));
    mk = el("button", { class: "btn", onclick: () => newFolder(dir) }, t("browse.new_folder"), kHint("n"));
    body.replaceChildren(head,
      el("div", { class: "notice", style: "margin-top:0" }, shortPath(dir)),
      el("div", { class: "a-buttons", style: "margin-bottom:10px" }, choose,
        up ? el("button", { class: "btn", onclick: () => show(up) }, t("files.up"), kHint("←")) : null, mk),
      ...data.entries.filter((f) => f.dir).map((f) =>
        el("button", { class: "sheet-item", "data-dir": f.path, onclick: () => show(f.path) },
          el("span", { class: "si-icon" }, "▸"),
          el("div", { class: "si-main", style: "font-family:var(--mono)" }, f.name))));
    kbd.cur = choose;
    if (finePointer()) choose.focus({ preventScroll: true });
  };
  show(base0);
}

// "84k · opus-5": what resuming loads into the prompt cache again, and the
// model it was on (the same tokens cost several times more on Opus)
function pastSize(ps) {
  if (!ps.context_tokens) return "";
  return t("ctx.label", { v: fmtTokens(ps.context_tokens) }) + (ps.model ? " · " + shortModel(ps.model) : "");
}

// Name a past session without resuming it: the server appends the title to
// its transcript, as /rename in the terminal does
function renamePastSession(path, ps, node = S.localNode) {
  const old = ps.summary && ps.summary !== PAST_UNTITLED ? ps.summary : "";
  const input = el("input", { type: "text", value: old, maxlength: 64,
    autocapitalize: "sentences", enterkeyhint: "done" });
  const save = async () => {
    closeSheet();
    const title = input.value.trim();
    if (!title || title === ps.summary) return;
    try {
      await T.rpc("projects.rename", onNode({ session_id: ps.session_id, cwd: path, title,
        backend: ps.backend || "claude" }, node));
      toast(t("common.renamed"));
      if (S.view?.name === "project" && S.view.path === path) renderProject(path);
    } catch (e) { toast(e.message, true); }
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("session.name")),
    input,
    el("div", { class: "a-buttons" },
      el("button", { class: "btn primary", onclick: save }, t("common.save")),
      el("button", { class: "btn", onclick: closeSheet }, t("common.cancel")))));
  input.focus();
  input.setSelectionRange(old.length, old.length);
}

function pastSessionSheet(path, ps, opts) {
  const body = el("div", { class: "sheet-col" });
  body.append(
    el("div", { class: "sheet-title" }, pastTitle(ps)),
    el("div", { style: "font-family:var(--mono);font-size:11px;color:var(--dim);margin:-6px 0 8px" },
      [ps.cwd_short, pastSize(ps)].filter(Boolean).join(" · ")),
    el("button", { class: "sheet-item", onclick: async () => {
      closeSheet(); await startSession(path, { ...opts, backend: ps.backend || opts.backend,
        resume: ps.session_id, title: ps.summary });
    } }, el("span", { class: "si-icon" }, "▶"), el("div", { class: "si-main" }, t("past.resume"),
      el("div", { class: "si-sub" }, t("past.resume_sub")))),
    el("button", { class: "sheet-item", onclick: async () => {
      closeSheet(); await startSession(path, { ...opts, backend: ps.backend || opts.backend,
        resume: ps.session_id, fork: true, title: forkTitle(ps.summary || t("session.unnamed")) });
    } }, el("span", { class: "si-icon" }, "⑂"), el("div", { class: "si-main" }, t("past.fork"),
      el("div", { class: "si-sub" }, t("past.fork_sub")))),
    el("button", { class: "sheet-item", onclick: () => renamePastSession(path, ps, opts.node || S.localNode) },
      el("span", { class: "si-icon" }, "✎"), el("div", { class: "si-main" }, t("common.rename"),
      el("div", { class: "si-sub" }, t("past.rename_sub")))),
    el("div", { id: "peek", class: "sheet-body", style: "margin-top:10px" },
      el("div", { class: "notice" }, t("past.loading_preview")))
  );
  rawSheet(body);
  T.rpc("projects.preview", onNode({ session_id: ps.session_id, cwd: path,
    backend: ps.backend || "claude" }, opts.node || S.localNode))
    .then(({ messages }) => {
      const peek = $("#peek");
      if (!peek) return;
      peek.replaceChildren(...(messages.length ? messages : []).map((m) =>
        el("div", { class: "notice", style: m.role === "user" ? "color:var(--text)" : "" },
          (m.role === "user" ? t("chat.you") + ": " : "claude: ") + m.text.slice(0, 200))));
      if (!messages.length) peek.replaceChildren(el("div", { class: "notice" }, t("past.no_preview")));
    }).catch(() => {});
}

async function startSession(cwd, opts) {
  try {
    const params = onNode({
      cwd, model: opts.model, mode: opts.mode,
      ...(opts.backend ? { backend: opts.backend } : {}),
      resume: opts.resume || null, fork: !!opts.fork, title: opts.title || "",
    }, opts.node || S.localNode);
    const started = (snap) => {
      upsertSession(snap);
      if (opts.find?.length) S.pendingFind = { sid: snap.sid, q: opts.find };
      openChat(snap.sid);
    };
    try {
      started(await T.rpc("sessions.create", params));
    } catch (e) {
      if (e.code === "untrusted") { trustSheet(e, () => startSession(cwd, opts), opts.node || S.localNode); return; }
      if (e.code !== "runner_limit") throw e;
      // offer to stop one, then start this session for real
      runnerLimitSheet(e, async () => started(await T.rpc("sessions.create", params)));
    }
  } catch (e) { toast(t("session.start_failed", { error: e.message }), true); }
}

// The node a new incognito chat opens on: chosen once and remembered on
// this device (a node is an account and who pays). A remembered node that
// is offline or no longer allowed is not used: the sheet asks again.
const INCOGNITO_NODE_KEY = "c4ai_incognito_node";
function incognitoChoices() {
  const ids = S.incognitoNodes?.length ? S.incognitoNodes : [S.localNode];
  return ids.filter((id) => nodeUp(id) && !nodeLocked(id, "incognito"));
}
function incognitoNode() {
  let id = null;
  try { id = localStorage.getItem(INCOGNITO_NODE_KEY); } catch {}
  const ok = incognitoChoices();
  return id && ok.includes(id) ? id : ok.length === 1 ? ok[0] : null;
}

// This device's incognito chat: the one it has, else a new one. The server
// keeps it to one per device and node and erases it after 24 h idle
// (sessions.py).
function openIncognito() {
  const mine = S.sessions.find((s) => s.incognito);
  if (mine) { openChat(mine.sid); return; }
  const models = () => modelsFor(opts.node, "claude");
  // a web question rarely needs more: the cheapest model is the suggestion
  const cheap = () => models().find((m) => /haiku/i.test(m)) || "default";
  const modes = S.defaults?.incognito_modes || ["default"];
  const opts = { model: "default", mode: "default", node: incognitoNode() };
  opts.model = cheap();
  const choices = incognitoChoices();
  // whether auto works with the model: the CLI says (model_info); without
  // its word Haiku counts as no (the CLI would fall back to default)
  const autoOk = () => {
    const info = modelInfoFor(opts.node, opts.model, "claude");
    return info ? info.auto : !/haiku/i.test(opts.model);
  };
  const start = async () => {
    if (!opts.node) { toast(t("incognito.pick_node"), true); return; }
    try { localStorage.setItem(INCOGNITO_NODE_KEY, opts.node); } catch {}
    closeSheet();
    const params = onNode({ model: opts.model, mode: opts.mode }, opts.node);
    const started = (snap) => { upsertSession(snap); openChat(snap.sid); };
    try {
      try {
        started(await T.rpc("sessions.incognito", params));
      } catch (e) {
        if (e.code !== "runner_limit") throw e;
        runnerLimitSheet(e, async () => started(await T.rpc("sessions.incognito", params)));
      }
    } catch (e) { toast(t("session.start_failed", { error: e.message }), true); }
  };
  const modelRow = el("div", { class: "a-buttons", style: "margin-bottom:14px" });
  const modeRow = el("div", { class: "a-buttons", style: "margin-bottom:16px" });
  const render = () => {
    if (!models().includes(opts.model)) opts.model = cheap();   // another node
    if (opts.mode === "auto" && !autoOk()) opts.mode = "default";
    modelRow.replaceChildren(...models().map((m) =>
      el("button", { class: "btn small" + (opts.model === m ? " primary" : ""),
        onclick: () => { opts.model = m; render(); } }, m === "default" ? t("model.default") : m)));
    modeRow.replaceChildren(...modes.map((m) =>
      el("button", { class: "btn small" + (opts.mode === m ? " primary" : ""),
        disabled: m === "auto" && !autoOk() ? "" : null,
        onclick: () => { opts.mode = m; render(); } }, modeName(m))));
    nodeRow.replaceChildren(...choices.map((id) =>
      el("button", { class: "btn small" + (opts.node === id ? " primary" : ""),
        onclick: () => { opts.node = id; render(); } }, nodeName(id))));
  };
  // which node (account) runs it: only when there is a choice
  const nodeRow = el("div", { class: "a-buttons", style: "margin-bottom:14px" });
  render();
  rawSheet(el("div", null,
    el("div", { class: "sheet-title" }, t("incognito.title")),
    el("div", { class: "a-desc", style: "margin-bottom:14px" }, t("incognito.body")),
    choices.length > 1 ? el("div", { class: "eyebrow", style: "margin-top:0" }, t("incognito.node")) : null,
    choices.length > 1 ? nodeRow : null,
    el("div", { class: "eyebrow", style: "margin-top:0" }, t("project.model")), modelRow,
    el("div", { class: "eyebrow" }, t("project.permissions")), modeRow,
    el("button", { class: "btn primary", style: "width:100%; padding:13px", onclick: start },
      t("project.start"))));
}

// Delete, or for an incognito chat End & erase, which takes its transcripts
// and folder with it (SessionManager.delete on the server)
function deleteItem(s, after) {
  const inc = !!s.incognito;
  return { icon: "✕", label: inc ? t("delete.erase") : t("delete.session"), danger: true,
    sub: inc ? t("delete.erase_sub") : null,
    action: () => confirmSheet(
      inc ? t("delete.erase_title") : t("delete.title", { name: s.title || t("tabs.session") }),
      inc ? t("delete.erase_body") : t("delete.body"),
      async () => {
        await T.rpc("sessions.delete", { sid: s.sid });
        delete S.events[s.sid]; S.subs.delete(s.sid); closeTab(s.sid);
        toast(inc ? t("delete.erased") : t("delete.deleted"));
        if (S.view?.name === "chat" && S.view.sid === s.sid) nav({ name: "home" });
        after?.();
      }) };
}

// ---------------------------------------------------------------- chat

function enterTab(sid) {
  // most recently entered last; the Tabs view shows it first
  S.tabs = S.tabs.filter((t) => t !== sid);
  S.tabs.push(sid);
  S.lastTab = sid;
  saveTabs();
}

function openChat(sid) {
  primeFocus();
  enterTab(sid);
  nav({ name: "chat", sid });
}

// A card opens where the session is being driven: its True View while a
// terminal is open, the chat otherwise ("Open chat" in the ⋯ menu)
function openSession(s) {
  if (s.terminal && canTrueViewOn(nodeOf(s.sid), s) && canTerminalOn(nodeOf(s.sid))
      && !s.incognito && !sessionDown(s.sid)) {
    openTrueView(s.sid);
  } else openChat(s.sid);
}

function updateNodeBar(sid) {
  const bar = $("#node-bar");
  if (!bar) return;
  const node = nodeOf(sid);
  const down = !nodeUp(node);
  // new code waits for the node's sessions: only a note, the box stays
  // (a new message is refused and comes back, node.DRAIN_COMMANDS)
  const drain = !down && nodeById(node)?.draining;
  bar.classList.toggle("hidden", !down && !drain);
  if (down) {
    bar.textContent = t(nodeById(node)?.status === "update" ? "node.chat_update" : "node.chat_offline",
      { name: nodeName(node) });
  } else if (drain) {
    bar.textContent = t("node.chat_draining", { name: nodeName(node) });
  }
  $("#chat-wrap")?.classList.toggle("node-off", down);
  const input = $("#chat-input");
  if (input) input.disabled = down;
  for (const id of ["#send-btn", "#stop-btn"]) { const b = $(id); if (b) b.disabled = down; }
}

function currentSession() {
  return S.sessions.find((s) => s.sid === S.view?.sid);
}

function renderChat(sid) {
  const s = S.sessions.find((x) => x.sid === sid);
  chatUI.sid = sid;
  chatUI.byTool = {}; chatUI.byReq = {}; chatUI.provText = []; chatUI.provThink = [];

  setTopbar(
    menuBtn(), backBtn(),
    el("div", { class: "tb-title", onclick: () => infoSheet(sid), style: "cursor:pointer" },
      el("span", { class: "dot " + ((S.status[sid] || {}).state || "detached"), id: "hdr-dot" }),
      el("div", { style: "min-width:0" },
        el("div", { class: "crumb", id: "hdr-title" }, s?.title || t("tabs.session")),
        el("div", { class: "tb-sub", id: "hdr-sub" }, s?.project || ""))),
    el("div", { class: "tb-chips" },
      // True View only with the device's terminal grant (pair --terminal),
      // never in an incognito chat (the server refuses it too), nor on a
      // node whose owner switched it off
      canTrueViewOn(nodeOf(sid), s) && canTerminalOn(nodeOf(sid)) && !s?.incognito ? el("button", { class: "tb-btn tb-text" + (s?.terminal ? " tv-on" : ""), id: "hdr-tv",
        "aria-label": t("tv.label"), onclick: () => openTrueView(sid) }, ...tvBtnContent(s)) : null,
      el("button", { class: "tb-btn", onclick: () => infoSheet(sid) }, "ⓘ"),
      tabsBtn())
  );

  const msgs = el("div", { id: "msgs" });
  chatUI.msgs = msgs;
  chatUI.turn = null;
  // "follow the bottom" changes only on a scroll, never on growth: a tool
  // card that opens on an error grows by more than the margin at once, and
  // measured after the growth the chat would think it was scrolled away.
  // Growth never moves scrollTop down, so a move up is the reader's own.
  chatUI.follow = true;
  let lastTop = 0;
  msgs.addEventListener("scroll", () => {
    if (msgs.scrollTop < lastTop - 1 || nearBottom()) chatUI.follow = nearBottom();
    lastTop = msgs.scrollTop;
  }, { passive: true });
  const statusLine = el("div", { id: "status-line", class: "quiet" },
    el("span", { class: "caret" }, "❯"), el("span", { class: "s-text" }, ""),
    el("span", { class: "s-usage" }, ""));
  // ⏎ inserts a newline (a phone's return key must never send a half-written
  // message); ⌘⏎ / Ctrl⏎ sends, so the key hint is "enter", not "send"
  const input = el("textarea", { class: "c-input", id: "chat-input", rows: 1,
    placeholder: t("chat.placeholder"), enterkeyhint: "enter" });
  const sendBtn = el("button", { class: "c-btn send", id: "send-btn", onclick: () => sendOrStop() }, "↑");
  // with text in the box ↑ sends it, so a running turn needs its own ■
  const stopBtn = el("button", { class: "c-btn stop hidden", id: "stop-btn",
    "aria-label": t("session.stop"), onclick: () => stopTurn() }, "■");

  // the draft holds the pastes too (composeText): they become chips again
  chatPastes[sid] = [];
  input.value = takePastes(sid, getDraft(sid));
  input.addEventListener("input", () => {
    setDraft(sid, composeText(sid, input.value));
    kbd.typedAt = Date.now();
    input.style.height = "auto";
    // border-box: the height includes the border, scrollHeight does not —
    // without it the text is 2 px short and a scrollbar shows at once
    const border = input.offsetHeight - input.clientHeight;
    input.style.height = Math.min(input.scrollHeight + border, 132) + "px";
    updateSendBtn();
  });
  input.addEventListener("keydown", (e) => {
    if (homeEnd(input, e)) return;
    // ⏎ is a newline, never a send: a phone's on-screen return key sits where
    // a desktop's Enter does and was sending half-written messages. Only
    // ⌘⏎ / Ctrl⏎ sends, and that is a key a phone cannot press by accident.
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.isComposing) {
      e.preventDefault(); sendOrStop(true);
    }
  });

  // an image pasted into the box goes with the message, not as text; so
  // does a long text, as a chip (chatPastes)
  input.addEventListener("paste", (e) => {
    const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) { e.preventDefault(); addChatImages(sid, files); return; }
    const raw = e.clipboardData?.getData("text/plain") || "";
    const text = raw.replace(/\s+$/, "");
    if (text.length < PASTE_MIN_CHARS && lineCount(text) < PASTE_MIN_LINES) {
      // iOS offers a text that starts like a URL ("Backtest: …" = scheme
      // "backtest:") also as text/uri-list, percent-encoded with the scheme
      // lowercased, and Safari pastes that one: put in the plain text
      const uri = e.clipboardData?.getData("text/uri-list") || "";
      if (!raw || !uri || uri === raw) return;
      e.preventDefault();
      input.setRangeText(raw, input.selectionStart, input.selectionEnd, "end");
      input.dispatchEvent(new Event("input"));
      return;
    }
    e.preventDefault();
    (chatPastes[sid] ||= []).push({ text, lines: lineCount(text) });
    pastesChanged(sid);
  });

  const composer = el("div", { id: "composer" },
    el("button", { class: "c-btn", onclick: () => palette(sid) }, "/"),
    input, stopBtn, sendBtn);
  const imgStrip = el("div", { id: "c-images", class: "hidden" });

  // while True View runs, the chat is a look back: a way back to the terminal
  const tvBar = el("div", { id: "tv-bar", class: s?.terminal ? "" : "hidden" },
    el("span", null, t("tv.running")),
    el("button", { onclick: () => openTrueView(sid) }, t("tv.back")));

  // the session's node is away: what is loaded stays, nothing can be sent
  const nodeBar = el("div", { id: "node-bar", class: "hidden" });
  // a handoff's digest still waits for the first message (the snapshot
  // carries its size, never its text)
  const handoffBar = el("div", { id: "handoff-bar", class: "hidden" });

  chatUI.find = chatFinder();
  chatUI.find.bar.classList.add("chat-find");
  $("#view").replaceChildren(el("div", { id: "chat-wrap" }, chatUI.find.bar, msgs, statusLine, nodeBar, tvBar, handoffBar, imgStrip, composer));
  updateNodeBar(sid);
  renderChatImages(sid);
  if (input.value) input.dispatchEvent(new Event("input"));   // a restored draft: size the box

  if (S.events[sid]) renderChatTranscript(sid);
  else msgs.append(el("div", { class: "notice", id: "chat-loading" }, t("chat.loading")));
  subscribe(sid);
  updateChatHeader();
  updateStatusLine();
  // back in a chat, typing goes to the message box at once — only with a
  // keyboard, a phone would pop its on-screen one over the transcript
  if ((autoFocusText() || primed()) && !overlayOpen()) input.focus({ preventScroll: true });
}

// Interrupts the chat's running turn; false when there is none to stop.
function stopTurn() {
  const sid = chatUI.sid;
  if (!["working", "compacting", "starting"].includes((S.status[sid] || {}).state)) return false;
  wsSend({ type: "interrupt", session_id: sid });
  return true;
}

function sendOrStop(fromKeyboard) {
  const sid = chatUI.sid;
  const input = $("#chat-input");
  const text = input.value.trim();
  const images = chatImages[sid]?.length;
  const pastes = chatPastes[sid]?.length;
  // an empty box: ■ stops the turn, ⏎ never (a quick second ⏎ after a send
  // stopped the reply) and a tap only 1 s after a send (↑ turns into ■ there)
  if (!text && !images && !pastes) {
    if (!fromKeyboard && Date.now() - (chatUI.sentAt || 0) > 1000) stopTurn();
    return;
  }
  // a send now would leave out an image still being prepared
  if (imgPrep[sid]) { toast(t("chat.images_preparing")); return; }
  if (text && !pastes && handleLocalCommand(sid, text)) { input.value = ""; input.style.height = "auto"; setDraft(sid, ""); return; }
  const full = composeText(sid, text);
  if (currentSession()?.terminal) { tvSendSheet(sid, full, fromKeyboard); return; }
  sendText(sid, full, fromKeyboard);
}

// Long text pasted into the box, per chat: [{ text, lines }], a chip
// instead of the text (as claude.ai does). It goes in the message as a
// <paste> block in front of what was typed, so the model gets all of it,
// and the chat shows the block as a chip again (userBody). The draft keeps
// the blocks too, so they survive a reload.
const chatPastes = {};
const PASTE_MIN_CHARS = 2000, PASTE_MIN_LINES = 40;
const PASTE_RE = /<paste lines="\d+">\n([\s\S]*?)\n<\/paste>/g;   // sessions.PASTE_RE
const lineCount = (s) => s.split("\n").length;

// The message the box holds: its pastes, then the typed text
function composeText(sid, typed) {
  const blocks = (chatPastes[sid] || []).map((p) => `<paste lines="${p.lines}">\n${p.text}\n</paste>`);
  return [...blocks, typed].filter(Boolean).join("\n\n");
}

// Text going back into the box (a draft, a refused message, a rewound
// prompt): its blocks become chips again, in front of any there. Returns
// the rest.
function takePastes(sid, text) {
  const found = [...text.matchAll(PASTE_RE)].map((m) => ({ text: m[1], lines: lineCount(m[1]) }));
  if (!found.length) return text;
  chatPastes[sid] = [...found, ...(chatPastes[sid] || [])];
  renderChatImages(sid);
  return text.replace(PASTE_RE, "").trim();
}

function pastesChanged(sid) {
  renderChatImages(sid);
  updateSendBtn();
  const input = chatUI.sid === sid ? $("#chat-input") : null;
  if (input) setDraft(sid, composeText(sid, input.value));
}

// A long text in a sheet, to read and copy: a paste, or a whole message
function longTextSheet(title, text) {
  rawSheet(el("div", { class: "sheet-body" },
    el("div", { class: "sheet-title" }, title),
    el("pre", { class: "text-view" }, text)),
  el("div", { class: "a-buttons" },
    el("button", { class: "btn", onclick: () => copyText(text) }, t("copy.label")),
    el("button", { class: "btn primary", onclick: closeSheet }, t("common.close"))));
}

// Images waiting in the box, per chat: [{ media_type, data, url }] (data:
// base64, url: the thumbnail's object URL). Sent with the next message,
// scaled to IMG_EDGE (above 20 images in a request the API refuses larger
// ones); the server takes IMG_MAX per message.
const chatImages = {};
const IMG_MAX = 5, IMG_EDGE = 2000, IMG_KEEP = 1.5 * 1024 * 1024;
const IMG_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];

const imagePayload = (imgs) => imgs.map(({ media_type, data }) => ({ media_type, data }));

// Images still being prepared, per chat: sending waits for them
const imgPrep = {};

async function addChatImages(sid, files) {
  imgPrep[sid] = (imgPrep[sid] || 0) + 1;
  updateSendBtn();
  try {
    for (const f of files) {
      // looked up after each image: a put-back may have replaced the array
      const full = () => (chatImages[sid]?.length || 0) >= IMG_MAX;
      if (full()) { toast(t("chat.images_max", { n: IMG_MAX }), true); break; }
      try {
        const im = await prepImage(f);
        if (full()) { URL.revokeObjectURL(im.url); toast(t("chat.images_max", { n: IMG_MAX }), true); break; }
        (chatImages[sid] ||= []).push(im);
        renderChatImages(sid);
      } catch (e) { toast(t("chat.image_failed", { error: e.message || e }), true); }
    }
  } finally { imgPrep[sid]--; }
  renderChatImages(sid);
  updateSendBtn();
}

// A rewound prompt's images, read back from the transcript, go back into
// the box in front of any added since
function putBackImages(sid, images, lost) {
  const back = images.map(({ media_type, data }) => {
    const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
    return { media_type, data, url: URL.createObjectURL(new Blob([bytes], { type: media_type })) };
  });
  const imgs = chatImages[sid] = [...back, ...(chatImages[sid] || [])];
  for (const im of imgs.splice(IMG_MAX)) URL.revokeObjectURL(im.url);
  renderChatImages(sid);
  updateSendBtn();
  if (lost) toast(t("rewind.images_lost", { n: lost }), true);
}

// A file as the API takes it: as it is when small enough in a known format,
// else redrawn at most IMG_EDGE px — a PNG stays PNG (sharp text) if that
// fits IMG_KEEP, anything else becomes JPEG 0.85 on white.
async function prepImage(file) {
  const bmp = await createImageBitmap(file);
  const scale = Math.min(1, IMG_EDGE / Math.max(bmp.width, bmp.height));
  let blob = file;
  if (!(IMG_TYPES.includes(file.type) && scale === 1 && file.size <= IMG_KEEP)) {
    const c = el("canvas", { width: Math.round(bmp.width * scale), height: Math.round(bmp.height * scale) });
    const ctx = c.getContext("2d");
    ctx.drawImage(bmp, 0, 0, c.width, c.height);
    const enc = (type, q) => new Promise((ok) => c.toBlob(ok, type, q));
    blob = file.type === "image/png" ? await enc("image/png") : null;
    if (!blob || blob.size > IMG_KEEP) {
      ctx.globalCompositeOperation = "destination-over";   // transparency → white
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, c.width, c.height);
      blob = await enc("image/jpeg", 0.85);
    }
  }
  bmp.close();
  if (!blob) throw new Error(t("image.load_failed"));
  const data = await new Promise((ok, fail) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(",")[1]);
    r.onerror = () => fail(r.error);
    r.readAsDataURL(blob);
  });
  return { media_type: blob.type, data, url: URL.createObjectURL(blob) };
}

function renderChatImages(sid) {
  const strip = $("#c-images");
  if (!strip || chatUI.sid !== sid) return;
  const imgs = chatImages[sid] || [];
  const pastes = chatPastes[sid] || [];
  strip.classList.toggle("hidden", !imgs.length && !pastes.length);
  strip.replaceChildren(...imgs.map((im) => el("div", { class: "c-img" },
    el("img", { src: im.url, alt: "" }),
    el("button", { class: "c-img-x", "aria-label": t("chat.image_remove"), onclick: () => {
      URL.revokeObjectURL(im.url);
      imgs.splice(imgs.indexOf(im), 1);
      renderChatImages(sid);
      updateSendBtn();
    } }, "✕"))),
  ...pastes.map((p) => el("div", { class: "c-img" },
    el("button", { class: "c-paste", onclick: () => longTextSheet(t("chat.paste", { n: p.lines }), p.text) },
      "📄 " + t("chat.paste", { n: p.lines })),
    el("button", { class: "c-img-x", "aria-label": t("chat.paste_remove"), onclick: () => {
      pastes.splice(pastes.indexOf(p), 1);
      pastesChanged(sid);
    } }, "✕"))));
}

// A user message's body: its <paste> blocks as chips that open the text.
// A message the chat holds clipped (read from the transcript, e.g. typed in
// True View) shows its first lines and "Show all", which reads the whole
// text back from the transcript.
const CLIP_MARK = /\n… \[\d+ chars truncated\] …\n/;   // events.clip_count
const CLIP_LINES = 20;
function userBody(sid, ev) {
  const text = ev.text || "";
  if (CLIP_MARK.test(text)) {
    const head = text.split("\n").slice(0, CLIP_LINES).join("\n").slice(0, 3000);
    return [head + "\n…", ev.seq ? el("div", { class: "m-images" },
      el("button", { class: "m-img", onclick: () => showWholeMessage(sid, ev.seq) }, t("chat.show_all"))) : null];
  }
  const out = [];
  let at = 0;
  for (const m of text.matchAll(PASTE_RE)) {
    const before = text.slice(at, m.index).trim();
    if (before) out.push(before);
    const lines = lineCount(m[1]);
    out.push(el("div", { class: "m-images" },
      el("button", { class: "m-img", onclick: () => longTextSheet(t("chat.paste", { n: lines }), m[1]) },
        "📄 " + t("chat.paste", { n: lines }))));
    at = m.index + m[0].length;
  }
  const rest = at ? text.slice(at).trim() : text;
  if (rest) out.push(rest);
  return out;
}

async function showWholeMessage(sid, seq) {
  try {
    const r = await api("/api/sessions/text?sid=" + encodeURIComponent(sid) + "&seq=" + seq);
    longTextSheet(t("chat.message"), r.text);
  } catch (e) { toast(e.message, true); }
}

// 🖼 in a message bubble, one per image: opens it, read back from the
// session's transcript (the server keeps no copy) by hash, else by the
// event's seq and the image's place in it
function imageMarkers(sid, ids, seq) {
  if (!ids?.length) return null;
  return el("div", { class: "m-images" }, ids.map((id, i) =>
    el("button", { class: "m-img", disabled: id ? null : "",
      onclick: () => chatImageSheet(sid, id, ids.length > 1 ? i + 1 : 0, seq, i) },
    "🖼 " + (ids.length > 1 ? t("chat.image_n", { n: i + 1 }) : t("chat.image")))));
}

function chatImageSheet(sid, id, n, seq, i) {
  const body = el("div", { class: "sheet-body" });
  const src = "/api/sessions/image?sid=" + encodeURIComponent(sid) + "&id=" + encodeURIComponent(id)
    + (seq ? `&seq=${seq}&i=${i}` : "");
  body.append(el("div", { class: "sheet-title" }, n ? t("chat.image_n", { n }) : t("chat.image")),
    ...imageView({ name: "image" }, body, src));
  rawSheet(body, el("div", { class: "a-buttons" },
    el("button", { class: "btn primary", onclick: closeSheet }, t("common.close"))));
}

function sendText(sid, text, fromKeyboard) {
  const input = $("#chat-input");
  const images = chatImages[sid] || [];
  if (wsSend({ type: "send", session_id: sid, text, images: imagePayload(images) })) {
    pendingSend[sid] = text;   // dropped as soon as the server accepts it
    if (images.length) { pendingImages[sid] = images; chatImages[sid] = []; renderChatImages(sid); }
    // the pastes are in the text now (composeText)
    if (chatPastes[sid]?.length) { chatPastes[sid] = []; renderChatImages(sid); }
    chatUI.sentAt = Date.now();
    setDraft(sid, "");
    if (input) {   // gone if the view changed while the sheet was open
      input.value = ""; input.style.height = "auto";
      // sent with ↑: a phone drops its on-screen keyboard; with a mouse or
      // trackpad (a keyboard at hand) the box keeps the caret for the reply
      if (!fromKeyboard) {
        if (hasKeyboard()) input.focus({ preventScroll: true }); else input.blur();
      }
    }
  }
}

// A message from the chat would close a running True View (the server does
// that: two processes must not resume one transcript) and cut off a turn
// in progress there, so the chat asks first. Pasting leaves the text in
// the TUI's input box, to be sent with ⏎ there.
function tvSendSheet(sid, text, fromKeyboard) {
  sheet(t("tv.running"), [
    // the default: the terminal stays as it is, nothing is restarted. Not
    // with images: the terminal takes text only
    !chatImages[sid]?.length && { icon: ">_", label: t("tv.paste"), sub: t("tv.paste_sub"), primary: true,
      action: () => { termUI.paste = { sid, text, at: Date.now() }; openTrueView(sid); } },
    { icon: "↑", label: t("tv.close_send"),
      sub: t("tv.close_send_sub"),
      action: () => sendText(sid, text, fromKeyboard) },
    { icon: "✕", label: t("common.cancel") },
  ]);
}

// the note leading /clear, /compact and stop while True View is running;
// key: the whole sentence for that action
function tvNote(sid, key) {
  return S.sessions.find((x) => x.sid === sid)?.terminal ? t(key) + " " : "";
}

// Text the server has not acknowledged yet, keyed by session. A refusal
// (runner limit, quiet hours, ...) arrives after the message left the box,
// so the app can put it back rather than lose what was typed.
const pendingSend = {};
// its images, by the same key: they go back into the box with the text
const pendingImages = {};

// The socket went down before the server acknowledged a message: it may
// never have arrived, so it goes back into its box, or into that chat's
// draft if another view is on screen.
function restoreUnacked() {
  for (const sid of Object.keys(pendingSend)) {
    const text = pendingSend[sid];
    if (chatUI.sid === sid && $("#chat-input")) { restorePending(sid); continue; }
    delete pendingSend[sid];
    setDraft(sid, joinText(text, getDraft(sid)));
    const imgs = pendingImages[sid];
    delete pendingImages[sid];
    if (imgs && !chatImages[sid]?.length) chatImages[sid] = imgs;
  }
}

// Text put back in front of what is already in a box or draft, so neither
// is lost
function joinText(back, current) {
  if (!back) return current;
  return current.trim() ? back + "\n\n" + current : back;
}

// A refused message goes back into the box if that session is on screen (in
// front of anything typed since). Returns what resendPending needs.
function restorePending(sid) {
  const text = pendingSend[sid];
  const images = pendingImages[sid] || [];
  delete pendingSend[sid];
  delete pendingImages[sid];
  const box = chatUI.sid === sid ? $("#chat-input") : null;
  const restored = !!(text && box);
  if (restored) {
    box.value = joinText(takePastes(sid, text), box.value);
    box.dispatchEvent(new Event("input"));
  }
  // the images too, unless others were added since
  const imgsBack = !!images.length && !chatImages[sid]?.length;
  if (imgsBack) { chatImages[sid] = images; renderChatImages(sid); updateSendBtn(); }
  return { text, restored, images, imgsBack };
}

// Sends it once the obstacle is gone: the box's text if it was put back
// there (it may have been edited since), else the original.
function resendPending(sid, { text, restored, images = [], imgsBack }) {
  const input = restored && chatUI.sid === sid ? $("#chat-input") : null;
  // the box's pastes went back in as chips (takePastes)
  const t = (input && composeText(sid, input.value.trim())) || text;
  // the box's images if they were put back there, else the original ones
  const imgs = imgsBack ? chatImages[sid] || [] : images;
  if ((t || imgs.length) && wsSend({ type: "send", session_id: sid, text: t || "", images: imagePayload(imgs) })) {
    pendingSend[sid] = t || "";
    if (imgs.length) pendingImages[sid] = imgs;
    if (imgsBack) { chatImages[sid] = []; renderChatImages(sid); }
    if (input) {
      input.value = ""; input.style.height = "auto"; setDraft(sid, "");
      chatPastes[sid] = []; renderChatImages(sid);
    }
  }
}

// Palette entries an incognito chat leaves out: its name stays "Incognito",
// and skills, agents and MCP do not exist in it. Its mode is default or auto
// only (modeSheet; plan would wait for ExitPlanMode, a tool it does not have).
const INCOGNITO_HIDDEN = new Set(["rename", "library", "skills", "files",
  "files-upload", "upload"]);
// CLI commands that still make sense there; the rest are skills or need files
// (not /fast: twice the price per token, for a chat that gains little from speed)
const INCOGNITO_CLI = new Set(["effort", "usage", "recap"]);

// slash commands the app itself owns (instant feedback, no guessing)
function handleLocalCommand(sid, text) {
  const m = text.match(/^\/([a-z-]+)\s*(.*)$/is);
  if (!m) return false;
  const [, cmd, rest] = m;
  if (INCOGNITO_HIDDEN.has(cmd.toLowerCase())
      && S.sessions.find((x) => x.sid === sid)?.incognito) {
    toast(t("incognito.no_cmd", { cmd: "/" + cmd }), true);
    return true;
  }
  switch (cmd.toLowerCase()) {
    case "clear": confirmClear(sid); return true;
    case "compact": confirmCompact(sid, rest); return true;
    case "btw":
      if (backendCaps(nodeOf(sid), S.sessions.find((x) => x.sid === sid)?.backend).btw) {
        btwSheet(sid, rest);
      } else toast(t("backend.no_cmd", {
        cmd: "/btw", backend: backendName(S.sessions.find((x) => x.sid === sid)?.backend) }), true);
      return true;
    case "model": modelSheet(sid); return true;
    case "mode": case "permissions": modeSheet(sid); return true;
    case "info": case "context": infoSheet(sid); return true;
    case "handoff": {
      const cur = S.sessions.find((x) => x.sid === sid);
      if (!cur || !handoffItem(cur)) {
        toast(t("backend.no_cmd", { cmd: "/handoff", backend: backendName(cur?.backend) }), true);
      } else handoffSheet(cur);
      return true;
    }
    case "find": chatUI.find?.open(); return true;
    case "collapse": toggleCollapse(); return true;
    case "term": case "terminal": case "trueview": openTrueView(sid); return true;
    case "login": loginSheet(sid); return true;
    case "library": case "skills": {
      // the Library screens describe Claude Code's files only
      const be = S.sessions.find((x) => x.sid === sid)?.backend;
      if (!backendCaps(nodeOf(sid), be).library) {
        toast(t("backend.no_cmd", { cmd: "/" + cmd, backend: backendName(be) }), true);
        return true;
      }
      nav({ name: "skills" });
      return true;
    }
    // without the grant a project's own /files command still goes through
    case "files":
      if (/^upload$/i.test(rest.trim())) {
        if (canUploadOn(nodeOf(sid))) { uploadSheet(sid); return true; }
        break;
      }
      if (canFilesOn(nodeOf(sid))) { openFiles(sid); return true; } break;
    case "files-upload": case "upload": if (canUploadOn(nodeOf(sid))) { uploadSheet(sid); return true; } break;
  }
  return false;
}

// >_ in the chat header, lit (with a dot) while the session's True View
// terminal runs — the chat alone would not show that it is driven there
function tvBtnContent(s) {
  const on = !!s?.terminal;
  const tv = $("#hdr-tv");
  if (tv) tv.classList.toggle("tv-on", on);
  return on ? [">_", el("span", { class: "attn-dot" })] : [">_"];
}

function updateChatHeader() {
  const s = currentSession();
  if (!s) return;
  const dot = $("#hdr-dot"); const title = $("#hdr-title"); const sub = $("#hdr-sub");
  const st = S.status[s.sid] || {};
  if (dot) dot.className = "dot " + (st.state || "detached");
  if (title) title.textContent = s.title || t("tabs.session");
  const tv = $("#hdr-tv");
  if (tv) tv.replaceChildren(...tvBtnContent(s));
  $("#tv-bar")?.classList.toggle("hidden", !s.terminal);
  const hb = $("#handoff-bar");
  if (hb) {
    const chars = s.handoff_chars || 0;
    hb.classList.toggle("hidden", !chars);
    if (chars) hb.textContent = t("handoff.bar", { k: Math.max(1, Math.round(chars / 1000)) });
  }
  if (sub) {
    const bits = [(S.nodes || []).length > 1 ? s.node_name : null, s.project, backendMark(s),
      shortModel((S.meta[s.sid] || {}).model || s.model)
        + (effortOf(s) ? ` (${EFFORT_SHORT[effortOf(s)] || effortOf(s)})` : ""),
      ctxLabel(ctxOf(s))];
    if (s.cost_usd) bits.push(fmtCost(s.cost_usd));
    sub.textContent = bits.filter(Boolean).join(" · ");
  }
}

function updateStatusLine() {
  const line = $("#status-line");
  if (!line || S.view?.name !== "chat") return;
  const sid = S.view.sid;
  const st = S.status[sid] || { state: "detached", detail: "" };
  const busy = ["working", "awaiting", "starting", "compacting"].includes(st.state);
  line.classList.toggle("quiet", !busy);
  const textEl = line.querySelector(".s-text");
  if (!S.wsUp) {
    textEl.replaceChildren(el("span", { class: "s-conn" }, t("conn.reconnecting")));
  } else {
    textEl.textContent = st.detail || (st.state === "detached" ? t("chat.stopped_resumes") : stateName(st.state));
  }
  const usageEl = line.querySelector(".s-usage");
  if (usageEl) usageEl.replaceChildren(...usageBits());
  updateSendBtn();
}

// ↑ turns into ■ while a turn runs and the box is empty; with text in the
// box ↑ stays and a separate ■ shows next to it.
function updateSendBtn() {
  const btn = $("#send-btn");
  if (!btn || S.view?.name !== "chat") return;
  const st = (S.status[S.view.sid] || {}).state;
  const busy = ["working", "awaiting", "starting", "compacting"].includes(st);
  const preparing = !!imgPrep[S.view.sid];
  const typed = !!$("#chat-input")?.value.trim() || !!chatImages[S.view.sid]?.length
    || !!chatPastes[S.view.sid]?.length || preparing;
  const showStop = busy && !typed;
  btn.textContent = showStop ? "■" : "↑";
  btn.className = "c-btn " + (showStop ? "stop" : "send");
  btn.disabled = preparing;
  $("#stop-btn")?.classList.toggle("hidden",
    !(typed && ["working", "compacting", "starting"].includes(st)));
}

// ---------------------------------------------------------------- true view (real claude TUI)

// The server runs `claude --resume <session>` in a PTY and streams raw bytes
// here; xterm.js renders the actual terminal UI, so this view mirrors Claude
// Code exactly. The PTY survives leaving the view — reattach replays scrollback.

const termUI = { sid: null, ws: null, term: null, cleanup: null, ending: false, gen: 0, slowAt: 0,
  paste: null };   // { sid, text }: typed in the chat, for the TUI's input

const _assets = {};
function loadAsset(url, kind) {
  if (!_assets[url]) {
    _assets[url] = new Promise((resolve, reject) => {
      const node = kind === "css"
        ? el("link", { rel: "stylesheet", href: url })
        : el("script", { src: url });
      node.onload = resolve;
      node.onerror = () => { delete _assets[url]; reject(new Error("failed to load " + url)); };
      document.head.append(node);
    });
  }
  return _assets[url];
}

function ensureXterm() {
  return Promise.all([
    loadAsset("/vendor/xterm/xterm.css", "css"),
    loadAsset("/vendor/xterm/xterm.js"),
    loadAsset("/vendor/xterm/addon-fit.js"),
  ]);
}

function disposeTerm() {
  if (termUI.cleanup) termUI.cleanup();
  if (termUI.ws) { termUI.ws.onclose = null; termUI.ws.onmessage = null; termUI.ws.close(); }
  if (termUI.term) termUI.term.dispose();
  termUI.sid = null; termUI.ws = null; termUI.term = null; termUI.cleanup = null;
  termUI.ending = false;
  // a /login there may have ended the warning on home (the node asks again)
  if (S.loginWarnings?.length) refreshState();
}

// True View is a real shell, so a passkey device confirms every time it
// starts a new terminal process; joining one that already runs (switching
// between open terminals) asks nothing. The server enforces the same.
function trueViewStepUp(s) {
  return s?.terminal ? true : ensureStepUp("True View", false, true);
}

async function openTrueView(sid) {
  const s = S.sessions.find((x) => x.sid === sid);
  if (s?.incognito) {
    toast(t("incognito.no_tv"), true);
    return;
  }
  if (!canTrueViewOn(nodeOf(sid), s)) {
    toast(t("tv.unavailable", { backend: backendName(s?.backend) }), true);
    return;
  }
  if (!await trueViewStepUp(s)) return;
  enterTab(sid);
  nav({ name: "term", sid });
}

const TERM_KEYS = [
  ["esc", "\u001b"], ["tab", "\t"], ["\u21e7\u21e5", "\u001b[Z"], ["^C", "\u0003"],
  // a phone keyboard sends none of these: ^O is the TUI's transcript view,
  // PgUp/PgDn scroll the conversation, ^Home/^End jump to its top and bottom,
  // Home/End move the cursor in the prompt (top and bottom in the transcript)
  ["^O", "\u000f"], ["PgUp", "\u001b[5~"], ["PgDn", "\u001b[6~"],
  ["^Home", "\u001b[1;5H"], ["^End", "\u001b[1;5F"],
  ["Home", "\u001b[H"], ["End", "\u001b[F"],
  ["\u2190", "\u001b[D"], ["\u2191", "\u001b[A"], ["\u2193", "\u001b[B"], ["\u2192", "\u001b[C"],
  ["\u23ce", "\r"],
];

function termKeyBar() {
  // Safari still moves focus to the button on click (an iPad with a physical
  // keyboard then types nowhere), so focus goes back to xterm if it had it;
  // without it (keyboard hidden) PgUp & co. must not bring the keyboard up
  let hadFocus = false;
  const refocus = () => {
    if (hadFocus) termUI.term?.focus();
  };
  return el("div", { id: "term-keys" },
    TERM_KEYS.map(([label, seq]) => el("button", {
      class: "term-key",
      // pointerdown + preventDefault: send the key without stealing focus
      // from xterm (which would close the mobile keyboard)
      onpointerdown: (e) => {
        e.preventDefault();
        hadFocus = !!termUI.term && document.activeElement === termUI.term.textarea;
        if (termUI.ws && termUI.ws.readyState === 1) {
          termUI.ws.send(JSON.stringify({ type: "input", data: seq }));
        }
        refocus();
      },
      onclick: refocus,
    }, label)));
}

// "True View · project · model · ctx 41% · 89k", the chat header's line without
// the cost (a terminal does not report it). The context comes from the
// transcript while the terminal drives the session (Runner.snapshot).
function termSub(s) {
  const bits = ["True View", s?.project, s?.model && shortModel(s.model), ctxLabel(ctxOf(s))];
  return bits.filter(Boolean).join(" · ");
}

function updateTermHeader() {
  const s = S.sessions.find((x) => x.sid === S.view.sid);
  const sub = $("#term-sub");
  if (sub) sub.textContent = termSub(s);
}

function renderTerm(sid) {
  disposeTerm();
  const s = S.sessions.find((x) => x.sid === sid);
  setTopbar(
    // one level up, as from the chat; the chat itself is where "end" leads
    menuBtn(), backBtn(),
    // as in the chat: the session's name, tap for its info sheet
    el("div", { class: "tb-title", onclick: () => infoSheet(sid), style: "cursor:pointer" },
      el("div", { style: "min-width:0" },
        el("div", { class: "crumb" }, s?.title || t("tabs.session")),
        el("div", { class: "tb-sub", id: "term-sub" }, termSub(s)))),
    el("div", { class: "tb-chips" },
      el("button", { class: "tb-btn tb-text", onclick: () => {
        confirmSheet(t("term.end_title"), t("term.end_body"), () => {
          // confirmed: straight to the chat, no "terminal ended" overlay
          termUI.ending = true;
          if (termUI.ws && termUI.ws.readyState === 1) termUI.ws.send('{"type":"kill"}');
          else openChat(sid);
        });
      } }, t("term.end")),
      // a look at the chat leaves the terminal running (>_ there comes back)
      el("button", { class: "tb-btn tb-text", "aria-label": t("term.chat_label"), onclick: () => openChat(sid) }, t("term.chat")),
      el("button", { class: "tb-btn", onclick: () => infoSheet(sid) }, "ⓘ"),
      tabsBtn()),
  );

  const mount = el("div", { id: "term" });
  const overlay = el("div", { id: "term-overlay", class: "hidden" });
  $("#view").replaceChildren(el("div", { id: "term-wrap" },
    el("div", { id: "term-host" }, mount, overlay), termKeyBar()));

  termUI.sid = sid;
  // two renders while xterm loads (a double tap on >_): only the last opens
  const gen = ++termUI.gen;
  overlay.classList.remove("hidden");
  overlay.replaceChildren(el("div", { class: "term-msg" }, t("term.connecting")));
  ensureXterm()
    .then(() => {
      if (gen !== termUI.gen || termUI.sid !== sid || S.view?.name !== "term") return;
      openTerm(sid, mount, overlay);
    })
    .catch(() => showTermOverlay(overlay, sid, t("term.assets_failed")));
}

function openTerm(sid, mount, overlay) {
  const term = new Terminal({
    fontFamily: 'ui-monospace, "SF Mono", SFMono-Regular, Menlo, monospace',
    fontSize: 13,
    cursorBlink: true,
    scrollback: 4000,
    theme: {
      background: "#141210", foreground: "#ede6de",
      cursor: "#e8825e", cursorAccent: "#141210",
      selectionBackground: "#3a2a22",
    },
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(mount);
  fit.fit();
  termUI.term = term;

  const ws = T.openTerm(sid);
  ws.binaryType = "arraybuffer";
  termUI.ws = ws;

  const sendResize = () => {
    if (ws.readyState === 1) ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
  };
  ws.onopen = () => {
    overlay.classList.add("hidden");
    fit.fit(); sendResize(); term.focus();
  };
  ws.onmessage = (e) => {
    // text sent from the chat goes in once the TUI shows (the first bytes)
    if (typeof e.data !== "string" && termUI.paste?.sid === sid) {
      const { text, at, keepDraft } = termUI.paste;
      termUI.paste = null;
      // a terminal that did not come up keeps it in the chat's draft instead
      if (Date.now() - at < 30000) {
        // bracketed paste written here, not term.paste(): the capped scrollback
        // may have lost the TUI's mode switch, and a bare newline would submit
        ws.send(JSON.stringify({ type: "input",
          data: "\u001b[200~" + text.replace(/\r?\n/g, "\r") + "\u001b[201~" }));
        // the pasted text was the draft; /login was not
        if (!keepDraft) setDraft(sid, "");
      }
    }
    if (typeof e.data === "string") {
      let msg; try { msg = JSON.parse(e.data); } catch { return; }
      if (msg.type === "exit") {
        if (termUI.ending) { openChat(sid); return; }
        if (/passkey/i.test(msg.reason || "")) S.elevatedUntil = 0;
        showTermOverlay(overlay, sid, msg.reason || t("term.ended"));
      }
      return;
    }
    term.write(new Uint8Array(e.data));
  };
  ws.onclose = (e) => {
    if (termUI.ws !== ws) return;
    if (termUI.ending) { openChat(sid); return; }
    if (e.code === 4423) { showLock(); return; }
    if (e.code === 4428) { showPasskeyGate(); return; }
    if (e.code === 4401) { S.authed = false; nav({ name: "login" }); return; }
    if (e.code === 4413) {   // the link fell behind: reopen from the scrollback,
      const again = Date.now() - termUI.slowAt < 30000;   // once per 30 s
      termUI.slowAt = Date.now();
      if (again) showTermOverlay(overlay, sid, t("term.too_slow"));
      else renderTerm(sid);
      return;
    }
    if (overlay.classList.contains("hidden")) showTermOverlay(overlay, sid, t("term.disconnected"));
  };
  term.onData((d) => {
    if (ws.readyState === 1) ws.send(JSON.stringify({ type: "input", data: d }));
  });

  let fitTimer = null;
  const refit = () => {
    clearTimeout(fitTimer);
    fitTimer = setTimeout(() => { fit.fit(); sendResize(); }, 120);
  };
  window.addEventListener("resize", refit);
  const vv = window.visualViewport;
  if (vv) vv.addEventListener("resize", refit);
  const ping = setInterval(() => { if (ws.readyState === 1) ws.send('{"type":"ping"}'); }, 25000);

  termUI.cleanup = () => {
    clearTimeout(fitTimer);
    clearInterval(ping);
    window.removeEventListener("resize", refit);
    if (vv) vv.removeEventListener("resize", refit);
  };
}

function showTermOverlay(overlay, sid, reason) {
  overlay.classList.remove("hidden");
  overlay.replaceChildren(
    el("div", { class: "term-msg" }, reason),
    el("div", { class: "term-actions" },
      el("button", { onclick: async () => {
        if (await trueViewStepUp(S.sessions.find((x) => x.sid === sid))) renderTerm(sid);
      } }, t("term.reopen")),
      el("button", { onclick: () => nav({ name: "chat", sid }) }, t("term.back_chat"))));
}

// ---------------------------------------------------------------- transcript rendering

// A long transcript (thousands of tool rows) used to be drawn in one go and
// the chat was dead until it finished. Rows go in per animation frame now:
// the newest are on screen and follow the bottom at once, older ones fill
// above while the UI stays tappable. A newer render (or another chat) cancels
// this one through the generation counter.
let renderGen = 0;
const RENDER_CHUNK = 120;
async function renderChatTranscript(sid) {
  const gen = ++renderGen;
  const msgs = chatUI.msgs;
  if (!msgs) return;
  chatUI.rendering = { sid, gen }; chatUI.pending = [];
  chatUI.byTool = {}; chatUI.byReq = {}; chatUI.provText = []; chatUI.provThink = [];
  msgs.replaceChildren();
  chatUI.turn = null;
  // a first attach dropped the oldest rows (config attach_tail): say so
  const hidden = hiddenBefore[sid];
  if (hidden) {
    msgs.append(el("div", { class: "notice", id: "chat-older" },
      t("chat.older_hidden", { n: hidden })));
  }
  const evs = S.events[sid] || [];
  // a short chat is cheaper drawn in one go: the frame waits below cost more
  // than they save until the transcript is long enough to be felt
  const chunk = evs.length > RENDER_CHUNK * 2;
  for (let i = 0; i < evs.length; i += RENDER_CHUNK) {
    if (gen !== renderGen || chatUI.sid !== sid || !msgs.isConnected) {
      if (gen === renderGen) chatUI.rendering = null;
      return;   // another render took over, or the chat left the screen
    }
    for (const ev of evs.slice(i, i + RENDER_CHUNK)) renderEvent(sid, ev, false);
    if (chunk) {
      // rows only ever grow below, so keeping the bottom pinned shows the
      // newest while the rest fills in
      scrollBottom(false);
      if (i + RENDER_CHUNK < evs.length) {
        await new Promise((r) => requestAnimationFrame(() => r()));
      }
    }
  }
  if (gen !== renderGen) return;
  chatUI.rendering = null;
  applyCollapse(false);
  scrollBottom(true);
  // events that arrived during the render go on top of the finished transcript
  const late = chatUI.pending; chatUI.pending = [];
  for (const ev of late) if (gen === renderGen) renderLiveEvent(sid, ev);
  kbdCards();
  // opened from a search result: find its text once the transcript is in
  const pf = S.pendingFind;
  if (pf && pf.sid === sid && evs.length) {
    S.pendingFind = null;
    chatUI.find?.show(pf.q);
  }
}

function renderLiveEvent(sid, ev) {
  // a chunked render is still filling in the older rows: drawing now would
  // put this event above them. Hold it, in order, for the render to flush.
  if (chatUI.rendering?.sid === sid) { chatUI.pending.push(ev); return; }
  const loading = $("#chat-loading");
  if (loading) loading.remove();
  renderEvent(sid, ev, true);
  kbdCards();
}

function nearBottom() {
  const m = chatUI.msgs;
  return m ? m.scrollHeight - m.scrollTop - m.clientHeight < 140 : false;
}

function scrollBottom(force) {
  const m = chatUI.msgs;
  if (!m) return;
  if (force) chatUI.follow = true;
  if (chatUI.follow) m.scrollTop = m.scrollHeight;
}

// ---------- turns: a prompt and everything up to the next one ----------
// Folded, a turn shows the prompt and the last paragraph of the answer (the
// conclusion and question sit at the end). "Collapse turns" is remembered
// per device and folds every turn but the last two; a turn opened or closed by
// hand stays so until the chat is rendered again or the mode is switched.
const COLLAPSE_KEY = "c4ai_collapse";
const collapseOn = () => localStorage.getItem(COLLAPSE_KEY) === "1";

function newTurn(userNode) {
  const turn = el("div", { class: userNode ? "turn" : "turn pre" });
  turn._sum = el("button", { class: "turn-sum", onclick: () => foldTurn(turn, false, true) });
  turn._body = el("div", { class: "turn-body" });
  // "▴ collapse" twice: at the top where the folded box was tapped, and at
  // the end for whoever read down to it
  const fold = (where) => el("button", { class: "turn-fold " + where, "aria-label": t("turn.collapse_label"),
    onclick: () => foldTurn(turn, true, true) }, t("turn.collapse"));
  if (userNode) turn.append(userNode, turn._sum, fold("top"));
  turn.append(turn._body);
  if (userNode) turn.append(fold("end"));
  chatUI.msgs.append(turn);
  chatUI.turn = turn;
  return turn;
}

function foldTurn(t, on, manual) {
  // a turn waiting for an answer on one of its cards stays open
  if (on && (t.classList.contains("pre") || t._body.querySelector(".action-card:not(.resolved)"))) return;
  if (manual) t.dataset.manual = "1";
  if (on) fillTurnSummary(t);
  t.classList.toggle("folded", on);
}

// The last paragraph; when it is short ("Agree to 1–3?", a lone question)
// the block before it too, so the list it asks about shows. A paragraph
// gets 3 lines, a list up to 6 items of 2 lines each.
const SUM_SHORT = 80, SUM_ITEMS = 6;
const isList = (n) => n.tagName === "UL" || n.tagName === "OL";

function fillTurnSummary(turn) {
  const texts = turn._body.querySelectorAll(":scope > .m-assist");
  const last = texts[texts.length - 1];
  const blocks = !last ? [] : last.children.length ? [...last.children] : [last];
  let tail = blocks.slice(-1);
  if (blocks.length > 1 && !isList(tail[0]) && tail[0].textContent.trim().length < SUM_SHORT) tail = blocks.slice(-2);
  const shown = tail.map((b) => {
    if (!isList(b)) return el("div", { class: "ts-text" }, b.textContent.trim());
    // numbers as text: the box is a <button>, which draws no list markers
    const items = [...b.children].filter((li) => li.tagName === "LI");
    const start = Number(b.getAttribute("start")) || 1;
    const list = el("div", { class: "ts-list" },
      ...items.slice(0, SUM_ITEMS).map((li, i) => el("div", { class: "ts-row" },
        el("span", { class: "ts-n" }, b.tagName === "OL" ? `${start + i}.` : "•"),
        el("div", { class: "ts-li" }, li.textContent.trim()))));
    return items.length > SUM_ITEMS ? [list, el("div", { class: "ts-more" }, "…")] : list;
  }).flat();
  const tools = turn._body.querySelectorAll(".tool-card").length;
  const meta = [tools ? t("turn.tools_n", { n: tools }) : "",
    turn._body.querySelector(".turn-result")?.textContent || ""].filter(Boolean).join(" · ");
  turn._sum.replaceChildren(
    ...(shown.length ? shown : [el("div", { class: "ts-text" }, t("turn.no_text"))]),
    el("div", { class: "ts-meta" }, "▸ " + (meta || t("turn.expand"))));
}

// fold (mode on) or open every turn by the mode; the last two stay open (a
// running turn and the one finished before it)
function applyCollapse(reset) {
  const m = chatUI.msgs;
  if (!m) return;
  const turns = [...m.querySelectorAll(":scope > .turn")];
  const on = collapseOn();
  turns.forEach((t, i) => {
    if (reset) delete t.dataset.manual;
    if (t.dataset.manual) return;
    foldTurn(t, on && i < turns.length - 2, false);
  });
  scrollBottom(false);
}

function toggleCollapse() {
  if (collapseOn()) localStorage.removeItem(COLLAPSE_KEY);
  else localStorage.setItem(COLLAPSE_KEY, "1");
  applyCollapse(true);
  toast(collapseOn() ? t("turn.collapsed_toast") : t("turn.expanded_toast"));
}

function appendMsg(node, parentToolId) {
  if (parentToolId && chatUI.byTool[parentToolId]) {
    let nest = chatUI.byTool[parentToolId].querySelector(".nested-tools");
    if (!nest) {
      nest = el("div", { class: "nested-tools" });
      chatUI.byTool[parentToolId].append(nest);
    }
    nest.append(node);
  } else {
    (chatUI.turn || newTurn(null))._body.append(node);
  }
  scrollBottom(false);
}

function renderEvent(sid, ev, live) {
  switch (ev.kind) {
    case "user_text":
      finalizeProvisionals();
      // "edit from here" sits on a ✎ in the corner, not on the bubble: a
      // tap on the text would take over the long press that selects it
      {
        const prev = chatUI.turn;
        newTurn(el("div", { class: ev.external ? "msg m-user external" : "msg m-user",
          "data-seq": ev.seq || "" },
          // rows imported by a handoff have no native history on this engine
          ev.seq && !ev.imported ? el("button", { class: "m-edit", "aria-label": t("chat.edit_here"),
            onclick: () => editFromHere(sid, ev.seq) }, "✎") : null,
          userBody(sid, ev), imageMarkers(sid, ev.images, ev.seq)));
        if (ev.imported) chatUI.turn?.classList.add("imported");
        // the turn before the previous one: the running and the last finished stay open
        const older = prev?.previousElementSibling;
        if (older?.classList.contains("turn") && !older.dataset.manual && collapseOn()) foldTurn(older, true, false);
        scrollBottom(false);
      }
      markEditable();
      if (live) scrollBottom(true);
      break;

    case "delta": {
      let blk = chatUI.provText[chatUI.provText.length - 1];
      if (!blk || blk.dataset.done) {
        blk = el("div", { class: "msg m-assist streaming" });
        blk._buf = "";
        chatUI.provText.push(blk);
        appendMsg(blk);
      }
      blk._buf += ev.text || "";
      blk.textContent = blk._buf;
      scrollBottom(false);
      break;
    }
    case "text_open": {
      const blk = el("div", { class: "msg m-assist streaming" });
      blk._buf = "";
      chatUI.provText.push(blk);
      appendMsg(blk);
      break;
    }
    case "text": {
      const prov = chatUI.provText.find((b) => !b.dataset.replaced);
      const html = md(ev.text);
      if (prov) {
        prov.dataset.replaced = "1";
        prov.className = "msg m-assist";
        prov.innerHTML = html;
      } else {
        appendMsg(el("div", { class: "msg m-assist", html }));
      }
      scrollBottom(false);
      break;
    }

    case "thinking_open": case "thinking_delta": {
      let blk = chatUI.provThink[chatUI.provThink.length - 1];
      if (!blk || blk.dataset.done) {
        blk = el("details", { class: "m-think" },
          el("summary", null, t("chat.thinking")),
          el("div", { class: "think-body" }, ""));
        chatUI.provThink.push(blk);
        appendMsg(blk);
      }
      if (ev.kind === "thinking_delta") {
        const body = blk.querySelector(".think-body");
        body.textContent += ev.text || "";
      }
      break;
    }
    case "thinking": {
      const prov = chatUI.provThink.find((b) => !b.dataset.replaced);
      if (prov) {
        prov.dataset.replaced = "1";
        prov.querySelector(".think-body").textContent = ev.text;
        prov.querySelector("summary").textContent = t("chat.thought");
      } else {
        appendMsg(el("details", { class: "m-think" },
          el("summary", null, t("chat.thought")),
          el("div", { class: "think-body" }, ev.text)));
      }
      break;
    }
    case "block_stop": {
      const t = chatUI.provText[chatUI.provText.length - 1];
      if (t && !t.dataset.replaced) t.dataset.done = "1";
      const th = chatUI.provThink[chatUI.provThink.length - 1];
      if (th && !th.dataset.replaced) th.dataset.done = "1";
      break;
    }

    case "tool_start": appendMsg(toolCard(ev), ev.parent_tool_use_id); break;
    case "tool_result": fillToolResult(ev); break;

    case "permission": appendMsg(expireIfStale(permissionCard(sid, ev), ev)); if (live) scrollBottom(true); break;
    case "question": appendMsg(expireIfStale(questionCard(sid, ev), ev)); if (live) scrollBottom(true); break;
    case "plan_approval": appendMsg(expireIfStale(planCard(sid, ev), ev)); if (live) scrollBottom(true); break;
    case "permission_resolved": resolveActionCard(ev); break;

    case "cleared":
      finalizeProvisionals();
      appendMsg(el("div", { class: "divider" }, t("chat.cleared")));
      break;
    case "rewound":
      finalizeProvisionals();
      appendMsg(el("div", { class: "divider" },
        t("chat.rewound", { n: ev.prompts })));
      break;
    case "resumed": {
      const skipped = (ev.total || 0) - (ev.shown || 0);
      appendMsg(el("div", { class: "divider" },
        t("chat.resumed")
        + (skipped > 0 ? " · " + t("chat.older_hidden", { n: skipped }) : "")));
      if (live) scrollBottom(true);
      break;
    }
    case "handoff": {
      // the end of the history imported from another engine; a tap goes back
      // to that session while it still exists
      finalizeProvisionals();
      const from = S.sessions.find((x) => x.sid === siblingSid(sid, ev.from_sid));
      appendMsg(el("div", { class: "divider handoff" + (from ? " link" : ""),
        onclick: from ? () => openChat(from.sid) : null },
      t("handoff.divider", { engine: backendName(ev.from_backend) })));
      if (live) scrollBottom(true);
      break;
    }
    case "compact":
      appendMsg(el("div", { class: "divider" },
        t("chat.compacted") + (ev.pre_tokens ? " · " + t("chat.was_tokens", { v: fmtTokens(ev.pre_tokens) }) : "")
        + (ev.trigger === "auto" ? " " + t("chat.compact_auto") : "")
        + (ev.trigger === "past" ? " " + t("chat.compact_earlier") : "")));
      break;

    case "result": {
      finalizeProvisionals();
      const bits = [];
      if (ev.duration_ms) bits.push((ev.duration_ms / 1000).toFixed(0) + "s");
      if (ev.cost_usd != null) bits.push(t("chat.cost_total", { cost: fmtCost(ev.cost_usd) }));
      if (ev.is_error) bits.push("⚠ " + (ev.subtype || t("common.error")));
      appendMsg(el("div", { class: "turn-result" }, bits.join(" · ")));
      break;
    }

    case "notice":
      if (ev.auth === "failed") { appendMsg(authNotice(sid)); break; }
      appendMsg(el("div", { class: "notice " + (ev.level || "") }, ev.text
        + (ev.rate_limit === "rejected" && ev.resets_at ? " — " + t("usage.resets", { time: fmtReset(ev.resets_at) }) : "")));
      break;

    case "meta": case "commands": case "context": case "status": case "system": case "debug":
      break; // state-only
  }
}

// The host's `claude` is logged out. /login works only in its interactive
// TUI, so True View is the way in; the login covers every session.
function canLoginHere(sid) {
  return canTerminalOn(nodeOf(sid)) && !S.sessions.find((x) => x.sid === sid)?.incognito;
}

function loginInTrueView(sid) {
  termUI.paste = { sid, text: "/login", at: Date.now(), keepDraft: true };
  openTrueView(sid);
}

function authNotice(sid) {
  const here = canLoginHere(sid);
  return el("div", { class: "notice error" },
    t("auth.logged_out") + " " + t(here ? "auth.how" : S.canTerminal ? "auth.how_other" : "auth.no_terminal"),
    here ? el("div", { style: "margin-top:8px" },
      el("button", { class: "btn small", onclick: () => loginInTrueView(sid) }, t("auth.open_tv"))) : null);
}

function loginSheet(sid) {
  const here = canLoginHere(sid);
  sheet(t("auth.title"), [
    here ? { icon: ">_", label: t("auth.open_tv"), sub: t("auth.open_tv_sub"), primary: true,
      action: () => loginInTrueView(sid) } : null,
    { icon: "✕", label: t("common.cancel") },
  ], [el("div", { class: "notice", style: "margin-top:0" },
    t("auth.chat_cannot") + " " + t(here ? "auth.how" : S.canTerminal ? "auth.how_other" : "auth.no_terminal"))]);
}

function finalizeProvisionals() {
  for (const b of chatUI.provText) if (!b.dataset.replaced) { b.dataset.replaced = "1"; b.className = "msg m-assist"; b.innerHTML = md(b._buf || b.textContent); }
  for (const b of chatUI.provThink) if (!b.dataset.replaced) b.dataset.replaced = "1";
  chatUI.provText = []; chatUI.provThink = [];
}

// ---------- tool cards ----------

const TOOL_ICONS = {
  Bash: "❯", Read: "▤", Edit: "✎", Write: "✎", Grep: "⌕", Glob: "⌕",
  Task: "⑃", WebFetch: "⇩", WebSearch: "⌕", TodoWrite: "☑", Skill: "◆",
  NotebookEdit: "✎", ExitPlanMode: "▤", KillShell: "■", BashOutput: "❯",
};

function toolIcon(name) {
  if (name.startsWith("mcp__")) return "⚡";
  return TOOL_ICONS[name] || "⚙";
}

const FILE_TOOLS = ["Read", "Edit", "MultiEdit", "Write", "NotebookEdit"];

function toolCard(ev) {
  const body = el("div", { class: "tool-body" });
  const inputPre = toolInputView(ev.tool, ev.input || {});
  if (inputPre) body.append(inputPre);
  const state = el("span", { class: "t-state spin" }, "●");
  // ↗ opens the file in the viewer (devices with --files)
  const fp = FILE_TOOLS.includes(ev.tool) && (ev.input?.file_path || ev.input?.notebook_path);
  const cwd = S.sessions.find((x) => x.sid === chatUI.sid)?.cwd;
  const open = fp && canFilesOn(nodeOf(chatUI.sid)) ? el("button", { class: "t-open", "aria-label": t("files.open"),
    onclick: () => openFileAt(String(fp), cwd) }, "↗") : null;
  const card = el("div", { class: "tool-card", "data-tool-id": ev.tool_use_id },
    el("div", { class: "tool-row" },
      el("button", { class: "tool-head", onclick: () => card.classList.toggle("open") },
        el("span", { class: "t-icon" }, toolIcon(ev.tool)),
        el("span", { class: "t-name" }, ev.tool.replace(/^mcp__/, "")),
        el("span", { class: "t-sum" }, ev.summary || ""),
        state),
      open),
    body);
  card._state = state;
  chatUI.byTool[ev.tool_use_id] = card;
  return card;
}

function toolInputView(tool, input) {
  if (tool === "Bash" && input.command) {
    return el("div", null, el("div", { class: "out-label" }, t("tool.command")),
      el("pre", null, input.command));
  }
  if (tool === "Edit" && (input.old_string || input.new_string)) {
    const wrap = el("div", null, el("div", { class: "out-label" }, input.file_path || ""));
    const pre = el("pre");
    if (input.old_string) pre.append(el("span", { class: "diff-old" },
      input.old_string.split("\n").map((l) => "- " + l).join("\n") + "\n"));
    if (input.new_string) pre.append(el("span", { class: "diff-new" },
      input.new_string.split("\n").map((l) => "+ " + l).join("\n")));
    wrap.append(pre);
    return wrap;
  }
  if (tool === "Write" && input.content) {
    return el("div", null, el("div", { class: "out-label" }, input.file_path || t("tool.content")),
      el("pre", null, input.content.length > 3000 ? input.content.slice(0, 3000) + "\n…" : input.content));
  }
  if (tool === "TodoWrite" && Array.isArray(input.todos)) {
    return el("ul", { class: "todo-list" }, input.todos.map((t) =>
      el("li", { class: t.status === "completed" ? "td-done" : t.status === "in_progress" ? "td-active" : "" },
        (t.status === "completed" ? "☑ " : t.status === "in_progress" ? "◐ " : "☐ ") + (t.content || ""))));
  }
  const keys = Object.keys(input || {});
  if (!keys.length) return null;
  const compact = keys.map((k) => {
    let v = input[k];
    if (typeof v === "object") v = JSON.stringify(v);
    v = String(v);
    return k + ": " + (v.length > 400 ? v.slice(0, 400) + "…" : v);
  }).join("\n");
  return el("pre", null, compact);
}

function fillToolResult(ev) {
  const card = chatUI.byTool[ev.tool_use_id];
  if (!card) return;
  card._state.className = "t-state " + (ev.is_error ? "err" : "ok");
  card._state.textContent = ev.is_error ? "✕" : "✓";
  const body = card.querySelector(".tool-body");
  // a failed tool stays folded like the rest: a red frame and the first line
  // of the error under the head tell what happened; a tap opens the details
  if (ev.is_error) card.classList.add("err");
  if (ev.text) {
    body.append(el("div", { class: "out-label" }, ev.is_error ? t("tool.error") : t("tool.output")),
      el("pre", null, ev.text));
    const first = ev.is_error && ev.text.split("\n").find((l) => l.trim());
    if (first) card.querySelector(".tool-row").after(el("div", { class: "t-err" }, first.trim()));
    scrollBottom(false);
  }
}

// ---------- permission / question / plan cards ----------

function permissionCard(sid, ev) {
  const btns = el("div", { class: "a-buttons" });
  const card = el("div", { class: "action-card", "data-req": ev.request_id },
    el("div", { class: "a-head" }, t("perm.head")),
    el("div", { class: "a-title" }, ev.title || `${ev.tool}${ev.summary ? " — " + ev.summary : ""}`),
    ev.description ? el("div", { class: "a-desc" }, ev.description) : null,
    ev.reason ? el("div", { class: "a-desc" }, ev.reason) : null,
    permInputPreview(ev),
    clippedNote(ev),
    ev.suggestions?.length
      ? el("div", { class: "a-desc" }, t("perm.always_what", { what: ev.suggestions.map(describeSuggestion).join("; ") }))
      : null,
    btns);
  chatUI.byReq[ev.request_id] = card;

  const respond = (payload, label) => {
    if (wsSend({ type: "permission", session_id: sid, request_id: ev.request_id, ...payload })) {
      markResolved(card, label);
    }
  };
  // DOM append, not el(): a null child would print as "null"
  btns.append(...[
    el("button", { class: "btn primary", "data-k": "1 y", onclick: (e) =>
      allowUnseen(ev, e.currentTarget, () => respond({ behavior: "allow" }, t("perm.allowed"))) }, t("perm.allow"), kHint("1")),
    ev.suggestions?.length
      ? el("button", { class: "btn", "data-k": "2", onclick: (e) => allowUnseen(ev, e.currentTarget, async () => {
          // "Always" widens what runs without asking again — confirm it
          if (!await ensureStepUp(t("perm.reason_always"))) return;
          // the server may still want a fresh passkey (stepup_required):
          // wait for permission_resolved instead of closing the card now
          if (wsSend({ type: "permission", session_id: sid, request_id: ev.request_id,
                       behavior: "allow", apply_suggestions: ev.suggestions.map((_, i) => i) })) {
            card._always = true;
            btns.querySelectorAll("button").forEach((b) => { b.disabled = true; });
          }
        }) }, t("perm.always"), kHint("2"))
      : null,
    el("button", { class: "btn danger", "data-k": "3 n", onclick: () => respond({ behavior: "deny", message: "User denied this action" }, t("perm.denied")) }, t("perm.deny"), kHint("3")),
    el("button", { class: "btn small a-fill", "data-k": "4", onclick: async () => {
      const note = await textSheet(t("perm.note_title"), { multiline: true, maxlength: 2000 });
      if (note !== null) respond({ behavior: "deny", message: note || "User denied" }, t("perm.denied"));
    } }, t("perm.deny_note"), kHint("4")),
  ].filter(Boolean));
  return card;
}

// "Edit from here" on one of the latest prompts: the conversation goes back
// to before it, and its text returns to the box for editing. Only the
// conversation — files stay as they are. How many: the server's REWIND_MAX
// (sessions.py), sent in hello; 5 until then.
let rewindMax = 5;

// the ✎ shows on the last rewindMax prompts only — older ones cannot be
// rewound from here
function markEditable() {
  const us = [...(chatUI.msgs?.querySelectorAll(".m-user") || [])];
  us.forEach((u, i) => u.classList.toggle("can-edit", i >= us.length - rewindMax));
}

async function editFromHere(sid, seq) {
  const evs = S.events[sid] || [];
  const later = evs.filter((e) => e.kind === "user_text" && e.seq >= seq).length;
  if (!seq || later > rewindMax) return;   // older prompts: True View (Esc Esc)
  let info;
  try {
    info = await T.rpc("sessions.rewind", { sid, seq, dry: true });
  } catch (e) { toast(e.message, true); return; }
  const n = info.prompts;
  const files = info.files || [];
  confirmSheet(t("rewind.title"),
    (n === 1 ? t("rewind.drops_one") : t("rewind.drops_more", { n: n - 1 }))
    + (files.length ? " " + t("rewind.files_stay", { files: files.map(shortPath).join(", ") }) : ""),
    async () => {
      const r = await T.rpc("sessions.rewind", { sid, seq });
      if (r.images?.length || r.images_lost) putBackImages(sid, r.images || [], r.images_lost);
      const input = $("#chat-input");
      if (input && chatUI.sid === sid) {
        input.value = takePastes(sid, r.text);
        input.dispatchEvent(new Event("input"));
        input.focus();
      }
    });
}

// What "Always" grants, the way the terminal words it ("always allow
// access to X for this session") — the card's button alone does not say.
function describeSuggestion(s) {
  const where = t({ localSettings: "perm.where_local", projectSettings: "perm.where_project",
    userSettings: "perm.where_user" }[s.destination] || "perm.where_session");
  if (s.type === "setMode") return t("perm.switch_to", { mode: modeName(s.mode) });
  if (s.type === "addDirectories") return t("perm.access_to", { dirs: (s.directories || []).join(", "), where });
  if (s.type === "addRules" || s.type === "replaceRules") {
    const rules = (s.rules || []).map((r) => r.ruleContent ? `${r.toolName}(${r.ruleContent})` : r.toolName);
    const b = s.behavior || "allow";
    const verb = { allow: "perm.verb_allow", deny: "perm.verb_deny", ask: "perm.verb_ask" }[b];
    return `${verb ? t(verb) : b} ${rules.join(", ")} ${where}`;
  }
  return s.type;
}

// Approval cards show everything the server sent (it no longer clips them):
// a long field gets its size under it; a field cut by the server's safety
// cap (ev.clipped) gets a warning, and approving needs a second tap.
// key: value lines for an input's fields, all of them or those not in skip
function inputLines(input, skip = []) {
  return Object.keys(input).filter((k) => !skip.includes(k)).map((k) => {
    let v = input[k];
    if (typeof v === "object") v = JSON.stringify(v, null, 1);
    return `${k}: ${String(v)}`;
  }).join("\n");
}

// what the card shows is what gets approved: the fields Bash, Write and Edit
// draw their own way are followed by every other one (a sandbox switch,
// replace_all)
function otherFields(input, shown) {
  const txt = inputLines(input, shown);
  return txt ? el("pre", null, txt) : null;
}

function permInputPreview(ev) {
  const input = ev.input || {};
  if (ev.tool === "Bash" && input.command) {
    return el("div", null, el("pre", null, input.command), sizeNote(input.command),
      otherFields(input, ["command", "description"]));
  }
  if (ev.tool === "Write" && input.content) {
    // not toolInputView: that one shows the first 3000 characters only
    return el("div", null, el("div", { class: "out-label" }, input.file_path || t("tool.content")),
      el("pre", null, input.content), sizeNote(input.content),
      otherFields(input, ["file_path", "content"]));
  }
  if (ev.tool === "Edit") {
    const view = toolInputView(ev.tool, input);
    return view ? el("div", null, view, sizeNote((input.old_string || "") + "\n" + (input.new_string || "")),
      otherFields(input, ["file_path", "old_string", "new_string"])) : null;
  }
  const txt = inputLines(input);
  if (!txt) return null;
  return el("div", null, el("pre", null, txt), sizeNote(txt));
}

// only where the box (220 px) has to scroll
function sizeNote(s) {
  const lines = s.split("\n").length;
  return s.length >= 1000 || lines > 12
    ? el("div", { class: "a-desc" }, t("perm.size", { chars: s.length, lines })) : null;
}

function clippedNote(ev) {
  const cut = Object.entries(ev.clipped || {});
  return cut.length
    ? el("div", { class: "notice warn" }, cut.map(([field, n]) => t("perm.clipped", { field, n })).join("\n"))
    : null;
}

// approving a card the server had to cut: the first tap only says so
function allowUnseen(ev, btn, go) {
  if (!Object.keys(ev.clipped || {}).length || btn._armed) return go();
  btn._armed = true;
  btn.firstChild.textContent = t("perm.allow_unseen");
}

function questionCard(sid, ev) {
  const questions = ev.questions || [];
  const answers = {};
  const card = el("div", { class: "action-card", "data-req": ev.request_id },
    el("div", { class: "a-head" }, t("question.head")));
  chatUI.byReq[ev.request_id] = card;

  const done = () => {
    if (wsSend({ type: "permission", session_id: sid, request_id: ev.request_id, behavior: "allow", answers })) {
      markResolved(card, Object.values(answers).join(" · ").slice(0, 80) || t("question.answered"));
    }
  };

  const single = questions.length === 1 && !questions[0].multiSelect;
  let n = 0;   // option keys 1–9 run across all questions of the card
  questions.forEach((q) => {
    card.append(el("div", { class: "a-title" }, q.question));
    const sel = new Set();
    const optWrap = el("div");
    (q.options || []).forEach((o) => {
      const label = typeof o === "string" ? o : o.label;
      const k = ++n <= 9 ? String(n) : null;
      const btn = el("button", { class: "q-option", "data-k": k, onclick: () => {
        if (q.multiSelect) {
          sel.has(label) ? sel.delete(label) : sel.add(label);
          answers[q.question] = [...sel].join(", ");
          btn.classList.toggle("sel");
        } else {
          answers[q.question] = label;
          if (single) done();
          else {
            optWrap.querySelectorAll(".q-option").forEach((b) => b.classList.remove("sel"));
            btn.classList.add("sel");
          }
        }
      } },
        el("div", { class: "q-label" }, k ? kHint(k) : null, label),
        (typeof o === "object" && o.description) ? el("div", { class: "q-desc" }, o.description) : null);
      optWrap.append(btn);
    });
    const other = el("input", { class: "q-other-input", placeholder: t("question.other") });
    other.addEventListener("input", () => { answers[q.question] = other.value; });
    // ⏎ alone never sends an answer; ⌘⏎ / Ctrl⏎ does, as in the chat box
    other.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.isComposing
          && single && other.value.trim()) { e.preventDefault(); done(); }
    });
    optWrap.append(other);
    card.append(optWrap);
  });

  if (!single) {
    card.append(el("div", { class: "a-buttons" },
      el("button", { class: "btn primary", "data-k": "enter", onclick: done }, t("question.send"), kHint("⏎"))));
  }
  return card;
}

function planCard(sid, ev) {
  const card = el("div", { class: "action-card", "data-req": ev.request_id },
    el("div", { class: "a-head" }, t("plan.head")),
    el("div", { class: "msg m-assist", html: md(ev.plan || "") }),
    clippedNote(ev));
  chatUI.byReq[ev.request_id] = card;
  const respond = (payload, label, mode) => {
    if (wsSend({ type: "permission", session_id: sid, request_id: ev.request_id, ...payload })) {
      if (mode) wsSend({ type: "set_mode", session_id: sid, mode });
      markResolved(card, label);
    }
  };
  card.append(el("div", { class: "a-buttons" },
    el("button", { class: "btn primary", "data-k": "1", onclick: (e) =>
      allowUnseen(ev, e.currentTarget, () => respond({ behavior: "allow" }, t("plan.approved_edits"), "acceptEdits")) }, t("plan.approve_edits"), kHint("1")),
    el("button", { class: "btn", "data-k": "2", onclick: (e) =>
      allowUnseen(ev, e.currentTarget, () => respond({ behavior: "allow" }, t("plan.approved"), "default")) }, t("plan.approve_ask"), kHint("2")),
    el("button", { class: "btn danger", "data-k": "3", onclick: async () => {
      const note = await textSheet(t("plan.note_title"), { multiline: true, maxlength: 2000 });
      if (note !== null) respond({ behavior: "deny", message: note || "Keep planning" }, t("plan.sent_back"));
    } }, t("plan.keep"), kHint("3"))));
  return card;
}

function markResolved(card, label) {
  card.classList.add("resolved");
  card.querySelectorAll(".a-buttons, .q-option, .q-other-input").forEach((n) => n.remove());
  card.append(el("div", { class: "a-outcome" }, "→ " + label));
  kbdCards();
}

// A card the server marked stale: its request is no longer waiting (the turn
// was interrupted or the process ended before an answer), so it must not ask
// again — draw it as expired. Marking it resolved also keeps kbdCards() from
// moving the keyboard focus into a button that can no longer act.
function expireIfStale(card, ev) {
  if (ev.stale) markResolved(card, t("perm.expired"));
  return card;
}

function resolveActionCard(ev) {
  const card = chatUI.byReq[ev.request_id];
  if (card && !card.classList.contains("resolved")) {
    markResolved(card, ev.behavior === "allow" ? (card._always ? t("perm.always_allowed") : t("perm.allowed"))
      : t("perm.denied") + (ev.note ? ": " + ev.note.slice(0, 60) : ""));
  }
}

// ---------------------------------------------------------------- palette & sheets

const PALETTE_GRACE = 400;   // ms after the "/" list opens

function palette(sid) {
  const meta = S.meta[sid] || {};
  const sess = S.sessions.find((x) => x.sid === sid) || {};
  const incognito = !!sess.incognito;
  const caps = backendCaps(nodeOf(sid), sess.backend);
  // your own commands (~/.claude/commands) stay; the CLI list does not say
  // which of its entries are skills, so everything else is filtered by name
  const own = new Set((S.library?.commands || []).filter((c) => c.scope === "user").map((c) => c.name));
  // the user's order: most used first; /clear last, so a stray tap at the
  // top cannot wipe the context
  const appCmds = [
    { name: "btw", desc: t("cmd.btw"), act: () => btwSheet(sid) },
    { name: "compact", desc: t("cmd.compact"), act: () => confirmCompact(sid) },
    canFilesOn(nodeOf(sid)) && { name: "files", desc: t("cmd.files"), act: () => openFiles(sid) },
    canUploadOn(nodeOf(sid)) && { name: "files-upload", desc: t("cmd.files_upload"), act: () => uploadSheet(sid) },
    { name: "find", desc: t("cmd.find"), act: () => chatUI.find?.open() },
    { name: "model", desc: t("cmd.model"), act: () => modelSheet(sid) },
    { name: "mode", desc: t("cmd.mode"), act: () => modeSheet(sid) },
    { name: "info", desc: t("cmd.info"), act: () => infoSheet(sid) },
    handoffItem(sess) && { name: "handoff", desc: t("cmd.handoff"), act: () => handoffSheet(sess) },
    { name: "rename", desc: t("cmd.rename"),
      act: () => renameSession(S.sessions.find((x) => x.sid === sid) || { sid }) },
    { name: "collapse", desc: collapseOn() ? t("cmd.expand_all") : t("cmd.collapse_all"), act: toggleCollapse },
    { name: "library", desc: t("cmd.library"), act: () => nav({ name: "skills" }) },
    { name: "clear", desc: t("cmd.clear"), act: () => confirmClear(sid) },
  ].filter((c) => c && (!incognito || !INCOGNITO_HIDDEN.has(c.name))
           && (caps.btw || c.name !== "btw")
           && (caps.library || c.name !== "library"));
  const skip = new Set(["clear", "compact", "btw", "model", "info", "context", "library",
    "login", "logout", "quit", "exit", "resume", "help", "doctor", "ide", "vim",
    "terminal-setup", "install-github-app", "rc", "remote-control"]);
  // an engine's own entries; a `kind: "skill"` one (Codex) is used as $name
  const cliCmds = (meta.commands || [])
    .filter((c) => c.kind !== "skill")
    .filter((c) => !skip.has(c.name.replace(/^\//, "")))
    .filter((c) => !incognito || INCOGNITO_CLI.has(c.name.replace(/^\//, ""))
      || own.has(c.name.replace(/^\//, "")))
    .map((c) => ({
      name: c.name.replace(/^\//, ""),
      desc: c.description || "",
      hint: c.argument_hint || "",
      insert: true,
      prefix: "/",
    }));
  const skillCmds = incognito ? [] : (meta.commands || [])
    .filter((c) => c.kind === "skill")
    .map((c) => ({ name: c.name, desc: c.description || "", hint: "", insert: true, prefix: "$" }));
  const engine = S.sessions.find((x) => x.sid === sid)?.backend || "claude";

  const body = el("div", { class: "sheet-col" });
  const search = el("input", { type: "search", placeholder: t("cmd.filter") });
  // the list slides up as it opens, so a click meant for above it could land
  // on a row moving under the pointer; such early clicks are dropped
  const opened = Date.now();
  const list = el("div", { class: "sheet-body" });

  const draw = (filter) => {
    const f = (filter || "").toLowerCase();
    list.replaceChildren();
    const add = (title, items) => {
      const vis = items.filter((c) => !f || c.name.toLowerCase().includes(f) || c.desc.toLowerCase().includes(f));
      if (!vis.length) return;
      list.append(el("div", { class: "eyebrow" }, title));
      for (const c of vis) {
        list.append(el("button", { class: "sheet-item", onclick: () => {
          if (Date.now() - opened < PALETTE_GRACE) return;
          closeSheet();
          if (c.act) c.act();
          else {
            // goes in front of what is typed, never in its place: a stray
            // pick once wiped half a prompt. A command picked before is
            // swapped for this one.
            const input = $("#chat-input");
            const heads = [...cliCmds, ...skillCmds].map((x) =>
              (x.prefix + x.name).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
            const rest = input.value.replace(new RegExp(`^(${heads.join("|")}) `), "");
            const head = (c.prefix || "/") + c.name + " ";
            input.value = head + rest;
            input.focus();
            input.setSelectionRange(head.length, head.length);
            input.dispatchEvent(new Event("input"));
          }
        } },
          el("div", { class: "si-main" },
            el("div", { style: "font-family:var(--mono); font-size:14px" }, (c.prefix || "/") + c.name + (c.hint ? " " + c.hint : "")),
            c.desc ? el("div", { class: "si-sub" }, c.desc.slice(0, 90)) : null)));
      }
    };
    add(t("cmd.group_app"), appCmds);
    // Claude keeps its plain "commands"; the others say whose they are
    add(engine === "claude" ? t("cmd.group_cli")
      : t("cmd.group_engine", { backend: backendName(engine) }), cliCmds);
    add(t("cmd.group_skills", { backend: backendName(engine) }), skillCmds);
  };
  search.addEventListener("input", () => draw(search.value));
  body.append(search, list);
  draw("");
  rawSheet(body);
}

function confirmClear(sid) {
  confirmSheet(t("clear.title"), tvNote(sid, "tv.note_clearing") + t("clear.body"), () => {
    wsSend({ type: "clear", session_id: sid });
  });
}

// compacting replaces the conversation with a summary for good, so a
// stray tap in the palette must not do it on its own
function confirmCompact(sid, instructions = "") {
  confirmSheet(t("compact.title"), tvNote(sid, "tv.note_compacting") + t("compact.body"), () => {
    wsSend({ type: "compact", session_id: sid, instructions });
  });
}

// /btw: a side question answered from the conversation so far and kept out
// of it (the server forks the transcript into a one-off process with no
// tools). The sheet shows one answer at a time, the earlier ones dimmed
// below; tapping one brings it up. The server keeps the list in memory.
const btwUI = { draw: null };

function btwSheet(sid, question = "") {
  if (question) wsSend({ type: "btw", session_id: sid, question });
  let shown = null;   // id of the exchange shown in full; null = the newest
  const main = el("div");
  const input = el("textarea", { class: "btw-input", rows: 1, placeholder: t("btw.placeholder") });
  const ask = el("button", { class: "btn primary", onclick: () => send() }, t("btw.ask"));
  const clear = el("button", { class: "btn", onclick: () => {
    wsSend({ type: "btw_clear", session_id: sid });
  } }, t("common.clear"));
  const send = () => {
    const q = input.value.trim();
    if (!q) return;
    if (wsSend({ type: "btw", session_id: sid, question: q })) {
      input.value = ""; shown = null;
      if (!hasKeyboard()) input.blur();
    }
  };
  input.addEventListener("keydown", (e) => {
    if (homeEnd(input, e)) return;
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });

  btwUI.draw = (changed) => {
    if (changed !== sid) return;
    if (!main.isConnected) { btwUI.draw = null; return; }
    const items = S.btw[sid] || [];
    const cur = items.find((x) => x.id === shown) || items[items.length - 1];
    const busy = items.some((x) => x.state === "asking");
    ask.disabled = busy;
    clear.disabled = !items.length;
    main.replaceChildren(el("div", { class: "sheet-title" }, t("btw.title")));
    if (!cur) {
      main.append(el("div", { class: "a-desc" }, t("btw.intro")));
      return;
    }
    // oldest first, as in the chat: the newest sits by the box
    const full = (x) => el("div", { class: "btw-cur" },
      el("div", { class: "btw-q" }, x.q),
      x.state === "asking" ? el("div", { class: "btw-a dim" }, t("btw.thinking")) : [
        el("div", { class: "msg m-assist btw-a" + (x.state === "error" ? " err" : ""), html: md(x.a) }),
        el("div", { class: "btw-meta" },
          // a side question costs fractions of a cent; fmtCost would say $0.00
          x.cost != null ? "$" + x.cost.toFixed(x.cost < 0.1 ? 3 : 2) : "",
          x.state === "done" ? el("button", { class: "btn small", onclick: () => copyText(x.a) }, t("copy.label")) : null)]);
    const folded = (x) => el("button", { class: "btw-old", onclick: () => { shown = x.id; btwUI.draw(sid); } },
      el("div", { class: "btw-q" }, x.q),
      el("div", { class: "btw-snip" }, (x.a || "…").slice(0, 140)));
    const open = full(cur);
    main.append(el("div", { class: "btw-list" }, items.map((x) => x === cur ? open : folded(x))));
    // the newest: scroll to the bottom; an earlier one: bring it into view
    if (cur === items[items.length - 1]) body.scrollTop = body.scrollHeight;
    else open.scrollIntoView({ block: "nearest" });
  };
  const body = el("div", { class: "sheet-body" }, main);
  rawSheet(body,
    el("div", { class: "btw-foot" }, input, el("div", { class: "a-buttons" }, ask, clear)));
  btwUI.draw(sid);
  if (hasKeyboard()) input.focus();
}

async function modelSheet(sid) {
  const s = S.sessions.find((x) => x.sid === sid) || {};
  const cur = s.model || "default";
  const node = nodeOf(sid);
  const backend = s.backend || nodeDefaults(node).backend || "claude";
  const caps = backendCaps(node, backend);
  if (backend !== "claude") await hydrateBackendModels(node, backend);
  const items = modelsFor(node, backend).map((m) => ({
    icon: shortModel(cur) === m || cur === m ? "✓" : " ",
    label: m === "default" ? t("model.default") : m,
    sub: modelInfoFor(node, m, backend)?.name || "",
    action: () => wsSend({ type: "set_model", session_id: sid, model: m }),
  }));
  items.push({ icon: "✎", label: t("model.custom"), action: async () => {
    const m = await textSheet(t("model.id"), {
      placeholder: backend === "opencode" ? "provider/model" : t("model.id_example"),
      plain: true, maxlength: 160 });
    if (m) wsSend({ type: "set_model", session_id: sid, model: m });
  } });
  // an engine without effort levels hides the row, keeping it out of reach
  if (caps.effort) items.push({ icon: "◐", label: t("effort.item", { level: s.effort || t("model.default") }),
    sub: s.effort_live ? t("effort.last", { level: s.effort_live }) : "",
    action: () => effortSheet(sid) });
  sheet(t("model.title"), items);
}

// sessions.EFFORT_LEVELS; "" = none chosen in the app
const EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"];
const EFFORT_SHORT = { low: "lo", medium: "med", high: "hi", xhigh: "xhi", max: "max" };

// the level the last turn ran at, else the one chosen in the app ("" = neither)
function effortOf(s) {
  return s?.effort_live || s?.effort || "";
}

function effortSheet(sid) {
  const s = S.sessions.find((x) => x.sid === sid) || {};
  const cur = s.effort || "";
  sheet(t("effort.title"), ["", ...EFFORT_LEVELS].map((lv) => ({
    icon: cur === lv ? "✓" : " ",
    label: lv || t("model.default"),
    sub: !lv ? t("effort.default_sub")
      : lv === s.effort_live ? t("effort.last", { level: lv }) : "",
    action: () => wsSend({ type: "set_effort", session_id: sid, effort: lv }),
  })));
}

// string keys (see i18n.js)
const MODE_INFO = {
  default: "modeinfo.default",
  acceptEdits: "modeinfo.acceptEdits",
  plan: "modeinfo.plan",
  auto: "modeinfo.auto",
  dontAsk: "modeinfo.dontAsk",
  bypassPermissions: "modeinfo.bypassPermissions",
};

function modeSheet(sid) {
  const s = S.sessions.find((x) => x.sid === sid) || {};
  const cur = s.mode;
  const modes = s.incognito ? S.defaults.incognito_modes : S.defaults.modes;
  sheet(t("mode.title"), modes.map((m) => ({
    icon: cur === m ? "✓" : " ",
    label: modeName(m),
    sub: MODE_INFO[m] ? t(MODE_INFO[m]) : "",
    danger: m === "bypassPermissions",
    action: () => wsSend({ type: "set_mode", session_id: sid, mode: m }),
  })));
}

// Plan usage for the chat's status line: "21% (5h) · 82% (7d)". The account's
// numbers, not the session's, so any snapshot carries them; empty until some
// session has made a request since the server started.
const STATUS_WINDOWS = [["five_hour", "usage.short_5h"], ["seven_day", "usage.short_7d"]];

function planUsage() {
  return S.sessions.find((x) => x.usage)?.usage || {};
}

function usageLevel(pct) {
  return pct >= 80 ? "high" : pct >= 55 ? "mid" : "";
}

function usageBits() {
  const usage = planUsage();
  const out = [];
  for (const [key, short] of STATUS_WINDOWS) {
    const u = usage[key];
    if (!u) continue;
    const pct = Math.round((u.utilization || 0) * 100);
    if (out.length) out.push(" · ");
    out.push(el("span", { class: usageLevel(pct), title: u.resets_at ? t("usage.resets", { time: fmtReset(u.resets_at) }) : "" },
      `${pct}% (${t(short)})`));
  }
  return out;
}

function infoSheet(sid) {
  const s = S.sessions.find((x) => x.sid === sid) || {};
  const meta = S.meta[sid] || {};
  // with True View open the terminal drives the session: the chat's cost
  // and plan usage fall behind, so those come from /usage (the context from
  // ctxOf, as in the header)
  const tv = !!s.terminal;
  const caps = backendCaps(nodeOf(sid), s.backend);
  const ctx = ctxOf(s.sid ? s : { sid });
  const body = el("div", { class: "sheet-body" });

  body.append(el("div", { class: "sheet-title" }, s.title || t("tabs.session")));

  body.append(
    kvRow(t("info.project"), s.incognito ? s.cwd_short : shortPath(s.cwd)),
    kvRow(t("info.model"), meta.model || s.model),
    ...(caps.effort ? [kvRow(t("info.effort"),
      !s.effort ? (s.effort_live ? `${s.effort_live} (${t("model.default")})`
        : t("model.default")) : s.effort_live || s.effort)] : []),
    kvRow(t("info.mode"), s.mode ? modeName(s.mode) : ""),
    ...(tv || !caps.cost ? [] : [kvRow(t("info.cost"), s.cost_usd != null ? "$" + s.cost_usd.toFixed(3) : "—")]),
    kvRow(s.backend === "codex" ? t("info.codex_session")
      : s.backend === "opencode" ? t("info.opencode_session") : t("info.claude_session"),
      (s.claude_session_id || "").slice(0, 13)),
    kvRow(t("info.process"), s.terminal ? "true view" : s.live ? t("proc.running") : t("proc.stopped")),
  );

  if (ctx.tokens) {
    const pct = Math.round(ctx.pct || 0);
    // a stopped session has a percentage but no window size (no SDK event)
    const figure = [ctx.max ? `${fmtTokens(ctx.tokens)} / ${fmtTokens(ctx.max)}` : fmtTokens(ctx.tokens),
      ctx.pct != null ? `${pct}%` : ""].filter(Boolean).join(" · ");
    body.append(el("div", { style: "padding:10px 0 4px" },
      el("div", { style: "display:flex; justify-content:space-between; font-size:12px; font-family:var(--mono); color:var(--dim)" },
        el("span", null, t("info.context")),
        el("span", null, figure)),
      el("div", { class: "ctx-bar" },
        el("div", { class: "fill" + (pct > 80 ? " high" : pct > 55 ? " mid" : ""), style: `width:${pct}%` }))));
  }

  const windows = tv ? [] : Object.entries(planUsage());
  if (tv) body.append(kvRow(t("info.cost_usage"), t("info.usage_in_terminal")));
  if (windows.length) {
    body.append(el("div", { class: "eyebrow" }, t("info.plan_usage")));
    for (const [type, u] of windows) {
      const pct = Math.round((u.utilization || 0) * 100);
      body.append(el("div", { class: "usage-row" },
        kvRow(USAGE_WINDOWS[type] ? t(USAGE_WINDOWS[type]) : type,
          `${pct}%` + (u.resets_at ? " · " + t("usage.resets", { time: fmtReset(u.resets_at) }) : "")
          + (u.status === "rejected" ? " · " + t("usage.rejected") : "")),
        el("div", { class: "ctx-bar" },
          el("div", { class: "fill " + usageLevel(pct), style: `width:${Math.min(pct, 100)}%` }))));
    }
  }

  if (meta.mcp_servers?.length) {
    body.append(el("div", { class: "eyebrow" }, t("info.mcp_servers")));
    for (const m of meta.mcp_servers) {
      body.append(kvRow(m.name, m.status || "?"));
    }
  }

  // the buttons stay in view below the scrolling part: the sheet grows
  // past its height with plan usage and MCP servers, and a cut at the
  // bottom looked like the sheet's end, hiding the second row
  const foot = el("div", { class: "a-buttons" },
    s.incognito ? null : el("button", { class: "btn", onclick: () => { closeSheet(); renameSession(s); } }, t("common.rename")),
    forkItem(s) ? el("button", { class: "btn", onclick: () => { closeSheet(); forkItem(s).action(); } }, t("session.fork")) : null,
    handoffItem(s) ? el("button", { class: "btn", onclick: () => { closeSheet(); handoffSheet(s); } }, t("handoff.item")) : null,
    s.origin ? el("button", { class: "btn", onclick: () => { closeSheet(); openChat(originSid(s)); } },
      t("handoff.from") + " " + backendName(s.origin.backend)) : null,
    el("button", { class: "btn", onclick: () => { closeSheet(); toggleCollapse(); } },
      collapseOn() ? t("info.expand_turns") : t("info.collapse_turns")),
    el("button", { class: "btn", onclick: () => { closeSheet(); confirmCompact(sid); } }, t("info.compact")),
    el("button", { class: "btn", onclick: () => { closeSheet(); confirmClear(sid); } }, t("common.clear")),
    el("button", { class: "btn", onclick: () => { closeSheet(); wsSend({ type: "refresh_context", session_id: sid }); } }, t("info.refresh")),
    el("button", { class: "btn danger", onclick: async () => {
      closeSheet();
      try { await stopSession(sid); } catch (e) { toast(t("info.stop_failed", { error: e.message }), true); }
    } }, t("session.stop_process")),
    s.incognito ? el("button", { class: "btn danger", onclick: () => deleteItem(s).action() }, t("delete.erase")) : null);
  rawSheet(body, foot);
}

// generic sheets

// footNode, if given, sits below bodyNode and does not scroll with it
function rawSheet(bodyNode, footNode) {
  closeSheet();
  const panel = el("div", { class: "sheet" }, el("div", { class: "grab" }), bodyNode,
    footNode ? el("div", { class: "sheet-foot" }, footNode) : null);
  const backdrop = el("div", { class: "sheet-backdrop", onclick: (e) => { if (e.target === backdrop) closeSheet(); } }, panel);
  sheetSwipe(panel);
  $("#sheet-root").append(backdrop);
}

// Pull a sheet down to close it, as a tap outside does. The drag starts
// only downwards and only where nothing under the finger is scrolled away
// from its top, so the sheet's own scrolling and taps work as before.
function sheetSwipe(panel) {
  let y0 = 0, x0 = 0, t0 = 0, dy = 0, state = "";   // "" | "drag" | "off"
  const scrolledAway = (node) => {
    for (let n = node; n && n !== panel; n = n.parentElement) if (n.scrollTop > 0) return true;
    return false;
  };
  panel.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) { state = "off"; return; }
    y0 = e.touches[0].clientY; x0 = e.touches[0].clientX; t0 = Date.now(); dy = 0;
    state = scrolledAway(e.target) ? "off" : "";
  }, { passive: true });
  panel.addEventListener("touchmove", (e) => {
    if (state === "off") return;
    const d = e.touches[0].clientY - y0;
    if (state === "") {
      if (Math.abs(d) < 8 && Math.abs(e.touches[0].clientX - x0) < 8) return;
      if (d <= 0 || Math.abs(e.touches[0].clientX - x0) > d) { state = "off"; return; }
      state = "drag";
      panel.style.transition = "none";
    }
    e.preventDefault();   // no scroll, no page bounce under the drag
    dy = Math.max(0, d);
    panel.style.transform = `translateY(${dy}px)`;
  }, { passive: false });
  panel.addEventListener("touchend", () => {
    if (state !== "drag") return;
    state = "";
    const fast = dy / Math.max(1, Date.now() - t0) > 0.5;
    panel.style.transition = "transform 0.18s ease";
    if (dy > 90 || (fast && dy > 30)) {
      panel.style.transform = "translateY(100%)";
      setTimeout(() => { if (panel.isConnected) closeSheet(); }, 180);
    } else {
      panel.style.transform = "";
    }
  });
  // the system took the touch over: back into place
  panel.addEventListener("touchcancel", () => {
    if (state !== "drag") return;
    state = "";
    panel.style.transition = "transform 0.18s ease";
    panel.style.transform = "";
  });
}

// One text field in a sheet, instead of the browser's prompt(), which the
// system draws white whatever the theme. Resolves with the trimmed text, or
// null on Cancel (a tap outside or Esc closes it without resolving).
// multiline: a free-text note (what to change in a plan, why a tool was
// refused). ⏎ is a newline there, as in the chat box; ⌘⏎ / Ctrl⏎ confirms.
function textSheet(title, { value = "", placeholder = "", maxlength = 500, plain = false,
  multiline = false } = {}) {
  return new Promise((resolve) => {
    const common = { placeholder, maxlength,
      autocapitalize: plain ? "off" : "sentences", autocorrect: plain ? "off" : "on",
      spellcheck: plain ? "false" : "true", enterkeyhint: multiline ? "enter" : "done" };
    const input = multiline
      ? el("textarea", { ...common, class: "sheet-note", rows: 4 })
      : el("input", { ...common, type: "text", value });
    if (multiline) input.value = value;
    const finish = (v) => { closeSheet(); resolve(v); };
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      if (multiline && !(e.metaKey || e.ctrlKey)) return;   // a plain ⏎ is a newline
      e.preventDefault();
      finish(input.value.trim());
    });
    rawSheet(el("div", null,
      el("div", { class: "sheet-title" }, title),
      input,
      multiline ? el("div", { class: "si-sub", style: "margin:-4px 0 10px" }, t("sheet.ctrl_enter")) : null,
      el("div", { class: "a-buttons" },
        el("button", { class: "btn primary", onclick: () => finish(input.value.trim()) }, t("common.ok")),
        el("button", { class: "btn", onclick: () => finish(null) }, t("common.cancel")))));
    input.focus();
    input.setSelectionRange(value.length, value.length);
  });
}

function sheet(title, items, head) {
  const body = el("div", { class: "sheet-body" });
  if (title) body.append(el("div", { class: "sheet-title" }, title));
  if (head) body.append(...head);
  let primary = null;
  for (const it of items) {
    if (!it) continue;
    const btn = el("button", { class: "sheet-item" + (it.danger ? " danger" : "") + (it.primary ? " primary" : ""), onclick: async () => {
      closeSheet();
      try { await it.action?.(); } catch (e) { toast(e.message, true); }
    } },
      el("span", { class: "si-icon" }, it.icon || ""),
      el("div", { class: "si-main" }, it.label, it.sub ? el("div", { class: "si-sub" }, it.sub) : null));
    if (it.primary) primary = btn;
    body.append(btn);
  }
  rawSheet(body);
  // the default item: ⏎ takes it with a keyboard, after the grace period so
  // the ⏎ that opened the sheet does not also choose (as confirmSheet)
  if (!primary || !finePointer()) return;
  setTimeout(() => {
    if (!primary.isConnected) return;
    kbd.cur = primary;
    primary.focus();
  }, KBD_GRACE);
}

// With a keyboard, Confirm takes the focus after the approval cards' grace
// period (⏎ confirms, esc cancels), so the ⏎ that sent /clear cannot also
// confirm it. Not on a phone: leaving the message box drops its keyboard.
// danger: a red button with its own label; ⏎ goes to Cancel instead, and at
// once, so neither a stray Enter nor the button under the sheet that still
// holds the focus (a tab card after its ✕) carries anything out
function confirmSheet(title, subtitle, action, danger) {
  const body = el("div");
  const ok = el("button", { class: danger ? "btn danger" : "btn primary", onclick: async () => { closeSheet(); try { await action(); } catch (e) { toast(e.message, true); } } },
    danger || t("common.confirm"), danger ? null : kHint("⏎"));
  const cancel = el("button", { class: "btn", onclick: closeSheet }, t("common.cancel"), danger ? kHint("⏎") : null);
  body.append(
    el("div", { class: "sheet-title" }, title),
    el("div", { class: "a-desc", style: "margin-bottom:14px" }, subtitle),
    el("div", { class: "a-buttons" }, ok, cancel));
  rawSheet(body);
  if (danger) {
    document.activeElement?.blur();
    kbd.cur = cancel;
    if (finePointer()) cancel.focus();
    return;
  }
  if (!finePointer()) return;
  setTimeout(() => {
    const a = document.activeElement;
    if (!ok.isConnected || (isTyping(a) && a.value)) return;
    kbd.cur = ok;
    ok.focus();
  }, KBD_GRACE);
}

function closeSheet() {
  S.sheetKeys = S.sheetFind = null;
  $("#sheet-root").replaceChildren();
  if (S.viewerOpen) {   // closed by Close, esc, a tap outside, a swipe or another sheet
    S.viewerOpen = false;
    S.depth -= 1;
    skipPopUntil = Date.now() + 1000;
    history.back();
  }
}

function toast(text, isErr) {
  const node = el("div", { class: "toast" + (isErr ? " error" : "") }, text);
  $("#toast-root").append(node);
  setTimeout(() => node.remove(), 3200);
}

// ---------------------------------------------------------------- library lists

// title, search: string keys (see i18n.js)
const LIB_KINDS = {
  skills: { title: "nav.skills", search: "lib.search_skills", key: "skills", icon: "◆" },
  commands: { title: "nav.commands", search: "lib.search_commands", key: "commands", icon: "⌘" },
  agents: { title: "nav.agents", search: "lib.search_agents", key: "agents", icon: "⑃" },
  mcp: { title: "nav.mcp", search: "lib.search_mcp", key: "mcp_servers", icon: "⚡" },
};

async function renderLibraryList(kind) {
  const cfg = LIB_KINDS[kind];
  setTopbar(menuBtn(), tbTitle(t(cfg.title)), tabsBtn());
  const view = $("#view");
  const fnode = folderNode();
  const sw = () => nodeSwitch(fnode, (id) => { setFolderNode(id); renderLibraryList(kind); });
  view.replaceChildren(el("div", { class: "pad" }, sw(), el("div", { class: "empty" }, t("common.loading"))));
  let lib;
  try {
    if (!nodeUp(fnode)) throw new Error(t("node.offline_named", { name: nodeName(fnode) }));
    lib = await loadLibrary(fnode);
  } catch (e) { view.replaceChildren(el("div", { class: "pad" }, sw(), el("div", { class: "empty" }, e.message))); return; }
  if (S.view?.name !== kind || folderNode() !== fnode) return;

  const items = lib[cfg.key] || [];
  const { node } = searchableList({
    items,
    keys: ["name", "description", "detail", "source"],
    placeholder: t(cfg.search, { n: items.length }),
    // claude.ai connectors belong to the account, not to a config file
    // this list reads; only a running claude reports them
    empty: kind === "mcp" && !items.length
      ? t("lib.no_mcp")
      : t("lib.empty"),
    toNode: (it) => bigItem({
      mono: kind === "commands" || kind === "mcp",
      title: kind === "commands" ? "/" + it.name : it.name,
      badge: scopeBadge(it),
      sub: kind === "mcp"
        ? it.transport + (it.detail ? " · " + it.detail : "")
        : (it.description || ""),
      onclick: () => libDetailSheet(kind, it),
      key: (it.scope || "") + ":" + it.name,
    }),
  });
  view.replaceChildren(el("div", { class: "pad" }, sw(), node));
}

function libDetailSheet(kind, it) {
  const body = el("div", { class: "sheet-body" });
  body.append(el("div", { class: "sheet-title", style: "font-size:16px" },
    (kind === "commands" ? "/" : "") + it.name, " ", scopeBadge(it)));
  if (it.description) body.append(el("div", { class: "lib-detail-desc" }, it.description));
  if (it.argument_hint) body.append(kvRow(t("lib.arguments"), it.argument_hint));
  if (it.model) body.append(kvRow(t("info.model"), it.model));
  if (it.tools) body.append(kvRow(t("lib.tools"), it.tools));
  if (it.transport) body.append(kvRow(t("lib.transport"), it.transport));
  if (it.detail) body.append(kvRow(t("lib.endpoint"), it.detail));
  if (it.path) body.append(kvRow(t("lib.path"), shortPath(it.path)));
  rawSheet(body);
}

// ---------------------------------------------------------------- physical keyboard

// Shortcuts never fire while a text field has the focus; Esc leaves it. On a
// phone without a keyboard nothing changes (hints show only with a fine pointer).
// "any-pointer", not "pointer": an iPad with a trackpad keyboard still reports
// the touch screen as its primary pointer.
function finePointer() { return matchMedia("(any-pointer: fine)").matches; }

// iPadOS: a text field focused by code, not by a tap or a key, shows the
// caret but gets no keyboard session; keys go nowhere and the on-screen
// keyboard leaves an empty space until the field loses the focus. So on a
// touch screen a box is never focused on its own, only on a tap.
// iPadOS reports itself as a Mac; touch points tell the two apart. A Windows
// or Chrome OS touch screen is not affected and keeps the auto-focus.
const APPLE_TOUCH = navigator.maxTouchPoints > 0 && /iPad|iPhone|Macintosh/.test(navigator.userAgent);
function autoFocusText() { return finePointer() && !APPLE_TOUCH; }

// Whether this device is driven by a real keyboard (so a caret, an ⏎ shortcut
// or a hint makes sense) rather than by an on-screen one. finePointer() alone
// is not enough: an iPhone can report "any-pointer: fine" (a connected
// trackpad, an Apple Pencil, or a WebKit quirk), and acting on it there
// stole the caret into a hidden box — the on-screen keyboard never came back
// — and turned ⏎ into send. Apple touch screens are never "keyboard" here.
function hasKeyboard() { return autoFocusText(); }

// An iPad with a keyboard still gets the caret in a chat opened by a tap: the
// chat is drawn after a history step, outside the tap, so a hidden box is
// focused during the tap to start the keyboard session, and renderChat hands
// the focus on to the message box, which keeps that session. Without user
// activation (a timer, a server push) nothing is primed.
let focusProxy = null;
function primeFocus() {
  // the hidden-box handoff is an iPad-with-keyboard trick; on an Apple touch
  // screen it takes the caret away from the box the user tapped and the
  // on-screen keyboard never opens (see hasKeyboard)
  if (!hasKeyboard() || !navigator.userActivation?.isActive) return;
  if (!focusProxy) {
    focusProxy = document.createElement("textarea");
    focusProxy.setAttribute("aria-hidden", "true");
    focusProxy.tabIndex = -1;
    // 16px: iOS zooms into a smaller field
    focusProxy.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;"
      + "opacity:0;border:0;padding:0;font-size:16px;pointer-events:none";
    document.body.append(focusProxy);
  }
  focusProxy.focus({ preventScroll: true });
  // no chat came (an error, another screen): the hidden box lets go
  setTimeout(() => { if (primed()) focusProxy.blur(); }, 2000);
}
function primed() { return !!focusProxy && document.activeElement === focusProxy; }

// Home / End in a prompt box go to the start / end of the line, as on a PC
// (macOS scrolls the page and leaves the caret); ⇧ extends the selection.
// A line here is a line of text up to ⏎, not a visually wrapped row.
function homeEnd(input, e) {
  if (!["Home", "End"].includes(e.key) || e.metaKey || e.ctrlKey || e.altKey
      || e.isComposing) return false;
  const v = input.value;
  const back = input.selectionDirection === "backward";
  const anchor = back ? input.selectionEnd : input.selectionStart;
  const focus = back ? input.selectionStart : input.selectionEnd;
  let to;
  // lastIndexOf clamps a -1 start to 0, so a caret at 0 would find a ⏎ there
  if (e.key === "Home") to = focus > 0 ? v.lastIndexOf("\n", focus - 1) + 1 : 0;
  else { to = v.indexOf("\n", focus); if (to < 0) to = v.length; }
  e.preventDefault();
  if (!e.shiftKey) input.setSelectionRange(to, to);
  else if (to < anchor) input.setSelectionRange(to, anchor, "backward");
  else input.setSelectionRange(anchor, to, "forward");
  return true;
}
const KBD_GRACE = 700;    // ms a new approval card ignores keys (no double-⏎)
const KBD_IDLE = 2000;    // ms without typing before an approval takes the focus
const kbd = { card: null, since: 0, typedAt: 0, timer: 0, key: null, g: 0, cur: null };

function kHint(k) { return el("kbd", { class: "k-hint" }, k); }

const isTyping = (t) => !!t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
const overlayOpen = () => $("#sheet-root").children.length || $("#drawer-root").children.length;

function kbdReset() {
  clearTimeout(kbd.timer);
  kbd.card = null; kbd.key = null; kbd.g = 0;
}

// Keys act on the oldest unresolved approval card. When it changes, its
// Allow takes the focus (⏎ approves, like the terminal) — but only after the
// grace period, and only if the message box is empty and idle.
function kbdCards() {
  const card = S.view?.name === "chat" ? chatUI.msgs?.querySelector(".action-card:not(.resolved)") || null : null;
  if (card === kbd.card) return;
  const prev = kbd.card;
  prev?.classList.remove("kbd-target");
  clearTimeout(kbd.timer);
  kbd.card = card;
  kbd.since = Date.now();
  if (!card) {
    // the last card is answered and its buttons are gone (focus fell to the
    // body): give the message box the focus so a reply needs no click — only
    // with a keyboard, a phone would pop its on-screen one
    const a = document.activeElement;
    if (prev?.classList.contains("resolved") && autoFocusText() && !overlayOpen()
        && (!a || a === document.body || chatUI.msgs?.contains(a))) {
      $("#chat-input")?.focus({ preventScroll: true });
    }
    return;
  }
  card.classList.add("kbd-target");
  const tryFocus = () => {
    if (kbd.card !== card || card.classList.contains("resolved") || overlayOpen()) return;
    const a = document.activeElement;
    const input = $("#chat-input");
    if (a === input) {
      // moving the focus would drop a phone's on-screen keyboard
      if (input.value || !hasKeyboard()) return;
      const wait = kbd.typedAt + KBD_IDLE - Date.now();
      if (wait > 0) { kbd.timer = setTimeout(tryFocus, wait); return; }
    } else if (a && a !== document.body && !chatUI.msgs?.contains(a)) return;
    card.querySelector('[data-k~="1"]')?.focus({ preventScroll: !nearBottom() });
  };
  kbd.timer = setTimeout(tryFocus, KBD_GRACE);
}

// what ↑/↓ walk through: the open sheet or drawer, else the current list
function kbdItems() {
  const root = $("#sheet-root").children.length ? $("#sheet-root")
    : $("#drawer-root").children.length ? $("#drawer-root") : $("#view");
  const sel = root.id === "view" ? ".s-card, .tab-card, .vs-row, .item, .btn:not(.fab)" : "button";
  return [...root.querySelectorAll(sel)].filter((n) => n.offsetParent !== null);
}

// kbd.cur: the item the keys last moved to. Safari (also as a Dock web app)
// does not always report a focused button as document.activeElement, and
// the walk then restarted at the end, so every move took two presses.
function kbdMove(dir) {
  const items = kbdItems();
  if (!items.length) return;
  let i = items.indexOf(document.activeElement);
  if (i < 0) i = items.indexOf(kbd.cur);
  const next = items[i < 0 ? (dir > 0 ? 0 : items.length - 1)
    : Math.min(items.length - 1, Math.max(0, i + dir))];
  kbd.cur = next;
  next.focus();
  next.scrollIntoView({ block: "nearest", inline: "nearest" });
  kbd.key = next.dataset.kbd || null;
}

function keysSheet() {
  const rows = [
    ["keys.move", "↑ ↓  j k"],
    ["keys.open", "⏎"],
    ["keys.item_menu", "."],
    ["keys.search", "/"],
    ["keys.message_box", "i"],
    ["keys.home_end", "home · end"],
    ["keys.esc", "esc · ⌘."],
    ["keys.back", "⌫  ["],
    ["keys.go", "g h · g s · g p · g t"],
    ["keys.approval", "1 y · 2 · 3 n · 4"],
    ["keys.answer", "1–9"],
    ["keys.file", "↑ ↓ · space · ← → · d · ⏎"],
    ["keys.file_find", "/ · ⌘F · ⏎ / ⇧⏎"],
    ["keys.upload", "⏎ · → · ← · u · n"],
    ["keys.chat_find", "⌘F · ⏎ / ⇧⏎"],
    ["keys.chat_collapse", "c"],
  ];
  rawSheet(el("div", { class: "sheet-body" },
    el("div", { class: "sheet-title" }, t("keys.title")),
    rows.map(([k, v]) => kvRow(t(k), v)),
    el("div", { class: "a-desc", style: "margin-top:12px" }, t("keys.note"))));
}

document.addEventListener("keydown", (e) => {
  const t = e.target;
  if (t?.closest?.(".xterm")) return;   // True View: every key belongs to the terminal
  // a composition (Japanese, Chinese, a dead key) takes its own Esc: it
  // cancels the candidate, it must not stop the turn. Safari reports
  // isComposing false on that key, keyCode 229 still marks it
  if (e.isComposing || e.keyCode === 229) return;
  // ⌘. is the Mac and iPad "cancel", and the iPad keyboard has no esc
  if (e.key === "Escape" || (e.metaKey && e.key === ".")) {
    if (overlayOpen()) { closeSheet(); closeDrawer(); }
    // in a chat it stops a running turn first, as in Claude Code
    else if (S.view?.name === "chat" && (!isTyping(t) || t.id === "chat-input") && stopTurn()) {
      e.preventDefault();
    }
    else {
      // in a chat Esc turns the next keys into shortcuts instead of text
      if (S.view?.name === "chat") shortcutsIn = S.view.sid;
      if (isTyping(t)) t.blur();
      // the files screen closes like the upload sheet does (back to the chat)
      else if (S.view?.name === "files") { e.preventDefault(); goBack(); }
    }
    return;
  }
  // ⌘F / Ctrl+F in the file viewer and in the chat opens the app's own
  // search, not the browser's
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "f") {
    if (S.sheetFind && $("#sheet-root").children.length) { e.preventDefault(); S.sheetFind(); return; }
    if (S.view?.name === "chat" && !overlayOpen() && chatUI.find?.bar.isConnected) {
      e.preventDefault(); chatUI.find.open(); return;
    }
  }
  if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey) return;
  // ⌥ makes letters (ą, ę on a Polish keyboard), never a shortcut
  if (e.altKey) {
    if (!isTyping(t) && S.authed && !S.locked && !S.passkeyGate) typeIntoChat(e, e.key.toLowerCase());
    return;
  }
  if (isTyping(t)) {
    // ↓ from a search box goes on to the list under it
    if (e.key === "ArrowDown" && t.type === "search") { e.preventDefault(); kbdMove(1); }
    return;
  }
  if (!S.authed || S.locked || S.passkeyGate || S.view?.name === "term") return;

  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const go = (fn) => { e.preventDefault(); fn(); };
  if (typeIntoChat(e, key)) return;
  // a sheet with keys of its own (the file viewer)
  if (S.sheetKeys && $("#sheet-root").children.length && S.sheetKeys(key)) { e.preventDefault(); return; }
  if (kbd.g) {
    const fresh = Date.now() - kbd.g < 1500;
    kbd.g = 0;
    const to = { h: "home", s: "sessions", p: "projects", t: "tabs" }[key];
    if (fresh && to) return go(() => nav({ name: to }));
  }
  if (key === "ArrowDown" || key === "ArrowRight" || key === "j") {
    if (S.view?.name !== "chat" || overlayOpen()) go(() => kbdMove(1));
    return;
  }
  if (key === "ArrowUp" || key === "ArrowLeft" || key === "k") {
    if (S.view?.name !== "chat" || overlayOpen()) go(() => kbdMove(-1));
    return;
  }
  if (overlayOpen()) {
    // ⏎ on a focused button presses it natively; where Safari lost track of
    // the focus, press the item the arrows moved to
    const cur = kbd.cur;
    if (key === "Enter" && t?.tagName !== "BUTTON" && cur?.isConnected
        && ($("#sheet-root").contains(cur) || $("#drawer-root").contains(cur))) go(() => cur.click());
    return;
  }
  if (key === "?") return go(keysSheet);
  if (key === "g") { kbd.g = Date.now(); return; }
  if (key === "Backspace" || key === "[") return go(goBack);   // lists too, where there is no ‹

  if (S.view?.name === "chat") {
    const card = kbd.card;
    if (card && !card.classList.contains("resolved") && Date.now() - kbd.since >= KBD_GRACE) {
      // ⏎ on a focused button presses it natively; unfocused, the card's default
      const k = key === "Enter" ? (t?.tagName === "BUTTON" ? null : "enter") : key;
      const btn = k && card.querySelector(`[data-k~="${CSS.escape(k)}"]`);
      if (btn) return go(() => btn.click());
    }
    if (key === "/" || key === "i") return go(() => $("#chat-input")?.focus());
    if (key === "c") return go(toggleCollapse);
    return;
  }
  if (key === ".") {
    const m = document.activeElement?.querySelector?.(".menu-btn, .tc-menu");
    if (m) go(() => m.click());
    return;
  }
  if (key === "/") {
    const search = $("#view .search-input");
    if (search) return go(() => search.focus());
    if (S.view?.name === "home") return go(projectQuickOpen);
  }
});

document.addEventListener("pointerdown", () => { kbd.key = null; shortcutsIn = null; }, true);

// A character typed in a chat outside the message box goes into it: the box
// is focused during the key press, which on an iPad also gives it a keyboard
// session (focus from code outside a key or a tap leaves a dead caret). Not
// in shortcut mode (after Esc), over a sheet, on a focused button's space,
// or for a key a pending approval card answers to.
function typeIntoChat(e, key) {
  if (e.key.length !== 1 || S.view?.name !== "chat" || overlayOpen()) return false;
  if (shortcutsIn === S.view.sid) return false;
  if (e.key === " " && e.target?.tagName === "BUTTON") return false;
  const input = $("#chat-input");
  const card = kbd.card && !kbd.card.classList.contains("resolved") ? kbd.card : null;
  if (!input || card?.querySelector(`[data-k~="${CSS.escape(key)}"]`)) return false;
  e.preventDefault();
  input.focus({ preventScroll: true });
  input.setRangeText(e.key, input.selectionStart, input.selectionEnd, "end");
  input.dispatchEvent(new Event("input"));
  return true;
}

// Home, Sessions and Tabs re-render on every status update; put the keyboard
// focus back on the same item (by its data-kbd key) when that happens.
new MutationObserver(() => {
  if (!kbd.key || (document.activeElement && document.activeElement !== document.body)) return;
  const n = [...$("#view").querySelectorAll("[data-kbd]")].find((x) => x.dataset.kbd === kbd.key);
  n?.focus({ preventScroll: true });
}).observe($("#view"), { childList: true, subtree: true });

// ---------------------------------------------------------------- iOS keyboard

if (window.visualViewport) {
  const vv = window.visualViewport;
  const root = document.documentElement;
  // the height with no keyboard: the web view's own
  const full = document.createElement("div");
  full.style.cssText = "position:fixed;top:0;bottom:0;width:0;visibility:hidden";
  document.body.append(full);
  // iOS either shrinks the visual viewport and leaves the page, or scrolls
  // the page as well; both ways the visual viewport is what is left above
  // the keyboard, so #app is fitted to it. When iOS scrolls, it animates
  // the scroll but reports only its end, so the top bar blinks out while
  // the keyboard slides in; focusing the box from the top of the screen to
  // avoid the scroll left the chat unscrollable above the keyboard.
  // WebKit bug 301857 (iOS 26, home-screen apps): after the keyboard the
  // web view can stay short by the status bar, with black below it, until
  // the app is killed (re-measure tricks did not bring it back). The black
  // band already keeps the box off the home indicator, so its inset and
  // the composer's bottom gap go. Touch only: an installed desktop app
  // window is always shorter than the screen and would lose its gap too.
  const standalone = navigator.maxTouchPoints > 0
    && (navigator.standalone || matchMedia("(display-mode: standalone)").matches);
  const short = () => {
    const tall = matchMedia("(orientation: portrait)").matches ? screen.height : screen.width;
    return standalone && window.innerHeight < tall - 20;
  };
  let open = false;
  const update = () => {
    // the chat keeps what sat at its bottom edge there, like a native app:
    // the reply being read stays above the keyboard instead of under it
    const m = chatUI.msgs?.isConnected ? chatUI.msgs : null;
    const fromBottom = m ? m.scrollHeight - m.scrollTop - m.clientHeight : 0;
    open = full.offsetHeight - vv.height > 150;
    if (open) {
      root.style.setProperty("--app-h", vv.height + "px");
      root.style.setProperty("--app-top", vv.offsetTop + "px");
      root.style.setProperty("--sab", "0px");
    } else {
      for (const p of ["--app-h", "--app-top", "--sab", "--c-gap"]) root.style.removeProperty(p);
      if (short()) { root.style.setProperty("--sab", "0px"); root.style.setProperty("--c-gap", "0px"); }
    }
    // only when the height changed: a write would stop a running fling
    const want = m ? m.scrollHeight - m.clientHeight - fromBottom : 0;
    if (m && Math.abs(m.scrollTop - want) > 1) m.scrollTop = want;
  };
  vv.addEventListener("resize", update);
  vv.addEventListener("scroll", update);
  fitViewport = update;
  update();   // a web view already short at launch
}

// ---------------------------------------------------------------- boot

async function boot() {
  await loadI18n();
  if (!T) {
    T = new LocalTransport();
    T.onMessage(handleWS);
    T.onStatus(onTransportStatus);
  }

  // one-time pairing code from the QR link — fragment only, never query strings
  const mLogin = (location.hash || "").match(/^#login=([A-Za-z0-9-]+)$/);
  if (mLogin) {
    history.replaceState(null, "", location.pathname);
    try { await redeemCode(mLogin[1]); } catch {}
  }

  await finishBoot();
}

let bootRetry = 0, bootTimer = null;

async function finishBoot() {
  clearTimeout(bootTimer);
  try {
    const state = await T.rpc("state");
    S.authed = true;
    S.sessions = state.sessions;
    S.defaults = state.defaults;
    S.nodeDefaults = state.node_defaults || {};
    S.canTerminal = !!state.can_terminal;
    S.passkeyDevice = !!state.passkey_device;
    S.requirePasskey = !!state.require_passkey;
    S.hasRoots = state.has_roots !== false;
    S.canIncognito = !!state.can_incognito;
    if (Array.isArray(state.nodes)) S.nodes = state.nodes;
    S.incognitoNodes = Array.isArray(state.incognito_nodes) ? state.incognito_nodes : [];
    S.canManage = !!state.can_manage;
    S.canFiles = !!state.can_files;
    S.canUpload = !!state.can_upload;
    S.canManageProjects = !!state.can_manage_projects;
    S.manageProjectsNodes = Array.isArray(state.manage_projects_nodes)
      ? state.manage_projects_nodes : null;
    S.trashDays = state.trash_days || 30;
    // a server from before projtrash.py has no projects.* methods: no ⋯ Manage
    S.projectsApi = "can_manage_projects" in state;
    S.sdkAttention = !!state.sdk_attention;
    S.loginWarnings = Array.isArray(state.login_warnings) ? state.login_warnings : [];
    S.home = state.home;
    for (const s of S.sessions) S.status[s.sid] = { state: s.state, detail: s.detail, asks: !!s.asks };
    migrateSids(state.node);   // before the prune, which would drop the old ids
    pruneTabs();
    pruneDrafts();
    // warm caches so home and the drawer paint instantly
    loadProjects().then(() => { if (S.view?.name === "home") renderHome(); }).catch(() => {});
    loadLibrary().catch(() => {});
    signalAcceptedPasskeys();   // prune keys removed while the app was closed
    // a reload keeps the entries and their depths; a fresh start has none
    if (history.state?.d == null) history.replaceState({ d: 0 }, "");
    S.depth = history.state.d;
    if (history.state.viewer) {   // reloaded with the file viewer open
      S.depth -= 1;
      skipPopUntil = Date.now() + 1000;
      history.back();
    }
    S.view = routeFromHash();
    // a window restored with the URL of a session erased meanwhile (the
    // incognito sweep): home, quietly, as the back gesture does. Only when
    // its node answered: an offline one may have no list on the hub (one
    // restarted since), and its chat is still there
    if (isSessionView(S.view) && nodeUp(nodeOf(S.view.sid))
        && !S.sessions.some((s) => s.sid === S.view.sid)) {
      S.view = { name: "home" };
      histReplace(S.view);
    }
    bootRetry = 0;
    render();
  } catch (e) {
    if (S.locked || S.passkeyGate) { render(); return; }
    S.authed = false;
    // only a refused cookie (ws close 4401) means signing in again; a
    // server that is down, restarting or cannot read its device list
    // (4503) keeps the cookie good, so wait for it
    if (e?.message === "unauthorized") { renderLogin(); return; }
    renderUnreachable();
    bootTimer = setTimeout(finishBoot, Math.min(8000, 1000 * 2 ** bootRetry++));
  }
}

function renderUnreachable() {
  setTopbar();
  gateView(
    el("div", { class: "login-box" },
      el("div", { class: "glyph" }, "❯_"),
      el("h1", null, "Clicker4AI"),
      el("p", null, S.serverError ? t("conn.server_error") : t("conn.unreachable"))));
}

boot();
