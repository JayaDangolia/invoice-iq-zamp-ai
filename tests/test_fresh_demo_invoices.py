import shutil
import pytest
from pathlib import Path
import config.settings
from core.workflow import WorkflowOrchestrator
from database.repository import InvoiceRepository

DEMO_DIR = config.settings.DATA_DIR / "demo_invoices"


def _make_cloned_orchestrator(tmp_path: Path):
    src_db = config.settings.BASE_DIR / "invoiceiq.db"
    dst_db = tmp_path / "demo_clone.db"
    shutil.copy2(src_db, dst_db)
    old_db_path = config.settings.DB_PATH
    config.settings.DB_PATH = dst_db
    return WorkflowOrchestrator(repository=InvoiceRepository()), old_db_path


def test_five_fresh_demo_invoices_pipeline(tmp_path: Path):
    orch, old_db_path = _make_cloned_orchestrator(tmp_path)
    try:
        # 5. Financial Tolerance Violation tested first against full PO-2024-005 (₹62,000 -> ₹74,400 = +20%)
        p5 = (DEMO_DIR / "demo_05_bharat_tolerance_violation.pdf").read_bytes()
        r5 = orch.execute_workflow(p5, "demo_05_bharat_tolerance_violation.pdf")
        assert r5["decision"] == "PENDING REVIEW"
        assert r5["reason_code"] == "FINANCIAL_VARIANCE_EXCEEDS_TOLERANCE"
        assert r5["invoice_number"] == "INV-DEMO-2026-105"
        assert r5["po_number"] == "PO-2024-005"
        assert r5["invoice_total"] == 74400.0
        assert len(r5["extracted_data"]["line_items"]) == 1

        # 1. Happy Path (Exact valid PO match: PO-2024-004 ₹45,000)
        p1 = (DEMO_DIR / "demo_01_techcorp_happy_path.pdf").read_bytes()
        r1 = orch.execute_workflow(p1, "demo_01_techcorp_happy_path.pdf")
        assert r1["decision"] == "APPROVED"
        assert r1["reason_code"] == "VALIDATION_PASSED_CLEAN"
        assert r1["vendor_id"] == "VEND-001"
        assert r1["po_number"] == "PO-2024-004"
        assert r1["invoice_number"] == "INV-DEMO-2026-101"
        assert r1["invoice_total"] == 45000.0
        assert len(r1["extracted_data"]["line_items"]) == 1

        # 2. Split PO Billing (50% milestone ₹31,000 of ₹62,000 PO-2024-005)
        p2 = (DEMO_DIR / "demo_02_bharat_split_po_milestone.pdf").read_bytes()
        r2 = orch.execute_workflow(p2, "demo_02_bharat_split_po_milestone.pdf")
        assert r2["decision"] == "APPROVED"
        assert r2["reason_code"] == "VALIDATION_PASSED_CLEAN"
        assert r2["vendor_id"] == "VEND-005"
        assert r2["po_number"] == "PO-2024-005"
        assert r2["invoice_number"] == "INV-DEMO-2026-102"
        assert r2["invoice_total"] == 31000.0
        assert r2["po_result"]["is_partial_invoice"] is True
        assert float(r2["reconciliation_result"]["remaining_balance_after"]) == 31000.0
        assert len(r2["extracted_data"]["line_items"]) == 1

        # 3. Missing PO with multiple candidate POs (VEND-001)
        p3 = (DEMO_DIR / "demo_03_techcorp_missing_po_multi.pdf").read_bytes()
        r3 = orch.execute_workflow(p3, "demo_03_techcorp_missing_po_multi.pdf")
        assert r3["decision"] == "PENDING REVIEW"
        assert r3["reason_code"] == "PO_AMBIGUOUS_OR_MISSING"
        assert r3["extracted_data"]["po_number"] is None
        assert r3["po_result"]["match_type"] == "AMBIGUOUS"
        assert r3["po_result"]["candidate_po_count"] >= 2
        assert r3["invoice_total"] == 45000.0
        assert len(r3["extracted_data"]["line_items"]) == 1

        # 4. Image-Based Scanned Invoice (GreenLogistics degraded scan)
        p4 = (DEMO_DIR / "demo_04_greenlogistics_scanned.pdf").read_bytes()
        r4 = orch.execute_workflow(p4, "demo_04_greenlogistics_scanned.pdf")
        assert r4["decision"] == "PENDING REVIEW"
        assert r4["reason_code"] == "OCR_LOW_CONFIDENCE"
        assert r4["extracted_data"]["ocr_applied"] is True
        assert r4["vendor_id"] == "VEND-003"
        assert r4["invoice_total"] == 84000.0
    finally:
        config.settings.DB_PATH = old_db_path
