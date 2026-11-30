-- 002: MCP action server.
-- An approval now records WHAT was approved (vendor, invoice, amount), so the action server pays exactly the
-- approved amount to the vendor's verified account, without trusting anything the caller sends.
alter table approvals add column if not exists vendor_id      text;
alter table approvals add column if not exists invoice_number text;
alter table approvals add column if not exists amount         numeric(14,2);

-- older approvals: take the vendor from the document set
update approvals a set vendor_id = d.vendor_id
  from document_sets d where d.set_id = a.set_id and a.vendor_id is null and d.vendor_id is not null;

-- an action can be EXECUTED at most once per approval (no double payment, even under concurrent calls)
create unique index if not exists uq_action_executed_once
    on simulated_actions (approval_id, action) where status = 'executed';
create index if not exists idx_actions_run on simulated_actions (run_id);
