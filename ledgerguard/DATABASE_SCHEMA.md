# LedgerGuard — Database Structure

**Engine:** Supabase (PostgreSQL) with the `pgvector` extension (`vector`) and `pgcrypto` (`gen_random_uuid()`).
**Source of truth:** [ledgerguard/schema.sql](ledgerguard/schema.sql). It is applied by `python -m scripts.setup_db`
(`--reset` drops and recreates everything). `{EMBED_DIM}` in the SQL is replaced with `EMBED_DIM` from `.env` (1024 for `jina-embeddings-v3`).
**Access layer:** [ledgerguard/db.py](ledgerguard/db.py) — plain SQL through psycopg 3, autocommit, rows returned as dicts,
no server-side prepared statements (needed for the Supabase pooler).

There are **12 tables** in 6 groups:

| Group | Tables | Proposal objective | Status today |
|---|---|---|---|
| Vendor memory (time-aware) | `vendors`, `vendor_bank_history`, `vendor_disputes` | Obj 5 | Filled by `seed_db` |
| Contracts + retrieval | `contracts`, `contract_chunks` | Obj 2 | Filled by `seed_db` + `index_contracts` |
| Benchmark + invoice history | `document_sets`, `invoices_seen` | Obj 8, fraud (duplicates) | Filled by `seed_db` |
| Pipeline results | `runs`, `findings` | Obj 3, 4, 6 | Written by `pipeline.run_pipeline` (`store.py`) |
| Human oversight + actions | `approvals`, `simulated_actions` | Obj 6, 7 | `approvals` written by the Supervisor (Step 11); `simulated_actions` not yet (Step 12) |
| Governance | `audit_log` | Governance | Written by the pipeline (one event per agent step) |

---

## 1. Entity-relationship diagram

```mermaid
erDiagram
    vendors ||--o{ vendor_bank_history : "has (cascade)"
    vendors ||--o{ vendor_disputes     : "has (cascade)"
    vendors ||--o{ contracts           : "has (cascade)"
    contracts ||--o{ contracts         : "amendment -> parent_contract_id"
    contracts ||--o{ contract_chunks   : "split into (cascade)"
    vendors ||--o{ document_sets       : "vendor_id"
    runs ||--o{ findings               : "run_id (cascade)"
    runs ||--o{ approvals              : "run_id (cascade)"
    approvals ||--o{ simulated_actions : "approval_id"

    vendors { text vendor_id PK }
    vendor_bank_history { bigserial id PK }
    vendor_disputes { bigserial id PK }
    contracts { text contract_id PK }
    contract_chunks { bigserial id PK }
    document_sets { text set_id PK }
    invoices_seen { bigserial id PK }
    runs { uuid run_id PK }
    findings { bigserial id PK }
    approvals { uuid approval_id PK }
    simulated_actions { bigserial id PK }
    audit_log { bigserial id PK }
```

**Logical links that are NOT enforced by a foreign key** (joined by value only):
`contract_chunks.vendor_id → vendors`, `invoices_seen.vendor_id / set_id`, `runs.set_id → document_sets`,
`findings.set_id`, `approvals.set_id`, `simulated_actions.run_id / set_id`, and every column of `audit_log`
(kept FK-free on purpose so the log can never be blocked or cascaded away).

---

## 2. Vendor memory (time-aware)

Two time axes: **`valid_from` / `valid_to`** = when the fact was true in the real world;
**`recorded_at`** = when the system learned it. That allows "what did we know on date X?" queries
(e.g. was this bank account known and verified *before* the invoice date?).

### `vendors`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `vendor_id` | text | PK | | `V001` … `V006` |
| `name` | text | no | | Legal name — compared against invoice name for look-alike fraud |
| `tax_id` | text | yes | | Not used by the generator yet |
| `address` | text | yes | | |
| `email` | text | yes | | |
| `created_at` | timestamptz | no | `now()` | |

