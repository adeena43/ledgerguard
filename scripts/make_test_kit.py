"""Generate a "real-looking" test kit for a NEW vendor (V007 Zenith Office Interiors) - different layout and wording
from the synthetic benchmark - dated relative to TODAY so the time-aware bank check behaves realistically.

    python -m scripts.make_test_kit                 # -> test_kit/
    python -m scripts.make_test_kit --date 2026-12-01

Creates
  test_kit/contract_C-V007.pdf                 master supply agreement (numbered sections, price list)
  test_kit/01_clean/                           PO + goods received note + invoice, everything correct
  test_kit/02_price_above_contract/            one item invoiced 5% above the contract price
  test_kit/03_new_bank_account/                invoice asks for payment to an account never registered
  test_kit/04_item_not_in_contract/            an item that is not on the contract price list
  test_kit/TEST_PLAN.txt                       the vendor details to register + the step-by-step test plan
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ledgerguard.config import ROOT, settings

VENDOR = dict(id="V007", name="Zenith Office Interiors Ltd", address="Office 9, Blue Area, Islamabad",
              email="accounts@zenith-interiors.example", bank="Indus Commerce Bank",
              account="PK45 INDB 0000 1234 5678 9012")
FAKE_BANK = dict(bank="Trans-Gulf Bank", account="PK18 TGBK 9988 7766 5544 3322")
BUYER = settings.buyer_name
CATALOGUE = {  # item code -> (description, contract unit price USD)
    "ZOI-CHR-02": ("Ergonomic task chair, mesh back", 145.00),
    "ZOI-DSK-14": ("Height-adjustable desk 140 cm", 320.00),
    "ZOI-ARM-05": ("Dual monitor arm, clamp mount", 38.50),
    "ZOI-PED-03": ("Mobile pedestal, 3 drawers", 96.00),
    "ZOI-SCR-20": ("Desk divider screen 120 cm", 54.75),
}
NOT_IN_CONTRACT = ("ZOI-LMP-07", "LED desk lamp, dimmable", 22.00)
TERMS_DAYS, DISC_THRESHOLD, DISC_PCT = 30, 50, 5

ss = getSampleStyleSheet()
H1, H2, BODY, SMALL = ss["Title"], ss["Heading3"], ss["BodyText"], ss["Normal"]
GRID = TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")),
                   ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9),
                   ("ALIGN", (2, 1), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])


def m(x: float) -> str:
    return f"{x:,.2f}"


def build(path: Path, flow: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                      bottomMargin=16 * mm, title=path.stem).build(flow)


def p(text: str, style=BODY) -> Paragraph:
    return Paragraph(text, style)


# ------------------------------------------------------------------ contract
def contract(path: Path, year: int) -> None:
    rows = [["Item code", "Description", "Unit", "Unit price (USD)"]] + \
           [[k, d, "each", m(pr)] for k, (d, pr) in CATALOGUE.items()]
    t = Table(rows, colWidths=[30 * mm, 80 * mm, 18 * mm, 34 * mm])
    t.setStyle(GRID)
    build(path, [
        p("MASTER SUPPLY AGREEMENT", H1),
        p(f"Contract No: C-{VENDOR['id']}-{year}"),
        p(f"Effective Date: {year}-01-01 &nbsp;&nbsp; Expiry Date: {year}-12-31"),
        p("1. PARTIES", H2),
        p(f"This agreement is made between {BUYER} (the Buyer) and {VENDOR['name']}, {VENDOR['address']} "
          f"(the Supplier), supplier number {VENDOR['id']}."),
        p("2. TERM", H2),
        p(f"The agreement runs from {year}-01-01 to {year}-12-31. Orders placed during the term are governed by it."),
        p("3. PRICING", H2),
        p("The following unit prices apply to all purchase orders during the term. Prices exclude taxes and may "
          "only be changed by a written amendment signed by both parties."),
        t,
        p("4. VOLUME DISCOUNTS", H2),
        p(f"A discount of {DISC_PCT} percent applies to any invoice line with {DISC_THRESHOLD} units or more. "
          "It must be shown on the invoice and deducted from the line amount."),
        p("5. PAYMENT TERMS", H2),
        p(f"The Buyer pays each correct invoice within {TERMS_DAYS} days of the invoice date (Net {TERMS_DAYS})."),
        p("6. INVOICING REQUIREMENTS", H2),
        p("Invoices must quote the Buyer's purchase order number and bill only goods received. Payment is made "
          "only to the bank account held in the Buyer's supplier records. A change of bank details must be sent "
          "in writing and confirmed by a call-back to a known contact before it takes effect."),
        p("7. DELIVERY AND ACCEPTANCE", H2),
        p("Goods are delivered to the Buyer's warehouse. Accepted quantities are recorded on a goods received note."),
        p("8. GOVERNING LAW", H2),
        p("This agreement is governed by the laws of Pakistan."),
        Spacer(1, 8 * mm),
        p(f"For the Buyer: Head of Procurement, {BUYER} &nbsp;&nbsp;&nbsp; For the Supplier: Director, {VENDOR['name']}"),
    ])


# ------------------------------------------------------------------ one scenario (PO + GRN + invoice)
def scenario(folder: Path, n: int, today: date, lines: list[tuple[str, str, int, float]],
             invoice_prices: dict[str, float] | None = None, bank: dict | None = None, batch: int = 0) -> dict:
    n += 10 * batch  # each batch gets fresh PO/GRN/invoice numbers, so re-testing is not caught as a duplicate
    po_no, grn_no, inv_no = f"KRG-PO-{24110 + n}", f"KRG-GRN-{8810 + n}", f"ZOI-INV-{today.year}-{450 + n:04d}"
    po_date, grn_date, inv_date = today - timedelta(days=7), today - timedelta(days=3), today
    bank = bank or VENDOR
    prices = {k: pr for k, _, _, pr in lines} | (invoice_prices or {})

    po_rows = [["Item code", "Description", "Qty", "Unit price", "Amount"]]
    po_total = 0.0
    for k, d, q, pr in lines:
        po_rows.append([k, d, str(q), m(pr), m(q * pr)])
        po_total += q * pr
    t = Table(po_rows, colWidths=[28 * mm, 72 * mm, 15 * mm, 26 * mm, 28 * mm])
    t.setStyle(GRID)
    build(folder / "purchase_order.pdf", [
        p(f"<b>{BUYER}</b><br/>Procurement Department, Korangi Industrial Area, Karachi", SMALL),
        p("PURCHASE ORDER", H1),
        p(f"PO No: {po_no}<br/>Order date: {po_date}<br/>Supplier: {VENDOR['name']}<br/>Supplier ID: {VENDOR['id']}"
          f"<br/>Currency: USD"),
        Spacer(1, 4 * mm), t, Spacer(1, 3 * mm),
        p(f"<b>Order total (USD): {m(po_total)}</b>"),
        p(f"Payment terms: Net {TERMS_DAYS} days, per contract C-{VENDOR['id']}-{today.year}."),
        p("Please quote our PO number on all invoices and delivery notes."),
    ])

    grn_rows = [["Item code", "Description", "Qty ordered", "Qty received", "Remarks"]] + \
               [[k, d, str(q), str(q), "Accepted"] for k, d, q, _ in lines]
    t = Table(grn_rows, colWidths=[28 * mm, 72 * mm, 24 * mm, 24 * mm, 22 * mm])
    t.setStyle(GRID)
    build(folder / "goods_receipt.pdf", [
        p(f"<b>{BUYER}</b> - Central Warehouse", SMALL),
        p("GOODS RECEIVED NOTE", H1),
        p(f"GRN No: {grn_no}<br/>Date received: {grn_date}<br/>Against PO: {po_no}<br/>Supplier: {VENDOR['name']}"),
        Spacer(1, 4 * mm), t, Spacer(1, 3 * mm),
        p("Received and checked by: Warehouse In-charge"),
    ])

    inv_rows = [["Item code", "Description", "Qty", "Unit price", "Disc %", "Amount"]]
    total = 0.0
    for k, d, q, _ in lines:
        pr = prices[k]
        disc = DISC_PCT if q >= DISC_THRESHOLD else 0.0
        amt = round(q * pr * (1 - disc / 100), 2)
        total += amt
        inv_rows.append([k, d, str(q), m(pr), f"{disc:.1f}", m(amt)])
    t = Table(inv_rows, colWidths=[27 * mm, 66 * mm, 13 * mm, 24 * mm, 16 * mm, 26 * mm])
    t.setStyle(GRID)
    due = inv_date + timedelta(days=TERMS_DAYS)
    build(folder / "invoice.pdf", [
        p(f"<b>{VENDOR['name']}</b><br/>{VENDOR['address']}<br/>{VENDOR['email']}", SMALL),
        p("INVOICE", H1),
        p(f"Invoice No: {inv_no}<br/>Invoice date: {inv_date}<br/>Customer PO: {po_no}<br/>"
          f"Bill to: {BUYER}, Korangi Industrial Area, Karachi<br/>Currency: USD"),
        Spacer(1, 4 * mm), t, Spacer(1, 3 * mm),
        p(f"<b>Total due (USD): {m(round(total, 2))}</b>"),
        p(f"Payment terms: Net {TERMS_DAYS} (due {due})"),
        p(f"Please remit to: {bank['bank']}, Account {bank['account']}"),
        p("Thank you for your business."),
    ])
    return {"invoice": inv_no, "total": round(total, 2), "po": po_no}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="invoice date (YYYY-MM-DD), default today")
    ap.add_argument("--out", default=str(ROOT / "test_kit"))
    ap.add_argument("--batch", type=int, default=0,
                    help="0,1,2,... fresh invoice/PO numbers for a new round of tests (avoids the duplicate check)")
    a = ap.parse_args()
    today = date.fromisoformat(a.date) if a.date else date.today()
    out = Path(a.out)
    contract(out / f"contract_C-{VENDOR['id']}.pdf", today.year)

    base = [("ZOI-CHR-02", *CATALOGUE["ZOI-CHR-02"][:1], 12, CATALOGUE["ZOI-CHR-02"][1]),
            ("ZOI-DSK-14", *CATALOGUE["ZOI-DSK-14"][:1], 6, CATALOGUE["ZOI-DSK-14"][1]),
            ("ZOI-ARM-05", *CATALOGUE["ZOI-ARM-05"][:1], 20, CATALOGUE["ZOI-ARM-05"][1])]
    info = {
        "01_clean": scenario(out / "01_clean", 1, today, base, batch=a.batch),
        "02_price_above_contract": scenario(out / "02_price_above_contract", 2, today, base,
                                            invoice_prices={"ZOI-CHR-02": 152.25}, batch=a.batch),
        "03_new_bank_account": scenario(out / "03_new_bank_account", 3, today, base, bank=FAKE_BANK, batch=a.batch),
        "04_item_not_in_contract": scenario(out / "04_item_not_in_contract", 4, today,
                                            base[:2] + [(NOT_IN_CONTRACT[0], NOT_IN_CONTRACT[1], 10, NOT_IN_CONTRACT[2])], batch=a.batch),
    }
    (out / "TEST_PLAN.txt").write_text(PLAN.format(today=today, batch=a.batch, year=today.year, **{f"v_{k}": v for k, v in VENDOR.items()},
                                                   **{f"inv{i}": v["invoice"] for i, v in enumerate(info.values(), 1)}),
                                       encoding="utf-8")
    print(f"Test kit written to {out} (invoice date {today}, batch {a.batch}):")
    for f in sorted(out.rglob("*")):
        if f.is_file():
            print("  ", f.relative_to(out))


PLAN = """LEDGERGUARD TEST KIT - vendor V007 Zenith Office Interiors (generated for invoice date {today}, batch {batch})

Vendor details (enter these when the plan says "register"):
  Vendor id : {v_id}
  Name      : {v_name}
  Address   : {v_address}
  Email     : {v_email}
  Bank      : {v_bank}
  Account   : {v_account}
Contract    : contract_C-V007.pdf  ->  type "contract", effective {year}-01-01 to {year}-12-31, id C-V007-{year}

Invoices: 01_clean {inv1} | 02_price_above_contract {inv2} | 03_new_bank_account {inv3} | 04_item_not_in_contract {inv4}
Run every test on the same day the kit was generated (the bank check is time-aware).
"""

if __name__ == "__main__":
    main()
