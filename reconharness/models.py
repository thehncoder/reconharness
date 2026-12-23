"""Strict Pydantic v2 domain models with Decimal accounting precision."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

TWO_DP = Decimal("0.01")
FOUR_DP = Decimal("0.0001")


def to_money(value: Any) -> Decimal:
    """Parse exact finite Decimal quantized to 2 decimal places (INR paise)."""
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid monetary value")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal amount: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite amount not allowed: {value!r}")
    return dec.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def to_qty(value: Any) -> Decimal:
    """Parse exact finite Decimal quantity quantized to 4 decimal places."""
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid quantity")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid quantity: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite quantity not allowed: {value!r}")
    return dec.quantize(FOUR_DP, rounding=ROUND_HALF_UP)


class ExceptionCode(str, Enum):
    INVALID_GSTIN = "INVALID_GSTIN"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    MISSING_PO = "MISSING_PO"
    MISSING_GRN = "MISSING_GRN"
    TAX_TYPE_MISMATCH = "TAX_TYPE_MISMATCH"
    TAX_CALC_ERROR = "TAX_CALC_ERROR"
    GST_RATE_MISMATCH = "GST_RATE_MISMATCH"
    PRICE_VARIANCE = "PRICE_VARIANCE"
    QTY_VARIANCE = "QTY_VARIANCE"
    MISSING_IN_GSTR2B = "MISSING_IN_GSTR2B"
    GSTR2B_MISMATCH = "GSTR2B_MISMATCH"


class MatchStatus(str, Enum):
    MATCHED = "MATCHED"
    EXCEPTION = "EXCEPTION"


class ITCStatus(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    HOLD_PENDING_2B = "HOLD_PENDING_2B"
    BLOCKED_COMPLIANCE = "BLOCKED_COMPLIANCE"
    PARTIAL_REVIEW = "PARTIAL_REVIEW"


class ReviewStatus(str, Enum):
    AUTO_CLEARED = "AUTO_CLEARED"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED_WITH_OVERRIDE = "APPROVED_WITH_OVERRIDE"
    HOLD_DISPUTE = "HOLD_DISPUTE"
    REJECTED = "REJECTED"


class PurchaseOrder(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    po_number: str = Field(min_length=1, max_length=64)
    vendor_name: str = Field(min_length=1, max_length=160)
    vendor_gstin: str = Field(min_length=1, max_length=20)
    hsn_code: str = Field(min_length=4, max_length=8)
    ordered_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    gst_rate: Decimal = Field(ge=0, le=Decimal("100"))
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    po_date: date
    description: str = Field(default="", max_length=400)

    @field_validator("ordered_qty", mode="before")
    @classmethod
    def _v_qty(cls, v: Any) -> Decimal:
        return to_qty(v)

    @field_validator("unit_price", "gst_rate", mode="before")
    @classmethod
    def _v_money(cls, v: Any) -> Decimal:
        return to_money(v)


class GoodsReceiptNote(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    grn_number: str = Field(min_length=1, max_length=64)
    po_number: str = Field(min_length=1, max_length=64)
    received_qty: Decimal = Field(ge=0)
    accepted_qty: Decimal = Field(ge=0)
    grn_date: date
    warehouse: str = Field(default="MAIN-WH", max_length=64)
    remarks: str = Field(default="", max_length=400)

    @field_validator("received_qty", "accepted_qty", mode="before")
    @classmethod
    def _v_qty(cls, v: Any) -> Decimal:
        return to_qty(v)


class VendorInvoice(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    invoice_id: str = Field(min_length=1, max_length=64)
    invoice_number: str = Field(min_length=1, max_length=64)
    po_number: Optional[str] = Field(default=None, max_length=64)
    vendor_name: str = Field(min_length=1, max_length=160)
    vendor_gstin: str = Field(min_length=1, max_length=32)
    buyer_gstin: str = Field(min_length=1, max_length=32)
    invoice_date: date
    hsn_code: str = Field(min_length=1, max_length=16)
    billed_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    taxable_value: Decimal = Field(ge=0)
    gst_rate: Decimal = Field(ge=0, le=Decimal("100"))
    cgst: Decimal = Field(default=Decimal("0.00"), ge=0)
    sgst: Decimal = Field(default=Decimal("0.00"), ge=0)
    igst: Decimal = Field(default=Decimal("0.00"), ge=0)
    total_amount: Decimal = Field(ge=0)
    description: str = Field(default="", max_length=500)

    @field_validator("billed_qty", mode="before")
    @classmethod
    def _v_qty(cls, v: Any) -> Decimal:
        return to_qty(v)

    @field_validator("unit_price", "taxable_value", "gst_rate", "cgst", "sgst", "igst", "total_amount", mode="before")
    @classmethod
    def _v_money(cls, v: Any) -> Decimal:
        return to_money(v)

    @property
    def total_tax(self) -> Decimal:
        return (self.cgst + self.sgst + self.igst).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class GSTR2BRecord(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    vendor_gstin: str = Field(min_length=1, max_length=32)
    invoice_number: str = Field(min_length=1, max_length=64)
    invoice_date: date
    taxable_value: Decimal = Field(ge=0)
    cgst: Decimal = Field(default=Decimal("0.00"), ge=0)
    sgst: Decimal = Field(default=Decimal("0.00"), ge=0)
    igst: Decimal = Field(default=Decimal("0.00"), ge=0)
    filing_period: str = Field(min_length=6, max_length=10)
    itc_available: bool = True

    @field_validator("taxable_value", "cgst", "sgst", "igst", mode="before")
    @classmethod
    def _v_money(cls, v: Any) -> Decimal:
        return to_money(v)

    @property
    def total_tax(self) -> Decimal:
        return (self.cgst + self.sgst + self.igst).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class DiscrepancyDetail(BaseModel):
    code: ExceptionCode
    severity: str = Field(pattern=r"^(LOW|MEDIUM|HIGH|CRITICAL)$")
    field: str
    expected: str
    actual: str
    message: str


class ReconciliationResult(BaseModel):
    invoice_id: str
    invoice_number: str
    po_number: Optional[str]
    vendor_name: str
    vendor_gstin: str
    buyer_gstin: str
    invoice_date: str
    fingerprint: str
    match_status: MatchStatus
    review_status: ReviewStatus
    itc_status: ITCStatus
    exception_codes: list[ExceptionCode]
    discrepancies: list[DiscrepancyDetail]
    invoice_taxable: Decimal
    invoice_tax: Decimal
    invoice_total: Decimal
    po_unit_price: Optional[Decimal] = None
    inv_unit_price: Decimal
    grn_accepted_qty: Optional[Decimal] = None
    inv_billed_qty: Decimal
    gstr2b_taxable: Optional[Decimal] = None
    gstr2b_tax: Optional[Decimal] = None
    amount_at_risk: Decimal
    itc_at_risk: Decimal
    severity: str
    reviewer: Optional[str] = None
    review_note: Optional[str] = None
    adjustment_note: Optional[str] = None
    reviewed_at: Optional[str] = None
    reconciled_at: str


class ExceptionExplanation(BaseModel):
    """Strictly read-only explanation generated by the bounded AI harness."""

    invoice_id: str
    summary: str
    root_cause: str
    recommended_action: str
    vendor_email_draft: str
    proposed_journal_note: str
    confidence_label: str = Field(pattern=r"^(HIGH|MEDIUM|LOW)$")
    provider: str
    model: str
    fallback_used: bool
    fallback_reason: Optional[str] = None
    ledger_mutation_allowed: bool = False
    security_warnings: list[str] = Field(default_factory=list)
    generated_at: str


class ReviewDecisionRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    action: ReviewStatus
    reviewer: str = Field(min_length=2, max_length=80)
    reason: str = Field(min_length=5, max_length=500)
    adjustment_note: Optional[str] = Field(default=None, max_length=500)


class ReconciliationConfig(BaseModel):
    """Configurable matching tolerances."""

    buyer_gstin: str = "27AABCR4821F1Z5"
    price_tolerance_pct: Decimal = Decimal("0.50")
    price_tolerance_abs: Decimal = Decimal("1.00")
    tax_rounding_tolerance: Decimal = Decimal("1.00")
    gstr2b_tolerance: Decimal = Decimal("1.00")


class AuditEvent(BaseModel):
    id: int
    timestamp: str
    event_type: str
    entity_id: str
    actor: str
    payload_json: str
    prev_hash: str
    record_hash: str


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
