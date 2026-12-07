// Moving folders and the trash in the app (Playwright, global install via
// NODE_PATH, so CommonJS). Needs the test server with its own C4AI_DATA_DIR
// and "public_url": "http://localhost:8781" (passkeys work on localhost), and
// a pairing code from the CLI with the same data dir:
//   pair --no-qr --all-roots --no-passkey --manage-projects  (the grant needs every folder)
// with "allowed_roots": [<playground>] in that config.json, so "every folder"
// is the playground and Browse folders… starts there (the rest of e2e_test/ is not allowed)
//   NODE_PATH=$HOME/.npm-global/lib/node_modules timeout -s KILL 180 node scripts/projects_ui_test.js <code> <playground>
// The test makes its folders (ui-*) in <playground> and removes them at the
// end. A virtual authenticator (CDP) registers the passkey and confirms each
// action. Nothing reaches claude.
const { chromium, devices } = require("playwright");
const fs = require("fs");
const path = require("path");
const CODE = process.argv[2];
const PG = process.argv[3];
const BASE = "http://localhost:8781";
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

const A = path.join(PG, "ui-a"), B = path.join(PG, "ui-b");
const T = path.join(PG, "ui-t"), INNER = path.join(T, "inner");

function setup() {
  cleanup();
  fs.mkdirSync(A, { recursive: true });
  fs.writeFileSync(path.join(A, "CLAUDE.md"), "# ui-a\n");
  fs.writeFileSync(path.join(A, "notes.txt"), "hello\n");
  fs.mkdirSync(path.join(INNER, ".git"), { recursive: true });
}
function cleanup() {
  for (const d of [A, B, T]) fs.rmSync(d, { recursive: true, force: true });
}

