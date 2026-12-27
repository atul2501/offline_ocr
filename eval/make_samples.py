"""Writes 40 made-up invoices with their answer keys: 20 as large companies send them, 20 as a tea stall or a garage writes them.

usage: python -m eval.make_samples FOLDER [TEXT]     then: python -m eval.run FOLDER --only sample -v
TEXT limits it to file names containing it. Needs Google Chrome (path in CHROME) to print the pages, and the fonts of macOS.
Handwriting is a handwriting font with every letter moved a little, then photographed: easier to read than real handwriting.
"""
import html
import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from app.values import gstin_ok, iban_ok, uk_vat_ok

from .run import TRUTH
from .sample_data import NON_PROFESSIONAL, PROFESSIONAL

CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
MARK = "SPECIMEN - FICTIONAL TEST DATA - NOT A VALID INVOICE"
esc = lambda t: html.escape(str(t))
cent = lambda v: round(v + (1e-9 if v >= 0 else -1e-9), 2)


# ------------------------------------------------------------------ made-up numbers with valid check digits
def gstin(rng, state, kind="C"):
    pick = lambda n: "".join(rng.choice("BCDFGHJKLMNPQRSTVWXYZ") for _ in range(n))
    head = f"{state}{pick(3)}{kind}{pick(1)}{rng.randrange(1000, 9999)}{pick(1)}1Z"
    return next(head + c for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" if gstin_ok(head + c))


def gb_vat(rng):
    return next(f"GB{n}" for n in iter(lambda: rng.randrange(100000000, 999999999), 0) if uk_vat_ok(str(n)))


def iban(rng, country, length):
    body = "TEST" * (country == "GB") + "".join(str(rng.randrange(10)) for _ in range(length - 4 - 4 * (country == "GB")))
    text = next(t for n in range(2, 99) if iban_ok(t := f"{country}{n:02d}{body}"))
    return " ".join(text[i:i + 4] for i in range(0, length, 4))


def words(n):
    """12345 -> Twelve Thousand Three Hundred Forty Five, counted the Indian way."""
    small = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen").split()
    tens = "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()
    for size, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        if n >= size:
            return f"{words(n // size)} {name}" + (f" {words(n % size)}" if n % size else "")
    return small[n] if n < 20 else tens[n // 10 - 2] + (f" {small[n % 10]}" if n % 10 else "")


# ------------------------------------------------------------------ one invoice: figures, texts, key
class Bill:
    def __init__(self, d):
        self.__dict__ |= dict(kind="digital", lang="en", currency="INR", style="en", dates="%d/%m/%Y", tax=(), discount=0, charges=(), buyer=None, due=None, po=None, unit=True,
                              color="#1f3a5f", font="Helvetica Neue", labels={}, cols="sno desc code qty rate amt", title="INVOICE", notes=(), effect="scan", paper="#fdfcf6",
                              hand="Bradley Hand", ink="#1d2f86", size=17, digits=None, paid=0, tagline="", bank=True, sign="", ship=None, extra=()) | d
        self.rng = rng = random.Random(self.id)
        L = dict(no="Invoice No.", date="Invoice Date", due="Due Date", po="PO Number", to="Bill To", sub="Sub Total", total="Total", desc="Description", code="HSN/SAC", qty="Qty", rate="Rate",
                 amt="Amount", taxp="GST %", sno="#", unit="Unit", when="Date", tid="GSTIN", batch="Batch")
        self.L = L | self.labels
        self.rows = []
        for n, i in enumerate(self.items, 1):
            i = dict(zip(("desc", "code", "qty", "unit", "rate", "tax"), i)) | (i[6] if len(i) > 6 else {})
            self.rows.append(i | dict(sno=n, amt=cent(i["qty"] * i["rate"]), tax=i.get("tax") if i.get("tax") is not None else sum(r for _, r in self.tax)))
        lines = cent(sum(r["amt"] for r in self.rows))
        extra = sum(v for _, v in self.charges)
        self.net = cent(lines - self.discount + extra)
        # Tax per rate on the discounted value, split over the printed names (CGST and SGST, or one of its own).
        self.taxes, share = [], (self.net / lines)
        for rate in sorted({r["tax"] for r in self.rows if r["tax"]}):
            base = sum(r["amt"] for r in self.rows if r["tax"] == rate) * share
            self.taxes += [(f"{name} @ {rate / len(self.tax):g}%", cent(base * rate / len(self.tax) / 100)) for name, _ in self.tax]
        self.tax_sum = cent(sum(v for _, v in self.taxes))
        total = cent(self.net + self.tax_sum)
        self.total = float(round(total)) if self.currency == "INR" else total
        self.off = cent(self.total - total)
        self.sums = [(self.L["sub"], lines)] if self.taxes or self.discount or self.charges else []
        self.sums += [("Less: Discount", -self.discount)] * bool(self.discount) + list(self.charges)
        self.sums += [(self.L.get("net", "Taxable Value"), self.net)] * bool((self.discount or self.charges) and self.taxes)
        self.sums += self.taxes + [("Round Off", self.off)] * bool(self.off)
        state = self.vendor.get("state"), (self.buyer or {}).get("state")
        self.vid = gstin(rng, state[0], self.vendor.get("pan", "C")) if state[0] else gb_vat(rng) if self.vendor.get("id") == "GB" else self.vendor.get("id")
        self.bid = gstin(rng, state[1]) if state[1] else (self.buyer or {}).get("id")
        self.iban = iban(rng, *self.vendor["iban"]) if self.vendor.get("iban") else None

    def money(self, v, sign=False):
        text = f"{abs(v):,.{2 if v == round(v, 2) else 3}f}"
        if self.style == "in" and abs(v) >= 1000:
            whole, part = f"{abs(v):.2f}".split(".")
            head, tail = whole[:-3], whole[-3:]
            text = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1] + [tail]) + "." + part
        elif self.style == "de":
            text = text.translate(str.maketrans(",.", ".,"))
        elif self.style == "fr":
            text = text.replace(",", " ").replace(".", ",")
        elif self.style == "plain":
            text = f"{abs(v):g}" if v == int(v) else f"{abs(v):.2f}"
        symbol = {"INR": "₹ ", "GBP": "£", "EUR": "€ ", "USD": "$", "AED": "AED ", "CAD": "CA$", "SGD": "S$"}[self.currency] if sign else ""
        return self.dev(("-" if v < 0 else "") + symbol + text)

    def dev(self, text):
        return str(text).translate(str.maketrans("0123456789", "०१२३४५६७८९")) if self.digits == "hi" else str(text)

    def day(self, iso):
        return self.dev(date.fromisoformat(iso).strftime(self.dates)) if iso else ""

    def cell(self, r, k):
        if k in ("rate", "amt"):
            return self.money(r[k])
        if k == "qty":
            return self.dev(f"{r['qty']:,g}" if self.style != "de" else f"{r['qty']:g}") + (f" {r['unit']}" if r["unit"] and self.unit else "")
        if k == "taxp":
            return f"{r['tax']:g}%"
        return self.dev(r["sno"]) if k == "sno" else self.day(r["when"]) if k == "when" else r.get(k) or ""

    def key(self):
        b, v = self.buyer or {}, self.vendor
        join = lambda a: ", ".join(a) if a else None
        head = dict(invoice_number=self.no or None, invoice_date=self.date, due_date=self.due, vendor_name=v["name"], vendor_address=join(v.get("addr")), customer_name=b.get("name"),
                    customer_address=join(b.get("addr")), po_number=self.po, currency=self.currency, total_amount=self.total)
        if self.taxes or self.discount or self.charges:
            head |= dict(subtotal=self.net, tax_amount=self.tax_sum)
        if self.vid:
            head["vendor_tax_id"] = self.vid
        if self.bid and b.get("state"):
            head["buyer_gstin"] = self.bid
        if self.type:
            head["document_type"] = self.type
        items = [dict(description=r["desc"], hsn_code=r["code"] if "code" in self.cols.split() and "HSN" in self.L["code"] else None, quantity=r["qty"], unit_price=r["rate"], amount=r["amt"]) for r in self.rows]
        return dict(kind=f"sample {self.kind}", lang=self.lang, checked="generated from the same data as the page", header=head, items=items)


