-- Bounce detection (#53, sub-issue of #24): the column scan_bounces flips once
-- a delivery-failure DSN is matched back to a send, so diagnosis (#19) and the
-- sync-health screen can tell a bounced communication apart from one that
-- simply has no reply yet. contacts.bounced_at already exists (0001_baseline).
alter table communications add column bounced_at timestamptz;
