"""Writes made-up printed Hindi and mixed invoices with their answer keys, as text PDFs and as scans.

usage: python -m eval.make_hindi FOLDER     then: python -m eval.run FOLDER --only generated -v
They are cleaner than real scans, so eval.run reports them as their own group.
"""
import json
import sys
from pathlib import Path

import pymupdf

from .run import TRUTH

BILLS = {
    "hindi": dict(
        head="श्री गणेश ट्रेडर्स", place="गांधी रोड, पुणे 411001", title="बिल", labels=("बिल नं.", "दिनांक", "ग्राहक का नाम"),
        cols=("क्र.", "विवरण", "मात्रा", "दर", "राशि"), foot="कुल राशि", buyer="राम किराना स्टोर", number="GT/2041", date=("15/08/2026", "2026-08-15"),
        rows=[("अगरबत्ती", 10, 25), ("साबुन", 12, 40), ("चाय पत्ती", 5, 220)]),
    "mixed": dict(
        head="Shree Krishna Stationery", place="स्टेशन रोड, नागपुर 440001", title="INVOICE / बीजक", labels=("Invoice No.", "दिनांक / Date", "Bill To"),
        cols=("No", "विवरण / Description", "Qty", "दर / Rate", "राशि / Amount"), foot="कुल / Total", buyer="Sai Medical Stores", number="SK-778", date=("03/11/2026", "2026-11-03"),
        rows=[("पेपर रिम A4", 6, 310), ("Ball Pen नीला", 50, 8), ("फाइल फोल्डर", 20, 15.5), ("Stapler", 2, 145)]),
}


def main(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    TRUTH.mkdir(exist_ok=True)
    for name, b in BILLS.items():
        total = sum(q * r for _, q, r in b["rows"])
        cell = "<td style='border:1px solid black;padding:5px'>{}</td>".format
        table = "".join("<tr>" + "".join(map(cell, r)) + "</tr>" for r in [b["cols"], *[(i, d, q, f"{r:.2f}", f"{q * r:.2f}") for i, (d, q, r) in enumerate(b["rows"], 1)]])
        html = (f"<div style='font-family:sans-serif;font-size:12px'><h1 style='text-align:center'>{b['head']}</h1><p style='text-align:center'>{b['place']}</p>"
                f"<h2>{b['title']}</h2><p>{b['labels'][0]}: {b['number']}</p><p>{b['labels'][1]}: {b['date'][0]}</p><p>{b['labels'][2]}: {b['buyer']}</p>"
                f"<table style='width:100%;border-collapse:collapse'>{table}</table><p style='text-align:right'><b>{b['foot']}: ₹ {total:.2f}</b></p></div>")
        doc = pymupdf.open()
        doc.new_page().insert_htmlbox(pymupdf.Rect(50, 50, 545, 780), html)
        doc.save(folder / f"generated-{name}-text.pdf")
        scan = pymupdf.open()
        scan.new_page().insert_image(scan[0].rect, pixmap=doc[0].get_pixmap(dpi=150, colorspace=pymupdf.csGRAY))
        scan.save(folder / f"generated-{name}-scan.pdf")
        key = dict(lang="hi", header=dict(invoice_number=b["number"], invoice_date=b["date"][1], vendor_name=b["head"], customer_name=b["buyer"], customer_address=None, vendor_address=b["place"], document_type="INVOICE", currency="INR", total_amount=total),
                   items=[dict(description=d, quantity=q, unit_price=r, amount=q * r) for d, q, r in b["rows"]])
        for kind in ("text", "scan"):
            (TRUTH / f"generated-{name}-{kind}.json").write_text(json.dumps(dict(kind=f"generated {kind}", **key), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
