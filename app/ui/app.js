"use strict";
/* Screen logic. B is the backend: window.pywebview.api in the app, MOCK in a plain browser. */
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
let B = null, BOOT = {}, ST = null, COIN = 1e8;
const fmt = (ito, d = 8) => (ito / COIN).toLocaleString(LANG === "ja" ? "ja-JP" : "en-US", { minimumFractionDigits: d, maximumFractionDigits: 8 });
const short = (a) => a ? a.slice(0, 10) + "…" + a.slice(-6) : "";
const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
function toast(msg) { const e = $("#toast"); e.textContent = msg; e.classList.add("on"); clearTimeout(toast.t); toast.t = setTimeout(() => e.classList.remove("on"), 3200); }
function unit(hps) { return hps >= 1e9 ? [hps / 1e9, "GH/s"] : hps >= 1e6 ? [hps / 1e6, "MH/s"] : hps >= 1e3 ? [hps / 1e3, "kH/s"] : [hps, "H/s"]; }

/* ---------- navigation ---------- */
function go(id) {
  $$(".screen").forEach(s => s.classList.toggle("on", s.id === id));
  if (id === "s-home") renderMineButton();
}
async function route(boot) {
  BOOT = boot || await B.boot();
  if (!LANG_SET) { LANG = BOOT.lang || (navigator.language.startsWith("ja") ? "ja" : "en"); LANG_SET = true; applyLang(); }
  document.body.classList.toggle("testnet", BOOT.net === "test");
  $$("#netSeg button").forEach(b => b.className = b.dataset.net === BOOT.net ? "on " + BOOT.net : "");
  $("#pwRule").textContent = t(BOOT.net === "main" ? "pw.main" : "pw.test");
  $("#cores").max = BOOT.cpus; $("#cores").value = BOOT.cores || Math.max(1, Math.floor(BOOT.cpus / 2)); coresText();
  $("#ver").textContent = BOOT.version; $("#contact").textContent = BOOT.contact;
  $$("#modeSeg button").forEach(b => b.className = b.dataset.m === BOOT.mode ? "on" : "");
  $("#demo").style.display = BOOT.demo ? "flex" : "none";
  $("#demoNote").textContent = BOOT.demo ? t("demo.note") : "";
  const screen = { consent: "s-consent-" + BOOT.net, mode: "s-mode", wallet: "s-wallet", unlock: "s-unlock", home: "s-home" }[BOOT.screen];
  go(screen);
}
let LANG_SET = false;
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-go]"); if (g) go(g.dataset.go);
  const c = e.target.closest("[data-close]"); if (c) c.closest(".scrim").classList.remove("on");
  if (e.target.classList.contains("scrim")) e.target.classList.remove("on");
  const l = e.target.closest("[data-lang]"); if (l) { LANG = l.dataset.lang; applyLang(); B.set_lang(LANG); rerender(); }
});
const open = (id) => $(id).classList.add("on");
function rerender() { coresText(); renderMineButton(); if (ST) render(ST, true); $("#pwRule").textContent = t(BOOT.net === "main" ? "pw.main" : "pw.test"); }

