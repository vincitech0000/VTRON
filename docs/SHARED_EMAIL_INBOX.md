# VYTRON shared email Inbox integration

## What it does

Hosted Stalwart mailboxes are synchronized into VYTRON's existing Team Inbox as the `email` channel. The separate `/app/mail` mailbox workspace remains available for folders, search, compose/send, and attachments. Team Inbox keeps conversation assignment, status, priority, internal notes, and the existing channel filters.

The sync imports:
- Incoming messages from each mailbox's Inbox.
- Messages sent from the mailbox's Sent folder.
- Multiple messages that share a Stalwart JMAP Thread ID into one VYTRON conversation.
- Plain-text message bodies, address metadata, subject, timestamps, and attachment metadata.

The sync does not move/delete mail or change Stalwart folder/flag/read status. Messages are imported read-only. Replies can be sent from the separate VYTRON Mail workspace; subsequent Sent-folder synchronization adds the sent copy to the matching Team Inbox thread.

## Data flow

```text
Stalwart mailbox
   |  read-only, per-mailbox JMAP API key
   v
VYTRON email-inbox-sync-worker (single replica)
   |  Email/changes + initial Inbox/Sent query
   v
Cassandra import ledger
   |  JMAP Email ID -> VYTRON message ID
   |  JMAP Thread ID -> VYTRON conversation ID
   v
Existing conversations_by_* and messages_by_conversation
   |
   v
VYTRON Team Inbox (channel=email)

Separate experience: /app/mail continues using the owner's mailbox sign-in session.
```

Cassandra remains the system of record for VYTRON conversations/messages. Stalwart remains the source of truth for mail content and delivery.

## Stalwart key model and permissions

VYTRON does not store mailbox passwords for background processing. During mailbox provisioning, VYTRON's server-side Stalwart management identity creates a separate API key on the target mailbox account via `x:ApiKey/set`. This key is limited using `CredentialPermissions.Replace` to:
- `authenticate`
- `jmapMailboxGet`
- `jmapEmailGet`
- `jmapEmailQuery`
- `jmapEmailChanges`

It cannot send, update, delete, flag, or move messages. The secret is returned once by Stalwart, Fernet-encrypted, then stored in `mailbox_sync_credentials_by_mailbox`. The key ID and ciphertext are persisted; plaintext is never written to Cassandra, logs or browser responses.

The Stalwart management API key used by VYTRON must belong to a System Administrator (or an account explicitly delegated the required privileges) and must hold:
- `impersonate` and `sysApiKeyCreate` to create a key for the target mailbox account.
- `sysApiKeyQuery`, `sysApiKeyGet`, and `sysApiKeyDestroy` to remove an orphaned VYTRON sync key safely when provisioning is retried.

