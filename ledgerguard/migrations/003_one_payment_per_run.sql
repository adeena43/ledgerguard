-- 003: at most ONE executed payment decision (release or hold) and ONE vendor notification per audit run,
-- even if two different approvals were recorded for the same run (e.g. a double click or two reviewers).
create unique index if not exists uq_payment_once_per_run
    on simulated_actions (run_id) where status = 'executed' and action in ('release_payment', 'hold_payment');
create unique index if not exists uq_notify_once_per_run
    on simulated_actions (run_id) where status = 'executed' and action = 'notify_vendor';
