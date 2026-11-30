"""Step 7: run the Reconciler agent and score it against the gold labels.

Offline (no Groq / Jina / database): oracle inputs built from the labels, tests the agent's logic only
    python -m scripts.run_reconciler --set SET-0002 --source gold --no-llm
    python -m scripts.run_reconciler --eval --split all --source gold

Live: real Extractor output (cached in data/cache/extractions) + real Contract agent terms (cached)
    python -m scripts.run_reconciler --set SET-0002                    # + LLM explanations
    python -m scripts.run_reconciler --eval --split dev --n 5          # scores 5 dev sets, no explanations
    python -m scripts.run_reconciler --set SET-0002 --method topk      # use the top-k contract baseline
Add --refresh to ignore the caches.
"""
from __future__ import annotations

import argparse

from ledgerguard.agents.reconciler import run_reconciler
from ledgerguard.gold import RECON_TYPES
from ledgerguard.pipeline import load_inputs
from scripts.common import Scorer, save_result, sets_for, show_report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="SET-0002")
    ap.add_argument("--source", default="live", choices=["live", "gold"])
    ap.add_argument("--method", default="agent", choices=["agent", "topk"])
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--no-llm", action="store_true", help="skip LLM explanations")
    ap.add_argument("--llm", action="store_true", help="with --eval: also generate explanations")
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()

    if not a.eval:
        x, terms, cc = load_inputs(a.set, a.source, a.method, a.refresh)
        print(f"Inputs: extraction citations {x.citation_check.get('valid')}/{x.citation_check.get('checked')} "
              f"| contract terms {terms.base_contract_id}: {len(terms.rates)} rates, "
              f"{len(terms.payment_terms)} payment-term version(s) | source={a.source}")
        rep = run_reconciler(x, terms, explain=not a.no_llm)
        show_report(rep, a.set, RECON_TYPES)
        return

    sc = Scorer(RECON_TYPES)
    for sid in sets_for(a.split, a.n):
        try:
            x, terms, _ = load_inputs(sid, a.source, a.method, a.refresh)
        except Exception as e:  # noqa: BLE001  e.g. Groq failure on one set: skip it, keep going
            print(f"  ERR  {sid}: {type(e).__name__}: {str(e)[:200]}")
            continue
        rep = run_reconciler(x, terms, explain=a.llm)
        ok = sc.add(sid, rep)
        print(f"  {'OK  ' if ok else 'DIFF'} {sid}: {[f.check_name + (':' + f.sku if f.sku else '') for f in rep.findings if f.severity != 'info'] or 'clean'}")
    res = sc.report(f"Reconciler [{a.source}, contract={a.method}]")
    save_result(f"reconciler_{a.source}_{a.split}.json", res)


if __name__ == "__main__":
    main()
