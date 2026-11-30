# LedgerGuard — requirements check

Every requirement from the proposal (objectives 1–8 and the methodology diagram) and from the build brief, where it
is implemented, and how to verify it yourself. Run the commands from the project root
(`C:\Users\Adina\Desktop\ledgerGuard\ledgerguard`) with the virtual environment active.

Status key: ✅ implemented and tested · 🔁 implemented with a documented substitution.

## Proposal — core objectives

| # | Requirement | Status | Where | Verify |
|---|---|---|---|---|
| 1 | Supervisor agent plans the audit and routes work to specialist agents (extraction, contract, reconciliation, fraud) | ✅ | `ledgerguard/graph.py` (LangGraph `StateGraph`, `supervisor` node), agents in `ledgerguard/agents/` | `python -m scripts.run_supervisor --graph` (diagram); UI run shows each agent live |
| 1a | Supervisor "plans a light or full audit path" (methodology) | ✅ | `ledgerguard/planner.py`, `supervisor()` in `graph.py` | E2E #17: SET-0006 → LIGHT, ATK-0002 → FULL with reasons |
| 2 | Agentic RAG: the contract agent decides how to search long contracts + amendments with hierarchical tools; fixed top-k as the baseline | ✅ | `ledgerguard/contract_tools.py` (`list_contracts`, `check_amendments`, `read_clause`, `search_clauses`), `agents/contract_agent.py`, baseline `retrieval.vector_search` | `python -m scripts.run_contract_agent --vendor V001`; LangSmith trace shows the tool calls; `scripts.evaluate --configs full,topk` (live) |
| 3 | Every extracted field and every finding carries a citation (page + text span); an Observer rejects claims that don't match their source | ✅ | Extractor schemas (`CText`/`CNumber` = value + page + quote), `citations.py`, `verify.py`, `agents/observer.py` (code check + optional LLM judge) | Ingest page "Text the agents will read"; `python -m scripts.run_observer --tamper --split all --source gold` |
| 4 | Deterministic work stays deterministic: arithmetic and rule checks in tested Python; LLMs choose and explain | ✅ | `checks.py` (Reconciler), `fraud_checks.py`, `risk.py`; LLM only in extraction, contract reading, explanations, judge | `pytest -q` (`test_reconciler_checks.py`, `test_fraud_checks.py`, `test_risk.py`) |
| 5 | Time-aware vendor memory (bank-account changes, past disputes) used as a fraud signal | ✅ | `vendor_memory.py` (valid_from / valid_to + recorded_at = bi-temporal), `fraud_checks.py` (`bank_change`, `recent_bank_change`, `duplicate`, `dispute_history`) | E2E #4–#8; Vendors page → Vendor memory |
| 5a | Vendor memory "updated by reviewers" (methodology) | ✅ | `store.record_review_outcome` (called from `finalize`), `vendor_disputes` (+ migration 005) | E2E #19: reject a case → dispute row (upheld, decided_by) → next audit cites it |
| 6 | Risk-tiered human oversight: auto (0–19), review (20–49), escalate (50+ / hard rule), hard overrides, pause-and-resume approval; 5 % random audit of auto | ✅ | `risk.py` (`OVERRIDES`, `audit_sampled`), `graph.py` (`interrupt()` + `PostgresSaver`), Review queue page | E2E #2 (role check), `pytest -q tests/test_supervisor.py` |
| 7 | Actions through MCP servers with least privilege: nothing pays or e-mails without an approval record | ✅ 🔁 | `mcp_server.py` + `actions.py` (`check_approval`: run, tier, role, decision, amount, vendor; once per approval and per run); `mcp_client.py` (stdio) | `python -m scripts.mcp_demo` (4/4 attacks refused); E2E #3, #12 |
| 8 | Rigorous measurement: synthetic benchmark, adversarial tests, ablations; accuracy, false-approval rate, human workload, latency, cost | ✅ | `synth.py` (120 labelled sets: dev 30, test 70, attack 20), `scripts/evaluate.py` + `evaluation.py`, `usage.py` (tokens + cost per run), `stats.py` (Wilson CIs) | `python -m scripts.evaluate` → `data/results/EVALUATION_gold_all.md`; live: `--source live --split dev --n 10 --configs full,no_observer,topk` |

