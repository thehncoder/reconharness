from fastapi.testclient import TestClient

from reconharness.api import create_app


def test_end_to_end_api_and_security_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("RECON_DB_PATH", str(tmp_path / "api_test.db"))
    monkeypatch.delenv("RECON_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("RECON_LLM_API_KEY", raising=False)
    client = TestClient(create_app())

    # 1. Static UI & strict security headers
    ui = client.get("/")
    assert ui.status_code == 200
    assert ui.headers["x-content-type-options"] == "nosniff"
    assert ui.headers["x-frame-options"] == "DENY"
    assert "script-src 'self'" in ui.headers["content-security-policy"]

    # 2. Load 120-invoice dirty demo
    demo = client.post("/api/demo/load")
    assert demo.status_code == 200
    body = demo.json()
    assert body["summary"]["total_invoices"] == 120
    assert body["evaluation"]["exact_match_rate_pct"] == 100.0

    # 3. Inspect security combo invoice & verify prompt injection warning
    exc_rows = client.get("/api/results?match_status=EXCEPTION").json()
    sec_row = next(r for r in exc_rows if "CMD|" in r["vendor_name"])
    exp = client.post(f"/api/results/{sec_row['invoice_id']}/explain")
    assert exp.status_code == 200
    exp_json = exp.json()
    assert exp_json["provider"] == "deterministic"
    assert exp_json["ledger_mutation_allowed"] is False
    assert len(exp_json["security_warnings"]) >= 1

    # 4. Maker-checker decision + duplicate conflict check
    dec = client.post(
        f"/api/results/{sec_row['invoice_id']}/decision",
        json={"action": "REJECTED", "reviewer": "AP Head", "reason": "Confirmed price overcharge."},
    )
    assert dec.status_code == 200
    conflict = client.post(
        f"/api/results/{sec_row['invoice_id']}/decision",
        json={"action": "APPROVED_WITH_OVERRIDE", "reviewer": "AP Head", "reason": "Trying invalid override."},
    )
    assert conflict.status_code == 409

    # 5. Path traversal / malformed ID rejected
    bad_id = client.get("/api/results/..%2Fetc%2Fpasswd")
    assert bad_id.status_code in (400, 404)
    bad_id2 = client.get("/api/results/bad$id;drop")
    assert bad_id2.status_code == 400

    # 6. Excel & webhooks exports return valid responses
    xlsx = client.get("/api/export/excel")
    assert xlsx.status_code == 200
    assert xlsx.content[:2] == b"PK"  # ZIP magic bytes of .xlsx

    wh = client.get("/api/export/webhooks")
    assert wh.status_code == 200
    assert len(wh.json()) > 0

    # 7. Negative batch payload rejected by Pydantic
    neg = client.post(
        "/api/reconcile/batch",
        json={
            "invoices": [
                {
                    "invoice_id": "NEG-1",
                    "invoice_number": "N-1",
                    "vendor_name": "Bad",
                    "vendor_gstin": "27AAACA1201B1Z1",
                    "buyer_gstin": "27AABCR4821F1Z5",
                    "invoice_date": "2026-11-01",
                    "hsn_code": "4819",
                    "billed_qty": -5,
                    "unit_price": "100.00",
                    "taxable_value": "100.00",
                    "gst_rate": "18",
                    "total_amount": "118.00",
                }
            ]
        },
    )
    assert neg.status_code == 422

    # 8. Audit chain still valid after full flow
    audit = client.get("/api/audit/verify").json()
    assert audit["valid"] is True
