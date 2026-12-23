# ReconHarness — 3-Way AP & GST Invoice Reconciliation Agent

Deterministic **3-way Accounts Payable (PO + GRN + Vendor Invoice) & GSTR-2B reconciliation engine** paired with a **bounded, read-only AI exception explanation harness**, SQLite persistence, maker-checker governance, a SHA-256 hash-chained audit trail, and CFO-ready Excel/webhook exports.

> **Scope note:** Runs 100% locally with zero API keys required. The included 120-invoice dataset (`sample_data/`) is a deterministic **synthetic Indian B2B AP benchmark** covering real GST/AP edge cases—not production customer data.

---

## Why It Exists

In Indian B2B accounts payable, finance teams lose money and Input Tax Credit (ITC) when invoices disagree with Purchase Orders (PO), Goods Receipt Notes (GRN), GST rules, or supplier GSTR-2B filings. Relying directly on an LLM to "do the math" creates hallucination and audit risk.

**ReconHarness separates deterministic accounting from AI reasoning:**
1. **Deterministic Engine (`reconciler.py` + `gst.py`)** — 100% `Decimal` arithmetic (`ROUND_HALF_UP`, zero floats) checks every rule, checksum, tolerance, and duplicate fingerprint.
2. **Bounded AI Harness (`harness.py`)** — Strictly **read-only** (`ledger_mutation_allowed: false`). Explains exceptions, drafts vendor emails, and proposes adjustment journal notes. Falls back transparently to deterministic templates when no LLM key is configured, on error, or if a numeric guard detects altered totals.
3. **Maker-Checker & Audit Chain (`database.py`)** — Flagged invoices require an explicit human transition (`HOLD_DISPUTE`, `APPROVED_WITH_OVERRIDE`, or `REJECTED`) with reviewer + reason, logged to an append-only SHA-256 hash chain verified via `verify-audit`.

---

## Discrepancy Rules Implemented (11 Codes)

| Code | Severity | Check |
| :--- | :--- | :--- |
| `INVALID_GSTIN` | CRITICAL | 15-char structure, valid GST state code, real **Mod-36 check digit** |
| `DUPLICATE_INVOICE` | CRITICAL | Normalized SHA-256 fingerprint (`vendor_gstin \| alnum(invoice_number)`) |
| `MISSING_PO` | HIGH | Referenced PO missing from ERP master |
| `MISSING_GRN` | HIGH | No Goods Receipt Note recorded for the PO |
| `QTY_VARIANCE` | HIGH | Billed qty exceeds **aggregated accepted qty** across multi-GRN deliveries |
| `PRICE_VARIANCE` | MEDIUM | Unit price exceeds PO price beyond tolerance (`max(₹1.00, 0.50%)`) |
| `GST_RATE_MISMATCH` | HIGH | Invoice GST rate differs from contracted PO GST rate |
| `TAX_TYPE_MISMATCH` | HIGH | Intra-state (`CGST+SGST`) vs inter-state (`IGST`) place-of-supply mismatch |
| `TAX_CALC_ERROR` | HIGH | Taxable value, GST tax, or grand total fails `Decimal` arithmetic beyond `₹1.00` |
| `MISSING_IN_GSTR2B` | HIGH | Invoice absent from supplier GSTR-2B export (ITC held) |
| `GSTR2B_MISMATCH` | MEDIUM | Taxable value or tax amount disagrees with GSTR-2B beyond `₹1.00` |

---

## Architecture

