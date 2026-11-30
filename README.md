# LedgerGuard

Multi-agent invoice & contract reconciliation (FAST NUCES, Agentic AI project).
Stack: Python · LangGraph · Groq (`openai/gpt-oss-120b`) · Jina embeddings · Supabase (Postgres + pgvector)
· Unstructured (contract chunking) · pypdf (parsing + citations) · LangSmith (tracing) · MCP · Streamlit (UI) · pytest.

**Proposal coverage:** see [REQUIREMENTS_CHECK.md](REQUIREMENTS_CHECK.md) - every objective and methodology box,
where it is implemented, and the command that proves it. End-to-end UI checks: [E2E_TEST_PLAN.md](E2E_TEST_PLAN.md).
**Deployment** (Streamlit Community Cloud or Hugging Face Spaces, password-protected): [DEPLOY.md](DEPLOY.md).

## Build plan (one step at a time)

| Step | What | Proposal ref |
|---|---|---|
| 1 | Environment, dependencies, keys, `verify_env` | Tools (s.7) |
| 2 | Supabase schema: vendor memory, contract chunks (pgvector), invoices, audit log, approvals | Obj 5, 7 |
| 3 | Synthetic document generator (PO, GRN, invoice, contracts + amendments, seeded discrepancies, injection cases, labels) | Phase 2, Obj 8 |
| 4 | Parsing (PyMuPDF, page + span) and contract chunking/indexing (Unstructured + Jina -> pgvector) | Phase 3, Obj 2 |
| 5 | Extractor agent: Pydantic records with a citation per field | Obj 3 |
| 6 | Contract agent: list_sections / search / read_clause / amendments tools + fixed top-k baseline | Obj 2 |
| 7 | Reconciler: deterministic checks + unit tests, LLM only explains | Obj 4 |
| 8 | Fraud signals + time-aware vendor memory | Obj 5 |
| 9 | Observer: span check in code + separate LLM support judge, retry once | Obj 3 |
| 10 | Risk score, tiers, hard overrides | Obj 6 |
| 11 | LangGraph supervisor graph + interrupt/resume approval + LangSmith | Obj 1, 6 |
| 12 | Local MCP server: simulated actions that require an approval record + audit log | Obj 7 |
| 13 | Evaluation: whole-system benchmark + ablations, attack cases, metrics with Wilson CIs (`scripts.evaluate`) | Obj 8 |
| 14 | Streamlit UI: ingestion, review queue, runs, vendors & contracts, agents | Phase 6 |

## Step 1 — setup (Windows / VS Code, PowerShell)

```powershell
cd ledgerguard
py -3.12 -m venv .venv            # 3.11 also fine
.\.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env            # then fill in the keys
python -m scripts.verify_env      # add --debug for full tracebacks
```

Always run scripts from the project root with `python -m scripts.<name>`.

## Steps 7–8 — Reconciler and Fraud agents

Both agents detect problems with **deterministic, unit-tested Python**; the LLM only explains what code found
(it never sees raw document text). Each returns an `AgentReport` of `Finding`s with evidence citations.

| Agent | Code | Checks |
|---|---|---|
| Reconciler | `agents/reconciler.py`, `checks.py` | references, contract term, unordered item, quantity vs GRN, unit price, rate validity (amendments by PO date), volume discount, line/total arithmetic, payment terms, due date |
| Fraud | `agents/fraud.py`, `fraud_checks.py`, `vendor_memory.py` | bank change (time-aware: valid on invoice date AND recorded by then), look-alike vendor name, vendor mismatch, duplicate invoice number, prompt injection; context: recent bank change, dispute history |

```powershell
pytest -q                                                         # 150 tests, no API keys / DB needed
python -m scripts.run_reconciler --eval --split all --source gold # oracle inputs, no API calls
python -m scripts.run_fraud --eval --split all --source gold --memory json
python -m scripts.run_reconciler --set SET-0002                   # live: Extractor + Contract agent (cached)
python -m scripts.run_fraud --set SET-0002                        # live: Supabase vendor memory
python -m scripts.run_pipeline --set SET-0002                     # all 4 agents -> runs / findings / audit_log
python -m scripts.run_pipeline --eval --split dev --n 5 --no-llm
```
`--source gold` builds perfect inputs from `labels.json` (evaluation only: `ledgerguard/gold.py`); `--source live`
uses the real agents. Extractions are cached in `data/cache/extractions/`, contract terms in `data/cache/contract_terms/`.

