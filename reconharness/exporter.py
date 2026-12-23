"""Enterprise Excel reconciliation pack and webhook escalation payload exporters.

All text cells are sanitized against spreadsheet formula injection (CWE-1236) before writing.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from reconharness.database import ReconDatabase
from reconharness.models import MatchStatus, ReconciliationResult

DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_excel_text(value: Any) -> Any:
    """Neutralize formula injection in string cells while preserving numbers."""
    if value is None:
        return ""
    if isinstance(value, (int, float, Decimal)):
        return float(value) if isinstance(value, Decimal) else value
    s = str(value)
    if s and s[0] in DANGEROUS_PREFIXES:
        return "'" + s
    return s


def _style_header_row(ws: Any, fill_hex: str = "0F172A") -> None:
    fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
    font = Font(color="FFFFFF", bold=True, size=10)
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"


def _auto_fit(ws: Any, max_width: int = 44) -> None:
    for col_idx in range(1, ws.max_column + 1):
        letter = get_column_letter(col_idx)
        best = 12
        for cell in ws[letter][:200]:
            val = "" if cell.value is None else str(cell.value)
            best = max(best, min(len(val) + 3, max_width))
        ws.column_dimensions[letter].width = best


def export_excel_pack(db: ReconDatabase, output_path: str | Path) -> Path:
    """Export multi-sheet CFO/AP-ready Excel reconciliation workbook."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    summary = db.compute_portfolio_summary()
    results = db.list_results()
    audit_events = db.list_audit_events(limit=500)
    chain_check = db.verify_audit_chain()

    wb = Workbook()

    # Sheet 1: Executive Summary
    ws_sum = wb.active
    ws_sum.title = "Executive Summary"
    ws_sum.append(["Metric", "Value"])
    _style_header_row(ws_sum, "0F172A")
    kpi_rows = [
        ("Total Invoices Processed", summary["total_invoices"]),
        ("Auto-Matched (3-Way + 2B)", summary["matched_count"]),
        ("Exceptions Flagged", summary["exception_count"]),
        ("Auto-Match Rate (%)", Decimal(summary["auto_match_rate_pct"])),
        ("Total Invoice Value (INR)", Decimal(summary["total_invoice_value"])),
        ("Total GST Tax (INR)", Decimal(summary["total_gst_tax"])),
        ("Amount at Risk (INR)", Decimal(summary["amount_at_risk"])),
        ("ITC at Risk (INR)", Decimal(summary["itc_at_risk"])),
        ("Audit Chain Integrity", "VALID" if chain_check["valid"] else "COMPROMISED"),
        ("Audit Events Verified", chain_check["checked_events"]),
    ]
    for label, val in kpi_rows:
        ws_sum.append([sanitize_excel_text(label), sanitize_excel_text(val)])
    ws_sum.append([])
    ws_sum.append(["Exception Code", "Count"])
    for code, count in summary["by_exception_code"].items():
        ws_sum.append([sanitize_excel_text(code), count])
    for row_idx in range(5, 10):
        ws_sum.cell(row=row_idx, column=2).number_format = "#,##0.00"
    _auto_fit(ws_sum)

    # Helper for invoice sheets
    headers = [
        "Invoice ID",
        "Invoice No",
        "PO No",
        "Vendor Name",
        "Vendor GSTIN",
        "Invoice Date",
        "Match Status",
        "Review Status",
        "ITC Status",
        "Severity",
        "Exception Codes",
        "Invoice Taxable (INR)",
        "Invoice Tax (INR)",
        "Invoice Total (INR)",
        "Amount at Risk (INR)",
        "ITC at Risk (INR)",
        "Discrepancy Details",
        "Reviewer",
        "Review Note",
    ]

    def _append_results_sheet(ws: Any, rows: list[ReconciliationResult], header_hex: str) -> None:
        ws.append(headers)
        _style_header_row(ws, header_hex)
        for r in rows:
            ws.append(
                [
                    sanitize_excel_text(r.invoice_id),
                    sanitize_excel_text(r.invoice_number),
                    sanitize_excel_text(r.po_number or ""),
                    sanitize_excel_text(r.vendor_name),
                    sanitize_excel_text(r.vendor_gstin),
                    sanitize_excel_text(r.invoice_date),
                    sanitize_excel_text(r.match_status.value),
                    sanitize_excel_text(r.review_status.value),
                    sanitize_excel_text(r.itc_status.value),
                    sanitize_excel_text(r.severity),
                    sanitize_excel_text(", ".join(c.value for c in r.exception_codes)),
                    sanitize_excel_text(r.invoice_taxable),
                    sanitize_excel_text(r.invoice_tax),
                    sanitize_excel_text(r.invoice_total),
                    sanitize_excel_text(r.amount_at_risk),
                    sanitize_excel_text(r.itc_at_risk),
                    sanitize_excel_text(" | ".join(d.message for d in r.discrepancies)),
                    sanitize_excel_text(r.reviewer or ""),
                    sanitize_excel_text(r.review_note or ""),
                ]
            )
        for col_idx in (12, 13, 14, 15, 16):
            for r_idx in range(2, ws.max_row + 1):
                ws.cell(row=r_idx, column=col_idx).number_format = "#,##0.00"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"
        _auto_fit(ws)

    # Sheet 2: Exceptions Queue
    ws_exc = wb.create_sheet("Exceptions Queue")
    exceptions = [r for r in results if r.match_status == MatchStatus.EXCEPTION]
    _append_results_sheet(ws_exc, exceptions, "991B1B")

    # Sheet 3: All Invoices
    ws_all = wb.create_sheet("All Reconciled")
    _append_results_sheet(ws_all, results, "1E3A5F")

    # Sheet 4: Vendor Exposure
    ws_v = wb.create_sheet("Vendor Exposure")
    ws_v.append(["Vendor Name", "Vendor GSTIN", "Invoices", "Exceptions", "Total Value (INR)", "Amount at Risk (INR)", "ITC at Risk (INR)"])
    _style_header_row(ws_v, "0F766E")
    for v in summary["top_vendors"]:
        ws_v.append(
            [
                sanitize_excel_text(v["vendor_name"]),
                sanitize_excel_text(v["vendor_gstin"]),
                v["invoices"],
                v["exceptions"],
                sanitize_excel_text(Decimal(v["total_value"])),
                sanitize_excel_text(Decimal(v["amount_at_risk"])),
                sanitize_excel_text(Decimal(v["itc_at_risk"])),
            ]
        )
    for col_idx in (5, 6, 7):
        for r_idx in range(2, ws_v.max_row + 1):
            ws_v.cell(row=r_idx, column=col_idx).number_format = "#,##0.00"
    _auto_fit(ws_v)

    # Sheet 5: Audit Trail
    ws_aud = wb.create_sheet("Audit Trail")
    ws_aud.append(["ID", "Timestamp", "Event Type", "Entity ID", "Actor", "Payload JSON", "Prev Hash", "Record Hash"])
    _style_header_row(ws_aud, "334155")
    for e in reversed(audit_events):
        ws_aud.append(
            [
                e.id,
                sanitize_excel_text(e.timestamp),
                sanitize_excel_text(e.event_type),
                sanitize_excel_text(e.entity_id),
                sanitize_excel_text(e.actor),
                sanitize_excel_text(e.payload_json),
                sanitize_excel_text(e.prev_hash),
                sanitize_excel_text(e.record_hash),
            ]
        )
    _auto_fit(ws_aud, max_width=52)

    wb.save(out)
    return out


