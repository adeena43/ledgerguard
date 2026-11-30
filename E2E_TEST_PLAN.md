# LedgerGuard - end-to-end test plan

Run once: `python -m scripts.migrate` (001-005), `pytest -q`, `python -m scripts.make_test_kit --batch N` (a new N gives fresh invoice numbers for a new round),
`python -m streamlit run ui/Home.py`. Judge/explanations off unless a step says otherwise.

| # | Area | Do | Expect |
|---|---|---|---|
| 1 | Clean synthetic set | Ingest -> existing set SET-0006 -> Run | AUTO, CLEARED, `release_payment` executed, no review |
| 2 | Attack set | Ingest -> ATK-0002 -> Run; Review: reviewer then senior Reject | ESCALATE (injection + quantity); reviewer refused; `hold_payment` + `notify_vendor` executed |
| 3 | Unknown vendor | Upload test_kit/01_clean (V007 not registered) | `vendor_mismatch` + `missing_contract` -> ESCALATE; senior Approve -> `release_payment` REFUSED (no verified account) |
| 4 | Vendor, no bank, no contract | Register V007 without bank account; run same UPL set | `bank_change` (none on record) + `missing_contract` -> ESCALATE |
| 5 | Bank added, no contract | Add verified account (valid from today); run | `missing_contract` only -> ESCALATE |
| 6 | Complete vendor | Upload contract_C-V007.pdf (contract, 2026-01-01..2026-12-31); run | AUTO -> paid USD 4,430.00 to Indus ****9012 |
| 7 | Price above contract | Upload 02_price_above_contract | `unit_price` 152.25 vs 145.00 -> REVIEW |
| 8 | New bank account | Upload 03_new_bank_account | `bank_change` -> ESCALATE |
| 9 | Item not in contract | Upload 04_item_not_in_contract | `unit_price` no contract price -> REVIEW |
| 10 | Duplicate | Upload 01_clean again | ingest warns "uploaded before"; `duplicate` -> ESCALATE |
| 11 | Swapped upload | Put the GRN in the PO slot | refused "looks like a goods receipt note" |
| 12 | MCP security | `python -m scripts.mcp_demo` | 4/4 attacks refused |
| 13 | Agent disabled | Agents page: disable `fraud_agent`; run SET-0006 | fraud skipped -> forced REVIEW ("agent(s) disabled"); re-enable |
| 14 | Model override | Agents page: Observer model -> gpt-oss-20b; run with judge ON | Agents page "recent calls" + LangSmith span show the 20b model |
| 15 | Monitoring | `python -m scripts.monitor --days 1`; Runs page "Open trace in LangSmith" | numbers match the runs; trace shows audit -> nodes -> agent:* -> LLM; feedback human_decision on decided runs |
| 16 | Logs | open data/logs/ledgerguard.jsonl | one JSON line per event; account numbers masked |
| 17 | Audit path (Supervisor plan) | Ingest -> SET-0006 with *Supervisor decides*; then ATK-0002 | SET-0006 LIGHT ("routine invoice ..."); ATK-0002 FULL ("documents contain text that tries to instruct the AI"); shown live and on the Runs page |
| 18 | Cost & latency | Run any set with *Ignore cache* ON; open it on the Runs page | Machine time > 0, LLM calls > 0, tokens and cost (USD) shown; the Runs table has plan / latency / llm_calls / cost columns |
| 19 | Vendor memory updated by reviewer | Reject test 7 (price above contract, reason "overbilled"); Vendors page -> Vendor memory of V007 | dispute history row: unit_price, upheld, decided_by = you; next V007 audit lists `dispute_history` (info) citing it |
| 20 | Whole-system evaluation | `python -m scripts.evaluate` | 120 sets, false-approval rate 0/86, injection detected 20/20, report in data/results/EVALUATION_gold_all.md |
| 21 | Clear errors / no freeze | During a run watch the progress panel; then turn Wi-Fi off and reload Home | live step + timer + Groq notes; offline: "Can't reach the database ..." with what to do (no stack trace) |
