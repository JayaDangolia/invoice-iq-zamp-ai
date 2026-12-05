"""Generate 5 fresh, interview-ready demo invoice PDFs directly from live database PO balances."""

from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional
import io
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd
import pymupdf
from PIL import Image, ImageEnhance, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from config.settings import DATA_DIR, PO_LINE_ITEMS_CSV, PURCHASE_ORDERS_CSV, VENDORS_CSV
from database.repository import InvoiceRepository

DEMO_INVOICES_DIR = DATA_DIR / "demo_invoices"


def _build_pdf(
    output_path: Path,
    vendor_name: str,
    vendor_tax_id: str,
    vendor_address: str,
    invoice_number: str,
    invoice_date: str,
    po_label: str,
    po_value: str,
    items: List[Dict],
    subtotal: float,
    tax: float,
    total: float,
    total_label: str = "TOTAL DUE (INR):",
    is_scanned: bool = False,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40,
    )
    styles = getSampleStyleSheet()
    elements = []

    title_style = ParagraphStyle(
        "DemoTitle", parent=styles["Heading1"], fontSize=20, textColor=colors.HexColor("#1E293B"), spaceAfter=4
    )
    vendor_style = ParagraphStyle(
        "DemoVendor", parent=styles["Normal"], fontSize=11, fontName="Helvetica-Bold", textColor=colors.HexColor("#0F172A"), leading=15
    )
    meta_style = ParagraphStyle(
        "DemoMeta", parent=styles["Normal"], fontSize=9.5, textColor=colors.HexColor("#334155"), leading=13
    )

    elements.append(Paragraph("TAX INVOICE", title_style))
    elements.append(Spacer(1, 6))
    elements.append(Paragraph(vendor_name, vendor_style))
    elements.append(Paragraph(f"Tax ID / GSTIN: {vendor_tax_id}", meta_style))
    elements.append(Paragraph(vendor_address, meta_style))
    elements.append(Spacer(1, 16))

    meta_table = Table(
        [
            ["BILLED TO:", "INVOICE METADATA:"],
            ["Acme Global Enterprises India Pvt Ltd", f"Invoice No: {invoice_number}"],
            ["Tower 4, Cyber City, Gurugram - 122002", f"Invoice Date: {invoice_date}"],
            ["GSTIN: 07AABCA9999Z1Z8", f"{po_label}: {po_value}"],
            ["", "Currency: INR"],
        ],
        colWidths=[270, 240],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1E293B")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(meta_table)
    elements.append(Spacer(1, 18))

    item_rows = [["Item Description", "Qty", "Unit Price (INR)", "Line Total (INR)"]]
    for it in items:
        item_rows.append(
            [
                it["desc"],
                str(it["qty"]),
                f"{it['price']:,.2f}",
                f"{it['total']:,.2f}",
            ]
        )

    item_table = Table(item_rows, colWidths=[250, 50, 105, 105])
    item_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(item_table)
    elements.append(Spacer(1, 16))

    totals_table = Table(
        [
            ["Subtotal:", f"INR {subtotal:,.2f}"],
            ["Total Tax (GST):", f"INR {tax:,.2f}"],
            [total_label, f"INR {total:,.2f}"],
        ],
        colWidths=[380, 130],
    )
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#0F172A")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(totals_table)
    elements.append(Spacer(1, 20))
    elements.append(
        Paragraph(
            "<b>Payment Terms:</b> Net 30 Days. Remit via NEFT/RTGS. Automated verification enabled.",
            meta_style,
        )
    )
    doc.build(elements)

    if is_scanned:
        pdf_doc = pymupdf.open(str(output_path))
        pix = pdf_doc[0].get_pixmap(dpi=160)
        img_bytes_png = pix.tobytes("png")
        pdf_doc.close()

        img = Image.open(io.BytesIO(img_bytes_png)).convert("L")
        img = img.filter(ImageFilter.GaussianBlur(radius=0.55))
        img = ImageEnhance.Contrast(img).enhance(1.6)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=55)

        scanned = pymupdf.open()
        rect = pymupdf.Rect(0, 0, pix.width * 72 / 160, pix.height * 72 / 160)
        page = scanned.new_page(width=rect.width, height=rect.height)
        page.insert_image(rect, stream=buf.getvalue())
        scanned.save(str(output_path))
        scanned.close()

    return output_path


