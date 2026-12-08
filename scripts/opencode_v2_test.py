"""opencode 2.x adapter (clicker4ai/backends/opencode_v2.py), no server needed.

Requests go through httpx.MockTransport; events are the ones a live
opencode 2.4.3 sent (ids shortened). Checks that the adapter speaks the 2.x
routes with basic auth and hands the runner the 1.x shapes it reads.

    timeout -s KILL 60 .venv/bin/python scripts/opencode_v2_test.py
"""

import asyncio
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("opencode-v2")

import httpx  # noqa: E402

from clicker4ai.backends import opencode_v2 as v2  # noqa: E402

fails = 0


def check(cond, what: str) -> None:
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


SID, AMID, CALL = "ses_1", "msg_a1", "call_1"


def client(handler) -> v2.V2Client:
    c = v2.V2Client("http://127.0.0.1:1", "pw")
    c.http = httpx.AsyncClient(base_url="http://127.0.0.1:1",
                               auth=("opencode", "pw"),
                               transport=httpx.MockTransport(handler))
    return c


def session(sid="ses_1", directory="/work", title="t", **extra) -> dict:
    return {"id": sid, "projectID": "p", "cost": 0.5,
            "tokens": {"input": 10, "output": 5, "reasoning": 1,
                       "cache": {"read": 100, "write": 0}},
            "time": {"created": 1, "updated": 2}, "title": title,
            "model": {"id": "m", "providerID": "opencode"},
            "location": {"directory": directory}, **extra}