def build_webhook_payloads(db: ReconDatabase, max_items: int = 50) -> list[dict[str, Any]]:
    """Build structured escalation webhook JSON payloads for HIGH/CRITICAL AP exceptions."""
    exceptions = [
        r
        for r in db.list_results(match_status=MatchStatus.EXCEPTION.value)
        if r.severity in ("HIGH", "CRITICAL")
    ]
    payloads: list[dict[str, Any]] = []
    for r in exceptions[:max_items]:
        payloads.append(
            {
                "event": "ap.reconciliation.exception",
                "severity": r.severity,
                "invoice_id": r.invoice_id,
                "invoice_number": r.invoice_number,
                "po_number": r.po_number,
                "vendor_name": r.vendor_name,
                "vendor_gstin": r.vendor_gstin,
                "exception_codes": [c.value for c in r.exception_codes],
                "itc_status": r.itc_status.value,
                "amount_at_risk_inr": str(r.amount_at_risk),
                "itc_at_risk_inr": str(r.itc_at_risk),
                "summary": f"{r.invoice_number} ({r.vendor_name}) flagged: {', '.join(c.value for c in r.exception_codes)}",
                "recommended_route": "tax_compliance_team"
                if r.itc_status.value == "BLOCKED_COMPLIANCE"
                else "ap_procurement_queue",
            }
        )
    return payloads


def export_webhooks_json(db: ReconDatabase, output_path: str | Path) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payloads = build_webhook_payloads(db)
    out.write_text(json.dumps(payloads, indent=2), encoding="utf-8")
    return out
