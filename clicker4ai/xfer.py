"""File transfers between the hub and a remote node: one plain HTTP
request per file, opened by the node (it may sit behind NAT), its body
encrypted with a key the hub sent over the Noise channel (channel.py).

    download (a file from the node): the node POSTs it to /node/xfer/<id>
    upload (a file to the node):     the node GETs it from /node/xfer/<id>

The body is a sequence of frames: 4 bytes of big-endian length, then
ChaCha20-Poly1305 of (flag byte + data) with a counter nonce and the
transfer id as associated data. The flag of the last frame is LAST, so a
body cut short (or frames dropped, reordered, swapped between transfers)
fails instead of passing as a shorter file.

Why not over the channel itself: a big file would hold up every session's
events behind it, and Caddy lets plain requests finish on a reload while
it closes WebSockets at once.
"""

from __future__ import annotations

import os
import struct
from typing import AsyncIterator, Iterable, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

CHUNK = 64 * 1024
MORE, LAST = b"\x01", b"\x00"
_MAX_FRAME = CHUNK + 1 + 16


class XferError(Exception):
    pass


def new_key() -> bytes:
    return os.urandom(32)


def new_id() -> str:
    return os.urandom(16).hex()


def _nonce(n: int) -> bytes:
    return n.to_bytes(8, "little") + b"\x00" * 4


class Sealer:
    """Plain data in any pieces → frames of up to CHUNK bytes of data."""

    def __init__(self, key: bytes, xid: str):
        self._aead, self._ad, self._n = ChaCha20Poly1305(key), xid.encode(), 0
        self._buf = b""

    def _frame(self, flag: bytes, data: bytes) -> bytes:
        ct = self._aead.encrypt(_nonce(self._n), flag + data, self._ad)
        self._n += 1
        return struct.pack(">I", len(ct)) + ct

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        out = []
        while len(self._buf) > CHUNK:
            out.append(self._frame(MORE, self._buf[:CHUNK]))
            self._buf = self._buf[CHUNK:]
        return out

    def finish(self) -> bytes:
        """The LAST frame (an empty file is this frame alone)."""
        frame, self._buf = self._frame(LAST, self._buf), b""
        return frame


class Opener:
    """Frames in whatever pieces the HTTP body arrives → plain data.
    Raises XferError on a forged, reordered or truncated stream."""

    def __init__(self, key: bytes, xid: str):
        self._aead, self._ad, self._n = ChaCha20Poly1305(key), xid.encode(), 0
        self._buf = b""
        self.done = False

    def feed(self, piece: bytes) -> list[bytes]:
        if self.done:
            if piece:
                raise XferError("data after the last frame")
            return []
        self._buf += piece
        out = []
        while len(self._buf) >= 4 and not self.done:
            (size,) = struct.unpack(">I", self._buf[:4])
            if size > _MAX_FRAME:
                raise XferError("frame too long")
            if len(self._buf) < 4 + size:
                break
            ct, self._buf = self._buf[4:4 + size], self._buf[4 + size:]
            try:
                plain = self._aead.decrypt(_nonce(self._n), ct, self._ad)
            except InvalidTag:
                raise XferError("transfer data does not check out") from None
            self._n += 1
            if plain[:1] not in (MORE, LAST):
                raise XferError("bad frame")
            if plain[1:]:
                out.append(plain[1:])
            self.done = plain[:1] == LAST
        if self.done and self._buf:
            raise XferError("data after the last frame")
        return out

    def finish(self) -> None:
        if not self.done:
            raise XferError("transfer cut short")


def seal_iter(key: bytes, xid: str, chunks: Iterable[bytes]) -> Iterator[bytes]:
    s = Sealer(key, xid)
    for chunk in chunks:
        yield from s.feed(chunk)
    yield s.finish()


async def seal_aiter(key: bytes, xid: str, chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    s = Sealer(key, xid)
    async for chunk in chunks:
        for frame in s.feed(chunk):
            yield frame
    yield s.finish()


async def open_aiter(key: bytes, xid: str, raw: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    o = Opener(key, xid)
    async for piece in raw:
        for chunk in o.feed(piece):
            yield chunk
    o.finish()
