"""Made-up digital bills with random wording and layout, scored at once: shows how the rules do on bills nobody tuned them for.

usage: python -m eval.random_bills [COUNT] [SEED] [-v] [--keep FOLDER]       a new SEED gives bills never seen before
The labels below are what real bills print, not what app/extract.py knows. Add wordings here first, then see what breaks.
"""
import argparse
import collections
import random
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pymupdf

from app.pipeline import process

from .make_samples import cent, gb_vat, gstin, words
from .run import score

NO = ("Invoice No.|Invoice #|Invoice Number|Bill No|Bill No.|Tax Invoice No|Inv. No.|Inv No|Invoice ID|Document No.|Voucher No.|Cash Memo No.|Receipt No.|"
      "Invoice Ref|Bill Number|Invoice No|INVOICE NO|Bill #|Serial No. of Invoice|Memo No|Tax Invoice Number|Doc No|Invoice Num|Inv #|Bill Ref No|Tax Inv No|"
      "Invoice Ref No.|Bill of Supply No.|Our Invoice No|Inv. Number|Invoice/Bill No.|Tax Invoice #|Invoice Serial No|Bill Sr. No.|Invoice Code|"
      "Order/Invoice No|Sale Bill No|Invoice Nr.|Tax Inv. No.|Billing Doc. No.|Bill/Invoice No|Fee Receipt No.|Booking ID|Sales Invoice No.|"
      "Invoice Serial Number|GST Invoice No.|Credit Memo No.|Bill Id|Sale Invoice #|Transaction No|Bill No. :-|Invoice Num.|Invoice Id|Bill Num|"
      "Tax Invoice Ref|Inv. ID|Sales Bill No.|Invoice/Ref No.|Cash Bill No|Bill Code|Inv.No.|Retail Bill No.|Sr. No. of Bill|Job Card No|Ticket No|"
      "Consultation No|Invoice Doc No|Folio No.|Trip ID|Bill Reference|Invoice No:-|Bill-No|Inv/Bill No|Invoice Sl. No.|Tax Invoice Sr. No.|"
      "Invoice Ref. Number|Billing No|Invoice Nbr|Bill No & Series|Your Invoice No|Sales Memo No|Order Bill No|Challan cum Invoice No|Service Bill No|"
      "Purchase Bill No|INV NO|Receipt Number|Tax Bill No.|Invoice#|Voucher No|Tax Invoice#|Estimate/Bill No|Invoice No & Date|Order/Invoice Number|"
      "Sale Invoice No.|INVOICE NUMBER|Inv No.:|Bill No :-|Receipt No|Doc. No|Reg. Bill No|OPD Bill No|Slip No|Memo Number|Invoice reference")
DATE = ("Date|Dated|Invoice Date|Bill Date|Date of Issue|Issued on|Issue Date|Inv. Date|Dt.|Billing Date|Date of Invoice|DATE|Inv Dt|Invoice Dt.|Invoice Dated|"
        "Dtd|Date :-|Bill Dt|Invoice date (dd/mm/yy)|Date of Bill|Bill Dated|Raised on|Date of Supply|Inv. Dt.|Document Date|Billed on|Dated on|"
        "Invoice Raised On|Inv. Dated|Invoicing Date|Transaction Date|Booking Date|Created On|Tax Point|Tax Date|Sale Date|Generated on|Date of Billing|"
        "Dated :-|Bill Issued|Inv Date|Invoice Issued|Supply Date|Dt. of Invoice|Printed On|Entry Date|Service Date|Bill Generated|Date/Time|Invoice Created|"
        "Visit Date|Bill Raised|Invoice Dt|Date (Invoice)|Issued Date|Dtd.|Inv. Date.|Date of Sale|Purchase Date|Billed On|Invoice Generated On|Date Of Issue|"
        "Dt|Issue date|Tax point|Inv. Dt|Bill Date & Time|Date Issued|Receipt Date|DATE OF INVOICE")
DUE = ("Due Date|Payment Due|Due on|Pay by|Please pay by|Payable by|Due By|Payment due date|Last date of payment|Payment Due Date|Due|Pay before|"
       "Payment Due By|Due Dt.|Credit Due Date|Payable on or before|Pay On/Before|Payment to be made by|Due for Payment|Amount due on|Settlement Date|"
       "Kindly pay by|Payment Deadline|Due for payment by|To be paid by|Pay Latest By|Final Date for Payment|Credit Till|Settle By|Payment expected by|"
       "Terms Due Date|Payable before|Due Date for Payment|Payment Due Dt|Due Dt|Last Payment Date|Must be paid by|Payment to reach by|Pay on or before|"
       "Payable On|Credit Expires|Due before|Payment Required By|Last Date|Settlement Due|Due Date of Payment|Pay This By|Payment Date Limit|Amount Payable By|"
       "Payment Last Date|Due Date (Payment)|Payment Terms Date|Net Due Date|Clear by|Kindly remit by|Payment due|Date due|Payment is due by|Pay Before|"
       "Balance due by|Due on or before|Payment Date Due|DUE DATE")
PO = ("PO No.|Purchase Order No|PO Number|Your Order No.|Order Ref|P.O. No.|Customer PO|Buyer's Order No.|PO Ref|Order No.|P.O. Number|Customer Order No|"
      "PO Reference|Cust PO No|Purchase Order|Ref PO|Your PO No.|Purchase Order Ref|Buyer PO|PO/WO No|Client PO Number|Buyer Order No|P.O. Ref. No.|"
      "Purchase Order #|Order Reference No|PO Num|PO Reference No.|Order Ref No.|Purch. Order|Customer PO No.|PO Nr.|Your Purchase Order|P/O No.|Buyer's PO|"
      "PO ID|Cust. Order No.|Buyers Order No|PO No & Date|Purchase Order Number|Your P.O.|Client Order No|LPO No|PO Number.|P.O.#|Reference PO|"
      "Customer Order Number|Order Number")