Stalwart documents that API keys act as their owning account, not as an arbitrary target user. VYTRON therefore creates a mailbox-owned API key through an administrator JMAP call with the target `accountId`; it does not use the management API key to impersonate mail access at runtime. See [Stalwart account credentials](https://www.stalw.art/docs/auth/accounts/manage/), [API keys](https://stalw.art/docs/ref/object/api-key/) and [permissions](https://stalw.art/docs/ref/permissions/).

## Configuration

Generate a dedicated Fernet key for mailbox sync-key encryption:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set these API and worker environment variables in the same protected deployment secret store / `.env`:

```dotenv
STALWART_API_URL=https://mail.your-domain.example
STALWART_API_TOKEN=<system-administrator-management-api-key>
VYTRON_MAIL_SYNC_KEY=<generated-fernet-key>
VYTRON_MAIL_SYNC_POLL_SECONDS=30
```

The same `VYTRON_MAIL_SYNC_KEY` must be available to both the FastAPI API and the sync worker. Rotating it without re-encrypting existing sync credentials disables background sync until each mailbox is re-enabled or the credentials are re-encrypted. Do not put either key in frontend environment variables.

## Cassandra schema migration

Fresh installs receive all four tables through `database/schema.cql`. Existing installs should take a verified Cassandra backup, pull the repository, then run the schema-init Compose service:

```powershell
docker compose up --force-recreate --no-deps schema-init
```

The tables are also included in `database/stalwart_mail_admin.cql` for deployments that apply the mail migration independently:
- `mailbox_sync_credentials_by_mailbox`: encrypted API key, JMAP account ID, and email state.
- `mailbox_sync_registry_by_shard`: bounded 16-shard global worker discovery index.
- `mail_thread_conversations_by_mailbox`: JMAP thread to VYTRON conversation mapping.
- `mail_messages_by_mailbox`: JMAP email ID to VYTRON message idempotency mapping.

The migration is additive and does not alter or delete existing messages or mailboxes.

## Provision and enable synchronization

New mailbox provisioning creates a read-only sync API key automatically. Existing mailboxes created before this feature can be enabled from Workspace Settings → Mail hosting → Mailboxes → **Enable shared Inbox**, or via:

`POST /v1/mailboxes/{mailbox_id}/enable-inbox-sync`

The endpoint is workspace-owner-only and reuses the existing Stalwart account. It does not require the mailbox password.

If Stalwart refuses key creation, check the management API account permissions above. The mailbox may already exist in Stalwart; retry provisioning or use Enable shared Inbox after correcting the management key permissions. Stale orphaned keys with the deterministic VYTRON description are removed before a replacement key is created.

## API and worker

- `POST /v1/inbox/email/sync`: authenticated team member can trigger sync for active mailboxes in their tenant.
- `email-inbox-sync-worker`: one background worker polls the 16 mailbox registry shards at the configured interval.
- Default poll is 30 seconds (configurable from 10 to 300 seconds).
- The worker must run as a single replica per environment. Cassandra message/thread idempotency mappings prevent duplicate messages, but the worker is intentionally not a multi-replica lease queue in this increment.

The initial sync imports the latest 100 Inbox and 100 Sent messages per mailbox, then tracks subsequent JMAP `Email/changes` state with bounded pages. The read-only key is restricted to its own mailbox account. Messages are imported as `email` channel conversations; incoming messages reopen a resolved/closed thread. Sent copies are added as outbound messages to the same thread.

## Limits and behavior

- The initial baseline is the newest 100 messages in each of Inbox and Sent. Follow-up changes are state-based and process up to eight 500-change pages per poll; remaining pages are picked up on the next pass.
- Plain text body is imported, capped at 20,000 characters per shared Inbox message. HTML is not rendered or copied into the Team Inbox.
- Attachment names/types/sizes are retained as metadata; binaries stay in Stalwart and are downloaded from the full Mail workspace.
- The current increment does not auto-create/link VYTRON contacts from sender addresses. Sender/recipient email is retained as `external_contact_id`.
- VYTRON outbound sending from the Team Inbox is not enabled by this importer. Use the separate Mail workspace to send; the Sent copy is then synchronized into the shared conversation.

## Verification plan

CI tests cover:
- Creation of per-mailbox Stalwart API keys with read-only JMAP permission replacement.
- Encryption of the API-key secret before Cassandra persistence.
- Import of Inbox and Sent messages into one JMAP-thread conversation.
- JMAP email ID deduplication across repeated polling and changes pages.
- Tenant/mailbox partitioning of thread and message mappings.
- Bearer authentication to Stalwart and HTTPS enforcement.

Deployment acceptance against a live Stalwart server:
1. Provision a new mailbox and confirm a mailbox-owned API key has the five listed read-only permissions.
2. Send an external message to the mailbox and wait for worker import (or use manual sync).
3. Reply from `/app/mail`; verify the Sent copy appears in the same Team Inbox conversation.
4. Send several messages in one thread and confirm a single conversation with no duplicate message rows.
5. Repeat sync and restart the worker; no duplicates should appear.
6. Confirm another tenant cannot read the mailbox mapping, imported conversation, or messages.
