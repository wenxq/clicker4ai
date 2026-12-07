// Back-navigation smoke test (Playwright, global install via NODE_PATH, so CommonJS).
// Needs the test server on 127.0.0.1:8781 with its own C4AI_DATA_DIR and a
// pairing code from `pair --no-qr --all-roots --no-passkey --files` (same data dir):
//   NODE_PATH=$HOME/.npm-global/lib/node_modules node scripts/nav_test.js <code>
// ‹ undoes the last step: checks ‹, the edge swipe (history.back), Tabs, lists,
// a deleted previous session, reload, a fresh start and a start at an
// erased session. Sessions are fakes
// injected in the page; nothing reaches claude.
const { chromium, devices } = require("playwright");
const path = require("path");
const CODE = process.argv[2];
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

(async () => {
  const b = await chromium.launch();
  // English UI whatever the host locale: the checks match English texts
  const ctx = await b.newContext({ ...devices["iPhone 13"], locale: "en-US" });
  const P = path.resolve(__dirname, "..");   // this repo, used only as a fake session path
  // The server knows none of the fakes: their refused attach is dropped,
  // and a start at the address of a session it does not list goes home,
  // so once "navtest_fakes" is set the fakes ride in its `state` answer.
  await ctx.addInitScript((P) => {
    const Base = window.WebSocket;
    window.WebSocket = class extends Base {
      set onmessage(f) {
        super.onmessage = !f ? f : (e) => {
          let msg; try { msg = JSON.parse(e.data); } catch { return f(e); }
          // their attach is refused (no_session), which would send the
          // open fake chat home
          if (msg.type === "error" && msg.code === "no_session"
              && String(msg.ref).startsWith("0000feed:fake")) return;
          if (!localStorage.getItem("navtest_fakes")) return f(e);
          const r = msg.type === "rpc_result" && msg.ok && msg.result;
          if (!r || !Array.isArray(r.sessions) || !("defaults" in r)) return f(e);
          for (const sid of ["0000feed:fakeA", "0000feed:fakeB", "0000feed:fakeC"])
            if (!r.sessions.some((s) => s.sid === sid))
              r.sessions.push({ sid, title: sid, cwd: P, project: "clicker4ai", state: "detached" });
          return f({ data: JSON.stringify(msg) });
        };
      }
      get onmessage() { return super.onmessage; }
    };
  }, path.resolve(__dirname, ".."));
  const p = await ctx.newPage();
  p.on("pageerror", (e) => ok(false, "pageerror " + e.message));
  await p.goto("about:blank");
  await p.goto("http://127.0.0.1:8781/#login=" + CODE);
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });
  await p.evaluate((P) => {
    for (const sid of ["0000feed:fakeA", "0000feed:fakeB", "0000feed:fakeC"])
      S.sessions.push({ sid, title: sid, cwd: P, project: "clicker4ai", state: "detached" });
  }, P);
  const st = async () => { await p.waitForTimeout(350); return p.evaluate(() => location.hash + " d=" + S.depth); };
  const run = (js, a) => p.evaluate(js, a);
  const expect = async (want, m) => { const got = await st(); ok(got === want, m + " → " + got); };

  const PH = `#/project?${encodeURIComponent(P)}`;
  const inject = () => run(() => { for (const sid of ["0000feed:fakeA", "0000feed:fakeB", "0000feed:fakeC"])
    if (!S.sessions.some((s) => s.sid === sid)) S.sessions.push({ sid, title: sid, cwd: "", project: "", state: "detached" }); });

  // 1. project → session → ‹ → project → ‹ → session; swipe the same
  await run(() => nav({ name: "projects" }));
  await expect("#/projects d=1", "Home → Projects");
  await run((P) => nav({ name: "project", path: P }), P);
  await expect(PH + " d=1", "Projects → project (only one kept under)");
  await run(() => openChat("0000feed:fakeA"));
  await expect("#/chat/0000feed:fakeA d=1", "project → A");
  ok(await run(() => { const k = [...document.querySelector("#topbar").children];
    return k[0].classList.contains("menu") && k[1].textContent === "‹"; }), "❯ first, ‹ second");
  await run(() => goBack());
  await expect(PH + " d=1", "‹ from A → project");
  await run(() => goBack());
  await expect("#/chat/0000feed:fakeA d=1", "‹ again → A");
  await run(() => history.back());
  await expect(PH + " d=1", "swipe from A → project");
  await run(() => history.back());
  await expect("#/chat/0000feed:fakeA d=1", "swipe again → A");

  // 1b. /files from a chat sits on top of it: back closes it without the
  // swap, so the chat's way back (the project) stays; forward is a no-op
  // the fakes live on node 0000feed, not the test server's local one: &n=
  const FH = `#/files?${encodeURIComponent(P)}&n=0000feed`;
  await run(() => openFiles("0000feed:fakeA"));
  await expect(FH + " d=2", "/files from A on top of it");
  await run(() => goBack());
  await expect("#/chat/0000feed:fakeA d=1", "‹ from /files → A");
  await run(() => history.forward());
  await expect("#/chat/0000feed:fakeA d=1", "forward onto the closed /files → stays on A");
  await run(() => openFiles("0000feed:fakeA"));
  await p.keyboard.press("Escape");
  await expect("#/chat/0000feed:fakeA d=1", "Esc on /files → A");
  await run(() => goBack());
  await expect(PH + " d=1", "‹ from A → project, not /files");
  await run(() => goBack());
  await expect("#/chat/0000feed:fakeA d=1", "‹ again → A");
  await run(() => openFiles("0000feed:fakeA"));
  await run(() => nav({ name: "tabs" }));
  await expect("#/tabs d=1", "/files → Tabs keeps /files under");
  await run(() => goBack());
  await expect(FH + " d=1", "‹ from Tabs → /files (an ordinary screen now)");
  // back to project → A for what follows
  await run((P) => nav({ name: "project", path: P }), P);
  await run(() => openChat("0000feed:fakeA"));
  await expect("#/chat/0000feed:fakeA d=1", "project → A again");

  // 2. chat ↔ True View is one screen
  await run(() => nav({ name: "term", sid: "0000feed:fakeA" }));
  await expect("#/term/0000feed:fakeA d=1", "A → True View replaces");
  await run(() => openChat("0000feed:fakeA"));
  await run(() => goBack());
  await expect(PH + " d=1", "‹ after TV round trip → project");
  await run(() => goBack());

  // 3. session → Tabs → other session → ‹ → Tabs → ‹ → other session
  await run(() => nav({ name: "tabs" }));
  await expect("#/tabs d=1", "A → Tabs");
  await run(() => openChat("0000feed:fakeB"));
  await expect("#/chat/0000feed:fakeB d=1", "Tabs → B");
  await run(() => goBack());
  await expect("#/tabs d=1", "‹ from B → Tabs");
  await run(() => goBack());
  await expect("#/chat/0000feed:fakeB d=1", "‹ from Tabs → B");

  // 4. list: no ‹ icon, swipe returns to the session
  await run(() => document.querySelector("#topbar .menu").click());
  await p.click(".drawer .nav-item:has-text('Skills')");
  await expect("#/skills d=1", "B → menu → Skills");
  ok(await run(() => ![...document.querySelector("#topbar").children].some((b) => b.textContent === "‹")), "no ‹ on a list");
  await run(() => history.back());
  await expect("#/chat/0000feed:fakeB d=1", "swipe on Skills → B");

  // 5. previous screen deleted → Sessions
  await run(() => openChat("0000feed:fakeC"));
  await run(() => nav({ name: "tabs" }));
  await run(() => { S.sessions = S.sessions.filter((s) => s.sid !== "0000feed:fakeC"); });
  await run(() => goBack());
  await expect("#/sessions d=1", "‹ into deleted C → Sessions");
  await inject();

  // 6. reload keeps the pair
  await run((P) => nav({ name: "project", path: P }), P);
  await run(() => openChat("0000feed:fakeA"));
  await st();   // let the rewind finish before reloading
  await run(() => localStorage.setItem("navtest_fakes", "1"));
  await p.reload();
  await p.waitForSelector("#topbar .menu", { timeout: 15000 });
  await inject();
  await expect("#/chat/0000feed:fakeA d=1", "after reload");
  await run(() => goBack());
  await expect(PH + " d=1", "‹ after reload → project");

  // 7. first screen of a fresh start: ‹ → Home, ‹ again → back
  const p2 = await ctx.newPage();
  p2.on("pageerror", (e) => ok(false, "pageerror(2) " + e.message));
  await p2.goto("http://127.0.0.1:8781/#/chat/0000feed:fakeA");
  await p2.waitForSelector("#topbar .menu", { timeout: 15000 });
  await p2.evaluate(() => S.sessions.push({ sid: "0000feed:fakeA", title: "0000feed:fakeA", cwd: "", project: "", state: "detached" }));
  const st2 = async () => { await p2.waitForTimeout(350); return p2.evaluate(() => location.hash + " d=" + S.depth); };
  ok((await st2()) === "#/chat/0000feed:fakeA d=0", "fresh start at A, d=0");
  await p2.evaluate(() => goBack());
  let g = await st2(); ok(g === "#/home d=1", "‹ with nothing behind → Home: " + g);
  await p2.evaluate(() => goBack());
  g = await st2(); ok(g === "#/chat/0000feed:fakeA d=1", "‹ from Home → A: " + g);

  // 8. a window restored at the address of a session erased meanwhile
  //    (macOS reopening the web app): home, without a red toast
  await p2.evaluate(() => localStorage.removeItem("navtest_fakes"));
  const p3 = await ctx.newPage();
  p3.on("pageerror", (e) => ok(false, "pageerror(3) " + e.message));
  await p3.goto("http://127.0.0.1:8781/#/chat/0000feed:gone");
  await p3.waitForSelector("#topbar .menu", { timeout: 15000 });
  await p3.waitForTimeout(1500);
  const h3 = await p3.evaluate(() => location.hash + " " + S.view.name);
  ok(h3 === "#/home home", "start at an erased chat → Home: " + h3);
  const toasts = await p3.evaluate(() => [...document.querySelectorAll("#toast-root .toast.error")].map((n) => n.textContent));
  ok(toasts.length === 0, "no error toast: " + JSON.stringify(toasts));

  await b.close();
  console.log(fails ? `${fails} FAILED` : "ALL PASS");
  process.exit(fails ? 1 : 0);
})();