TO = ("Bill To|Billed To|Customer|Customer Name|Client|Buyer|Sold To|To|Invoice To|M/s|Party Name|Name|Party|Purchaser|Buyer (Bill to)|"
      "Details of Receiver (Billed to)|Billing Address|Customer Details|Recipient|Bill & Ship To|Prepared for|Invoiced to|BILL TO|CUSTOMER|Client Name|"
      "Issued to|Name of Customer|Grahak|Billing To|Buyer Name|Customer's Name|Supplied to|Party's Name|Bill To Party|Customer / Buyer|Consignee|"
      "Deliver & Bill To|Guest Name|Student Name|Patient Name|Buyer's Details|Recipient Details|Party Details|Kind Attn|Bill To (Customer)|Invoice Issued To|"
      "Name & Address of Buyer|Customer Name & Address|Details of Buyer|Client Details|Buyer Details|Bill-To|Billed to M/s|Sold To Party|Name of Recipient|"
      "Customer Info|INVOICE FOR|Name of Party|Bill-to Party|Invoice Recipient|Customer/Party|Buyer Name & Address|Sold to M/s|Billing Name|Ordered By|"
      "Name of Purchaser|Cust. Name|Client/Customer|Bill Recipient|Billed Party|Tenant|Member Name|Payer Name|Booked by|Raised To|Invoice For|"
      "Customer Particulars|Buyer Info|Receiver Details|Bill To Customer|Party Name & Address|Service Recipient|Account Of|Billed For|Customer/Client|"
      "Bill Addressed To|Charge To|Billing Customer|Owner|Employer|School|Hotel Guest|Buyer / Consignee|Traveller|Subscriber|Applicant|Beneficiary|"
      "Purchaser Details|Issued For|End Customer|Farmer Name|Vehicle Owner|Cust Name & Address|Supply To|Contact Person|Invoicing Address|Donor|Lessee|"
      "Bill To:-|Buyer's Name|Client's Name|Name of the Customer|Billed To (Party)|To, M/s|Receiver|Recipient of Service|Consumer|Consumer Name|Dealer|"
      "Retailer|Distributor|Flat Owner|Parent Name|Agent|Institution|Hospital|Firm Name|Buyer & Address|Name of Client|Party (Bill To)|Tenant Name|"
      "Invoice Party|Address of Buyer|Billed to|Invoice to|Guest|Mr./Mrs.|M/s.|Bill to Address|Student's Name|Attn|Party's Name & Address|Details of Customer|"
      "Purchased By|Rented To|Invoiced To|Sold to Party")
SUB = ("Subtotal|Sub Total|Sub-Total|Taxable Value|Taxable Amount|Total Before Tax|Amount Before Tax|Basic Amount|Total (excl. GST)|Value of Goods|Items Total|"
       "Assessable Value|Total Taxable Value|Net Value|Gross Amount|Total Value|SUB TOTAL|Amount (before tax)|Total Value of Supply|Total Excl. VAT|"
       "Total Amount Before Tax|Total Basic|Sub Total (A)|Amount excl. Tax|Total w/o Tax|Net Taxable Amount|Sub-total before tax|Total Goods Value|"
       "Net Amount Before Tax|Total Assessable Value|Bill Value before Tax|Total (Before Tax)|Taxable Total|Total Amount (Excl. Tax)|Pre-Tax Total|"
       "Amount w/o GST|Total Before GST|Goods Total|Services Total|Net of Tax|Value Before Tax|Total Taxable|Bill Subtotal|Invoice Subtotal|Net Goods|"
       "Untaxed Amount|Basic Value|Gross Value|Item Total|Total of Items|Taxable Subtotal|Total Ex Tax|Total|Total Net|Net Before Tax|Total Goods|"
       "Total Without Tax|Materials Total|Basic Total|Taxable|Taxable Amt|Before GST|Sub Amt|Work Total|Charges Total|Running Total|Fare Total|Net Taxable|"
       "Total Basic Amount|Pre-GST Amount|Amount Total|Net Total Before Tax|Sum of Items|Taxable Val|Total Sale Value|Value of Supply|Total of Goods|"
       "Taxable Turnover|Total Line Amount|Net Supply Value|Product Total|Sale Value|Total A|Total Basic Value|Actual Amount|Items Subtotal|Net of GST|"
       "Total Taxable Amount|Net Amount|Total excluding tax|Item Subtotal|Sub Total (Excl. Tax)|Net total|Gross Total|SUB-TOTAL|Bill Amt")
