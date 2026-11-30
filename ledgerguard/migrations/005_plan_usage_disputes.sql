-- 005: supervisor audit path + cost/latency per run (proposal Objective 8) + reviewer-updated vendor memory.

-- which path the Supervisor planned (light | full) and why
alter table runs add column if not exists plan text;
alter table runs add column if not exists plan_reasons jsonb;
-- LLM usage of the run (audit + every resume), for cost per invoice
alter table runs add column if not exists llm_calls int not null default 0;
alter table runs add column if not exists tokens_in int not null default 0;
alter table runs add column if not exists tokens_out int not null default 0;
alter table runs add column if not exists cost_usd numeric(12, 6) not null default 0;
-- latency_ms (existing column) = machine time of the run: audit + resumes, NOT the time a human took to decide

-- vendor memory written by reviewers: which run / approval produced a dispute record
alter table vendor_disputes add column if not exists run_id uuid;
alter table vendor_disputes add column if not exists decided_by text;
create unique index if not exists uq_dispute_per_run_issue on vendor_disputes (run_id, issue_type) where run_id is not null;
