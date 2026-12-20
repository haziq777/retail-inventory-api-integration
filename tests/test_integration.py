import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from inventory import Inventory  # noqa: E402
from server import make_gateway_handler, make_inventory_handler, start  # noqa: E402

WEB_CODE, POS_CODE = "WHEY-VAN-1KG", "8901234500011"


def call(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        inv = Inventory(os.path.join(cls.tmp.name, "t.db"))
        cls.inv_srv = start(make_inventory_handler(inv), 0)
        cls.api = f"http://127.0.0.1:{cls.inv_srv.server_port}"
        cls.gw_srv = start(make_gateway_handler(cls.api), 0)
        cls.gw = f"http://127.0.0.1:{cls.gw_srv.server_port}"
        for s in (cls.inv_srv, cls.gw_srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.inv_srv, cls.gw_srv):
            s.shutdown()
            s.server_close()
        cls.tmp.cleanup()

    def fresh(self, name, stock=1):
        run = f"{self._testMethodName}-{name}"
        call("POST", f"{self.api}/reset", {"run": run, "stock": stock})
        return run

    def stock(self, run):
        return call("GET", f"{self.api}/inventory?run={run}")[1]["items"][0]["stock"]

    def test_1_pos_purchase_decreases_stock(self):
        run = self.fresh("a", stock=3)
        status, body = call("POST", f"{self.gw}/checkout/pos",
                            {"run": run, "ref": "POS1", "code": POS_CODE})
        self.assertEqual((status, body["result"], body["sku"]), (201, "Confirmed", "PER-VAN-01"))
        self.assertEqual(self.stock(run), 2)

    def test_2_online_purchase_updates_inventory(self):
        run = self.fresh("a", stock=3)
        status, body = call("POST", f"{self.api}/orders",
                            {"run": run, "ref": "ORD1001", "channel": "web", "code": WEB_CODE})
        self.assertEqual((status, body["result"], body["replay"]), (201, "Confirmed", False))
        self.assertEqual(self.stock(run), 2)

    def test_3_two_customers_last_item_only_one_wins(self):
        for attempt in range(10):  # repeat to shake out races
            run = self.fresh(str(attempt))
            results, barrier = [], threading.Barrier(2)

            def buy(path, ref, code):
                barrier.wait()
                results.append(call("POST", f"{self.gw}/checkout/{path}",
                                    {"run": run, "ref": ref, "code": code})[0])

            ts = [threading.Thread(target=buy, args=("web", "W1", WEB_CODE)),
                  threading.Thread(target=buy, args=("pos", "P1", POS_CODE))]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(sorted(results), [201, 409])
            self.assertEqual(self.stock(run), 0)

    def test_4_duplicate_request_no_double_deduction(self):
        run = self.fresh("a", stock=2)
        order = {"run": run, "ref": "DUP1", "channel": "web", "code": WEB_CODE}
        s1, b1 = call("POST", f"{self.api}/orders", order)
        s2, b2 = call("POST", f"{self.api}/orders", order)
        self.assertEqual((s1, b1["replay"]), (201, False))
        self.assertEqual((s2, b2["replay"], b2["result"]), (201, True, "Confirmed"))
        self.assertEqual(self.stock(run), 1)

    def test_5_incorrect_product_code_rejected(self):
        run = self.fresh("a", stock=2)
        status, body = call("POST", f"{self.api}/orders",
                            {"run": run, "ref": "BAD1", "channel": "pos", "code": "NOPE-123"})
        self.assertEqual((status, body["result"]), (404, "Rejected"))
        self.assertEqual(self.stock(run), 2)

    def test_6_repeated_failed_order_returns_original_rejection(self):
        run = self.fresh("a", stock=0)
        order = {"run": run, "ref": "LATE1", "channel": "web", "code": WEB_CODE}
        s1, b1 = call("POST", f"{self.api}/orders", order)
        s2, b2 = call("POST", f"{self.api}/orders", order)
        self.assertEqual((s1, b1["replay"]), (409, False))
        self.assertEqual((s2, b2["replay"], b2["result"]), (409, True, "Rejected"))
        self.assertEqual(self.stock(run), 0)


if __name__ == "__main__":
    unittest.main()
