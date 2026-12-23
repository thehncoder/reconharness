# ReconHarness

I built this to handle 3-way Accounts Payable and GST invoice reconciliation without letting an LLM touch the math.

When a company buys something, finance teams have to compare four records before paying or claiming Input Tax Credit (ITC): the purchase order, the goods receipt note, the vendor invoice, and the supplier's GSTR-2B filing. Doing it in spreadsheets misses duplicates and wrong tax splits, while asking a language model to check numbers directly leads to silent errors.

So ReconHarness splits the job in two: Python rules handle all calculations, and an optional AI layer only explains flagged issues and drafts emails.

## How it works

- **Deterministic engine (`reconciler.py`, `gst.py`):** Uses `Decimal` arithmetic (`ROUND_HALF_UP`) instead of floats to avoid rounding bugs. Checks 11 exception cases:
  - GSTIN format, state code, and Mod-36 check digit (`INVALID_GSTIN`)
  - Normalized SHA-256 duplicates (`DUPLICATE_INVOICE`)
  - Missing PO or missing GRN (`MISSING_PO`, `MISSING_GRN`)
  - Over-billing against accepted qty across multiple GRNs (`QTY_VARIANCE`)
  - Unit price variance beyond tolerance (`PRICE_VARIANCE`)
  - GST rate mismatch against the PO (`GST_RATE_MISMATCH`)
  - Intra-state (`CGST + SGST`) vs inter-state (`IGST`) errors (`TAX_TYPE_MISMATCH`)
  - Arithmetic errors on taxable value, tax, or total (`TAX_CALC_ERROR`)
  - Missing in GSTR-2B or value mismatch against GSTR-2B (`MISSING_IN_GSTR2B`, `GSTR2B_MISMATCH`)
- **Read-only AI helper (`harness.py`):** Explains flagged invoices, drafts vendor escalation emails, and suggests journal notes. It cannot change numbers or approve invoices. Without `RECON_LLM_BASE_URL` and `RECON_LLM_API_KEY`, it uses deterministic templates and marks `fallback_used: true`. If an LLM is configured and alters the invoice total in its text, the response is rejected and falls back to the template. Untrusted vendor descriptions are also checked for common prompt-injection phrases.
- **Storage, approvals, and exports (`database.py`, `exporter.py`):** Saves results in SQLite (WAL mode) with exact decimal text columns. Flagged invoices require an explicit human decision (`HOLD_DISPUTE`, `APPROVED_WITH_OVERRIDE`, or `REJECTED`), and every event is appended to a SHA-256 hash-chained `audit_log`. Exports a 5-sheet Excel workbook (leading `=`, `+`, `-`, `@` neutralized against formula injection) and JSON webhook payloads for high/critical issues.

## Run it locally

No API keys are required.

```bash
pip install -r requirements.txt
python -m reconharness.cli demo
python -m reconharness.cli serve --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` and click **Load Demo (120 Invoices)**.

Other CLI commands:

```bash
python -m reconharness.cli generate-data --out-dir sample_data
python -m reconharness.cli evaluate
python -m reconharness.cli export --export-dir exports
python -m reconharness.cli verify-audit
```

There is also a `Dockerfile` and `docker-compose.yml` if you want to run it in a container (`docker compose up --build`).

## Tests and evaluation

```bash
python -m pytest -v
```

All 17 tests pass locally (0 warnings), covering GSTIN Mod-36 validation, `Decimal` precision (`3 * 0.10 = 0.30`), multi-GRN matching, SQLite persistence across restarts, maker-checker transition limits, direct SQL tampering detection on the audit log, SQL injection safety, LLM numeric drift rejection, Excel formula sanitization, and negative API inputs.

Running `python -m reconharness.cli evaluate` against the included 120-invoice synthetic dataset (`sample_data/`, seed `2026`):

- **120/120 exact matches** (`72` clean, `48` flagged, 0 false positives, 0 false negatives)
- Includes planted edge cases: `₹0.40` rounding within tolerance, split GRNs, normalized duplicate invoice IDs, corrupted GSTIN checksums, a prompt-injection description, and a vendor name containing an Excel formula string (`=CMD|' /C calc'!A0`)

## Honest limits

- The 120/120 score only confirms that the rules match the synthetic ground truth I generated. It does not measure real-world ERP or invoice accuracy.
- Input is currently JSON / REST API only. There is no PDF OCR or CSV upload parser yet.
- GitHub Actions runs `pytest` and `evaluate` on push; the Docker config is included but was not run on a remote deployment yet.
- Without an LLM key configured, explanations come from rule-based templates (intentionally transparent rather than hidden behind a mock).

## License & author

Built by [Harshit Nigam](https://github.com/thehncoder) · [Portfolio](https://mrhn.in)
