"""KOZANE desktop app: the node from the kozane package plus an HTML screen (pywebview).

Run from source:  python app/kozane_app.py     Build:  app/build_win.py (Windows), app/build_mac.py (Mac)
The screen (app/ui/index.html) calls the methods of Api below through window.pywebview.api.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import sys
import threading
import time
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

APP_VERSION = "1.1.3"
LAUNCH_UTC = "2026-12-12T09:00:00Z"            # mainnet start (18:00 JST)
X_URL = "https://x.com/kozane_coin"
SITE_URL = "https://kozane.org/#download"
CONTACT = "kozane.info@gmail.com"
UNREACHABLE_AFTER = 45                          # seconds without any reachable node before saying so

FROZEN = getattr(sys, "frozen", False)
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
NATIVE = BASE / "native" if FROZEN else BASE / "dist" / ("mac-native" if MAC else "win-native")
UI = BASE / "ui" if FROZEN else BASE / "app" / "ui"
# Tell the kozane package where the native libraries are, before importing it (worker processes inherit this).
# On Linux there is no such folder: the libraries sit in .venv next to the kozane package, where it looks by itself.
_RX = NATIVE / ("librandomx.dylib" if MAC else "randomx.dll")
# Never on Linux outside a frozen build: dist/win-native there holds the files of the *Windows* build, and
# handing them to a Linux process (a mining worker inherits these) makes it fail to load the libraries at all.
if _RX.exists() and not (LINUX and not FROZEN):
    os.environ.setdefault("KOZANE_RANDOMX_LIB", str(_RX))
    os.environ.setdefault("OQS_INSTALL_PATH", str(NATIVE))
if not FROZEN:
    sys.path.insert(0, str(BASE))

HOME = (Path.home() / "Library" / "Application Support" if MAC
        else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) if LINUX
        else Path(os.environ.get("APPDATA", Path.home()))) / "KOZANE"


def _parts(v: str) -> tuple[int, int, int]:
    """1.0.4 -> (1, 0, 4). Anything that is not a number counts as 0, so a local build
    such as "1.0.4-fast-test" compares as 1.0.4 and not as 1.0.0."""
    out = []
    for piece in str(v).split(".")[:3]:
        digits = "".join(c for c in piece if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out + [0, 0, 0])[:3]        # type: ignore[return-value]


def _newer(a: str, b: str) -> bool:
    """Is version a newer than version b?"""
    return _parts(a) > _parts(b)


def _open_path(p: Path) -> None:
    if MAC or LINUX:
        import subprocess
        subprocess.run(["open" if MAC else "xdg-open", str(p)])
    else:
        os.startfile(p)


def _settings_path() -> Path:
    return HOME / "settings.json"


def load_settings() -> dict:
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(s: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    _settings_path().write_text(json.dumps(s, indent=1), encoding="utf-8")


def to_ito(text: str) -> int:
    from kozane.chain import COIN
    try:
        d = Decimal(str(text).strip().replace(",", ""))
    except InvalidOperation:
        raise ValueError("amount")
    if d <= 0 or d != d.quantize(Decimal("0.00000001")):
        raise ValueError("amount")
    return int(d * COIN)


class Api:
    """Everything the screen can ask for. Every method returns JSON-able data; errors come back as {"error": code}."""

    def __init__(self):
        self._s = load_settings()
        self._s.setdefault("net", "main" if self._mainnet_open() else "test")   # a fresh install opens on the mainnet once it exists
        self._s.setdefault("agreed", {})
        self._node = None
        self._window = None
        self._load_pct = 0         # how far reading blocks.dat is while the node starts, 0-100
        self._hr = (0.0, 0)          # (time, hashes) of the last poll, for the hashrate
        self._hashrate = 0.0
        self._hist_key = None
        self._hist = []
        self._found = 0            # blocks we mined on the whole chain, not just the events we show
        self._mined_total = 0
        self._latest = None
        threading.Thread(target=self._check_latest, daemon=True).start()

    # ----- helpers -----
    @property
    def _net(self) -> str:
        return self._s["net"]

    def _dir(self) -> Path:
        return HOME / self._net

    def _wallet(self) -> Path:
        return self._dir() / "node.wallet.json"

    def _save(self) -> None:
        save_settings(self._s)

    def _check_latest(self) -> None:
        """Ask the seeds of the network we are on for the newest app version (their /info "app_latest").
        Only those seeds: the other network's nodes announce whatever version they were deployed with,
        which is usually older, and comparing against it would hide every notice. Shown as a notice only."""
        from kozane.__main__ import SEEDS
        while True:
            net, best = self._net, None
            for seed in SEEDS[net]:
                try:
                    with urllib.request.urlopen(f"http://{seed}/info", timeout=10) as r:
                        v = json.loads(r.read(100_000)).get("app_latest")
                except Exception:
                    continue
                if isinstance(v, str) and len(v) < 20 and (best is None or _newer(v, best)):
                    best = v                      # the newest of the answers: one stale seed does not hold it back
            if self._net != net:                  # switched network while asking: that answer is not ours
                continue
            self._latest = best
            time.sleep(600)

    @staticmethod
    def _mainnet_open() -> bool:
        from kozane.chain import NETWORKS
        return bool(NETWORKS["main"].genesis_id)

    # ----- start-up flow -----
    def boot(self) -> dict:
        from kozane import wallet
        if os.environ.get("KOZANE_READY_FILE"):          # build check: the screen loaded and reached Python
            Path(os.environ["KOZANE_READY_FILE"]).write_text("ready", encoding="utf-8")
        if self._node:
            screen = "home"
        elif not self._s["agreed"].get(self._net):
            screen = "consent"
        elif "mode" not in self._s:
            screen = "mode"
        elif not self._wallet().exists():
            screen = "wallet"
        elif wallet.is_encrypted(self._wallet()):
            screen = "unlock"
        else:
            screen = "home" if not self.unlock("").get("error") else "unlock"
        return {"screen": screen, "net": self._net, "lang": self._s.get("lang"), "mode": self._s.get("mode", "home"),
                "cores": self._s.get("cores"), "cpus": os.cpu_count() or 2, "mainnet_open": self._mainnet_open(),
                "launch": LAUNCH_UTC, "version": APP_VERSION, "contact": CONTACT}

    def set_lang(self, lang: str) -> None:
        if lang in ("ja", "en"):
            self._s["lang"] = lang
            self._save()

    def agree(self) -> None:
        self._s["agreed"][self._net] = True
        self._save()

    def set_mode(self, mode: str) -> dict:
        if mode not in ("home", "server"):
            return {"error": "mode"}
        changed = self._s.get("mode") != mode
        self._s["mode"] = mode
        self._save()
        return {"restart": bool(self._node and changed)}

    def switch_net(self, net: str) -> dict:
        if net not in ("test", "main"):
            return {"error": "net"}
        if net == "main" and not self._mainnet_open():
            return {"wait": True}
        if net != self._net:
            if self._node:
                self._node.stop()
                self._node = None
            self._s["net"] = net
            self._latest = None                   # the other network announces its own version
            self._save()
        return self.boot()

    # ----- wallet -----
    def create_wallet(self, password: str) -> dict:
        if self._wallet().exists():
            return {"error": "exists"}
        if self._net == "main" and len(password) < 8:
            return {"error": "short"}
        return self._start(password or None)

    def unlock(self, password: str) -> dict:
        return self._start(password or None)

    def load_progress(self) -> int:
        """0-100 while the node is starting (reading its blocks back). The starting screen asks for it."""
        return self._load_pct

    def _start(self, passphrase: str | None) -> dict:
        from kozane.__main__ import DEFAULT_PORT, SEEDS
        from kozane.node import Node
        from kozane.wallet import WalletError
        if self._node:
            return {"address": self._node.info()["address"]}
        self._load_pct = 0
        server = self._s.get("mode") == "server"
        try:
            self._dir().mkdir(parents=True, exist_ok=True)
            self._node = Node(self._net, self._dir(), DEFAULT_PORT[self._net] if server else 0, SEEDS[self._net],
                             host="0.0.0.0" if server else "127.0.0.1", passphrase=passphrase, announce=server,
                             on_load=lambda f: setattr(self, "_load_pct", max(0, min(100, int(f * 100)))))
            self._started = time.time()
            self._catchup = {"done": False, "seen": False, "hist": []}
        except WalletError:
            return {"error": "password"}
        except OSError:
            return {"error": "port"}
        self._node.start()
        self._hr = (time.time(), 0)
        return {"address": self._node.info()["address"]}

    def _catching_up(self, height: int, now: float) -> bool:
        """A guess: right after the start, blocks pouring in much faster than one per 2 minutes mean we are still
        fetching the chain. Once that first rush is over it never says so again (later bursts may be real mining)."""
        c = self._catchup
        if c["done"]:
            return False
        c["hist"] = [(t, h) for t, h in c["hist"] if now - t <= 20] + [(now, height)]
        rush = height - c["hist"][0][1] >= 3                  # 3 or more blocks within 20 seconds
        c["seen"] = c["seen"] or rush
        if not rush and (c["seen"] or now - self._started > 30):   # the rush ended, or there never was one
            c["done"] = True
        return rush

    def _sync_percent(self, height: int) -> int:
        """How far along catching up is, 0-100, for the progress bar. The highest chain a peer has
        mentioned is only ever used for this bar, never for any decision, so a peer that lies about it
        can make the bar wrong and nothing else."""
        best = max(getattr(self._node, "best_height", 0), height)
        return 100 if best <= 0 else max(0, min(100, round(height * 100 / best)))

    def import_wallet(self) -> dict:
        import webview
        from kozane import wallet
        files = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=("Wallet (*.json)", "All files (*.*)"))
        if not files:
            return {"cancel": True}
        src = Path(files[0])
        try:
            text = src.read_text(encoding="utf-8")
            encrypted = bool(json.loads(text).get("encrypted"))
        except (OSError, ValueError, AttributeError):
            return {"error": "file"}
        if self._wallet().exists():
            return {"error": "exists"}
        if self._net == "main" and not encrypted:     # mainnet keys are never written unencrypted
            return {"error": "plain"}
        self._dir().mkdir(parents=True, exist_ok=True)
        wallet.write_private(self._wallet(), text)    # owner-only from the moment the file exists
        return {"encrypted": encrypted}

    def backup(self) -> dict:
        import webview
        from kozane import wallet
        name = f"kozane-{self._net}-wallet-{time.strftime('%Y%m%d')}.json"
        dest = self._window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name)
        if not dest:
            return {"cancel": True}
        dest = dest if isinstance(dest, str) else dest[0]
        try:                                          # owner-only, and an existing backup survives a failed write
            wallet.write_private(Path(dest), self._wallet().read_text(encoding="utf-8"))
        except OSError:
            return {"error": "save"}
        return {"ok": True}

    # ----- running node -----
    def state(self) -> dict:
        n = self._node
        if not n:
            return {"running": False}
        from kozane.chain import COIN
        info = n.info()
        now = time.time()
        t0, h0 = self._hr
        if now - t0 >= 2:
            self._hashrate = (n.hashes - h0) / (now - t0) if n.mining else 0.0
            self._hr = (now, n.hashes)
        with n.lock:
            tip = n.chain.tip
            target = n.chain.meta[tip].header.target
        with n._peer_lock:
            connected = len(n._good & n.peers)               # peers whose last sync worked
        key = (tip, info["mempool"])
        if key != self._hist_key:
            ev = n.wallet_events(100)
            self._hist, self._found, self._mined_total = ev["events"], ev["found"], ev["mined_total"]
            self._hist_key = key
        net_hr = (2 ** 256 / (target + 1)) / n.params.target_spacing      # expected hashes per block / spacing
        summary = n.wallet_summary()
        return {
            "running": True, "net": self._net, "address": info["address"], "height": info["height"], "tip": info["tip"],
            "tip_time": info["tip_time"], "now": now, "mempool": info["mempool"], "peers": connected,
            "mining": n.mining, "hashrate": self._hashrate, "net_hashrate": net_hr, "rss_mb": info["rss_mb"],
            "coin": COIN, "spendable": summary["spendable"], "immature": summary["immature"],
            "pending_out": summary["pending_out"], "pending_in": summary["pending_in"],
            "found": self._found, "mined_total": self._mined_total,
            "fast": n.fast, "fast_error": n.fast_error,
            "history": self._hist, "blocks": n.recent_blocks(40), "latest": self._latest,
            "app_version": APP_VERSION, "last_hash": n.last_hash if n.mining else "",
            "before_launch": n.mining and n.before_launch,
            "syncing": self._catching_up(info["height"], now),
            "sync_percent": self._sync_percent(info["height"]),
            # nobody reachable for a while: on testnet the servers are down or the test period is over
            "unreachable": connected == 0 and now - getattr(self, "_started", now) > UNREACHABLE_AFTER,
        }

    def set_mining(self, on: bool, cores: int, fast: bool = False) -> dict:
        """fast: one mining process whose `cores` threads share a 2 GB RandomX table. Asked for anew every
        time the app runs and never saved, so restarting the app always comes back in normal mode."""
        if not self._node:
            return {"error": "stopped"}
        cores = max(1, min(int(cores), os.cpu_count() or 1))
        self._s["cores"] = cores               # the number of CPUs is remembered; the fast switch is not
        self._save()
        if on and self._node._miner and self._node._miner.is_alive():
            return {"error": "busy"}           # previous round still finishing; the screen retries
        self._node.set_mining(bool(on), 1 if fast else cores, cores if fast else 0)
        return {"mining": self._node.mining}

    def send(self, to: str, amount: str) -> dict:
        from kozane import composite
        from kozane.chain import ValidationError
        if not self._node:
            return {"error": "stopped"}
        try:
            address = composite.parse_address(to.strip())
        except Exception:
            return {"error": "address"}
        try:
            ito = to_ito(amount)
        except ValueError:
            return {"error": "amount"}
        s = self._node.wallet_summary()
        if ito > s["spendable"] - s["pending_out"]:        # also stops absurd amounts before any work is done
            return {"error": "funds"}
        try:
            tx = self._node.send(address, ito)
        except (ValueError, ValidationError) as e:
            return {"error": "funds" if "insufficient" in str(e).lower() or "enough" in str(e).lower() else "rejected",
                    "detail": str(e)}
        except Exception as e:                              # never leave the screen waiting on an unanswered call
            return {"error": "rejected", "detail": f"{type(e).__name__}: {e}"}
        return {"txid": tx.txid.hex()}

    def open_folder(self) -> None:
        self._dir().mkdir(parents=True, exist_ok=True)
        _open_path(self._dir())

    def open_log(self) -> None:
        log = self._dir() / "node.log"
        if log.exists():
            _open_path(log)

    def open_x(self) -> None:
        import webbrowser
        webbrowser.open(X_URL)                          # fixed URL only; never one from the network

    def open_site(self) -> None:
        import webbrowser
        webbrowser.open(SITE_URL)                       # fixed URL only; never one from the network

    def copy(self, text: str) -> None:
        import shutil
        import subprocess
        if MAC:
            subprocess.run(["pbcopy"], input=str(text).encode())
        elif LINUX:                                     # Wayland first, then X11; whichever this desktop has
            for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
                if shutil.which(cmd[0]):
                    return subprocess.run(cmd, input=str(text).encode()) and None
        else:
            subprocess.run(["clip"], input=str(text).encode("utf-16-le"), creationflags=0x08000000)   # CREATE_NO_WINDOW

    def qr(self, text: str) -> str:
        """QR code of an address as an SVG string."""
        import io

        import segno
        buf = io.BytesIO()
        segno.make(text, error="m").save(buf, kind="svg", scale=5, border=2, xmldecl=False, svgns=True, omitsize=True)
        return buf.getvalue().decode()

    def shutdown(self) -> None:
        if self._node:
            self._node.stop()
            self._node = None


def selftest(out: str) -> None:
    """KOZANE.exe --selftest OUT: check the bundled libraries and multi-process mining, write the result to OUT."""
    import contextlib
    import io
    lines = []
    try:
        from kozane.__main__ import main as cli
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli(["selftest"])
        lines.append(buf.getvalue().strip())
        from kozane.node import _search
        with multiprocessing.get_context("spawn").Pool(2) as pool:
            res = pool.starmap(_search, [(b"\0" * 72, 0, b"k", 0, 5), (b"\0" * 72, 0, b"k", 5, 5)])
        lines.append(f"mining processes OK: {len(res)} results, hash {res[0][1][:16]}")
        lines.append("ALL OK")
    except BaseException as e:   # noqa: BLE001 - report everything
        lines.append(f"FAILED: {e!r}")
    Path(out).write_text("\n".join(lines), encoding="utf-8")


def unblock() -> None:
    """Remove the "downloaded from the internet" mark from the app's own DLLs.

    Windows marks files unpacked from a downloaded zip, and .NET Framework then refuses to load
    pythonnet's Python.Runtime.dll, so the window cannot open. The user already chose to run this app.
    """
    if not (FROZEN and sys.platform == "win32"):
        return
    for p in BASE.rglob("*.dll"):
        try:
            os.remove(f"{p}:Zone.Identifier")
        except OSError:
            pass


def main() -> None:
    multiprocessing.freeze_support()
    if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
        return selftest(sys.argv[2])
    unblock()
    import webview
    api = Api()
    window = webview.create_window("KOZANE", str(UI / "index.html"), js_api=api, width=1280, height=880,
                                   min_size=(1000, 700), background_color="#f6f7f9")
    api._window = window
    window.events.closing += api.shutdown
    webview.start(debug=bool(os.environ.get("KOZANE_DEBUG")))
    api.shutdown()
    os._exit(0)                                         # do not wait for daemon threads or miner processes


if __name__ == "__main__":
    main()