(async () => {
  setup();
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices["iPhone 13"], locale: "en-US" });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => ok(false, "pageerror " + e.message));
  const cdp = await ctx.newCDPSession(p);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", { options: {
    protocol: "ctap2", transport: "internal", hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });

  await p.goto("about:blank");
  await p.goto(BASE + "/#login=" + CODE);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });
  await p.evaluate(() => passkeyRegister("ui test"));
  ok(true, "passkey registered");

  const sheetText = () => p.$eval("#sheet-root", (e) => e.textContent).catch(() => "");
  const toasts = () => p.$$eval("#toast-root .toast", (els) => els.map((e) => e.textContent));
  const waitToast = async (part) => {
    for (let i = 0; i < 50; i++) {
      if ((await toasts()).some((t) => t.includes(part))) return true;
      await p.waitForTimeout(100);
    }
    return false;
  };
  const openProject = async (dir) => {
    await p.evaluate((dir) => nav({ name: "project", path: dir }), dir);
    await p.waitForSelector("text=Manage folder", { timeout: 10000 });
  };
  const clickSheet = (label) => p.click(`#sheet-root button:has-text("${label}")`);

  // 1. the project screen offers the three actions
  await openProject(A);
  await p.click("text=Manage folder");
  let st = await sheetText();
  ok(st.includes("Move or rename") && st.includes("Move to the trash") && st.includes("Clear Claude's data"),
    "⋯ Manage folder: move, trash, clear");

  // 2. to the trash: summary, the name typed out, then gone from disk
  await clickSheet("Move to the trash");
  await p.waitForSelector("#sheet-root input");
  st = await sheetText();
  ok(st.includes("in 2 files") && st.includes("0 Claude transcripts") && st.includes("30 days"),
    "summary: size, transcripts, 30 days");
  const okBtn = 'button.btn.danger:has-text("Move to the trash")';
  ok(await p.$eval(okBtn, (e) => e.disabled), "button off before the name");
  await p.fill("#sheet-root input", "ui-");
  ok(await p.$eval(okBtn, (e) => e.disabled), "button off for a wrong name");
  await p.fill("#sheet-root input", "ui-a");
  ok(!(await p.$eval(okBtn, (e) => e.disabled)), "button on for the right name");
  await p.click(okBtn);
  ok(await waitToast("ui-a is in the trash"), "toast: in the trash");
  ok(!fs.existsSync(A), "ui-a gone from its place");
  await p.waitForFunction(() => S.view?.name === "projects", null, { timeout: 5000 }).catch(() => {});
  ok(await p.evaluate(() => S.view?.name === "projects"), "back on the project list");

  // 3. the Trash screen lists it and restores it
  await p.evaluate(() => openDrawer());
  ok(await p.$$eval(".nav-item", (els) => els.some((e) => e.textContent.includes("Trash"))), "Trash in the menu");
  await p.evaluate(() => { closeDrawer(); nav({ name: "trash" }); });
  await p.waitForSelector("#view .item-list >> text=ui-a", { timeout: 10000 });
  ok((await p.$eval("#view", (e) => e.textContent)).includes("until"), "entry shows until when");
  await p.click("#view .item-list >> text=ui-a");
  await clickSheet("Restore");
  ok(await waitToast("ui-a restored"), "toast: restored");
  ok(fs.existsSync(path.join(A, "CLAUDE.md")), "ui-a back with its files");
  await p.waitForSelector("text=The trash is empty.", { timeout: 5000 }).catch(() => {});
  ok((await p.$eval("#view", (e) => e.textContent)).includes("The trash is empty."), "trash empty again");

  // 4. rename: a bare name, then the project screen at the new place
  await openProject(A);
  await p.click("text=Manage folder");
  await clickSheet("Move or rename");
  await p.waitForSelector("#sheet-root input");
  await p.fill("#sheet-root input", "ui-b");
  await clickSheet("OK");
  await p.waitForSelector("#sheet-root >> text=→", { timeout: 10000 });
  st = await sheetText();
  ok(st.includes("ui-a → ") && st.includes("ui-b"), "confirmation shows from → to");
  await clickSheet("Move");
  ok(await waitToast("Moved to"), "toast: moved");
  ok(fs.existsSync(path.join(B, "CLAUDE.md")) && !fs.existsSync(A), "folder renamed on disk");
  await p.waitForFunction((b) => S.view?.name === "project" && S.view.path === b, B, { timeout: 5000 }).catch(() => {});
  ok(await p.evaluate((b) => S.view?.path === b, B), "project screen at the new path");

  // 5. a folder with a project inside cannot go
  await openProject(T);
  await p.click("text=Manage folder");
  await clickSheet("Move to the trash");
  await p.waitForSelector("#sheet-root >> text=Not possible now", { timeout: 10000 });
  st = await sheetText();
  ok(st.includes("It holds 1 project") && st.includes("inner"), "blocked: a project inside, named");
  await clickSheet("OK");
  ok(fs.existsSync(INNER), "nothing moved");

  // 6. clear only Claude's data: the folder stays
  await openProject(B);
  await p.click("text=Manage folder");
  await clickSheet("Clear Claude's data");
  await p.waitForSelector('#sheet-root button.btn.danger:has-text("Clear")');
  await p.click('#sheet-root button.btn.danger:has-text("Clear")');
  ok(await waitToast("Claude's data for ui-b is in the trash"), "toast: data cleared");
  ok(fs.existsSync(path.join(B, "CLAUDE.md")), "files stay");

  // 7. the folder browser has Manage… too
  await p.evaluate((pg) => { nav({ name: "projects" }); }, PG);
  await p.waitForSelector("text=Browse folders…");
  await p.click("text=Browse folders…");
  await p.waitForSelector("#sheet-root >> text=ui-b", { timeout: 10000 });
  await p.click("#sheet-root >> text=ui-b");
  await p.waitForSelector('#sheet-root button:has-text("Manage…")', { timeout: 5000 }).catch(() => {});
  ok(!!(await p.$('#sheet-root button:has-text("Manage…")')), "browse: Manage… on a folder");

  // 8. Polish: the same screen translated
  // (setLang reloads the page)
  await Promise.all([p.waitForNavigation(), p.evaluate(() => { closeSheet(); setLang("pl"); })]);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });
  await p.evaluate((dir) => nav({ name: "project", path: dir }), B);
  await p.waitForSelector("text=Zarządzaj folderem", { timeout: 10000 }).catch(() => {});
  ok((await p.$eval("#view", (e) => e.textContent)).includes("Zarządzaj folderem"), "Polish: Zarządzaj folderem");

  await b.close();
  cleanup();
  console.log(fails ? `\n${fails} FAILED` : "\nall ok");
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.error(e); cleanup(); process.exit(1); });
