"""ReconHarness CLI: demo, generate-data, evaluate, export, verify-audit, serve."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from reconharness.data_gen import generate_benchmark_dataset, write_sample_data_files
from reconharness.database import ReconDatabase
from reconharness.exporter import export_excel_pack, export_webhooks_json
from reconharness.gst import normalize_invoice_number
from reconharness.models import (
    GSTR2BRecord,
    GoodsReceiptNote,
    PurchaseOrder,
    ReconciliationConfig,
    VendorInvoice,
)
from reconharness.reconciler import ReconciliationEngine


def _evaluate_against_ground_truth(results: list, ground_truth: dict[str, list[str]]) -> dict:
    exact_matches = 0
    tp_total = fp_total = fn_total = 0
    per_code: dict[str, dict[str, int]] = {}

    for r in results:
        pred = set(c.value for c in r.exception_codes)
        truth = set(ground_truth.get(r.invoice_id, []))
        if pred == truth:
            exact_matches += 1
        for code in pred | truth:
            bucket = per_code.setdefault(code, {"tp": 0, "fp": 0, "fn": 0})
            if code in pred and code in truth:
                bucket["tp"] += 1
                tp_total += 1
            elif code in pred and code not in truth:
                bucket["fp"] += 1
                fp_total += 1
            elif code not in pred and code in truth:
                bucket["fn"] += 1
                fn_total += 1

    precision = tp_total / (tp_total + fp_total) if (tp_total + fp_total) else 1.0
    recall = tp_total / (tp_total + fn_total) if (tp_total + fn_total) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "total_invoices": len(results),
        "exact_match_count": exact_matches,
        "exact_match_rate_pct": round(exact_matches / len(results) * 100, 2) if results else 0.0,
        "micro_precision": round(precision, 4),
        "micro_recall": round(recall, 4),
        "micro_f1": round(f1, 4),
        "false_positives": fp_total,
        "false_negatives": fn_total,
        "per_code": dict(sorted(per_code.items())),
    }


def load_demo_into_db(db: ReconDatabase, sample_dir: Path | None = None) -> dict:
    if sample_dir and (sample_dir / "invoices.json").exists():
        pos = [PurchaseOrder(**x) for x in json.loads((sample_dir / "purchase_orders.json").read_text(encoding="utf-8"))]
        grns = [GoodsReceiptNote(**x) for x in json.loads((sample_dir / "grns.json").read_text(encoding="utf-8"))]
        invs = [VendorInvoice(**x) for x in json.loads((sample_dir / "invoices.json").read_text(encoding="utf-8"))]
        g2b = [GSTR2BRecord(**x) for x in json.loads((sample_dir / "gstr2b.json").read_text(encoding="utf-8"))]
        gt = json.loads((sample_dir / "ground_truth.json").read_text(encoding="utf-8"))
        buyer_gstin = invs[0].buyer_gstin if invs else "27AABCR4821F1Z5"
    else:
        data = generate_benchmark_dataset()
        pos = data["purchase_orders"]
        grns = data["grns"]
        invs = data["invoices"]
        g2b = data["gstr2b_records"]
        gt = data["ground_truth"]
        buyer_gstin = data["buyer_gstin"]

    db.clear_all()
    db.upsert_purchase_orders(pos)
    db.upsert_grns(grns)
    db.upsert_gstr2b(g2b, normalize_invoice_number)
    for inv in invs:
        db.save_raw_invoice(inv.invoice_id, inv.model_dump(mode="json"))

    engine = ReconciliationEngine(ReconciliationConfig(buyer_gstin=buyer_gstin))
    results = engine.reconcile_batch(invs, pos, grns, g2b)
    db.save_results(results, preserve_reviews=False)
    eval_metrics = _evaluate_against_ground_truth(results, gt)
    return {"summary": db.compute_portfolio_summary(), "evaluation": eval_metrics}


def cmd_generate_data(args: argparse.Namespace) -> None:
    out = write_sample_data_files(args.out_dir, seed=args.seed)
    print(f"[+] Wrote reproducible benchmark ERP dataset to: {out}")


def cmd_demo(args: argparse.Namespace) -> None:
    sample_dir = Path(args.sample_dir)
    if not (sample_dir / "invoices.json").exists():
        write_sample_data_files(sample_dir)
    db = ReconDatabase(args.db)
    report = load_demo_into_db(db, sample_dir=sample_dir)
    excel_path = export_excel_pack(db, Path(args.export_dir) / "reconharness_reconciliation_pack.xlsx")
    webhook_path = export_webhooks_json(db, Path(args.export_dir) / "escalation_webhooks.json")
    print("=== ReconHarness Demo Summary ===")
    print(json.dumps(report["summary"], indent=2))
    print("\n=== Benchmark Evaluation vs Ground Truth ===")
    print(json.dumps(report["evaluation"], indent=2))
    print(f"\n[+] Excel Pack: {excel_path}")
    print(f"[+] Webhook Escalations: {webhook_path}")
    print(f"[+] Audit Chain Check: {json.dumps(db.verify_audit_chain())}")


def cmd_evaluate(args: argparse.Namespace) -> None:
    sample_dir = Path(args.sample_dir)
    if not (sample_dir / "invoices.json").exists():
        write_sample_data_files(sample_dir)
    db = ReconDatabase(":memory:")
    report = load_demo_into_db(db, sample_dir=sample_dir)
    print(json.dumps(report["evaluation"], indent=2))


def cmd_export(args: argparse.Namespace) -> None:
    db = ReconDatabase(args.db)
    excel_path = export_excel_pack(db, Path(args.export_dir) / "reconharness_reconciliation_pack.xlsx")
    webhook_path = export_webhooks_json(db, Path(args.export_dir) / "escalation_webhooks.json")
    print(f"[+] Excel Pack: {excel_path}")
    print(f"[+] Webhook Escalations: {webhook_path}")


def cmd_verify_audit(args: argparse.Namespace) -> None:
    db = ReconDatabase(args.db)
    result = db.verify_audit_chain()
    print(json.dumps(result, indent=2))
    if not result["valid"]:
        raise SystemExit(1)


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    os.environ["RECON_DB_PATH"] = args.db
    uvicorn.run("reconharness.api:app", host=args.host, port=args.port, reload=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="ReconHarness — 3-Way AP & GST Reconciliation Engine")
    parser.add_argument("--db", default=os.getenv("RECON_DB_PATH", "data/reconharness.db"))
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate-data", help="Generate reproducible dirty AP/GSTR-2B benchmark files")
    p_gen.add_argument("--out-dir", default="sample_data")
    p_gen.add_argument("--seed", type=int, default=2026)
    p_gen.set_defaults(func=cmd_generate_data)

    p_demo = sub.add_parser("demo", help="Load benchmark dataset, reconcile, evaluate, and export packs")
    p_demo.add_argument("--sample-dir", default="sample_data")
    p_demo.add_argument("--export-dir", default="exports")
    p_demo.set_defaults(func=cmd_demo)

    p_eval = sub.add_parser("evaluate", help="Run reconciliation against ground_truth.json")
    p_eval.add_argument("--sample-dir", default="sample_data")
    p_eval.set_defaults(func=cmd_evaluate)

    p_exp = sub.add_parser("export", help="Export Excel pack and webhook escalation JSON")
    p_exp.add_argument("--export-dir", default="exports")
    p_exp.set_defaults(func=cmd_export)

    p_ver = sub.add_parser("verify-audit", help="Verify SHA-256 hash chain integrity of audit log")
    p_ver.set_defaults(func=cmd_verify_audit)

    p_srv = sub.add_parser("serve", help="Start FastAPI server and interactive web console")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8080)
    p_srv.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