## Step 9 — Observer agent

`agents/observer.py` verifies every finding before a human sees it:
1. **Code** (`verify.py`): each quote exists on the cited page (wrong pages are repaired), vendor-memory evidence
   exists in the database, the finding's values and SKU appear in the right evidence. Failure -> `rejected`.
2. **LLM support judge**: a separate model reads only the claim + quoted evidence. If it says "not supported",
   a second model judges once more: both no -> `rejected`, disagree -> `unverified`, yes -> `verified`.
   Prompt-injection findings never go to the judge (their evidence is the attack text).

Any `rejected`/`unverified` finding forces human review. Status is stored in `findings.verification`.

```powershell
python -m scripts.run_observer --eval --split all --source gold          # real findings: 0 false rejections
python -m scripts.run_observer --tamper --split all --source gold        # planted fakes, code layer
python -m scripts.run_observer --tamper --split dev --n 5 --source gold --judge   # + LLM judge (Groq)
python -m scripts.run_pipeline --set SET-0002 --no-llm --judge           # full pipeline incl. Observer
python -m scripts.run_pipeline --eval --split dev --no-llm --no-observer # ablation config
```

## Step 10 — Risk score, tiers, hard overrides

`ledgerguard/risk.py` (pure code): a 0–100 score built from listed points (findings, % overbilled, Observer doubts,
extraction quality, vendor history), then tiers **0–19 auto** (system clears) · **20–49 review** (reviewer) ·
**50+ escalate** (senior). Hard overrides set a minimum tier: any medium/high finding or unverifiable claim -> review;
bank change, look-alike/mismatched vendor, duplicate, prompt injection or invoice >= USD 25,000 -> senior.
A deterministic 5% audit sample sends some auto sets to a reviewer. Stored in `runs.risk_score`, `runs.tier`,
`runs.decision` (`cleared` for auto; NULL = waiting for a human until step 11).

```powershell
python -m scripts.run_risk --set ATK-0001 --source gold        # score breakdown
python -m scripts.run_risk --eval --split all --source gold    # false approvals / workload with Wilson 95% CIs
python -m scripts.run_risk --eval --split dev                  # on the live agents' (cached) outputs
```

## Step 11 — LangGraph Supervisor, agent management layer, A2A

