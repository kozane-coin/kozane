/* Fake backend for previewing the screen in a normal browser (no pywebview). Same methods as Api in kozane_app.py. */
const MOCK = (() => {
  const COIN = 1e8;
  const hex = (n) => [...crypto.getRandomValues(new Uint8Array(n))].map(b => b.toString(16).padStart(2, "0")).join("");
  const B32 = "0123456789abcdef";
  const addr = () => "kz1" + [...crypto.getRandomValues(new Uint8Array(136))].map(b => B32[b % 16]).join("");
  const KEY = "kz-mock";
  const st = JSON.parse(localStorage.getItem(KEY) || "{}");
  const save = () => localStorage.setItem(KEY, JSON.stringify(st));
  st.net = st.net || "test"; st.agreed = st.agreed || {};
  const now = () => Date.now() / 1000;
  const S = { running: false, address: st.address || addr(), height: 1287, mining: false, hashes: 0, cores: 2,
    spendable: 1234.5678 * COIN, immature: 100 * COIN, mempool: 2, tipTime: now() - 3, tip: hex(32), blocks: [], history: [] };
  for (let i = 40; i > 0; i--) S.blocks.push({ height: S.height - i + 1, id: hex(32), time: now() - i * 120, txs: 1, mine: i === 7 || i === 15 });
  const t0 = now();
  S.history = [
    { kind: "mined", amount: 50 * COIN, peer: "", height: S.height - 3, time: t0 - 400 },
    { kind: "in", amount: 120.5 * COIN, peer: addr(), height: S.height - 40, time: t0 - 5000 },
    { kind: "out", amount: -25 * COIN, peer: addr(), height: S.height - 78, time: t0 - 9500 },
    { kind: "mined", amount: 50 * COIN, peer: "", height: S.height - 151, time: t0 - 18000 },
  ];
  setInterval(() => {                            // a new block every ~10 s
    if (!S.running || now() - S.tipTime < 8 + Math.random() * 5) return;
    const mine = S.mining && Math.random() < 0.35;
    S.height++; S.tip = hex(32); S.tipTime = now(); S.mempool = Math.floor(Math.random() * 4);
    S.blocks.push({ height: S.height, id: S.tip, time: S.tipTime, txs: 1, mine }); S.blocks.shift();
    S.history.forEach(e => { if (e.height == null) e.height = S.height; });
    if (mine) { S.immature += 50 * COIN; S.history.unshift({ kind: "mined", amount: 50 * COIN, peer: "", height: S.height, time: S.tipTime }); }
  }, 1000);
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  return {
    async boot() {
      let screen = S.running ? "home" : !st.agreed[st.net] ? "consent" : !st.mode ? "mode" : !st.wallet ? "wallet" : "unlock";
      return { screen, net: st.net, lang: st.lang, mode: st.mode || "home", cores: st.cores, cpus: 8, mainnet_open: false,
               launch: "2026-12-12T09:00:00Z", version: "0.1.0 (demo)", contact: "kozane.info@gmail.com", demo: true };
    },
    async set_lang(l) { st.lang = l; save(); },
    async agree() { st.agreed[st.net] = true; save(); },
    async set_mode(m) { const r = { restart: S.running && st.mode !== m }; st.mode = m; save(); return r; },
    async switch_net(n) { if (n === "main") return { wait: true }; return this.boot(); },
    async create_wallet(pw) { await sleep(1800); st.wallet = true; st.address = S.address; save(); S.running = true; return { address: S.address }; },
    async unlock(pw) { await sleep(400); S.running = true; return { address: S.address }; },
    async import_wallet() { await sleep(300); st.wallet = true; save(); return { encrypted: true }; },
    async backup() { return { ok: true }; },
    async state() {
      if (!S.running) return { running: false };
      const hr = S.mining ? S.cores * 105 * (0.9 + Math.random() * 0.2) : 0;
      return { running: true, net: st.net, address: S.address, height: S.height, tip: S.tip, tip_time: S.tipTime, now: now(),
        mempool: S.mempool, peers: 4, mining: S.mining, hashrate: hr, net_hashrate: 12400 + Math.random() * 800 + hr, rss_mb: 600 + (S.mining ? 300 * S.cores : 0),
        coin: COIN, spendable: S.spendable, immature: S.immature, pending_out: 0, pending_in: 0,
        found: S.history.filter(e => e.kind === "mined").length,
        history: S.history.map(e => ({ ...e, confirmations: e.height == null ? 0 : S.height - e.height + 1 })),
        blocks: S.blocks, latest: null, app_version: "0.1.0", last_hash: S.mining ? hex(32) : "" };
    },
    async set_mining(on, cores) { S.mining = on; S.cores = cores; st.cores = cores; save(); return { mining: on }; },
    async send(to, amount) {
      await sleep(1600);
      const ito = Math.round(parseFloat(amount) * COIN);
      if (ito + 30000 > S.spendable) return { error: "funds" };
      S.spendable -= ito + 30000; S.mempool++;
      S.history.unshift({ kind: "out", amount: -(ito + 30000), peer: to, height: null, time: null });
      return { txid: hex(32) };
    },
    async qr(text) { return ""; },
    async copy(text) { navigator.clipboard?.writeText(text); },
    async open_folder() {}, async open_log() {}, async open_x() { window.open("https://x.com/kozane_coin", "_blank"); }, async open_site() { window.open("https://kozane.org/#download", "_blank"); },
    reset() { localStorage.removeItem(KEY); location.reload(); },
    mainFirst() { document.body.classList.remove("testnet"); },
  };
})();