# ------------------------------------------------------------------ building blocks
def logo(b):
    c, k = b.color, b.rng.randrange(5)
    shape = ["<circle cx='20' cy='20' r='18' fill='{c}'/><path d='M8 24 Q20 6 32 24' stroke='white' stroke-width='4' fill='none'/>", "<path d='M20 2 L38 34 L2 34 Z' fill='{c}'/><path d='M20 16 L28 31 L12 31 Z' fill='white'/>",
             "<rect x='2' y='2' width='16' height='36' fill='{c}'/><rect x='22' y='14' width='16' height='24' fill='{c}' opacity='.55'/>", "<path d='M20 2 L36 11 V29 L20 38 L4 29 V11 Z' fill='{c}'/><circle cx='20' cy='20' r='7' fill='white'/>",
             "<path d='M3 37 L15 3 H25 L13 37 Z' fill='{c}'/><path d='M21 37 L33 3 H39 L27 37 Z' fill='{c}' opacity='.5'/>"][k]
    return f"<svg width='46' height='46' viewBox='0 0 40 40'>{shape.replace('{c}', c)}</svg>"


def table(b, cls="", hand=None, blank=0):
    cols, put = b.cols.split(), hand or (lambda t, **k: esc(t))
    align = lambda k: "l" if k in ("desc", "when", "batch", "code") else "c" if k in ("sno", "taxp", "unit") else "r"
    head = "".join(f"<th class={align(k)}>{esc(b.L[k])}</th>" for k in cols)
    body = "".join("<tr>" + "".join(f"<td class={align(k)}>{put(b.cell(r, k))}</td>" for k in cols) + "</tr>" for r in b.rows)
    body += ("<tr>" + "<td>&nbsp;</td>" * len(cols) + "</tr>") * blank
    return f"<table class='items {cls}'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def sums(b, last="grand"):
    rows = "".join(f"<tr><td>{esc(k)}</td><td class=r>{b.money(v)}</td></tr>" for k, v in b.sums)
    return f"<table class=sums>{rows}<tr class={last}><td>{esc(b.L['total'])}</td><td class=r>{b.money(b.total, True)}</td></tr></table>"


