"""SQLite WAL persistence with exact Decimal TEXT storage and SHA-256 hash-chained audit log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Optional

from reconharness.models import (
    AuditEvent,
    DiscrepancyDetail,
    ExceptionCode,
    ExceptionExplanation,
    GSTR2BRecord,
    GoodsReceiptNote,
    ITCStatus,
    MatchStatus,
    PurchaseOrder,
    ReconciliationResult,
    ReviewStatus,
    to_money,
    to_qty,
    utc_now_iso,
)

GENESIS_HASH = "0" * 64

# Strict maker-checker state transition allowlist
ALLOWED_TRANSITIONS: dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.AUTO_CLEARED: frozenset(),
    ReviewStatus.PENDING_REVIEW: frozenset(
        {
            ReviewStatus.APPROVED_WITH_OVERRIDE,
            ReviewStatus.HOLD_DISPUTE,
            ReviewStatus.REJECTED,
        }
    ),
    ReviewStatus.HOLD_DISPUTE: frozenset(
        {
            ReviewStatus.APPROVED_WITH_OVERRIDE,
            ReviewStatus.REJECTED,
        }
    ),
    ReviewStatus.APPROVED_WITH_OVERRIDE: frozenset(),
    ReviewStatus.REJECTED: frozenset(),
}


def _canonical_json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def _compute_chain_hash(prev_hash: str, timestamp: str, event_type: str, entity_id: str, actor: str, payload_json: str) -> str:
    material = f"{prev_hash}|{timestamp}|{event_type}|{entity_id}|{actor}|{payload_json}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


class ReconDatabase:
    """Thread-safe SQLite repository with append-only tamper-evident audit trail."""

    def __init__(self, db_path: str | Path = "data/reconharness.db") -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._persistent_conn: Optional[sqlite3.Connection] = None
        if str(self.db_path) == ":memory:":
            self._persistent_conn = sqlite3.connect(":memory:")
            self._persistent_conn.row_factory = sqlite3.Row
            self._persistent_conn.execute("PRAGMA foreign_keys = ON;")
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._persistent_conn is not None:
            try:
                yield self._persistent_conn
                self._persistent_conn.commit()
            except Exception:
                self._persistent_conn.rollback()
                raise
            return

        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS purchase_orders (
                    po_number TEXT PRIMARY KEY,
                    vendor_name TEXT NOT NULL,
                    vendor_gstin TEXT NOT NULL,
                    hsn_code TEXT NOT NULL,
                    ordered_qty TEXT NOT NULL,
                    unit_price TEXT NOT NULL,
                    gst_rate TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    po_date TEXT NOT NULL,
                    description TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS goods_receipts (
                    grn_number TEXT PRIMARY KEY,
                    po_number TEXT NOT NULL,
                    received_qty TEXT NOT NULL,
                    accepted_qty TEXT NOT NULL,
                    grn_date TEXT NOT NULL,
                    warehouse TEXT NOT NULL,
                    remarks TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gstr2b_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vendor_gstin TEXT NOT NULL,
                    invoice_number_norm TEXT NOT NULL,
                    invoice_number TEXT NOT NULL,
                    invoice_date TEXT NOT NULL,
                    taxable_value TEXT NOT NULL,
                    cgst TEXT NOT NULL,
                    sgst TEXT NOT NULL,
                    igst TEXT NOT NULL,
                    filing_period TEXT NOT NULL,
                    itc_available INTEGER NOT NULL,
                    UNIQUE(vendor_gstin, invoice_number_norm)
                );

                CREATE TABLE IF NOT EXISTS reconciliation_results (
                    invoice_id TEXT PRIMARY KEY,
                    invoice_number TEXT NOT NULL,
                    po_number TEXT,
                    vendor_name TEXT NOT NULL,
                    vendor_gstin TEXT NOT NULL,
                    buyer_gstin TEXT NOT NULL,
                    invoice_date TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    match_status TEXT NOT NULL,
                    review_status TEXT NOT NULL,
                    itc_status TEXT NOT NULL,
                    exception_codes_json TEXT NOT NULL,
                    discrepancies_json TEXT NOT NULL,
                    invoice_taxable TEXT NOT NULL,
                    invoice_tax TEXT NOT NULL,
                    invoice_total TEXT NOT NULL,
                    po_unit_price TEXT,
                    inv_unit_price TEXT NOT NULL,
                    grn_accepted_qty TEXT,
                    inv_billed_qty TEXT NOT NULL,
                    gstr2b_taxable TEXT,
                    gstr2b_tax TEXT,
                    amount_at_risk TEXT NOT NULL,
                    itc_at_risk TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    reviewer TEXT,
                    review_note TEXT,
                    adjustment_note TEXT,
                    reviewed_at TEXT,
                    reconciled_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS explanations (
                    invoice_id TEXT PRIMARY KEY,
                    data_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(invoice_id) REFERENCES reconciliation_results(invoice_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    record_hash TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS raw_invoices (
                    invoice_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def clear_all(self) -> None:
        """Reset all tables (used for clean demo reloads and tests)."""
        with self._connect() as conn:
            for tbl in (
                "explanations",
                "reconciliation_results",
                "raw_invoices",
                "gstr2b_records",
                "goods_receipts",
                "purchase_orders",
                "audit_log",
            ):
                conn.execute(f"DELETE FROM {tbl}")

    def append_audit(
        self,
        event_type: str,
        entity_id: str,
        actor: str,
        payload: dict[str, Any],
        conn: Optional[sqlite3.Connection] = None,
    ) -> AuditEvent:
        """Append a hash-chained record to audit_log."""
        timestamp = utc_now_iso()
        payload_json = _canonical_json(payload)

        def _insert(c: sqlite3.Connection) -> AuditEvent:
            row = c.execute("SELECT record_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = row["record_hash"] if row else GENESIS_HASH
            record_hash = _compute_chain_hash(prev_hash, timestamp, event_type, entity_id, actor, payload_json)
            cur = c.execute(
                """
                INSERT INTO audit_log (timestamp, event_type, entity_id, actor, payload_json, prev_hash, record_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (timestamp, event_type, entity_id, actor, payload_json, prev_hash, record_hash),
            )
            return AuditEvent(
                id=int(cur.lastrowid),
                timestamp=timestamp,
                event_type=event_type,
                entity_id=entity_id,
                actor=actor,
                payload_json=payload_json,
                prev_hash=prev_hash,
                record_hash=record_hash,
            )

        if conn is not None:
            return _insert(conn)
        with self._connect() as own_conn:
            return _insert(own_conn)

    def upsert_purchase_orders(self, pos: list[PurchaseOrder]) -> int:
        with self._connect() as conn:
            for po in pos:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO purchase_orders (
                        po_number, vendor_name, vendor_gstin, hsn_code,
                        ordered_qty, unit_price, gst_rate, currency, po_date, description
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        po.po_number,
                        po.vendor_name,
                        po.vendor_gstin.upper(),
                        po.hsn_code,
                        str(po.ordered_qty),
                        str(po.unit_price),
                        str(po.gst_rate),
                        po.currency,
                        po.po_date.isoformat(),
                        po.description,
                    ),
                )
            self.append_audit("INGEST_PO", "BATCH", "system", {"count": len(pos)}, conn=conn)
        return len(pos)

    def upsert_grns(self, grns: list[GoodsReceiptNote]) -> int:
        with self._connect() as conn:
            for g in grns:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO goods_receipts (
                        grn_number, po_number, received_qty, accepted_qty,
                        grn_date, warehouse, remarks
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        g.grn_number,
                        g.po_number,
                        str(g.received_qty),
                        str(g.accepted_qty),
                        g.grn_date.isoformat(),
                        g.warehouse,
                        g.remarks,
                    ),
                )
            self.append_audit("INGEST_GRN", "BATCH", "system", {"count": len(grns)}, conn=conn)
        return len(grns)

    def upsert_gstr2b(self, records: list[GSTR2BRecord], normalize_inv_fn: Any) -> int:
        with self._connect() as conn:
            for r in records:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO gstr2b_records (
                        vendor_gstin, invoice_number_norm, invoice_number, invoice_date,
                        taxable_value, cgst, sgst, igst, filing_period, itc_available
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r.vendor_gstin.upper(),
                        normalize_inv_fn(r.invoice_number),
                        r.invoice_number,
                        r.invoice_date.isoformat(),
                        str(r.taxable_value),
                        str(r.cgst),
                        str(r.sgst),
                        str(r.igst),
                        r.filing_period,
                        1 if r.itc_available else 0,
                    ),
                )
            self.append_audit("INGEST_GSTR2B", "BATCH", "system", {"count": len(records)}, conn=conn)
        return len(records)

    def save_raw_invoice(self, invoice_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO raw_invoices (invoice_id, payload_json) VALUES (?, ?)",
                (invoice_id, _canonical_json(payload)),
            )

    def get_raw_invoice(self, invoice_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM raw_invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
            return json.loads(row["payload_json"]) if row else None

    def save_results(self, results: list[ReconciliationResult], preserve_reviews: bool = True) -> int:
        with self._connect() as conn:
            for r in results:
                existing = None
                if preserve_reviews:
                    existing = conn.execute(
                        "SELECT review_status, reviewer, review_note, adjustment_note, reviewed_at FROM reconciliation_results WHERE invoice_id = ?",
                        (r.invoice_id,),
                    ).fetchone()
                review_status = r.review_status.value
                reviewer, review_note, adjustment_note, reviewed_at = r.reviewer, r.review_note, r.adjustment_note, r.reviewed_at
                if existing and existing["review_status"] not in (
                    ReviewStatus.PENDING_REVIEW.value,
                    ReviewStatus.AUTO_CLEARED.value,
                ):
                    review_status = existing["review_status"]
                    reviewer = existing["reviewer"]
                    review_note = existing["review_note"]
                    adjustment_note = existing["adjustment_note"]
                    reviewed_at = existing["reviewed_at"]

                conn.execute(
                    """
                    INSERT OR REPLACE INTO reconciliation_results (
                        invoice_id, invoice_number, po_number, vendor_name, vendor_gstin, buyer_gstin,
                        invoice_date, fingerprint, match_status, review_status, itc_status,
                        exception_codes_json, discrepancies_json,
                        invoice_taxable, invoice_tax, invoice_total,
                        po_unit_price, inv_unit_price, grn_accepted_qty, inv_billed_qty,
                        gstr2b_taxable, gstr2b_tax, amount_at_risk, itc_at_risk, severity,
                        reviewer, review_note, adjustment_note, reviewed_at, reconciled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r.invoice_id,
                        r.invoice_number,
                        r.po_number,
                        r.vendor_name,
                        r.vendor_gstin,
                        r.buyer_gstin,
                        r.invoice_date,
                        r.fingerprint,
                        r.match_status.value,
                        review_status,
                        r.itc_status.value,
                        json.dumps([c.value for c in r.exception_codes]),
                        json.dumps([d.model_dump(mode="json") for d in r.discrepancies]),
                        str(r.invoice_taxable),
                        str(r.invoice_tax),
                        str(r.invoice_total),
                        str(r.po_unit_price) if r.po_unit_price is not None else None,
                        str(r.inv_unit_price),
                        str(r.grn_accepted_qty) if r.grn_accepted_qty is not None else None,
                        str(r.inv_billed_qty),
                        str(r.gstr2b_taxable) if r.gstr2b_taxable is not None else None,
                        str(r.gstr2b_tax) if r.gstr2b_tax is not None else None,
                        str(r.amount_at_risk),
                        str(r.itc_at_risk),
                        r.severity,
                        reviewer,
                        review_note,
                        adjustment_note,
                        reviewed_at,
                        r.reconciled_at,
                    ),
                )
            matched = sum(1 for r in results if r.match_status == MatchStatus.MATCHED)
            self.append_audit(
                "RECONCILE_BATCH",
                "BATCH",
                "engine",
                {"total": len(results), "matched": matched, "exceptions": len(results) - matched},
                conn=conn,
            )
        return len(results)

    def _row_to_result(self, row: sqlite3.Row) -> ReconciliationResult:
        return ReconciliationResult(
            invoice_id=row["invoice_id"],
            invoice_number=row["invoice_number"],
            po_number=row["po_number"],
            vendor_name=row["vendor_name"],
            vendor_gstin=row["vendor_gstin"],
            buyer_gstin=row["buyer_gstin"],
            invoice_date=row["invoice_date"],
            fingerprint=row["fingerprint"],
            match_status=MatchStatus(row["match_status"]),
            review_status=ReviewStatus(row["review_status"]),
            itc_status=ITCStatus(row["itc_status"]),
            exception_codes=[ExceptionCode(c) for c in json.loads(row["exception_codes_json"])],
            discrepancies=[DiscrepancyDetail(**d) for d in json.loads(row["discrepancies_json"])],
            invoice_taxable=to_money(row["invoice_taxable"]),
            invoice_tax=to_money(row["invoice_tax"]),
            invoice_total=to_money(row["invoice_total"]),
            po_unit_price=to_money(row["po_unit_price"]) if row["po_unit_price"] is not None else None,
            inv_unit_price=to_money(row["inv_unit_price"]),
            grn_accepted_qty=to_qty(row["grn_accepted_qty"]) if row["grn_accepted_qty"] is not None else None,
            inv_billed_qty=to_qty(row["inv_billed_qty"]),
            gstr2b_taxable=to_money(row["gstr2b_taxable"]) if row["gstr2b_taxable"] is not None else None,
            gstr2b_tax=to_money(row["gstr2b_tax"]) if row["gstr2b_tax"] is not None else None,
            amount_at_risk=to_money(row["amount_at_risk"]),
            itc_at_risk=to_money(row["itc_at_risk"]),
            severity=row["severity"],
            reviewer=row["reviewer"],
            review_note=row["review_note"],
            adjustment_note=row["adjustment_note"],
            reviewed_at=row["reviewed_at"],
            reconciled_at=row["reconciled_at"],
        )

    def list_results(
        self,
        match_status: Optional[str] = None,
        exception_code: Optional[str] = None,
        review_status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> list[ReconciliationResult]:
        query = "SELECT * FROM reconciliation_results WHERE 1=1"
        params: list[Any] = []
        if match_status:
            query += " AND match_status = ?"
            params.append(match_status)
        if review_status:
            query += " AND review_status = ?"
            params.append(review_status)
        query += " ORDER BY invoice_id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        results = [self._row_to_result(row) for row in rows]
        if exception_code:
            results = [r for r in results if any(c.value == exception_code for c in r.exception_codes)]
        if search:
            q = search.strip().lower()
            results = [
                r
                for r in results
                if q in r.invoice_id.lower()
                or q in r.invoice_number.lower()
                or q in r.vendor_name.lower()
                or q in r.vendor_gstin.lower()
                or (r.po_number and q in r.po_number.lower())
            ]
        return results

    def get_result(self, invoice_id: str) -> Optional[ReconciliationResult]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reconciliation_results WHERE invoice_id = ?", (invoice_id,)
            ).fetchone()
            return self._row_to_result(row) if row else None

    def apply_review_decision(
        self,
        invoice_id: str,
        target_status: ReviewStatus,
        reviewer: str,
        reason: str,
        adjustment_note: Optional[str] = None,
    ) -> ReconciliationResult:
        """Enforce strict maker-checker transition and record immutable audit log entry."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reconciliation_results WHERE invoice_id = ?", (invoice_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Invoice '{invoice_id}' not found")
            current_status = ReviewStatus(row["review_status"])
            allowed = ALLOWED_TRANSITIONS[current_status]
            if target_status not in allowed:
                raise ValueError(
                    f"Invalid transition from {current_status.value} to {target_status.value}"
                )
            reviewed_at = utc_now_iso()
            conn.execute(
                """
                UPDATE reconciliation_results
                SET review_status = ?, reviewer = ?, review_note = ?, adjustment_note = ?, reviewed_at = ?
                WHERE invoice_id = ?
                """,
                (target_status.value, reviewer, reason, adjustment_note, reviewed_at, invoice_id),
            )
            self.append_audit(
                "MAKER_CHECKER_DECISION",
                invoice_id,
                reviewer,
                {
                    "from": current_status.value,
                    "to": target_status.value,
                    "reason": reason,
                    "adjustment_note": adjustment_note or "",
                },
                conn=conn,
            )
            updated = conn.execute(
                "SELECT * FROM reconciliation_results WHERE invoice_id = ?", (invoice_id,)
            ).fetchone()
            return self._row_to_result(updated)

    def save_explanation(self, explanation: ExceptionExplanation) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO explanations (invoice_id, data_json, updated_at) VALUES (?, ?, ?)",
                (explanation.invoice_id, explanation.model_dump_json(), explanation.generated_at),
            )
            self.append_audit(
                "AI_EXPLANATION_GENERATED",
                explanation.invoice_id,
                f"harness:{explanation.provider}",
                {
                    "fallback_used": explanation.fallback_used,
                    "ledger_mutation_allowed": explanation.ledger_mutation_allowed,
                    "security_warnings_count": len(explanation.security_warnings),
                },
                conn=conn,
            )

    def get_explanation(self, invoice_id: str) -> Optional[ExceptionExplanation]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT data_json FROM explanations WHERE invoice_id = ?", (invoice_id,)
            ).fetchone()
            return ExceptionExplanation.model_validate_json(row["data_json"]) if row else None

    def list_audit_events(self, limit: int = 250) -> list[AuditEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 1000),)
            ).fetchall()
            return [AuditEvent(**dict(r)) for r in rows]

    def verify_audit_chain(self) -> dict[str, Any]:
        """Recompute SHA-256 hash chain over every audit_log row to detect tampering."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id ASC").fetchall()
        expected_prev = GENESIS_HASH
        for idx, row in enumerate(rows, start=1):
            if row["prev_hash"] != expected_prev:
                return {
                    "valid": False,
                    "checked_events": idx,
                    "broken_at_id": int(row["id"]),
                    "reason": "prev_hash linkage mismatch",
                }
            recomputed = _compute_chain_hash(
                row["prev_hash"],
                row["timestamp"],
                row["event_type"],
                row["entity_id"],
                row["actor"],
                row["payload_json"],
            )
            if row["record_hash"] != recomputed:
                return {
                    "valid": False,
                    "checked_events": idx,
                    "broken_at_id": int(row["id"]),
                    "reason": "record_hash content tamper detected",
                }
            expected_prev = row["record_hash"]
        return {
            "valid": True,
            "checked_events": len(rows),
            "broken_at_id": None,
            "head_hash": expected_prev if rows else GENESIS_HASH,
        }

    def compute_portfolio_summary(self) -> dict[str, Any]:
        """Aggregate exact Decimal KPIs across all reconciled invoices."""
        results = self.list_results()
        total_value = Decimal("0.00")
        total_tax = Decimal("0.00")
        amount_at_risk = Decimal("0.00")
        itc_at_risk = Decimal("0.00")
        matched_count = 0
        exception_count = 0
        by_code: dict[str, int] = {}
        by_review: dict[str, int] = {}
        by_itc: dict[str, int] = {}
        by_vendor: dict[str, dict[str, Any]] = {}

        for r in results:
            total_value += r.invoice_total
            total_tax += r.invoice_tax
            amount_at_risk += r.amount_at_risk
            itc_at_risk += r.itc_at_risk
            by_review[r.review_status.value] = by_review.get(r.review_status.value, 0) + 1
            by_itc[r.itc_status.value] = by_itc.get(r.itc_status.value, 0) + 1
            if r.match_status == MatchStatus.MATCHED:
                matched_count += 1
            else:
                exception_count += 1
            for code in r.exception_codes:
                by_code[code.value] = by_code.get(code.value, 0) + 1

            v = by_vendor.setdefault(
                r.vendor_gstin,
                {
                    "vendor_name": r.vendor_name,
                    "vendor_gstin": r.vendor_gstin,
                    "invoices": 0,
                    "exceptions": 0,
                    "total_value": Decimal("0.00"),
                    "amount_at_risk": Decimal("0.00"),
                    "itc_at_risk": Decimal("0.00"),
                },
            )
            v["invoices"] += 1
            if r.match_status == MatchStatus.EXCEPTION:
                v["exceptions"] += 1
            v["total_value"] += r.invoice_total
            v["amount_at_risk"] += r.amount_at_risk
            v["itc_at_risk"] += r.itc_at_risk

        vendor_rows = sorted(
            by_vendor.values(),
            key=lambda x: (x["amount_at_risk"], x["exceptions"]),
            reverse=True,
        )
        for v in vendor_rows:
            v["total_value"] = str(v["total_value"].quantize(Decimal("0.01")))
            v["amount_at_risk"] = str(v["amount_at_risk"].quantize(Decimal("0.01")))
            v["itc_at_risk"] = str(v["itc_at_risk"].quantize(Decimal("0.01")))

        total = len(results)
        return {
            "total_invoices": total,
            "matched_count": matched_count,
            "exception_count": exception_count,
            "auto_match_rate_pct": str(
                ((Decimal(matched_count) / Decimal(total)) * Decimal("100")).quantize(Decimal("0.01"))
            )
            if total
            else "0.00",
            "total_invoice_value": str(total_value.quantize(Decimal("0.01"))),
            "total_gst_tax": str(total_tax.quantize(Decimal("0.01"))),
            "amount_at_risk": str(amount_at_risk.quantize(Decimal("0.01"))),
            "itc_at_risk": str(itc_at_risk.quantize(Decimal("0.01"))),
            "by_exception_code": dict(sorted(by_code.items(), key=lambda kv: -kv[1])),
            "by_review_status": by_review,
            "by_itc_status": by_itc,
            "top_vendors": vendor_rows[:10],
        }
