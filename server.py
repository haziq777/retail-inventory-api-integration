"""Two local HTTP services built on the standard library.

Inventory API  (default :8080)  POST /orders, GET /inventory, GET /orders,
                                POST /reset, GET /health, plus the dashboard.
Channel gateway (default :8081) simulates the POS and online store. It accepts
                                POST /checkout/{pos|web} and forwards the order
                                to the Inventory API over HTTP.
"""
import json
import mimetypes
import queue
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

STATIC = Path(__file__).parent / "static"


class BaseHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            return body if isinstance(body, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None

    def _guarded(self, fn):
        try:
            fn()
        except OSError:
            raise  # client went away; nothing to send
        except Exception:
            self.send_json(500, {"error": "internal server error"})

    def do_GET(self):
        self._guarded(self._get)

    def do_POST(self):
        self._guarded(self._post)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


def make_inventory_handler(inv):
    class InventoryHandler(BaseHandler):
        def _get(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            run = q.get("run", ["default"])[0]
            if u.path == "/health":
                return self.send_json(200, {"status": "ok"})
            if u.path == "/events":
                return self.stream_events(run)
            if u.path == "/inventory":
                return self.send_json(200, {"run": run, "items": inv.stock(run)})
            if u.path == "/orders":
                return self.send_json(200, {"run": run, "orders": inv.ledger(run)})
            return self.serve_static(u.path)

        def stream_events(self, run):
            """Server-Sent Events: one message per order/reset on this run."""
            q = inv.subscribe(run)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = "data: " + json.dumps(q.get(timeout=15)) + "\n\n"
                    except queue.Empty:
                        msg = ": keepalive\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                inv.unsubscribe(run, q)

        def serve_static(self, path):
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                return self.send_json(404, {"error": "not found"})
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _post(self):
            u = urlparse(self.path)
            body = self.read_json()
            if body is None:
                return self.send_json(400, {"error": "invalid JSON body"})
            if u.path == "/orders":
                status, resp = inv.place_order(
                    body.get("run"), body.get("ref"), body.get("channel"), body.get("code"))
                return self.send_json(status, resp)
            if u.path == "/reset":
                run = body.get("run")
                if not isinstance(run, str) or not run:
                    return self.send_json(400, {"error": "run is required"})
                stock = body.get("stock", 1)
                if isinstance(stock, bool) or not isinstance(stock, int) or not 0 <= stock <= 100000:
                    return self.send_json(400, {"error": "stock must be an integer from 0 to 100000"})
                inv.reset(run, stock)
                return self.send_json(200, {"run": run, "items": inv.stock(run)})
            return self.send_json(404, {"error": "not found"})

    return InventoryHandler


def make_gateway_handler(inventory_url):
    class GatewayHandler(BaseHandler):
        def _get(self):
            path = urlparse(self.path).path
            if path == "/health":
                return self.send_json(200, {"status": "ok", "upstream": inventory_url})
            if path == "/":
                return self.send_json(200, {
                    "service": "Channel gateway (simulated POS and online store)",
                    "note": "This is an API, not a web page. Open the dashboard at " + inventory_url,
                    "endpoints": {
                        "POST /checkout/web": "online store order -> forwarded to the inventory API",
                        "POST /checkout/pos": "physical store order -> forwarded to the inventory API",
                        "GET /health": "service status",
                    },
                    "example_body": {"run": "live", "ref": "ORD1001", "code": "WHEY-VAN-1KG"},
                })
            return self.send_json(404, {"error": "not found"})

        def _post(self):
            parts = urlparse(self.path).path.strip("/").split("/")
            if len(parts) != 2 or parts[0] != "checkout" or parts[1] not in ("pos", "web"):
                return self.send_json(404, {"error": "use POST /checkout/pos or /checkout/web"})
            body = self.read_json()
            if body is None:
                return self.send_json(400, {"error": "invalid JSON body"})
            payload = {"run": body.get("run"), "ref": body.get("ref"),
                       "channel": parts[1], "code": body.get("code")}
            req = urllib.request.Request(
                inventory_url + "/orders", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    status, data = r.status, r.read()
            except urllib.error.HTTPError as e:  # 4xx from inventory API is a valid answer
                status, data = e.code, e.read()
            except OSError:
                return self.send_json(502, {"error": "inventory API unreachable"})
            self.send_json(status, json.loads(data))

    return GatewayHandler


def start(handler, port, host="127.0.0.1"):
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv
