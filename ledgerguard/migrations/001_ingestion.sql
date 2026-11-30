-- 001: document ingestion from the UI.
-- document_sets now records where a set came from (synthetic generator vs uploaded through the UI),
-- and every uploaded file is fingerprinted (sha256) so a re-upload of the same PDF is noticed.

alter table document_sets add column if not exists source text not null default 'synthetic';  -- synthetic | uploaded
alter table document_sets add column if not exists meta   jsonb not null default '{}'::jsonb;  -- uploader, file names, checks

create table if not exists uploaded_files (
    id           bigserial primary key,
    set_id       text,                         -- for PO / goods receipt / invoice uploads
    contract_id  text,                         -- for contract / amendment uploads
    doc_type     text not null,                -- purchase_order | goods_receipt | invoice | contract | amendment
    file_name    text,                         -- original name (display only; files are stored under fixed names)
    sha256       text not null,
    size_bytes   int,
    pages        int,
    chars        int,
    uploaded_by  text,
    uploaded_at  timestamptz not null default now()
);
create index if not exists idx_uploaded_sha on uploaded_files(sha256);
create index if not exists idx_uploaded_set on uploaded_files(set_id);
