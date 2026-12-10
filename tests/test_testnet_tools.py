"""Testnet tools: runtime mining switch, the bot, /info fields, logging, the monitor and the bundle."""
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

from kozane import bot
from kozane.chain import COIN
from kozane.node import Node

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "testnet"))
import monitor  # noqa: E402


def wait(cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_mining_switch_bot_info_and_log(tmp_path):
    n = Node("regtest", tmp_path / "n", host="127.0.0.1").start()
    try:
        info = n.info()
        for key in ("version", "tip_time", "rss_mb", "warnings", "errors", "mining"):
            assert key in info
        assert info["rss_mb"] > 0 and info["errors"] == 0
        n.set_mining(True)
        assert wait(lambda: n.chain.height >= 4)
        n.set_mining(False)
        time.sleep(1.5)
        h = n.chain.height
        time.sleep(1.5)
        assert n.chain.height == h                       # really stopped
        n.set_mining(True)                               # and can start again
        assert wait(lambda: n.chain.height >= h + 2)
        n.set_mining(False)
        assert n.balance(n.key.address) >= COIN
        rng = random.Random(1)
        results = [bot.step(n, rng) for _ in range(12)]
        assert any(r.startswith(("sent", "mining", "skip")) for r in results)
        assert all(not r.startswith("Traceback") for r in results)
        assert "block" in (tmp_path / "n" / "node.log").read_text()
    finally:
        n.stop()


def test_bot_refuses_main():
    class Fake:
        net = "main"
    try:
        bot.start(Fake())
        assert False
    except SystemExit:
        pass


def test_monitor_alerts_on_down_split_stall_and_errors(capsys):
    m = monitor.Monitor(["a", "b"], split_min=10, stall_min=30)
    state = {"a": {"tip": "x", "height": 5, "tip_time": 1000, "errors": 0, "rss_mb": 100},
             "b": {"tip": "x", "height": 5, "tip_time": 1000, "errors": 0, "rss_mb": 100}}

    def fetch(n):
        if state[n] is None:
            raise OSError("down")
        return state[n]
    m.poll(1100, fetch)
    assert not m.active
    state["b"] = dict(state["b"], tip="y")               # disagreement: only after 10 minutes
    m.poll(1200, fetch)
    assert "split" not in m.active
    m.poll(1200 + 600, fetch)
    assert "split" in m.active
    state["b"] = dict(state["b"], tip="x", errors=2)
    m.poll(1900, fetch)
    assert "split" not in m.active
    m.poll(1000 + 31 * 60, fetch)
    assert "stall" in m.active
    state["a"] = None
    m.poll(3000, fetch)
    m.poll(3060, fetch)
    assert "down:a" in m.active
    out = capsys.readouterr().out
    assert "new error" in out and "OK nodes disagree" in out


def test_bundle_runs_as_one_file(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "testnet" / "build.py")], check=True, capture_output=True)
    bundle = ROOT / "dist" / "kozane-testnet" / "kozane.py"
    env = dict(os.environ, OQS_INSTALL_PATH=str(ROOT / ".venv" / "oqs"),
               KOZANE_RANDOMX_LIB=str(ROOT / ".venv" / "randomx" / "lib" / "librandomx.so"))
    r = subprocess.run([sys.executable, str(bundle), "selftest"], env=env, capture_output=True, text=True,
                       cwd=tmp_path, timeout=300)
    assert "selftest OK" in r.stdout, r.stderr
    # mining with worker processes must work from the single file too (spawned workers re-import it)
    p = subprocess.Popen([sys.executable, str(bundle), "node", "--net", "regtest", "--port", "0", "--mine",
                          "--threads", "2", "--datadir", str(tmp_path / "d")], env=env, cwd=tmp_path,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert wait(lambda: " block 3 " in (tmp_path / "d" / "node.log").read_text()
                    if (tmp_path / "d" / "node.log").exists() else False, timeout=120)
    finally:
        p.terminate()
        p.wait(timeout=30)