def party(b, who, label=None, tid=True):
    p = getattr(b, who) or {}
    ids = b.vid if who == "vendor" else b.bid if who == "buyer" else None
    lines = [f"<div class=lab>{esc(label)}</div>"] * bool(label) + [f"<b>{esc(p.get('name', ''))}</b>"] + [esc(a) for a in p.get("addr", [])] + [f"{b.L['tid']}: {ids}"] * bool(ids and tid)
    return "<br>".join(lines).replace("</div><br>", "</div>")


def meta(b, row="<tr><td class=lab>{}</td><td class=r><b>{}</b></td></tr>", lab=esc):
    pairs = [(b.L["no"], b.no), (b.L["date"], b.day(b.date)), *([(b.L["due"], b.day(b.due))] if b.due else []), *([(b.L["po"], b.po)] if b.po else []), *b.extra]
    return "".join(row.format(lab(k), esc(v)) for k, v in pairs)


def bank(b):
    if not b.bank:
        return ""
    name, code = b.vendor["name"], b.rng.randrange(10 ** 9, 10 ** 10)
    if b.iban:
        return f"<b>Payment details</b><br>Account name: {esc(name)}<br>IBAN: {b.iban}<br>BIC: TESTXX2A"
    return f"<b>Bank Details</b><br>A/c Name: {esc(name)}<br>Bank: Sample Bank (fictional)<br>A/c No: {code}<br>" + ("IFSC: TEST0000001" if b.currency == "INR" else "SWIFT: TESTUS2A")


def in_words(b):
    return f"Rupees {words(int(b.total))} Only" if b.currency == "INR" else ""


def notes(b):
    return "".join(f"<p>{esc(n)}</p>" for n in b.notes)


BASE = """@page{size:A4;margin:0}*{box-sizing:border-box;-webkit-print-color-adjust:exact}body{margin:0;font:12px/1.5 '%(font)s',Helvetica,sans-serif;color:#222}
.page{padding:44px 48px 60px;position:relative;min-height:1120px}.r{text-align:right}.l{text-align:left}.c{text-align:center}.lab{color:#777;font-size:10.5px}table{border-collapse:collapse}
.items{width:100%%;margin:22px 0 14px}.items th{padding:8px 7px;font-size:11px}.items td{padding:7px;vertical-align:top}.sums{margin-left:auto;min-width:270px}.sums td{padding:4px 7px}
.flex{display:flex;justify-content:space-between;gap:26px}.mark{position:absolute;bottom:20px;left:0;right:0;text-align:center;font-size:8px;color:#999}.items tr{break-inside:avoid}thead{display:table-header-group}"""
page = lambda b, css, body, cls="page": (f"<!doctype html><meta charset=utf-8><style>{BASE % {'font': b.font}}{css.replace('COLOR', b.color)}</style><div class='{cls}'>{body}<div class=mark>{MARK}</div></div>")


# ------------------------------------------------------------------ layouts of large companies
def band(b):
    return page(b, """.top{background:COLOR;color:#fff;margin:-44px -48px 30px;padding:34px 48px;display:flex;justify-content:space-between}.top h1{margin:0;font-size:25px}.top h2{margin:0;font-size:27px;font-weight:300;letter-spacing:2px}
        .items th{background:COLOR;color:#fff}.items tbody tr:nth-child(even){background:#f3f5f8}.grand td{background:COLOR;color:#fff;font-weight:700;font-size:15px;padding:9px 7px}.meta td{padding:2px 0 2px 26px}""",
        f"<div class=top><div><h1>{esc(b.vendor['name'])}</h1>{esc(', '.join(b.vendor['addr']))}<br>{b.L['tid']}: {b.vid}</div><h2>{b.title}</h2></div><div class=flex><div>{party(b, 'buyer', b.L['to'])}</div><table class=meta>{meta(b)}</table></div>"
        f"{table(b)}<div class=flex><div style='padding-top:14px'>{esc(in_words(b))}</div>{sums(b)}</div><div class=flex style='margin-top:36px'><div>{bank(b)}</div><div class=r>For {esc(b.vendor['name'])}<br><br><br>Authorised Signatory</div></div>{notes(b)}")


def boxed(b):
    cell = "<td><div class=lab>{}</div><b>{}</b></td>"
    return page(b, """.g,.items{width:100%;border:1px solid #444}.g td,.items td,.items th{border:1px solid #444;padding:6px 8px;vertical-align:top}.items{margin:0}.items th{background:#e8e8e8}.g{margin-top:-1px}h1{font-size:20px;margin:0;color:COLOR}
        .sums{min-width:300px}.sums td{border:1px solid #444}.grand td{font-weight:700;background:#e8e8e8}""",
        f"<div class=flex style='align-items:center;margin-bottom:12px'><div class=flex style='gap:12px'>{logo(b)}<div><h1>{esc(b.vendor['name'])}</h1>{esc(', '.join(b.vendor['addr']))}</div></div><div style='font-size:19px;font-weight:700'>{b.title}</div></div>"
        f"<table class=g><tr>{meta(b, cell)}</tr></table><table class=g><tr><td width=50%>{party(b, 'buyer', b.L['to'])}</td><td>{party(b, 'ship', 'Deliver To') if b.ship else notes(b) or '&nbsp;'}</td></tr></table>{table(b)}{sums(b)}"
        f"<table class=g style='margin-top:18px'><tr><td width=60%>{bank(b)}</td><td>{b.L['tid']}: {b.vid}<br>Registered office as above.<br>Page 1 of 1</td></tr></table>")


