"""iPhone composer regression test (Playwright, Python).

Two regressions from 1.2.0 are pinned here:

1. Tapping the message box on an iPhone must leave the focus on it. A hidden
   textarea used to take the caret (`primeFocus`) when the device reported
   "any-pointer: fine", and iOS then never opened its on-screen keyboard.
2. Enter must insert a newline, never send. A half-written message used to
   go out on the phone's return key. ⌘⏎ / Ctrl⏎ sends.

The second half of the test fakes the WebKit quirk that triggered the bug:
`matchMedia("(any-pointer: fine)")` answering true on a touch phone.

Needs the test server (see scripts/_testdata.py) and a pairing code:
    python3 scripts/iphone_input_test.py <pairing-code> [--port=8781]
"""

from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

FAILS = 0


def ok(cond: bool, msg: str) -> None:
    global FAILS
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS += 1


IPHONE_13 = {
    "viewport": {"width": 390, "height": 664},
    "device_scale_factor": 3,
    "is_mobile": True,
    "has_touch": True,
    "user_agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 "
        "Mobile/15E148 Safari/604.1"
    ),
}


def check_composer(page, tag: str) -> None:
    """The three composer assertions, on an already logged-in page."""
    # a fake chat with one message; nothing reaches claude
    page.evaluate(
        "() => { S.events['iphoneinput'] = [{seq: 1, kind: 'user_text',"
        " text: 'hello'}]; nav({name: 'chat', sid: 'iphoneinput'}); }"
    )
    page.wait_for_selector("#chat-input")

    sent = []
    page.expose_function("logSend", lambda m: sent.append(m))
    page.evaluate(
        "() => { const orig = wsSend;"
        " wsSend = (o) => { if (o.type === 'send') { logSend(JSON.stringify(o)); return true; }"
        "   return orig(o); }; }"
    )

    # 1. a tap on the box keeps the focus there (no hidden box stealing it)
    page.tap("#chat-input")
    ok(page.evaluate("document.activeElement?.id === 'chat-input'"),
       "tap on the box focuses it" + tag)

    # 2. Enter inserts a newline and does not send
    page.fill("#chat-input", "half written")
    page.keyboard.press("Enter")
    page.wait_for_timeout(120)
    value = page.eval_on_selector("#chat-input", "e => e.value")
    ok("\n" in value, "Enter inserts a newline" + tag + f" (value={value!r})")
    ok(not sent, "Enter sends nothing" + tag)

    # 3. ⌘⏎ / Ctrl⏎ sends
    page.keyboard.press("Meta+Enter")
    page.wait_for_timeout(120)
    if not sent:
        page.keyboard.press("Control+Enter")
        page.wait_for_timeout(120)
    ok(bool(sent), "Meta/Ctrl+Enter sends" + tag)
    if sent:
        ok('"type":"send"' in sent[0].replace(" ", ""), "a send message went out" + tag)


def run(port: int, code: str) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(locale="en-US", **IPHONE_13)

        # one pairing code is single use: log in once, then reuse the cookie
        page = ctx.new_page()
        page.on("pageerror", lambda e: ok(False, "pageerror " + str(e)))
        page.goto("about:blank")
        page.goto(f"http://127.0.0.1:{port}/#login={code}")
        page.wait_for_selector("#topbar .menu", timeout=15000)
        check_composer(page, "")
        page.close()

        # the same device, now with the WebKit quirk that triggered the bug:
        # matchMedia("(any-pointer: fine)") answering true on a touch phone
        quirk = ctx.new_page()
        quirk.on("pageerror", lambda e: ok(False, "pageerror " + str(e)))
        quirk.add_init_script(
            "const _m = window.matchMedia.bind(window);"
            "window.matchMedia = (q) => q.includes('any-pointer: fine')"
            "  ? { matches: true, media: q, addEventListener() {},"
            "      removeEventListener() {}, addListener() {}, removeListener() {} }"
            "  : _m(q);"
        )
        quirk.goto(f"http://127.0.0.1:{port}/")
        quirk.wait_for_selector("#topbar .menu", timeout=15000)
        check_composer(quirk, " (fine-pointer quirk)")
        quirk.close()

        ctx.close()
        browser.close()


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    port = 8781
    for a in sys.argv[1:]:
        if a.startswith("--port="):
            port = int(a.split("=", 1)[1])
    if not args:
        print(__doc__)
        return 2
    code = args[0]
    run(port, code)
    print(f"\n{FAILS} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
