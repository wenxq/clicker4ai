"""Noise_IK_25519_ChaChaPoly_BLAKE2s (Noise Protocol Framework, rev. 34)
for the hub-node channel, on `cryptography` and `hashlib`.

IK: the initiator (the node) knows the responder's (the hub's) static key
before the first message, from the pairing code; its own static key and
the first payload travel encrypted. Two messages:

    <- s
    ...
    -> e, es, s, ss
    <- e, ee, se

After them both sides hold a Session: one CipherState per direction and
the handshake hash (the same on both sides; binds anything said later to
this handshake). The test (scripts/noise_test.py) checks it against the
cacophony test vectors.

Every failure (bad tag, wrong key, low-order point, message too long,
handshake used out of turn) raises NoiseError; callers drop the
connection. No rekey: a connection lives far below 2^64 messages, and the
nonce limit raises rather than wraps.
"""

from __future__ import annotations

import hashlib
import hmac

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

PROTOCOL_NAME = b"Noise_IK_25519_ChaChaPoly_BLAKE2s"
DHLEN = 32
HASHLEN = 32
TAGLEN = 16
# The spec's limit for one Noise message; the layer above splits longer data.
MAX_MESSAGE = 65535
MAX_NONCE = 2**64 - 1  # reserved by the spec, never used

# Message patterns of IK; the pre-message (responder's s) is in __init__.
_PATTERN = (("e", "es", "s", "ss"), ("e", "ee", "se"))


class NoiseError(Exception):
    pass


def generate_keypair() -> tuple[bytes, bytes]:
    """(private, public), 32 raw bytes each."""
    k = X25519PrivateKey.generate()
    return k.private_bytes_raw(), k.public_key().public_bytes_raw()


def public_key(private: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private).public_key().public_bytes_raw()


def _dh(private: X25519PrivateKey, public: bytes) -> bytes:
    # Our own key is already an object, so a ValueError here is the peer's
    # key: a bad length or an all-zero (low-order) result.
    try:
        return private.exchange(X25519PublicKey.from_public_bytes(public))
    except ValueError as e:
        raise NoiseError("bad public key") from e


def _hash(data: bytes) -> bytes:
    return hashlib.blake2s(data).digest()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.blake2s).digest()


def _hkdf(ck: bytes, ikm: bytes) -> tuple[bytes, bytes]:
    temp = _hmac(ck, ikm)
    out1 = _hmac(temp, b"\x01")
    return out1, _hmac(temp, out1 + b"\x02")