def minimal(b):
    return page(b, """.page{padding:62px 62px}h1{font-size:17px;margin:0}.big{font-size:38px;font-weight:300;color:COLOR;margin:28px 0 4px}.items th{border-bottom:1.5px solid #222;color:#777;font-weight:500}.items td{border-bottom:1px solid #e6e6e6;padding:11px 7px}
        .grand td{border-top:1.5px solid #222;font-weight:700}.meta td{padding:2px 0 2px 22px}""",
        f"<div class=flex><div>{logo(b)}</div><div class=r><h1>{esc(b.vendor['name'])}</h1>{'<br>'.join(map(esc, b.vendor['addr']))}<br>{b.L['tid']}: {b.vid}</div></div><div class=big>{b.title.title()}</div>"
        f"<div class=flex style='margin-top:22px'><div>{party(b, 'buyer', b.L['to'])}</div><table class=meta>{meta(b)}</table></div>{table(b)}{sums(b)}<div style='margin-top:54px;color:#555'>{bank(b)}{notes(b)}</div>")


def tri(b):
    return page(b, """h1{margin:0;color:COLOR;font-size:26px}.box{flex:1;border-top:3px solid COLOR;padding-top:8px}.items th{border-top:1px solid COLOR;border-bottom:1px solid COLOR;color:COLOR}.items td{border-bottom:1px dotted #bbb}.grand td{font-weight:700;font-size:15px;border-top:2px solid COLOR}
        .strip{display:flex;margin:20px 0;gap:10px}.strip div{flex:1;font-size:11px}""",
        f"<div class=flex><div class=flex style='gap:12px'>{logo(b)}<div><h1>{esc(b.vendor['name'].split()[0].upper())}</h1><span class=lab>{esc(b.tagline)}</span></div></div><div style='font-size:20px'>{b.title}</div></div><div class=strip>{meta(b, '<div><span class=lab>{}</span><br><b>{}</b></div>')}</div>"
        f"<div class=flex><div class=box>{party(b, 'vendor', 'Supplier')}</div><div class=box>{party(b, 'buyer', b.L['to'])}</div><div class=box>{party(b, 'ship', 'Ship To')}</div></div>{table(b)}<div class=flex><div style='max-width:270px'>{esc(in_words(b))}{notes(b)}</div>{sums(b)}</div><div style='margin-top:36px'>{bank(b)}</div>")


def sidebar(b):
    return page(b, """.page{display:flex;padding:0;gap:0}.side{width:205px;background:COLOR;color:#fff;padding:44px 20px;min-height:1120px}.side .lab{color:#ffffffaa;margin-top:14px}.main{flex:1;padding:44px 40px}.items th{color:COLOR;border-bottom:2px solid COLOR}.items td{border-bottom:1px solid #eee}.grand td{font-weight:700;font-size:16px;color:COLOR}""",
        f"<div class=side><div style='font-size:19px;font-weight:700;line-height:1.2'>{esc(b.vendor['name'])}</div><div style='margin-top:12px;font-size:11px'>{'<br>'.join(map(esc, b.vendor['addr']))}<br>{b.L['tid']}: {b.vid}</div>{meta(b, '<div class=lab>{}</div><b>{}</b>')}<div style='margin-top:44px;font-size:10px'>{bank(b)}</div></div>"
        f"<div class=main><div style='font-size:30px;font-weight:700;margin-bottom:26px'>{b.title.title()}</div>{party(b, 'buyer', b.L['to'])}{table(b)}{sums(b)}<div style='margin-top:30px'>{notes(b)}</div></div>")


def letter(b):
    return page(b, """h1{font-size:28px;font-weight:400;letter-spacing:3px;margin:0;color:COLOR}.head{text-align:center;border-bottom:1px solid #999;padding-bottom:16px;margin-bottom:24px}.items th{border-top:1px solid #333;border-bottom:1px solid #333;font-weight:400;font-style:italic}.grand td{border-top:1px solid #333;border-bottom:3px double #333;font-weight:700}.meta td{padding:1px 0 1px 22px}""",
        f"<div class=head><h1>{esc(b.vendor['name'])}</h1>{esc(' · '.join(b.vendor['addr']))}<br>{b.L['tid']} {b.vid}</div><div class=flex><div>{party(b, 'buyer', b.L['to'])}</div><table class=meta>{meta(b)}</table></div><h3 style='font-weight:400;text-align:center;letter-spacing:4px'>{b.title}</h3>"
        f"{notes(b)}{table(b)}{sums(b)}<div style='margin-top:44px'>{bank(b)}</div><div class=r style='margin-top:26px'>For {esc(b.vendor['name'])}</div>")


