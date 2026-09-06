-- Contacts sync (#113): QBO customer sync is about to start writing `contacts`
-- rows for the primary billing email. A unique constraint on the natural key
-- lets the sync upsert idempotently instead of duplicating a row every run.
alter table contacts
  add constraint contacts_tenant_customer_email_key unique (tenant_id, customer_id, email);
