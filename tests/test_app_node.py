"""Node features used by the desktop app: home connection mode, wallet summary, history, recent blocks."""
from kozane.chain import COIN
from kozane.node import Node

from test_node import wait


def test_home_mode_is_not_announced(tmp_path):
    """A node with announce=False syncs and relays, but peers never learn its address."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False,
                peers=[f"127.0.0.1:{a.port}"]).start()
    server = Node("regtest", tmp_path / "server", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start()
    try:
        assert wait(lambda: home.chain.height >= 3 and server.chain.height >= 3)
        assert f"127.0.0.1:{server.port}" in a.peers            # announcing node is remembered
        assert f"127.0.0.1:{home.port}" not in a.peers           # home node is not
        assert all(not p.endswith(f":{home.port}") for p in a.peers)
    finally:
        for n in (a, home, server):
            n.stop()


def test_wallet_summary_history_and_blocks(tmp_path):
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start()
    try:
        assert wait(lambda: a.wallet_summary()["spendable"] >= 20 * COIN)
        s = a.wallet_summary()
        with a.lock:
            assert s["spendable"] + s["immature"] == a.chain.balance(a.key.address)
        assert any(e["kind"] == "mined" and e["amount"] > 0 for e in a.history())

        a.send(b.key.address, 3 * COIN)
        assert wait(lambda: b.wallet_summary()["spendable"] == 3 * COIN)
        out = next(e for e in a.history() if e["kind"] == "out")
        assert out["amount"] < -3 * COIN + 1 and out["amount"] > -3 * COIN - COIN // 100   # 3 coins plus a small fee
        assert out["peer"].startswith("kz1") and out["confirmations"] >= 1
        got = [e for e in b.history() if e["kind"] == "in"]
        assert len(got) == 1 and got[0]["amount"] == 3 * COIN and got[0]["peer"].startswith("kz1")
        assert not [e for e in b.history() if e["kind"] in ("mined", "out")]   # b never mined or paid

        blocks = a.recent_blocks(3)
        assert len(blocks) == 3 and blocks[-1]["height"] >= a.chain.height - 1
        assert [x["height"] for x in blocks] == sorted(x["height"] for x in blocks)
        assert all(x["mine"] for x in blocks if x["height"] > 0)          # only a mines
        assert not any(x["mine"] for x in b.recent_blocks(3))
    finally:
        a.stop()
        b.stop()


def test_hash_counter_grows_while_mining(tmp_path):
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    try:
        assert wait(lambda: a.hashes > 0)
    finally:
        a.stop()