/* ---------- consent, mode, wallet ---------- */
$$(".checks").forEach(group => {
  const boxes = [...group.querySelectorAll("input")], btn = group.parentElement.querySelector(".agree");
  boxes.forEach(b => b.addEventListener("change", () => btn.disabled = !boxes.every(x => x.checked)));
  btn.onclick = async () => { await B.agree(); route(); };
});
function pick(group) { $$(`[data-${group}]`).forEach(b => b.onclick = () => $$(`[data-${group}]`).forEach(x => x.classList.toggle("sel", x === b))); }
pick("mode"); pick("wallet");
$("#modeNext").onclick = async () => { await B.set_mode($("[data-mode].sel").dataset.mode); route(); };
$("#walletBack").onclick = () => go("s-mode");
$("#walletNext").onclick = async () => {
  $("#walletErr").textContent = "";
  if ($("[data-wallet].sel").dataset.wallet === "new") return go("s-create");
  const r = await B.import_wallet();
  if (r.cancel) return;
  if (r.error) { $("#walletErr").textContent = t("e." + r.error); return; }
  if (r.encrypted) return go("s-unlock");
  await startNode(() => B.unlock(""));
};
$("#create").onclick = async () => {
  const p1 = $("#pw1").value, p2 = $("#pw2").value;
  if (p1 !== p2) { $("#pwErr").textContent = t("pw.mismatch"); return; }
  if (BOOT.net === "main" && p1.length < 8) { $("#pwErr").textContent = t("pw.short"); return; }
  $("#pwErr").textContent = ""; $("#create").disabled = true; $("#keygen").style.display = "grid";
  const kgs = $$(".kg"); kgs.forEach(k => k.className = "kg");
  const show = (async () => { for (const k of kgs) { k.className = "kg run"; await new Promise(r => setTimeout(r, 450 + Math.random() * 500)); k.className = "kg done"; } })();
  const [r] = await Promise.all([B.create_wallet(p1), show]);   // keys are ready in under a second; let each layer be seen
  $("#create").disabled = false; $("#pw1").value = $("#pw2").value = "";
  if (r.error) { $("#pwErr").textContent = t(r.error === "short" ? "pw.short" : "e." + r.error); return; }
  $("#bkAddr").textContent = r.address;
  setTimeout(() => go("s-backup"), 300);
};
$("#backupBtn").onclick = $("#backup2").onclick = async () => { const r = await B.backup(); if (r.ok) toast(t("saved")); else if (r.error) toast(t("e." + r.error)); };
$("#toHome").onclick = () => { go("s-home"); poll(); };
async function startNode(fn) {
  go("s-loading");
  const bar = $("#s-loading .loadbar"), showLoad = n => { $("#loadFill").style.width = n + "%"; $("#loadPct").textContent = n + "%"; };
  bar.classList.add("pct"); showLoad(0);
  const tick = setInterval(async () => { try { showLoad(await B.load_progress()); } catch (e) { /* an older backend: stays at 0% */ } }, 400);
  const r = await fn();
  clearInterval(tick);
  if (r.error) { go("s-unlock"); $("#unlockErr").textContent = t(r.error === "password" ? "ul.bad" : "e." + r.error); return; }
  $("#unlockErr").textContent = ""; go("s-home"); poll();
}
$("#unlock").onclick = () => { const pw = $("#unlockPw").value; $("#unlockPw").value = ""; startNode(() => B.unlock(pw)); };
$("#unlockPw").addEventListener("keydown", e => { if (e.key === "Enter") $("#unlock").click(); });

