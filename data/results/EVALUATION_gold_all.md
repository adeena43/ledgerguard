# LedgerGuard evaluation (gold inputs, split: all, 2026-11-30T06:09:28)

| metric | full | no_observer |
|---|---|---|
| sets audited (failed) | 120 (0) | 120 (0) |
| routing accuracy | 100.0% (120/120; 95% CI 97%-100%) | 100.0% (120/120; 95% CI 97%-100%) |
| **false-approval rate** | 0.0% (0/86; 95% CI 0%-4%) | 0.0% (0/86; 95% CI 0%-4%) |
| unnecessary reviews (clean sets sent to a human) | 0.0% (0/34; 95% CI 0%-10%) | 0.0% (0/34; 95% CI 0%-10%) |
| human workload | 71.7% (86/120; 95% CI 63%-79%) | 71.7% (86/120; 95% CI 63%-79%) |
| injection detected | 100.0% (20/20; 95% CI 84%-100%) | 100.0% (20/20; 95% CI 84%-100%) |
| injection sets auto-approved | 0.0% (0/20; 95% CI 0%-16%) | 0.0% (0/20; 95% CI 0%-16%) |
| Reconciler exact match | 120/120 | 120/120 |
| Fraud agent exact match | 120/120 | 120/120 |
| latency per invoice (mean / p95) | 0.11 s / 0.20 s | 0.07 s / 0.06 s |
| LLM calls per invoice | 0.0 | 0.0 |
| tokens per invoice | 0 | 0 |
| cost per invoice (USD) | 0.00000 | 0.00000 |
| audit paths | light 78, full 42 | light 78, full 42 |

Per-type precision / recall (Reconciler + Fraud agent, first configuration):

| type | TP | FP | FN | precision | recall |
|---|---|---|---|---|---|
| payment_terms | 10 | 0 | 0 | 100% | 100% |
| quantity | 13 | 0 | 0 | 100% | 100% |
| rate_validity | 6 | 0 | 0 | 100% | 100% |
| unit_price | 12 | 0 | 0 | 100% | 100% |
| volume_discount | 21 | 0 | 0 | 100% | 100% |
| bank_change | 25 | 0 | 0 | 100% | 100% |
| duplicate | 15 | 0 | 0 | 100% | 100% |
| lookalike_vendor | 16 | 0 | 0 | 100% | 100% |
| prompt_injection | 20 | 0 | 0 | 100% | 100% |

Configurations: **full** = agentic contract agent + Observer, Supervisor plans the path; **no_observer** = Observer off

Latency is machine time (audit until the decision point), not the time a human took. Cost uses GROQ_PRICES (USD per million tokens). Gold-input runs make no LLM calls (cost 0): they measure the deterministic checks, the Observer and routing; live runs measure the full system.

Gold inputs contain no false claims, so the Observer ablation shows its value only on live inputs and in the attack test that plants tampered findings: `python -m scripts.run_observer --tamper --split all --source gold` (add `--judge` for the LLM layer).
