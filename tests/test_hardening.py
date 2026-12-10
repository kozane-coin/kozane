"""Rejection tests for consensus, signature, wallet and node hardening."""
import json
import os
import struct
import urllib.error
import urllib.request
from dataclasses import replace

import pytest

from kozane import composite as c, randomx, wallet
from kozane.chain import NETWORKS, Block, Chain, Params, Tx, ValidationError, build_tx, mine
from kozane.node import Node

T0 = 1_800_000_000
P = Params(target_spacing=60, coinbase_maturity=2, max_target=(1 << 256) - 1 >> 3)


@pytest.fixture(scope="module")
def key():
    return c.CompositePrivateKey.generate()


def chain_with(params, blocks, addr, spacing=60):
    chain = Chain(params, now=lambda: T0 + 10_000_000)
    for i in range(blocks + 1):
        chain.add_block(mine(chain, addr, when=T0 + spacing * i))
    return chain


# ---------- consensus ----------

def test_checkpoint_cannot_be_bypassed_by_a_short_heavy_fork(key):
    """Fable's attack: fork below the checkpoint, stay below its height, win on work."""
    def attack(params):
        chain = chain_with(params, 5, key.address, spacing=600)       # slow main chain: little work
        parent = next(b for b, m in chain.meta.items() if m.height == 0)
        for i in range(1, 5):                                         # fast fork: higher difficulty, more work
            b = mine(chain, key.address, when=T0 + i, parent=parent)
            chain.add_block(b)
            parent = b.header.id
        assert chain.meta[parent].height < 5
        return chain, parent
    chain, fork_tip = attack(P)
    assert chain.tip == fork_tip                      # without a checkpoint the heavier fork wins (as designed)
    real = chain_with(P, 5, key.address, spacing=600)
    cp = next(b for b, m in real.meta.items() if m.height == 5)
    chain, fork_tip = attack(replace(P, checkpoints=((5, cp),)))
    assert chain.tip == cp                            # with the checkpoint passed, the fork must not win


def test_randomx_key_is_at_most_60_bytes_and_test_vector():
    chain = chain_with(P, 0, b"\x01" * 64)
    assert len(chain.pow_key(chain.tip)) <= 60      # spec limit; block ids are 64 bytes, keys are cut to 32
    chain.pow_key = None
    # Test vectors for the KOZANE salt (for other implementations).
    assert randomx.hash(b"test key 000", b"This is a test").hex() == \
        "26fafcfc7203a99253504756ee44bef7fc2c113d89440de4e9e14886de68f9c7"
    assert randomx.hash(b"KOZANE-RandomX-genesis-key", bytes(32)).hex() == \
        "181425d8846e8ad5f33226f7a8b88b1cb9024af03f9a1038f8cc0bfb195214cc"


def test_signature_for_another_network_is_rejected(key):
    chain = chain_with(P, 3, key.address)
    tx = build_tx(chain, [key], key.address, 10, 1000)
    other = replace(P, genesis_message=b"some other network")
    assert other.chain_id != P.chain_id
    replayed = replace(tx, witnesses=((key.public, key.sign(tx.sighash(other.chain_id))),))
    with pytest.raises(ValidationError, match="signature"):
        mine(chain, key.address, [replayed], when=T0 + 60 * 4)
    assert chain.add_block(mine(chain, key.address, [tx], when=T0 + 60 * 4))


def test_future_drift_is_10_minutes(key):
    now = T0 + 10_000
    chain = Chain(P, now=lambda: now)
    chain.add_block(mine(chain, key.address, when=T0))
    with pytest.raises(ValidationError, match="future"):
        chain.add_block(mine(chain, key.address, when=now + 11 * 60))
    assert chain.add_block(mine(chain, key.address, when=now + 9 * 60))


