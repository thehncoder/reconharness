"""FastAPI gateway serving ReconHarness REST API and strict-CSP static console."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from reconharness.cli import load_demo_into_db
from reconharness.database import ReconDatabase
from reconharness.exporter import build_webhook_payloads, export_excel_pack
from reconharness.gst import normalize_invoice_number
from reconharness.harness import generate_explanation
from reconharness.models import (
    GSTR2BRecord,
    GoodsReceiptNote,
    PurchaseOrder,
    ReconciliationConfig,
    ReviewDecisionRequest,
    VendorInvoice,
)
from reconharness.reconciler import ReconciliationEngine

STATIC_DIR = Path(__file__).parent / "static"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


class BatchReconcileRequest(BaseModel):
    buyer_gstin: str = Field(default="27AABCR4821F1Z5", min_length=15, max_length=20)
    purchase_orders: list[PurchaseOrder] = Field(default_factory=list, max_length=2000)
    grns: list[GoodsReceiptNote] = Field(default_factory=list, max_length=5000)
    invoices: list[VendorInvoice] = Field(min_length=1, max_length=2000)
    gstr2b_records: list[GSTR2BRecord] = Field(default_factory=list, max_length=5000)


def _get_db() -> ReconDatabase:
    db_path = os.getenv("RECON_DB_PATH", "data/reconharness.db")
    return ReconDatabase(db_path)


def _validate_invoice_id(invoice_id: str) -> str:
    if not SAFE_ID_RE.match(invoice_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid invoice_id format.")
    return invoice_id


def create_app() -> FastAPI:
    app = FastAPI(
        title="ReconHarness",
        description="Deterministic 3-Way AP & GST Invoice Reconciliation Engine with Bounded AI Exception Harness",
        version="0.1.0",
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        # Allow Swagger docs assets only on /docs and /redoc; strict self-only CSP everywhere else
        if request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
            return response
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
        )
        return response

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def serve_ui() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        db = _get_db()
        chain = db.verify_audit_chain()
        return {
            "status": "ok",
            "service": "reconharness",
            "audit_chain_valid": chain["valid"],
            "llm_configured": bool(
                os.getenv("RECON_LLM_BASE_URL", "").strip() and os.getenv("RECON_LLM_API_KEY", "").strip()
            ),
        }

    @app.post("/api/demo/load")
    def api_load_demo() -> dict[str, Any]:
        db = _get_db()
        sample_dir = Path("sample_data")
        return load_demo_into_db(db, sample_dir=sample_dir if sample_dir.exists() else None)

    @app.post("/api/reconcile/batch")
    def api_reconcile_batch(payload: BatchReconcileRequest) -> dict[str, Any]:
        db = _get_db()
        db.upsert_purchase_orders(payload.purchase_orders)
        db.upsert_grns(payload.grns)
        db.upsert_gstr2b(payload.gstr2b_records, normalize_invoice_number)
        for inv in payload.invoices:
            db.save_raw_invoice(inv.invoice_id, inv.model_dump(mode="json"))

        engine = ReconciliationEngine(ReconciliationConfig(buyer_gstin=payload.buyer_gstin))
        results = engine.reconcile_batch(
            payload.invoices, payload.purchase_orders, payload.grns, payload.gstr2b_records
        )
        db.save_results(results, preserve_reviews=True)
        return {
            "processed": len(results),
            "summary": db.compute_portfolio_summary(),
            "results": [r.model_dump(mode="json") for r in results],
        }

    @app.get("/api/summary")
    def api_summary() -> dict[str, Any]:
        db = _get_db()
        summary = db.compute_portfolio_summary()
        summary["audit_chain"] = db.verify_audit_chain()
        return summary

    @app.get("/api/results")
    def api_list_results(
        match_status: Optional[str] = Query(default=None),
        exception_code: Optional[str] = Query(default=None),
        review_status: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=100),
    ) -> list[dict[str, Any]]:
        db = _get_db()
        rows = db.list_results(
            match_status=match_status or None,
            exception_code=exception_code or None,
            review_status=review_status or None,
            search=search or None,
        )
        return [r.model_dump(mode="json") for r in rows]

    @app.get("/api/results/{invoice_id}")
    def api_get_result(invoice_id: str) -> dict[str, Any]:
        _validate_invoice_id(invoice_id)
        db = _get_db()
        result = db.get_result(invoice_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found.")
        raw = db.get_raw_invoice(invoice_id)
        explanation = db.get_explanation(invoice_id)
        return {
            "result": result.model_dump(mode="json"),
            "raw_invoice": raw,
            "explanation": explanation.model_dump(mode="json") if explanation else None,
        }

    @app.post("/api/results/{invoice_id}/explain")
    def api_explain(invoice_id: str) -> dict[str, Any]:
        _validate_invoice_id(invoice_id)
        db = _get_db()
        result = db.get_result(invoice_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found.")
        raw = db.get_raw_invoice(invoice_id) or {}
        explanation = generate_explanation(result, untrusted_description=str(raw.get("description", "")))
        db.save_explanation(explanation)
        return explanation.model_dump(mode="json")

    @app.post("/api/results/{invoice_id}/decision")
    def api_review_decision(invoice_id: str, decision: ReviewDecisionRequest) -> dict[str, Any]:
        _validate_invoice_id(invoice_id)
        db = _get_db()
        try:
            updated = db.apply_review_decision(
                invoice_id=invoice_id,
                target_status=decision.action,
                reviewer=decision.reviewer,
                reason=decision.reason,
                adjustment_note=decision.adjustment_note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return updated.model_dump(mode="json")

    @app.get("/api/audit")
    def api_audit(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        db = _get_db()
        return {
            "verification": db.verify_audit_chain(),
            "events": [e.model_dump(mode="json") for e in db.list_audit_events(limit=limit)],
        }

    @app.get("/api/audit/verify")
    def api_audit_verify() -> dict[str, Any]:
        return _get_db().verify_audit_chain()

    @app.get("/api/export/webhooks")
    def api_export_webhooks() -> JSONResponse:
        return JSONResponse(content=build_webhook_payloads(_get_db()))

    @app.get("/api/export/excel")
    def api_export_excel() -> FileResponse:
        db = _get_db()
        fd, tmp_name = tempfile.mkstemp(prefix="reconharness_", suffix=".xlsx")
        os.close(fd)
        export_excel_pack(db, tmp_name)
        return FileResponse(
            path=tmp_name,
            filename="reconharness_reconciliation_pack.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            background=BackgroundTask(lambda p: os.path.exists(p) and os.unlink(p), tmp_name),
        )

    return app


app = create_app()
