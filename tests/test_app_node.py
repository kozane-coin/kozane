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


def test_app_says_when_no_server_answers(tmp_path, monkeypatch):
    """Testnet servers down (or the test period over): after a while the app state says so."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import kozane_app
    import kozane.__main__ as cli
    monkeypatch.setattr(kozane_app, "HOME", tmp_path)
    monkeypatch.setattr(kozane_app, "UNREACHABLE_AFTER", 1)
    monkeypatch.setitem(cli.SEEDS, "test", ["127.0.0.1:9"])     # nothing listens there
    monkeypatch.setattr(kozane_app.Api, "_check_latest", lambda self: None)
    api = kozane_app.Api()
    api._s["net"] = "test"
    assert "address" in api.create_wallet("")
    try:
        api._node.start()
        assert api.state()["unreachable"] is False             # not right away
        assert wait(lambda: api.state()["unreachable"], timeout=30)
        assert api.state()["peers"] == 0
    finally:
        api.shutdown()


def test_peer_counts_as_reached_during_a_long_catch_up(tmp_path, monkeypatch):
    """A peer that answered is reachable while its blocks are still being fetched (the app must not say "cannot connect")."""
    import threading
    from kozane import node as node_mod
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    assert wait(lambda: a.chain.height >= 2)
    a.set_mining(False)
    peer, hold, real = f"127.0.0.1:{a.port}", threading.Event(), node_mod._get

    def slow(p, path, *args):
        if path.startswith("/block/"):
            hold.wait(20)                          # the catch-up hangs on the first block
        return real(p, path, *args)
    monkeypatch.setattr(node_mod, "_get", slow)
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[peer]).start()
    try:
        assert wait(lambda: peer in b._good)       # reached, although no block has arrived yet
        assert b.chain.height < a.chain.height
        hold.set()
        assert wait(lambda: b.chain.height >= 2)
    finally:
        hold.set()
        for n in (a, b):
            n.stop()


def test_import_and_backup_are_owner_only_and_mainnet_refuses_plain_keys(tmp_path, monkeypatch):
    """Wallet files written by the app are 0600 from the start; an unencrypted key file is not taken in on the mainnet."""
    import os
    import stat
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import kozane_app
    from kozane import composite, wallet
    monkeypatch.setattr(kozane_app, "HOME", tmp_path / "home")
    monkeypatch.setattr(kozane_app.Api, "_check_latest", lambda self: None)
    import types
    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(OPEN_DIALOG=1, SAVE_DIALOG=2))   # no screen here
    mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
    key = composite.CompositePrivateKey.generate()
    plain, enc, backup = tmp_path / "plain.json", tmp_path / "enc.json", tmp_path / "backup.json"
    wallet.save(plain, key, None)
    wallet.save(enc, key, "long enough")
    os.chmod(plain, 0o644)
    backup.write_text("old backup")
    os.chmod(backup, 0o644)

    class Window:
        pick = None
        def create_file_dialog(self, *a, **k):
            return [str(self.pick)]
    api = kozane_app.Api()
    api._window = Window()

    api._s["net"] = "main"
    Window.pick = plain
    assert api.import_wallet() == {"error": "plain"}
    assert not api._wallet().exists()                          # nothing was written
    Window.pick = enc
    assert api.import_wallet() == {"encrypted": True}
    assert mode(api._wallet()) == 0o600
    assert wallet.load(api._wallet(), "long enough").address == key.address
    assert api.import_wallet() == {"error": "exists"}          # the managed wallet is never overwritten

    api._s["net"] = "test"
    Window.pick = plain
    assert api.import_wallet() == {"encrypted": False}
    assert mode(api._wallet()) == 0o600                        # although the source was 0644
    Window.pick = backup
    assert api.backup() == {"ok": True}
    assert mode(backup) == 0o600                               # also when it replaces an old 0644 backup
    assert wallet.load(backup, None).address == key.address
    Window.pick = tmp_path / "no-such-folder" / "b.json"
    assert api.backup() == {"error": "save"}


def test_catching_up_guess_only_in_the_first_rush():
    """Blocks pouring in right after the start mean "still fetching"; once that is over, a later burst does not."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import kozane_app
    api = kozane_app.Api.__new__(kozane_app.Api)
    api._started, api._catchup = 1000.0, {"done": False, "seen": False, "hist": []}
    assert api._catching_up(0, 1001) is False                      # nothing yet
    assert api._catching_up(40, 1003) is True                      # blocks pour in
    assert api._catching_up(300, 1015) is True
    assert api._catching_up(303, 1020) is True                     # still coming
    assert api._catching_up(303, 1041) is False                    # 20 quiet seconds: over
    assert api._catching_up(350, 1042) is False                    # a later burst is not taken for it
    quiet = kozane_app.Api.__new__(kozane_app.Api)
    quiet._started, quiet._catchup = 1000.0, {"done": False, "seen": False, "hist": []}
    assert quiet._catching_up(7, 1005) is False and quiet._catching_up(7, 1031) is False   # already up to date
    assert quiet._catching_up(30, 1033) is False                   # and it stays off


