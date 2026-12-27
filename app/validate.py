"""Checks on the extracted values. A failed check adds a flag; it never changes a value."""
import re
from datetime import date, timedelta

from .schema import CONFIDENCE_FIELDS
from .values import gstin_ok, iban_ok, row_sums

BILLS = {"INVOICE", "CASH_MEMO", "PROFORMA_INVOICE", "CREDIT_NOTE", "DEBIT_NOTE", "RECEIPT"}
MANDATORY = ("invoice_number", "invoice_date", "vendor_name", "vendor_tax_id", "total_amount")
SHOULD_HAVE = ("customer_name", "due_date", "currency")
QUIET = {"missing_should_have", "read_from_page_image", "inferred"}      # worth knowing, but no reason to review


def grounded(value, text: str) -> bool:
    """Is the value printed somewhere in the text the page gave us?"""
    squash = lambda s: re.sub(r"[^\w]", "", str(s)).lower()
    if isinstance(value, (int, float)):
        found = {re.sub(r"[^\d]", "", n) for n in re.findall(r"\d[\d.,]*", text) + re.findall(r"\d[\d., ]*", text)}       # "720.00 18" are two, "1 823,32" is one
        return bool({f"{value:.2f}".replace(".", ""), f"{value:g}".replace(".", "")} & found)
    return squash(value) in squash(text)


def same_money(a: float, b: float) -> bool:
    return abs(a - b) <= 0.011


def check(h: dict, conf: dict, items: list[dict], notes, *, image_pages, pages_skipped: bool, text: str) -> tuple[list[dict], str]:
    flags = [{"field": f, "reason": r, "severity": s, "detail": d} for f, r, s, d in notes]

    def flag(field, reason, severity="warning", detail=None):
        flags.append({"field": field, "reason": reason, "severity": severity, "detail": detail})

    head = lambda k: f"invoice_header.{k}"
    is_bill = h.get("document_type") in BILLS
    if is_bill:
        for k in MANDATORY:
            if h.get(k) is None:
                if k == "total_amount" and pages_skipped:
                    flag(head(k), "total_not_on_pages_read", "critical", "the total is on a page after the page limit")
                else:
                    flag(head(k), "missing_mandatory", "critical")
        for k in SHOULD_HAVE:
            if h.get(k) is None:
                flag(head(k), "missing_should_have")
        if h.get("buyer_gstin") and not h.get("customer_name"):           # the customer is on the page, only not found: never pass that over
            flag(head("customer_name"), "customer_not_found", "critical", "a second GSTIN is printed, but no customer name was found")
    if image_pages:
        flag("_document", "read_from_page_image", "warning", f"pages={image_pages}")

    total, sub, tax = h.get("total_amount"), h.get("subtotal"), h.get("tax_amount")
    if None not in (total, sub, tax):
        gap = total - sub - tax - (h.get("round_off") or 0) - (h.get("tcs_amount") or 0)
        if not same_money(gap, 0):
            flag(head("total_amount"), "total_mismatch", "critical", f"subtotal+tax={sub + tax:.2f}, total={total:.2f}")
    parts = [h[k] for k in ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount") if h.get(k)]
    if parts and tax is not None and abs(sum(parts) - tax) > 0.02 and not (h.get("reverse_charge") == "Yes" and not tax):        # there the buyer pays it, outside the bill
        flag(head("tax_amount"), "gst_parts_mismatch", "warning", f"parts={sum(parts):.2f}, tax={tax:.2f}")
    amounts = [i["amount"] for i in items if i.get("amount") is not None]
    if amounts and sub is not None and not any(same_money(sum(amounts), t) for t in row_sums({"subtotal": sub}, text)):
        flag("line_items", "line_sum_mismatch", "warning", f"lines={sum(amounts):.2f}, subtotal={sub:.2f}")
    elif not amounts and is_bill:
        flag("line_items", "no_line_items")
    for n, i in enumerate(items):
        q, p, a = i.get("quantity"), i.get("unit_price"), i.get("amount")
        if "discount_percent" in i or "price_basis" in i:
            continue
        if None not in (q, p, a) and abs(q * p - a) > max(0.02, 0.005 * abs(a)):
            flag(f"line_items[{n}].amount", "quantity_x_price_mismatch", "warning", f"{q:g} x {p:g} = {q * p:.2f}, written {a:.2f}")

    for k in ("vendor_gstin", "buyer_gstin"):
        if h.get(k) and not gstin_ok(h[k]):
            flag(head(k), "checksum_failed", "warning", "GSTIN check digit")
    for who, k in (("vendor", "vendor_gstin"), ("customer", "buyer_gstin")):       # the 4th letter of the PAN inside: P is a person, H a family
        if (h.get(k) or "")[5:6] in ("P", "H") and re.search(r"\b(?:limited|ltd)\b", h.get(f"{who}_name") or "", re.I):
            flag(head(f"{who}_name"), "name_does_not_fit_gstin", "warning", "the GSTIN belongs to a person, the name is a company")
    if h.get("vendor_iban") and not iban_ok(h["vendor_iban"]):
        flag(head("vendor_iban"), "checksum_failed", "warning", "IBAN mod 97")

    day = lambda k: date.fromisoformat(h[k]) if h.get(k) else None
    issued, due = day("invoice_date"), day("due_date")
    if issued and issued > date.today() + timedelta(days=31):
        flag(head("invoice_date"), "date_in_future")
    if issued and due and due < issued:
        flag(head("due_date"), "due_before_invoice_date")

    for k in CONFIDENCE_FIELDS:
        if h.get(k) is None:
            continue
        if (conf.get(k) or 0) < 0.6:
            flag(head(k), "low_confidence", "warning", f"confidence={conf.get(k) or 0:.2f}")
    if image_pages:
        for n, i in enumerate(items):
            for k in ("unit_price", "amount"):
                if i.get(k) and not grounded(i[k], text):
                    flag(f"line_items[{n}].{k}", "ungrounded", "warning", "only the image model read this")
    if h.get("vendor_country"):
        flag(head("vendor_country"), "inferred", "info")
    review = any(f["severity"] == "critical" or f["severity"] == "warning" and f["reason"] not in QUIET for f in flags)
    return flags, "needs_review" if review else "completed"
