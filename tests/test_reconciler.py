from datetime import date
from decimal import Decimal

from reconharness.cli import _evaluate_against_ground_truth
from reconharness.data_gen import generate_benchmark_dataset
from reconharness.gst import make_valid_gstin
from reconharness.models import (
    ExceptionCode,
    GSTR2BRecord,
    GoodsReceiptNote,
    MatchStatus,
    PurchaseOrder,
    ReconciliationConfig,
    VendorInvoice,
)
from reconharness.reconciler import ReconciliationEngine

BUYER = make_valid_gstin("27", "AABCR4821F", "1")
VENDOR_MH = make_valid_gstin("27", "AAACA1201B", "1")
VENDOR_KA = make_valid_gstin("29", "AABCK4403D", "1")


def _base_po(po_no="PO-1", vendor_gstin=VENDOR_MH, qty="10", price="100.00", rate="18"):
    return PurchaseOrder(
        po_number=po_no,
        vendor_name="Vendor A",
        vendor_gstin=vendor_gstin,
        hsn_code="4819",
        ordered_qty=Decimal(qty),
        unit_price=Decimal(price),
        gst_rate=Decimal(rate),
        po_date=date(2026, 11, 1),
    )


def test_decimal_precision_avoids_float_trap():
    # Classic float trap: 3 * 0.1 == 0.30000000000000004 in IEEE 754 floats
    po = _base_po(qty="3", price="0.10", rate="0")
    grn = GoodsReceiptNote(
        grn_number="GRN-1", po_number="PO-1", received_qty="3", accepted_qty="3", grn_date=date(2026, 11, 2)
    )
    inv = VendorInvoice(
        invoice_id="INV-FLOAT",
        invoice_number="F-1",
        po_number="PO-1",
        vendor_name="Vendor A",
        vendor_gstin=VENDOR_MH,
        buyer_gstin=BUYER,
        invoice_date=date(2026, 11, 3),
        hsn_code="4819",
        billed_qty="3",
        unit_price="0.10",
        taxable_value="0.30",
        gst_rate="0",
        total_amount="0.30",
    )
    g2b = GSTR2BRecord(
        vendor_gstin=VENDOR_MH,
        invoice_number="F-1",
        invoice_date=date(2026, 11, 3),
        taxable_value="0.30",
        filing_period="112026",
    )
    res = ReconciliationEngine(ReconciliationConfig(buyer_gstin=BUYER)).reconcile_batch([inv], [po], [grn], [g2b])
    assert res[0].match_status == MatchStatus.MATCHED
    assert res[0].invoice_total == Decimal("0.30")


def test_full_120_invoice_benchmark_achieves_perfect_exact_match():
    data = generate_benchmark_dataset(seed=2026)
    engine = ReconciliationEngine(ReconciliationConfig(buyer_gstin=data["buyer_gstin"]))
    results = engine.reconcile_batch(
        data["invoices"], data["purchase_orders"], data["grns"], data["gstr2b_records"]
    )
    metrics = _evaluate_against_ground_truth(results, data["ground_truth"])
    assert metrics["total_invoices"] == 120
    assert metrics["exact_match_rate_pct"] == 100.0
    assert metrics["micro_f1"] == 1.0
    assert metrics["false_positives"] == 0
    assert metrics["false_negatives"] == 0


def test_inter_state_cgst_sgst_flagged():
    po = _base_po(vendor_gstin=VENDOR_KA)
    grn = GoodsReceiptNote(
        grn_number="GRN-2", po_number="PO-1", received_qty="10", accepted_qty="10", grn_date=date(2026, 11, 2)
    )
    inv = VendorInvoice(
        invoice_id="INV-TAXTYPE",
        invoice_number="KA-1",
        po_number="PO-1",
        vendor_name="KA Vendor",
        vendor_gstin=VENDOR_KA,
        buyer_gstin=BUYER,
        invoice_date=date(2026, 11, 3),
        hsn_code="4819",
        billed_qty="10",
        unit_price="100.00",
        taxable_value="1000.00",
        gst_rate="18",
        cgst="90.00",
        sgst="90.00",
        igst="0.00",
        total_amount="1180.00",
    )
    g2b = GSTR2BRecord(
        vendor_gstin=VENDOR_KA,
        invoice_number="KA-1",
        invoice_date=date(2026, 11, 3),
        taxable_value="1000.00",
        cgst="90.00",
        sgst="90.00",
        filing_period="112026",
    )
    res = ReconciliationEngine(ReconciliationConfig(buyer_gstin=BUYER)).reconcile_batch([inv], [po], [grn], [g2b])[0]
    assert ExceptionCode.TAX_TYPE_MISMATCH in res.exception_codes
    assert res.itc_at_risk == Decimal("180.00")


def test_multi_grn_partial_aggregation():
    po = _base_po(qty="10", price="100.00")
    grns = [
        GoodsReceiptNote(grn_number="GRN-A", po_number="PO-1", received_qty="4", accepted_qty="4", grn_date=date(2026, 11, 2)),
        GoodsReceiptNote(grn_number="GRN-B", po_number="PO-1", received_qty="6", accepted_qty="6", grn_date=date(2026, 11, 3)),
    ]
    inv = VendorInvoice(
        invoice_id="INV-MGRN",
        invoice_number="M-1",
        po_number="PO-1",
        vendor_name="Vendor A",
        vendor_gstin=VENDOR_MH,
        buyer_gstin=BUYER,
        invoice_date=date(2026, 11, 4),
        hsn_code="4819",
        billed_qty="10",
        unit_price="100.00",
        taxable_value="1000.00",
        gst_rate="18",
        cgst="90.00",
        sgst="90.00",
        total_amount="1180.00",
    )
    g2b = GSTR2BRecord(
        vendor_gstin=VENDOR_MH,
        invoice_number="M-1",
        invoice_date=date(2026, 11, 4),
        taxable_value="1000.00",
        cgst="90.00",
        sgst="90.00",
        filing_period="112026",
    )
    res = ReconciliationEngine(ReconciliationConfig(buyer_gstin=BUYER)).reconcile_batch([inv], [po], grns, [g2b])[0]
    assert res.match_status == MatchStatus.MATCHED
    assert res.grn_accepted_qty == Decimal("10.0000")