/* ---------- home ---------- */
let lastHeight = null, lastFound = null;
const hrHist = [];
async function poll() {
  clearTimeout(poll.t);
  try { const s = await B.state(); if (s.running) render(s); } catch (e) { console.error(e); }
  poll.t = setTimeout(poll, 1000);
}
function render(s, langOnly = false) {
  ST = s; COIN = s.coin;
  const live = s.peers > 0;
  $("#netcard").classList.toggle("live", live);
  $("#liveBadge").style.visibility = live ? "visible" : "hidden";
  $("#netdot").style.background = live ? "" : "var(--warn)";
  $("#peerTxt").innerHTML = live ? t("peers", s.peers) : `<span class="offline">${t("offline")}</span>`;
  $("#unreach").classList.toggle("on", !!s.unreachable);
  if (s.unreachable) $("#unreach").innerHTML = t(s.net === "test" ? "unreach.test" : "unreach.main");
  // 1.0.4 -> [1, 0, 4]. Non-digits count as 0, so a local build like "1.0.4-fast-test" compares as 1.0.4.
  const ver = v => { const p = String(v).split(".").slice(0, 3).map(x => parseInt(x.replace(/\D/g, ""), 10) || 0); while (p.length < 3) p.push(0); return p; };
  const newer = (a, b) => { a = ver(a); b = ver(b); for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] > b[i]; return false; };
  $("#update").classList.toggle("on", !!(s.latest && newer(s.latest, s.app_version)));   // only when the seeds announce a newer one
  if (s.latest) $("#update").innerHTML = t("update", String(s.latest).replace(/[^0-9.]/g, ""));   // digits only: the text comes from the network
  const shown = s.spendable - s.pending_out + s.pending_in;
  $("#bal").textContent = fmt(shown);
  $("#immature").textContent = fmt(s.immature, 0);
  $("#pendingLine").textContent = s.pending_in || s.pending_out ? t("pending", fmt(s.pending_in - s.pending_out, 0)) : "";
  $("#addrShort").textContent = short(s.address);
  $("#height").textContent = s.height.toLocaleString();
  $("#tip").textContent = s.tip.slice(0, 32) + "…";
  const age = Math.max(0, Math.round(s.now - s.tip_time));
  $("#ago").textContent = t("ago", age < 120 ? t("sec", age) : t("min", Math.floor(age / 60)));
  const [nv, nu] = unit(s.net_hashrate); $("#nethr").textContent = nv.toFixed(1); $("#nethrUnit").textContent = nu;
  $("#mempool").textContent = s.mempool;
  // mining
  const [hv, hu] = unit(s.hashrate); $("#hr").textContent = hu === "H/s" ? Math.round(hv) : hv.toFixed(2); $("#hrUnit").textContent = hu;
  $("#found").textContent = s.found;
  if (s.fast_error && FAST) { FAST = false; renderFast(); toast(t("fast.failed")); }      // not enough memory: it went on in normal mode
  else if (FAST && s.fast && !FAST_SAID) { FAST_SAID = true; toast(t("fast.now")); }      // the table is built and it is hashing
  $("#mem").textContent = (s.rss_mb / 1024).toFixed(1);
  if (s.mining && s.hashrate > 0) {
    const sec = s.net_hashrate * 120 / s.hashrate;
    $("#eta").textContent = sec < 3600 ? t("eta.m", Math.max(1, Math.round(sec / 60))) : sec < 86400 * 2 ? t("eta.h", Math.round(sec / 3600)) : t("eta.d", Math.round(sec / 86400));
  } else $("#eta").textContent = "—";
  if (s.mining !== MINING) { MINING = s.mining; renderMineButton(); }
  if (!langOnly) {
    hrHist.push(s.hashrate); if (hrHist.length > 60) hrHist.shift();
    const max = Math.max(1, ...hrHist) * 1.15;
    $("#spark polyline").setAttribute("points", hrHist.map((v, i) => `${(i / 59) * 300},${38 - (v / max) * 34}`).join(" "));
    if (s.last_hash) scramble(s.last_hash);
    plates(s.blocks);
    if (lastFound !== null && s.found > lastFound) toast(t("m.found", fmt(5000000000, 0)));
    lastFound = s.found;
  }
  const pct = (s.sync_percent === undefined ? 100 : s.sync_percent) + "%";       // catching up: just how far along, nothing else
  $("#syncbar").classList.toggle("on", !!s.syncing);
  $("#syncFill").style.width = pct;
  $("#syncPct").textContent = pct;
  if (!s.mining) $("#hashfeed").textContent = t(s.syncing ? "m.syncing" : "m.feed");
  else if (s.before_launch) $("#hashfeed").textContent = t("m.prelaunch");
  history(s);
}
function history(s) {
  const rows = s.history.map(h => {
    const when = h.time ? new Date(h.time * 1000).toLocaleString(LANG === "ja" ? "ja-JP" : "en-US", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
    const st = h.confirmations === 0 ? `<span class="pill wait">${t("st.wait")}</span>` : h.confirmations < 6 ? `<span class="pill wait">${t("st.n", h.confirmations)}</span>` : `<span class="pill ok">${t("st.ok")}</span>`;
    const peer = h.kind === "mined" ? t("reward") : esc(short(h.peer));
    return `<tr><td class="dim">${when}</td><td><span class="kind ${h.kind}"><i></i>${t("k." + h.kind)}</span></td>
      <td class="amt ${h.amount > 0 ? "pos" : "neg"}">${h.amount > 0 ? "+" : ""}${fmt(h.amount)}</td>
      <td class="mono dim" style="font-size:12px">${peer}</td><td>${st}</td></tr>`;
  }).join("");
  if ($("#hist").innerHTML !== rows) $("#hist").innerHTML = rows;
  $("#histEmpty").style.display = s.history.length ? "none" : "block";
}

/* block stream (kozane plates) */
function plate(b, animate) {
  const p = document.createElement("div");
  p.className = "plate" + (b.mine ? " mine" : "") + (animate ? " born" : "");
  p.innerHTML = `<span>${String(b.height).slice(-4)}</span>`;
  p.title = `${t("height")} ${b.height}\n${b.id.slice(0, 16)}…`;
  p.dataset.h = b.height;
  return p;
}
function plates(blocks) {
  const box = $("#plates");
  if (!blocks.length) return;
  const top = blocks[blocks.length - 1].height;
  const newer = blocks.filter(b => lastHeight !== null && b.height > lastHeight);
  if (lastHeight === null || newer.length > 3 || top < lastHeight || box.lastChild?.dataset.h != lastHeight) {
    box.innerHTML = ""; blocks.forEach(b => box.appendChild(plate(b, false)));          // first time, jump or reorg
  } else if (newer.length) {
    newer.forEach((b, i) => { const p = plate(b, true); if (i) p.style.animationDelay = `${1.1 + i * .25}s`; box.appendChild(p); });   // the row makes room, then the new plate drops in from above
    const step = (box.lastChild.offsetWidth + 5) * newer.length;   // the row grows left: start shifted back, glide in
    box.classList.remove("slide"); box.style.transform = `translateX(${step}px)`; void box.offsetWidth;
    box.classList.add("slide"); box.style.transform = "translateX(0)";
    const el = $("#height"); el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 120);
    while (box.children.length > 48) box.firstChild.remove();
  }
  lastHeight = top;
}
setInterval(() => {   // while the network is alive, a random plate's lacing glints now and then
  const ps = $("#plates").children; if (!ps.length || !$("#netcard").classList.contains("live")) return;
  const p = ps[Math.max(0, ps.length - 1 - Math.floor(Math.random() * 20))];
  p.classList.remove("twinkle"); void p.offsetWidth; p.classList.add("twinkle");
}, 700);

