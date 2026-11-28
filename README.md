# Ridgeline Quote Approvals

Prices draft quotes, checks stock, routes each one to the right approver, and records every action. It reads draft quotes and the reporting export, and never writes to SAP or the reporting database. No LLM is used.

## Repository

https://github.com/hugo-guigo/ridgeline-quote-approvals

## How to Run

Needs Python 3.10 or newer.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

1. Start the mock stock API (default: port 8080, 10% of requests fail with 503, 150 ms latency). Set `MOCK_FAILURE_RATE=0` to turn failures off.
   ```
   python mock_stock_api.py
   ```
2. Process the draft quotes. This writes `outputs/routing_results.json` and saves each quote in SQLite (`data/quotes.db`).
   ```
   python -m app.process
   ```
3. Start the API.
   ```
   uvicorn app.api:app --port 8000
   ```
4. Run the tests (stock client stubbed, `AS_OF` fixed).
   ```
   python -m pytest -q
   ```

API (interactive docs at `/docs`):

| Endpoint | Notes |
|---|---|
| `GET /quotes` | Optional `?status=` filter. No header needed. |
| `GET /quotes/{id}/audit` | The audit trail for one quote. No header needed. |
| `POST /quotes/{id}/approve` | Needs an `X-User-Id` header. |
| `POST /quotes/{id}/reject` | Needs an `X-User-Id` header. Optional body `{"reason": "..."}`. |

`X-User-Id` must be an id from `reporting_db/approvers.csv`. Missing header: 401. Unknown user, or anyone other than a specialist (while `pending_specialist`) or the routed approver (while `pending_approver`): 403. Quote already finished: 409.

Small commands for checking one piece: `python -m app.pricing DQ-24101` (each line at list price and the effective discount), `python -m app.reporting` (export age and row counts), `python -m app.stock_client RL171482`.

Settings are environment variables (names in `.env.example`). `AS_OF` is the service's "now" and defaults to `2026-10-12T09:30:00-05:00`.

## Approach

- **Pricing** (`app/pricing.py`): contract price if valid today, otherwise list price. `proposed_discount_pct` applies on top. Effective discount is `1 - net total / total at list price`, per quote. Money is `Decimal` and is rounded only on output.
- **Routing** (`app/routing.py`, thresholds in `config/approval_rules.json`): tiers are evaluated from the highest down. Over 25% goes to the VP of Sales. Over 15%, or a net total of $25,000 or more, goes to the regional manager for the customer's region. Anything else is specialist only. If the approver is out of office today, the service follows `backup_approver_id`, tracking who it has visited so a loop ends in `no available approver`.
- **Specialist first**: every quote starts as `pending_specialist`. A specialist approves it (`approved` if specialist only, otherwise `pending_approver`), then the routed approver approves. Reject is possible at any step.
- **Duplicates** (`app/duplicates.py`): same `rfq_id` and same set of (`part_number`, `quantity`, `unit`) as an earlier draft created within 24 hours. The result is status `duplicate` with `duplicate_of`, no approval request and no stock call.
- **Flags** (`app/process.py`): the specialist sees a list of reasons, each with its line number where one applies: `extraction confidence {x}` (below 0.85), `contract price expired, list price used`, `stock reading older than 24h`, `out of stock in all warehouses`, `part not found in stock API`, `stock unavailable after retries`, `reporting data older than 36h`, `no available approver`.
- **Storage** (`app/store.py`): SQLite tables `quotes`, `approvals` and `audit_log`. Every save, approve and reject writes an audit row with user, action, time, and status before and after.
- **Layout**: `app/settings.py` (`AS_OF`, paths), `app/reporting.py` (reads the CSV export), `app/stock_client.py`, `app/api.py`, `app/process.py`, `tests/`. The full design is in `docs/spec.md`.

After the recording, the output file was changed to match the Deliverable 1 format; routing logic is unchanged.

## Reliability

- **Stock API**: one batch call per quote (parts split into calls of at most 50), 2 s timeout, 3 attempts, backoff of 0.5 s then 1 s, or the API's `retry_after_seconds` when that is longer. Only 503 and timeouts are retried.
- **Never block, never guess**: if stock cannot be read (other HTTP errors, connection errors, malformed or incomplete responses, or retries used up), the part is `unavailable`, the quote gets the flag `stock unavailable after retries`, and processing continues.
- **Stale data**: stock readings older than 24 hours and a reporting export older than 36 hours are flagged for the specialist instead of being trusted silently.
- **Re-runs are safe**: `python -m app.process` skips drafts that are already stored, so it never resets the status of a quote that has been approved or rejected.
- **One transaction per decision**: the permission check, the status change, the approvals update and the audit row are committed together. Two people acting on the same quote cannot both succeed.
- **Audit log is insert-only**: the service never updates or deletes its rows, and SQLite triggers reject any `UPDATE` or `DELETE` on it.
- **One bad draft does not stop the batch**: a part missing from the products table is recorded as an error for that draft only.
- **Tests**: `python -m pytest -q` covers the three approval tiers, the exact 15% and $25,000 limits, the backup approver, no available approver, a backup loop, low-confidence lines and duplicates.

## Production

```mermaid
flowchart LR
    EXT["Extraction service"] -->|draft quotes| SVC

    subgraph CONTAINER["One container"]
        SVC["Quote approvals service"]
    end

    SVC -->|"read-only user"| REP[("Reporting database replica")]
    SVC -->|"batch stock reads, with retries"| STOCK["Stock API"]
    SVC -->|"quotes, approvals, audit"| PG[("PostgreSQL")]
    SVC -->|"email or Teams"| NOTIFY["Notifications"]

    USERS["Specialists and approvers"] -->|"sign in"| SSO["Company SSO"]
    USERS -->|"API calls"| SVC
    USERS -->|"approved quotes handed over"| SAPPROC["Existing SAP process"]

    SAP["SAP"] -->|"nightly export"| REP
```

The service has no connection to SAP. SAP only feeds the nightly export, and approved quotes go through the existing SAP process.

- **Deployment**: one container inside Ridgeline's network. It needs the reporting replica (read-only user), the stock API, PostgreSQL, and the company SSO. Settings come from environment variables, and the thresholds from a mounted `config/approval_rules.json`.
- **Monitoring**: log every stock retry and every `unavailable` result, and alert when the share of quotes flagged `stock unavailable after retries` rises. Alert on the age of the reporting export (it is flagged after 36 hours). Watch approval turnaround, quotes waiting for an approver, and errors on the API.
- **Changing rules without a release**: thresholds, tiers, the 0.85 confidence limit, the 24 h and 36 h age limits and the duplicate window are all in `config/approval_rules.json`. Change the file and restart the container; no code change.
- **Two more weeks**:
  - Replace SQLite with PostgreSQL (`app/store.py` is the only file that touches the database).
  - Replace the `X-User-Id` header with company SSO.
  - Add a way for the extraction service to send drafts (today `app.process` reads `draft_quotes.json`).
  - Send email or Teams notifications to approvers.
  - Add tests for the pricing, store and API modules, and a `GET /quotes/{id}` endpoint.
