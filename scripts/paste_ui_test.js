// Long pastes in the chat (Playwright, global install via NODE_PATH, so CommonJS).
// Needs the test server on 127.0.0.1:8781 with its own C4AI_DATA_DIR and a
// pairing code from `pair --no-qr --root ~/work --no-passkey` (same data dir):
//   NODE_PATH=$HOME/.npm-global/lib/node_modules timeout -s KILL 120 node scripts/paste_ui_test.js <code>
// A long paste becomes a chip, goes out as a <paste> block in front of the
// typed text, survives the draft and a refusal, and shows as a chip in the
// bubble; a clipped message shows "Show all" (the server's answer stubbed);
// iOS's encoded text/uri-list copy of a text gives way to text/plain.
// The chat is a fake with injected events; nothing reaches claude.
const { chromium, devices } = require("playwright");
const CODE = process.argv[2];
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices["iPhone 13"], locale: "en-US" });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => ok(false, "pageerror " + e.message));
  await p.goto("about:blank");
  await p.goto("http://127.0.0.1:8781/#login=" + CODE);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });

  const SID = "pastetest";
  const LOG = Array.from({ length: 60 }, (_, i) => `12:00:${String(i).padStart(2, "0")} log line ${i}`).join("\n");
  await p.evaluate((sid) => { S.events[sid] = []; nav({ name: "chat", sid }); }, SID);
  await p.waitForSelector("#chat-input");
  const sent = [];
  await p.exposeFunction("logSend", (m) => sent.push(JSON.parse(m)));
  await p.evaluate(() => { const orig = wsSend;
    wsSend = (o) => { if (o.type === "send") { logSend(JSON.stringify(o)); return true; } return orig(o); }; });
  const paste = (text) => p.evaluate((text) => {
    const dt = new DataTransfer(); dt.setData("text/plain", text);
    $("#chat-input").dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  }, text);
  const chips = () => p.$$eval("#c-images .c-paste", (els) => els.map((e) => e.textContent));

  // 1. short paste: no chip; long paste: a chip, the box stays empty
  await paste("just a few words");
  ok((await chips()).length === 0, "short paste → no chip");
  await paste(LOG + "\n\n");
  let c = await chips();
  ok(c.length === 1 && c[0] === "📄 Pasted text · 60 lines", "long paste → one chip: " + c);
  ok(await p.$eval("#chat-input", (e) => e.value === ""), "box stays empty");
  ok(await p.$eval("#send-btn", (e) => e.textContent === "↑"), "↑ with only a chip");

  // 2. the chip opens the text; the draft holds the block
  await p.click("#c-images .c-paste");
  ok(await p.$eval(".text-view", (e) => e.textContent) === LOG, "chip opens the whole paste");
  await p.evaluate(() => closeSheet());
  ok(await p.evaluate((sid) => getDraft(sid).startsWith('<paste lines="60">\n12:00:00'), SID), "draft holds the block");

  // 3. away and back: the chip comes back from the draft, once
  await p.evaluate(() => nav({ name: "home" }));
  await p.evaluate((sid) => nav({ name: "chat", sid }), SID);
  await p.waitForSelector("#chat-input");
  ok((await chips()).length === 1, "chip back after leaving the chat");

  // 4. send: block in front of the typed text, then box and chips empty
  await p.fill("#chat-input", "what is wrong?");
  await p.click("#send-btn");
  const want = `<paste lines="60">\n${LOG}\n</paste>\n\nwhat is wrong?`;
  ok(sent.length === 1 && sent[0].text === want, "sent text: block + typed text");
  ok((await chips()).length === 0 && await p.$eval("#chat-input", (e) => e.value === ""), "chips and box empty after send");
  ok(await p.evaluate((sid) => getDraft(sid) === "", SID), "draft empty after send");

  // 5. a refusal puts it back: chip + typed text; a resend sends it again
  await p.evaluate((sid) => restorePending(sid), SID);
  c = await chips();
  ok(c.length === 1 && await p.$eval("#chat-input", (e) => e.value === "what is wrong?"), "refused → chip and text back");
  await p.evaluate((sid) => resendPending(sid, { text: "", restored: true }), SID);
  ok(sent.length === 2 && sent[1].text === want, "resend → the same message");
  ok((await chips()).length === 0, "chips empty after resend");

  // 6. the bubble: typed text visible, the paste a chip that opens it
  const inject = (ev) => p.evaluate(([sid, ev]) => handleWS({ type: "event", session_id: sid, ev }), [SID, ev]);
  await inject({ kind: "user_text", seq: 5, text: want });
  const bubble = () => p.$eval('.m-user[data-seq="5"]', (e) => e.textContent);
  const bt = await bubble();
  ok(bt.includes("what is wrong?") && !bt.includes("log line 30") && bt.includes("Pasted text · 60 lines"),
    "bubble: typed text + chip, not the log");
  await p.click('.m-user[data-seq="5"] .m-img');
  ok(await p.$eval(".text-view", (e) => e.textContent) === LOG, "bubble chip opens the paste");
  await p.evaluate(() => closeSheet());

  // 7. a clipped message: first lines and "Show all" (answer stubbed)
  const clipped = Array.from({ length: 50 }, (_, i) => "terminal line " + i).join("\n")
    + "\n… [30930 chars truncated] …\ntail";
  await p.route("**/api/sessions/text**", (r) => r.fulfill({ contentType: "application/json",
    body: JSON.stringify({ text: "THE WHOLE MESSAGE" }) }));
  await inject({ kind: "user_text", seq: 6, text: clipped, external: true });
  const ct = await p.$eval('.m-user[data-seq="6"]', (e) => e.textContent);
  ok(ct.includes("terminal line 19") && !ct.includes("terminal line 20") && ct.includes("Show all"),
    "clipped: 20 lines + Show all");
  await p.click('.m-user[data-seq="6"] .m-img');
  await p.waitForSelector(".text-view");
  ok(await p.$eval(".text-view", (e) => e.textContent) === "THE WHOLE MESSAGE", "Show all → whole text from the server");

  // 8. iOS offers a text starting "Word:" also as text/uri-list, encoded,
  // scheme lowercased (types captured on an iPhone); Safari
  // would paste that one, the app puts in text/plain
  await p.evaluate(() => closeSheet());
  await p.evaluate((sid) => nav({ name: "chat", sid }), SID);
  await p.waitForSelector("#chat-input");
  await p.fill("#chat-input", "");
  const SHORT = "Test: zażółć gęślą jaźń (a b).\n\nDruga linia: 0.7 xPkt, src/config.js:47.";
  const IOS = "test:%20za%C5%BC%C3%B3%C5%82%C4%87%20g%C4%99%C5%9Bl%C4%85%20ja%C5%BA%C5%84%20(a%20b)."
    + "%0A%0ADruga%20linia:%200.7%20xPkt,%20src/config.js:47.";
  const pasteTypes = (data) => p.evaluate((data) => {
    const dt = new DataTransfer();
    for (const [ty, v] of Object.entries(data)) dt.setData(ty, v);
    return $("#chat-input").dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  }, data);
  ok(await pasteTypes({ "text/plain": SHORT, "text/uri-list": IOS }) === false
    && await p.$eval("#chat-input", (e) => e.value) === SHORT, "plain + encoded uri-list → plain text in the box");
  ok(await p.evaluate((sid) => getDraft(sid), SID) === SHORT, "plain text in the draft");
  await p.fill("#chat-input", "");
  ok(await pasteTypes({ "text/plain": "https://example.com/a", "text/uri-list": "https://example.com/a" }) === true,
    "a real link (uri-list = plain) → left to the browser");
  ok(await pasteTypes({ "text/plain": "a few words" }) === true, "plain only → left to the browser");
  const LONG = "Backtest: " + LOG;
  await pasteTypes({ "text/plain": LONG, "text/uri-list": encodeURI(LONG).replace(/^[^:]*/, (s) => s.toLowerCase()) });
  await p.click("#c-images .c-paste");
  ok(await p.$eval(".text-view", (e) => e.textContent) === LONG, "long plain + uri-list → chip with the plain text");
  await p.evaluate(() => closeSheet());

  await b.close();
  console.log(fails ? `\n${fails} FAILED` : "\nOK");
  process.exit(fails ? 1 : 0);
})();
