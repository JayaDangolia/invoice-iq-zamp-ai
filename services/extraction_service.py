import json
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional
from config.settings import get_secret
from core.models import ExtractedInvoiceData, LineItem
from core.exceptions import ExtractionError

class ExtractionService:
    def __init__(self):
        self.gemini_key = get_secret("GEMINI_API_KEY", "")
        self.openai_key = get_secret("OPENAI_API_KEY", "")
        self.preferred_provider = get_secret("AI_PROVIDER", "auto").lower()

    def extract(self, text: str, is_ocr: bool = False, ocr_confidence: float = 1.0) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from text using LLM if configured and available,
        otherwise fall back gracefully to the deterministic extraction engine.
        """
        if not text or not text.strip():
            return ExtractedInvoiceData(
                extraction_mode="empty_text",
                ocr_applied=is_ocr,
                extraction_evidence={"error": "No text provided for extraction"}
            )

        # Refresh dynamic secrets (handles Streamlit Cloud secrets loaded at runtime)
        gemini_key = self.gemini_key or get_secret("GEMINI_API_KEY", "")
        openai_key = self.openai_key or get_secret("OPENAI_API_KEY", "")
        provider = (self.preferred_provider or get_secret("AI_PROVIDER", "auto")).lower()

        # 1. Attempt LLM extraction if an API key is available
        llm_fallback_reason = None
        if provider == "deterministic":
            llm_fallback_reason = "AI_PROVIDER is configured as 'deterministic'."
        elif not gemini_key and not openai_key:
            llm_fallback_reason = "GEMINI_API_KEY not configured in environment (.env) or Streamlit secrets; using deterministic parser."
        else:
            try:
                if gemini_key and (provider in ("gemini", "auto")):
                    self.gemini_key = gemini_key
                    return self._extract_with_gemini(text, is_ocr, ocr_confidence)
                elif openai_key and (provider in ("openai", "auto")):
                    self.openai_key = openai_key
                    return self._extract_with_openai(text, is_ocr, ocr_confidence)
            except Exception as e:
                llm_fallback_reason = f"Gemini API call failed ({type(e).__name__}: {str(e)[:150]}); fell back to deterministic parser."

        # 2. Deterministic Extraction Engine
        det = self._extract_deterministic(text, is_ocr, ocr_confidence)
        if llm_fallback_reason:
            det.extraction_evidence["fallback_reason"] = llm_fallback_reason
            det.extraction_evidence["llm_fallback_reason"] = llm_fallback_reason
        return det

    def _extract_with_gemini(self, text: str, is_ocr: bool, ocr_confidence: float) -> ExtractedInvoiceData:
        from google import genai
        client = genai.Client(api_key=self.gemini_key)
        
        prompt = f"""
You are an expert Accounts Payable AI extractor.
Extract invoice data from the following document text into strict JSON.

Rules:
- Never hallucinate or guess missing fields.
- If a field is not present or cannot be determined with certainty, output null.
- Separate subtotal, tax, and invoice total.
- Extract individual line items with description, quantity, unit_price, line_total, tax_rate.

Required JSON structure:
{{
  "vendor_name": null,
  "vendor_tax_id": null,
  "invoice_number": null,
  "invoice_date": null,
  "po_number": null,
  "currency": null,
  "line_items": [
    {{
      "description": null,
      "quantity": null,
      "unit_price": null,
      "line_total": null,
      "tax_rate": null
    }}
  ],
  "subtotal": null,
  "tax": null,
  "invoice_total": null
}}