def tally(b):
    pairs = [(b.L["no"], b.no), (b.L["date"], b.day(b.date)), ("Delivery Note", f"DN-{b.rng.randrange(100, 999)}"), (b.L["due"], b.day(b.due) or "-"), (b.L["po"], b.po or "-"), ("Dispatched through", "Road")]
    grid = "".join("<tr>" + "".join(f"<td><div class=lab>{esc(k)}</div><b>{esc(v)}</b></td>" for k, v in pairs[i:i + 2]) + "</tr>" for i in (0, 2, 4))
    return page(b, """.f{border:1px solid #333}.f table{width:100%}.t td{border:1px solid #333;padding:5px 7px;vertical-align:top}.items{margin:0}.items th,.items td{border-left:1px solid #333;border-right:1px solid #333;padding:5px 7px}.items th{border-bottom:1px solid #333;border-top:1px solid #333}.sums{width:100%;margin:0}.sums td{border-top:1px solid #333;padding:4px 7px}.sums td:first-child{text-align:right;width:78%}.grand{font-weight:700;font-size:14px}""",
        f"<div class=c style='font-size:16px;font-weight:700;margin-bottom:8px'>{b.title}</div><div class=f><table class=t><tr><td width=50% style='padding:0;border:0'><table class=t><tr><td>{party(b, 'vendor')}</td></tr><tr><td>{party(b, 'buyer', b.L['to'])}</td></tr></table></td><td style='padding:0;border:0'><table class=t>{grid}</table></td></tr></table>"
        f"{table(b, blank=6)}{sums(b)}<table class=t><tr><td>Amount Chargeable (in words)<br><b>{esc(in_words(b))}</b></td></tr><tr><td><div class=flex><div>{bank(b)}</div><div class=r>for {esc(b.vendor['name'])}<br><br><br>Authorised Signatory</div></div></td></tr></table></div>{notes(b)}<div class=c style='margin-top:8px'>This is a Computer Generated Invoice</div>")


def plain(b, width=88):
    """A line printer or a notepad: nothing but text."""
    w = {"sno": 4, "code": 11, "batch": 10, "qty": 11, "rate": 11, "taxp": 6, "amt": 13, "when": 12}
    cols = b.cols.split()
    w["desc"] = width - sum(w[k] for k in cols if k != "desc")
    left = lambda k: k in ("desc", "code", "when", "sno", "batch")
    line = lambda get: "".join((get(k)[:w[k] - 1].ljust(w[k]) if left(k) else get(k).rjust(w[k])) for k in cols)
    rule, ids = "-" * width, lambda label, v: [f"{label}: {v}"] if v else []
    pairs = [f"{k:<16}: {v}" for k, v in [(b.L["no"], b.no), (b.L["date"], b.day(b.date)), (b.L["due"], b.day(b.due)), (b.L["po"], b.po), *b.extra] if v]
    to = [b.L["to"] + ":", b.buyer["name"], *b.buyer.get("addr", []), *ids(b.L["tid"], b.bid)] if b.buyer else []
    n = max(len(to), len(pairs))
    both = [f"{a:<{width - 40}}{c}" for a, c in zip(to + [""] * (n - len(to)), pairs + [""] * (n - len(pairs)))]
    out = [t.center(width) for t in [b.vendor["name"].upper(), *b.vendor["addr"], *ids(b.L["tid"], b.vid), "", b.title]] + [rule, *both, rule, line(lambda k: b.L[k]), rule, *[line(lambda k: b.cell(r, k)) for r in b.rows], rule]
    out += [f"{k:>{width - 16}}{b.money(v):>16}" for k, v in b.sums] + [f"{b.L['total'] + (' ' + b.currency) * ('Rs' not in b.L['total']):>{width - 16}}{b.money(b.total):>16}", rule, in_words(b).upper(), "", *b.notes]
    return page(b, "pre{font:%spx/1.45 'Courier New',monospace;margin:0;color:#111}" % (12.4 if width < 90 else 11), "<pre>" + esc("\n".join(out)) + "</pre>")


# ------------------------------------------------------------------ layouts of small shops
def writer(b, size=None):
    """Text in a handwriting font, every letter (or word, for joined writing) moved and turned a little."""
    joined = b.hand in ("Snell Roundhand", "Savoye LET", "Brush Script MT", "SignPainter") or b.lang == "hi"

    def put(text, scale=1.0, **_):
        def bit(t):
            r = b.rng
            return (f"<i style='transform:translateY({r.uniform(-1.3, 1.3):.1f}px) rotate({r.uniform(-3.2, 3.2) * (.5 if joined else 1):.1f}deg) scale({r.uniform(.95, 1.06):.2f})'>{esc(t)}</i>")
        parts = [bit(w) if joined else "<u>" + "".join(map(bit, w)) + "</u>" for w in str(text).split(" ")]
        return f"<span class=hw style='font-size:{(size or b.size) * scale:.0f}px'>{' '.join(parts)}</span>"
    return put


HAND = ".hw{font-family:'%s','Kohinoor Devanagari';color:%s;font-weight:500}.hw i{display:inline-block;font-style:normal}.hw u{text-decoration:none;white-space:nowrap}"