```text
POs + GRNs + Vendor Invoices + GSTR-2B (JSON / REST API)
                        │
                        ▼
   ┌──────────────────────────────────────────┐
   │  Deterministic 3-Way Recon Engine        │
   │  • Decimal math (zero float drift)       │
   │  • GSTIN Mod-36 & place-of-supply check  │
   │  • Multi-GRN aggregation & SHA-256 dedup │
   └────────────────────┬─────────────────────┘
                        │
                        ▼
   ┌──────────────────────────────────────────┐
   │  SQLite (WAL) + Hash-Chained Audit Log   │
   │  • Exact Decimal TEXT storage            │
   │  • Maker-checker state machine           │
   │  • Tamper-evident SHA-256 chain          │
   └──────────┬───────────────────┬───────────┘
              │                   │
              ▼                   ▼
   ┌────────────────────┐  ┌──────────────────────────┐
   │ Bounded AI Harness │  │ Enterprise Exports & UI  │
   │ • Read-only schema │  │ • 5-sheet Excel (.xlsx)  │
   │ • LLM01 guard      │  │ • Escalation webhooks    │
   │ • Numeric guard    │  │ • Strict-CSP web console │
   └────────────────────┘  └──────────────────────────┘
```

---

## Quick Start (Zero Keys Required)

### Local Python
```bash
pip install -r requirements.txt
python -m reconharness.cli demo
python -m reconharness.cli serve --host 127.0.0.1 --port 8080
```
Open `http://127.0.0.1:8080` and click **Load Demo (120 Invoices)**.

### Docker
```bash
docker compose up --build
```
Container runs as a non-root user (`appuser`) with persistent SQLite volume.

### CLI Commands
```bash
python -m reconharness.cli generate-data --out-dir sample_data
python -m reconharness.cli evaluate
python -m reconharness.cli export --export-dir exports
python -m reconharness.cli verify-audit
```

---

## Verified Benchmark Results (Synthetic Dirty Dataset)

Evaluated across `sample_data/` (120 invoices across 12 vendors and 8 Indian states, seed `2026`), including planted rounding tolerances (`₹0.40`), multi-GRN partial deliveries, normalized duplicate IDs, corrupted Mod-36 GSTINs, a prompt-injection payload, and an Excel formula-injection vendor name (`=CMD|' /C calc'!A0`):

- **Exact Match vs Ground Truth:** `120 / 120` (`100.0%`, Micro Precision `1.0`, Micro Recall `1.0`, F1 `1.0`)
- **Auto-Matched / Exceptions:** `72` clean (`60.00%`) · `48` flagged (`40.00%`)
- **Total Invoice Value:** `₹9,590,902.20` (`GST: ₹1,212,571.40`)
- **Flagged Exposure:** `₹1,444,940.00` amount at risk · `₹221,157.50` ITC at risk
- **Exports Generated:** `exports/reconharness_reconciliation_pack.xlsx` (5 sheets) + `exports/escalation_webhooks.json`

*(Note: 100% accuracy reflects deterministic rule agreement on the seeded synthetic benchmark—not generalizable real-world ERP/OCR accuracy.)*

---

## Security & Accounting Hygiene

- **Exact Decimal accounting:** Prevents IEEE 754 float errors (tested with `3 × 0.10 = 0.30`).
- **Spreadsheet formula-injection defense (CWE-1236):** Prefixes leading `=`, `+`, `-`, `@`, `\t`, `\r` in exported Excel text cells with `'`.
- **OWASP LLM01 hardening:** Vendor descriptions are isolated as untrusted data, scanned for prompt-injection patterns, and rejected if an LLM alters the authoritative invoice total.
- **XSS-safe UI & strict CSP:** Separate `app.js` / `style.css` with `script-src 'self'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and pure `textContent` DOM rendering (no `innerHTML`).
- **Parameterized SQLite + strict ID validation:** Prevents SQL injection and path traversal.
- **Transparent AI fallback:** Without `RECON_LLM_BASE_URL` / `RECON_LLM_API_KEY`, explanations explicitly report `provider: "deterministic"` and `fallback_used: true`.

---

## Automated Test Suite

```bash
python -m pytest -v
```
Covers GSTIN Mod-36 validation, Decimal float-trap tests, multi-GRN aggregation, full 120-invoice ground-truth evaluation, SQLite persistence across restarts, maker-checker transition enforcement, direct-SQL audit tamper detection, SQL injection safety, LLM numeric drift guard, Excel formula-injection sanitization, webhook payload filtering, strict CSP headers, and negative API input rejection.
