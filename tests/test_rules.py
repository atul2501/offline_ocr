"""Parsing, checksums, tight tables, handwriting merge. Values here are made up."""
import pymupdf
import pytest

from app.extract import Found, extract
from app.pipeline import merge
from app.readers import read_text, unglue
from app.validate import check
from app.values import amount, find_date, gstin_ok, gstins, iban_ok, repair_handwritten_date, words_to_number


def test_amounts():
    for text, want in {"6,72,000.00": 672000, "1.234,56": 1234.56, "1 823,32": 1823.32, "£1,200.50": 1200.5, "(12.00)": -12, "150/-": 150,
                       "१,२३४.५०": 1234.5, "1,234": 1234, "72871-": 7287, "100.00-": -100, "abc": None, "12/03": None}.items():
        assert amount(text) == want, text


def test_dates():
    for text, want in {"20/11/26": "2026-11-20", "3 Dec 2026": "2026-12-03", "2026-01-31": "2026-01-31", "१५/०८/२०२६": "2026-08-15",
                       "31.03.2026": "2026-03-31", "45/45/2026": None}.items():
        assert find_date(text) == want, text
    assert repair_handwritten_date("3112126") == "2026-12-03"


def test_checksums():
    assert iban_ok("GB82 WEST 1234 5698 7654 32") and not iban_ok("GB82 WEST 1234 5698 7654 33")
    assert gstin_ok("27AAPFU0939F1ZV") and not gstin_ok("27AAPFU0939F1ZX")
    assert gstins("GSTIN: 27AAPFUO939F1ZV") == ["27AAPFU0939F1ZV"] and not gstins("Ref 123456789012345 INV0000112233445")
    assert words_to_number("Six lakh Seventy-Two Thousand only") == 672000
    assert words_to_number("Seven lakh Eiight Thousand") == 708000 and words_to_number("Six blue Thousand") is None


def answer(rows, total):
    keys = ("item", "qty", "rate", "amount")
    return {"vendor": "Shop", "customer": "M/s.", "number": "9876543210", "date": "3/12/26", "tax": None, "total": total,
            "rows": [dict(zip(keys, r)) for r in rows]}


def test_model_rows_replace_ocr_garbage_that_happens_to_match_the_total():
    f = Found(header={"total_amount": 150.0}, conf={"total_amount": 0.8}, items=[{"description": "a b c", "amount": 150.0}], text="150")
    merge(f, [answer([("Tape", "02", "30", "60"), ("पेपर", "2", "45", "90")], "150/-")], scanned=True)
    assert [(i["quantity"], i["amount"]) for i in f.items] == [(2, 60), (2, 90)]
    assert f.header["total_amount"] == 150 and f.header["invoice_date"] == "2026-12-03" and f.languages == ["hi"]
    assert "invoice_number" not in f.header and "customer_name" not in f.header        # a phone number, an empty line


def test_written_values_are_flagged_not_corrected():
    f = Found()
    merge(f, [answer([("Spray", "1", "199", "199"), ("Pills", "2", "50", "90")], "300")], scanned=True)
    assert [i["amount"] for i in f.items] == [199, 90] and f.header["total_amount"] == 300
    flags, status = check(f.header, f.conf, f.items, [], image_pages=[1], pages_skipped=False, text="")
    reasons = {x["reason"] for x in flags}
    assert {"line_sum_mismatch", "quantity_x_price_mismatch", "ungrounded"} <= reasons and status == "needs_review"