def notebook(b):
    """Everything written by hand on a sheet of ruled paper."""
    w, gap = writer(b), 31
    row = lambda *c, y=1: "<div class=row>" + "".join(f"<div style='{s}'>{t}</div>" for s, t in c) + "</div>"
    out = [row(("flex:1;text-align:center", w(b.vendor["name"], 1.45)))] + [row(("flex:1;text-align:center", w(a, .9))) for a in b.vendor.get("addr", [])] + [row(("flex:1;text-align:center", w(f"{b.L['tid']} {b.vid}", .9)))] * bool(b.vid)
    out += [row(("flex:1", w(f"{b.L['no']} {b.dev(b.no)}") if b.no else ""), ("", w(f"{b.L['date']} {b.day(b.date)}")))]
    if b.buyer:
        out += [row(("flex:1", w(f"{b.L['to']} {b.buyer['name']}")))] + [row(("flex:1;padding-left:40px", w(a, .92))) for a in b.buyer.get("addr", [])]
    wide = {"sno": "width:34px", "desc": "flex:1", "qty": "width:96px;text-align:right", "rate": "width:92px;text-align:right", "amt": "width:112px;text-align:right", "when": "width:110px"}
    out += [row(*[(wide[k], w(b.L[k], .95)) for k in b.cols.split() if k != "sno"])] if b.L.get("heads", True) else []
    out += [row(*[(wide[k], w(b.cell(r, k) + (")" if k == "sno" else ""))) for k in b.cols.split()]) for r in b.rows]
    end = lambda k, v, s=1.0: row(("flex:1;text-align:right", w(k, s)), ("width:130px;text-align:right", w(v, s)))
    out += [end(k, b.money(v)) for k, v in b.sums] + [end(b.L["total"], b.money(b.total) + "/-", 1.12)]
    out += [end(b.L.get("paid", "Advance"), b.money(b.paid)), end(b.L.get("left", "Balance"), b.money(b.total - b.paid) + "/-")] if b.paid else []
    out += [row(("", w(n, .95))) for n in b.notes] + [row(("flex:1;text-align:right;padding-right:30px", w(b.sign, 1.1)))] * bool(b.sign)
    return page(b, HAND % (b.hand, b.ink) + f".page{{background:{b.paper};background-image:linear-gradient(90deg,transparent 58px,#e79a9a 58px,#e79a9a 59.5px,transparent 59.5px),repeating-linear-gradient(#0000 0 {gap - 1}px,#a9c3df {gap - 1}px {gap}px);padding:{gap * 2}px 40px 0 72px}}"
                f".row{{display:flex;height:{gap}px;align-items:flex-end;line-height:1.15;white-space:nowrap}}", "".join(out))


def slip(b):
    """A small sheet of plain paper."""
    return notebook(b).replace("@page{size:A4", "@page{size:148mm 210mm").replace("min-height:1120px", "min-height:792px").replace("linear-gradient(90deg,transparent 58px,#e79a9a 58px,#e79a9a 59.5px,transparent 59.5px),repeating-linear-gradient", "none;--x:repeating-linear-gradient").replace("40px 0 72px", "34px 0 38px")


def billbook(b):
    """A printed form, filled in by hand."""
    w = writer(b)
    dots = lambda label, v, s="": f"<div style='display:flex;align-items:flex-end;gap:6px;{s}'><span>{esc(label)}</span><span style='flex:1;border-bottom:1.5px dotted #555;white-space:nowrap;padding-left:8px'>{w(v) if v else '&nbsp;'}</span></div>"
    named = [(n.split(" @ ")[0], n.split(" @ ")[1].rstrip("%")) for n, _ in b.taxes]
    lines = [("Total" if b.lang == "en" else b.L["sub"], b.net)] * bool(b.taxes)
    rows = [f"<tr><td>{esc(k)}</td><td class=r>{w(b.money(v))}</td></tr>" for k, v in lines]
    rows += [f"<tr><td>{n} ...{w(r)}...%</td><td class=r>{w(b.money(v))}</td></tr>" for (n, r), (_, v) in zip(named, b.taxes)] + [f"<tr><td>Round Off</td><td class=r>{w(b.money(b.off))}</td></tr>"] * bool(b.off)
    rows += [f"<tr class=grand><td>{esc(b.L['total'])}</td><td class=r>{w(b.money(b.total), 1.1)}</td></tr>"]
    buyer = b.buyer or {}
    return page(b, HAND % (b.hand, b.ink) + """@page{size:176mm 250mm}.page{min-height:943px;background:PAPER;color:COLOR;padding:30px 34px}h1{text-align:center;font:700 29px/1.15 'NAMEFONT','Kohinoor Devanagari';margin:4px 0 2px}.items{margin:14px 0 0;border:1.5px solid COLOR}.items th,.items td{border-left:1px solid COLOR;border-right:1px solid COLOR;padding:3px 7px;height:30px}
        .items th{border-bottom:1.5px solid COLOR}.sums{min-width:290px;border:1.5px solid COLOR;border-top:0}.sums td{border-bottom:1px solid COLOR;height:29px;padding:2px 7px}.grand{font-weight:700;font-size:14px}""".replace("PAPER", b.paper).replace("NAMEFONT", b.font),
        f"<div class=flex style='font-size:11px'><span>{b.L['tid'] + ': ' + b.vid if b.vid else '|| Shri ||' if b.lang == 'en' else '|| श्री ||'}</span><b>{b.title}</b><span>Mob: +91 00000 {b.rng.randrange(10000, 99999)}</span></div><h1>{esc(b.vendor['name'])}</h1><div class=c>{esc(b.tagline)}</div><div class=c>{esc(', '.join(b.vendor.get('addr', [])))}</div>"
        f"<div class=flex style='margin-top:14px'>{dots(b.L['no'], b.dev(b.no), 'width:200px')}{dots(b.L['date'], b.day(b.date), 'width:200px')}</div>{dots(b.L['to'], buyer.get('name'), 'margin-top:6px')}{dots(b.L.get('addr', 'Address'), ', '.join(buyer.get('addr', [])), 'margin-top:6px')}" + (dots("Party GSTIN", b.bid, "margin-top:6px;width:330px") if b.taxes else "")
        + table(b, hand=w, blank=max(0, 9 - len(b.rows))) + f"<div class=flex style='gap:14px'><div style='padding-top:14px'>{'Rupees ' + w(words(int(b.total)) + ' Only', .85) if b.lang == 'en' else ''}{''.join('<p>' + w(n, .9) + '</p>' for n in b.notes)}</div><table class=sums style='margin:0'>{''.join(rows)}</table></div>"
        f"<div class=flex style='margin-top:34px'><span>{'Customer Sign.' if b.lang == 'en' else 'ग्राहक के हस्ताक्षर'}</span><span class=r>{'For ' if b.lang == 'en' else ''}{esc(b.vendor['name'])}<br>{w(b.sign or b.vendor['name'].split()[0], 1.2)}</span></div>")


