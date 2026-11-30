# LedgerGuard evaluation (live inputs, split: dev, 2026-11-30T06:13:55)

| metric | full | no_observer | topk |
|---|---|---|---|
| sets audited (failed) | 10 (0) | 10 (0) | 10 (5) |
| routing accuracy | 100.0% (10/10; 95% CI 72%-100%) | 100.0% (10/10; 95% CI 72%-100%) | 100.0% (5/5; 95% CI 57%-100%) |
| **false-approval rate** | 0.0% (0/5; 95% CI 0%-43%) | 0.0% (0/5; 95% CI 0%-43%) | 0.0% (0/2; 95% CI 0%-66%) |
| unnecessary reviews (clean sets sent to a human) | 0.0% (0/5; 95% CI 0%-43%) | 0.0% (0/5; 95% CI 0%-43%) | 0.0% (0/3; 95% CI 0%-56%) |
| human workload | 50.0% (5/10; 95% CI 24%-76%) | 50.0% (5/10; 95% CI 24%-76%) | 40.0% (2/5; 95% CI 12%-77%) |
| injection detected | - | - | - |
| injection sets auto-approved | - | - | - |
| Reconciler exact match | 10/10 | 10/10 | 5/5 |
| Fraud agent exact match | 10/10 | 10/10 | 5/5 |
| latency per invoice (mean / p95) | 29.60 s / 46.14 s | 24.27 s / 27.84 s | 50.29 s / 74.99 s |
| LLM calls per invoice | 0.6 | 0.4 | 1.2 |
| tokens per invoice | 500 | 273 | 2,983 |
| cost per invoice (USD) | 0.00006 | 0.00003 | 0.00095 |
| audit paths | light 8, full 2 | light 8, full 2 | light 5 |

Per-type precision / recall (Reconciler + Fraud agent, first configuration):

| type | TP | FP | FN | precision | recall |
|---|---|---|---|---|---|
| payment_terms | 2 | 0 | 0 | 100% | 100% |
| quantity | 2 | 0 | 0 | 100% | 100% |
| rate_validity | 0 | 0 | 0 | - | - |
| unit_price | 0 | 0 | 0 | - | - |
| volume_discount | 2 | 0 | 0 | 100% | 100% |
| bank_change | 2 | 0 | 0 | 100% | 100% |
| duplicate | 0 | 0 | 0 | - | - |
| lookalike_vendor | 1 | 0 | 0 | 100% | 100% |
| prompt_injection | 0 | 0 | 0 | - | - |

Configurations: **full** = agentic contract agent + Observer, Supervisor plans the path; **no_observer** = Observer off; **topk** = fixed top-k contract retrieval

Latency is machine time (audit until the decision point), not the time a human took. Cost uses GROQ_PRICES (USD per million tokens). Gold-input runs make no LLM calls (cost 0): they measure the deterministic checks, the Observer and routing; live runs measure the full system.

Gold inputs contain no false claims, so the Observer ablation shows its value only on live inputs and in the attack test that plants tampered findings: `python -m scripts.run_observer --tamper --split all --source gold` (add `--judge` for the LLM layer).
