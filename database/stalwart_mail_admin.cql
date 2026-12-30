-- Tenant-owned mail domain claims and mailbox mappings for Stalwart provisioning.
-- Apply once to an existing VYTRON Cassandra keyspace after a verified backup.

CREATE TABLE IF NOT EXISTS vytron.mail_domain_claims_by_name (
  domain_name text PRIMARY KEY,
  tenant_id uuid,
  verification_token text,
  verification_status text,
  status text,
  stalwart_domain_id text,
  created_at timestamp,
  updated_at timestamp
);

CREATE TABLE IF NOT EXISTS vytron.mail_domains_by_tenant (
  tenant_id uuid,
  domain_name text,
  verification_status text,
  status text,
  verification_token text,
  stalwart_domain_id text,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), domain_name)
);

CREATE TABLE IF NOT EXISTS vytron.mailbox_claims_by_email (
  email text PRIMARY KEY,
  tenant_id uuid,
  mailbox_id uuid,
  status text,
  created_at timestamp,
  updated_at timestamp
);

CREATE TABLE IF NOT EXISTS vytron.mailboxes_by_tenant (
  tenant_id uuid,
  mailbox_id uuid,
  email text,
  domain_name text,
  stalwart_account_id text,
  display_name text,
  quota_bytes bigint,
  status text,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), mailbox_id)
);



-- Shared Team Inbox integration for hosted Stalwart mailboxes.
CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_credentials_by_mailbox (
  tenant_id uuid, mailbox_id uuid, email text, stalwart_account_id text,
  api_key_id text, api_key_cipher text, enabled boolean, email_state text,
  last_sync_at timestamp, created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id))
);
CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_registry_by_shard (
  shard int, tenant_id uuid, mailbox_id uuid, email text,
  stalwart_account_id text, enabled boolean, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id, mailbox_id)
);
CREATE TABLE IF NOT EXISTS vytron.mail_thread_conversations_by_mailbox (
  tenant_id uuid, mailbox_id uuid, thread_id text, conversation_id uuid,
  inbox_bucket text, subject text, external_contact_id text,
  created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), thread_id)
);
CREATE TABLE IF NOT EXISTS vytron.mail_messages_by_mailbox (
  tenant_id uuid, mailbox_id uuid, jmap_email_id text, thread_id text,
  conversation_id uuid, message_id timeuuid, direction text,
  received_at timestamp, synced_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), jmap_email_id)
);