def generate_fresh_demo_invoices() -> List[Dict]:
    """Read live registered vendors, POs, and remaining balances to generate 5 fresh demo PDFs."""
    repo = InvoiceRepository()
    vendors_df = pd.read_csv(VENDORS_CSV)
    pos_df = pd.read_csv(PURCHASE_ORDERS_CSV)
    lines_df = pd.read_csv(PO_LINE_ITEMS_CSV)

    vendors_map = {r["vendor_id"]: dict(r) for _, r in vendors_df.iterrows()}
    open_pos_live = []
    for _, r in pos_df.iterrows():
        po_num = str(r["po_number"])
        po_tot = Decimal(str(r["po_total"]))
        status = str(r["po_status"]).upper()
        bal = repo.get_po_balance_summary(po_num, po_tot)
        rem = bal["remaining_balance"] if status == "OPEN" else Decimal("0.00")
        open_pos_live.append(
            {
                "po_number": po_num,
                "vendor_id": str(r["vendor_id"]),
                "po_total": po_tot,
                "remaining_balance": rem,
                "po_status": status,
                "lines": [dict(lr) for _, lr in lines_df[lines_df["po_number"] == po_num].iterrows()],
            }
        )

    # Pick open POs with real live remaining balance from DB
    po_004 = next(p for p in open_pos_live if p["po_number"] == "PO-2024-004")  # VEND-001, ₹45,000 rem
    po_005 = next(p for p in open_pos_live if p["po_number"] == "PO-2024-005")  # VEND-005, ₹62,000 rem
    po_003 = next(p for p in open_pos_live if p["po_number"] == "PO-2024-003")  # VEND-003 GreenLogistics

    v1 = vendors_map["VEND-001"]
    v3 = vendors_map["VEND-003"]
    v5 = vendors_map["VEND-005"]

    generated = []

    # 1. Happy Path (Exact valid PO match: PO-2024-004 remaining ₹45,000)
    p1_amt = float(po_004["remaining_balance"])
    p1_path = _build_pdf(
        DEMO_INVOICES_DIR / "demo_01_techcorp_happy_path.pdf",
        vendor_name=v1["legal_name"],
        vendor_tax_id=v1["tax_id"],
        vendor_address="Level 5, Tech Park, Andheri East, Mumbai - 400069",
        invoice_number="INV-DEMO-2026-101",
        invoice_date="2026-12-05",
        po_label="PO Reference",
        po_value=po_004["po_number"],
        items=[{"desc": po_004["lines"][0]["description"], "qty": 1, "price": p1_amt, "total": p1_amt}],
        subtotal=p1_amt,
        tax=0.00,
        total=p1_amt,
        total_label="TOTAL DUE (INR):",
    )
    generated.append({"scenario": "Happy Path (Exact PO)", "file": p1_path, "expected": "APPROVED"})

    # 2. Split PO Billing (50% milestone against open PO-2024-005 remaining ₹62,000 -> ₹31,000)
    split_sub = 25000.00
    split_tax = 6000.00
    split_tot = 31000.00
    p2_path = _build_pdf(
        DEMO_INVOICES_DIR / "demo_02_bharat_split_po_milestone.pdf",
        vendor_name=v5["legal_name"],
        vendor_tax_id=v5["tax_id"],
        vendor_address="Industrial Area Phase 2, Manesar, Gurugram - 122051",
        invoice_number="INV-DEMO-2026-102",
        invoice_date="2026-12-05",
        po_label="Purchase Order",
        po_value=po_005["po_number"],
        items=[{"desc": po_005["lines"][0]["description"], "qty": 1, "price": 25000.00, "total": 25000.00}],
        subtotal=split_sub,
        tax=split_tax,
        total=split_tot,
        total_label="Total Payable (INR):",
    )
    generated.append({"scenario": "Split PO Milestone (50%)", "file": p2_path, "expected": "APPROVED"})

    # 3. Missing PO with multiple candidate POs (VEND-001 has PO-2024-001, PO-2024-004, PO-2024-009)
    p3_path = _build_pdf(
        DEMO_INVOICES_DIR / "demo_03_techcorp_missing_po_multi.pdf",
        vendor_name=v1["legal_name"],
        vendor_tax_id=v1["tax_id"],
        vendor_address="Level 5, Tech Park, Andheri East, Mumbai - 400069",
        invoice_number="INV-DEMO-2026-103",
        invoice_date="2026-12-05",
        po_label="PO Reference",
        po_value="Not Provided",
        items=[{"desc": "Cloud Infrastructure Consulting Milestone", "qty": 1, "price": 45000.00, "total": 45000.00}],
        subtotal=45000.00,
        tax=0.00,
        total=45000.00,
        total_label="TOTAL DUE (INR):",
    )
    generated.append({"scenario": "Missing PO (Multiple Matches)", "file": p3_path, "expected": "PENDING REVIEW"})

    # 4. Image-Based Scanned Invoice (GreenLogistics Services Inc, degraded bitmap)
    p4_path = _build_pdf(
        DEMO_INVOICES_DIR / "demo_04_greenlogistics_scanned.pdf",
        vendor_name=v3["legal_name"],
        vendor_tax_id=v3["tax_id"],
        vendor_address="Cargo Complex, IGI Airport Terminal 2, New Delhi - 110037",
        invoice_number="INV-DEMO-2026-104",
        invoice_date="2026-12-05",
        po_label="PO Number",
        po_value=po_003["po_number"],
        items=[{"desc": po_003["lines"][0]["description"], "qty": 2, "price": 35000.00, "total": 70000.00}],
        subtotal=70000.00,
        tax=14000.00,
        total=84000.00,
        total_label="Total Amount:",
        is_scanned=True,
    )
    generated.append({"scenario": "Scanned Image OCR", "file": p4_path, "expected": "PENDING REVIEW"})

    # 5. Financial Tolerance Violation (+20% variance against PO-2024-005 ₹62,000 -> ₹74,400)
    p5_path = _build_pdf(
        DEMO_INVOICES_DIR / "demo_05_bharat_tolerance_violation.pdf",
        vendor_name=v5["legal_name"],
        vendor_tax_id=v5["tax_id"],
        vendor_address="Industrial Area Phase 2, Manesar, Gurugram - 122051",
        invoice_number="INV-DEMO-2026-105",
        invoice_date="2026-12-05",
        po_label="PO Reference",
        po_value=po_005["po_number"],
        items=[{"desc": po_005["lines"][0]["description"], "qty": 2, "price": 30000.00, "total": 60000.00}],
        subtotal=60000.00,
        tax=14400.00,
        total=74400.00,
        total_label="TOTAL DUE (INR):",
    )
    generated.append({"scenario": "Financial Tolerance Violation", "file": p5_path, "expected": "PENDING REVIEW"})

    return generated


if __name__ == "__main__":
    items = generate_fresh_demo_invoices()
    for it in items:
        print(f"Generated {it['file']} ({it['scenario']}) -> Expected: {it['expected']}")