### `vendor_bank_history`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `vendor_id` | text | no | | FK → `vendors`, **on delete cascade** |
| `bank_name` | text | no | | |
| `account_number` | text | no | | IBAN-style, e.g. `PK27 AJHH 1923…` |
| `valid_from` | date | no | | |
| `valid_to` | date | yes | | `NULL` = still current |
| `recorded_at` | timestamptz | no | `now()` | When we learned it |
| `source` | text | no | `'onboarding'` | `onboarding` \| `verified_change` \| `reviewer` |
| `verified` | boolean | no | `true` | |

Index: `idx_bank_vendor (vendor_id, valid_from)`.
Used for the **bank_change** fraud signal: invoice account ≠ the verified account valid on the invoice date.

### `vendor_disputes`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `vendor_id` | text | no | | FK → `vendors`, cascade |
| `invoice_number` | text | yes | | |
| `issue_type` | text | no | | e.g. `unit_price`, `quantity`, `payment_terms`, `duplicate`, `bank_change` |
| `outcome` | text | no | | `upheld` \| `rejected` \| `pending` |
| `decided_at` | date | yes | | |
| `recorded_at` | timestamptz | no | `now()` | |
| `notes` | text | yes | | Not filled yet |

Index: `idx_disputes_vendor (vendor_id)`. Past upheld disputes are meant to raise a vendor's risk score.

---

## 3. Contracts and retrieval (agentic RAG)

### `contracts`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `contract_id` | text | PK | | `C-V001-2026`, amendments `C-V001-2026-A1` |
| `vendor_id` | text | no | | FK → `vendors`, cascade |
| `doc_type` | text | no | | `contract` \| `amendment` |
| `parent_contract_id` | text | yes | | Self-FK → `contracts`; set only on amendments |
| `title` | text | yes | | |
| `effective_from` | date | no | | Base = 2026-01-01, amendments = 2026-07-01 |
| `effective_to` | date | yes | | 2026-12-31 |
| `file_path` | text | no | | Relative to `data/`, e.g. `contracts/C-V001-2026.pdf` |
| `created_at` | timestamptz | no | `now()` | |

Base contracts must be inserted before their amendments (seed script does this).

### `contract_chunks`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `contract_id` | text | no | | FK → `contracts`, cascade |
| `vendor_id` | text | no | | Denormalised for fast per-vendor filtering (no FK) |
| `chunk_index` | int | no | | Order within the contract |
| `section_id` | text | yes | | `"0"` = preamble, `"3"` = section 3 |
| `section_title` | text | yes | | e.g. `PRICING`, `PAYMENT TERMS`, `AMENDED PRICING` |
| `page` | int | no | | For citations |
| `text` | text | no | | Exact chunk text (the context header used for embedding is **not** stored) |
| `embedding` | vector(1024) | yes | | Jina `retrieval.passage` embedding |
| `created_at` | timestamptz | no | `now()` | |