TOTAL = ("Total|Grand Total|Total Amount|Net Amount|Amount Payable|Net Payable|Total Due|Balance Due|Invoice Total|Final Amount|Total (INR)|Bill Amount|"
         "Total Payable|Amount to Pay|Total Invoice Value|Grand Total (Rs.)|TOTAL Rs.|Net Total|Invoice Value|Total Incl. Tax|Final Total|Total Bill|Amount Due|"
         "You Pay|GRAND TOTAL|Total Amount After Tax|Payable Amount|Total Rs|Net Bill Amount|Net Amt|Bill Total|To Pay|Gross Total|Total Amt|Net Total Amount|"
         "Grand Total Amount|Total Rupees|Total Invoice Amount|Total Net Payable|TOTAL AMOUNT PAYABLE|Nett Amount|Sum Total|Amount Chargeable|Final Payable|"
         "Invoice Amount|Total to be paid|Rounded Total|Total Payable Amount|Total Bill Amount|Amount Payable (Rs.)|Payable Total|"
         "Total Invoice Value (In figure)|Total Amount Due|G. Total|Total Price|Total Amount (INR)|Net Payable Amount|Total Charges|Please Pay|Grand Amount|"
         "Total To Pay|Net Bill|Total (incl. of taxes)|Amount Inclusive of Tax|Total Inclusive|Gross Amount Payable|Payable|Net Receivable|Invoice Amt|"
         "Total Cost|Total Including GST|Bill Value|Total with Tax|Overall Total|Total INR|Amount Receivable|Final Bill Amount|Total Invoice Amt|Full Amount|"
         "Due Amount|Outstanding|Net To Pay|All Total|G.Total|TOTAL PAYABLE (Rs)|Bill Payable|Grand Sum|Payable Now|Gross|Net Amount Payable|Total Fees|"
         "Amount Now Due|TOTAL DUE|Total After GST|Collectable Amount|Total Amount Rs|Net Invoice Value|Sum Payable|Round Total|Amount Including Tax|Grand Tot.|"
         "Total Amount to be Paid|Net Due|Final Price|You Owe|Grand Total Incl. GST|Final|Balance Payable|Net Amount to Pay|Grand Total Payable|Total Bill Value|"
         "Total Amount in INR|Net Bill Value|Amount Total (Rs)|Total Sum|Total Due Amount|Final Payment|Amount to be Collected|Cash Payable|Payment Due Amount|"
         "Total Value of Invoice|Net Balance|Total Payment|GT|Grand Value|Bill Net|Total Net Amount Payable|Net Amount (Rs)|Final Bill|Total Receivable|"
         "Amount due|TOTAL|Total Amount Payable|Net Bill Amt|Net Amount to be paid|Order Total|Total After Tax|GRAND TOTAL (INR)|Total Bill Amt|Payable Amt")
TAX = {"cgst": "CGST @ {r}%|CGST {r}%|Add: CGST {r}%|Central Tax {r}%|CGST ({r}%)|Output CGST {r}%|CGST|Central GST {r}%|C.G.S.T. {r}%|CGST@{r}%|CGST Amount ({r}%)|"
               "Add : CGST @ {r} %|CGST Tax {r}%|CGST-{r}%|Total CGST|Central Tax|CGST Amt|CGST ({r} %)|Central Tax (CGST) {r}%|Tax CGST {r}%|CGST Payable|"
               "CGST on Sales {r}%|Cent. GST {r}%|C GST {r}%|CGST Tax Amount|CGST Rate {r}%|Plus CGST {r}%|CGST Collected {r}%|(+) CGST {r}%|Add CGST @{r}%|"
               "CGST {r}.00%|CGST Value|CGST-{r}|Central GST @ {r}%|CGST Payable {r}%|CGST{r} ({r}%)|CGST @{r}%|Output CGST @ {r}%|Add : CGST|CGST Amount|C.G.S.T.",
       "sgst": "SGST @ {r}%|SGST {r}%|Add: SGST {r}%|State Tax {r}%|SGST ({r}%)|Output SGST {r}%|SGST|State GST {r}%|S.G.S.T. {r}%|SGST@{r}%|SGST Amount ({r}%)|"
               "Add : SGST @ {r} %|SGST Tax {r}%|SGST-{r}%|SGST/UTGST {r}%|State Tax|SGST Amt|SGST ({r} %)|State/UT Tax (SGST) {r}%|Tax SGST {r}%|SGST Payable|"
               "SGST on Sales {r}%|State GST @{r}|S GST {r}%|SGST Tax Amount|SGST Rate {r}%|Plus SGST {r}%|SGST Collected {r}%|(+) SGST {r}%|Add SGST @{r}%|"
               "SGST {r}.00%|SGST Value|SGST-{r}|State GST @ {r}%|SGST Payable {r}%|SGST{r} ({r}%)|SGST @{r}%|Output SGST @ {r}%|Add : SGST|SGST Amount|S.G.S.T.",
       "igst": "IGST @ {r}%|IGST {r}%|Add: IGST {r}%|Integrated Tax {r}%|IGST ({r}%)|IGST|Integrated GST {r}%|I.G.S.T. {r}%|IGST@{r}%|IGST Amount ({r}%)|"
               "Add : IGST @ {r} %|Total IGST|Integrated Tax|IGST Amt|IGST ({r} %)|Tax IGST {r}%|IGST Payable|IGST on Sales {r}%|I GST {r}%|IGST Tax Amount|"
               "IGST Rate {r}%|Plus IGST {r}%|(+) IGST {r}%|Add IGST @{r}%|IGST {r}.00%|IGST Value|IGST-{r}|Integrated GST @ {r}%|IGST{r} ({r}%)|IGST @{r}%|"
               "Output IGST @ {r}%|Add : IGST|IGST Amount|I.G.S.T.",
       "vat": "VAT @ {r}%|VAT {r}%|VAT|VAT ({r}%)|Total VAT|Add VAT at {r}%|VAT @{r}.00%|VAT Amount|VAT at {r}%|Plus VAT {r}%|Value Added Tax {r}%|VAT Payable|"
              "V.A.T. {r}%|Tax (VAT {r}%)|VAT Total|UK VAT {r}%|Standard VAT {r}%|VAT @ {r} percent|Vat Amt|VAT S {r}%|VAT Charged {r}%|(+) VAT {r}%|VAT Due|Tax {r}%|"
              "VAT Rate {r}%|Add VAT|VAT Element|Add: VAT {r}%|VAT Value|VAT {r}% Standard|VAT Amount {r}%|Total VAT @ {r}%|Total VAT {r}%|VAT 20% (Std)|VAT amount|"
              "Tax ({r}%)|VAT on Income {r}%"}
