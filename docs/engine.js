// In-browser port of inventory.py for the GitHub Pages demo.
// Same rules as the Python service: replay check -> code mapping -> "decrement only if stock > 0".
// JavaScript runs one task at a time, so each placeOrder() call is atomic, like the SQLite transaction.
const Engine = (() => {
  const CHANNELS = ["web", "pos"];
  const CODES = { "WHEY-VAN-1KG": "PER-VAN-01", "8901234500011": "PER-VAN-01" };
  const DEFAULT_STOCK = 5;
  const memory = {};
  let store = { // localStorage when available, in-memory otherwise (tests, private mode)
    get: (k) => { try { return localStorage.getItem(k); } catch { return memory[k] ?? null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { memory[k] = v; } },
  };
  const listeners = new Set();
  let channel = null;
  if (typeof BroadcastChannel !== "undefined") {
    channel = new BroadcastChannel("retail-inventory-demo");
    channel.onmessage = (m) => listeners.forEach((fn) => fn(m.data)); // other tabs
  }

  const load = (run) => {
    const raw = store.get("rii:" + run);
    return raw ? JSON.parse(raw) : { stock: DEFAULT_STOCK, orders: [] };
  };
  const save = (run, s) => store.set("rii:" + run, JSON.stringify(s));
  const publish = (run, ev) => {
    ev = { ...ev, run, at: Date.now() / 1000 };
    listeners.forEach((fn) => fn(ev));
    if (channel) channel.postMessage(ev);
  };

  const placeOrder = (run, ref, chan, code) => {
    const ok = [run, ref, chan, code].every((v) => typeof v === "string" && v.trim());
    if (!ok) return { status: 400, body: { error: "run, ref, channel and code are required strings" } };
    if (!CHANNELS.includes(chan)) return { status: 400, body: { error: "channel must be one of: pos, web" } };

    const s = load(run);
    const prior = s.orders.find((o) => o.ref === ref);
    let status, body;
    if (prior) { // duplicate request: return the original outcome
      status = prior.http_status;
      body = { ...prior.response, replay: true };
    } else {
      const sku = CODES[code] || null;
      let result, error;
      if (!sku) { status = 404; result = "Rejected"; error = "unknown product code"; }
      else if (s.stock > 0) { s.stock -= 1; status = 201; result = "Confirmed"; }
      else { status = 409; result = "Rejected"; error = "out of stock"; }
      body = { ref, channel: chan, sku, replay: false, result };
      if (error) body.error = error;
      s.orders.push({ ref, channel: chan, code, sku, result, http_status: status, response: body, created_at: Date.now() / 1000 });
      save(run, s);
    }
    publish(run, { type: "order", status, ref: body.ref, channel: body.channel, result: body.result, replay: body.replay });
    return { status, body };
  };

  const reset = (run, stock) => {
    if (!Number.isInteger(stock) || stock < 0 || stock > 100000) return { status: 400, body: { error: "stock must be an integer from 0 to 100000" } };
    save(run, { stock, orders: [] });
    publish(run, { type: "reset", stock });
    return { status: 200, body: { run, stock } };
  };

  return {
    placeOrder, reset,
    stock: (run) => load(run).stock,
    ledger: (run) => load(run).orders.map(({ response, ...o }) => o),
    subscribe: (run, fn) => { const f = (ev) => ev.run === run && fn(ev); listeners.add(f); return () => listeners.delete(f); },
    _useStore: (s) => { store = s; },
  };
})();
if (typeof module !== "undefined") module.exports = Engine;
