-- migrate:up

-- A reviewer may set aside a filing in review whose meeting, read by hand, no
-- index membership covers (BR-82; spec 2026-12-19-too-long-proxies-design.md).
alter table reviews drop constraint reviews_decision_check;
alter table reviews add constraint reviews_decision_check check (
    decision in (
        'approve', 'edit', 'reject', 'fix', 'clear', 'requeue', 'apply_change', 'reject_change',
        'set_aside'
    )
);

-- migrate:down

-- Fails while a 'set_aside' review exists; delete those first.
alter table reviews drop constraint reviews_decision_check;
alter table reviews add constraint reviews_decision_check check (
    decision in (
        'approve', 'edit', 'reject', 'fix', 'clear', 'requeue', 'apply_change', 'reject_change'
    )
);
