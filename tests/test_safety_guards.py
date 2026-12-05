from decimal import Decimal
from core.models import (
    DecisionOutcome,
    DuplicateDetectionResult,
    ExtractedInvoiceData,
    POMatchingResult,
    ReconciliationResult,
    VendorValidationResult,
)
from core.workflow import WorkflowOrchestrator
from database.db import init_db
from services.decision_engine import DecisionEngine
from services.extraction_service import ExtractionService
from services.reconciliation_service import ReconciliationService


def test_missing_amount_never_passes_tolerance():
    recon = ReconciliationService()
    extracted = ExtractedInvoiceData(
        vendor_name="TechCorp Solutions Private Limited",
        invoice_number="INV-MISSING-AMT",
        invoice_date="2024-10-02",
        invoice_total=None,
    )
    po_match = POMatchingResult(
        is_matched=True,
        po_number="PO-2024-001",
        po_total=Decimal("125000.00"),
        dynamic_remaining_balance=Decimal("125000.00"),
        po_status="OPEN",
    )
    res = recon.reconcile(extracted, po_match)
    assert res.within_tolerance is False
    assert res.is_arithmetic_consistent is False
    assert "missing" in res.notes.lower()


def test_zero_invoice_amount_not_auto_approved():
    engine = DecisionEngine()
    extracted = ExtractedInvoiceData(
        vendor_name="TechCorp Solutions Private Limited",
        invoice_number="INV-ZERO-01",
        invoice_date="2024-10-02",
        invoice_total=Decimal("0.00"),
    )
    vendor = VendorValidationResult(
        is_verified=True, vendor_id="VEND-001", legal_name="TechCorp", status="ACTIVE", is_approved=True
    )
    dup = DuplicateDetectionResult(is_duplicate=False)
    po = POMatchingResult(is_matched=True, po_number="PO-2024-001", po_total=Decimal("125000.00"), po_status="OPEN")
    recon = ReconciliationResult(invoice_total=Decimal("0.00"), po_applicable_amount=Decimal("125000.00"), within_tolerance=False)

    res = engine.evaluate(extracted, vendor, dup, po, recon)
    assert res.decision == DecisionOutcome.PENDING_REVIEW
    assert res.reason_code == "INVALID_INVOICE_AMOUNT"


def test_unreliable_llm_output_blocked_from_auto_approval():
    extractor = ExtractionService()
    parsed = extractor._parse_json_to_extracted_data(
        data={
            "vendor_name": "TechCorp Solutions Private Limited",
            "invoice_number": "INV-LLM-999",
            "invoice_date": "2024-10-02",
            "po_number": "PO-2024-001",
            "invoice_total": 99999.00,
        },
        mode="gemini_llm",
        is_ocr=False,
        raw_text="TechCorp Solutions\nInvoice No: INV-LLM-999\nTotal Amount: INR 125000.00",
    )
    assert parsed.extraction_evidence.get("low_reliability") is True

    engine = DecisionEngine()
    vendor = VendorValidationResult(
        is_verified=True, vendor_id="VEND-001", legal_name="TechCorp", status="ACTIVE", is_approved=True
    )
    dup = DuplicateDetectionResult(is_duplicate=False)
    po = POMatchingResult(is_matched=True, po_number="PO-2024-001", po_total=Decimal("125000.00"), po_status="OPEN")
    recon = ReconciliationResult(invoice_total=Decimal("99999.00"), po_applicable_amount=Decimal("125000.00"), within_tolerance=True)
    res = engine.evaluate(parsed, vendor, dup, po, recon)
    assert res.decision == DecisionOutcome.PENDING_REVIEW
    assert res.reason_code == "UNRELIABLE_AI_EXTRACTION"


def test_gemini_failure_falls_back_to_deterministic(monkeypatch):
    extractor = ExtractionService()
    extractor.gemini_key = "fake-key"
    extractor.preferred_provider = "gemini"

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated Gemini outage")

    monkeypatch.setattr(extractor, "_extract_with_gemini", _boom)
    res = extractor.extract(
        "TAX INVOICE\nTechCorp Solutions Private Limited\nInvoice No: INV-FB-1\nDate: 2024-10-02\nTotal Amount: INR 50000.00"
    )
    assert res.extraction_mode == "deterministic"
    assert res.invoice_total == Decimal("50000.00")
    assert "llm_fallback_reason" in res.extraction_evidence


def test_invalid_pdf_handled_gracefully():
    init_db()
    orch = WorkflowOrchestrator()
    run = orch.execute_workflow(b"NOT A VALID PDF FILE", "corrupt_invoice.pdf")
    assert run["status"] == "COMPLETED"
    assert run["decision"] == "PENDING REVIEW"
    assert run["reason_code"] == "INVALID_PDF_DOCUMENT"
    assert run["invoice_total"] is None
