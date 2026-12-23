"""Indian GST validation utilities: GSTIN Mod-36 checksum, state codes, and tax slabs."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional, Tuple

GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(GSTIN_CHARS)}
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
HSN_REGEX = re.compile(r"^[0-9]{4,8}$")

# Standard Indian GST state & union territory codes
GST_STATE_CODES: dict[str, str] = {
    "01": "Jammu & Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman & Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
    "99": "Centre Jurisdiction",
}

STANDARD_GST_RATES: frozenset[Decimal] = frozenset(
    {
        Decimal("0"),
        Decimal("0.25"),
        Decimal("3"),
        Decimal("5"),
        Decimal("12"),
        Decimal("18"),
        Decimal("28"),
    }
)


def normalize_gstin(gstin: str) -> str:
    """Trim whitespace and uppercase a GSTIN string."""
    return (gstin or "").strip().upper()


def compute_gstin_checksum(first_14: str) -> str:
    """Compute the 15th Mod-36 check character for a 14-character GSTIN prefix."""
    prefix = normalize_gstin(first_14)
    if len(prefix) != 14:
        raise ValueError(f"GSTIN prefix must be exactly 14 characters, got {len(prefix)}")
    total = 0
    for idx, ch in enumerate(prefix):
        if ch not in GSTIN_CHAR_TO_VAL:
            raise ValueError(f"Invalid GSTIN character {ch!r} at index {idx}")
        val = GSTIN_CHAR_TO_VAL[ch]
        factor = 1 if idx % 2 == 0 else 2
        prod = val * factor
        total += (prod // 36) + (prod % 36)
    check_val = (36 - (total % 36)) % 36
    return GSTIN_CHARS[check_val]


def make_valid_gstin(state_code: str, pan: str, entity_code: str = "1") -> str:
    """Build a syntactically valid GSTIN with accurate Mod-36 check digit."""
    state = state_code.strip().zfill(2)
    pan_u = pan.strip().upper()
    entity = entity_code.strip().upper()
    prefix = f"{state}{pan_u}{entity}Z"
    if len(prefix) != 14 or state not in GST_STATE_CODES:
        raise ValueError(f"Invalid GSTIN components: state={state!r}, pan={pan_u!r}, entity={entity!r}")
    return prefix + compute_gstin_checksum(prefix)


def validate_gstin(gstin: str) -> Tuple[bool, Optional[str]]:
    """Validate GSTIN format, state code, and Mod-36 checksum.

    Returns (is_valid, error_reason).
    """
    value = normalize_gstin(gstin)
    if not value:
        return False, "GSTIN is empty"
    if not GSTIN_REGEX.match(value):
        return False, f"GSTIN '{value}' does not match 15-character structure"
    state_code = value[:2]
    if state_code not in GST_STATE_CODES:
        return False, f"Unknown GST state code '{state_code}'"
    expected = compute_gstin_checksum(value[:14])
    if value[14] != expected:
        return False, f"Invalid GSTIN checksum: expected '{expected}', got '{value[14]}'"
    return True, None


def get_state_code(gstin: str) -> Optional[str]:
    """Extract valid 2-digit state code from GSTIN."""
    value = normalize_gstin(gstin)
    if len(value) >= 2 and value[:2] in GST_STATE_CODES:
        return value[:2]
    return None


def expected_supply_type(vendor_gstin: str, buyer_gstin: str) -> Optional[str]:
    """Determine 'INTRA_STATE' (CGST+SGST) or 'INTER_STATE' (IGST) supply."""
    v_state = get_state_code(vendor_gstin)
    b_state = get_state_code(buyer_gstin)
    if not v_state or not b_state:
        return None
    return "INTRA_STATE" if v_state == b_state else "INTER_STATE"


def is_valid_hsn(hsn: str) -> bool:
    """Validate 4-8 digit Indian HSN/SAC code."""
    return bool(HSN_REGEX.match((hsn or "").strip()))


def normalize_invoice_number(inv_no: str) -> str:
    """Normalize invoice number for duplicate detection (uppercase, strip spaces/leading zeros in suffix)."""
    cleaned = re.sub(r"[^A-Z0-9]", "", (inv_no or "").strip().upper())
    return cleaned