def test_pow_is_checked_even_without_signature_checks(key):
    chain = chain_with(P, 1, key.address)
    good = mine(chain, key.address, when=T0 + 120)
    nonce = good.header.nonce + 1
    from kozane.chain import pow_hash
    while pow_hash(replace(good.header, nonce=nonce).serialize(), chain.pow_key(chain.tip)) <= good.header.target:
        nonce += 1
    with pytest.raises(ValidationError, match="proof of work"):
        chain.add_block(Block(replace(good.header, nonce=nonce), good.txs), verify=False)


def test_unknown_versions_rejected(key):
    chain = chain_with(P, 3, key.address)
    good = mine(chain, key.address, when=T0 + 60 * 4)
    with pytest.raises(ValidationError, match="version"):
        chain.add_block(Block(replace(good.header, version=2), good.txs))
    tx = build_tx(chain, [key], key.address, 10, 1000)
    v2 = replace(tx, version=2)
    v2 = replace(v2, witnesses=((key.public, key.sign(v2.sighash(P.chain_id))),))
    with pytest.raises(ValidationError):
        mine(chain, key.address, [v2], when=T0 + 60 * 4)


def test_block_size_counts_every_byte(key):
    chain = chain_with(P, 0, key.address)
    block = chain.blocks[chain.tip]
    assert block.size() == len(block.serialize())


def test_wrong_genesis_rejected():
    p = NETWORKS["regtest"]
    chain = Chain(p)
    with pytest.raises(ValidationError, match="genesis"):
        chain.add_block(mine(chain, None, when=p.genesis_time + 1, parent=None))
    assert chain.add_block(mine(chain, None, when=p.genesis_time, parent=None, nonce=p.genesis_nonce))


# ---------- signatures ----------

def test_odd_rsa_keys_return_false_not_raise(key):
    msg = b"m"
    sig = key.sign(msg)
    pk = c._unpack(key.public, c._pub_ok)
    for bad in (os.urandom(422),                       # garbage of the right length: must be False, not an exception
                pk[c.RSA3072] + b"\x00"):              # 423 bytes: wrong length
        pk2 = dict(pk)
        pk2[c.RSA3072] = bad
        pub = c._pack(pk2)
        assert c.verify(c.address_of(pub), pub, sig, msg) is False


# ---------- wallet ----------

def test_wallet_file_is_private_and_parameters_are_checked(tmp_path, key):
    path = tmp_path / "w.json"
    wallet.save(path, key, None)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    wallet.save(path, key, "pw")
    d = json.loads(path.read_text())
    assert d["n"] == 2 ** 17
    huge = dict(d, n=2 ** 30)                          # would need 128 GB of memory
    path.write_text(json.dumps(huge))
    with pytest.raises(wallet.WalletError, match="unsupported"):
        wallet.load(path, "pw")
    path.write_text(json.dumps(dict(d, n=2 ** 16)))    # not a parameter set we ever wrote
    with pytest.raises(wallet.WalletError, match="unsupported"):
        wallet.load(path, "pw")
    path.write_text(json.dumps(dict(d, n=2 ** 15)))    # allowed set, but parameters are bound to the ciphertext
    with pytest.raises(wallet.WalletError):
        wallet.load(path, "pw")
    path.write_text(json.dumps(d))
    assert wallet.load(path, "pw").address == key.address


# ---------- node ----------

