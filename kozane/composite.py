"""Composite signature (AND): valid only when all four schemes verify.

  1 Ed25519           elliptic curves
  2 RSA-3072-PSS      integer factorization
  3 ML-DSA-65         lattices (FIPS 204)
  4 SLH-DSA-SHA2-192s hash functions only (FIPS 205, liboqs)

A forgery requires breaking all four schemes.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

# Use the liboqs built into .venv/oqs (SPEC.md section 7). Never auto-install.
os.environ.setdefault("OQS_INSTALL_PATH", str(Path(__file__).resolve().parent.parent / ".venv" / "oqs"))
import logging  # noqa: E402
logging.getLogger("oqs.oqs").addFilter(lambda r: "faulthandler" not in r.getMessage())  # silence a startup message
import oqs  # noqa: E402

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa, padding, rsa

VERSION = 1
ED25519, RSA3072, MLDSA65, SLHDSA = 1, 2, 3, 4
REQUIRED = (ED25519, RSA3072, MLDSA65, SLHDSA)
NAMES = {ED25519: "Ed25519", RSA3072: "RSA-3072-PSS", MLDSA65: "ML-DSA-65", SLHDSA: "SLH-DSA-192s"}
SLH_ALG = "SLH_DSA_PURE_SHA2_192S"

RSA_BITS = 3072
RSA_E = 65537
ADDRESS_LEN = 64
# Parsing limits (DoS protection). Fixed-size schemes must match exactly.
PUB_LEN = {ED25519: 32, RSA3072: 422, MLDSA65: 1952, SLHDSA: 48}
SIG_LEN = {ED25519: 64, RSA3072: RSA_BITS // 8, MLDSA65: 3309, SLHDSA: 16224}

_PSS = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32)


def h2(data: bytes) -> bytes:
    """SHA-256 || SHA3-256 (64 bytes). Stays collision resistant if one of them breaks."""
    return hashlib.sha256(data).digest() + hashlib.sha3_256(data).digest()


# ---------- serialization ----------

def _pack(parts: dict[int, bytes]) -> bytes:
    out = bytes([VERSION])
    for sid in REQUIRED:
        out += bytes([sid]) + struct.pack(">I", len(parts[sid])) + parts[sid]
    return out


def _unpack(data: bytes, limits) -> dict[int, bytes] | None:
    """Strict parsing: wrong order, missing parts and trailing bytes are all rejected."""
    if len(data) < 1 or data[0] != VERSION:
        return None
    pos, parts = 1, {}
    for sid in REQUIRED:
        if len(data) < pos + 5 or data[pos] != sid:
            return None
        (n,) = struct.unpack(">I", data[pos + 1:pos + 5])
        pos += 5
        if not limits(sid, n) or len(data) < pos + n:
            return None
        parts[sid] = data[pos:pos + n]
        pos += n
    return parts if pos == len(data) else None


def _pub_ok(sid: int, n: int) -> bool:
    return n == PUB_LEN[sid]


def _sig_ok(sid: int, n: int) -> bool:
    return n == SIG_LEN[sid]


def address_of(pub: bytes) -> bytes:
    return h2(pub)


def _bound_message(sid: int, address: bytes, msg: bytes) -> bytes:
    """What each scheme signs. Binds the scheme ID and the address (= hash of all public keys)."""
    return b"KOZANE-SIG-v1" + bytes([sid]) + address + struct.pack(">Q", len(msg)) + msg


# ---------- SLH-DSA (relies on hash functions only) ----------

def _slh_sign(secret: bytes, msg: bytes) -> bytes:
    with oqs.Signature(SLH_ALG, secret) as s:
        return s.sign(msg)


def _slh_verify(pub: bytes, sig: bytes, msg: bytes) -> bool:
    with oqs.Signature(SLH_ALG) as v:
        return v.verify(msg, sig, pub)


# ---------- keys ----------

class CompositePrivateKey:
    def __init__(self, ed_seed: bytes, rsa_key: rsa.RSAPrivateKey, mldsa_seed: bytes,
                 slh_secret: bytes, slh_public: bytes):
        self._ed = ed25519.Ed25519PrivateKey.from_private_bytes(ed_seed)
        self._rsa = rsa_key
        self._mldsa = mldsa.MLDSA65PrivateKey.from_seed_bytes(mldsa_seed)
        self._seeds = (ed_seed, mldsa_seed)
        self._slh = (slh_secret, slh_public)
        raw = serialization.Encoding.Raw, serialization.PublicFormat.Raw
        self.public = _pack({
            ED25519: self._ed.public_key().public_bytes(*raw),
            RSA3072: rsa_key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
            MLDSA65: self._mldsa.public_key().public_bytes_raw(),
            SLHDSA: slh_public,
        })
        self.address = address_of(self.public)

    @classmethod
    def generate(cls) -> "CompositePrivateKey":
        # Each secret comes from independent randomness (one leak does not spread).
        with oqs.Signature(SLH_ALG) as slh:
            slh_public = slh.generate_keypair()
            slh_secret = slh.export_secret_key()
        return cls(os.urandom(32), rsa.generate_private_key(RSA_E, RSA_BITS),
                   os.urandom(32), slh_secret, slh_public)

    def sign(self, msg: bytes) -> bytes:
        """Sign with all four schemes."""
        m = {sid: _bound_message(sid, self.address, msg) for sid in REQUIRED}
        return _pack({
            ED25519: self._ed.sign(m[ED25519]),
            RSA3072: self._rsa.sign(m[RSA3072], _PSS, hashes.SHA256()),
            MLDSA65: self._mldsa.sign(m[MLDSA65]),
            SLHDSA: _slh_sign(self._slh[0], m[SLHDSA]),
        })

    def to_json(self) -> str:
        pem = self._rsa.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode()
        return json.dumps({
            "version": VERSION, "ed25519_seed": self._seeds[0].hex(), "rsa_pem": pem,
            "mldsa65_seed": self._seeds[1].hex(),
            "slhdsa_secret": self._slh[0].hex(), "slhdsa_public": self._slh[1].hex(),
        })

    @classmethod
    def from_json(cls, text: str) -> "CompositePrivateKey":
        d = json.loads(text)
        return cls(bytes.fromhex(d["ed25519_seed"]),
                   serialization.load_pem_private_key(d["rsa_pem"].encode(), None),
                   bytes.fromhex(d["mldsa65_seed"]), bytes.fromhex(d["slhdsa_secret"]),
                   bytes.fromhex(d["slhdsa_public"]))


# ---------- verification ----------

def verify(address: bytes, pub: bytes, sig: bytes, msg: bytes) -> bool:
    """True only if all four signatures are valid for the address."""
    if len(address) != ADDRESS_LEN or address_of(pub) != address:
        return False
    pk, sg = _unpack(pub, _pub_ok), _unpack(sig, _sig_ok)
    if pk is None or sg is None:
        return False
    m = {sid: _bound_message(sid, address, msg) for sid in REQUIRED}
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(pk[ED25519]).verify(sg[ED25519], m[ED25519])
        rk = serialization.load_der_public_key(pk[RSA3072])
        if not isinstance(rk, rsa.RSAPublicKey) or rk.key_size != RSA_BITS \
                or rk.public_numbers().e != RSA_E:
            return False
        # Only the canonical SubjectPublicKeyInfo DER (rsaEncryption) is accepted.
        if rk.public_bytes(serialization.Encoding.DER,
                           serialization.PublicFormat.SubjectPublicKeyInfo) != pk[RSA3072]:
            return False
        rk.verify(sg[RSA3072], m[RSA3072], _PSS, hashes.SHA256())
        mldsa.MLDSA65PublicKey.from_public_bytes(pk[MLDSA65]).verify(sg[MLDSA65], m[MLDSA65])
        return _slh_verify(pk[SLHDSA], sg[SLHDSA], m[SLHDSA])
    except Exception:       # any library error means "invalid", never an escaping exception
        return False


def format_address(address: bytes) -> str:
    return "kz1" + address.hex() + hashlib.sha256(address).digest()[:4].hex()


def parse_address(text: str) -> bytes:
    if not text.startswith("kz1") or len(text) != 3 + ADDRESS_LEN * 2 + 8:
        raise ValueError("malformed address")
    address, check = bytes.fromhex(text[3:-8]), bytes.fromhex(text[-8:])
    if hashlib.sha256(address).digest()[:4] != check:
        raise ValueError("bad address checksum")
    return address
