import sqlite3

import pytest

from reconharness.cli import load_demo_into_db
from reconharness.database import ReconDatabase
from reconharness.models import MatchStatus, ReviewStatus


def test_sqlite_persistence_and_maker_checker_transitions(tmp_path):
    db_file = tmp_path / "recon.db"
    db = ReconDatabase(db_file)
    load_demo_into_db(db)

    exc = db.list_results(match_status=MatchStatus.EXCEPTION.value)[0]
    clean = db.list_results(match_status=MatchStatus.MATCHED.value)[0]

    # Auto-cleared invoice cannot be transitioned
    with pytest.raises(ValueError):
        db.apply_review_decision(clean.invoice_id, ReviewStatus.REJECTED, "Tester", "Should fail")

    # Valid transition: PENDING_REVIEW -> HOLD_DISPUTE -> APPROVED_WITH_OVERRIDE
    held = db.apply_review_decision(exc.invoice_id, ReviewStatus.HOLD_DISPUTE, "Priya", "Awaiting vendor CN")
    assert held.review_status == ReviewStatus.HOLD_DISPUTE

    # Reopen a new DB handle to prove real SQLite persistence
    db2 = ReconDatabase(db_file)
    reloaded = db2.get_result(exc.invoice_id)
    assert reloaded is not None
    assert reloaded.review_status == ReviewStatus.HOLD_DISPUTE
    assert reloaded.reviewer == "Priya"

    approved = db2.apply_review_decision(exc.invoice_id, ReviewStatus.APPROVED_WITH_OVERRIDE, "CFO", "CN received")
    assert approved.review_status == ReviewStatus.APPROVED_WITH_OVERRIDE

    # Finalized invoice cannot be re-rejected
    with pytest.raises(ValueError):
        db2.apply_review_decision(exc.invoice_id, ReviewStatus.REJECTED, "CFO", "Double change")

    assert db2.verify_audit_chain()["valid"] is True


def test_audit_chain_detects_direct_sql_tampering(tmp_path):
    db_file = tmp_path / "tamper.db"
    db = ReconDatabase(db_file)
    load_demo_into_db(db)
    assert db.verify_audit_chain()["valid"] is True

    # Simulate insider tampering with an audit row directly in SQLite
    conn = sqlite3.connect(str(db_file))
    conn.execute("UPDATE audit_log SET actor = 'malicious_editor' WHERE id = 1")
    conn.commit()
    conn.close()

    verification = db.verify_audit_chain()
    assert verification["valid"] is False
    assert verification["broken_at_id"] == 1


def test_sql_injection_payload_in_search_is_inert(tmp_path):
    db = ReconDatabase(tmp_path / "sqli.db")
    load_demo_into_db(db)
    rows = db.list_results(search="' OR '1'='1")
    assert rows == []
    assert db.verify_audit_chain()["valid"] is True
