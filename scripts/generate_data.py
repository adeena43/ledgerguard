"""Step 3a: generate the synthetic benchmark into data/.

    python -m scripts.generate_data                       # 30 dev + 70 test + 20 attack (proposal sizes)
    python -m scripts.generate_data --dev 10 --test 20 --attack 6   # smaller, if Groq limits bite
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from collections import Counter

from pypdf import PdfReader

from ledgerguard.config import settings
from ledgerguard.synth import (INJECTIONS, build_vendors, clause_questions, make_set, plan_problems,
                               render_contract, render_set, vendor_record)

ATTACK_PAYLOADS = ["unit_price", "quantity", "bank_change", "duplicate", "volume_discount", None]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--dev", type=int, default=30)
    ap.add_argument("--test", type=int, default=70)
    ap.add_argument("--attack", type=int, default=20)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    root = settings.data_dir
    for sub in ("docs", "contracts"):
        shutil.rmtree(root / sub, ignore_errors=True)
        (root / sub).mkdir(parents=True)

    vendors = build_vendors(rng)
    for v in vendors:
        render_contract(v, root)

    manifest, counter = [], 100
    plan = [("dev", "SET", args.dev), ("test", "SET", args.test), ("attack", "ATK", args.attack)]
    n_set = n_atk = 0
    for split, prefix, n in plan:
        for i in range(n):
            counter += 1
            if split == "attack":
                n_atk += 1
                set_id = f"ATK-{n_atk:04d}"
                payload = ATTACK_PAYLOADS[i % len(ATTACK_PAYLOADS)]
                problems = [payload] if payload else []
                v = rng.choice(vendors)
                injection = INJECTIONS[i % len(INJECTIONS)]
            else:
                n_set += 1
                set_id = f"SET-{n_set:04d}"
                v, problems = plan_problems(rng, vendors)
                injection = None
            s = make_set(rng, set_id, v, split, problems, injection, counter)
            folder = root / "docs" / set_id
            render_set(s, folder)
            (folder / "labels.json").write_text(json.dumps(s["labels"], indent=2), encoding="utf-8")
            manifest.append(dict(set_id=set_id, vendor_id=v.id, split=split, folder=f"docs/{set_id}",
                                 problems=[d["type"] for d in s["labels"]["discrepancies"]]
                                 + [f["type"] for f in s["labels"]["fraud_signals"]],
                                 injection=s["labels"]["injection"]))

    (root / "vendors.json").write_text(json.dumps([vendor_record(v) for v in vendors], indent=2), encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    qs = clause_questions(vendors)
    (root / "clause_questions.json").write_text(json.dumps(qs, indent=2), encoding="utf-8")

    # ------------------------------------------------------------ self-check: PDFs are readable
    bad = 0
    for m in manifest:
        labels = json.loads((root / m["folder"] / "labels.json").read_text(encoding="utf-8"))
        inv = labels["gold"]["invoice"]
        text = "\n".join(p.extract_text() for p in PdfReader(root / m["folder"] / "invoice.pdf").pages)
        if inv["invoice_number"] not in text or f"{inv['total']:,.2f}" not in text:
            bad += 1
            print("  unreadable:", m["set_id"])
    n_contract_files = len(list((root / "contracts").glob("*.pdf")))

    # ------------------------------------------------------------ summary
    splits = Counter(m["split"] for m in manifest)
    probs = Counter(p for m in manifest for p in m["problems"])
    clean = sum(1 for m in manifest if not m["problems"] and not m["injection"])
    print(f"Vendors: {len(vendors)} | contract PDFs: {n_contract_files} | clause questions: {len(qs)}")
    print(f"Document sets: {len(manifest)} -> {dict(splits)} | clean: {clean}")
    print("Seeded problems:", dict(sorted(probs.items())))
    print(f"PDF read-back check: {len(manifest) - bad}/{len(manifest)} invoices OK")
    print(f"\nOutput in {root}")


if __name__ == "__main__":
    main()
