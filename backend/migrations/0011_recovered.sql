-- $ recovered attribution (#32). Written once, inside apply_match, when a case
-- closes via PAID and the attribution rule holds (engine/matching.py). Never
-- re-derived: the stored value is the audit-defensible number. Safe on
-- existing rows: every pre-existing case simply carries 0.
alter table collection_cases add column recovered_cents bigint not null default 0;