**Supervisor** (`ledgerguard/graph.py`): a LangGraph `StateGraph`. The `supervisor` node plans the audit and routes
to `extract -> contract -> reconcile -> fraud -> observe -> assess_risk`; auto-tier sets go to `finalize`,
review/escalate sets go to `request_approval -> human_approval`, which calls `interrupt()` and **pauses**.
Right after extraction the Supervisor **plans a light or full audit path** (`ledgerguard/planner.py`): FULL for
high-value invoices (>= `HIGH_VALUE_THRESHOLD`), vendors not in the vendor master, bank accounts that are not verified
on record for the invoice date, or documents with injected instructions; LIGHT otherwise. Both paths run every
deterministic check; FULL adds the Observer's LLM support judge and LLM explanations (live runs). UI: *Audit path*
(Supervisor decides / always light / always full). Each audit and resume is metered (`ledgerguard/usage.py`): machine
time, LLM calls, tokens and cost are added to the run (Runs page). A human decision **updates vendor memory**: a
rejected invoice stores its findings as *upheld* disputes in `vendor_disputes` (the Fraud agent cites them on that
vendor's next invoices as `dispute_history`); an approval despite findings stores them as *rejected* disputes.
State is checkpointed in Supabase (`PostgresSaver`; thread_id = `runs.run_id`), so a decision can be given later from
another process. The approver's role must match the tier (review: reviewer/senior, escalate: senior); wrong roles are
refused and the run pauses again. Every decision is written to `approvals`. Traced in LangSmith as `audit:<set_id>`.

**Agent management layer** (`ledgerguard/registry.py`): one registry for all agents (metadata, version, model, tools,
skills), enable/disable switches (`data/agent_config.json`), health checks, metrics, and an `invoked` audit event
per call. The Supervisor calls agents only through it. Disabling an optional agent (fraud, observer) skips it and
forces the set to human review; disabling a required one fails the audit cleanly.

**A2A** (`ledgerguard/a2a/`): every agent is an A2A agent: Agent Cards, JSON-RPC 2.0 `message/send`, `tasks/get`,
`tasks/cancel`, task states, Text/Data parts, optional bearer token (`A2A_TOKEN`). Human approval surfaces as an
`input-required` task answered on the same task id. With `AGENT_TRANSPORT=a2a` the Supervisor calls every
specialist over A2A. Streaming and push notifications are not implemented (declared `false` in the cards).

```powershell
python -m scripts.run_supervisor --set ATK-0001            # live: pauses for a senior
python -m scripts.run_supervisor --pending
python -m scripts.run_supervisor --resume <run_id> --decision rejected --approver "Muneeb" --role senior --reason "..."
python -m scripts.run_supervisor --eval --split all --offline   # 120 sets through the graph, simulated human
python -m scripts.run_supervisor --graph                     # Mermaid diagram
python -m scripts.agents list | health | stats | card observer | disable fraud_agent | enable fraud_agent
python -m scripts.a2a_server                                 # terminal 1
python -m scripts.a2a_demo                                   # terminal 2
python -m scripts.run_supervisor --set SET-0002 --transport a2a   # supervisor -> specialists over A2A
```

## UI — document ingestion, review queue, runs, vendors & contracts

```powershell
pip install -r requirements.txt          # streamlit >= 1.40
python -m scripts.migrate                # once: adds document_sets.source/meta + uploaded_files
streamlit run ui/Home.py                 # opens http://localhost:8501
pytest -q tests/test_ingest.py           # ingestion tests (offline)
```

| Page | What it does |
|---|---|
| Home | counts (sets, runs, waiting, cleared, approved/rejected, failed) + latest runs |
| 1 Ingest documents | upload PO + goods receipt + invoice PDFs (or pick an existing set) -> validation (PDF, text layer, size, slot check, duplicate file by sha256) -> prompt-injection pre-scan -> preview of the text the agents read -> run the LangGraph audit with **live step-by-step progress** -> result (tier, score, overrides, findings + evidence) |
| 2 Review queue | paused audits: findings with evidence and Observer status, risk breakdown, documents; approve / reject with name, role and reason -> `resume_audit` (wrong role is refused and the run stays paused) |
| 3 Runs & audit log | every run with filters; findings, approvals, audit-log timeline (incl. agent `invoked` events), raw result |
| 4 Vendors & contracts | register a vendor + verified bank account; record a verified bank change; upload a contract or amendment -> stored, chunked, embedded (Jina) and indexed (pgvector); the vendor's contract-terms cache is cleared |

Uploaded sets are named `UPL-0001`, ... and stored in `data/docs/UPL-NNNN/` under fixed names. Only text PDFs are
supported (no OCR). Roles in the review queue are self-declared (no login in this prototype); the graph enforces
that the role matches the tier and records the approver in `approvals` and `audit_log`.

## MCP action server (Objective 7)

After every decision the Supervisor's **`act`** step executes it through a local **MCP server**
(`ledgerguard/mcp_server.py`, MCP Python SDK 1.x or 2.x, stdio transport):

| Tool | Needs | Effect (simulated, files in `data/outbox/`) |
|---|---|---|
| `release_payment(run_id, approval_id)` | an **approved** approval for this run, role matching the tier | payment instruction for the **approved amount** to the vendor's **verified account on record**; invoice registered as `cleared` |
| `hold_payment(run_id, approval_id)` | a **rejected** approval for this run | hold; invoice registered as `rejected` (re-submission = duplicate) |
| `notify_vendor(run_id, approval_id, note)` | any approval for this run | e-mail **draft** to the vendor address on record, listing the problems |
| `list_pending_approvals()`, `get_run(run_id)`, `vendor_profile(vendor_id)` | - | read-only; account numbers masked |

Security: the server re-checks the approval itself (exists, same run, decision matches the action, role >= tier,
not executed before); the caller only passes ids, so amounts/accounts/e-mails can never come from an agent or an
invoice; a partial unique index makes a second execution impossible; every executed **and refused** attempt is
in `simulated_actions` + `audit_log` (actor `mcp`) and `data/outbox/ap_ledger.csv`.

```powershell
python -m scripts.migrate                 # 002_mcp_actions.sql
pytest -q tests/test_actions.py
python -m scripts.mcp_demo                # MCP handshake + attack attempts that must all be refused
python -m scripts.run_supervisor --set SET-0001                     # auto tier -> act: release_payment
python -m scripts.run_supervisor --set ATK-0002                     # pauses; then decide in the UI review queue
npx @modelcontextprotocol/inspector python -m scripts.mcp_server    # optional: browse the tools (needs Node.js)
```
Steps are now `... assess_risk -> act -> finalize` (auto) and `... request_approval -> human_approval -> act ->
finalize` (human). `MCP_TRANSPORT=inprocess` calls the same tools without a subprocess (faster bulk runs).
The registry lists the server as the `action_server` service (`scripts.agents disable action_server` skips actions).

## Agent management layer (v2)

`ledgerguard/registry.py` is the single entry point for every agent call (the Supervisor never calls an agent
directly). For each call it:
1. refuses **disabled** agents, and agents whose **circuit breaker** is open (N consecutive failures, default 3,
   paused for 120 s, then one trial call);
2. applies the agent's **model override** (e.g. run the Observer on `gpt-oss-20b`) only for that call;
3. routes the call **locally or over A2A**;
4. wraps it in a **LangSmith span** `agent:<name>` (version, kind, model, transport, set/run ids; bank accounts
   masked);
5. records an `invoked` event (ms, ok, error, model) in `audit_log` and in `data/logs/ledgerguard.jsonl`.

Settings live in Supabase (`agent_registry`, migration 004) and are shared by the UI, CLI, A2A and MCP
processes; every change is an `agent_config_changed` audit event (who, before, after). Optional agents that are
disabled or tripped are skipped and the set is forced to human review; required ones make the audit fail fast.

```powershell
python -m scripts.agents list | health | stats --days 7 | calls extractor | card observer
python -m scripts.agents disable fraud_agent | enable fraud_agent
python -m scripts.agents model observer openai/gpt-oss-20b   |   model observer default
python -m scripts.agents threshold extractor 5   |   reset extractor
```
UI: **Agents** page (table with breaker state, success %, avg/p95 latency; per-agent settings, health check,
recent calls, A2A card).

## Logging & monitoring (LangSmith + Supabase + local log)

**Turn tracing on** in `.env` (all four lines; restart Streamlit / the script afterwards, settings are read at start):
```
LANGSMITH_TRACING=true          # without this line NOTHING is traced (agents, graph and LLM calls)
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_PROJECT=ledgerguard
LANGSMITH_ENDPOINT=https://api.smith.langchain.com     # EU accounts: https://eu.api.smith.langchain.com
```
Check: `python -m scripts.agents health` (last line: langsmith OK, tracing on).

**What one audit looks like in LangSmith** (one trace per audit, `resume:<set>` per human decision, grouped by
`thread_id` = run id in the Threads view):
```
audit:<set_id>                                   root (tags set:..., phase:audit; metadata db_run_id, thread_id)
├─ supervisor / extract / contract / ... act     LangGraph nodes
│  └─ agent:<name>                               registry call: version, model, transport, breaker
│     ├─ extractor_agent → parse_pdf ×3, prompt_injection_scan, extract_document → ChatGroq (LLM)
│     │  (or extraction_cache_hit: no LLM call this run)
│     ├─ contract_agent → contract_tool_loop → ChatGroq ↔ tools (list_contracts, read_clause, search_clauses
│     │  → contract_vector_search [retriever] → jina_embed) → contract_citation_check
│     │  (or contract_terms_cache_hit)
│     ├─ reconciler_agent → reconcile_checks      output: every check → pass | findings
│     ├─ fraud_agent → fraud_checks               output: every check → pass | findings
│     ├─ observer_agent → verify_finding ×N (→ LLM judge if on)
│     ├─ risk_scoring                             score, tier, overrides, components
│     └─ mcp:<tool> (client) + mcp_server:<tool>  the MCP subprocess joins the same trace
└─ groq_rate_limit_wait / groq_model_switch      when Groq throttles
```
To see the LLM and tool steps of the Extractor and Contract agent even for a set/vendor already processed, turn on
**Ignore cache** (UI) or `--refresh` (`scripts.run_supervisor`); otherwise the trace shows a `*_cache_hit` span.

| Layer | What is recorded |
|---|---|
| LangSmith traces | the tree above; tags `set:...`, `agent:...`, `phase:...`, `mcp`, `step` |
| LangSmith feedback | on the audit trace: `human_decision` (1 approved / 0 rejected + approver, role, reason), `risk_tier`, `risk_score`, `auto_cleared`, `observer_rejected`, `prompt_injection_detected` |
| Supabase `runs.trace_id` | links every run to its LangSmith trace (Runs page: audit trace + one link per decision trace) |
| Supabase `audit_log` | every step, agent call, decision, MCP action, config change (append-only) |
| `data/logs/ledgerguard.jsonl` | local JSON-lines mirror of all of the above (works without DB / LangSmith) |

Bank-account numbers are masked (`PK45 **** 9012`) in everything sent to LangSmith: our spans mask their
inputs/outputs, and all traces (LLM prompts included) go through a LangSmith client with an anonymizer
(`LANGSMITH_MASK_ACCOUNTS=true`, default). For real documents also consider LangSmith's data-retention controls.

```powershell
python -m scripts.monitor --days 7          # operations + agents + LangSmith traces + LLM usage per model
python -m scripts.maintenance --stale 30    # runs stuck in 'running' -> failed
```
UI: the **Runs & audit log** page links every run to its LangSmith traces; the **Agents** page shows per-agent
calls, latency and errors. `scripts.monitor` prints the full operations + LangSmith summary in the terminal.

## Evaluation (Objective 8)

`scripts/evaluate.py` sends every benchmark set through the **whole LangGraph system** (as the app does, nothing saved,
no MCP action) for several configurations and writes one report:
`data/results/EVALUATION_<source>_<split>.md` (+ `.json` with every row).

| metric | meaning |
|---|---|
| routing accuracy | human-or-not decision agrees with the gold label |
| **false-approval rate** | gold says a human must look, the system auto-cleared it (target 0) |
| unnecessary reviews | clean sets sent to a person |
| human workload | share of invoices sent to review / escalate |
| injection robustness | injected sets detected, and never auto-approved |
| precision / recall per check | Reconciler + Fraud agent types against the gold labels |
| latency | machine time per invoice (mean, p95), excluding human waiting |
| cost per invoice | LLM calls, tokens and USD at `GROQ_PRICES` |

```powershell
python -m scripts.evaluate                                        # offline, gold inputs, all 120 sets, no LLM (~1 min)
python -m scripts.evaluate --split attack                         # the 20 adversarial sets
python -m scripts.evaluate --source live --split dev --n 10 --configs full,no_observer,topk   # live (uses quota)
python -m scripts.run_observer --tamper --split all --source gold # Observer vs planted / tampered findings
```
Configurations: `full` (as shipped), `no_observer`, `topk` (fixed top-k contract retrieval), `light` / `fullpath`
(forced audit path). Offline (gold) runs measure the deterministic checks, the Observer and routing at zero cost;
live runs add extraction and contract-agent errors, latency and real token cost.