/* the latest hash, revealed with a short scramble */
function scramble(h) {
  const target = h.slice(0, 48), hexd = "0123456789abcdef"; let n = 0;
  clearInterval(scramble.t);
  scramble.t = setInterval(() => {
    n += 4;
    $("#hashfeed").innerHTML = "hash <b>" + target.slice(0, n) + "</b>" + [...target.slice(n)].map(() => hexd[Math.random() * 16 | 0]).join("") + "…";
    if (n >= target.length) clearInterval(scramble.t);
  }, 40);
}

/* mining */
let MINING = false;
function coresText() { $("#coresTxt").textContent = `${$("#cores").value} / ${$("#cores").max}`; }
function renderMineButton() {
  $("#power").classList.toggle("on", MINING); $("#minecard").classList.toggle("on", MINING);
  $("#mineState").classList.toggle("on", MINING);
  $("#mineState span").textContent = t(MINING ? "m.on" : "m.off");
  $("#power span").textContent = t(MINING ? "m.stop" : "m.start");
  $("#cores").disabled = MINING;
  if (typeof renderFast === "function") renderFast();
}
$("#cores").oninput = coresText;
/* the CPU slider is locked while mining: say so when the pointer comes to it */
$(".cores:not(.fastrow)").onmouseenter = $(".cores:not(.fastrow)").onclick = () => { if (MINING) toast(t("m.locked")); };
$("#power").onclick = async () => {
  if (!MINING && ST && ST.syncing) return toast(t("m.syncing"));
  const on = !MINING, cores = +$("#cores").value;
  const r = await B.set_mining(on, cores, on && FAST);
  if (r.error === "busy") return toast(t("m.busy"));
  if (r.error) return;
  MINING = r.mining; renderMineButton(); hrHist.length = 0;
  if (MINING && FAST) toast(t("fast.ready"));
  else toast(MINING ? t("m.started", cores) : t("m.stopped"));
};

/* fast mode: asked for each time the app runs, never remembered, so a restart always comes back to normal mode */
let FAST = false, FAST_SAID = false;
function renderFast() {
  $("#fastSw").classList.toggle("on", FAST);
  $("#fastSw").setAttribute("aria-checked", FAST ? "true" : "false");
  $("#fastSw").disabled = MINING;
  $("#fastTxt").textContent = t(FAST ? "fast.on" : "fast.off");
}
$("#fastSw").onclick = () => {
  if (MINING) return toast(t("fast.locked"));
  if (FAST) { FAST = false; renderFast(); return toast(t("fast.back")); }
  $("#m-fast").classList.add("on");
};
$("#fastGo").onclick = () => {
  $("#m-fast").classList.remove("on");
  FAST = true; FAST_SAID = false; renderFast();
};

/* network switch */
$$("#netSeg button").forEach(b => b.onclick = async () => {
  if (b.dataset.net === BOOT.net) return;
  const r = await B.switch_net(b.dataset.net);
  if (r.wait) { open("#m-wait"); countdown(); return; }
  clearTimeout(poll.t); lastHeight = null; ST = null; route(r);
  if (r.screen === "home") poll();
});
function countdown() {
  const left = Math.max(0, Date.parse(BOOT.launch) - Date.now()) / 1000;
  $("#cd-d").textContent = Math.floor(left / 86400); $("#cd-h").textContent = Math.floor(left % 86400 / 3600);
  $("#cd-m").textContent = Math.floor(left % 3600 / 60); $("#cd-s").textContent = Math.floor(left % 60);
}
setInterval(() => { if ($("#m-wait").classList.contains("on")) countdown(); }, 1000);
$("#xlink").onclick = (e) => { e.preventDefault(); B.open_x(); };
$("#update").onclick = () => B.open_site();

