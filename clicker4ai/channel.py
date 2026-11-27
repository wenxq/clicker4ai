"""The hub-node channel over one WebSocket: a Noise IK handshake
(noise.py), then JSON messages, each encrypted as one or more Noise
transport messages (one binary WebSocket frame each).

Both sides use this module: the hub on Starlette's WebSocket (remote.py),
the node on the `websockets` client (node_client.py). Neither TLS nor the
address matters to it: the keys from `node join` do (see remote.py for the
hub's rules).

Handshake, all binary frames:

    node -> hub   Noise message 1, payload JSON {"op": "join"|"connect"|"leave", ...}
    hub  -> node  Noise message 2, payload JSON {"ok": true, ...} or
                  {"ok": false, "error": ...}
    node -> hub   first transport message {"t": "hello"}

Message 1 can be replayed by anyone who saw it, so the hub acts on it only
after that first transport message: only the holder of the node's key and
of this handshake's ephemeral key can send it.

A message longer than one Noise message is split: every plaintext starts
with one flag byte, MORE (another part follows) or LAST.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from typing import Awaitable, Callable

from . import noise

PROLOGUE = b"clicker4ai hub-node v1"
MORE, LAST = b"\x01", b"\x00"
PART = noise.MAX_MESSAGE - noise.TAGLEN - 1
# a whole message after reassembly (a file goes by HTTP, xfer.py)
MAX_ASSEMBLED = 64 * 1024 * 1024


class ChannelError(Exception):
    pass


def fingerprint(public: bytes) -> str:
    """26 characters of base32 (128 bits of BLAKE2s of the hub's key): the
    part of `nodes pair`'s code that names the hub."""
    digest = hashlib.blake2s(public, digest_size=16).digest()
    return base64.b32encode(digest).decode().rstrip("=").lower()


def _dump(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def _load(data: bytes):
    try:
        obj = json.loads(data)
    except ValueError as e:
        raise ChannelError(f"bad message: {e}") from None
    if not isinstance(obj, dict):
        raise ChannelError("a message must be a JSON object")
    return obj


class Channel:
    """One established channel. `send_raw`/`recv_raw` move binary frames
    (recv_raw returns None when the socket is gone)."""

    def __init__(self, session: noise.Session,
                 send_raw: Callable[[bytes], Awaitable[None]],
                 recv_raw: Callable[[], Awaitable[bytes | None]]):
        self.session = session
        self._send_raw = send_raw
        self._recv_raw = recv_raw
        self._send_lock = asyncio.Lock()

    @property
    def remote_static(self) -> bytes:
        return self.session.remote_static

    async def send(self, obj: dict) -> None:
        data = _dump(obj)
        async with self._send_lock:   # the parts of one message stay together
            for i in range(0, max(len(data), 1), PART):
                part = data[i:i + PART]
                flag = MORE if i + PART < len(data) else LAST
                await self._send_raw(self.session.encrypt(flag + part))

    async def recv(self) -> dict | None:
        """The next message, or None once the socket is gone. Raises
        ChannelError (or noise.NoiseError) on anything not from the peer."""
        buf = bytearray()
        while True:
            frame = await self._recv_raw()
            if frame is None:
                return None
            plain = self.session.decrypt(frame)
            if not plain or plain[:1] not in (MORE, LAST):
                raise ChannelError("bad frame")
            buf += plain[1:]
            if len(buf) > MAX_ASSEMBLED:
                raise ChannelError("message too long")
            if plain[:1] == LAST:
                return _load(bytes(buf))


async def initiate(static: bytes, hub_key: bytes, hello: dict,
                   send_raw, recv_raw) -> tuple[Channel, dict]:
    """The node's side: message 1 with `hello`, the hub's answer, then the
    first transport message. Returns (channel, the hub's answer); an answer
    with ok false is returned too (the channel is then of no further use)."""
    hs = noise.Handshake(True, static, remote_static=hub_key, prologue=PROLOGUE)
    await send_raw(hs.write_message(_dump(hello)))
    msg = await recv_raw()
    if msg is None:
        raise ChannelError("the hub closed the connection during the handshake")
    answer = _load(hs.read_message(msg))
    ch = Channel(hs.session, send_raw, recv_raw)
    if answer.get("ok"):
        await ch.send({"t": "hello"})
    return ch, answer


async def respond(static: bytes, send_raw, recv_raw,
                  decide: Callable[[bytes, dict], Awaitable[dict]]) -> tuple[Channel, dict, dict] | None:
    """The hub's side: read message 1, let `decide(node key, its hello)`
    answer, send that, then wait for the node's first transport message.
    Returns (channel, hello, answer), or None when the answer was a refusal
    (sent) or the node vanished; raises on anything forged."""
    hs = noise.Handshake(False, static, prologue=PROLOGUE)
    msg = await recv_raw()
    if msg is None:
        return None
    hello = _load(hs.read_message(msg))
    answer = await decide(hs.remote_static, hello)
    await send_raw(hs.write_message(_dump(answer)))
    if not answer.get("ok"):
        return None
    ch = Channel(hs.session, send_raw, recv_raw)
    first = await ch.recv()
    if first is None:
        return None
    if first.get("t") != "hello":
        raise ChannelError("expected hello")
    return ch, hello, answer
