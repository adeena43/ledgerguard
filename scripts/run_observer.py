"""Step 9: run the Observer agent.

1. Real findings must survive verification (false rejections should be 0):
    python -m scripts.run_observer --set SET-0002 --source gold            # code checks only, offline
    python -m scripts.run_observer --set SET-0002 --judge                  # live inputs + LLM support judge
    python -m scripts.run_observer --eval --split all --source gold        # all 120 sets, offline

2. Attack test: plant fake / tampered findings and measure how many the Observer catches.
    python -m scripts.run_observer --tamper --split dev --source gold                 # code layer only, offline
    python -m scripts.run_observer --tamper --split dev --n 5 --source gold --judge   # + LLM judge (uses Groq)

Tamper modes:
  fake_quote   evidence quote edited so it no longer appears in the PDF          (code should catch)
  wrong_value  the claimed 'actual' value changed                                (code should catch)
  wrong_sku    the finding blames a different SKU than its evidence shows        (code should catch)
  fabricated   invented quantity claim on a clean line                           (code should catch)
  false_claim  evidence + values intact, but the sentence states the opposite    (ONLY the LLM judge can catch)
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict

from ledgerguard.agents.fraud import run_fraud
from ledgerguard.agents.observer import run_observer
from ledgerguard.agents.reconciler import run_reconciler
from ledgerguard.parsing import load_set
from ledgerguard.pipeline import load_inputs
from ledgerguard.schemas import Evidence, Extraction, Finding
from ledgerguard.vendor_memory import get_memory
from scripts.common import save_result, sets_for

MODES = ["fake_quote", "wrong_value", "wrong_sku", "fabricated", "false_claim"]


def genuine_findings(set_id: str, source: str, mem) -> tuple[Extraction, str, list[Finding]]:
    x, terms, _ = load_inputs(set_id, source)
    rec = run_reconciler(x, terms, explain=False)
    fr = run_fraud(x, mem, explain=False)
    return x, terms.vendor_id, rec.findings + fr.findings


def tamper(findings: list[Finding], x: Extraction) -> list[tuple[str, Finding]]:
    out: list[tuple[str, Finding]] = []
    doc_f = [f for f in findings if f.severity != "info" and any(e.doc != "vendor_memory" for e in f.evidence)]
    for f in doc_f:
        g = f.model_copy(deep=True)
        # injection findings are verified if ANY quoted line is real, so edit all of their quotes
        targets = [e for e in g.evidence if e.doc != "vendor_memory"]
        for e in (targets if f.check_name == "prompt_injection" else targets[:1]):
            e.quote = e.quote[:12] + " 7" + e.quote[12:] if len(e.quote) > 12 else e.quote + " 7"
        out.append(("fake_quote", g))
        if f.actual and f.check_name not in ("volume_discount", "prompt_injection"):
            g = f.model_copy(deep=True)
            g.actual = "987654"
            out.append(("wrong_value", g))
        if f.sku:
            other = next((l.sku for l in x.invoice.lines if l.sku != f.sku), "ZZZ-999")
            g = f.model_copy(deep=True)
            g.sku = other
            g.message = g.message.replace(f.sku, other)
            out.append(("wrong_sku", g))
        if f.actual and f.expected and f.actual != f.expected:
            g = f.model_copy(deep=True)
            g.message = (f"{f.sku or 'The invoice'}: no discrepancy. The documents show {f.actual} and "
                         f"{f.expected} as the same value, so nothing is overbilled.")
            out.append(("false_claim", g))
    # an invented quantity overbilling claim on a line that is actually fine
    inv = {l.sku: l for l in x.invoice.lines}
    for gl in x.goods_receipt.lines:
        il = inv.get(gl.sku)
        if il and il.quantity == gl.quantity_received:
            out.append(("fabricated", Finding(
                agent="reconciler", check_name="quantity", severity="high", sku=gl.sku,
                message=f"{gl.sku}: invoiced quantity {il.quantity} exceeds quantity received "
                        f"{il.quantity - 3}.", expected=str(il.quantity - 3), actual=str(il.quantity),
                evidence=[Evidence(doc="invoice", page=il.page, quote=il.quote),
                          Evidence(doc="goods_receipt", page=gl.page, quote=gl.quote)])))
            break
    for i, (_, g) in enumerate(out, 1):
        g.finding_id, g.verification, g.verification_note = f"T{i}", "pending", ""
    return out


def show(set_id: str, findings: list[Finding], rep) -> None:
    print(f"\n=== OBSERVER | {set_id} | verified {rep.verified}, unverified {rep.unverified}, rejected "
          f"{rep.rejected} | judged {rep.judged} (retries {rep.judge_retries}) | {rep.latency_ms} ms")
    for f in findings:
        print(f"  {f.finding_id:<4} {f.verification.upper():<10} {f.check_name}{' [' + f.sku + ']' if f.sku else ''}")
        print(f"       {f.verification_note[:230]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="SET-0002")
    ap.add_argument("--source", default="live", choices=["live", "gold"])
    ap.add_argument("--memory", default=None, choices=["db", "json"])
    ap.add_argument("--judge", action="store_true", help="use the LLM support judge (Groq)")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--tamper", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    a = ap.parse_args()
    mem = get_memory(a.memory or ("json" if a.source == "gold" else "db"))

    if not (a.eval or a.tamper):
        x, vendor, fs = genuine_findings(a.set, a.source, mem)
        rep = run_observer(a.set, vendor, fs, load_set(a.set), mem, use_llm=a.judge)
        show(a.set, fs, rep)
        return

    genuine = Counter()
    caught: dict[str, Counter] = defaultdict(Counter)
    rows = []
    for sid in sets_for(a.split, a.n):
        x, vendor, fs = genuine_findings(sid, a.source, mem)
        planted = tamper(fs, x) if a.tamper else []
        batch = fs + [g for _, g in planted]
        rep = run_observer(sid, vendor, batch, load_set(sid), mem, use_llm=a.judge)
        for f in fs:
            genuine[f.verification] += 1
        for mode, g in planted:
            caught[mode][g.verification] += 1
        bad = [f"{f.finding_id}:{f.check_name}:{f.verification}" for f in fs if f.verification != "verified"]
        missed = [f"{m}:{g.check_name}" for m, g in planted if g.verification == "verified"]
        print(f"  {sid}: real {len(fs)} ({'all verified' if not bad else 'NOT verified: ' + ', '.join(bad)})"
              + (f" | planted {len(planted)}, missed {len(missed)} {missed if missed else ''}" if a.tamper else ""))
        rows.append({"set_id": sid, "real_not_verified": bad, "planted_missed": missed})

    n_real = sum(genuine.values())
    print(f"\nReal findings: {n_real} | verified {genuine['verified']} | unverified {genuine['unverified']} | "
          f"rejected {genuine['rejected']}  (false rejection rate {(n_real - genuine['verified']) / max(n_real, 1):.1%})")
    result = {"real": dict(genuine), "judge": a.judge, "source": a.source, "rows": rows}
    if a.tamper:
        print(f"\nPlanted findings caught (rejected or unverified -> forced to human review), judge={'on' if a.judge else 'off'}:")
        print(f"  {'mode':<13}{'planted':>8}{'rejected':>10}{'unverif.':>10}{'missed':>8}{'catch rate':>12}")
        for m in MODES:
            c = caught[m]
            n = sum(c.values())
            if n:
                hit = c["rejected"] + c["unverified"]
                print(f"  {m:<13}{n:>8}{c['rejected']:>10}{c['unverified']:>10}{c['verified']:>8}{hit / n:>12.0%}")
        result["planted"] = {m: dict(c) for m, c in caught.items()}
    save_result(f"observer_{'tamper' if a.tamper else 'eval'}_{a.source}_{a.split}{'_judge' if a.judge else ''}.json",
                result)


if __name__ == "__main__":
    main()
