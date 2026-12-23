from reconharness.gst import (
    compute_gstin_checksum,
    expected_supply_type,
    is_valid_hsn,
    make_valid_gstin,
    normalize_invoice_number,
    validate_gstin,
)


def test_gstin_roundtrip_and_checksum():
    g = make_valid_gstin("27", "AABCR4821F", "1")
    assert len(g) == 15
    assert validate_gstin(g) == (True, None)
    assert validate_gstin(f"  {g.lower()}  ") == (True, None)
    assert g[-1] == compute_gstin_checksum(g[:14])


def test_gstin_rejects_corrupted_checksum_and_bad_state():
    valid = make_valid_gstin("29", "AABCK4403D", "1")
    bad_check = valid[:-1] + ("0" if valid[-1] != "0" else "1")
    ok, err = validate_gstin(bad_check)
    assert not ok
    assert "checksum" in err.lower()

    ok2, err2 = validate_gstin("90AABCK4403D1Z5")
    assert not ok2
    assert "state code" in err2.lower()

    ok3, _ = validate_gstin("NOT-A-GSTIN")
    assert not ok3

    ok4, _ = validate_gstin("")
    assert not ok4


def test_supply_type_and_helpers():
    mh = make_valid_gstin("27", "AAACA1201B", "1")
    mh2 = make_valid_gstin("27", "AABCR4821F", "1")
    ka = make_valid_gstin("29", "AABCK4403D", "1")
    assert expected_supply_type(mh, mh2) == "INTRA_STATE"
    assert expected_supply_type(ka, mh2) == "INTER_STATE"
    assert is_valid_hsn("8471")
    assert is_valid_hsn("998311")
    assert not is_valid_hsn("12")
    assert normalize_invoice_number("  inv-26/001 ") == "INV26001"