COLS = {"sno": "S.No|Sr No|#|Sl No.|SNo|Sr.|Line|S. No.|Sl.|No.|Sr|Sl|Item No|S/N|Sno|Srl|No|SN|Sr No.|Seq|Item #|Line No|Ser.|Sno.|SR|Sr.No|Item No.|Row|Sl/No|Sr#|"
               "S/No|Sl. Number|Item Sr|S No|S.No.|Sr. No|SI No.|S. No",
        "desc": "Description|Particulars|Item|Product|Details|Description of Goods|Name of Product|Item & Description|Goods / Services|Service|Items|Product Name|"
                "Item Name|Work Description|Nature of Work|Description of Services|PARTICULARS|Item Description|Material|Services|Description of Work|"
                "Particulars of Goods|Product / Service|Item Details|Work Done|Goods Description|Details of Service|Commodity|Name|Name of Item|Item / Service|"
                "Product Description|Narration|Description of Goods/Services|Task|Medicine Name|Article|Product Details|Item Desc.|Goods|Service Description|Particular|"
                "Work|Scope of Work|Treatment|Dish|Description of Product|Stock Item|Item Particulars|Job Description|Procedure|Menu Item|Charges For|Head|Purpose|"
                "Article Name|Name of Goods|Item & Specification|Parts|Part Description|Fee Head|Test Name|Medicine|Details of Goods|Product & Packing|Goods Supplied|"
                "Room Type|Works|Item Purchased|Nature of Service|Service Rendered|Subject|Food Item|Repairs|Tests|What|Product Title|Description of Item|Goods Name|"
                "Name & Description|Product Particulars|Specification|Item / Description|Dish Name|Service Name|Nature of Charges|Book Title|Drug Name|Spare Part|"
                "Product Desc|Activity|Descriptions|Details of Items|Course|Garment|Item name|DESCRIPTION|Products / Services|Description of Service|Test|Room/Service|"
                "Goods & Services|Product/Service",
        "hsn": "HSN|HSN/SAC|HSN Code|SAC|HSN No.|HSN / SAC|HSN/SAC Code|HSN Code No|HSN/ SAC|HSN CODE|HSN/SAC No|HSN-SAC|HSN/SAC/Code|SAC Code|HSN No|HSN #|HSN/SAC #|"
               "SAC No|HSN SAC|HSN CD|HSN Cd|HSN/SAC Cd.|SAC/HSN|HSN-Code|HSN / SAC Code",
        "qty": "Qty|Quantity|Qty.|QTY|Nos|Units|Pcs|No. of Units|Billed Qty|Quantity Supplied|Total Qty|No. of Items|Qnty|Qty (Nos)|Quan.|Order Qty|Sale Qty|Hours|"
               "QTY.|No of Pcs|Inv Qty|Qty Sold|Pieces|Net Qty|Qty/Nos|Quantity (Nos)|Count|Volume|Qty Ordered|Invoiced Qty|Sold Qty|Unit Qty|Units Sold|Qty in Nos|"
               "Numbers|Nos.|Qty Supplied|Quantity Sold|Qty Nos|No.|Pcs.|Qty Billed|Total Units|Hrs|Days|Persons|Ordered Qty|Q|Quantity in Nos|Qty (Units)|"
               "Quantity Billed|Qty.(Nos)|Qty Sold (Nos)|No. of Pieces|Item Qty|QTY NOS|Quantity Ordered|Pcs/Nos|Unit Sold|Hrs/Qty|Shipped|Quantity Shipped",
        "unit": "Unit|UOM|Per|Units|U.O.M|UoM|Measure|Unit of Measure|Unit Type|Pack|UQC|Unit Name|Pkg|Units of Measure|Packing|Uom|Unit/Pack|In|Measure Unit|UOM Code|"
                "Unit Desc|U/M|Pack Size|per",
        "rate": "Rate|Price|Unit Price|Rate (Rs.)|Unit Cost|Price/Unit|Rate per unit|Cost|Price Each|Rate/Unit|Basic Rate|Per Unit|RATE|Unit Rate|Price (Rs)|"
                "Selling Price|Rate (INR)|Unit Rate (Rs.)|Rate Rs.|Price per unit|Amount per unit|Net Rate|Per Item|List Price|Sale Rate|Rate / Unit|Unit Value|"
                "Price/Pc|Charges|Price (INR)|Rate/Pc|Unit Amt|Amount/Unit|Unit Charge|Each|Item Price|Item Rate|Sales Price|Cost Per Unit|Rate Per Pc|Net Price|SP|"
                "Price Per Piece|@|Tariff|Fee|Unit Rate (INR)|Rate INR|Price/Unit (Rs)|Rate Rs|MRP|Cost/Unit|Price Rs.|One Price|Unit Cost (Rs)|Base Price|Unit Net|"
                "Per Pc|P.U.|Sale Price|Charge|Rate Applied|Rs/Unit|Rate (Per Unit)|Price Rs|Net Unit Price|Selling Rate|Rate @|Unit Selling Price|Retail Price|"
                "Cost Price|Wholesale Rate|Per Unit Rate|Each (Rs)|Rs. Per Unit|Item Cost|Price/ Unit|Price/unit (Rs)|Rate/Item|Unit price|Price per item|Gross Rate",
        "gst": "GST%|GST %|Tax %|GST Rate|Tax Rate|GST|GST Rate %|Tax|GST (%)|Rate of Tax|Tax Rate (%)|IGST %|GST Slab|% GST|Tax (%)|GST Rate (%)|IGST Rate|GST in %|"
               "Tax Slab|GST@|Tax Pct|GST Per|Tax Percentage|G.S.T.%|Taxes|GST Perc.|Tax in %|GST %age|VAT/GST %|Tax @|VAT|VAT %|Tax rate",
        "amt": "Amount|Total|Amount (Rs.)|Line Total|Value|Net Amount|Taxable Value|Total (INR)|Amt|Extended Price|Total Price|Sum|AMOUNT|Amount Rs.|Taxable Amt|"
               "Total Amount|Net Value|Total Value|Total Rs.|Gross Amount|Amount (INR)|Value (Rs.)|Amount in Rs.|Total Amt|Item Total|Total Cost|Net Amt|Final Amount|"
               "Taxable|Line Amount|Subtotal|Bill Amt|Line Value|Ext. Amount|Extended Amount|Item Amount|Amount INR|Sub-Total|Value (INR)|Amount Excl. Tax|Row Total|"
               "Product Total|Amt (Rs.)|Total Charges|Bill Value|Price Total|Sum Rs.|Taxable Val.|Cost Total|Total Value (Rs)|Line Amt|Tot. Amount|Amount in INR|"
               "Gross Value|Item Value|Amount Charged|Total Net|Net Rs.|Line Price|Extension|Rupees|Cost Rs.|Total Fee|Payable|Billed Amount|Net Line Total|Tot.|"
               "Final Value|Total Rs|Net Value (Rs)|Amount Payable|Line Sum|Gross Amt|Total Price (Rs)|Taxable Value (Rs)|Total Line Value|Item Net|Amount (Rs)|"
               "Sale Amount|Goods Value|Value of Goods|Total Amount Rs.|Amt.|Net Total|Net amount|Line total|Taxable Amount|Net Amt.|Ext Price"}