def word(b):
    """Typed in a word processor by somebody in a hurry."""
    head = "".join(f"<th class=l>{esc(b.L[k])}</th>" for k in b.cols.split())
    body = "".join("<tr>" + "".join(f"<td>{esc(b.cell(r, k))}{'/-' if k == 'amt' else ''}</td>" for k in b.cols.split()) + "</tr>" for r in b.rows)
    ids = f"<br>{b.L['tid']} {b.vid}" if b.vid else ""
    return page(b, "h1{font-size:30px;margin:0 0 6px;color:COLOR}.items{border:0}.items th,.items td{padding:6px 4px;border:BORDER}.sums{min-width:250px}.grand td{font-weight:700;font-size:16px}".replace("BORDER", "1px solid #000" if b.L.get("grid") else "0"),
                f"<h1>{esc(b.vendor['name'])}</h1>{'<br>'.join(map(esc, b.vendor.get('addr', [])))}{ids}<div class=flex style='margin:22px 0'><div><u>{b.title}</u></div><div>{b.L['date']} {b.day(b.date)}</div></div>{b.L['no']} {b.no}<br><br>{b.L['to']} <b>{esc((b.buyer or {}).get('name', ''))}</b><br>{'<br>'.join(map(esc, (b.buyer or {}).get('addr', [])))}"
                f"<table class=items><tr>{head}</tr>{body}</table>{sums(b)}<br>{notes(b)}<div class=r style='margin-top:40px'>{esc(b.sign)}</div>")


def receipt(b):
    """An 80 mm till roll."""
    width = 40
    pair = lambda k, v: f"{k}{str(v):>{width - len(k)}}"
    rows = [t for r in b.rows for t in ([f"{r['desc'][:width]}", pair(f"  {r['qty']:g} x {b.money(r['rate'])}", b.money(r["amt"]))])]
    out = [t.center(width) for t in (b.vendor["name"].upper(), *b.vendor["addr"], *([f"{b.L['tid']}: {b.vid}"] if b.vid else []), b.title)] + ["-" * width, pair(f"{b.L['no']} {b.no}", b.day(b.date)), "-" * width, *rows, "-" * width]
    out += [pair(k, b.money(v)) for k, v in b.sums] + ["=" * width, pair(b.L["total"], b.money(b.total)), "=" * width, *[n.center(width) for n in b.notes]]
    height = 40 + len(out) * 17 + 60
    return page(b, f"@page{{size:320px {height}px}}.page{{padding:20px 16px;min-height:{height}px;background:#fbfaf7}}pre{{font:12px/17px 'Courier New',monospace;font-weight:700;margin:0;color:#333}}.mark{{font-size:6.5px;bottom:8px}}", "<pre>" + esc("\n".join(out)) + "</pre>")