async def main() -> None:
    # ---------- pure conversions ----------
    s = v2.v1_session(session(parentID="ses_0"))
    check(s["directory"] == "/work" and s["parentID"] == "ses_0",
          "a 2.x session carries its directory and parent as 1.x did")
    check(s["tokens"]["total"] == 116, "tokens.total is the sum the context bar needs")
    check(s["model"] == {"id": "m", "providerID": "opencode"}, "the model keeps id and providerID")
    check(v2.v2_permissions([
        {"permission": "bash", "pattern": "*", "action": "ask"},
        {"permission": "write", "pattern": "*", "action": "ask"},
        {"permission": "edit", "pattern": "*", "action": "ask"},
        {"permission": "read", "pattern": "*", "action": "allow"}]) == [
        {"action": "shell", "resource": "*", "effect": "ask"},
        {"action": "edit", "resource": "*", "effect": "ask"},
        {"action": "read", "resource": "*", "effect": "allow"}],
        "1.x permission rules become 2.x rules, bash=shell, write/edit one action, order kept")

    msgs = v2.v1_messages([
        {"id": "msg_u", "type": "user", "text": "hi", "time": {"created": 1}},
        {"id": AMID, "type": "assistant", "time": {"created": 2, "completed": 3},
         "model": {"id": "m", "providerID": "opencode"}, "cost": 0,
         "tokens": {"input": 10, "output": 2, "reasoning": 0, "cache": {"read": 4, "write": 0}},
         "content": [
             {"type": "reasoning", "text": "think"},
             {"type": "tool", "id": CALL, "name": "shell",
              "state": {"status": "completed", "input": {"command": "ls"},
                        "content": [{"type": "text", "text": "a\nb"}]}},
             {"type": "text", "text": "done"}]},
        {"id": "msg_i", "type": "idle", "outcome": "succeeded", "time": {"created": 4}},
    ], SID)
    check([m["info"]["role"] for m in msgs] == ["user", "assistant"],
          "only user and assistant rows reach the chat")
    check(msgs[0]["parts"][0]["text"] == "hi", "the user's text is a text part")
    kinds = [p["type"] for p in msgs[1]["parts"]]
    check(kinds == ["reasoning", "tool", "text"], "assistant content keeps its order")
    tool = msgs[1]["parts"][1]
    check(tool["callID"] == CALL and tool["state"]["status"] == "completed"
          and tool["state"]["output"] == "a\nb" and tool["state"]["input"] == {"command": "ls"},
          "a finished tool call has its input and text output")
    check(msgs[1]["info"]["tokens"]["total"] == 16 and msgs[1]["info"]["time"]["completed"] == 3,
          "an assistant message has tokens.total and time.completed")

    # ---------- event translation (real 2.4.3 event shapes) ----------
    tr = v2.EventTranslator()

    def T(typ, **data):
        return tr.translate({"type": typ, "data": {"sessionID": SID, **data}})

    out = T("session.inbox.enqueued", inboxID="msg_u1",
            item={"type": "user", "payload": {"text": "hello"}, "delivery": "steer"})
    check([e["type"] for e in out] == ["message.updated", "message.part.updated"]
          and out[0]["properties"]["info"]["role"] == "user"
          and out[1]["properties"]["part"]["text"] == "hello",
          "an enqueued prompt is told as a user message, so its echo is not shown twice")
    check(T("session.execution.started")[0]["properties"]["status"] == {"type": "busy"},
          "execution.started is a busy status")
    check(T("session.execution.succeeded")[0]["type"] == "session.idle", "succeeded is idle")
    check(T("session.execution.interrupted")[0]["type"] == "session.idle", "interrupted is idle")
    err = T("session.execution.failed", error={"type": "provider.transport", "message": "boom"})
    check(err[0]["type"] == "session.error" and err[0]["properties"]["error"] == "boom",
          "a failed run is a session error with its message")
    d = T("session.text.delta", assistantMessageID=AMID, ordinal=0, delta="do")[0]["properties"]
    check(d["field"] == "text" and d["delta"] == "do" and d["partID"] == f"{AMID}:text:0",
          "a text delta names its part and field")
    t = T("session.text.ended", assistantMessageID=AMID, ordinal=0, text="done")[0]["properties"]["part"]
    check(t["type"] == "text" and t["text"] == "done" and t["time"]["end"],
          "text.ended is the final text part")
    r = T("session.reasoning.delta", assistantMessageID=AMID, ordinal=0, delta="hm")[0]["properties"]
    check(r["field"] == "reasoning", "a reasoning delta is a reasoning field")
    check(T("session.tool.input.started", assistantMessageID=AMID, id=CALL, name="shell") == [],
          "tool input.started only remembers the tool's name")
    called = T("session.tool.called", assistantMessageID=AMID, id=CALL,
               input={"command": "echo x"})[0]["properties"]["part"]
    check(called["tool"] == "shell" and called["state"]["status"] == "running"
          and called["state"]["input"] == {"command": "echo x"},
          "tool.called is a running tool with the remembered name")
    ok = T("session.tool.success", assistantMessageID=AMID, id=CALL,
           content=[{"type": "text", "text": "x\n"}])[0]["properties"]["part"]
    check(ok["state"]["status"] == "completed" and ok["state"]["output"] == "x\n",
          "tool.success carries the output text")
    bad = T("session.tool.failed", assistantMessageID=AMID, id=CALL,
            error={"type": "permission.rejected", "message": "no"})[0]["properties"]["part"]
    check(bad["state"]["status"] == "error" and bad["state"]["error"] == "no",
          "tool.failed is an error result with its message")
    T("session.step.started", assistantMessageID=AMID, model={"id": "m", "providerID": "opencode"})
    end = T("session.step.ended", assistantMessageID=AMID,
            tokens={"input": 100, "output": 5, "reasoning": 0, "cache": {"read": 50, "write": 0}})[0]["properties"]["info"]
    check(end["role"] == "assistant" and end["time"]["completed"] and end["tokens"]["total"] == 155
          and end["modelID"] == "m" and end["providerID"] == "opencode",
          "step.ended completes the message with tokens, model and provider")
    pa = T("permission.asked", id="per_1", action="shell", resources=["echo perm-ok"])[0]["properties"]
    check(pa["id"] == "per_1" and pa["permission"] == "shell" and pa["patterns"] == ["echo perm-ok"],
          "a permission request keeps its id, action and patterns")
    pr = T("permission.replied", requestID="per_1", reply="reject")[0]["properties"]
    check(pr["requestID"] == "per_1" and pr["reply"] == "reject", "a permission reply is passed on")
    check(T("session.viewed") == [] and T("project.updated") == [] and T("pty.created") == [],
          "unrelated 2.x events are dropped")
    check(tr.translate({"type": "server.connected", "data": {"stream": None}}) == [],
          "the stream's hello is dropped")

    form = {"id": "frm_1", "sessionID": SID, "title": "Pick", "fields": [
        {"key": "color", "title": "Color?", "type": "string",
         "options": [{"value": "r", "label": "Red"}, {"value": "g", "label": "Green"}]},
        {"key": "tags", "title": "Tags?", "type": "multiselect",
         "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]}]}
    q = tr.translate({"type": "form.created", "data": {"form": form}})[0]["properties"]
    check(q["id"] == "frm_1" and len(q["questions"]) == 2
          and q["questions"][0]["options"][0]["label"] == "Red"
          and q["questions"][1]["multiple"] is True,
          "a form becomes questions with options and multi-select")
    check(tr.form_answer("frm_1", [["Green"], ["A", "B"]]) == {"color": "g", "tags": ["a", "b"]},
          "the picked labels go back as the option values")
    check(tr.form_answer("frm_1", [["something else"], []]) == {"color": "something else", "tags": []},
          "free text stays as typed")

    # ---------- requests ----------
    calls: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        p, m, q = req.url.path, req.method, dict(req.url.params)
        if m == "POST" and p == "/api/session":
            return httpx.Response(200, json={"data": session("ses_new")})
        if m == "POST" and p.endswith("/fork"):
            return httpx.Response(200, json={"data": session("ses_fork")})
        if m == "GET" and p == "/api/session":
            if q.get("cursor") == "c2":
                return httpx.Response(200, json={"data": [session("s3")], "cursor": {"next": None}})
            n = int(q.get("limit", 0))
            rows = [session("s1"), session("s2")][:n]
            return httpx.Response(200, json={"data": rows, "cursor": {"next": "c2"}})
        if m == "GET" and p == "/api/model":
            return httpx.Response(200, json={"data": [
                {"providerID": "opencode", "modelID": "big", "name": "Big", "type": "chat",
                 "limit": {"context": 1000}},
                {"providerID": "opencode", "modelID": "pic", "name": "Pic", "type": "image"}]})
        if m == "GET" and p == "/api/command":
            return httpx.Response(200, json={"data": [{"name": "init", "description": "d"}]})
        if m == "GET" and p.endswith("/message"):
            return httpx.Response(200, json={"data": [
                {"id": "msg_i", "type": "idle", "time": {"created": 3}},
                {"id": AMID, "type": "assistant", "time": {"created": 2}, "content": [],
                 "tokens": {"input": 1, "output": 1}}], "cursor": {}})
        return httpx.Response(204)

    c = client(handler)
    info = await c.create_session("/work", "T", "opencode/big", "default")
    body = json.loads(calls[-1].content)
    check(calls[-1].url.path == "/api/session" and body["location"] == {"directory": "/work"}
          and body["model"] == {"providerID": "opencode", "id": "big"}
          and body["permissions"] and info["id"] == "ses_new",
          "create_session posts location, model and 2.x permission rules")
    check(calls[-1].headers["authorization"] == "Basic " + base64.b64encode(b"opencode:pw").decode(),
          "every request carries basic auth")

    await c.prompt("ses_new", "/work", "hi", [{"source": {"media_type": "image/png", "data": "QUJD"}}],
                   "opencode/big", "default", "msg_x")
    pb = json.loads(calls[-1].content)
    check(calls[-1].url.path == "/api/session/ses_new/prompt" and pb["id"] == "msg_x"
          and pb["text"] == "hi" and pb["files"] == [{"uri": "data:image/png;base64,QUJD", "name": "image"}],
          "prompt keeps the client's message id and sends images as data uris")
    n = len(calls)
    await c.prompt("ses_new", "/work", "again", [], "opencode/big", "default", "msg_y")
    check(len(calls) == n + 1, "the model and agent are not re-sent while unchanged")
    await c.prompt("ses_new", "/work", "plan", [], "opencode/big", "plan", "msg_z")
    paths = [x.url.path for x in calls[n + 1:]]
    check(paths == ["/api/session/ses_new/agent", "/api/session/ses_new/prompt"],
          "a mode change sets the agent before the prompt")

    await c.abort("ses_new", "/work")
    check(calls[-1].url.path == "/api/session/ses_new/interrupt", "abort is interrupt")
    c.tr.req_session["per_1"] = "ses_new"
    await c.permission_reply("per_1", "/work", "always", "ok")
    check(calls[-1].url.path == "/api/session/ses_new/permission/per_1/reply"
          and json.loads(calls[-1].content) == {"decision": "always", "message": "ok"},
          "a permission reply goes to its session with the decision")
    c.tr.req_session["frm_1"] = "ses_new"
    c.tr.forms["frm_1"] = form["fields"]
    await c.question_reply("frm_1", "/work", [["Red"], ["B"]])
    check(calls[-1].url.path == "/api/session/ses_new/form/frm_1/reply"
          and json.loads(calls[-1].content) == {"answer": {"color": "r", "tags": ["b"]}},
          "a question reply is a form answer")
    try:
        await c.permission_reply("per_unknown", "/work", "once")
        check(False, "a reply to an unknown request is refused")
    except RuntimeError:
        check(True, "a reply to an unknown request is refused")

    await c.revert_stage("ses_new", "/work", "msg_u")
    check(json.loads(calls[-1].content) == {"messageID": "msg_u", "files": False}, "revert stage body")
    await c.revert_clear("ses_new", "/work")
    check(calls[-1].method == "DELETE" and calls[-1].url.path == "/api/session/ses_new/revert",
          "revert clear is DELETE .../revert")
    await c.fork("ses_new", "/work", "msg_u")
    check(json.loads(calls[-1].content) == {"before": "msg_u"}, "fork says where to fork before")

    rows = await c.sessions("/work", 3, 0)
    check([r["id"] for r in rows] == ["s1", "s2", "s3"], "a list follows the cursor to fill the page")
    rows = await c.sessions("/work", 1, 2)
    check([r["id"] for r in rows] == ["s3"], "an offset skips rows by reading and dropping pages")

    prov = await c.providers("/work")
    check(prov == {"providers": [{"id": "opencode", "models": {
        "big": {"name": "Big", "limit": {"context": 1000}}}}]},
        "providers lists chat models only, with their context window")
    check(calls[-1].headers["x-opencode-directory"] == "/work", "models are asked for in the chat's directory")
    cmds = await c.commands("/tmp/目录")
    check(calls[-1].headers["x-opencode-directory"] == "/tmp/%E7%9B%AE%E5%BD%95",
          "a non-latin directory goes in the header percent-encoded")
    check(cmds[0]["name"] == "init", "commands keep their names")
    last = await c.messages("ses_new", "/work", limit=2)
    check([m["info"]["role"] for m in last] == ["assistant"], "messages(limit) are oldest first, idle rows dropped")
    check(calls[-1].url.params.get("order") == "desc", "the newest page is read for a limit")

    await c.http.aclose()


asyncio.run(main())
print()
print("all ok" if not fails else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
