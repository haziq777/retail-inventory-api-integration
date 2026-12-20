const API = location.origin;                                       // inventory API (:8080)
const GATEWAY = `${location.protocol}//${location.hostname}:8081`; // POS / web channels
const WEB_CODE = "WHEY-VAN-1KG", POS_CODE = "8901234500011";
const NAMES = { web: "Online store", pos: "Physical store" };

// Shared run id so other tabs / curl calls on the same run show up live. Override with ?run=name
const run = new URLSearchParams(location.search).get("run") || "live";
let seq = 0;
let lastSale = null;       // most recent successful purchase made from this page

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  return { status: r.status, body: await r.json() };
}
const newRef = (path) => `${path.toUpperCase()}-${Date.now().toString(36)}-${++seq}`;

/* ---------- rendering ---------- */
function renderStock(n) {
  $("stock").textContent = n;
  document.querySelector(".count").classList.toggle("empty", n === 0);
  const max = 12, show = Math.min(n, max);
  let html = "";
  for (let i = 0; i < show; i++) html += '<div class="unit"></div>';
  if (n > max) html += `<b>+${n - max} more</b>`;
  if (n === 0) html = '<div class="unit gone"></div><span class="sold-out">Sold out</span>';
  $("shelf").innerHTML = html;
}

async function refresh() {
  const inv = await (await fetch(`${API}/inventory?run=${run}`)).json();
  renderStock(inv.items[0].stock);
  const { orders } = await (await fetch(`${API}/orders?run=${run}`)).json();
  $("ledger").innerHTML = orders.length ? orders.map((o) => `
    <tr><td>${esc(o.ref)}</td><td>${esc(NAMES[o.channel] || o.channel)}</td><td>${esc(o.code)}</td><td>${esc(o.sku || "–")}</td>
    <td><span class="badge ${o.result === "Confirmed" ? "ok" : "bad"}">${esc(o.result)} (${o.http_status})</span></td></tr>`).join("")
    : '<tr><td colspan="5" class="empty">No orders yet</td></tr>';
}

function banner(kind, title, text) {
  const b = $("banner");
  b.className = `banner ${kind}`;
  $("banner-title").textContent = title;
  $("banner-text").textContent = text;
  void b.offsetWidth; b.classList.add("flash");
}

function channelStatus(channel, kind, text) {
  const el = $(`status-${channel}`);
  el.className = `ch-status ${kind}`;
  el.textContent = text;
}

function log(entries) {
  $("log").textContent = entries.map((e) => `${e.label} -> HTTP ${e.status}\n${JSON.stringify(e.body, null, 2)}`).join("\n\n");
}

/* ---------- plain-language description of an event ---------- */
function describe(ev) {
  const who = NAMES[ev.channel] || "A channel";
  if (ev.type === "reset") return { kind: "info", short: "Stock refilled", text: `Stock room reset to ${ev.stock} unit${ev.stock === 1 ? "" : "s"}.` };
  if (ev.replay) return { kind: "warn", short: "Duplicate ignored", text: `${who} sent order ${ev.ref} a second time. The system recognised it and did not remove more stock.` };
  if (ev.result === "Confirmed") return { kind: "good", short: "Sale completed", text: `${who} sold 1 unit (order ${ev.ref}).` };
  if (ev.status === 404) return { kind: "bad", short: "Unknown product", text: `${who} sent an unrecognised product code (order ${ev.ref}). Sale refused, stock untouched.` };
  return { kind: "bad", short: "Blocked: sold out", text: `${who} tried to sell (order ${ev.ref}) but the shelf was already empty. The system refused it, so nothing was oversold.` };
}

function addFeed(ev) {
  const d = describe(ev);
  const t = new Date(ev.at * 1000).toLocaleTimeString();
  const feed = $("feed");
  if (feed.querySelector(".empty")) feed.innerHTML = "";
  feed.insertAdjacentHTML("afterbegin", `<li class="new"><time>${t}</time><span class="dot ${d.kind}"></span><span>${esc(d.text)}</span></li>`);
  if (ev.type === "order") channelStatus(ev.channel, d.kind, d.short);
}

/* ---------- actions ---------- */
function buy(path, code) {
  return async () => {
    const ref = newRef(path);
    const res = await post(`${GATEWAY}/checkout/${path}`, { run, ref, code });
    log([{ label: NAMES[path], ...res }]);
    if (res.status === 201) { lastSale = { path, ref, code }; $("retry").disabled = false; }
    const d = describe({ type: "order", channel: path, ref, status: res.status, result: res.body.result, replay: res.body.replay });
    banner(d.kind, d.short, d.text);
  };
}
$("buy-web").onclick = buy("web", WEB_CODE);
$("buy-pos").onclick = buy("pos", POS_CODE);

$("run-both").onclick = async () => {
  const btn = $("run-both"); btn.disabled = true;
  await post(`${API}/reset`, { run, stock: 1 });
  lastSale = null; $("retry").disabled = true;
  const jobs = [["web", WEB_CODE], ["pos", POS_CODE]].map(([path, code]) => ({ path, code, ref: newRef(path) }));
  const results = await Promise.all(jobs.map(async (j) => ({ label: NAMES[j.path], ...j, ...(await post(`${GATEWAY}/checkout/${j.path}`, { run, ref: j.ref, code: j.code })) })));
  log(results);
  const win = results.find((r) => r.status === 201);
  if (win) {
    lastSale = win; $("retry").disabled = false;
    banner("good", `${NAMES[win.path]} won the race`, "Both shops tried to sell the last unit at the same moment. Exactly one sale went through and the other was blocked. Stock is 0, never negative.");
  } else banner("bad", "No sale succeeded", "Something unexpected happened. Check the technical details below.");
  btn.disabled = false;
};

$("retry").onclick = async () => {
  if (!lastSale) return;
  const res = await post(`${GATEWAY}/checkout/${lastSale.path}`, { run, ref: lastSale.ref, code: lastSale.code });
  log([{ label: `Resend ${lastSale.ref}`, ...res }]);
  if (res.body.replay) banner("warn", "Duplicate caught", `Order ${lastSale.ref} was sent a second time. The system recognised it, returned the original answer and removed no extra stock.`);
  else banner("bad", "Unexpected", "The repeated order was not recognised as a duplicate.");
};

$("bad-code").onclick = async () => {
  const res = await post(`${GATEWAY}/checkout/pos`, { run, ref: newRef("pos"), code: "NOT-A-REAL-CODE" });
  log([{ label: "Physical store (bad code)", ...res }]);
  banner("bad", "Unknown product code", "The system doesn’t recognise that code, so it refused the sale and left stock unchanged.");
};

$("reset").onclick = async () => {
  await post(`${API}/reset`, { run, stock: 5 });
  lastSale = null; $("retry").disabled = true;
  banner("info", "Shelf refilled", "5 units are back in stock.");
};

/* ---------- real-time updates (Server-Sent Events) ---------- */
function connect() {
  const es = new EventSource(`${API}/events?run=${encodeURIComponent(run)}`);
  es.onopen = () => { $("conn").textContent = "Live"; $("conn").className = "pill on"; };
  es.onerror = () => { $("conn").textContent = "Reconnecting…"; $("conn").className = "pill off"; };
  es.onmessage = async (m) => {
    const ev = JSON.parse(m.data);
    addFeed(ev);
    if (ev.type === "reset") for (const c of ["web", "pos"]) channelStatus(c, "", "No sales yet");
    await refresh();
  };
}
refresh();
connect();
