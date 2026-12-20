"""Inventory service: SQLite storage and all business rules.

Only this module changes stock. Every purchase is one SQLite transaction:
  1. replay check on the (run, ref) ledger key  -> idempotency
  2. product-code -> SKU mapping                 -> rejects bad codes
  3. conditional UPDATE ... WHERE stock > 0      -> no overselling
"""
import contextlib
import json
import queue
import sqlite3
import threading
import time

CHANNELS = {"web", "pos"}
DEFAULT_STOCK = 1

# external code (per channel) -> internal SKU
PRODUCT_CODES = {
    "WHEY-VAN-1KG": "PER-VAN-01",   # online store listing code
    "8901234500011": "PER-VAN-01",  # POS barcode
}
PRODUCTS = {"PER-VAN-01": "Vanilla Whey Protein 1kg"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory (
    run   TEXT NOT NULL,
    sku   TEXT NOT NULL,
    name  TEXT NOT NULL,
    stock INTEGER NOT NULL CHECK (stock >= 0),
    PRIMARY KEY (run, sku)
);
CREATE TABLE IF NOT EXISTS product_codes (
    code TEXT PRIMARY KEY,
    sku  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    run           TEXT NOT NULL,
    ref           TEXT NOT NULL,
    channel       TEXT NOT NULL,
    code          TEXT NOT NULL,
    sku           TEXT,
    result        TEXT NOT NULL,
    http_status   INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at    REAL NOT NULL,
    PRIMARY KEY (run, ref)
);
"""


class Inventory:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()  # serialises writers in this process
        self._subs = {}                # run -> set of queues (live event listeners)
        self._subs_lock = threading.Lock()
        with self._connect() as c:
            c.executescript(SCHEMA)
            c.executemany(
                "INSERT OR REPLACE INTO product_codes(code, sku) VALUES (?, ?)",
                PRODUCT_CODES.items(),
            )

    def _connect(self):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        return contextlib.closing(c)

    # -- live events ---------------------------------------------------------
    def subscribe(self, run):
        q = queue.Queue()
        with self._subs_lock:
            self._subs.setdefault(run, set()).add(q)
        return q

    def unsubscribe(self, run, q):
        with self._subs_lock:
            self._subs.get(run, set()).discard(q)

    def _publish(self, run, event):
        event = dict(event, at=time.time())
        with self._subs_lock:
            for q in list(self._subs.get(run, ())):
                q.put(event)

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _seed(c, run, stock=DEFAULT_STOCK):
        for sku, name in PRODUCTS.items():
            c.execute(
                "INSERT OR IGNORE INTO inventory(run, sku, name, stock) VALUES (?,?,?,?)",
                (run, sku, name, stock),
            )

    # -- public API ----------------------------------------------------------
    def reset(self, run, stock=DEFAULT_STOCK):
        with self._lock, self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("DELETE FROM orders WHERE run=?", (run,))
            c.execute("DELETE FROM inventory WHERE run=?", (run,))
            self._seed(c, run, stock)
            c.execute("COMMIT")
        self._publish(run, {"type": "reset", "stock": stock})

    def stock(self, run):
        with self._lock, self._connect() as c:
            self._seed(c, run)
            rows = c.execute(
                "SELECT sku, name, stock FROM inventory WHERE run=? ORDER BY sku", (run,)
            ).fetchall()
        return [dict(r) for r in rows]

    def ledger(self, run):
        with self._lock, self._connect() as c:
            rows = c.execute(
                "SELECT ref, channel, code, sku, result, http_status, created_at "
                "FROM orders WHERE run=? ORDER BY created_at, rowid",
                (run,),
            ).fetchall()
        return [dict(r) for r in rows]

    def place_order(self, run, ref, channel, code):
        """Returns (http_status, body_dict) and notifies live listeners."""
        status, body = self._place_order(run, ref, channel, code)
        if status != 400:
            self._publish(run, {"type": "order", "status": status, "ref": body["ref"],
                                "channel": body["channel"], "result": body["result"],
                                "replay": body["replay"]})
        return status, body

    def _place_order(self, run, ref, channel, code):
        if not all(isinstance(v, str) and v.strip() for v in (run, ref, channel, code)):
            return 400, {"error": "run, ref, channel and code are required strings"}
        if channel not in CHANNELS:
            return 400, {"error": "channel must be one of: " + ", ".join(sorted(CHANNELS))}

        with self._lock, self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                prior = c.execute(
                    "SELECT http_status, response_json FROM orders WHERE run=? AND ref=?",
                    (run, ref),
                ).fetchone()
                if prior:  # duplicate request: return the original outcome
                    body = json.loads(prior["response_json"])
                    body["replay"] = True
                    c.execute("COMMIT")
                    return prior["http_status"], body

                self._seed(c, run)
                row = c.execute("SELECT sku FROM product_codes WHERE code=?", (code,)).fetchone()
                sku = row["sku"] if row else None

                if sku is None:
                    status, result, error = 404, "Rejected", "unknown product code"
                else:
                    cur = c.execute(
                        "UPDATE inventory SET stock = stock - 1 "
                        "WHERE run=? AND sku=? AND stock > 0",
                        (run, sku),
                    )
                    if cur.rowcount == 1:
                        status, result, error = 201, "Confirmed", None
                    else:
                        status, result, error = 409, "Rejected", "out of stock"

                body = {"ref": ref, "channel": channel, "sku": sku,
                        "replay": False, "result": result}
                if error:
                    body["error"] = error
                c.execute(
                    "INSERT INTO orders(run, ref, channel, code, sku, result, http_status,"
                    " response_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (run, ref, channel, code, sku, result, status, json.dumps(body), time.time()),
                )
                c.execute("COMMIT")
                return status, body
            except Exception:
                c.execute("ROLLBACK")
                raise