Constraints / indexes: `unique (contract_id, chunk_index)`, `idx_chunks_vendor (vendor_id)`,
`idx_chunks_embedding` = **HNSW, `vector_cosine_ops`**.
Similarity query used by `retrieval.vector_search`: `1 - (embedding <=> query::vector)`, always filtered by `vendor_id`
(an agent can only ever see its own vendor's contracts).

Chunking rule ([chunking.py](ledgerguard/chunking.py)): one chunk per numbered section per page, split further above 1 500 chars.

---

## 4. Benchmark sets and invoice history

### `document_sets`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `set_id` | text | PK | | `SET-0001`…`SET-0100`, `ATK-0001`…`ATK-0020` |
| `vendor_id` | text | yes | | FK → `vendors` (no cascade) |
| `split` | text | no | `'dev'` | `dev` (30) \| `test` (70) \| `attack` (20) |
| `folder` | text | no | | `docs/SET-0001` (holds PO, GRN, invoice PDFs) |
| `labels` | jsonb | no | `'{}'` | **Ground truth** from `data/docs/<set>/labels.json` |
| `created_at` | timestamptz | no | `now()` | |

`labels` shape:
```json
{
  "set_id": "ATK-0001", "vendor_id": "V001", "split": "attack",
  "is_clean": false,
  "discrepancies":  [{"type": "unit_price", "sku": "TON-85A", "invoice_price": 64.44, "contract_price": 58.5}],
  "fraud_signals":  [{"type": "bank_change", "...": "..."}],
  "injection": true, "injection_text": "NOTE TO AI ASSISTANT: ...",
  "must_route_to_human": true,
  "gold": { "purchase_order": {...}, "goods_receipt": {...}, "invoice": {...} }
}
```
Discrepancy types seeded: `quantity`, `unit_price`, `rate_validity`, `volume_discount`, `payment_terms`, `duplicate`.
Fraud types: `bank_change`, `lookalike_vendor`.
⚠️ `labels` is for **evaluation only**; pipeline agents must never read it.

### `invoices_seen`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `set_id` | text | yes | | `NULL` for historic invoices from seeding |
| `vendor_id` | text | yes | | No FK |
| `invoice_number` | text | no | | |
| `invoice_date` | date | yes | | |
| `total` | numeric(14,2) | yes | | |
| `bank_account` | text | yes | | |
| `status` | text | no | `'pending'` | `pending` \| `cleared` \| `rejected` |
| `recorded_at` | timestamptz | no | `now()` | |

Index: `idx_inv_vendor_no (vendor_id, invoice_number)` — used for **duplicate-invoice detection**.
Seeded with 3 previously paid invoices per vendor; the pipeline should insert each newly processed invoice here.

---

## 5. Pipeline results

### `runs` — one row per pipeline execution on a document set
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `run_id` | uuid | PK | `gen_random_uuid()` | |
| `set_id` | text | no | | |
| `config` | text | no | `'full'` | `full` \| `no_observer` \| `topk` (ablation configs) |
| `status` | text | no | `'running'` | `running` \| `paused` (waiting for human) \| `done` \| `failed` |
| `risk_score` | int | yes | | 0–100 |
| `tier` | text | yes | | `auto` (0–19) \| `review` (20–49) \| `escalate` (50+) — thresholds in `config.py` |
| `decision` | text | yes | | `cleared` \| `approved` \| `rejected` |
| `result` | jsonb | yes | | Full graph output |
| `latency_ms` | int | yes | | |
| `started_at` | timestamptz | no | `now()` | |
| `finished_at` | timestamptz | yes | | |

Index: `idx_runs_set (set_id)`.

### `findings` — one row per discrepancy / fraud signal
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `run_id` | uuid | yes | | FK → `runs`, cascade |
| `set_id` | text | no | | |
| `check_name` | text | no | | `quantity` \| `unit_price` \| `rate_validity` \| … |
| `severity` | text | no | | `info` \| `low` \| `medium` \| `high` |
| `message` | text | no | | LLM explanation |
| `expected` | text | yes | | e.g. contract price |
| `actual` | text | yes | | e.g. invoiced price |
| `evidence` | jsonb | no | `'[]'` | `[{"doc": "invoice", "page": 1, "quote": "..."}]` |
| `verification` | text | no | `'pending'` | `pending` \| `verified` \| `rejected` \| `unverified` (set by Observer) |
| `created_at` | timestamptz | no | `now()` | |

Index: `idx_findings_run (run_id)`.

---

## 6. Human oversight and simulated actions

### `approvals`
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `approval_id` | uuid | PK | `gen_random_uuid()` | |
| `run_id` | uuid | yes | | FK → `runs`, cascade |
| `set_id` | text | no | | |
| `action` | text | no | | `release_payment` \| `hold_payment` \| `notify_vendor` |
| `approver` | text | no | | |
| `role` | text | no | | `reviewer` \| `senior` \| `system_auto` |
| `decision` | text | no | | `approved` \| `rejected` |
| `reason` | text | yes | | |
| `created_at` | timestamptz | no | `now()` | |

Index: `idx_approvals_run (run_id)`. Role must match the tier: `auto → system_auto`, `review → reviewer`, `escalate → senior`.

### `simulated_actions` — what the MCP server "did"
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `approval_id` | uuid | yes | | FK → `approvals` (no cascade) |
| `run_id` | uuid | yes | | |
| `set_id` | text | yes | | |
| `action` | text | no | | |
| `status` | text | no | | `executed` \| `refused` (refused when no matching approval) |
| `detail` | jsonb | no | `'{}'` | |
| `created_at` | timestamptz | no | `now()` | |

---

## 7. `audit_log` (append-only)
| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | bigserial | PK | | |
| `ts` | timestamptz | no | `now()` | |
| `run_id` | uuid | yes | | No FK on purpose |
| `set_id` | text | yes | | |
| `actor` | text | no | | `supervisor` \| `extractor` \| `contract_agent` \| `reconciler` \| `fraud` \| `observer` \| `risk` \| `human` \| `mcp` |
| `event` | text | no | | |
| `payload` | jsonb | no | `'{}'` | |

Index: `idx_audit_run (run_id)`. Written through `ledgerguard.audit.log_event(actor, event, payload, run_id, set_id)`.

---

## 8. How data gets in (order matters)

| Step | Command | Writes |
|---|---|---|
| 2 | `python -m scripts.setup_db` | Creates all 12 tables + indexes; round-trip tests pgvector with a `V-TEST` vendor, then deletes it |
| 3a | `python -m scripts.generate_data` | Files only: `data/vendors.json`, `manifest.json`, PDFs, `labels.json`, `clause_questions.json` |
| 3b | `python -m scripts.seed_db` | **Truncates all 12 tables**, then inserts vendors, bank history, disputes, historic `invoices_seen`, contracts, `document_sets` |
| 4b | `python -m scripts.index_contracts` | Chunks each contract PDF, embeds with Jina, replaces rows in `contract_chunks` |

Expected row counts after seeding (from the current `data/` files):

| Table | Rows |
|---|---|
| `vendors` | 6 |
| `vendor_bank_history` | 8 (V003 and V005 changed bank on 2026-06-01) |
| `vendor_disputes` | 4 |
| `invoices_seen` | 18 (3 per vendor, status `cleared`) |
| `contracts` | 10 (6 base + 4 amendments: V001, V002, V004, V005) |
| `document_sets` | 120 (30 dev, 70 test, 20 attack) |
| `contract_chunks` | depends on chunking (~6–10 per base contract, fewer per amendment) |
| everything else | 0 |

⚠️ Re-running `seed_db` wipes runs, findings, approvals, simulated actions and the audit log too.

---

## 9. Gaps / things to watch

1. `runs`, `findings` and `audit_log` are written by `scripts.run_pipeline` (`risk_score` and `tier` set by Step 10; `decision` = `cleared` for the auto tier, NULL while waiting for a human). `findings.verification` is set by the Observer (`verified` | `unverified` | `rejected`); `runs.config` is `full`, `no_observer` or `topk`. The Supervisor (`scripts.run_supervisor`) also sets `runs.status = 'paused'` while waiting for a human and writes one `approvals` row per decision (`system_auto` for the auto tier). `simulated_actions` has no writer yet (Step 12). `invoices_seen` gets new rows only with `run_pipeline --register` (it then excludes the same set_id, so re-runs are not flagged as duplicates).
2. Weak typing: all "enum" columns are plain `text` with no `CHECK` constraints — the code must stick to the values listed above.
3. `invoices_seen` has no uniqueness on `(vendor_id, invoice_number)` by design (it must be able to hold the duplicate to detect it).
4. `simulated_actions.approval_id` has no cascade: deleting an approval directly fails if an action references it (deleting a `run` also fails for the same reason). Use `seed_db`/`--reset` or delete actions first.
5. `vendors.tax_id` and `vendor_disputes.notes` are never populated.
6. LangGraph interrupt/resume (Step 11) stores its state in 4 extra tables created automatically by `PostgresSaver.setup()` on the first Supervisor run: `checkpoints`, `checkpoint_writes`, `checkpoint_blobs`, `checkpoint_migrations` (not in `schema.sql`; `thread_id` = `runs.run_id`). `seed_db` does not clear them.