def test_found_counts_every_block_we_mined_not_only_the_shown_events(tmp_path):
    """FIXES 26: the count of blocks we found is over the whole chain. Receiving coins does not lower it."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start(mining=True)
    try:
        assert wait(lambda: a.chain.height >= 12 and b.wallet_summary()["spendable"] >= 3 * COIN)
        small = a.wallet_events(2)
        assert len(small["events"]) == 2                            # only two shown
        assert small["found"] == len([e for e in a.all_events() if e["kind"] == "mined"])
        assert small["found"] > 2                                   # but the count is not cut down to them
        assert small["mined_total"] == sum(e["amount"] for e in a.all_events() if e["kind"] == "mined")
        before = a.wallet_events(2)["found"]

        b.send(a.key.address, 2 * COIN)                             # an "in" event arrives
        assert wait(lambda: any(e["kind"] == "in" for e in a.all_events()))
        after = a.wallet_events(2)
        assert after["found"] >= before                              # it never pushes a mined block out of the count
        assert after["events"][0]["kind"] == "in"                    # even though it takes the newest slot
        assert a.history(5) == a.all_events()[:5]
    finally:
        for n in (a, b):
            n.stop()


def test_the_update_notice_asks_only_the_seeds_of_the_network_we_are_on(monkeypatch, tmp_path):
    """FIXES 27: on the mainnet the app must not compare itself with what a testnet seed announces."""
    import json as _json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import kozane_app

    assert kozane_app._parts("1.0.4-fast-test") == (1, 0, 4)        # a local build is not read as 1.0.0
    assert kozane_app._newer("1.0.4", "1.0.3") and not kozane_app._newer("1.0.0", "1.0.3")

    announced = {"test.example:1": "9.9.9", "main.example:1": "1.0.4", "main.example:2": "1.0.3"}
    asked = []

    class _Answer:
        def __init__(self, seed):
            self.seed = seed

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return _json.dumps({"app_latest": announced[self.seed]}).encode()

    def fake_open(url, timeout=0):
        seed = url[len("http://"):-len("/info")]
        asked.append(seed)
        if seed not in announced:
            raise OSError("down")
        return _Answer(seed)

    monkeypatch.setattr(kozane_app.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(kozane_app.time, "sleep", lambda s: (_ for _ in ()).throw(StopIteration))
    monkeypatch.setitem(__import__("kozane.__main__", fromlist=["SEEDS"]).SEEDS, "test", ["test.example:1"])
    monkeypatch.setitem(__import__("kozane.__main__", fromlist=["SEEDS"]).SEEDS, "main",
                        ["main.example:1", "main.example:2", "main.example:3"])

    api = kozane_app.Api.__new__(kozane_app.Api)
    api._latest, api._s = None, {"net": "main"}
    try:
        api._check_latest()
    except StopIteration:
        pass
    assert "test.example:1" not in asked                            # the other network is never asked
    assert api._latest == "1.0.4"                                   # the newest answer, and a dead seed is skipped