# ------------------------------------------------------------------ paper, scanner, phone
def smooth(rng, h, w, cell, size):
    """Slow random waves between -size and size."""
    return cv2.resize(rng.uniform(-size, size, (h // cell + 2, w // cell + 2)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)


def shoot(img, rng, effect, by_hand):
    h, w = img.shape[:2]
    if by_hand:                                  # an unsteady hand
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        img = cv2.remap(img, x + smooth(rng, h, w, 38, 1.7), y + smooth(rng, h, w, 38, 1.7), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    img = img.astype(np.float32) * (1 + smooth(rng, h, w, 90, .02)[..., None])
    if effect == "photo":                        # a phone above a table: perspective and a shadow
        pad, d = 70, lambda: rng.uniform(5, 62)
        W, H = w + 2 * pad, h + 2 * pad
        to = np.float32([[d() + 20, d() + 20], [W - d() - 20, d() + 20], [W - d() - 8, H - d() - 8], [d() + 8, H - d() - 8]])
        desk = np.full((H, W, 3), rng.uniform(60, 130, 3), np.float32) * (1 + smooth(rng, H, W, 12, .06)[..., None])
        m = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), to)
        mask = cv2.warpPerspective(np.ones((h, w), np.float32), m, (W, H))[..., None]
        img = cv2.warpPerspective(img, m, (W, H), flags=cv2.INTER_AREA) * mask + desk * (1 - mask)
        light = np.linspace(rng.uniform(.66, .8), 1.03, W)[None, :] * np.linspace(1.03, rng.uniform(.82, .95), H)[:, None]
        img = img * light[..., None] * np.array([.93, .98, 1.0])         # warm light, BGR
    else:                                        # a flatbed scanner: a little crooked, a little grey
        m = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-1.6, 1.6), 1)
        img = cv2.warpAffine(img, m, (w, h), borderValue=(238, 238, 238))
        if effect == "grey":
            img = np.repeat(cv2.cvtColor(img.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY)[..., None], 3, 2).astype(np.float32) * .93 + 12
    img = cv2.GaussianBlur(img, (0, 0), .6) + rng.normal(0, 4.5, img.shape[:2])[..., None]
    return cv2.imencode(".jpg", img.clip(0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 78])[1].tobytes()


def note_over(b, text):
    """What the receiving clerk writes across a printed invoice, and a rubber stamp."""
    w = writer(b, 21)
    return (f"<style>{HAND % (b.hand, b.ink)}</style><div style='position:absolute;left:330px;bottom:120px;transform:rotate(-4deg)'>{'<br>'.join(w(t) for t in text)}</div>"
            f"<div style='position:absolute;left:92px;bottom:96px;transform:rotate(-13deg);border:3px solid #7a3fa0;color:#7a3fa0;border-radius:8px;padding:6px 16px;font:700 17px Helvetica;opacity:.75'>RECEIVED<br><span style='font-size:11px'>STORES DEPT.</span></div>")


LAYOUTS = dict(band=band, boxed=boxed, minimal=minimal, tri=tri, sidebar=sidebar, letter=letter, tally=tally, plain=plain, notebook=notebook, slip=slip, billbook=billbook, word=word, receipt=receipt)


def make(d, folder: Path, tmp: Path):
    b = Bill(d)
    text = LAYOUTS[b.layout](b)
    if d.get("clerk"):
        text = text.replace("<div class=mark>", note_over(b, d["clerk"]) + "<div class=mark>")
    src, raw = tmp / f"{b.id}.html", tmp / f"{b.id}.pdf"
    src.write_text(text, encoding="utf-8")
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-background-networking", "--disable-component-update", "--disable-sync", f"--user-data-dir={tmp / ('chrome-' + b.id)}",
                    "--no-pdf-header-footer", f"--print-to-pdf={raw}", src.as_uri()], check=True, capture_output=True, timeout=60)
    doc = pymupdf.open(raw)
    for p in list(doc)[:-1]:
        p.insert_text((170, p.rect.height - 14), MARK, fontsize=6, color=(.6, .6, .6))
    if b.kind in ("scan", "handwritten"):
        rng, out = np.random.default_rng(b.rng.randrange(10 ** 9)), pymupdf.open()
        for p in doc:
            pix = p.get_pixmap(dpi=190 if b.layout == "receipt" else 165)
            img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)[..., ::-1]
            jpg = shoot(img, rng, b.effect, b.kind == "handwritten" and not d.get("clerk"))
            size = pymupdf.Pixmap(jpg)
            sheet = out.new_page(width=p.rect.width, height=p.rect.width * size.height / size.width)
            sheet.insert_image(sheet.rect, stream=jpg)
        doc = out
    doc.set_metadata({"title": f"{b.id} (specimen)", "subject": MARK})
    doc.save(folder / f"{b.id}.pdf", garbage=4, deflate=True)
    (TRUTH / f"{b.id}.json").write_text(json.dumps(b.key(), ensure_ascii=False, indent=1))
    return f"{b.id}: {b.kind}, {len(doc)} page(s), {len(b.rows)} items, {b.currency} {b.total:,.2f}"


def main(folder: Path, only: str = ""):
    TRUTH.mkdir(exist_ok=True)
    jobs = [(d, folder / sub) for sub, docs in (("professional", PROFESSIONAL), ("non_professional", NON_PROFESSIONAL)) for d in docs if only in d["id"]]
    for _, f in jobs:
        f.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, ThreadPoolExecutor(3) as pool:
        for line in pool.map(lambda j: make(*j, Path(tmp)), jobs):
            print(line, flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), *sys.argv[2:3])
