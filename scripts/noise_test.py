"""Noise IK test (clicker4ai/noise.py): the cacophony test vectors
(scripts/noise_vectors.json, Noise_IK_25519_ChaChaPoly_BLAKE2s; public
domain), then the failures the hub-node channel relies on. No server, no
data directory.

    .venv/bin/python scripts/noise_test.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clicker4ai import noise  # noqa: E402
from clicker4ai.noise import Handshake, NoiseError  # noqa: E402

failures = 0


def check(name: str, ok: bool) -> None:
    global failures
    print(("ok   " if ok else "FAIL ") + name)
    failures += not ok


def raises(fn, exc=NoiseError, msg: str | None = None) -> bool:
    """True if fn raises exc (with the message msg, if given); anything
    else is reported and counts as not raised, so one regression does not
    stop the remaining checks."""
    try:
        fn()
    except exc as e:
        if msg is None or str(e) == msg:
            return True
        print(f"     {type(e).__name__} with another message: {e}")
    except Exception as e:
        print(f"     unexpected {type(e).__name__}: {e}")
    return False


def run_vector(v: dict) -> None:
    h = bytes.fromhex
    init = Handshake(True, h(v["init_static"]), remote_static=h(v["init_remote_static"]),
                     prologue=h(v["init_prologue"]), _ephemeral=h(v["init_ephemeral"]))
    resp = Handshake(False, h(v["resp_static"]), prologue=h(v["resp_prologue"]),
                     _ephemeral=h(v["resp_ephemeral"]))
    ok = True
    for i, m in enumerate(v["messages"]):
        payload, ct = h(m["payload"]), h(m["ciphertext"])
        sender_is_init = i % 2 == 0
        if i < 2:
            w, r = (init, resp) if sender_is_init else (resp, init)
            out = w.write_message(payload)
            got = r.read_message(out)
        else:
            w, r = (init.session, resp.session) if sender_is_init else (resp.session, init.session)
            out = w.encrypt(payload)
            got = r.decrypt(out)
        if out != ct or got != payload:
            print(f"     message {i}: ciphertext {'ok' if out == ct else 'differs'}, "
                  f"payload {'ok' if got == payload else 'differs'}")
            ok = False
    check(f"vector {v['protocol_name']}: {len(v['messages'])} messages", ok)
    hh = h(v["handshake_hash"])
    check("handshake hash matches on both sides",
          init.session.handshake_hash == hh == resp.session.handshake_hash)
    check("responder learnt the initiator's static key",
          resp.remote_static == noise.public_key(h(v["init_static"])))


def pair(prologue=b"c4ai"):
    hub_priv, hub_pub = noise.generate_keypair()
    node_priv, node_pub = noise.generate_keypair()
    init = Handshake(True, node_priv, remote_static=hub_pub, prologue=prologue)
    resp = Handshake(False, hub_priv, prologue=prologue)
    return init, resp, node_pub, hub_priv


def main() -> None:
    data = json.loads((ROOT / "scripts" / "noise_vectors.json").read_text())
    check("vectors present", len(data["vectors"]) >= 1)
    for v in data["vectors"]:
        run_vector(v)

    # A normal handshake with fresh keys, payloads both ways.
    init, resp, node_pub, _ = pair()
    p1 = resp.read_message(init.write_message(b"token"))
    p2 = init.read_message(resp.write_message(b"welcome"))
    check("fresh handshake: payloads arrive",
          p1 == b"token" and p2 == b"welcome" and init.complete and resp.complete)
    check("fresh handshake: hub sees the node's key", resp.remote_static == node_pub)
    a, b = init.session, resp.session
    check("transport both ways",
          b.decrypt(a.encrypt(b"x" * 1000)) == b"x" * 1000 and a.decrypt(b.encrypt(b"y")) == b"y")
    m = a.encrypt(b"once")
    b.decrypt(m)
    check("replayed message rejected", raises(lambda: b.decrypt(m)))
    m1, m2 = a.encrypt(b"1"), a.encrypt(b"2")
    check("reordered message rejected", raises(lambda: b.decrypt(m2)))
    check("in-order message still accepted after a rejected one", b.decrypt(m1) == b"1")
    t = bytearray(a.encrypt(b"tamper"))
    t[0] ^= 1
    check("tampered message rejected", raises(lambda: b.decrypt(bytes(t))))
    check("too long plaintext refused",
          raises(lambda: a.encrypt(b"z" * (noise.MAX_MESSAGE - noise.TAGLEN + 1))))
    check("longest plaintext accepted",
          len(a.encrypt(b"z" * (noise.MAX_MESSAGE - noise.TAGLEN))) == noise.MAX_MESSAGE)

    # The node holds a wrong hub key (a substituted hub): the hub cannot
    # read the first message.
    hub_priv, _ = noise.generate_keypair()
    node_priv, _ = noise.generate_keypair()
    _, other_pub = noise.generate_keypair()
    init = Handshake(True, node_priv, remote_static=other_pub)
    resp = Handshake(False, hub_priv)
    msg = init.write_message(b"token")
    check("wrong hub key: first message unreadable", raises(lambda: resp.read_message(msg)))

    # A tampered answer from the hub: the node rejects it (a failed
    # handshake is dropped as a whole, the caller does not retry it).
    init, resp, _, _ = pair()
    resp.read_message(init.write_message(b"token"))
    t = bytearray(resp.write_message(b""))
    t[-1] ^= 1
    check("tampered second message rejected", raises(lambda: init.read_message(bytes(t))))

    # Different prologue on each side: the handshake fails.
    hub_priv, hub_pub = noise.generate_keypair()
    node_priv, _ = noise.generate_keypair()
    init = Handshake(True, node_priv, remote_static=hub_pub, prologue=b"a")
    resp = Handshake(False, hub_priv, prologue=b"b")
    msg = init.write_message(b"")
    check("prologue mismatch rejected", raises(lambda: resp.read_message(msg)))

    # Low-order public key: refused by the DH itself, not left to fail
    # later on a tag (a zero shared secret would still "fail" there).
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    check("low-order key refused by DH",
          raises(lambda: noise._dh(X25519PrivateKey.generate(), b"\x00" * 32),
                 msg="bad public key"))
    hub_priv, _ = noise.generate_keypair()
    resp = Handshake(False, hub_priv)
    check("all-zero ephemeral refused as a bad key",
          raises(lambda: resp.read_message(b"\x00" * 96), msg="bad public key"))
    resp = Handshake(False, hub_priv)
    check("short message refused", raises(lambda: resp.read_message(b"\x01" * 40)))

    # The responder does not take an expected node key: it would look like
    # pinning while read_message learns the key from the message.
    hub_priv, _ = noise.generate_keypair()
    _, some_pub = noise.generate_keypair()
    check("responder refuses remote_static",
          raises(lambda: Handshake(False, hub_priv, remote_static=some_pub), ValueError))
    check("bad own key fails in the constructor",
          raises(lambda: Handshake(False, b"\x01" * 31), ValueError))
    node_priv, _ = noise.generate_keypair()
    check("bad hub key fails in the node's constructor",
          raises(lambda: Handshake(True, node_priv, remote_static=b"\x01" * 31), ValueError))

    # Anyone with the hub's public key can make the encrypted s decrypt to a
    # key X of their choice; without X's private key ss fails, and X must
    # not be left on the handshake as the peer's key.
    hub_priv, hub_pub = noise.generate_keypair()
    _, victim_pub = noise.generate_keypair()
    attacker_priv, _ = noise.generate_keypair()
    forger = Handshake(True, attacker_priv, remote_static=hub_pub)
    forger._s_pub = victim_pub  # claims the victim's key, holds only its own
    resp = Handshake(False, hub_priv)
    msg = forger.write_message(b"token")
    check("forged static key rejected", raises(lambda: resp.read_message(msg)))
    check("forged static key not kept", resp.remote_static is None)

    # A failed handshake stays failed: no retry on the same object.
    init, resp, node_pub, _ = pair()
    good = init.write_message(b"token")
    bad = bytearray(good)
    bad[-1] ^= 1
    check("failed read: rejected", raises(lambda: resp.read_message(bytes(bad))))
    check("failed read: the good message no longer accepted",
          raises(lambda: resp.read_message(good)))
    check("failed read: no session, no key", not resp.complete and resp.remote_static is None)
    init, resp, _, _ = pair()
    too_long = b"p" * noise.MAX_MESSAGE
    check("too long handshake payload refused", raises(lambda: init.write_message(too_long)))
    check("failed write: a shorter retry refused too", raises(lambda: init.write_message(b"ok")))

    # Longest first message: e (32) + encrypted s (48) + payload tag (16).
    init, resp, _, _ = pair()
    longest = b"p" * (noise.MAX_MESSAGE - 96)
    check("longest handshake payload accepted",
          resp.read_message(init.write_message(longest)) == longest)

    # Nonce limit: the last usable nonce works, then it raises, no wrap.
    init, resp, _, _ = pair()
    resp.read_message(init.write_message(b""))
    init.read_message(resp.write_message(b""))
    send = init.session._send
    send.n = noise.MAX_NONCE - 1
    check("last nonce usable", len(init.session.encrypt(b"x")) == 1 + noise.TAGLEN)
    check("nonce exhausted raises", raises(lambda: init.session.encrypt(b"x"),
                                           msg="nonce exhausted"))

    # Transport input lengths.
    init, resp, _, _ = pair()
    resp.read_message(init.write_message(b""))
    init.read_message(resp.write_message(b""))
    b = resp.session
    check("ciphertext shorter than the tag rejected", raises(lambda: b.decrypt(b"\x00" * 5)))
    check("ciphertext over the limit rejected",
          raises(lambda: b.decrypt(b"\x00" * (noise.MAX_MESSAGE + 1))))
    check("transport still works after rejected input",
          b.decrypt(init.session.encrypt(b"after")) == b"after")

    # Turn order.
    init, resp, _, _ = pair()
    check("responder cannot write first", raises(lambda: resp.write_message(b"")))
    check("initiator cannot read first", raises(lambda: init.read_message(b"\x01" * 96)))
    init, resp, _, _ = pair()
    check("out of turn: refused", raises(lambda: resp.write_message(b"")))
    good = init.write_message(b"")
    check("a call out of turn fails the handshake (valid message refused)",
          raises(lambda: resp.read_message(good)))
    init, resp, _, _ = pair()
    resp.read_message(init.write_message(b""))
    init.read_message(resp.write_message(b""))
    check("no handshake message after completion", raises(lambda: init.write_message(b"")))

    print(f"\n{'all ok' if not failures else f'{failures} failed'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
