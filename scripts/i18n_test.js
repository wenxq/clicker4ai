// UI translation test (Playwright, global install via NODE_PATH, so CommonJS).
// Needs the test server on 127.0.0.1:8781 with its own C4AI_DATA_DIR and two
// pairing codes from `pair --no-qr --root ~/work --no-passkey --files`:
//   NODE_PATH=$HOME/.npm-global/lib/node_modules node scripts/i18n_test.js <code-en> <code-pl> [de=<code> fr=<code>…]
// Every screen and sheet in en and pl, and in any other language given with
// its own code (the browser's language picks it): no raw key on screen, no
// page error, translated texts; then the language switch from the menu. Sessions are fakes in the page; nothing reaches
// claude. Screenshots of the Polish screens go to .scratch/i18n-shots/.
const { chromium, devices } = require("playwright");
const fs = require("fs");
const path = require("path");
const [CODE_EN, CODE_PL, ...MORE] = process.argv.slice(2);
const ROOT = path.resolve(__dirname, "..");
const KEYS = Object.keys(JSON.parse(fs.readFileSync(ROOT + "/clicker4ai/web/i18n/en.json")));
const SHOTS = path.join(ROOT, ".scratch", "i18n-shots");
fs.mkdirSync(SHOTS, { recursive: true });
const dict = (lang) => JSON.parse(fs.readFileSync(`${ROOT}/clicker4ai/web/i18n/${lang}.json`));
const plural = (v, lang, n) => typeof v === "object" ? (v[new Intl.PluralRules(lang).select(n)] ?? v.other) : v;
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

const EVENTS = [
  { kind: "user_text", text: "hello", seq: 1 },
  { kind: "tool_start", tool: "Bash", tool_use_id: "tu1", input: { command: "ls" }, summary: "ls" },
  { kind: "tool_result", tool_use_id: "tu1", text: "a\nb" },
  { kind: "text", text: "Done." },
  { kind: "result", duration_ms: 3000, cost_usd: 0.01 },
  { kind: "compact", pre_tokens: 50000, trigger: "auto" },
  { kind: "rewound", prompts: 3, from_seq: 99, seq: 100 },
  { kind: "resumed", total: 10, shown: 5 },
  { kind: "user_text", text: "again", seq: 2 },
  { kind: "permission", request_id: "r1", tool: "Bash", summary: "rm x", input: { command: "rm x" },
    suggestions: [{ type: "addRules", behavior: "allow", destination: "localSettings",
      rules: [{ toolName: "Bash", ruleContent: "rm:*" }] }] },
  { kind: "question", request_id: "r2", questions: [{ question: "Which?", options: ["A", "B"] }] },
  { kind: "plan_approval", request_id: "r3", plan: "1. do it" },
];

