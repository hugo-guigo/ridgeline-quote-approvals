# Ridgeline Quote Approvals: Service Spec

Reads draft quotes, prices them, checks stock, routes each to the right people, and records every action. It never writes to SAP or the reporting DB, and uses no LLM.

## Pricing
- Line price = contract price if valid today (`valid_from <= today <= valid_to`), else list price. An expired contract uses list price and flags the line.
- `proposed_discount_pct` applies on top of the line price. Effective discount = `1 - net total / total at list price`, per quote.
- All money is `Decimal`. Round only on output.
- "Now" is the `AS_OF` setting, default `2026-10-12T09:30:00-05:00`. "Today" is its date in Central.

## Stock
- One batch call (`GET /v1/stock?part_numbers=...`, max 50) per quote, 2 s timeout, 3 attempts, exponential backoff that honors `retry_after_seconds`. Retry only on 503 and timeouts.
- If still failing, flag the quote. Never block, never guess stock.

## Flag reasons (exact text)
`extraction confidence {x}` (line < 0.85) · `contract price expired, list price used` · `stock reading older than 24h` · `out of stock in all warehouses` · `part not found in stock API` · `stock unavailable after retries` · `reporting data older than 36h` (export vs `AS_OF`) · `no available approver`.
Any flag except the expired contract forces the specialist step. The expired contract is shown to the specialist but does not change routing.

## Routing (`config/approval_rules.json`, evaluated from the highest tier down)
1. Effective discount > 25% → VP of Sales.
2. Effective discount > 15%, or net total ≥ $25,000 → regional manager for the customer's region.
3. Otherwise → specialist only.
- If the approver is out of office today, follow `backup_approver_id`, repeating while the backup is also out. Track visited ids; a loop or an empty chain gives `no available approver`.

## Duplicates
Same `rfq_id` and same set of (`part_number`, `quantity`, `unit`) as an earlier draft created within 24h. Status `duplicate`, `duplicate_of` set to the earlier draft, no approval request.

## Lifecycle
`pending_specialist` → `approved` (specialist only) or `pending_approver` → `approved`. `rejected` is possible at any step.

## Storage and API
- SQLite tables: `quotes`, `approvals`, `audit_log` (who, action, when, status before and after, edited-field before/after).
- `GET /quotes`, `GET /quotes/{id}/audit`, `POST /quotes/{id}/approve`, `POST /quotes/{id}/reject`.
- The `X-User-Id` header identifies the caller. Only a specialist (when `pending_specialist`) or the routed approver (when `pending_approver`) can act. Anyone else gets 403.

## Commands
- `python -m app.process` writes `outputs/routing_results.json` in the README's exact format.
- `uvicorn app.api:app --port 8000`
- `python -m pytest -q`

## Layout
- `config/approval_rules.json`: thresholds, tiers, flag limits.
- `app/settings.py`: `AS_OF`, paths, stock API URL, timeouts.
- `app/reporting.py`: reads the CSVs and export age.
- `app/pricing.py`: line prices, totals, effective discount.
- `app/stock_client.py`: batch call, retries, stock flags.
- `app/routing.py`: rule tiers, regional manager, backup chain.
- `app/duplicates.py`: duplicate detection.
- `app/store.py`: SQLite access and audit writes.
- `app/api.py`: FastAPI endpoints and 403 checks.
- `app/process.py`: batch run over `draft_quotes.json`.
- `tests/`: unit tests per module plus the 10 sample drafts.

## Open points
- The README in this data pack has no `routing_results.json` format. I need that format before building `app/process.py`.
- Sample data: DQ-24110 repeats RFQ-1010 (DQ-24102) and should be a duplicate. Approver backups S01→S02→S03→S01 form a loop. U02 (Central) is out of office today, so Central quotes go to U04.
