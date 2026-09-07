-- Nylas mail provider (#140): a third `integrations` provider and a provider
-- thread id on communications. `gmail_message_id` keeps holding the provider's
-- message id for Gmail and Nylas alike (renaming it would touch every reader).
alter table integrations drop constraint if exists integrations_provider_check;
alter table integrations
  add constraint integrations_provider_check check (provider in ('qbo', 'gmail', 'nylas'));

alter table communications add column if not exists thread_id text;