async function run(lang, code) {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices["iPhone 13"], locale: lang === "en" ? "en-US" : lang });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => ok(false, `${lang} pageerror ${e.message}`));
  await p.goto("about:blank");
  await p.goto("http://127.0.0.1:8781/#login=" + code);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });
  ok(await p.evaluate(() => document.documentElement.lang) === lang, `${lang}: <html lang> from the browser`);
  await p.evaluate(({ P, EVENTS }) => {
    S.sessions.push({ sid: "fakeA", title: "fakeA", cwd: P, project: "clicker4ai", state: "detached",
      live: false, model: "default", mode: "default", context_tokens: 41000, context_pct: 20,
      claude_session_id: "0123456789abcdef", last_active: Date.now() - 5 * 60e3 });
    S.sessions.push({ sid: "fakeB", title: "(new session)", cwd: P, project: "clicker4ai", state: "working",
      detail: "", live: true, last_active: Date.now() - 2 * 3600e3 });
    S.tabs = ["fakeA", "fakeB"];
    S.events.fakeA = EVENTS; S.subs.add("fakeA");
    S.events.fakeB = []; S.subs.add("fakeB");
  }, { P: ROOT, EVENTS });

  const screens = [
    ["home", () => nav({ name: "home" })],
    ["drawer", () => openDrawer()],
    ["sessions", () => nav({ name: "sessions" })],
    ["tabs", () => nav({ name: "tabs" })],
    ["projects", () => nav({ name: "projects" })],
    ["project", (P) => nav({ name: "project", path: P })],
    ["search", () => nav({ name: "search" })],
    ["devices", () => nav({ name: "devices" })],
    ["files", (P) => nav({ name: "files", path: P })],
    ["skills", () => nav({ name: "skills" })],
    ["mcp", () => nav({ name: "mcp" })],
    ["chat", () => openChat("fakeA")],
    ["info", () => infoSheet("fakeA")],
    ["palette", () => palette("fakeA")],
    ["model", () => modelSheet("fakeA")],
    ["mode", () => modeSheet("fakeA")],
    ["btw", () => btwSheet("fakeA")],
    ["clear", () => confirmClear("fakeA")],
    ["session menu", () => sessionMenu(S.sessions[0])],
    ["tab close", () => confirmCloseTab(S.sessions[1])],
    ["incognito", () => openIncognito()],
    ["keys", () => keysSheet()],
    ["language", () => languageSheet()],
    ["lock", () => renderLock()],
    ["gate", () => renderPasskeyGate()],
    ["unreachable", () => renderUnreachable()],
    ["login", () => renderLogin()],
  ];
  const raw = [];
  for (const [name, fn] of screens) {
    await p.evaluate(fn, ROOT);
    await p.waitForTimeout(450);
    const text = await p.evaluate(() => document.body.textContent
      + [...document.querySelectorAll("[placeholder],[aria-label]")]
        .map((n) => " " + (n.placeholder || "") + " " + (n.getAttribute("aria-label") || "")).join(""));
    const hit = KEYS.filter((k) => text.includes(k));
    if (hit.length) raw.push(`${name}: ${hit.join(", ")}`);
    if (lang !== "en" && ["home", "drawer", "chat", "info", "palette", "session menu"].includes(name)) {
      await p.screenshot({ path: path.join(SHOTS, `${lang}-${name}.png`) });
    }
    if (name === "drawer" && lang === "pl") {
      ok(/Sesje/.test(text) && /Język/.test(text) && /Polski/.test(text), "pl drawer: Sesje, Język, Polski");
    }
    // home.recent_sessions is plural in pl.json ("Ostatnie sesje"); the
    // heading is a section title, so the plural form is what shows
    if (name === "home" && lang === "pl") ok(/Ostatnie sesje/.test(text), "pl home: Ostatnie sesje");
    if (name === "chat" && !["en", "pl"].includes(lang)) {
      const d = dict(lang);
      ok(["perm.head", "question.head", "plan.head"].every((k) => text.includes(d[k])), `${lang} chat cards translated`);
      ok(text.includes(plural(d["chat.rewound"], lang, 3).replace("{n}", "3")), `${lang} plural (rewound 3)`);
    }
    if (name === "drawer" && !["en", "pl"].includes(lang)) {
      ok(text.includes(dict(lang)["nav.sessions"]) && text.includes(dict("languages")[lang]), `${lang} drawer: language name`);
    }
    if (name === "chat" && ["en", "pl"].includes(lang)) {
      const want = lang === "pl" ? /potrzebna zgoda.*claude pyta.*plan gotowy/s : /approval needed.*claude asks.*plan ready/s;
      ok(want.test(text), `${lang} chat cards translated`);
      const plural = lang === "pl" ? /usunięto 3 wiadomości/ : /3 prompts dropped/;
      ok(plural.test(text), `${lang} plural (rewound 3)`);
    }
    await p.evaluate(() => { closeSheet(); closeDrawer(); });
  }
  ok(!raw.length, `${lang}: no raw keys on ${screens.length} screens` + (raw.length ? " — " + raw.join("; ") : ""));

  if (lang === "en") {
    // the menu's language sheet: Polski reloads the page in Polish
    await p.evaluate(() => { S.authed = true; nav({ name: "home" }); languageSheet(); });
    await p.waitForTimeout(300);
    await Promise.all([p.waitForEvent("load"),
      p.locator(".sheet-item", { hasText: "Polski" }).click()]);
    await p.waitForSelector("#topbar .menu", { timeout: 15000 });
    await p.evaluate(() => openDrawer());
    await p.waitForTimeout(300);
    ok(await p.evaluate(() => document.documentElement.lang === "pl"
      && localStorage.getItem("c4ai_lang") === "pl"
      && /Sesje/.test(document.body.textContent)), "en → Polski from the menu, saved on this device");
  }
  await b.close();
}

(async () => {
  await run("en", CODE_EN);
  await run("pl", CODE_PL);
  for (const arg of MORE) {
    const [lang, code] = arg.split("=");
    await run(lang, code);
  }
  console.log(fails ? `${fails} FAILED` : "ALL PASS");
  process.exit(fails ? 1 : 0);
})();