class CipherState:
    def __init__(self, key: bytes | None = None):
        self._aead = ChaCha20Poly1305(key) if key is not None else None
        self.n = 0

    @property
    def has_key(self) -> bool:
        return self._aead is not None

    def _nonce(self) -> bytes:
        if self.n >= MAX_NONCE:
            raise NoiseError("nonce exhausted")
        return b"\x00" * 4 + self.n.to_bytes(8, "little")

    def encrypt(self, ad: bytes, plaintext: bytes) -> bytes:
        if self._aead is None:
            return plaintext
        out = self._aead.encrypt(self._nonce(), plaintext, ad)
        self.n += 1
        return out

    def decrypt(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self._aead is None:
            return ciphertext
        try:
            out = self._aead.decrypt(self._nonce(), ciphertext, ad)
        except InvalidTag as e:
            raise NoiseError("decryption failed") from e
        self.n += 1  # only after success, as the spec says
        return out


class _Symmetric:
    def __init__(self, name: bytes):
        self.h = name.ljust(HASHLEN, b"\x00") if len(name) <= HASHLEN else _hash(name)
        self.ck = self.h
        self.cipher = CipherState()

    def mix_key(self, ikm: bytes) -> None:
        self.ck, temp_k = _hkdf(self.ck, ikm)
        self.cipher = CipherState(temp_k)

    def mix_hash(self, data: bytes) -> None:
        self.h = _hash(self.h + data)

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ct = self.cipher.encrypt(self.h, plaintext)
        self.mix_hash(ct)
        return ct

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        pt = self.cipher.decrypt(self.h, ciphertext)
        self.mix_hash(ciphertext)
        return pt

    def split(self) -> tuple[CipherState, CipherState]:
        k1, k2 = _hkdf(self.ck, b"")
        return CipherState(k1), CipherState(k2)


class Session:
    """The transport phase: encrypt what this side sends, decrypt what it
    receives, each direction with its own key and nonce counter."""

    def __init__(self, send: CipherState, recv: CipherState,
                 handshake_hash: bytes, remote_static: bytes):
        self._send = send
        self._recv = recv
        self.handshake_hash = handshake_hash
        self.remote_static = remote_static

    def encrypt(self, plaintext: bytes) -> bytes:
        if len(plaintext) + TAGLEN > MAX_MESSAGE:
            raise NoiseError("message too long")
        return self._send.encrypt(b"", plaintext)

    def decrypt(self, ciphertext: bytes) -> bytes:
        if len(ciphertext) > MAX_MESSAGE:
            raise NoiseError("message too long")
        return self._recv.decrypt(b"", ciphertext)


class Handshake:
    """One IK handshake. The initiator passes the responder's static public
    key (`remote_static`). The responder must not: it learns the
    initiator's key from the first message, and `remote_static` is set only
    once that message has fully checked out; the caller then compares it
    with the keys it trusts before answering.

    Any error (NoiseError, also a call out of turn) fails the whole
    handshake: every later call raises, the caller drops the connection.
    `_ephemeral` is for the test vectors only; a fixed ephemeral reused
    with the same keys would reuse a keystream."""

    def __init__(self, initiator: bool, static: bytes, *,
                 remote_static: bytes | None = None, prologue: bytes = b"",
                 _ephemeral: bytes | None = None):
        if initiator and remote_static is None:
            raise ValueError("the initiator needs the responder's static key")
        if not initiator and remote_static is not None:
            raise ValueError("the responder learns the initiator's key from "
                             "the first message; check it after read_message")
        if remote_static is not None:
            X25519PublicKey.from_public_bytes(remote_static)  # ValueError if bad
        self.initiator = initiator
        # A bad own key (or, above, a bad hub key on the node) raises
        # ValueError here, not later as the peer's fault.
        self._s = X25519PrivateKey.from_private_bytes(static)
        self._s_pub = self._s.public_key().public_bytes_raw()
        self._e = (X25519PrivateKey.from_private_bytes(_ephemeral)
                   if _ephemeral is not None else None)
        self._re: bytes | None = None
        self._rs = remote_static  # peer's static key, unchecked while handshaking
        self.remote_static = remote_static
        self._sym = _Symmetric(PROTOCOL_NAME)
        self._sym.mix_hash(prologue)
        self._sym.mix_hash(remote_static if initiator else self._s_pub)
        self._step = 0  # index into _PATTERN; even = initiator writes
        self._failed = False
        self.session: Session | None = None

    @property
    def complete(self) -> bool:
        return self.session is not None

    def _my_turn(self) -> bool:
        return (self._step % 2 == 0) == self.initiator

    def _dh_token(self, token: str) -> bytes:
        # "es" = initiator's e with responder's s; each side uses its own
        # private half and the other side's public half.
        if token == "ee":
            return _dh(self._e, self._re)
        if token == "ss":
            return _dh(self._s, self._rs)
        mine_e = (token == "es") == self.initiator
        return _dh(self._e, self._rs) if mine_e else _dh(self._s, self._re)

    def _guarded(self, fn, arg: bytes) -> bytes:
        if self._failed:
            raise NoiseError("handshake failed earlier")
        try:
            return fn(arg)
        except Exception:
            self._failed = True
            raise

    def write_message(self, payload: bytes = b"") -> bytes:
        return self._guarded(self._write, payload)

    def read_message(self, message: bytes) -> bytes:
        return self._guarded(self._read, message)

    def _write(self, payload: bytes) -> bytes:
        if self.complete or not self._my_turn():
            raise NoiseError("not this side's turn to write")
        out = bytearray()
        for token in _PATTERN[self._step]:
            if token == "e":
                if self._e is None:
                    self._e = X25519PrivateKey.generate()
                e_pub = self._e.public_key().public_bytes_raw()
                out += e_pub
                self._sym.mix_hash(e_pub)
            elif token == "s":
                out += self._sym.encrypt_and_hash(self._s_pub)
            else:
                self._sym.mix_key(self._dh_token(token))
        out += self._sym.encrypt_and_hash(payload)
        if len(out) > MAX_MESSAGE:
            raise NoiseError("message too long")
        self._advance()
        return bytes(out)

    def _read(self, message: bytes) -> bytes:
        if self.complete or self._my_turn():
            raise NoiseError("not this side's turn to read")
        if len(message) > MAX_MESSAGE:
            raise NoiseError("message too long")
        rest = memoryview(message)
        for token in _PATTERN[self._step]:
            if token == "e":
                if len(rest) < DHLEN:
                    raise NoiseError("message too short")
                self._re = bytes(rest[:DHLEN])
                rest = rest[DHLEN:]
                self._sym.mix_hash(self._re)
            elif token == "s":
                n = DHLEN + (TAGLEN if self._sym.cipher.has_key else 0)
                if len(rest) < n:
                    raise NoiseError("message too short")
                # Anyone with the hub's public key can make this decrypt to
                # any key; it is the peer's only after ss and the payload.
                self._rs = self._sym.decrypt_and_hash(bytes(rest[:n]))
                rest = rest[n:]
            else:
                self._sym.mix_key(self._dh_token(token))
        payload = self._sym.decrypt_and_hash(bytes(rest))
        self.remote_static = self._rs
        self._advance()
        return payload

    def _advance(self) -> None:
        self._step += 1
        if self._step < len(_PATTERN):
            return
        c1, c2 = self._sym.split()
        send, recv = (c1, c2) if self.initiator else (c2, c1)
        self.session = Session(send, recv, self._sym.h, self._rs)
        # Nothing of the handshake is needed any more.
        self._e = self._re = None
        self._sym = None
