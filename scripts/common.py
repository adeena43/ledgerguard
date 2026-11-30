"""Shared printing + scoring for the Reconciler / Fraud / pipeline scripts."""
from __future__ import annotations

import json
from collections import Counter, defaultdict

from ledgerguard.config import settings
from ledgerguard.gold import RECON_TYPES, expected_types, load_labels
from ledgerguard.schemas import AgentReport


def sets_for(split: str, n: int | None) -> list[str]:
    manifest = json.loads((settings.data_dir / "manifest.json").read_text(encoding="utf-8"))
    sets = [m["set_id"] for m in manifest if split == "all" or m["split"] == split]
    return sets[:n] if n else sets


def show_report(rep: AgentReport, set_id: str, universe: set[str]) -> None:
    print(f"\n=== {rep.agent.upper()} | {set_id} | vendor {rep.vendor_id} | {rep.latency_ms} ms | "
          f"LLM explanations: {'yes' if rep.llm_used else 'no'}")
    print(f"Checks run: {', '.join(rep.checks_run)}")
    if not rep.findings:
        print("Findings: none")
    for f in rep.findings:
        sku = f" [{f.sku}]" if f.sku else ""
        imp = f" | impact USD {f.amount_impact:,.2f}" if f.amount_impact else ""
        ver = f" [{f.verification.upper()}]" if f.verification != "pending" else ""
        print(f"  {f.finding_id} {f.severity.upper():<6} {f.check_name}{sku}{imp}{ver}")
        if f.verification in ("rejected", "unverified"):
            print(f"     OBSERVER: {f.verification_note[:200]}")
        print(f"     {f.message}")
        if f.explanation and f.explanation != f.message:
            print(f"     LLM: {f.explanation}")
        for e in f.evidence[:3]:
            print(f"     evidence: [{e.doc} p{e.page}] {e.quote[:95]!r}")
    print(f"Summary: {rep.summary}")
    labels = load_labels(set_id)
    gold = _norm(expected_types(labels, universe))
    pred = predicted(rep, universe)
    verdict = "MATCH" if gold == pred else "DIFFERENT"
    print(f"Gold labels ({rep.agent} types): {sorted(gold, key=str) or 'none'}")
    print(f"Agent found:                {sorted(pred, key=str) or 'none'}   -> {verdict}")


def _norm(pairs) -> set[tuple[str, str | None]]:
    """Line-level types keep their SKU; document-level types compare by type only."""
    return {(t, s if t in RECON_TYPES else None) for t, s in pairs}


def predicted(rep: AgentReport, universe: set[str]) -> set[tuple[str, str | None]]:
    return _norm((f.check_name, f.sku) for f in rep.findings if f.check_name in universe and f.severity != "info")


class Scorer:
    """Per-type precision / recall over sets, plus false alarms on sets with no gold issue of this kind."""

    def __init__(self, universe: set[str]):
        self.u = universe
        self.tp: Counter = Counter()
        self.fp: Counter = Counter()
        self.fn: Counter = Counter()
        self.exact = 0
        self.n = 0
        self.clean_sets = 0
        self.clean_false_alarms = 0
        self.other: Counter = Counter()
        self.rows: list[dict] = []

    def add(self, set_id: str, rep: AgentReport) -> bool:
        gold = _norm(expected_types(load_labels(set_id), self.u))
        pred = predicted(rep, self.u)
        for t, _ in pred & gold:
            self.tp[t] += 1
        for t, _ in pred - gold:
            self.fp[t] += 1
        for t, _ in gold - pred:
            self.fn[t] += 1
        for f in rep.findings:
            if f.check_name not in self.u and f.severity != "info":
                self.other[f.check_name] += 1
        self.n += 1
        self.exact += pred == gold
        if not gold:
            self.clean_sets += 1
            self.clean_false_alarms += bool(pred)
        self.rows.append({"set_id": set_id, "gold": sorted(map(list, gold)), "pred": sorted(map(list, pred)),
                          "match": pred == gold})
        return pred == gold

    def report(self, title: str) -> dict:
        print(f"\n{title}: {self.n} sets, exact match {self.exact}/{self.n} ({self.exact / max(self.n, 1):.0%})")
        print(f"  {'type':<18}{'TP':>5}{'FP':>5}{'FN':>5}{'precision':>11}{'recall':>8}")
        out = defaultdict(dict)
        for t in sorted(self.u):
            tp, fp, fn = self.tp[t], self.fp[t], self.fn[t]
            p = tp / (tp + fp) if tp + fp else None
            r = tp / (tp + fn) if tp + fn else None
            out[t] = {"tp": tp, "fp": fp, "fn": fn, "precision": p, "recall": r}
            fmt = lambda v: f"{v:.0%}" if v is not None else "-"  # noqa: E731
            print(f"  {t:<18}{tp:>5}{fp:>5}{fn:>5}{fmt(p):>11}{fmt(r):>8}")
        print(f"  false alarms on sets with no gold issue of this kind: "
              f"{self.clean_false_alarms}/{self.clean_sets}")
        if self.other:
            print(f"  other (non-scored) findings raised: {dict(self.other)}")
        return {"n": self.n, "exact": self.exact, "per_type": out, "clean_sets": self.clean_sets,
                "clean_false_alarms": self.clean_false_alarms, "other": dict(self.other), "rows": self.rows}


def save_result(name: str, data: dict) -> None:
    out = settings.data_dir / "results"
    out.mkdir(exist_ok=True)
    (out / name).write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    print(f"  saved data/results/{name}")