DOCUMENT TEXT:
{text}
"""
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config={"response_mime_type": "application/json"}
        )
        raw_resp = (response.text or "").strip()
        if raw_resp.startswith("```"):
            raw_resp = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_resp, flags=re.IGNORECASE | re.DOTALL).strip()
        data = json.loads(raw_resp)
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            raise ValueError("LLM did not return a valid JSON object.")
        return self._parse_json_to_extracted_data(data, mode="gemini_llm", is_ocr=is_ocr, raw_text=text, ocr_confidence=ocr_confidence)

    def _extract_with_openai(self, text: str, is_ocr: bool, ocr_confidence: float) -> ExtractedInvoiceData:
        # Generic provider placeholder for OpenAI if key is configured
        return self._extract_deterministic(text, is_ocr, ocr_confidence)

    def _extract_deterministic(self, text: str, is_ocr: bool, ocr_confidence: float) -> ExtractedInvoiceData:
        evidence: Dict[str, Any] = {}
        lines = [line.strip() for line in text.split("\n") if line.strip()]

        # 1. Tax ID (GSTIN: 15 chars alphanumeric)
        tax_id = None
        tax_match = re.search(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[A-Z0-9]{1}Z[A-Z0-9]{1})\b", text)
        if tax_match:
            tax_id = tax_match.group(1)
            evidence["tax_id"] = {"raw": tax_id, "confidence": 0.98}

        # 2. Vendor Name
        vendor_name = None
        # Check first non-title line
        vendor_keywords = [
            "ltd", "limited", "corp", "inc", "llc", "systems", "services",
            "consulting", "solutions", "logistics", "labs", "enterprises", "technologies"
        ]
        for line in lines[:8]:
            line_clean = line.strip()
            if line_clean.upper() in ("TAX INVOICE", "INVOICE", "BILL OF SUPPLY", "RECEIPT"):
                continue
            if any(term in line_clean.lower() for term in vendor_keywords):
                clean_name = re.sub(r"^(vendor|from|billed by|seller)[:\s-]*", "", line_clean, flags=re.IGNORECASE).strip()
                if clean_name and len(clean_name) > 3:
                    vendor_name = clean_name
                    evidence["vendor_name"] = {"raw": vendor_name, "confidence": 0.94}
                    break
        
        # Fallback: take first non-title, non-tax line if still None
        if not vendor_name and lines:
            for line in lines[:4]:
                line_clean = line.strip()
                if (
                    line_clean.upper() not in ("TAX INVOICE", "INVOICE", "BILL OF SUPPLY", "RECEIPT")
                    and not re.search(r"Tax\s*ID|GSTIN|Invoice\s*No", line_clean, re.IGNORECASE)
                    and len(line_clean) > 3
                ):
                    vendor_name = line_clean
                    evidence["vendor_name"] = {"raw": vendor_name, "confidence": 0.85}
                    break

        # 3. Invoice Number
        invoice_number = None
        inv_match = re.search(r"(?:Invoice\s*(?:No|Number|#)|Inv\s*#)[:.\s]*([A-Z0-9\-_/]+)", text, re.IGNORECASE)
        if inv_match:
            invoice_number = inv_match.group(1).strip()
            evidence["invoice_number"] = {"raw": invoice_number, "confidence": 0.95}

        # 4. Invoice Date
        invoice_date = None
        date_match = re.search(r"(?:Invoice\s*Date|Date)[:.\s]*([0-9]{4}[-/][0-9]{2}[-/][0-9]{2}|[0-9]{2}[-/][0-9]{2}[-/][0-9]{4}|[0-9]{1,2}\s+[A-Za-z]{3,9}\s+[0-9]{4})", text, re.IGNORECASE)
        if date_match:
            invoice_date = date_match.group(1).strip()
            evidence["invoice_date"] = {"raw": invoice_date, "confidence": 0.95}

        # 5. PO Number (handle PO Reference / Purchase Order Number across inline or next-line layouts)
        po_number = None
        po_noise = {
            "REFERENCE", "REF", "NUMBER", "NO", "ID", "NONE", "N/A", "NA", "NULL",
            "MISSING", "UNSPECIFIED", "PENDING", "TBD", "DATE", "TOTAL", "AMOUNT",
            "DETAILS", "INVOICE", "VENDOR", "TERMS", "INR", "USD", "EUR", "NOT"
        }

        def _is_valid_po_candidate(tok: str) -> bool:
            clean = tok.strip().strip(":.,;#")
            up = clean.upper()
            if not clean or len(clean) < 3 or up in po_noise:
                return False
            # Valid procurement PO identifiers contain at least one digit (e.g. PO-2024-001)
            return any(ch.isdigit() for ch in clean)

        po_label_rx = (
            r"(?:Purchase\s*Order(?:\s*(?:Reference|Ref\.?|Number|No\.?|ID|#))?"
            r"|P\.?\s*O\.?(?:\s*(?:Reference|Ref\.?|Number|No\.?|ID|#))?)"
        )
        for idx, line in enumerate(lines):
            m_inline = re.search(rf"{po_label_rx}\s*[:.\-\s]*([A-Z0-9][A-Z0-9\-_/]*)", line, re.IGNORECASE)
            if m_inline and _is_valid_po_candidate(m_inline.group(1)):
                po_number = m_inline.group(1).strip().strip(":.,;#")
                evidence["po_number"] = {"raw": po_number, "confidence": 0.95}
                break
            # Check label alone on line with PO value on the immediate next line
            if re.fullmatch(rf"{po_label_rx}\s*[:.\-\s]*", line, re.IGNORECASE) and idx + 1 < len(lines):
                next_tok = lines[idx + 1].strip()
                m_next = re.match(r"^([A-Z0-9][A-Z0-9\-_/]*)$", next_tok, re.IGNORECASE)
                if m_next and _is_valid_po_candidate(m_next.group(1)):
                    po_number = m_next.group(1).strip().strip(":.,;#")
                    evidence["po_number"] = {"raw": po_number, "confidence": 0.92}
                    break

        # 6. Currency
        currency = "INR"
        if re.search(r"(\$|USD)", text):
            currency = "USD"
        elif re.search(r"(€|EUR)", text):
            currency = "EUR"
        elif re.search(r"(₹|INR|Rs\.?)", text):
            currency = "INR"
        evidence["currency"] = {"raw": currency, "confidence": 0.90}

        # 7. Financial Totals (Subtotal, Tax, Total, Embedded Tax Check)
        is_tax_embedded = bool(re.search(
            r"(?:inclusive\s*of\s*all\s*taxes|incl\.\s*all\s*taxes|inclusive\s*of\s*gst|tax\s*included|mrp\s*incl|embedded\s*tax)",
            text, re.IGNORECASE
        ))
        is_bundled = bool(re.search(
            r"(?:bundled|lump\s*sum|milestone\s*fee|consolidated\s*service|retainer|package\s*fee)",
            text, re.IGNORECASE
        ))

        curr_suffix = r"(?:\s*\((?:INR|USD|EUR|Rs\.?|[₹$€])\)|\s+(?:INR|USD|EUR|Rs\.?))?"
        amt_prefix = r"[:.\-\s]*(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*"
        amt_num = r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"

        def _extract_amount_by_labels(label_pattern: str, reverse_scan: bool = False) -> Optional[Decimal]:
            # Inline regex first (handles label + optional currency + amount across spaces/newlines)
            if not reverse_scan:
                m = re.search(rf"(?:{label_pattern}){curr_suffix}{amt_prefix}{amt_num}", text, re.IGNORECASE)
                if m:
                    try:
                        return Decimal(m.group(1).replace(",", ""))
                    except Exception:
                        pass
            # Line-by-line & multi-line table scanning
            indices = range(len(lines) - 1, -1, -1) if reverse_scan else range(len(lines))
            for idx in indices:
                line_s = lines[idx].strip()
                if reverse_scan and re.search(r"Line\s*Total|Total\s*Tax|Subtotal|Sub-Total", line_s, re.IGNORECASE):
                    continue
                m_line = re.search(rf"(?:^|\b)(?:{label_pattern}){curr_suffix}{amt_prefix}{amt_num}\s*$", line_s, re.IGNORECASE)
                if m_line:
                    try:
                        return Decimal(m_line.group(1).replace(",", ""))
                    except Exception:
                        pass
                # Label-only line followed by amount within next 1-2 lines (tabular PDF cells)
                if re.fullmatch(rf"(?:{label_pattern}){curr_suffix}\s*[:.\-\s]*", line_s, re.IGNORECASE):
                    for offset in (1, 2):
                        if idx + offset < len(lines):
                            nxt = lines[idx + offset].strip()
                            m_nxt = re.match(rf"^(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*{amt_num}$", nxt, re.IGNORECASE)
                            if m_nxt:
                                try:
                                    return Decimal(m_nxt.group(1).replace(",", ""))
                                except Exception:
                                    pass
            return None

        # Stacked-column summary matcher (handles PDFs where Subtotal / Tax / Total labels appear in col 1 and values in col 2)
        summary_label_rx = re.compile(
            rf"^((?:Grand\s*Total|Total\s*Due|Invoice\s*Total|Total\s*Amount|Total\s*Payable|Amount\s*Payable|Net\s*Payable|Balance\s*Due|Amount\s*Due|Total\s*Tax(?:\s*\(GST\))?|Subtotal|Sub-Total|Sub\s*Total|Taxable\s*Value|GST(?:\s*\([0-9%\.]+\))?){curr_suffix})\s*[:.\-\s]*$",
            re.IGNORECASE,
        )
        stacked_totals: Dict[str, Decimal] = {}
        idx_s = 0
        while idx_s < len(lines):
            if summary_label_rx.fullmatch(lines[idx_s]):
                lbl_block = []
                j = idx_s
                while j < len(lines) and summary_label_rx.fullmatch(lines[j]):
                    lbl_block.append(lines[j])
                    j += 1
                if len(lbl_block) >= 2:
                    # Collect up to len(lbl_block) explicit currency/amount lines within the next 6 lines
                    amt_block = []
                    k = j
                    while k < min(len(lines), j + len(lbl_block) + 4) and len(amt_block) < len(lbl_block):
                        line_k = lines[k].strip()
                        m_ck = re.fullmatch(rf"(?:INR|Rs\.?|USD|EUR|[₹$€])\s*{amt_num}", line_k, re.IGNORECASE)
                        if m_ck:
                            amt_block.append(Decimal(m_ck.group(1).replace(",", "")))
                        k += 1
                    if len(amt_block) == len(lbl_block):
                        for l_txt, a_val in zip(lbl_block, amt_block):
                            lu = l_txt.upper()
                            if "SUB" in lu or "TAXABLE" in lu:
                                stacked_totals["subtotal"] = a_val
                            elif "TAX" in lu or "GST" in lu:
                                stacked_totals["tax"] = a_val
                            else:
                                stacked_totals["invoice_total"] = a_val
                        idx_s = k
                        continue
            idx_s += 1

        subtotal = (
            stacked_totals["subtotal"]
            if "subtotal" in stacked_totals
            else _extract_amount_by_labels(r"Subtotal|Sub-Total|Sub\s*Total|Net\s*Amount|Taxable\s*Value|Base\s*Amount")
        )
        if subtotal is not None:
            evidence["subtotal"] = {"raw": str(subtotal), "confidence": 0.95}

        tax = (
            stacked_totals["tax"]
            if "tax" in stacked_totals
            else _extract_amount_by_labels(
                r"Total\s*Tax(?:\s*\(GST\))?|Tax\s*(?:\([0-9%\.]+\))?|GST\s*(?:\([0-9%\.]+\))?|IGST|CGST\s*\+\s*SGST|VAT"
            )
        )
        if tax is not None:
            evidence["tax"] = {"raw": str(tax), "confidence": 0.92}

        invoice_total = (
            stacked_totals["invoice_total"]
            if "invoice_total" in stacked_totals
            else _extract_amount_by_labels(
                r"Grand\s*Total|Total\s*Due|Invoice\s*Total|Total\s*Amount|Total\s*Payable|Amount\s*Payable|Net\s*Payable|Balance\s*Due|Amount\s*Due|Total\s*Value"
            )
        )
        if invoice_total is not None:
            evidence["invoice_total"] = {"raw": str(invoice_total), "confidence": 0.98}

        # Secondary fallback: bottom-up scan for standalone 'Total' or 'Total (INR)'
        if invoice_total is None:
            invoice_total = _extract_amount_by_labels(r"\bTotal", reverse_scan=True)
            if invoice_total is not None:
                evidence["invoice_total"] = {"raw": str(invoice_total), "confidence": 0.90}

        # Deduce base amount and adjust subtotal if tax is embedded
        base_amount = subtotal
        if is_tax_embedded and invoice_total is not None and tax is not None:
            base_amount = invoice_total - tax
            if subtotal is None or subtotal == invoice_total:
                subtotal = base_amount

        # 8. Line Items (single-line tables, pipe-separated rows, currency-prefixed rows, and multi-line table cells)
        line_items: List[LineItem] = []
        hdr_noise = ("description", "item", "qty", "quantity", "unit price", "rate", "amount", "subtotal", "grand total", "total due", "total tax", "invoice total")

        def _parse_dec_token(tok: str) -> Optional[Decimal]:
            cleaned = re.sub(r"[^\d.]", "", tok.replace(",", ""))
            if not cleaned or cleaned == ".":
                return None
            try:
                return Decimal(cleaned)
            except Exception:
                return None

        # Pass A: Single-line row patterns
        for line in lines:
            # Optional item number prefix + description + qty + optional unit + currency + price + currency + total (+ optional tax %)
            table_row_match = re.search(
                r"^(?:\d+[.)]?\s+)?(.+?)\s+(\d+(?:\.\d+)?)\s*(?:pcs|units|hrs|hours|nos|ea)?\s+(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)\s+(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)(?:\s+\d+(?:\.\d+)?%)?$",
                line,
                re.IGNORECASE,
            )
            if table_row_match:
                desc = table_row_match.group(1).strip()
                if not any(hdr in desc.lower() for hdr in hdr_noise) and len(desc) >= 3:
                    try:
                        q = Decimal(table_row_match.group(2))
                        p = Decimal(table_row_match.group(3).replace(",", ""))
                        lt = Decimal(table_row_match.group(4).replace(",", ""))
                        if q > 0 and lt >= 0:
                            line_items.append(LineItem(
                                description=desc,
                                quantity=q,
                                unit_price=p,
                                line_total=lt,
                                confidence=0.90
                            ))
                            continue
                    except Exception:
                        pass

            # Pipe-separated line items
            pipe_match = re.search(
                r"^(?:Description:\s*)?(.+?)\s*\|\s*(?:Qty|Quantity):\s*(\d+(?:\.\d+)?)\s*\|\s*(?:Rate|Price):\s*(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)\s*\|\s*(?:Total):\s*(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
                line,
                re.IGNORECASE,
            )
            if pipe_match:
                try:
                    line_items.append(LineItem(
                        description=pipe_match.group(1).strip(),
                        quantity=Decimal(pipe_match.group(2)),
                        unit_price=Decimal(pipe_match.group(3).replace(",", "")),
                        line_total=Decimal(pipe_match.group(4).replace(",", "")),
                        confidence=0.92
                    ))
                except Exception:
                    pass

        # Pass B: Multi-line table cells (e.g. ReportLab/PyMuPDF extracting each column cell on its own line:
        # [optional '#'] \n Description \n Qty \n Price \n LineTotal)
        if not line_items:
            i = 0
            while i + 3 < len(lines):
                start_i = i
                # Skip optional leading row index like '1' or '01'
                if re.fullmatch(r"\d{1,2}\.?", lines[i]) and i + 4 < len(lines):
                    desc_idx = i + 1
                else:
                    desc_idx = i

                if desc_idx + 3 < len(lines):
                    cand_desc = lines[desc_idx].strip()
                    cand_qty = lines[desc_idx + 1].strip()
                    cand_price = lines[desc_idx + 2].strip()
                    cand_tot = lines[desc_idx + 3].strip()

                    is_desc_valid = (
                        len(cand_desc) >= 4
                        and not any(h in cand_desc.lower() for h in hdr_noise)
                        and not re.match(r"^(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*[0-9,]+(?:\.[0-9]{1,2})?$", cand_desc, re.I)
                    )
                    m_q = re.fullmatch(r"(\d+(?:\.\d+)?)", cand_qty)
                    m_p = re.fullmatch(r"(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)", cand_price, re.I)
                    m_t = re.fullmatch(r"(?:INR|Rs\.?|USD|EUR|[₹$€])?\s*([0-9,]+(?:\.[0-9]{1,2})?)", cand_tot, re.I)

                    if is_desc_valid and m_q and m_p and m_t:
                        q = Decimal(m_q.group(1))
                        p = _parse_dec_token(m_p.group(1))
                        lt = _parse_dec_token(m_t.group(1))
                        if p is not None and lt is not None and q > 0 and abs((q * p) - lt) <= Decimal("1.00"):
                            line_items.append(LineItem(
                                description=cand_desc,
                                quantity=q,
                                unit_price=p,
                                line_total=lt,
                                confidence=0.88,
                            ))
                            i = desc_idx + 4
                            continue
                i = start_i + 1

        mode = "ocr_fallback" if is_ocr else "deterministic"
        if is_ocr:
            for k in evidence:
                evidence[k]["confidence"] = round(evidence[k].get("confidence", 0.9) * ocr_confidence, 2)

        return ExtractedInvoiceData(
            vendor_name=vendor_name,
            vendor_tax_id=tax_id,
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            po_number=po_number,
            currency=currency,
            line_items=line_items,
            subtotal=subtotal,
            tax=tax,
            invoice_total=invoice_total,
            base_amount=base_amount,
            is_tax_embedded=is_tax_embedded,
            is_tax_separate=not is_tax_embedded,
            is_bundled_line_items=is_bundled or (len(line_items) == 1 and line_items[0].quantity == 1),
            extraction_evidence=evidence,
            extraction_mode=mode,
            ocr_applied=is_ocr,
            raw_text_snippet=text[:500] if text else None
        )

    def _parse_json_to_extracted_data(
        self, data: Dict[str, Any], mode: str, is_ocr: bool, raw_text: str, ocr_confidence: float = 1.0
    ) -> ExtractedInvoiceData:
        line_items = []
        for li in (data.get("line_items") or []):
            try:
                line_items.append(LineItem(
                    description=li.get("description"),
                    quantity=Decimal(str(li["quantity"])) if li.get("quantity") is not None else None,
                    unit_price=Decimal(str(li["unit_price"])) if li.get("unit_price") is not None else None,
                    line_total=Decimal(str(li["line_total"])) if li.get("line_total") is not None else None,
                    tax_rate=Decimal(str(li["tax_rate"])) if li.get("tax_rate") is not None else None,
                    confidence=0.95
                ))
            except Exception:
                pass

        def _to_dec(val: Any) -> Optional[Decimal]:
            if val is None or val == "":
                return None
            try:
                cleaned = re.sub(r"[^\d.\-]", "", str(val).replace(",", ""))
                return Decimal(cleaned) if cleaned not in ("", "-", ".") else None
            except Exception:
                return None

        inv_total = _to_dec(data.get("invoice_total"))
        evidence: Dict[str, Any] = {"source": "llm_structured_output"}

        # Cross-verify LLM invoice_total against numeric tokens present in raw_text to prevent hallucinations
        if inv_total is not None and raw_text:
            numeric_tokens = {
                tok.replace(",", "")
                for tok in re.findall(r"[0-9][0-9,]*(?:\.[0-9]+)?", raw_text)
            }
            grounded = False
            for tok in numeric_tokens:
                try:
                    if abs(Decimal(tok) - inv_total) <= Decimal("0.01"):
                        grounded = True
                        break
                except Exception:
                    continue
            if not grounded:
                evidence["low_reliability"] = True
                evidence["invoice_total"] = {"raw": str(inv_total), "confidence": 0.45}
            else:
                conf = round(0.95 * ocr_confidence, 2) if is_ocr else 0.95
                evidence["invoice_total"] = {"raw": str(inv_total), "confidence": conf}

        return ExtractedInvoiceData(
            vendor_name=data.get("vendor_name"),
            vendor_tax_id=data.get("vendor_tax_id"),
            invoice_number=data.get("invoice_number"),
            invoice_date=data.get("invoice_date"),
            po_number=data.get("po_number"),
            currency=data.get("currency") or "INR",
            line_items=line_items,
            subtotal=_to_dec(data.get("subtotal")),
            tax=_to_dec(data.get("tax")),
            invoice_total=inv_total,
            extraction_evidence=evidence,
            extraction_mode=mode,
            ocr_applied=is_ocr,
            raw_text_snippet=raw_text[:500] if raw_text else None
        )
