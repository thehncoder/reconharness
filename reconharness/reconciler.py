"""Deterministic 3-way AP (PO + GRN + Vendor Invoice) & GSTR-2B reconciliation engine.

Zero floating-point math is used anywhere in this module. All monetary and quantity
comparisons operate strictly on finite `Decimal` values quantized with ROUND_HALF_UP.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from reconharness.gst import (
    expected_supply_type,
    normalize_gstin,
    normalize_invoice_number,
    validate_gstin,
)
from reconharness.models import (
    DiscrepancyDetail,
    ExceptionCode,
    GSTR2BRecord,
    GoodsReceiptNote,
    ITCStatus,
    MatchStatus,
    PurchaseOrder,
    ReconciliationConfig,
    ReconciliationResult,
    ReviewStatus,
    TWO_DP,
    VendorInvoice,
    utc_now_iso,
)

SEVERITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

CODE_SEVERITY: dict[ExceptionCode, str] = {
    ExceptionCode.INVALID_GSTIN: "CRITICAL",
    ExceptionCode.DUPLICATE_INVOICE: "CRITICAL",
    ExceptionCode.MISSING_PO: "HIGH",
    ExceptionCode.MISSING_GRN: "HIGH",
    ExceptionCode.TAX_TYPE_MISMATCH: "HIGH",
    ExceptionCode.TAX_CALC_ERROR: "HIGH",
    ExceptionCode.GST_RATE_MISMATCH: "HIGH",
    ExceptionCode.PRICE_VARIANCE: "MEDIUM",
    ExceptionCode.QTY_VARIANCE: "HIGH",
    ExceptionCode.MISSING_IN_GSTR2B: "HIGH",
    ExceptionCode.GSTR2B_MISMATCH: "MEDIUM",
}

ITC_BLOCKING_CODES = frozenset(
    {
        ExceptionCode.INVALID_GSTIN,
        ExceptionCode.DUPLICATE_INVOICE,
        ExceptionCode.TAX_TYPE_MISMATCH,
        ExceptionCode.TAX_CALC_ERROR,
        ExceptionCode.GST_RATE_MISMATCH,
    }
)


def _money(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def compute_invoice_fingerprint(vendor_gstin: str, invoice_number: str) -> str:
    """Compute deterministic SHA-256 fingerprint for duplicate invoice detection."""
    canon_gstin = normalize_gstin(vendor_gstin)
    canon_inv = normalize_invoice_number(invoice_number)
    material = f"{canon_gstin}|{canon_inv}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _max_severity(discrepancies: list[DiscrepancyDetail]) -> str:
    if not discrepancies:
        return "LOW"
    return max((d.severity for d in discrepancies), key=lambda s: SEVERITY_RANK[s])


def _determine_itc_status(codes: set[ExceptionCode]) -> ITCStatus:
    if not codes:
        return ITCStatus.ELIGIBLE
    if codes & ITC_BLOCKING_CODES:
        return ITCStatus.BLOCKED_COMPLIANCE
    if ExceptionCode.MISSING_IN_GSTR2B in codes:
        return ITCStatus.HOLD_PENDING_2B
    return ITCStatus.PARTIAL_REVIEW


class ReconciliationEngine:
    """Deterministic rule-based 3-way AP & GSTR-2B matching engine."""

    def __init__(self, config: Optional[ReconciliationConfig] = None) -> None:
        self.config = config or ReconciliationConfig()

    def reconcile_batch(
        self,
        invoices: list[VendorInvoice],
        purchase_orders: list[PurchaseOrder],
        grns: list[GoodsReceiptNote],
        gstr2b_records: list[GSTR2BRecord],
    ) -> list[ReconciliationResult]:
        po_map: dict[str, PurchaseOrder] = {po.po_number.upper(): po for po in purchase_orders}

        # Aggregate accepted quantities across all GRNs belonging to the same PO
        grn_qty_by_po: dict[str, Decimal] = {}
        for grn in grns:
            key = grn.po_number.upper()
            grn_qty_by_po[key] = grn_qty_by_po.get(key, Decimal("0.0000")) + grn.accepted_qty

        gstr2b_map: dict[tuple[str, str], GSTR2BRecord] = {}
        for rec in gstr2b_records:
            key = (normalize_gstin(rec.vendor_gstin), normalize_invoice_number(rec.invoice_number))
            gstr2b_map[key] = rec

        seen_fingerprints: dict[str, str] = {}
        results: list[ReconciliationResult] = []
        now = utc_now_iso()

        # Process in deterministic invoice_id order so duplicate flagging is reproducible
        for inv in sorted(invoices, key=lambda x: x.invoice_id):
            discrepancies: list[DiscrepancyDetail] = []
            v_gstin = normalize_gstin(inv.vendor_gstin)
            b_gstin = normalize_gstin(inv.buyer_gstin)
            fingerprint = compute_invoice_fingerprint(v_gstin, inv.invoice_number)
            inv_tax = inv.total_tax
            amount_at_risk = Decimal("0.00")
            itc_at_risk = Decimal("0.00")

            # 1. GSTIN format, state code, and Mod-36 checksum validation
            v_ok, v_err = validate_gstin(v_gstin)
            b_ok, b_err = validate_gstin(b_gstin)
            if not v_ok:
                discrepancies.append(
                    DiscrepancyDetail(
                        code=ExceptionCode.INVALID_GSTIN,
                        severity=CODE_SEVERITY[ExceptionCode.INVALID_GSTIN],
                        field="vendor_gstin",
                        expected="Valid 15-char GSTIN with Mod-36 checksum",
                        actual=v_gstin,
                        message=f"Vendor GSTIN invalid: {v_err}",
                    )
                )
            elif not b_ok:
                discrepancies.append(
                    DiscrepancyDetail(
                        code=ExceptionCode.INVALID_GSTIN,
                        severity=CODE_SEVERITY[ExceptionCode.INVALID_GSTIN],
                        field="buyer_gstin",
                        expected="Valid 15-char GSTIN with Mod-36 checksum",
                        actual=b_gstin,
                        message=f"Buyer GSTIN invalid: {b_err}",
                    )
                )

            # 2. Duplicate invoice detection via normalized SHA-256 fingerprint
            is_duplicate = False
            if fingerprint in seen_fingerprints:
                is_duplicate = True
                first_id = seen_fingerprints[fingerprint]
                discrepancies.append(
                    DiscrepancyDetail(
                        code=ExceptionCode.DUPLICATE_INVOICE,
                        severity=CODE_SEVERITY[ExceptionCode.DUPLICATE_INVOICE],
                        field="invoice_number",
                        expected=f"Unique invoice for vendor {v_gstin}",
                        actual=f"{inv.invoice_number} (matches {first_id})",
                        message=f"Duplicate invoice detected; matches earlier invoice '{first_id}' under same vendor GSTIN.",
                    )
                )
                amount_at_risk = max(amount_at_risk, inv.total_amount)
                itc_at_risk = max(itc_at_risk, inv_tax)
            else:
                seen_fingerprints[fingerprint] = inv.invoice_id

            # 3. PO lookup & 2-way match
            po_key = inv.po_number.upper() if inv.po_number else None
            po: Optional[PurchaseOrder] = po_map.get(po_key) if po_key else None
            grn_accepted_qty: Optional[Decimal] = None

            if not po:
                discrepancies.append(
                    DiscrepancyDetail(
                        code=ExceptionCode.MISSING_PO,
                        severity=CODE_SEVERITY[ExceptionCode.MISSING_PO],
                        field="po_number",
                        expected="Existing approved Purchase Order in ERP",
                        actual=inv.po_number or "(none)",
                        message=f"Purchase Order '{inv.po_number or 'NONE'}' not found in ERP master.",
                    )
                )
                amount_at_risk = max(amount_at_risk, inv.total_amount)
            else:
                # 4. Unit price variance against PO (exact Decimal math + tolerance)
                pct_tol = (po.unit_price * self.config.price_tolerance_pct / Decimal("100")).quantize(
                    TWO_DP, rounding=ROUND_HALF_UP
                )
                allowed_price_diff = max(self.config.price_tolerance_abs, pct_tol)
                price_diff = inv.unit_price - po.unit_price
                if price_diff > allowed_price_diff:
                    overcharge = _money(price_diff * inv.billed_qty)
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.PRICE_VARIANCE,
                            severity=CODE_SEVERITY[ExceptionCode.PRICE_VARIANCE],
                            field="unit_price",
                            expected=f"INR {po.unit_price} (+/- {allowed_price_diff})",
                            actual=f"INR {inv.unit_price}",
                            message=f"Unit price exceeds PO by INR {price_diff} ({overcharge} over billed qty).",
                        )
                    )
                    amount_at_risk = max(amount_at_risk, overcharge)

                # 5. GST rate check against contracted PO rate
                if inv.gst_rate != po.gst_rate:
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.GST_RATE_MISMATCH,
                            severity=CODE_SEVERITY[ExceptionCode.GST_RATE_MISMATCH],
                            field="gst_rate",
                            expected=f"{po.gst_rate}%",
                            actual=f"{inv.gst_rate}%",
                            message=f"Invoice GST rate {inv.gst_rate}% does not match PO rate {po.gst_rate}%.",
                        )
                    )
                    itc_at_risk = max(itc_at_risk, inv_tax)

                # 6. GRN lookup & 3-way quantity check
                if po_key not in grn_qty_by_po:
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.MISSING_GRN,
                            severity=CODE_SEVERITY[ExceptionCode.MISSING_GRN],
                            field="grn_accepted_qty",
                            expected=f"GRN covering {inv.billed_qty} units",
                            actual="No GRN found",
                            message=f"No Goods Receipt Note recorded for PO '{po.po_number}'. Hold payment until delivery confirmed.",
                        )
                    )
                    amount_at_risk = max(amount_at_risk, inv.total_amount)
                else:
                    grn_accepted_qty = grn_qty_by_po[po_key]
                    if inv.billed_qty > grn_accepted_qty:
                        excess_qty = inv.billed_qty - grn_accepted_qty
                        excess_value = _money(excess_qty * inv.unit_price)
                        discrepancies.append(
                            DiscrepancyDetail(
                                code=ExceptionCode.QTY_VARIANCE,
                                severity=CODE_SEVERITY[ExceptionCode.QTY_VARIANCE],
                                field="billed_qty",
                                expected=f"<= {grn_accepted_qty}",
                                actual=f"{inv.billed_qty}",
                                message=f"Billed qty exceeds GRN accepted qty by {excess_qty} units (INR {excess_value}).",
                            )
                        )
                        amount_at_risk = max(amount_at_risk, excess_value)

            # 7. Intra-state (CGST+SGST) vs Inter-state (IGST) supply-type rule
            if v_ok and b_ok:
                supply = expected_supply_type(v_gstin, b_gstin)
                if supply == "INTRA_STATE" and inv.igst > Decimal("0.00"):
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.TAX_TYPE_MISMATCH,
                            severity=CODE_SEVERITY[ExceptionCode.TAX_TYPE_MISMATCH],
                            field="igst",
                            expected="CGST + SGST (intra-state supply)",
                            actual=f"IGST INR {inv.igst}",
                            message=f"Intra-state supply ({v_gstin[:2]} -> {b_gstin[:2]}) incorrectly charged IGST instead of CGST+SGST.",
                        )
                    )
                    itc_at_risk = max(itc_at_risk, inv_tax)
                elif supply == "INTER_STATE" and (inv.cgst > Decimal("0.00") or inv.sgst > Decimal("0.00")):
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.TAX_TYPE_MISMATCH,
                            severity=CODE_SEVERITY[ExceptionCode.TAX_TYPE_MISMATCH],
                            field="cgst/sgst",
                            expected="IGST (inter-state supply)",
                            actual=f"CGST INR {inv.cgst} + SGST INR {inv.sgst}",
                            message=f"Inter-state supply ({v_gstin[:2]} -> {b_gstin[:2]}) incorrectly charged CGST+SGST instead of IGST.",
                        )
                    )
                    itc_at_risk = max(itc_at_risk, inv_tax)

            # 8. Tax & line-item arithmetic verification (exact Decimal)
            expected_taxable = _money(inv.billed_qty * inv.unit_price)
            expected_tax = _money(inv.taxable_value * inv.gst_rate / Decimal("100"))
            expected_total = _money(inv.taxable_value + inv_tax)
            tax_tol = self.config.tax_rounding_tolerance

            if (
                abs(inv.taxable_value - expected_taxable) > tax_tol
                or abs(inv_tax - expected_tax) > tax_tol
                or abs(inv.total_amount - expected_total) > tax_tol
            ):
                discrepancies.append(
                    DiscrepancyDetail(
                        code=ExceptionCode.TAX_CALC_ERROR,
                        severity=CODE_SEVERITY[ExceptionCode.TAX_CALC_ERROR],
                        field="tax_arithmetic",
                        expected=f"Taxable INR {expected_taxable}, Tax INR {expected_tax}, Total INR {expected_total}",
                        actual=f"Taxable INR {inv.taxable_value}, Tax INR {inv_tax}, Total INR {inv.total_amount}",
                        message="Invoice taxable value, GST tax, or grand total fails arithmetic verification.",
                    )
                )
                amount_at_risk = max(amount_at_risk, abs(inv.total_amount - expected_total), abs(inv_tax - expected_tax))
                itc_at_risk = max(itc_at_risk, inv_tax)

            # 9. GSTR-2B reconciliation (ITC eligibility)
            g2b_key = (v_gstin, normalize_invoice_number(inv.invoice_number))
            g2b: Optional[GSTR2BRecord] = gstr2b_map.get(g2b_key)
            if not is_duplicate:
                if g2b is None:
                    discrepancies.append(
                        DiscrepancyDetail(
                            code=ExceptionCode.MISSING_IN_GSTR2B,
                            severity=CODE_SEVERITY[ExceptionCode.MISSING_IN_GSTR2B],
                            field="gstr2b",
                            expected="Invoice reflected in supplier GSTR-2B",
                            actual="Not found in GSTR-2B",
                            message="Vendor has not filed this invoice in GSTR-2B; Input Tax Credit (ITC) is at risk.",
                        )
                    )
                    itc_at_risk = max(itc_at_risk, inv_tax)
                else:
                    taxable_diff = abs(inv.taxable_value - g2b.taxable_value)
                    tax_diff = abs(inv_tax - g2b.total_tax)
                    if taxable_diff > self.config.gstr2b_tolerance or tax_diff > self.config.gstr2b_tolerance:
                        discrepancies.append(
                            DiscrepancyDetail(
                                code=ExceptionCode.GSTR2B_MISMATCH,
                                severity=CODE_SEVERITY[ExceptionCode.GSTR2B_MISMATCH],
                                field="gstr2b_values",
                                expected=f"Taxable INR {inv.taxable_value}, Tax INR {inv_tax}",
                                actual=f"GSTR-2B Taxable INR {g2b.taxable_value}, Tax INR {g2b.total_tax}",
                                message=f"GSTR-2B filing differs by taxable INR {taxable_diff} and tax INR {tax_diff}.",
                            )
                        )
                        itc_at_risk = max(itc_at_risk, tax_diff)

            # Deduplicate exception codes preserving deterministic order
            unique_codes: list[ExceptionCode] = []
            seen_codes: set[ExceptionCode] = set()
            for d in discrepancies:
                if d.code not in seen_codes:
                    seen_codes.add(d.code)
                    unique_codes.append(d.code)

            if ExceptionCode.INVALID_GSTIN in seen_codes:
                itc_at_risk = max(itc_at_risk, inv_tax)
                amount_at_risk = max(amount_at_risk, inv_tax)

            is_matched = len(discrepancies) == 0
            results.append(
                ReconciliationResult(
                    invoice_id=inv.invoice_id,
                    invoice_number=inv.invoice_number,
                    po_number=inv.po_number,
                    vendor_name=inv.vendor_name,
                    vendor_gstin=v_gstin,
                    buyer_gstin=b_gstin,
                    invoice_date=inv.invoice_date.isoformat(),
                    fingerprint=fingerprint,
                    match_status=MatchStatus.MATCHED if is_matched else MatchStatus.EXCEPTION,
                    review_status=ReviewStatus.AUTO_CLEARED if is_matched else ReviewStatus.PENDING_REVIEW,
                    itc_status=_determine_itc_status(seen_codes),
                    exception_codes=unique_codes,
                    discrepancies=discrepancies,
                    invoice_taxable=inv.taxable_value,
                    invoice_tax=inv_tax,
                    invoice_total=inv.total_amount,
                    po_unit_price=po.unit_price if po else None,
                    inv_unit_price=inv.unit_price,
                    grn_accepted_qty=grn_accepted_qty,
                    inv_billed_qty=inv.billed_qty,
                    gstr2b_taxable=g2b.taxable_value if g2b else None,
                    gstr2b_tax=g2b.total_tax if g2b else None,
                    amount_at_risk=_money(amount_at_risk),
                    itc_at_risk=_money(itc_at_risk),
                    severity=_max_severity(discrepancies),
                    reconciled_at=now,
                )
            )

        return results
