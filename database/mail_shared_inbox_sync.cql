-- Encrypted per-mailbox read-only Stalwart API key plus global worker discovery.
CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_credentials_by_mailbox (
  tenant_id uuid,
  mailbox_id uuid,
  email text,
  stalwart_account_id text,
  api_key_id text,
  api_key_cipher text,
  enabled boolean,
  email_state text,
  last_sync_at timestamp,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id))
);

CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_registry_by_shard (
  shard int,
  tenant_id uuid,
  mailbox_id uuid,
  email text,
  stalwart_account_id text,
  enabled boolean,
  created_at timestamp,
  PRIMARY KEY ((shard), tenant_id, mailbox_id)
);

-- JMAP thread to VYTRON conversation mapping. One mailbox/account per partition.
CREATE TABLE IF NOT EXISTS vytron.mail_thread_conversations_by_mailbox (
  tenant_id uuid,
  mailbox_id uuid,
  thread_id text,
  conversation_id uuid,
  inbox_bucket text,
  subject text,
  external_contact_id text,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), thread_id)
);

-- Replay-safe JMAP Email ID mapping. message_id is the canonical VYTRON timeuuid.
CREATE TABLE IF NOT EXISTS vytron.mail_messages_by_mailbox (
  tenant_id uuid,
  mailbox_id uuid,
  jmap_email_id text,
  thread_id text,
  conversation_id uuid,
  message_id timeuuid,
  direction text,
  received_at timestamp,
  synced_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), jmap_email_id)
);