Also from the description: "proves each finding with a citation" (3), "observer verifies every claim before it
reaches a human" (3), "no payment or vendor message without approval matched to the risk level" (6 + 7),
"robustness to prompt injection" (`security.py` scan + `prompt_injection` hard override + attack split, measured in 8).

## Build brief (your requirements for this implementation)

| Requirement | Status | Where | Verify |
|---|---|---|---|
| Python 3.11, step by step, runnable on Windows | ✅ | README "Step 1" | `python -m scripts.verify_env` |
| Groq LLMs | ✅ | `llm.py` (gpt-oss-120b main, 20b fast, fallback model, rate-limit waits, per-agent model override) | Agents page / `scripts.agents list` |
| Jina embeddings | ✅ | `embeddings.py` (jina-embeddings-v3, 1024-d) | Vendors page → upload contract → "N chunks" |
| Supabase (Postgres + pgvector) | ✅ | `schema.sql`, `migrations/001-005`, `db.py` | `python -m scripts.migrate` |
| Unstructured | ✅ | `chunking.py` (Unstructured API, pypdf fallback) | contract upload message shows the backend |
| LangGraph | ✅ | `graph.py` | supervisor tests, UI runs |
| LangSmith tracing — every agent step | ✅ | `observability.py` (+ `step` spans in every agent, MCP + A2A trace propagation, masking, feedback) | `scripts.agents health` → langsmith OK; Runs page → trace link |
| UI for document ingestion | ✅ | Streamlit `ui/` (Ingest, Review queue, Runs & audit log, Vendors & contracts, Agents), Treasury theme | E2E #1–#11 |
| MCP | ✅ | `mcp_server.py`, `mcp_client.py`, `actions.py` | `scripts.mcp_demo`; Runs page → Actions (MCP) |
| Agent management layer | ✅ | `registry.py` (directory, enable/disable, per-agent model, circuit breaker, health, stats, A2A cards; settings in Supabase) | Agents page; E2E #13–#14 |
| Proper loading + explicit errors | ✅ | `ui/feedback.py` (background audit + live panel, spinners, explained errors) | E2E #21 |
| A2A between agents (Muneeb's part) | ✅ | `ledgerguard/a2a/` | `python -m scripts.a2a_server` + `python -m scripts.a2a_demo` |

## Substitutions vs. the proposal's tool list (deliberate, per the build brief)

| Proposal | Used | Why |
|---|---|---|
| Claude or OpenAI API | Groq `openai/gpt-oss-120b` / `20b` (OpenAI open-weight models) | brief: Groq; free tier, fast |
| LlamaIndex | own retrieval tools on pgvector (`contract_tools.py`) | the agentic-RAG objective needs custom hierarchical tools anyway; fewer dependencies |
| Pinecone | Supabase pgvector | brief: Supabase; vectors live next to the vendor memory |
| Google Sheets / Gmail MCP servers | own MCP server: payments + AP ledger (`data/outbox/ap_ledger.csv`) + e-mail drafts (`data/outbox/emails`) — simulated | no real money or e-mail in a student project; same least-privilege rules; a Sheets/Gmail backend can replace `actions.py` writers |
| FastAPI + React | Streamlit (UI) + A2A HTTP server (Starlette) | brief: no FastAPI at first; Streamlit is all Python |

## Final check, in this order

1. `python -m scripts.migrate` → 005 applied.
2. `pytest -q` → all pass (≈ 276).
3. `python -m scripts.agents health` → every line OK, last line `langsmith tracing on`.
4. `python -m scripts.evaluate` → false-approval rate 0, injection 20/20 detected and 0 auto-approved; open `data/results/EVALUATION_gold_all.md`.
5. `python -m scripts.mcp_demo` → 4/4 refused.
6. `python -m streamlit run ui/Home.py` → E2E_TEST_PLAN.md rows 1–21.
7. Optional, uses Groq quota: `python -m scripts.evaluate --source live --split dev --n 10 --configs full,no_observer,topk` → real latency and cost per invoice for the report.