FIRST = "Zarvello|Quintosh|Merrowby|Tindaluk|Brevanta|Oshkarin|Velmora|Pratikona|Suryalok|Dhanvika|Kestrelyn|Navrangi|Thornwick|Jhilmora|Ambervale|Rudrakshi|Gulmarga|Halvetti|Omkareshi|Bluefinch"
TRADE = "Traders|Textiles Pvt Ltd|Foods|Auto Parts|Dental Clinic|Caterers|Hardware Mart|Infotech LLP|Furnishings|Digital Studio|Constructions|Printing Press|& Sons|Sweets|Tours and Travels|Opticals|Dairy Farm|Motors|Coaching Classes|Chemicals Limited|Interiors|Enterprises|Agencies|Private Limited|Industries|Pharma|Electricals|Insurance Services Ltd|Security Services|Nursery|Logistics Pvt. Ltd.|Garments|Book Depot|Restaurant"
PEOPLE = "Rakesh Dhumane|Mr. Anand Kolte|Priya Venkatesan|Mrs. Sunita Rawool|Imran Shaikhani|Dr. Leela Nambisan|Gurpreet Sandhuja|Farida Contractwala|Ms. Tanvi Oberai|Joseph Dmelloni"
INDIA = "27 Maharashtra Nashik 422001|24 Gujarat Surat 395003|29 Karnataka Mysuru 570001|33 Tamil Nadu Madurai 625001|07 Delhi New Delhi 110005|08 Rajasthan Jaipur 302001|09 Uttar Pradesh Kanpur 208001|23 Madhya Pradesh Indore 452001|19 West Bengal Howrah 711101|36 Telangana Warangal 506002"
STREET = "Shop 14, Laxmi Arcade, Station Road|Plot 88, MIDC Phase 2|12/4 Ganesh Peth|Office 305, Orchid Plaza, Ring Road|Gala No. 7, Shanti Industrial Estate|Near Bus Stand, Main Bazaar|B-19, Sector 6|1st Floor, Kamal Building, M G Road|House No 221, Civil Lines|Opp. City Hospital, Tilak Road"
UK_STREET = "Unit 4 Mallard Way|22 Foundry Lane|The Old Dairy, Church Road|7 Canal Street|Suite 9, Harbour House"
UK_TOWN = "Leeds LS11 5TF|Bristol BS2 0QN|Derby DE24 8UY|Norwich NR6 6BJ|Stockport SK4 1RR"
GOODS = "LED Bulb 9W|A4 Paper 75gsm|Cement 50kg bag|Office Chair Model X2|Steel Rod 12mm|Cotton Saree|Basmati Rice 25 kg|Ceiling Fan 1200mm|Copper Wire 2.5 sqmm|PVC Pipe 4 inch|Brake Pad Set|Engine Oil 5W30|Notebook 200 pages|Wall Paint White 20L|Laptop Bag|USB Cable Type C|Plywood 18mm|Door Handle Brass|Water Bottle 1L|Sugar Loose|Printer Toner 88A|Hand Gloves|Packing Tape 48mm x 65m|Wheat Flour|School Uniform Shirt"
SERVICE = "Consultation charges|Annual maintenance contract|Website hosting|Room rent|AC servicing|Labour charges|Tuition fee|Transport charges|Event decoration|Photography - half day|Car wash and polish|Security guard deputation|Software support|Pest control treatment|Printing of brochures|Legal drafting|Catering for 50 guests|Pathology tests"
UNITS = "pcs|kg|nos|box|mtr|set|ltr|hrs|bag|pkt|NOS|PCS|Kg|dozen|roll|days"
TITLE = "TAX INVOICE|INVOICE|Tax Invoice|Invoice|BILL|CASH MEMO|Bill of Supply|GST INVOICE|Retail Invoice"
DATES = "%d/%m/%Y|%d-%m-%Y|%d-%m-%y|%d %b %Y|%d-%b-%Y|%d %B %Y|%B %d, %Y|%d.%m.%Y|%d/%m/%y"


def group(v: float, indian: bool) -> str:
    whole, part = f"{v:.2f}".split(".")
    head = whole[:-3]
    return (re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head) + "," + whole[-3:] if indian and head else f"{int(whole):,}") + "." + part


