"""Run both services: python3 app.py"""
import threading
from pathlib import Path

from inventory import Inventory
from server import make_gateway_handler, make_inventory_handler, start

INV_PORT, GW_PORT = 8080, 8081


def main():
    inv = Inventory(str(Path(__file__).parent / "inventory.db"))
    inv_srv = start(make_inventory_handler(inv), INV_PORT)
    gw_srv = start(make_gateway_handler(f"http://127.0.0.1:{INV_PORT}"), GW_PORT)
    threading.Thread(target=gw_srv.serve_forever, daemon=True).start()
    print(f"Inventory API + dashboard: http://127.0.0.1:{INV_PORT}")
    print(f"Channel gateway (POS/web): http://127.0.0.1:{GW_PORT}")
    try:
        inv_srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
