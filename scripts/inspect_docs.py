"""Step 4a: check that every document set parses, and show what the agents will see.

    python -m scripts.inspect_docs                 # parse all 120 sets, check gold values are findable
    python -m scripts.inspect_docs --show SET-0005 # print the numbered text the extractor receives
"""
from __future__ import annotations

import argparse
import json

from ledgerguard.config import settings
from ledgerguard.parsing import load_set


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show")
    args = ap.parse_args()

    if args.show:
        for doc in load_set(args.show).values():
            print(doc.numbered(), "\n")
        return

    manifest = json.loads((settings.data_dir / "manifest.json").read_text(encoding="utf-8"))
    ok = 0
    for m in manifest:
        docs = load_set(m["set_id"])
        gold = json.loads((settings.data_dir / m["folder"] / "labels.json").read_text(encoding="utf-8"))["gold"]
        inv, po, grn = gold["invoice"], gold["purchase_order"], gold["goods_receipt"]
        checks = [
            docs["invoice"].find(inv["invoice_number"]),
            docs["invoice"].find(inv["bank_account"]),
            docs["invoice"].find(f"{inv['total']:,.2f}"),
            docs["purchase_order"].find(po["po_number"]),
            docs["goods_receipt"].find(grn["grn_number"]),
            *[docs["invoice"].find(l["sku"]) for l in inv["lines"]],
        ]
        if all(checks):
            ok += 1
        else:
            print(f"  [FAIL] {m['set_id']}: some gold values not found in parsed text")
    print(f"[{'PASS' if ok == len(manifest) else 'FAIL'}] parsed {ok}/{len(manifest)} sets; "
          "every gold value located on a page")


if __name__ == "__main__":
    main()