def test_product_written_as_its_own_row():
    f = Found()
    merge(f, [answer([("50 liter", None, "66", None), ("50 x 66", None, None, "3300")], "3300")], scanned=True)
    assert [(i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in f.items] == [("50 liter", 50, 66, 3300)]


def marketplace_invoice(rows, total, words):
    """Seller left, buyer right-aligned, and a ruled table so tight that only the lines part the columns."""
    page = pymupdf.open().new_page()
    put = lambda x, y, text, right=False: page.insert_text((x - pymupdf.get_text_length(text, fontsize=8) if right else x, y), text, fontsize=8)
    put(400, 40, "Tax Invoice/Bill of Supply")
    for y, text in enumerate(("Sold By :", "Kiran crafts", "* 12, Lake Road, Civil Lines", "KANPUR, UTTAR PRADESH, 208001", "IN", "GST Registration No: 09ABCPK1234L1ZQ")):
        put(43, 80 + 12 * y, text)
    for y, text in enumerate(("Billing Address :", "BLUE HARBOUR PRIVATE LIMITED", "Tower 4, 2nd Floor, Station Road,", "THANE, MH, 400601", "IN",
                              "GST Registration No: 27AAPFU0939F1ZV", "Place of supply: MH", "Invoice Number : KC-118", "Invoice Date : 10.06.2026")):
        put(550, 80 + 12 * y, text, right=True)
    xs = (43, 57, 300, 335, 353, 389, 411, 435, 470, 512)
    heads = ("Sl. No", " Description", "Unit Price", " Qty", "Net Amount", "Tax Rate", "Tax Type", "Tax Amount", "Total Amount")
    lines, y = [220], 220
    for cells in (heads, *rows):
        height = 24 if cells is heads else 48
        for x, cell in zip(xs, cells):
            stacked = cell.split(" ") if cells is heads and cell[0] != " " else cell.strip().split("\n")
            for n, text in enumerate(stacked):
                put(x + 2, y + (10 if cells is heads or len(stacked) > 1 else 22) + 10 * n, text)
        y += height
        lines.append(y)
    put(45, y + 12, "TOTAL:")
    put(472, y + 12, total)
    for ly in lines:
        page.draw_line((xs[0], ly), (xs[-1], ly))
    for x in xs:
        page.draw_line((x, 220), (x, y))
    put(43, y + 30, "Amount in Words:")
    put(43, y + 42, words)
    return extract([read_text(page, 1, "text")])


def test_ruled_lines_part_columns_that_almost_touch():
    f = marketplace_invoice([("1", "Bubble Pouch 12x12 Inches\nPacking Courier (Pack of 20)\nHSN:481910", "391.00", "1", "391.00", "18%", "IGST", "70.38", "461.38")],
                            "461.38", "Four Hundred Sixty-One only")
    h = f.header
    assert (h["vendor_name"], h["customer_name"]) == ("Kiran crafts", "BLUE HARBOUR PRIVATE LIMITED")
    assert h["vendor_address"] == "12, Lake Road, Civil Lines, KANPUR, UTTAR PRADESH, 208001" and h["customer_address"].endswith("Station Road, THANE, MH, 400601")
    assert (h["subtotal"], h["tax_amount"], h["igst_amount"], h["total_amount"]) == (391, 70.38, 70.38, 461.38)
    assert (h["place_of_supply"], h["place_of_supply_name"], h["buyer_gstin"][:2], h["vendor_gstin"][:2]) == ("27", "Maharashtra", "27", "09")
    want = {"description": "Bubble Pouch 12x12 Inches Packing Courier (Pack of 20)", "quantity": 1, "unit_price": 391, "amount": 391, "tax_amount": 70.38,
            "gst_rate": 18, "igst_amount": 70.38, "hsn_code": "481910"}
    assert len(f.items) == 1 and {k: f.items[0].get(k) for k in want} == want


def test_two_ruled_rows_keep_their_own_text():
    f = marketplace_invoice([("1", "Steel bottle\nBlue, 1 litre", "250.00", "2", "500.00", "18%", "IGST", "90.00", "590.00"),
                             ("2", "Lunch box\nThree parts", "100.00", "3", "300.00", "18%", "IGST", "54.00", "354.00")], "944.00", "Nine Hundred Forty-Four only")
    assert [(i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in f.items] == [
        ("Steel bottle Blue, 1 litre", 2, 250, 500), ("Lunch box Three parts", 3, 100, 300)]
    assert (f.header["subtotal"], f.header["igst_amount"], f.header["total_amount"]) == (800, 144, 944)


def test_billing_address_is_the_sellers_when_bill_to_names_the_customer():
    page = pymupdf.open().new_page()
    for x, lines in ((72, ("Billing Address: Acme Tools Pvt. Ltd.", "4 Hill Road, Pune 411001", "GST No.: 27AAPFU0939F1ZV")),
                     (320, ("Bill To: BLUE HARBOUR PVT LTD", "9 Lake Street, Thane 400604", "Invoice No.: 118"))):
        for n, text in enumerate(lines):
            page.insert_text((x, 80 + 12 * n), text, fontsize=8)
    h = extract([read_text(page, 1, "text")]).header
    assert "BLUE HARBOUR" in h["customer_name"] and "Acme Tools" in h["vendor_name"]


@pytest.mark.parametrize("name, flagged", [("Acme Private Limited", True), ("Kiran crafts", False)])
def test_a_persons_gstin_does_not_belong_to_a_company(name, flagged):
    flags, _ = check({"vendor_name": name, "vendor_gstin": "09ABCPK1234L1ZQ", "igst_amount": 461.38, "tax_amount": 70.38}, {}, [], [],
                     image_pages=[], pages_skipped=False, text="")
    reasons = {f["reason"] for f in flags}
    assert ("name_does_not_fit_gstin" in reasons) == flagged and "gst_parts_mismatch" in reasons


def test_glued_cells_of_a_scanned_table_are_parted():
    assert unglue("391.00 1 391.0018%IGST70.38461.38") == "391.00 1 391.00 18% IGST 70.38 461.38"
    for text in ("1.2345", "12.50", "INV2026", "GBP12.50", "10.06.2026", "1,234.56"):
        assert unglue(text) == text


def bill_book(gst, total, number="No. 58"):
    """A printed bill form filled in by hand: tax rates written on dotted lines, an empty IGST line, stray marks below."""
    page = pymupdf.open().new_page()
    lines = [(60, (40, "Acme Tools and Hardware")), (75, (40, "GSTIN: 27AAPFU0939F1ZV")), (95, (40, number), (330, "Date 9/12/2026")),
             (110, (40, "M/s. Blue Harbour Pvt Ltd")), (122, (40, "Address 4 Hill Road, Pune 411001")),
             (150, (40, "Sr."), (130, "PARTICULARS"), (285, "HSN"), (345, "QTY"), (405, "RATE"), (475, "AMOUNT Rs.")),
             (170, (40, "1 Pipe 1 inch"), (270, "39172310"), (350, "20 mtr"), (425, "100"), (500, "2,000.00")),
             (185, (40, "2 Gate repairing"), (270, "995421"), (350, "1 job"), (425, "500"), (500, "500.00")),
             (210, (40, "Rupees in words:"), (420, "Total"), (500, "2,500.00")), *gst, (270, (420, "IGST ......%")),
             (285, (400, "Round Off")), (300, (400, "Grand Total"), (500, total)), (330, (470, "5"))]
    for y, *cells in lines:
        for x, text in cells:
            page.insert_text((x, y), text, fontsize=8)
    return extract([read_text(page, 1, "text")])


def test_bill_book_with_rates_written_on_dotted_lines():
    f = bill_book([(240, (420, "CGST ...9..%"), (500, "225.10")), (255, (420, "SGST .9...%"), (500, "225.10"))], "2,950.00")
    h = f.header
    assert (h["invoice_number"], h["subtotal"], h["tax_amount"], h["total_amount"]) == ("58", 2500, 450.2, 2950)
    assert h.get("igst_amount") is None and h["round_off"] == -0.2 and [t["rate"] for t in f.taxes] == [9, 9]
    assert h["customer_address"] == "4 Hill Road, Pune 411001"
    assert [(i["description"], i["hsn_code"], i["quantity"], i["unit"], i["amount"]) for i in f.items] == [
        ("Pipe 1 inch", "39172310", 20, "mtr", 2000), ("Gate repairing", "995421", 1, "job", 500)]


def test_an_unreadable_rate_is_no_error():
    for rate in ("CGST ......%", "CGST ..9.. %", "CGST . %", "CGST 9..5%"):
        assert bill_book([(240, (420, rate), (500, "225.00")), (255, (420, "SGST"), (500, "225.00"))], "2,950.00").header["total_amount"] == 2950


def test_ocr_keeps_the_figures_and_the_model_gives_the_words():
    f = Found(header={"subtotal": 60.0, "total_amount": 60.0}, conf={"total_amount": 0.9}, text="wrnft  2 pc  30  60",
              items=[{"description": "wrnft", "quantity": 2, "unit": "pc", "unit_price": 30, "amount": 60.0, "hsn_code": "62052000"}])
    merge(f, [answer([("1) Shirt", "2 pc", "3", "60")], "60")], scanned=True)
    assert f.items[0] | {"description": "Shirt", "unit_price": 30, "hsn_code": "62052000"} == f.items[0]
    assert ("line_items[0].description", "readers_disagree", "warning", None) in f.notes


def page_of(*lines):
    page = pymupdf.open().new_page()
    for y, *cells in lines:
        for x, text in cells:
            page.insert_text((x, y), text, fontsize=8)
    return extract([read_text(page, 1, "text")])


TABLE = [(300, (40, "Sr"), (70, "Particulars"), (290, "SAC"), (350, "Weight/Qty"), (440, "Rate"), (500, "Amount")),
         (315, (42, "1"), (70, "Steel angle 50x50 size 100"), (290, "996511"), (365, "2 TRIP"), (440, "500.00"), (505, "1,000.00"))]


@pytest.mark.parametrize("label", ["Billed To,", "Buyer (Bill to)", "Bill To (Buyer)", "To,"])
def test_customer_is_right_below_its_label_not_in_a_far_column(label):
    f = page_of((60, (200, "KIRAN ROADLINES")), (72, (200, "Plot 20, Bypass Road, Jaipur 302003")), (120, (40, label), (345, "Reference")),
                (132, (40, "Blue Harbour Pvt Ltd"), (345, "Verbal")), (144, (40, "4 Hill Road, Pune 411001")), *TABLE, (340, (440, "Total"), (505, "1,000.00")), (380, (440, "For Kiran Roadlines")))
    assert (f.header["customer_name"], f.header["customer_address"], f.header["vendor_name"].upper()) == ("Blue Harbour Pvt Ltd", "4 Hill Road, Pune 411001", "KIRAN ROADLINES")
    assert [(i["description"], i["quantity"], i["unit"], i["hsn_code"]) for i in f.items] == [("Steel angle 50x50 size 100", 2, "TRIP", "996511")]


def test_tax_lines_inside_the_table_a_discount_and_the_signature():
    f = page_of((50, (40, "BILL")), (62, (40, "Kiran Works")), (100, (40, "Blue Harbour Pvt Ltd")), (112, (40, "4 Hill Road, Pune 411001")), *TABLE,
                (330, (70, "CGST @ 9%"), (505, "81.00")), (345, (70, "SGST @ 9%"), (505, "81.00")), (370, (440, "Less: Discount"), (505, "-100.00")),
                (385, (440, "Taxable Value"), (505, "900.00")), (400, (440, "Grand Total"), (505, "1,062.00")),
                (415, (40, "HSN 996511 Taxable 900.00 CGST 9% 80.99")), (450, (440, "For Kiran Works")))
    h = f.header
    assert (h["vendor_name"], h["customer_name"]) == ("Kiran Works", "Blue Harbour Pvt Ltd")
    assert (h["subtotal"], h["cgst_amount"], h["tax_amount"], h["total_amount"], len(f.items)) == (900, 81, 162, 1062, 1)
    flags, _ = check(h, f.conf, f.items, f.notes, image_pages=[], pages_skipped=False, text=f.text)
    assert "line_sum_mismatch" not in {x["reason"] for x in flags}


def test_a_panel_beside_the_table_and_a_subtotal_with_an_unknown_name():
    head = (300, (200, "Description"), (400, "Days"), (440, "Day rate (£)"), (505, "Fees (£)"))
    f = page_of((60, (200, "INVOICE")), (290, (20, "Invoice date")), head, (315, (20, "3 May 2026"), (200, "Site survey"), (402, "2"), (445, "400.00"), (505, "800.00")),
                (330, (20, "Due date"), (200, "Written report"), (402, "1"), (445, "250.00"), (505, "250.00")), (345, (20, "2 June 2026")),
                (360, (400, "Fees before tax"), (505, "1,050.00")), (375, (400, "VAT @ 20%"), (505, "210.00")), (390, (400, "Total payable"), (505, "1,260.00")))
    assert [(i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in f.items] == [("Site survey", 2, 400, 800), ("Written report", 1, 250, 250)]


def test_a_column_without_a_known_heading_is_no_panel():
    f = page_of((300, (20, "Traveller"), (200, "Description"), (400, "Qty"), (505, "Amount")), (315, (20, "R. Lindgren"), (200, "Rail ticket"), (402, "1"), (505, "80.00")),
                (330, (20, "M. Okafor"), (200, "Rail ticket"), (402, "1"), (505, "95.00")), (345, (400, "Total"), (505, "175.00")), (360, (20, "Bank name"), (200, "Example Bank")))
    assert ["Lindgren" in f.items[0]["description"], "Okafor" in f.items[1]["description"]] == [True, True]


def test_codes_and_batches_have_their_own_place_and_two_rates_are_added_up():
    f = page_of((300, (30, "Item Code"), (100, "Description"), (260, "Batch"), (350, "Qty"), (420, "Rate"), (505, "Amount")),
                (315, (30, "QX-210"), (100, "Cough syrup"), (260, "B77K"), (352, "10"), (420, "100.00"), (505, "1,000.00")),
                (330, (30, "QX-355"), (100, "Glucose powder"), (260, "G102"), (352, "10"), (420, "50.00"), (505, "500.00")),
                (350, (420, "Sub Total"), (505, "1,500.00")), (365, (420, "IGST @ 5%"), (505, "25.00")), (380, (420, "IGST @ 12%"), (505, "120.00")), (395, (420, "Total"), (505, "1,645.00")))
    assert [(i["description"], i["reference_code"]) for i in f.items] == [("Cough syrup", "QX-210"), ("Glucose powder", "QX-355")]
    assert ("Line 1 Batch", "B77K") in f.extra
    assert (f.header["subtotal"], f.header["tax_amount"], f.header["total_amount"]) == (1500, 145, 1645)


def test_a_till_receipt_prints_the_quantity_under_the_name():
    f = page_of((60, (60, "CORNER SHOP")), (72, (60, "5 Mill Road, Leeds LS1 4AB")), (100, (20, "OAT BISCUITS")), (112, (30, "3 x 1.20"), (180, "3.60")),
                (124, (20, "GREEN TEA")), (136, (30, "2 x 2.50"), (180, "5.00")), (150, (20, "TOTAL"), (180, "8.60")))
    assert [(i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in f.items] == [("OAT BISCUITS", 3, 1.2, 3.6), ("GREEN TEA", 2, 2.5, 5)]


@pytest.mark.parametrize("line, wanted", [("Tax ID: 12-3456789", "12-3456789"), ("TRN: 100200300400500", "100200300400500"), ("GST/HST No: 123456789 RT0001", "123456789 RT0001"), ("Reg. No: T1234567890123", "T1234567890123")])
def test_tax_numbers_of_other_countries(line, wanted):
    f = page_of((60, (40, "Northwind Tools Inc.")), (72, (40, "12 Harbor Street, Springfield 12345")), (84, (40, line)), *TABLE, (340, (440, "Total"), (505, "1,000.00")))
    assert f.header["vendor_tax_id"] == wanted


def test_purchase_order_keeps_its_own_prefix():
    number = lambda text: page_of((60, (40, "Order Ref")), (72, (40, text)), *TABLE, (340, (440, "Total"), (505, "1,000.00"))).header.get("po_number")
    assert [number(t) for t in ("PO-55210", "PO88213", "PO 4500012345", "PO4500012345")] == ["PO-55210", "PO88213", "4500012345", "4500012345"]


TOTALS = ((340, (440, "Total"), (505, "1,000.00")),)
SELLER = ((60, (40, "KIRAN ROADLINES")), (72, (40, "Plot 20, Bypass Road, Jaipur 302003")))


@pytest.mark.parametrize("label", ["Customer: ", "Customer : ", "Cust Name & Address ", "Customer Particulars ", "Tenant: ", "Vehicle Owner: "])
def test_customer_on_the_line_of_its_label_even_when_the_label_is_unknown(label):
    f = page_of(*SELLER, (120, (40, label + "Meera Joshi")), (132, (40, "4 Hill Road, Pune 411001")), *TABLE, *TOTALS)
    assert (f.header["customer_name"], f.header["customer_address"]) == ("Meera Joshi", "4 Hill Road, Pune 411001")


def test_the_nearest_gstin_below_the_customer_is_the_buyers():
    f = page_of(*SELLER, (84, (40, "GST: 27AAPFU0939F1ZV")), (100, (40, "Buyer / Consignee : Blue Harbour Depot")), (112, (136, "4 Hill Road, Kanpur")), (124, (136, "Kanpur 208001")),
                (136, (136, "GST No: 09ABCPK1234L1ZQ")), *TABLE, *TOTALS)
    assert (f.header["vendor_gstin"], f.header["buyer_gstin"]) == ("27AAPFU0939F1ZV", "09ABCPK1234L1ZQ")


@pytest.mark.parametrize("label", ["FINAL Rs.", "Kul Rakam", "Amount Now Due", "You Owe", "Collectable Amount"])
def test_total_is_the_figure_that_the_rows_add_up_to_whatever_its_label(label):
    f = page_of(*SELLER, *TABLE, (340, (400, label), (505, "1,000.00")))
    assert f.header["total_amount"] == 1000


def test_taxes_and_total_below_the_table_with_labels_nobody_knows():
    f = page_of(*SELLER, *TABLE, (340, (380, "Work value"), (505, "1,000.00")), (352, (380, "Plus GST 18%"), (505, "180.00")), (364, (380, "Payable now"), (505, "1,180.00")), (376, (380, "Advance received"), (505, "500.00")))
    assert (f.header["subtotal"], f.header["tax_amount"], f.header["total_amount"]) == (1000, 180, 1180)


def rows_under(*heads):
    xs = (70, 330, 400, 505)
    f = page_of(*SELLER, (300, *zip(xs, heads)), (315, *zip(xs, ("Steel angle", "3", "120.00", "360.00"))), (330, *zip(xs, ("Pipe clamp", "-", "40.00", "80.00"))),
                (345, *zip(xs, ("Hex bolt", "12", "5.50", "66.00"))), (365, (400, "Total"), (505, "506.00")))
    return [(i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in f.items]


@pytest.mark.parametrize("heads", [("Particulars", "Qty", "Rate", "Amount"), ("Garment", "Volume", "Tariff", "Extension"), ("Maal", "Nag", "Bhav", "Rakam"), ("Item", "Amount", "Value", "Sum")])
def test_the_figures_tell_which_column_is_which_and_a_dash_loses_no_row(heads):
    assert rows_under(*heads) == [("Steel angle", 3, 120, 360), ("Pipe clamp", 2, 40, 80), ("Hex bolt", 12, 5.5, 66)]


def test_a_unit_beside_the_figures_is_no_part_of_the_name():
    f = page_of(*SELLER, (300, (70, "Goods"), (330, "Quantity"), (370, "Packing Cost"), (505, "Taxable Amt")), (315, (70, "Copy paper"), (330, "49"), (370, "box"), (410, "75.00"), (505, "3,675.00")),
                (330, (70, "Steel rod"), (330, "30"), (370, "nos"), (410, "41.00"), (505, "1,230.00")), (350, (400, "Total"), (505, "4,905.00")))
    assert [(i["description"], i["unit"], i["quantity"]) for i in f.items] == [("Copy paper", "box", 49), ("Steel rod", "nos", 30)]


@pytest.mark.parametrize("line, wanted", [("Bill No & Series: B/26-27/307", "B/26-27/307"), ("Invoice No & Date: 2529", "2529"), ("Booking ID: 54513", "54513"), ("Job Card No: 7781", "7781")])
def test_bill_number_under_other_names(line, wanted):
    f = page_of(*SELLER, (120, (40, line), (300, "Date: 04.06.2026")), (132, (40, "Net due by: 20.06.2026")), *TABLE, *TOTALS)
    assert (f.header["invoice_number"], f.header["invoice_date"], f.header["due_date"], f.header["total_amount"]) == (wanted, "2026-06-04", "2026-06-20", 1000)


def test_a_date_with_dots_is_no_amount():
    assert amount("04.06.2026") is None and amount("4.062,50") == 4062.5
