-- 004: agent management layer (settings shared by every process) + LangSmith trace links.

create table if not exists agent_registry (
    name               text primary key,              -- registry name, e.g. extractor, fraud_agent
    enabled            boolean not null default true,
    model              text,                          -- LLM model override (null = default from .env)
    breaker_threshold  int not null default 3,        -- consecutive failures before the circuit opens
    notes              text,
    updated_by         text,
    updated_at         timestamptz not null default now()
);

-- LangSmith: id of the root trace of the audit, so a run in the UI links to its trace
alter table runs add column if not exists trace_id uuid;

-- fast per-agent statistics from the audit log
create index if not exists idx_audit_invoked on audit_log (actor, ts) where event = 'invoked';
