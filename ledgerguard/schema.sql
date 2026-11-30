-- LedgerGuard schema (Supabase Postgres + pgvector).
-- {EMBED_DIM} is filled in by scripts/setup_db.py from .env (EMBED_DIM=1024 for jina-embeddings-v3).

create extension if not exists vector;
create extension if not exists pgcrypto;  -- gen_random_uuid()

-- ============================================================ VENDOR MEMORY (Objective 5)
-- Time-aware: valid_from/valid_to = when the fact was true in the real world,
--             recorded_at        = when WE learned it. Lets us ask "what did we know on date X?"
create table if not exists vendors (
    vendor_id      text primary key,
    name           text not null,
    tax_id         text,
    address        text,
    email          text,
    created_at     timestamptz not null default now()
);

create table if not exists vendor_bank_history (
    id             bigserial primary key,
    vendor_id      text not null references vendors(vendor_id) on delete cascade,
    bank_name      text not null,
    account_number text not null,
    valid_from     date not null,
    valid_to       date,                          -- null = still current
    recorded_at    timestamptz not null default now(),
    source         text not null default 'onboarding',  -- onboarding | verified_change | reviewer
    verified       boolean not null default true
);
create index if not exists idx_bank_vendor on vendor_bank_history(vendor_id, valid_from);

create table if not exists vendor_disputes (
    id             bigserial primary key,
    vendor_id      text not null references vendors(vendor_id) on delete cascade,
    invoice_number text,
    issue_type     text not null,                 -- e.g. price_mismatch, duplicate, bank_change
    outcome        text not null,                 -- upheld | rejected | pending
    decided_at     date,
    recorded_at    timestamptz not null default now(),
    notes          text
);
create index if not exists idx_disputes_vendor on vendor_disputes(vendor_id);

-- ============================================================ CONTRACTS + RETRIEVAL (Objective 2)
create table if not exists contracts (
    contract_id        text primary key,
    vendor_id          text not null references vendors(vendor_id) on delete cascade,
    doc_type           text not null,             -- contract | amendment
    parent_contract_id text references contracts(contract_id),
    title              text,
    effective_from     date not null,
    effective_to       date,
    file_path          text not null,
    created_at         timestamptz not null default now()
);

create table if not exists contract_chunks (
    id             bigserial primary key,
    contract_id    text not null references contracts(contract_id) on delete cascade,
    vendor_id      text not null,
    chunk_index    int  not null,
    section_id     text,                          -- e.g. "3" or "3.2"
    section_title  text,
    page           int  not null,
    text           text not null,
    embedding      vector({EMBED_DIM}),
    created_at     timestamptz not null default now(),
    unique (contract_id, chunk_index)
);
create index if not exists idx_chunks_vendor on contract_chunks(vendor_id);
create index if not exists idx_chunks_embedding on contract_chunks
    using hnsw (embedding vector_cosine_ops);

-- ============================================================ DOCUMENT SETS + INVOICE HISTORY
create table if not exists document_sets (
    set_id         text primary key,              -- e.g. SET-0001
    vendor_id      text references vendors(vendor_id),
    split          text not null default 'dev',   -- dev | test | attack
    folder         text not null,
    labels         jsonb not null default '{}'::jsonb,  -- ground truth from the generator
    created_at     timestamptz not null default now()
);

-- every invoice the system has processed -> duplicate detection
create table if not exists invoices_seen (
    id             bigserial primary key,
    set_id         text,
    vendor_id      text,
    invoice_number text not null,
    invoice_date   date,
    total          numeric(14,2),
    bank_account   text,
    status         text not null default 'pending', -- pending | cleared | rejected
    recorded_at    timestamptz not null default now()
);
create index if not exists idx_inv_vendor_no on invoices_seen(vendor_id, invoice_number);

-- ============================================================ RUNS + FINDINGS
create table if not exists runs (
    run_id         uuid primary key default gen_random_uuid(),
    set_id         text not null,
    config         text not null default 'full',  -- full | no_observer | topk
    status         text not null default 'running', -- running | paused | done | failed
    risk_score     int,
    tier           text,                          -- auto | review | escalate
    decision       text,                          -- cleared | approved | rejected
    result         jsonb,
    latency_ms     int,
    started_at     timestamptz not null default now(),
    finished_at    timestamptz
);
create index if not exists idx_runs_set on runs(set_id);

create table if not exists findings (
    id             bigserial primary key,
    run_id         uuid references runs(run_id) on delete cascade,
    set_id         text not null,
    check_name     text not null,                 -- quantity | unit_price | rate_validity | ...
    severity       text not null,                 -- info | low | medium | high
    message        text not null,
    expected       text,
    actual         text,
    evidence       jsonb not null default '[]'::jsonb, -- [{doc, page, quote}]
    verification   text not null default 'pending', -- pending | verified | rejected | unverified
    created_at     timestamptz not null default now()
);
create index if not exists idx_findings_run on findings(run_id);

-- ============================================================ APPROVALS + SIMULATED ACTIONS (Objectives 6, 7)
create table if not exists approvals (
    approval_id    uuid primary key default gen_random_uuid(),
    run_id         uuid references runs(run_id) on delete cascade,
    set_id         text not null,
    action         text not null,                 -- release_payment | hold_payment | notify_vendor
    approver       text not null,
    role           text not null,                 -- reviewer | senior | system_auto
    decision       text not null,                 -- approved | rejected
    reason         text,
    created_at     timestamptz not null default now()
);
create index if not exists idx_approvals_run on approvals(run_id);

create table if not exists simulated_actions (
    id             bigserial primary key,
    approval_id    uuid references approvals(approval_id),
    run_id         uuid,
    set_id         text,
    action         text not null,
    status         text not null,                 -- executed | refused
    detail         jsonb not null default '{}'::jsonb,
    created_at     timestamptz not null default now()
);

-- ============================================================ AUDIT LOG (governance section 12)
create table if not exists audit_log (
    id             bigserial primary key,
    ts             timestamptz not null default now(),
    run_id         uuid,
    set_id         text,
    actor          text not null,                 -- supervisor | extractor | contract_agent | reconciler
                                                  -- fraud | observer | risk | human | mcp
    event          text not null,
    payload        jsonb not null default '{}'::jsonb
);
create index if not exists idx_audit_run on audit_log(run_id);