def bill(seed: int):
    """One bill: what to draw as [(x, y, text, size, bold, align)], lines, page font, and its answer key."""
    r = random.Random(seed)
    pick = lambda pool: r.choice(pool.split("|"))
    chance = lambda p: r.random() < p
    india = chance(0.8)
    out, rules = [], []
    put = lambda x, y, t, size=9, bold=False, align="l": out.append((x, y, t, size, bold, align))
    colon = r.choice([":", ":", " :", ""])
    wide = lambda t, font="helv": pymupdf.get_text_length(t, font, size) + 8          # room a label needs, so that nothing is printed over it

    # who
    def party(company):
        name = f"{pick(FIRST)} {pick(TRADE)}" if company else pick(PEOPLE)
        if not india:
            name = re.sub(r"(?:Pvt\.? Ltd\.?|Private Limited)$", "Ltd", name)
            return name, [pick(UK_STREET), pick(UK_TOWN)], None
        code, rest = pick(INDIA).split(" ", 1)
        state = next(s for s in ("Tamil Nadu", "Uttar Pradesh", "Madhya Pradesh", "West Bengal", rest.split(" ")[0]) if rest.startswith(s))
        town = rest[len(state) + 1:]
        town = r.choice([town, town.replace(" ", " - ") if town.count(" ") == 1 else town, f"{town}, {state}"])
        return name, [pick(STREET), town], gstin(r, code)
    seller, seller_at, seller_id = party(True)
    buyer, buyer_at, buyer_id = party(chance(0.7))
    while buyer.split()[0] == seller.split()[0] or buyer_at[0] == seller_at[0]:
        buyer, buyer_at, buyer_id = party(True)
    if chance(0.4) or buyer in PEOPLE:
        buyer_id = None
    if not india:
        seller_id = gb_vat(r)

    # figures
    taxed = chance(0.8)
    rate = r.choice([5, 12, 18, 28]) if india else 20
    rows, wholes = [], chance(0.35)
    goods = chance(0.7)
    for desc in r.sample((GOODS if goods else SERVICE).split("|"), r.randint(1, 7)):
        q = r.randint(1, 60) if goods else r.choice([1, 1, 1, 2, 3, 12])
        p = r.randint(5, 900) * (1 if goods else 10) if wholes else round(r.uniform(4, 2500), 2)
        rows.append(dict(desc=desc, qty=q, rate=p, amt=cent(q * p), unit=pick(UNITS) if goods else "", hsn=str(r.randint(1000, 9899)) + r.choice(["", "", "10", "1090"]) if goods else "99" + str(r.randint(7110, 9899))))
    net = cent(sum(i["amt"] for i in rows))
    adjust = []
    if chance(0.12):
        adjust.append((r.choice(["Discount", "Less: Discount", "Trade Discount"]), -cent(net * 0.05)))
    if chance(0.12):
        adjust.append((r.choice(["Freight", "Packing & Forwarding", "Delivery Charges", "Transport"]), float(r.randint(5, 60) * 10)))
    base = cent(net + sum(v for _, v in adjust))
    kinds = ([("cgst", rate / 2), ("sgst", rate / 2)] if chance(0.65) else [("igst", rate)]) if india else [("vat", rate)]
    taxes = [(k, n, cent(base * n / 100)) for k, n in kinds] if taxed else []
    total = cent(base + sum(t for *_, t in taxes))
    off = cent(round(total) - total) if india and chance(0.6) else 0
    total = cent(total + off)
    plain = wholes and not taxes and not adjust
    money = lambda v: (f"{v:.0f}" if plain and v == int(v) else (group(v, india) if commas else f"{v:.2f}"))
    commas = chance(0.75)

    # meta
    day = date(2026, r.randint(1, 11), r.randint(1, 28))
    shape = pick(DATES)
    number = r.choice([f"INV-{r.randint(100, 9999)}", f"{r.choice('ABKS')}/26-27/{r.randint(1, 999)}", f"GST/{r.randint(10, 999):04d}/26", str(r.randint(100, 99999)), f"SB-{r.randint(10, 999)}", f"26-27/{r.randint(1, 999):04d}", f"{r.choice('ABC')}{r.randint(1000, 99999)}"])
    due = day + timedelta(r.choice([7, 15, 30, 45])) if chance(0.4) else None
    po = r.choice([f"PO-{r.randint(1000, 99999)}", f"45{r.randint(10 ** 7, 10 ** 8 - 1)}", f"PO/{r.randint(100, 999)}/26"]) if chance(0.25) else None
    meta = [(r.choice([t for t in NO.split("|") if len(t) < 20]), number), (pick(DATE), day.strftime(shape))] + ([(pick(DUE), due.strftime(shape))] if due else []) + ([(pick(PO), po)] if po else [])
    if chance(0.2):
        meta.append((r.choice(["Vehicle No", "Transport", "Salesman", "Mode of Payment", "E-Way Bill No"]), r.choice(["By Road", "Counter 2", "Self", "Cash", "NEFT"])))

    # the page: letterhead
    size = r.choice([8, 9, 9, 10])
    step = size + r.choice([3, 4, 5])
    left, right = 40, 555
    where = r.choice(["l", "l", "c", "r"])
    x = {"l": left, "c": 297, "r": right}[where]
    title, title_first = pick(TITLE), chance(0.4)
    y = 40
    if title_first:
        put(297, y, title, size + 3, True, "c")
        y += step + 8
    put(x, y, seller, size + r.choice([1, 4, 8]), chance(0.8), where)
    y += step + 4
    one_line = chance(0.4)
    for t in [", ".join(seller_at)] if one_line else seller_at:
        put(x, y, t, size, False, where)
        y += step
    id_label = r.choice(["GSTIN", "GSTIN/UIN", "GST No.", "GSTIN No", "GST"]) if india else r.choice(["VAT No", "VAT Reg No", "VAT Number"])
    put(x, y, f"{id_label}: {seller_id}", size, False, where)
    y += step
    if chance(0.5):
        put(x, y, r.choice(["Phone: 020-5550 1234", "Mob: 99000 00000", "Email: accounts@example.com", "Tel: 01632 960123"]), size, False, where)
        y += step
    if not title_first:
        y += 6
        put(297, y, title, size + 3, True, "c")
        y += step + 6
    y += 8

    # customer and meta: side by side or one above the other
    def customer(x, y):
        label, style = pick(TO), r.choice(["above", "same", "beside"])
        if label in ("Details of Receiver (Billed to)", "Billing Address", "Customer Details", "Bill & Ship To", "Bill To Party"):
            style = "above"
        if label == "M/s":
            put(x, y, f"M/s {buyer}" if style != "above" else f"M/s. {buyer}", size)
            inner = x
        elif style == "above":
            put(x, y, label + colon, size, chance(0.5))
            y += step
            put(x, y, buyer, size, chance(0.4))
            inner = x
        elif style == "same":
            put(x, y, f"{label}{colon.strip() or ':'} {buyer}", size)
            inner = x
        else:
            inner = x + max(95, wide(label + colon))
            put(x, y, label + colon, size)
            put(inner, y, buyer, size)
        for t in [", ".join(buyer_at)] if chance(0.3) and style != "beside" and len(", ".join(buyer_at)) < 55 else buyer_at:
            y += step
            put(inner, y, t, size)
        if buyer_id:
            y += step
            put(inner, y, f"{r.choice(['GSTIN', 'GST No', 'GSTIN/UIN'])}: {buyer_id}", size)
        return y + step

    def details(x, y, width):
        style = r.choice(["same", "beside", "colon", "row"]) if width > 300 else r.choice(["same", "beside", "colon"])
        if style == "row":
            for n, (k, v) in enumerate(meta):
                put(x + n * width / len(meta), y, k, size - 1, True)
                put(x + n * width / len(meta), y + step, v, size)
            return y + 2 * step
        for k, v in meta:
            if style == "same":
                put(x, y, f"{k}{colon.strip() or ':'} {v}", size)
            else:
                put(x, y, k + (colon if style == "beside" else ""), size)
                put(x + max(100, *(wide(k + colon) for k, _ in meta)), y, (": " if style == "colon" else "") + v, size)
            y += step
        return y

    arrangement = r.choice(["cust-meta", "cust-meta", "meta-cust", "stack", "stack-meta"])
    if arrangement == "cust-meta":
        y = max(customer(left, y), details(350, y, 200))
    elif arrangement == "meta-cust":
        y = max(details(left, y, 200), customer(320, y))
    elif arrangement == "stack":
        y = details(left, customer(left, y) + 6, 500)
    else:
        y = customer(left, details(left, y, 500) + 6)
    y += 14

    # the table
    cols = [c for c in ("sno", "desc", "hsn", "qty", "unit", "rate", "gst", "amt") if c in ("desc", "qty", "rate", "amt") or chance({"sno": 0.7, "hsn": 0.5 * india, "unit": 0.35 * goods, "gst": 0.3 * bool(taxes)}[c])]
    if chance(0.15):
        cols[cols.index("qty")], cols[cols.index("rate")] = "rate", "qty"
    in_cell = goods and "unit" not in cols and chance(0.4)
    width = dict(sno=28, hsn=58, qty=58, unit=44, rate=72, gst=44, amt=84)
    width["desc"] = right - left - sum(width[c] for c in cols if c != "desc")
    edge, at = {}, left
    for c in cols:
        edge[c] = (at, at + width[c])
        at += width[c]
    fits = lambda c: r.choice([t for t in COLS[c].split("|") if pymupdf.get_text_length(t, "hebo", size) < width[c] - 5 and (india or "Rs" not in t and "INR" not in t)] or [min(COLS[c].split("|"), key=len)])
    names = {c: fits(c) for c in cols}
    while names.get("unit") in (names["qty"], names["rate"]) or names["rate"] == names["amt"]:
        names |= {"rate": fits("rate"), "unit": fits("unit")}
    grid = r.choice(["none", "across", "full"])
    numbers_left = chance(0.1)
    def cell(c, y, t, bold=False):
        a, b = edge[c]
        put(a + 4 if c in ("sno", "desc", "hsn", "unit") or numbers_left else b - 4, y, t, size, bold, "l" if c in ("sno", "desc", "hsn", "unit") or numbers_left else "r")
    top = y - step + 2
    for c in cols:
        cell(c, y, names[c], True)
    levels = [top, y + 4]
    dotted = chance(0.2)
    for n, i in enumerate(rows, 1):
        y += step + 3
        for c in cols:
            v = {"sno": f"{n}." if dotted else str(n), "qty": f"{i['qty']} {i['unit']}" if in_cell else str(i["qty"]), "rate": money(i["rate"]), "amt": money(i["amt"]), "gst": f"{rate}%"}.get(c, i.get(c))
            cell(c, y, v)
        levels.append(y + 4)
    if grid != "none":
        rules += [(left, l, right, l) for l in levels]
    if grid == "full":
        rules += [(x0, top, x0, levels[-1]) for x0, _ in edge.values()] + [(right, top, right, levels[-1])]
    y += step + 8

    # totals
    lines = []
    printed_base = bool(taxes or adjust)
    if printed_base:
        lines.append((pick(SUB), net))
        lines += adjust
        if adjust and chance(0.6) and taxes:
            lines.append((r.choice(["Taxable Value", "Taxable Amount", "Total Taxable Value"]), base))
        elif adjust:
            printed_base = False
    lines += [(pick(TAX[k]).format(r=f"{n:g}"), t) for k, n, t in taxes]
    if off:
        lines.append((r.choice(["Round Off", "Rounding", "Rounded Off", "R/O", "Round off (+/-)"]), off))
    label = pick(TOTAL)
    while label in (l for l, _ in lines) or not india and re.search("Rs|INR", label):
        label = pick(TOTAL)
    lines.append((label, total))
    advance = chance(0.08)
    label_x, label_align = (min(400, 480 - wide(max((k for k, _ in lines), key=len) + colon, "hebo")), "l") if chance(0.6) else (470, "r")
    for n, (k, v) in enumerate(lines):
        last = n == len(lines) - 1
        put(label_x, y, k + colon, size, last, label_align)
        put(right - 4, y, r.choice(["Rs. ", ""]) * (last and india) + ("£" * (not india and last) + money(v) if v >= 0 else f"-{money(-v)}"), size, last, "r")
        y += step + 2
    if advance:
        put(label_x, y, "Advance Paid", size, False, label_align)
        put(right - 4, y, money(cent(total / 2)), size, False, "r")
        y += step + 2
    if india and chance(0.5):
        put(left, y, r.choice(["Amount in words: ", "In Words: ", "", "Rupees in words: "]) + f"Rupees {words(int(total))} Only", size)
        y += step
    y += 10
    account = str(r.randint(10 ** 10, 10 ** 13)) if india else str(r.randint(10 ** 7, 10 ** 8 - 1))
    banked = chance(0.6)
    if banked:
        bank = r.choice([["Bank Details"], []]) + [f"Bank{colon.strip() or ':'} Sample Bank", f"{r.choice(['A/c No', 'Account No.', 'Account Number', 'A/C No.', 'Current A/c'])}{colon.strip() or ':'} {account}", "IFSC: TEST0001234" if india else "Sort Code: 12-34-56"]
        for t in bank:
            put(left, y, t, size)
            y += step
    if chance(0.5):
        put(left, y, r.choice(["Goods once sold will not be taken back.", "Subject to local jurisdiction only.", "Thank you for your business!", "E. & O. E."]), size)
        y += step
    if chance(0.6):
        put(right, y, f"For {seller}", size, False, "r")
        put(right, y + 3 * step, r.choice(["Authorised Signatory", "Proprietor", "Manager"]), size, False, "r")
    put(297, 825, "SPECIMEN - FICTIONAL TEST DATA", 7, False, "c")

    header = dict(invoice_number=number, invoice_date=day.isoformat(), due_date=due and due.isoformat(), po_number=po, vendor_name=seller, vendor_address=", ".join(seller_at), vendor_tax_id=seller_id, customer_name=re.sub(r"^(?:Mr|Mrs|Ms)\. ", "", buyer),
                  customer_address=", ".join(buyer_at), total_amount=total, tax_amount=cent(sum(t for *_, t in taxes)), currency="INR" if india else "GBP", vendor_account_no=account if banked else None)
    if printed_base or not (taxes or adjust):
        header["subtotal"] = base
    if india:
        header |= {"vendor_gstin": seller_id, "buyer_gstin": buyer_id} | {f"{k}_amount": t for k, _, t in taxes}
    items = [dict(description=i["desc"], quantity=i["qty"], unit_price=i["rate"], amount=i["amt"], hsn_code=i["hsn"] if "hsn" in cols else None, unit=i["unit"] if in_cell or "unit" in cols else None) for i in rows]
    return out, rules, r.choice(["helv", "helv", "tiro", "cour"]) if size < 9 else r.choice(["helv", "tiro"]), {"header": header, "items": items}


