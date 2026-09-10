-- Which provider actually sent each outbound message (#207).
--
-- `gmail_message_id` holds Gmail's id or Nylas's, and `thread_id` is populated
-- by BOTH senders (gmail_send.py reads `threadId` off the Gmail response and
-- the write is shared by both branches) — so neither column can tell the two
-- apart. Both pollers were picking their work with a null-check and therefore
-- claiming each other's rows: gmail_poll handed Nylas ids to the Gmail API,
-- which answers 400, and the raise aborted the whole pass for every thread the
-- tenant owns. One Nylas send stopped a tenant ingesting Gmail replies at all,
-- for as long as that row existed. nylas_poll had the same bug mirrored.
--
-- Backfill from the audit trail rather than a column heuristic: `email_sent`
-- rows are written in the same transaction as the `communications` update
-- (gmail_send.py), so every outbound row with a message id has one, and
-- `mail_provider` was only ever added to that payload by the Nylas commit —
-- so a row without the key predates Nylas and is necessarily Gmail.
alter table communications add column if not exists mail_provider text;

update communications c
   set mail_provider = coalesce(a.after ->> 'mail_provider', 'gmail')
  from audit_log a
 where a.entity_type = 'communication'
   and a.entity_id = c.id
   and a.action = 'email_sent'
   and c.mail_provider is null;

-- Anything still null was never sent through gmail_send (a draft, a rejected
-- one, or a directly-seeded row). Readers treat null as Gmail — it was the only
-- sender before this column — so only an explicit 'nylas' is filtered out.
-- Every real Nylas send sets the column, so no Nylas row can hide behind null.
alter table communications drop constraint if exists communications_mail_provider_check;
alter table communications
  add constraint communications_mail_provider_check
  check (mail_provider is null or mail_provider in ('gmail', 'nylas'));
