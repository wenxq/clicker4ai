// A permission card the server marked stale must not ask again (Playwright,
// global install via NODE_PATH, so CommonJS).
// Needs the test server on 127.0.0.1:8781 with its own C4AI_DATA_DIR and a
// pairing code from `pair --no-qr --root ~/work --no-passkey` (same data dir):
//   NODE_PATH=$HOME/.npm-global/lib/node_modules node scripts/stale_card_ui_test.js <code>
// Cards are injected into a fake chat in the page; nothing reaches claude.
const { chromium } = require("playwright");
const CODE = process.argv[2];
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1100, height: 800 }, locale: "en-US" });
  p.on("pageerror", (e) => ok(false, "pageerror " + e.message));
  await p.goto("about:blank");
  await p.goto("http://127.0.0.1:8781/#login=" + CODE);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });

  await p.evaluate(() => { S.events.uitest = []; nav({ name: "chat", sid: "uitest" }); });
  await p.waitForSelector("#chat-input");

  const inject = (ev) => p.evaluate((ev) => {
    S.events.uitest = S.events.uitest || [];
    handleWS({ type: "event", session_id: "uitest", ev });
  }, ev);

  // 1. a stale card draws as resolved, with no buttons left
  await inject({ kind: "permission", request_id: "stale1", tool: "Bash",
    input: { command: "ls" }, suggestions: [], stale: true });
  await p.waitForTimeout(200);
  const card = await p.evaluate(() => {
    const c = document.querySelector('[data-req="stale1"]');
    return c ? { resolved: c.classList.contains("resolved"),
                 buttons: c.querySelectorAll(".a-buttons button").length,
                 text: c.textContent } : null;
  });
  ok(!!card, "stale card is in the DOM");
  ok(card && card.resolved, "stale card is marked resolved");
  ok(card && card.buttons === 0, "stale card has no buttons");
  ok(card && /expired/i.test(card.text), "stale card says it expired: " + (card && card.text));

  // 2. the keyboard focus never moves into a stale card
  const focus = await p.evaluate(() => {
    kbdCards();
    const a = document.activeElement;
    return { id: a?.id || "", insideStale: !!a?.closest?.('[data-req="stale1"]') };
  });
  ok(!focus.insideStale, "focus does not land in the stale card (" + JSON.stringify(focus) + ")");

  // 3. a live card (no stale flag) is still an active card — the fix must
  // not swallow real approvals
  await inject({ kind: "permission", request_id: "live1", tool: "Bash",
    input: { command: "pwd" }, suggestions: [] });
  await p.waitForTimeout(200);
  const live = await p.evaluate(() => {
    const c = document.querySelector('[data-req="live1"]');
    return c ? { resolved: c.classList.contains("resolved"),
                 buttons: c.querySelectorAll(".a-buttons button").length } : null;
  });
  ok(live && !live.resolved, "a live card is not marked resolved");
  ok(live && live.buttons > 0, "a live card keeps its buttons");

  // 4. answering a card the server no longer holds closes it on screen
  //    (node.py pushes a permission_resolved with no seq for that)
  await inject({ kind: "permission", request_id: "dead1", tool: "Bash",
    input: { command: "id" }, suggestions: [] });
  await p.waitForTimeout(150);
  await p.evaluate(() => handleWS({ type: "event", session_id: "uitest",
    ev: { kind: "permission_resolved", request_id: "dead1", behavior: "deny",
          note: "no longer pending" } }));
  await p.waitForTimeout(150);
  const dead = await p.evaluate(() => {
    const c = document.querySelector('[data-req="dead1"]');
    return c ? { resolved: c.classList.contains("resolved"),
                 buttons: c.querySelectorAll(".a-buttons button").length } : null;
  });
  ok(dead && dead.resolved, "a card closed by the server is marked resolved");
  ok(dead && dead.buttons === 0, "its buttons are gone");

  await b.close();
  console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
  process.exit(fails ? 1 : 0);
})();