def draw(path: Path, out, rules, font):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    heavy = {"helv": "hebo", "tiro": "tibo", "cour": "cobo"}[font]
    for x, y, t, size, bold, align in out:
        f = heavy if bold else font
        w = pymupdf.get_text_length(t, f, size)
        page.insert_text((x - {"l": 0, "c": w / 2, "r": w}[align], y), t, fontname=f, fontsize=size)
    for a in rules:
        page.draw_line(a[:2], a[2:], width=0.5)
    doc.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("count", nargs="?", type=int, default=200)
    ap.add_argument("seed", nargs="?", type=int, default=1)
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--keep", type=Path)
    a = ap.parse_args()
    fields, perfect, silent, good = collections.defaultdict(list), 0, [], []
    with tempfile.TemporaryDirectory() as tmp:
        folder = a.keep or Path(tmp)
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(a.count):
            seed = a.seed * 100000 + n
            *drawing, truth = bill(seed)
            path = folder / f"{seed}.pdf"
            draw(path, *drawing)
            result, _ = process(path, "eval", path.name, "vision")
            rows = score(truth, result)
            missed = [x for x in rows if not x[1]]
            good += [x[1] for x in rows]
            perfect += not missed
            for name, ok, *_ in rows:
                fields[name].append(ok)
            if missed and result["status"] == "completed":
                silent.append(seed)
            if a.v and missed:
                print(seed, result["status"])
                for name, _, want, got in missed:
                    print(f"      {name}: wanted {want!r}, got {got!r}")
    print(f"\n{a.count} bills: {100 * sum(good) / len(good):.2f}% of {len(good)} fields right, {perfect} bills without a mistake, {len(silent)} wrong but marked completed")
    print("weakest:", ", ".join(f"{k} {100 * sum(v) / len(v):.1f}%" for k, v in sorted(fields.items(), key=lambda t: sum(t[1]) / len(t[1]))[:12]))


if __name__ == "__main__":
    main()
