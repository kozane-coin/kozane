"""Wallet encryption: cannot be opened with a wrong passphrase or without one."""
import json

import pytest

from kozane import wallet
from kozane.composite import CompositePrivateKey


@pytest.fixture(scope="module")
def key():
    return CompositePrivateKey.generate()


def test_encrypted_roundtrip_and_rejections(tmp_path, key):
    path = tmp_path / "w.json"
    wallet.save(path, key, "correct horse")
    text = path.read_text()
    secret = json.loads(key.to_json())["slhdsa_secret"]
    assert wallet.is_encrypted(path) and secret not in text and "PRIVATE KEY" not in text
    assert wallet.load(path, "correct horse").address == key.address
    with pytest.raises(wallet.WalletError, match="wrong passphrase"):
        wallet.load(path, "wrong horse")
    with pytest.raises(wallet.WalletError, match="passphrase is required"):
        wallet.load(path, None)
    tampered = json.loads(text)
    tampered["data"] = ("0" if tampered["data"][0] != "0" else "1") + tampered["data"][1:]
    path.write_text(json.dumps(tampered))
    with pytest.raises(wallet.WalletError):                 # tampering is detected too
        wallet.load(path, "correct horse")


def test_plaintext_is_upgraded(tmp_path, key):
    path = tmp_path / "w.json"
    wallet.save(path, key, None)
    assert not wallet.is_encrypted(path)
    assert wallet.load(path, None).address == key.address
    wallet.load(path, "now secret")                         # passing a passphrase encrypts it
    assert wallet.is_encrypted(path)
    assert wallet.load(path, "now secret").address == key.address


def test_node_uses_encrypted_wallet(tmp_path):
    from kozane.node import Node
    n = Node("regtest", tmp_path / "n", host="127.0.0.1", passphrase="node pass")
    address = n.key.address
    n.server.server_close()
    assert wallet.is_encrypted(tmp_path / "n" / "node.wallet.json")
    with pytest.raises(wallet.WalletError):
        Node("regtest", tmp_path / "n", host="127.0.0.1")
    again = Node("regtest", tmp_path / "n", host="127.0.0.1", passphrase="node pass")
    assert again.key.address == address
    again.server.server_close()
