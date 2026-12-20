# Retail Inventory API Integration

A prototype showing how a central inventory API stops a web store and a physical POS from overselling the same stock. Channels and data are simulated; there is no live Shopify or QAD connection.

**Live demo:** https://haziq777.github.io/retail-inventory-api-integration/ (an in-browser simulation of the same stock rules, built for GitHub Pages; the real Python + SQLite server is in this repo).

## Run
```
python3 app.py
```
Open http://127.0.0.1:8080, click **Run both checkouts**, then **Retry winner**. No packages or API keys needed (Python 3.9+ standard library only).

## Services
- **Inventory API + dashboard** on :8080
- **Channel gateway** on :8081 (simulates POS and web, forwards to the inventory API over HTTP)

## API
`POST /orders` `{"run":"demo1","ref":"ORD1001","channel":"web","code":"WHEY-VAN-1KG"}`

| Status | Meaning |
|---|---|
| 201 | Confirmed, stock decremented |
| 409 | Out of stock (Conflict) |
| 404 | Unknown product code |
| 400 | Missing or invalid fields |

A repeat of the same `run` + `ref` returns the original status and body with `"replay": true` and changes nothing.
Other endpoints: `GET /inventory?run=`, `GET /orders?run=`, `POST /reset {"run","stock"}`, `GET /health`. Gateway: `POST /checkout/pos|web`.

## How overselling is prevented
Each order is one SQLite transaction (`BEGIN IMMEDIATE`): ledger lookup for replays, code-to-SKU mapping, then `UPDATE inventory SET stock = stock - 1 WHERE stock > 0`. Only one concurrent buyer can see the row change. A `CHECK (stock >= 0)` constraint is a second guard, and the `(run, ref)` primary key on the ledger guarantees idempotency.

## Tests
```
python3 -I -m unittest discover -s tests -v
```
| Scenario | Expected |
|---|---|
| POS purchase | Stock decreases |
| Online purchase | Inventory updates |
| Two buyers, last item | One 201, one 409 |
| Duplicate request | No second deduction |
| Wrong product code | Rejected (404) |
| Repeated failed order | Original rejection returned |

## Repo layout
- `app.py`, `server.py`, `inventory.py`: the real Python services and SQLite logic
- `static/`: dashboard served by the Python API
- `docs/`: browser-only demo published with GitHub Pages (`engine.js` ports the stock rules to JavaScript)
- `tests/`: Python integration tests

## Roadmap
Postman collection, Microsoft Fabric, Power BI dashboard, business requirements document, GitHub deployment.
