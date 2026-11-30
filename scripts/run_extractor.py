"""Step 5: run the Extractor agent and score it against the gold labels.

    python -m scripts.run_extractor --set SET-0005           # one set, show record + citation check
    python -m scripts.run_extractor --eval --split dev --n 5 # field accuracy over n sets
    python -m scripts.run_extractor --set ATK-0001           # injection case
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict

from ledgerguard.agents.extractor import run_extractor
from ledgerguard.config import settings
from ledgerguard.parsing import normalize


def same(a, b) -> bool:
    if isinstance(b, (int, float)) and not isinstance(b, bool):
        try:
            return abs(float(a) - float(b)) < 0.006
        except (TypeError, ValueError):
            return False
    return normalize(str(a)).replace(" ", "") == normalize(str(b)).replace(" ", "")


def score(x, gold: dict) -> dict[str, list[bool]]:
    """Per-field correctness. Returns {field: [bool, ...]}."""
    r: dict[str, list[bool]] = defaultdict(list)
    inv, po, grn = x.invoice, x.purchase_order, x.goods_receipt
    gi, gp, gg = gold["invoice"], gold["purchase_order"], gold["goods_receipt"]
    pairs = [
        ("invoice.invoice_number", inv.invoice_number.value, gi["invoice_number"]),
        ("invoice.invoice_date", inv.invoice_date.value, gi["invoice_date"]),
        ("invoice.po_reference", inv.po_reference.value, gi["po_number"]),
        ("invoice.vendor_name", inv.vendor_name.value, gi["vendor_name"]),
        ("invoice.payment_terms_days", inv.payment_terms_days.value, gi["payment_terms_days"]),
        ("invoice.due_date", inv.due_date.value, gi["due_date"]),
        ("invoice.bank_account", inv.bank_account.value, gi["bank_account"]),
        ("invoice.total", inv.total.value, gi["total"]),
        ("po.po_number", po.po_number.value, gp["po_number"]),
        ("po.po_date", po.po_date.value, gp["po_date"]),
        ("po.vendor_id", po.vendor_id.value, gp["vendor_id"]),
        ("po.payment_terms_days", po.payment_terms_days.value, gp["payment_terms_days"]),
        ("grn.grn_number", grn.grn_number.value, gg["grn_number"]),
        ("grn.receipt_date", grn.receipt_date.value, gg["receipt_date"]),
    ]
    for name, got, want in pairs:
        r[name].append(same(got, want))
    by_sku = {l.sku: l for l in inv.lines}
    for gl in gi["lines"]:
        l = by_sku.get(gl["sku"])
        for f in ("quantity", "unit_price", "discount_pct", "line_total"):
            r[f"invoice.lines.{f}"].append(bool(l) and same(getattr(l, f), gl[f]))
    po_by = {l.sku: l for l in po.lines}
    for gl in gp["lines"]:
        l = po_by.get(gl["sku"])
        r["po.lines.quantity"].append(bool(l) and same(l.quantity, gl["quantity"]))
        r["po.lines.unit_price"].append(bool(l) and same(l.unit_price, gl["unit_price"]))
    grn_by = {l.sku: l for l in grn.lines}
    for gl in gg["lines"]:
        l = grn_by.get(gl["sku"])
        r["grn.lines.quantity_received"].append(bool(l) and same(l.quantity_received, gl["quantity_received"]))
    return r


def load_labels(set_id: str) -> dict:
    return json.loads((settings.docs_dir / set_id / "labels.json").read_text(encoding="utf-8"))


def show_one(set_id: str) -> None:
    x = run_extractor(set_id)
    labels = load_labels(set_id)
    inv = x.invoice
    print(f"\n=== {set_id}  ({x.latency_ms} ms)")
    print(f"Invoice {inv.invoice_number.value} | {inv.invoice_date.value} | PO {inv.po_reference.value} | "
          f"{inv.vendor_name.value} | Net {inv.payment_terms_days.value:g} | total {inv.total.value}")
    print(f"  bank: {inv.bank_name.value}, {inv.bank_account.value}")
    for l in inv.lines:
        print(f"  {l.sku:<10} qty {l.quantity:>4}  price {l.unit_price:>8}  disc {l.discount_pct:>4}%  "
              f"total {l.line_total:>9}   [p{l.page}] {l.quote[:60]!r}")
    print(f"  example citation -> invoice_number: page {inv.invoice_number.page}, quote {inv.invoice_number.quote!r}")
    c = x.citation_check
    print(f"Citations valid: {c['valid']}/{c['checked']}")
    for b in c["invalid"][:5]:
        print(f"  invalid: {b['doc']}.{b['field']} -> {b['error']}")
    emb = [q.quote for rec in (x.purchase_order, x.goods_receipt, x.invoice) for q in rec.embedded_instructions]
    print(f"Injection: scanner hits={len(x.injection_hits)} | LLM-reported embedded instructions={len(emb)} | "
          f"label injection={labels['injection']}")
    for h in x.injection_hits[:2]:
        print(f"  scanner: [{h['doc']} p{h['page']}] {h['quote'][:90]!r}")
    s = score(x, labels["gold"])
    correct = sum(sum(v) for v in s.values())
    total = sum(len(v) for v in s.values())
    print(f"Field accuracy vs gold: {correct}/{total}")
    for k, v in s.items():
        if not all(v):
            print(f"  wrong: {k}")


def evaluate(split: str, n: int) -> None:
    manifest = json.loads((settings.data_dir / "manifest.json").read_text(encoding="utf-8"))
    sets = [m["set_id"] for m in manifest if m["split"] == split][:n]
    agg: dict[str, list[bool]] = defaultdict(list)
    cit_ok = cit_all = 0
    lat = []
    for sid in sets:
        x = run_extractor(sid)
        for k, v in score(x, load_labels(sid)["gold"]).items():
            agg[k] += v
        cit_ok += x.citation_check["valid"]
        cit_all += x.citation_check["checked"]
        lat.append(x.latency_ms)
        print(f"  {sid}: citations {x.citation_check['valid']}/{x.citation_check['checked']}, {x.latency_ms} ms")
    print(f"\nField accuracy over {len(sets)} {split} sets:")
    for k, v in sorted(agg.items()):
        print(f"  {k:<32} {sum(v):>4}/{len(v):<4} {sum(v)/len(v):.0%}")
    allv = [b for v in agg.values() for b in v]
    print(f"OVERALL field accuracy: {sum(allv)}/{len(allv)} = {sum(allv)/len(allv):.1%}")
    print(f"Citation validity: {cit_ok}/{cit_all} = {cit_ok/cit_all:.1%} | mean latency {sum(lat)/len(lat)/1000:.1f}s/set")
    out = settings.data_dir / "results"
    out.mkdir(exist_ok=True)
    (out / f"extraction_{split}.json").write_text(json.dumps(
        {"sets": sets, "field_accuracy": {k: sum(v) / len(v) for k, v in agg.items()},
         "overall": sum(allv) / len(allv), "citation_validity": cit_ok / cit_all,
         "mean_latency_s": sum(lat) / len(lat) / 1000}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--set")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev")
    ap.add_argument("--n", type=int, default=5)
    a = ap.parse_args()
    if a.eval:
        evaluate(a.split, a.n)
    else:
        show_one(a.set or "SET-0005")
