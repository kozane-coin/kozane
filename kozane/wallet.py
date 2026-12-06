"""Saving and loading wallet files. With a passphrase they are encrypted with scrypt + AES-256-GCM."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .composite import CompositePrivateKey

_AAD = b"KOZANE-WALLET-v1"
_N, _R, _P = 2 ** 17, 8, 1           # ~128 MB (OWASP recommendation); slows down brute force


class WalletError(Exception):
    pass


def write_private(path: Path, text: str) -> None:
    """Write a file that is 0600 from the moment it exists, then atomically replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")   # mkstemp creates the file as 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _aes(passphrase: str, salt: bytes, n: int, r: int, p: int) -> AESGCM:
    return AESGCM(Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode()))


def _header(d: dict) -> dict:
    return {"kdf": "scrypt", "n": d["n"], "r": d["r"], "p": d["p"], "salt": d["salt"]}


def _aad(version: int, d: dict) -> bytes:
    # Version 2 binds the KDF parameters and salt to the ciphertext. Version 1 files (older) do not.
    return _AAD if version == 1 else _AAD + json.dumps(_header(d), sort_keys=True).encode()


def save(path: Path, key: CompositePrivateKey, passphrase: str | None) -> None:
    text = key.to_json()
    if passphrase:
        salt, nonce = os.urandom(16), os.urandom(12)
        d = {"encrypted": 2, "kdf": "scrypt", "n": _N, "r": _R, "p": _P, "salt": salt.hex()}
        ct = _aes(passphrase, salt, _N, _R, _P).encrypt(nonce, text.encode(), _aad(2, d))
        text = json.dumps({**d, "nonce": nonce.hex(), "data": ct.hex()})
    write_private(path, text)


def is_encrypted(path: Path) -> bool:
    return bool(json.loads(path.read_text()).get("encrypted"))


def load(path: Path, passphrase: str | None) -> CompositePrivateKey:
    d = json.loads(path.read_text())
    version = d.get("encrypted")
    if not version:
        key = CompositePrivateKey.from_json(path.read_text())
        if passphrase:                   # plaintext wallet: encrypt it now
            save(path, key, passphrase)
        return key
    if not passphrase:
        raise WalletError("wallet is encrypted; a passphrase is required")
    try:
        n, r, p = int(d["n"]), int(d["r"]), int(d["p"])
        salt, nonce = bytes.fromhex(d["salt"]), bytes.fromhex(d["nonce"])
    except (KeyError, ValueError, TypeError):
        raise WalletError("corrupted wallet file") from None
    # Refuse absurd parameters from a tampered file before spending memory on them.
    # Only the two parameter sets this software has ever written are accepted.
    if version not in (1, 2) or (n, r, p) not in ((2 ** 15, 8, 1), (_N, _R, _P)) \
            or len(salt) != 16 or len(nonce) != 12:
        raise WalletError("unsupported wallet parameters")
    try:
        text = _aes(passphrase, salt, n, r, p).decrypt(nonce, bytes.fromhex(d["data"]), _aad(version, d))
    except (InvalidTag, ValueError):
        raise WalletError("wrong passphrase") from None
    return CompositePrivateKey.from_json(text.decode())