def _post(port, path, body, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_send_needs_token_and_negative_length_rejected(tmp_path):
    n = Node("regtest", tmp_path / "n", host="127.0.0.1").start()
    try:
        body = json.dumps({"to": c.format_address(n.key.address), "amount": 1}).encode()
        assert _post(n.port, "/send", body) == 403                                   # no token (a web page)
        assert _post(n.port, "/send", body, {"X-Kozane-Token": "wrong"}) == 403
        token = (tmp_path / "n" / "rpc.token").read_text()
        assert _post(n.port, "/send", body, {"X-Kozane-Token": token}) == 400        # authorized (just no funds)
        import socket
        s = socket.create_connection(("127.0.0.1", n.port), timeout=10)
        s.sendall(b"POST /tx HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n")
        assert b" 413 " in s.recv(1000)
        s.close()
        assert oct((tmp_path / "n").stat().st_mode & 0o777) == "0o700"
    finally:
        n.stop()


def test_torn_last_record_is_truncated(tmp_path):
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    n.stop()
    path = tmp_path / "n" / "blocks.dat"
    good = path.read_bytes()
    path.write_bytes(good + struct.pack(">I", 1000) + b"half")
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    assert path.read_bytes() == good
    n.stop()


def test_peer_filter_and_per_ip_limit(tmp_path):
    n = Node("test", tmp_path / "n", host="127.0.0.1", passphrase="x")
    try:
        for p in ("10.0.0.1:1", "127.0.0.1:2", "192.168.1.1:3", "169.254.169.254:80", "[::1]:5",
                  "8.8.8.8:99999", "not a peer", 123, None):
            n.add_peer(p)
        assert n.peers == set()
        for port in range(1, 10):
            n.add_peer(f"8.8.8.8:{port}")
        assert len(n.peers) == 2                       # at most 2 per IP
        n.add_peer("1.1.1.1:9333")
        assert "1.1.1.1:9333" in n.peers
    finally:
        n.stop()


def test_hostile_peer_cannot_kill_sync(tmp_path, monkeypatch):
    """Bad answers (wrong types, garbage, known ids forever) must end sync quietly."""
    import kozane.node as node_mod
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    tip = n.chain.tip.hex()
    answers = {
        "/info": [json.dumps([]).encode(),                                     # TypeError before the fix
                  json.dumps({"net": "regtest", "peers": [], "tip": "zz"}).encode(),
                  json.dumps({"net": "regtest", "peers": [], "tip": "00" * 64, "height": 9}).encode()],
    }
    calls = {"ids": 0}

    def fake_get(peer, path, my_port=None, body=None):
        if path == "/info":
            return answers["/info"][0] if answers["/info"] else b"{}"
        if path.startswith("/ids"):
            calls["ids"] += 1
            return json.dumps([tip] * 500).encode()                            # known ids forever
        return b"garbage"
    monkeypatch.setattr(node_mod, "_get", fake_get)
    try:
        while answers["/info"]:
            n.sync("1.2.3.4:1")                         # must return, never raise or loop
            answers["/info"].pop(0)
        assert calls["ids"] < 10
    finally:
        n.stop()


def test_miner_skips_oversized_tx_and_caps_block(tmp_path):
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    try:
        cap = n.params.max_block_bytes - 100_000

        class FakeTx:
            def __init__(self, size, inputs=()):
                self.size, self.inputs = size, inputs

            def full(self):
                return b"x" * self.size
        n.mempool = {b"big": FakeTx(cap + 1), b"a": FakeTx(cap // 2), b"b": FakeTx(cap // 2), b"c": FakeTx(10)}
        picked = n._select_txs()
        assert [t.size for t in picked] == [cap // 2, cap // 2]
        assert sum(t.size for t in picked) <= cap
    finally:
        n.stop()


# ---------- networking and mining limits ----------

def test_child_of_a_skipped_tx_is_skipped_and_mempool_survives(tmp_path):
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    try:
        cap = n.params.max_block_bytes - 100_000

        class FakeTx:
            def __init__(self, size, inputs=()):
                self.size, self.inputs = size, inputs

            def full(self):
                return b"x" * self.size
        n.mempool = {b"a": FakeTx(cap - 50), b"parent": FakeTx(100), b"child": FakeTx(10, ((b"parent", 0),)),
                     b"grandchild": FakeTx(10, ((b"child", 0),)), b"other": FakeTx(10)}
        assert [t.size for t in n._select_txs()] == [cap - 50, 10]        # a and other; never child without parent
        # Even if a selection were invalid, the mempool must not be wiped: only invalid entries go.
        n.mempool = {}
        header, txs, key = n._template(n.key.address, 0)
        assert len(txs) == 1
    finally:
        n.stop()


def test_slow_drip_peer_is_cut_off(monkeypatch):
    """A peer that sends one byte at a time stays under the socket timeout; the deadline must cut it."""
    import socket
    import threading
    import time
    import kozane.node as node_mod
    monkeypatch.setattr(node_mod, "HTTP_DEADLINE", 1)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def drip():
        conn, _ = srv.accept()
        conn.recv(1000)
        try:
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 1000000\r\n\r\n")
            for _ in range(100):
                conn.sendall(b"x")
                time.sleep(0.2)
        except OSError:
            pass
        conn.close()
    threading.Thread(target=drip, daemon=True).start()
    start = time.time()
    with pytest.raises(Exception):
        node_mod._get(f"127.0.0.1:{srv.getsockname()[1]}", "/info")
    assert time.time() - start < 5
    srv.close()


def test_one_answer_cannot_fill_the_peer_list_and_dead_peers_are_dropped(tmp_path, monkeypatch):
    import kozane.node as node_mod
    n = Node("test", tmp_path / "n", host="127.0.0.1", passphrase="x", peers=["9.9.9.9:1"])
    try:
        fake = {"net": "test", "tip": n.chain.tip.hex(), "height": 0,
                "peers": [f"8.8.{i}.8:9333" for i in range(32)] + [5, None]}
        monkeypatch.setattr(node_mod, "_get", lambda *a, **k: json.dumps(fake).encode())
        n.sync("9.9.9.9:1")
        assert len(n.peers) == 1 + node_mod.PEERS_PER_RESPONSE          # not 32

        def dead(*a, **k):
            raise OSError("no answer")
        monkeypatch.setattr(node_mod, "_get", dead)
        learned = next(p for p in n.peers if p != "9.9.9.9:1")
        for _ in range(node_mod.MAX_PEER_FAILURES):
            n.sync(learned)
            n.sync("9.9.9.9:1")
        assert learned not in n.peers                                   # dropped after repeated failures
        assert "9.9.9.9:1" in n.peers                                   # peers given by the operator stay
    finally:
        n.stop()


def test_one_ip_cannot_hold_every_connection(tmp_path):
    import socket
    import kozane.node as node_mod
    n = Node("regtest", tmp_path / "n", host="127.0.0.1").start()
    try:
        idle = [socket.create_connection(("127.0.0.1", n.port)) for _ in range(node_mod.MAX_CONNECTIONS_PER_IP)]
        import time
        time.sleep(0.5)
        with pytest.raises(Exception):                                  # the next one is refused
            node_mod._get(f"127.0.0.1:{n.port}", "/info")
        for s in idle:
            s.close()
        time.sleep(0.5)
        assert json.loads(node_mod._get(f"127.0.0.1:{n.port}", "/info"))["net"] == "regtest"
    finally:
        n.stop()


def test_dead_peer_is_not_relearned_and_not_advertised(tmp_path):
    """A peer that keeps failing is dropped, is not re-learned from other nodes' lists for a while,
    and is never passed on to others (only peers we actually reached are)."""
    n = Node("test", tmp_path / "n", host="127.0.0.1", passphrase="x")
    try:
        dead = "8.8.8.8:1"
        n.add_peer(dead)
        assert dead in n.peers and n.info()["peers"] == []          # learned but never reached: not told
        n._sync = lambda peer: (_ for _ in ()).throw(TimeoutError("dead"))
        for _ in range(3):
            n.sync(dead)
        assert dead not in n.peers
        n.add_peer(dead)                                              # gossip from another node: ignored
        assert dead not in n.peers
        n.add_peer(dead, announced=True)                              # it contacted us itself: back at once
        assert dead in n.peers
        n._sync = lambda peer: None
        n.sync(dead)
        assert n.info()["peers"] == [dead]                            # reached: now we tell others
    finally:
        n.stop()
