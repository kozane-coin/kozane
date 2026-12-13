#!/usr/bin/env python3
"""Watch the testnet seed nodes and send an alert when something looks wrong.

    python3 testnet/monitor.py 203.0.113.1:19333 203.0.113.2:19333 203.0.113.3:19333

Standard library only. Every --interval seconds it reads /info from each node and checks:
  - the node answers                                  (down after 2 failed polls in a row)
  - all nodes have the same tip                      (alert if they differ for --split minutes)
  - a new block arrived recently                     (alert if none for --stall minutes)
  - memory use                                       (alert above --rss-mb)
  - the node's error counter                         (alert when it grows)
Alerts go to stdout, and to KOZANE_ALERT_WEBHOOK if set (Discord or Slack incoming webhook URL).
An alert is sent when a problem starts and again when it clears, not on every poll.
"""
import argparse
import json
import os
import time
import urllib.request


def fetch(node: str) -> dict:
    with urllib.request.urlopen(f"http://{node}/info", timeout=10) as r:
        return json.loads(r.read(1_000_000))


LABEL = "KOZANE"          # start of every alert; --label adds the network, e.g. "KOZANE MAINNET"


def alert(text: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + text
    print(line, flush=True)
    url = os.environ.get("KOZANE_ALERT_WEBHOOK")
    if url:
        try:
            text = f"[{LABEL}] {text}"
            body = json.dumps({"content": text, "text": text}).encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:
            print(f"(webhook failed: {e!r})", flush=True)


class Monitor:
    def __init__(self, nodes, split_min=10, stall_min=30, rss_mb=1500):
        self.nodes, self.split, self.stall, self.rss_mb = nodes, split_min * 60, stall_min * 60, rss_mb
        self.fails = {n: 0 for n in nodes}
        self.errors = {}
        self.active = set()          # problems currently alerted
        self.split_since = None

    def problem(self, key: str, is_bad: bool, text: str) -> None:
        if is_bad and key not in self.active:
            self.active.add(key)
            alert("PROBLEM " + text)
        elif not is_bad and key in self.active:
            self.active.discard(key)
            alert("OK " + text)

    def poll(self, now: float | None = None, fetch=fetch) -> None:
        now = time.time() if now is None else now
        infos = {}
        for n in self.nodes:
            try:
                infos[n] = fetch(n)
                self.fails[n] = 0
            except Exception:
                self.fails[n] += 1
            self.problem(f"down:{n}", self.fails[n] >= 2, f"{n} does not answer")
        for n, i in infos.items():
            self.problem(f"rss:{n}", i.get("rss_mb", 0) > self.rss_mb, f"{n} memory {i.get('rss_mb')} MB")
            errors = i.get("errors", 0)
            if errors > self.errors.get(n, errors):
                alert(f"PROBLEM {n} logged {errors - self.errors[n]} new error(s); see node.log")
            self.errors[n] = errors
        if infos:
            tips = {i["tip"] for i in infos.values()}
            if len(tips) > 1:
                self.split_since = self.split_since or now
            else:
                self.split_since = None
            heights = ", ".join(f"{n}={i['height']}" for n, i in infos.items())
            self.problem("split", self.split_since is not None and now - self.split_since >= self.split,
                         f"nodes disagree on the tip ({heights})")
            newest = max(i.get("tip_time", now) for i in infos.values())
            self.problem("stall", now - newest >= self.stall,
                         f"no new block for {int((now - newest) // 60)} minutes ({heights})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("nodes", nargs="+", help="HOST:PORT of each node")
    ap.add_argument("--interval", type=int, default=60, help="seconds between polls")
    ap.add_argument("--split", type=int, default=10, help="minutes of tip disagreement before alerting")
    ap.add_argument("--stall", type=int, default=30, help="minutes without a block before alerting")
    ap.add_argument("--rss-mb", type=int, default=1500, help="memory per node before alerting")
    ap.add_argument("--label", default="", help="a word added to every alert, to tell networks apart (e.g. MAINNET)")
    a = ap.parse_args()
    global LABEL
    LABEL = f"KOZANE {a.label}".strip()
    m = Monitor(a.nodes, a.split, a.stall, a.rss_mb)
    alert(f"monitor started for {len(a.nodes)} node(s)")
    while True:
        m.poll()
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