/* settings */
$("#gear").onclick = () => open("#m-set");
$$("#modeSeg button").forEach(b => b.onclick = async () => {
  const r = await B.set_mode(b.dataset.m); BOOT.mode = b.dataset.m;
  $$("#modeSeg button").forEach(x => x.className = x === b ? "on" : "");
  if (r.restart) toast(t("mode.restart"));
});
$("#openDir").onclick = () => B.open_folder();
$("#openLog").onclick = () => B.open_log();

/* receive */
$("#recvBtn").onclick = async () => {
  $("#fullAddr").textContent = ST.address; $("#qr").innerHTML = await B.qr(ST.address) || "<span class='faint'>QR</span>"; open("#m-recv");
};
$("#copy").onclick = $("#copy2").onclick = () => { B.copy(ST.address); toast(t("copied")); };

/* send */
const ADDR = /^kz1[0-9a-f]{40,}$/, FEE_EST = 30000;   // about 0.0003 KOZN, as the form says
$("#sendBtn").onclick = () => {
  $("#sendForm").style.display = ""; $("#sendConfirm").style.display = "none"; $("#sendDone").style.display = "none";
  $("#avail").textContent = fmt(ST.spendable - ST.pending_out); $("#to").value = ""; $("#amt").value = "";
  $("#toErr").textContent = $("#amtErr").textContent = $("#sendErr").textContent = "";
  $$(".layer").forEach(l => l.classList.remove("done")); open("#m-send");
};
$("#sendNext").onclick = () => {
  const to = $("#to").value.trim(), amt = $("#amt").value.trim();
  $("#toErr").textContent = !ADDR.test(to) ? t("s.badaddr") : to === ST.address ? t("s.self") : "";
  $("#amtErr").textContent = /^\d+(\.\d{1,8})?$/.test(amt) && parseFloat(amt) > 0 ? "" : t("s.badamt");
  if (!$("#amtErr").textContent && Math.round(parseFloat(amt) * 1e8) + FEE_EST > ST.spendable - ST.pending_out) $("#amtErr").textContent = t("s.funds");
  if ($("#toErr").textContent || $("#amtErr").textContent) return;
  $("#cTo").textContent = short(to); $("#cAmt").textContent = amt + " KOZN";
  $("#sendForm").style.display = "none"; $("#sendConfirm").style.display = "";
};
$("#sendBack").onclick = () => { $("#sendForm").style.display = ""; $("#sendConfirm").style.display = "none"; };
$("#sendGo").onclick = async () => {
  const go_ = $("#sendGo"); go_.disabled = true; go_.textContent = t("s.signing"); $("#sendErr").textContent = "";
  const layers = $$(".layer"); let i = 0;
  const anim = setInterval(() => { if (i < layers.length - 1) layers[i++].classList.add("done"); }, 350);
  let r;
  try { r = await B.send($("#to").value.trim(), $("#amt").value.trim()); }
  catch (e) { r = { error: "rejected", detail: String(e && e.message || e) }; }   // a failed call must not leave the button stuck
  clearInterval(anim);
  go_.disabled = false; go_.textContent = t("s.go");
  if (r.error) { layers.forEach(l => l.classList.remove("done")); $("#sendErr").textContent = r.error === "funds" ? t("s.funds") : r.error === "rejected" ? t("s.rejected", r.detail || "") : t("s.badaddr"); return; }
  layers.forEach(l => l.classList.add("done"));
  await new Promise(res => setTimeout(res, 350));
  $("#txid").textContent = "txid " + r.txid;
  $("#sendConfirm").style.display = "none"; $("#sendDone").style.display = "";
};

/* demo helpers (browser preview only) */
$("#restart").onclick = () => MOCK.reset();
$("#mainfirst").onclick = () => { MOCK.mainFirst(); BOOT.net = "main"; go("s-consent-main"); };

/* start */
function start(backend) { if (B) return; B = backend; applyLang(); route().then(() => { if (BOOT.screen === "home") poll(); }); }
window.addEventListener("pywebviewready", () => start(window.pywebview.api));
setTimeout(() => { if (!window.pywebview) start(MOCK); }, 400);
