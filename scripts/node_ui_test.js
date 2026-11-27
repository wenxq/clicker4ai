// The app with a remote node (Playwright, global install via NODE_PATH, so
// CommonJS). Needs the test server on 127.0.0.1:8781 (own C4AI_DATA_DIR) and
// a node joined to it from its own data dir, with "locks": ["terminal"] and
// allowed_roots .scratch/e2e-playground/nodeside:
//   NODE_PATH=$HOME/.npm-global/lib/node_modules timeout -s KILL 300 \
//     node scripts/node_ui_test.js <code> <node data dir> <drain node data dir>
// <code> from `pair --no-qr --all-roots --no-passkey --files --terminal`.
// The test starts and stops the node itself (`node run`), so the app sees it
// come, go and come back. It creates one session on the node (its `claude`
// starts, no message is sent) and deletes it at the end.
// The drain node (same allowed_roots, no locks, joined as well) runs a copy of
// the package with one changed comment, patched as busy_code in
// node_update_test.py: busy while DRAIN_DIR/busy exists, and while
// DRAIN_DIR/hold exists it tells the hub its stamp (served, no update), so a
// True View can start there before the drain; removing hold makes it connect
// again with its own stamp, take the hub's code and drain. Two sessions there:
// A with a True View (its `claude` TUI starts, nothing is typed), B with a
// message the draining node refuses. Copy in .scratch/c4ai-node_ui-old.
const { chromium, devices } = require("playwright");
const { spawn } = require("child_process");
const path = require("path");
const fs = require("fs");
const [CODE, NODE_DIR, DRAIN_DIR] = process.argv.slice(2).map((x, i) => i ? path.resolve(x) : x);
const ROOT = path.resolve(__dirname, "..");
const NODE_ROOT = path.join(ROOT, ".scratch", "e2e-playground", "nodeside");
const OLD = path.join(ROOT, ".scratch", "c4ai-node_ui-old");
let fails = 0;
const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };

let proc = null;
function startNode() {
  const log = fs.openSync(path.join(NODE_DIR, "node.log"), "a");
  proc = spawn(path.join(ROOT, ".venv/bin/python"), ["-m", "clicker4ai", "node", "run"],
    { cwd: ROOT, env: { ...process.env, C4AI_DATA_DIR: NODE_DIR, PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", log, log] });
}
function stopNode() {
  if (!proc || proc.exitCode !== null) return Promise.resolve();
  return new Promise((res) => { proc.on("exit", res); proc.kill("SIGTERM"); });
}

// the drain node's old code (see the top)
function patch(file, old, add) {
  const f = path.join(OLD, "clicker4ai", file);
  const s = fs.readFileSync(f, "utf8");
  if (s.split(old).length !== 2) throw new Error(`${file}: patch point not found once`);
  fs.writeFileSync(f, s.replace(old, add(old)));
}
function oldCode() {
  fs.rmSync(OLD, { recursive: true, force: true });
  fs.cpSync(path.join(ROOT, "clicker4ai"), path.join(OLD, "clicker4ai"), { recursive: true,
    filter: (src) => !["__pycache__", "web"].includes(path.basename(src)) });
  fs.appendFileSync(path.join(OLD, "clicker4ai", "xfer.py"), "\n# an older node\n");
  patch("node.py", "    def busy(self) -> int:\n", (h) => h
    + "        import os, pathlib\n"
    + "        if (pathlib.Path(os.environ['C4AI_DATA_DIR']) / 'busy').exists():\n"
    + "            return 1\n");
  patch("node_client.py", "    async with await _open(base) as ws:\n"
    + "        ch, answer = await channel.initiate(priv, hub_key, hello, *_frames(ws))\n", (h) => ""
    + "    hold = DATA_DIR / 'hold'\n"
    + "    if hold.exists():\n"
    + "        hello = {**hello, 'stamp': hold.read_text().strip()}\n" + h);
  patch("node_client.py", "        s = _Session(service, ch, base)\n        await s.run()\n", () => ""
    + "        s = _Session(service, ch, base)\n"
    + "        async def unhold():\n"
    + "            while hold.exists():\n"
    + "                await asyncio.sleep(0.3)\n"
    + "            await ws.close()\n"
    + "        watch = asyncio.create_task(unhold()) if hold.exists() else None\n"
    + "        try:\n"
    + "            await s.run()\n"
    + "        finally:\n"
    + "            if watch:\n"
    + "                watch.cancel()\n");
}
let drainProc = null;
function startDrainNode() {
  const log = fs.openSync(path.join(DRAIN_DIR, "node.log"), "a");
  const env = { ...process.env, C4AI_DATA_DIR: DRAIN_DIR, PYTHONUNBUFFERED: "1", PYTHONPATH: OLD };
  // cwd outside the repo: `python -m` would take ./clicker4ai first
  drainProc = spawn(path.join(ROOT, ".venv/bin/python"), ["-m", "clicker4ai", "node", "run"],
    { cwd: DRAIN_DIR, env, stdio: ["ignore", log, log] });
}
function stopDrainNode() {
  if (!drainProc || drainProc.exitCode !== null) return Promise.resolve();
  return new Promise((res) => { drainProc.on("exit", res); drainProc.kill("SIGTERM"); });
}

(async () => {
  const nodeId = JSON.parse(fs.readFileSync(path.join(NODE_DIR, "node.json"))).node_id;
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices["iPhone 13"], locale: "en-US" });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => ok(false, "pageerror " + e.message));
  p.on("framenavigated", (f) => { if (f === p.mainFrame()) console.log("     nav " + f.url()); });
  const run = (js, a) => p.evaluate(js, a);
  const until = async (fn, a, what, ms = 20000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { if (await run(fn, a)) return true; await p.waitForTimeout(200); }
    ok(false, "timed out: " + what);
    return false;
  };
  // the same on this side (files of the drain node)
  const untilHere = async (fn, what, ms = 20000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { if (fn()) return true; await p.waitForTimeout(200); }
    ok(false, "timed out: " + what);
    return false;
  };
  const overlayText = () => run(() => $("#term-overlay")?.textContent || "");
  let sid = null;
  const drainSids = [];
  try {
    startNode();
    await p.goto("about:blank");
    await p.goto("http://127.0.0.1:8781/#login=" + CODE);
    await p.waitForSelector("#topbar .menu", { timeout: 15000 });
    await until((id) => (S.nodes || []).some((n) => n.id === id && n.status === "online"),
      nodeId, "the node online in the app", 30000);
    ok(true, "the remote node listed online");

    // ---- home: a node switch over the projects; browse on the node
    await run(() => nav({ name: "home" }));
    await p.waitForTimeout(400);
    // the hub's own node, this one and the drain node (offline until its phase)
    ok(await run(() => document.querySelectorAll(".node-switch button").length === 3),
      "home: a switch with every node");
    // a loaded library list keeps the switch (it was drawn only while loading)
    await run(() => nav({ name: "skills" }));
    await until(() => S.view?.name === "skills" && !!document.querySelector("#view .search-input"),
      null, "the skills list loaded");
    ok(await run(() => document.querySelectorAll("#view .node-switch button").length === 3),
      "skills: the switch stays once the list is loaded");
    await run((id) => { setFolderNode(id); nav({ name: "projects" }); }, nodeId);
    await p.waitForTimeout(600);
    await run(() => [...document.querySelectorAll(".item, button")]
      .find((x) => x.textContent.includes("Browse"))?.click());
    await until(() => document.querySelector(".sheet-title")?.textContent.includes("nodeside"),
      null, "browse sheet on the node's folder");
    ok(true, "browse shows the node's own folder");
    await run(() => closeSheet());

    // ---- project pins belong to a node: paths outside any recent list, so
    // only the pins put them on a list
    const listText = async (id, view) => {
      // one nav at most: two in a row race in the app's history stack
      await run((a) => {
        setFolderNode(a.id);
        if (S.view?.name !== a.view) nav({ name: a.view });
        else if (a.view === "home") renderHome(); else renderProjects();
      }, { id, view });
      if (!await until((v) => S.view?.name === v && !/Loading/i.test($("#view").textContent),
        view, `${view} list loaded`)) {
        console.log("     view: " + JSON.stringify(await run(() => [S.view, folderNode(), $("#view").textContent.slice(0, 200)])));
      }
      await p.waitForTimeout(300);
      return run(() => $("#view").textContent);
    };
    const local = await run(() => S.localNode);
    // a plain path from before: the server's hello on a reload migrates it
    await run(() => localStorage.setItem("c4ai_project_pins", JSON.stringify(["/pin-test/legacy"])));
    await p.reload();
    await p.waitForSelector("#topbar .menu", { timeout: 15000 });
    await until((id) => S.localNode && nodeUp(id), nodeId, "back after the reload", 30000);
    ok(await run((n) => localStorage.getItem("c4ai_project_pins") === JSON.stringify([n + ":/pin-test/legacy"]), local),
      "pins: a plain path from before goes to the local node");
    await run((a) => { toggleProjectPin("/pin-test/here", a.local); toggleProjectPin("/pin-test/there", a.node); },
      { local, node: nodeId });
    let txt = await listText(local, "projects");
    ok(txt.includes("/pin-test/here") && txt.includes("/pin-test/legacy") && !txt.includes("/pin-test/there"),
      "pins: the local node's list shows its own pins only");
    txt = await listText(nodeId, "projects");
    ok(txt.includes("/pin-test/there") && !txt.includes("/pin-test/here") && !txt.includes("/pin-test/legacy"),
      "pins: the node's list shows its own pins only");
    txt = await listText(nodeId, "home");
    ok(txt.includes("/pin-test/there") && !txt.includes("/pin-test/here"), "pins: home too");
    // the same path pinned on one node only
    await run((n) => toggleProjectPin("/pin-test/there", n), local);
    await run((n) => toggleProjectPin("/pin-test/there", n), nodeId);
    ok(await run((a) => loadProjectPins(a.local).includes("/pin-test/there")
      && !loadProjectPins(a.node).includes("/pin-test/there"), { local, node: nodeId }),
      "pins: one path, pinned on one node and unpinned on the other");
    await run(() => localStorage.removeItem("c4ai_project_pins"));

    // ---- a session on the node: its name on the card and in the chat
    await run((a) => T.rpc("trust.add", { node: a.id, cwd: a.cwd }), { id: nodeId, cwd: NODE_ROOT });
    sid = (await run((a) => T.rpc("sessions.create", { node: a.id, cwd: a.cwd }),
      { id: nodeId, cwd: NODE_ROOT })).sid;
    ok(sid.startsWith(nodeId + ":"), "session created on the node: " + sid);
    await run(() => nav({ name: "sessions" }));
    await until((s) => document.querySelector(`.s-card[data-sid="${s}"]`), sid, "its card");
    const name = await run((id) => nodeName(id), nodeId);
    ok(await run((a) => document.querySelector(`.s-card[data-sid="${a.s}"] .proj`).textContent
      .includes(a.name), { s: sid, name }), "card names the node: " + name);
    await run((s) => openChat(s), sid);
    await p.waitForTimeout(500);
    ok(await run((n) => $("#hdr-sub").textContent.includes(n), name), "chat header names the node");
    ok(await run(() => !$("#hdr-tv")), "True View hidden: the node's owner locked it");
    ok(await run(() => canTerminalOn(S.localNode)), "…while this device may use it on the local node");

    // ---- Agent SDK "restart now" on the node, as its button arms it: the
    // hub's socket stays, so the node's own offline → online ends it
    await run((id) => { setFolderNode(id); sdkRestartingView(id); nav({ name: "sdk" }); }, nodeId);
    await p.waitForTimeout(300);
    ok(await run(() => /Restarting/.test($("#view").textContent)
      && document.querySelectorAll("#view .node-switch button").length === 3),
      "sdk: restarting on the node, with the switch");
    await run((s) => openChat(s), sid);
    await p.waitForTimeout(500);

    // ---- the node goes away
    await stopNode();
    await until((id) => !nodeUp(id), nodeId, "the app told the node is offline");
    await p.waitForTimeout(300);
    ok(await run(() => !$("#node-bar").classList.contains("hidden")
      && $("#chat-input").disabled && $("#send-btn").disabled), "chat: offline bar, nothing to send");
    ok(await run(() => /offline/.test($("#node-bar").textContent)), "the bar says offline");
    await run(() => nav({ name: "sessions" }));
    await p.waitForTimeout(400);
    ok(await run((s) => document.querySelector(`.s-card[data-sid="${s}"]`)?.classList.contains("node-off"), sid),
      "its card stays, greyed");
    ok(await run((s) => /offline/.test(document.querySelector(`.s-card[data-sid="${s}"] .proj`).textContent), sid),
      "the card says offline");
    await run(() => nav({ name: "search", q: "zzzz-nothing" }));
    await until(() => /Not searched/.test(document.body.textContent), null, "search names the missing node");
    ok(true, "search: results from the nodes online, the offline one named");
    await run(() => nav({ name: "home" }));
    await p.waitForTimeout(400);
    ok(await run(() => [...document.querySelectorAll(".node-switch button")]
      .some((x) => x.disabled && /offline/.test(x.textContent))), "home: the offline node greyed in the switch");

    // ---- and comes back
    startNode();
    await until((id) => nodeUp(id), nodeId, "the node back", 30000);
    ok(await run(() => S.sdkRestarting === null), "sdk: the node's restart ends when it is back");
    await run((s) => openChat(s), sid);
    await p.waitForTimeout(500);
    ok(await run(() => $("#node-bar").classList.contains("hidden") && !$("#chat-input").disabled),
      "back: the chat can send again");

    // ---- incognito: which node runs it
    await run(() => nav({ name: "home" }));
    await p.waitForTimeout(300);
    ok(await run(() => S.incognitoNodes.length === 2), "incognito allowed on both nodes");
    await run(() => { localStorage.removeItem("c4ai_incognito_node"); openIncognito(); });
    await p.waitForTimeout(300);
    const btns = await run(() => [...document.querySelectorAll(".sheet-body .a-buttons button, #sheet-root .a-buttons button")]
      .map((x) => x.textContent));
    ok(btns.includes(name), "incognito sheet offers the nodes: " + btns.join(" | "));
    await run(() => closeSheet());

    // ---- a node draining: new code waits for its busy sessions
    const drainId = JSON.parse(fs.readFileSync(path.join(DRAIN_DIR, "node.json"))).node_id;
    fs.rmSync(path.join(DRAIN_DIR, "code"), { recursive: true, force: true });   // a run before
    oldCode();
    const hubStamp = require("child_process").execFileSync(path.join(ROOT, ".venv/bin/python"),
      ["-c", "from clicker4ai import codeupdate; print(codeupdate.stamp())"],
      { cwd: ROOT, env: { ...process.env, C4AI_DATA_DIR: DRAIN_DIR } }).toString().trim();
    fs.writeFileSync(path.join(DRAIN_DIR, "hold"), hubStamp);
    fs.writeFileSync(path.join(DRAIN_DIR, "busy"), "");
    startDrainNode();
    await until((id) => nodeUp(id) && !nodeById(id).draining, drainId,
      "the drain node online, holding", 30000);
    for (const _ of [0, 1]) {
      await run((a) => T.rpc("trust.add", { node: a.id, cwd: a.cwd }), { id: drainId, cwd: NODE_ROOT });
      drainSids.push((await run((a) => T.rpc("sessions.create", { node: a.id, cwd: a.cwd }),
        { id: drainId, cwd: NODE_ROOT })).sid);
    }
    const [sa, sb] = drainSids;
    const dname = await run((id) => nodeName(id), drainId);
    await until((s) => S.sessions.some((x) => x.sid === s), sa, "session A listed");
    // a `claude` still starting refuses a terminal (term_attach._chat_busy)
    await run((s) => openChat(s), sa);
    await until((s) => S.status[s]?.state === "idle", sa, "A: its claude ready", 60000);
    await run((s) => openTrueView(s), sa);
    if (!await until(() => $("#term-overlay")?.classList.contains("hidden") && termUI.ws?.readyState === 1,
      null, "A: True View attached", 30000)) console.log("     overlay: " + await overlayText());
    await until((s) => S.sessions.find((x) => x.sid === s)?.terminal, sa,
      "A: its True View running", 15000);
    await run(() => openChat(S.view.sid));
    fs.rmSync(path.join(DRAIN_DIR, "hold"));
    await until((id) => nodeUp(id) && nodeById(id).draining, drainId,
      "the node back on its old code, draining", 60000);
    ok(fs.existsSync(path.join(DRAIN_DIR, "code", "current")),
      "the node took the hub's code and drains");
    ok(await run((s) => !!S.sessions.find((x) => x.sid === s)?.terminal, sa),
      "A: its True View kept running through the reconnect");

    await run((s) => openChat(s), sb);
    await p.waitForTimeout(500);
    const bar = await run(() => ({ shown: !$("#node-bar").classList.contains("hidden"),
      text: $("#node-bar").textContent }));
    const want = await run((n) => t("node.chat_draining", { name: n }), dname);
    ok(bar.shown && bar.text === want, "chat: the draining bar: " + bar.text);
    ok(!/\d:\d\d/.test(bar.text), "the bar names no time");
    ok(await run(() => !$("#chat-input").disabled && !$("#send-btn").disabled),
      "the chat box and send stay usable");
    const text = "drain test: this message is refused";
    await p.fill("#chat-input", text);
    await p.click("#send-btn");
    await until(() => [...document.querySelectorAll(".toast, #toast")]
      .some((x) => /restarts for an update/.test(x.textContent)), null, "the node_draining toast", 10000);
    ok(true, "send refused: node_draining");
    await until((v) => $("#chat-input").value === v, text, "the message back in the box", 5000);
    ok(true, "the refused message is back in the box");

    await run((s) => openTrueView(s), sb);
    await until(() => !$("#term-overlay")?.classList.contains("hidden")
      && /does not start while this node waits/.test($("#term-overlay").textContent),
      null, "B: True View refused", 15000);
    ok(await run((s) => !S.sessions.find((x) => x.sid === s)?.terminal, sb),
      "B: no new True View while draining");
    await run((s) => openTrueView(s), sa);
    if (!await until(() => $("#term-overlay")?.classList.contains("hidden") && termUI.ws?.readyState === 1,
      null, "A: True View joined", 15000)) console.log("     overlay: " + await overlayText());
    await p.waitForTimeout(1500);
    ok(await run(() => $("#term-overlay").classList.contains("hidden")),
      "A: the running True View joined while draining");

    // ending the terminal and the busy file ends the drain
    await run(() => { termUI.ending = true; termUI.ws.send('{"type":"kill"}'); });
    await until((s) => !S.sessions.find((x) => x.sid === s)?.terminal, sa, "A: True View ended");
    fs.rmSync(path.join(DRAIN_DIR, "busy"));
    await untilHere(() => fs.readFileSync(path.join(DRAIN_DIR, "node.log"), "utf8")
      .includes("sessions done"), "the drain over", 30000);
    await until((id) => nodeUp(id) && !nodeById(id).draining, drainId,
      "the node back on the hub's code", 60000);
    await run((s) => openChat(s), sb);
    await p.waitForTimeout(500);
    ok(await run(() => $("#node-bar").classList.contains("hidden")), "after the drain: no bar");
  } catch (e) {
    ok(false, "error " + (e.stack || e));
  } finally {
    if (sid) await run((s) => T.rpc("sessions.delete", { sid: s }).catch(() => {}), sid).catch(() => {});
    for (const s of drainSids) {
      await run((x) => T.rpc("sessions.delete", { sid: x }).catch(() => {}), s).catch(() => {});
    }
    await stopNode();
    await stopDrainNode();
    await b.close();
    // the node's session is a project of its own to `claude` (as _testdata.py)
    require("child_process").spawnSync("claude", ["purge", "-y", NODE_ROOT], { stdio: "ignore" });
  }
  console.log(fails ? `${fails} FAILED` : "ALL PASS");
  process.exit(fails ? 1 : 0);
})();
