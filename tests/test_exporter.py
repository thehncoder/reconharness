from openpyxl import load_workbook

from reconharness.cli import load_demo_into_db
from reconharness.database import ReconDatabase
from reconharness.exporter import build_webhook_payloads, export_excel_pack, sanitize_excel_text


def test_formula_injection_sanitized():
    assert sanitize_excel_text("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_excel_text("+1+1") == "'+1+1"
    assert sanitize_excel_text("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_excel_text("-2+3") == "'-2+3"
    assert sanitize_excel_text("Safe Vendor Pvt Ltd") == "Safe Vendor Pvt Ltd"


def test_excel_pack_has_all_sheets_and_sanitizes_vendor(tmp_path):
    db = ReconDatabase(tmp_path / "exp.db")
    load_demo_into_db(db)
    out = export_excel_pack(db, tmp_path / "pack.xlsx")
    wb = load_workbook(out)
    assert wb.sheetnames == [
        "Executive Summary",
        "Exceptions Queue",
        "All Reconciled",
        "Vendor Exposure",
        "Audit Trail",
    ]
    ws_exc = wb["Exceptions Queue"]
    vendors = [row[3].value for row in ws_exc.iter_rows(min_row=2)]
    # The planted SECURITY_COMBO vendor name starts with '=CMD...' and must be prefixed with "'"
    cmd_entries = [v for v in vendors if v and "CMD|" in str(v)]
    assert len(cmd_entries) == 1
    assert str(cmd_entries[0]).startswith("'=CMD|")


def test_webhook_payloads_only_high_and_critical(tmp_path):
    db = ReconDatabase(tmp_path / "wh.db")
    load_demo_into_db(db)
    payloads = build_webhook_payloads(db)
    assert len(payloads) > 0
    assert all(p["severity"] in ("HIGH", "CRITICAL") for p in payloads)
