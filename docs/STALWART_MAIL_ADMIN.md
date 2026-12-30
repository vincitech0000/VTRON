# VYTRON Stalwart mailbox and domain management

## Overview

VYTRON owner APIs provision verified mail domains and user mailboxes on Stalwart. VYTRON remains authoritative for tenant ownership and the mapping between tenant IDs and Stalwart object IDs. Stalwart remains authoritative for mailbox credentials, protocol access, and stored mail.

Current Stalwart uses JMAP management objects through `POST /jmap/` (not the pre-v0.16 REST management API). The server-side `STALWART_API_TOKEN` must be a dedicated API key with the necessary domain/account management permissions. Do not expose it to the frontend or tenant API responses.

## Configuration

Add these server-side values to the deployment secret store or `.env`:

```dotenv
STALWART_API_URL=https://mail.your-domain.example
STALWART_API_TOKEN=<dedicated-stalwart-management-api-key>
STALWART_API_TIMEOUT=12
```

The API URL must be an HTTPS origin with a valid certificate trusted by the VYTRON backend. VYTRON sends JMAP requests to `/jmap/` using bearer authentication. The API key is never persisted in Cassandra. The Compose API service receives these variables; frontend and worker containers do not need the management token.

Stalwart v0.16+ no longer exposes the former REST configuration API. VYTRON uses `x:Domain/query`, `x:Domain/get`, `x:Domain/set`, `x:Account/query`, `x:Account/get` and `x:Account/set`.

## Stalwart API key permissions

Create a dedicated provisioning key for an account that has the permissions needed to manage the domain and regular user accounts. At minimum, domain operations require `sysDomainQuery`, `sysDomainGet`, `sysDomainCreate`; mailbox operations require `sysAccountQuery`, `sysAccountGet`, `sysAccountCreate`, and `sysAccountUpdate`. Stalwart additionally requires the caller to hold all permissions of accounts it creates or changes. Test the key with a non-production domain and user before enabling this integration. Restrict key expiry and allowed IPs where practical. See the upstream API-key permission notes.

## API

All routes require a VYTRON authenticated workspace owner role.

| Method | Route | Purpose |
|---|---|---|
| GET | `/v1/mail/domains` | List only the current tenant's domains |
| POST | `/v1/mail/domains` | Reserve a domain and return a DNS TXT challenge |
| POST | `/v1/mail/domains/{domain}/verify` | Verify DNS ownership and create the Stalwart Domain object |
| GET | `/v1/mailboxes` | List only the current tenant's mailbox mappings |
| POST | `/v1/mailboxes` | Provision a mailbox on a verified tenant-owned domain |
| PUT | `/v1/mailboxes/{mailbox_id}/password` | Reset a mailbox password |

Domain registration returns a TXT record named `_vytron-verification.<domain>` with value `vytron-verification=<random-token>`. Publish the record and then call verify. The token is stored with the global domain claim and is not returned by the domain-list API. A domain can be claimed by only one VYTRON tenant.

A mailbox is created with a local part, display name, password and quota (default 5 GiB; allowed 1 MiB–100 GiB). Passwords are sent directly to Stalwart over HTTPS and are never written to Cassandra or returned. VYTRON stores only the mailbox ID, email, domain, quota and Stalwart account ID.

## Cassandra

Fresh installs receive the four mail mapping/claim tables from `database/schema.cql`. Existing installs must apply `database/stalwart_mail_admin.cql` once after a verified backup. The global claim tables use the domain name and normalized email as partition keys to enforce single ownership through `IF NOT EXISTS`; tenant listing tables are partitioned by tenant. This keeps tenant reads bounded and prevents one tenant's owner API from enumerating another tenant's mailboxes.

Do not remove or repurpose the claim tables casually: they enforce global uniqueness. Domain/mailbox deletes are intentionally not exposed in this milestone because deleting Stalwart objects can destroy inbound delivery or stored mailbox data. Add a separately audited suspend/archive/retention workflow before destructive operations.

## Provisioning and retry behavior

Domain verification reserves the domain globally before provisioning. The Stalwart object description carries a VYTRON correlation marker. If a network timeout happens after Stalwart committed the object, repeating verification checks the marker and adopts the existing object rather than creating a duplicate. An existing Stalwart domain without the exact VYTRON marker is rejected and needs operator reconciliation.

Mailbox provisioning likewise uses a global email claim and a deterministic VYTRON marker in the Stalwart account description. A retry of a still-provisioning mailbox checks that marker before attempting creation again. If an unrelated Stalwart account has the same address, provisioning fails closed. Mailbox passwords are never persisted; a client retry should resubmit the same password until the API confirms success.

## Security

- Keep the Stalwart management token in backend deployment secrets only.
- Use HTTPS and default certificate validation; no insecure TLS bypass is supported.
- Restrict the Stalwart management API key by permission, expiry and allowed source IPs.
- Domain ownership must be verified through DNS TXT before provisioning.
- Tenant scoping is checked on every read/write using the authenticated VYTRON tenant ID; caller-supplied tenant IDs are never accepted.
- Global claim LWTs prevent different tenants claiming the same domain/email.
- Mailbox passwords are not logged or stored in VYTRON Cassandra.
- No delete endpoint is provided; mailbox retention/deprovisioning needs an explicit recovery and backup policy.

## Acceptance tests

Backend CI covers:
- JMAP URL, bearer token, capabilities and request schema.
- HTTP/JMAP errors fail closed without echoing secrets.
- Domain normalization and DNS challenge validation.
- Global domain claim isolation and tenant-scoped listing.
- Stalwart domain creation/recovery by VYTRON marker.
- Mailbox creation only for active tenant-owned domains.
- Global email claim isolation and retry reconciliation.
- Password reset scoped by tenant.
- Password values are absent from Cassandra writes and API responses.

## References

- [Stalwart v0.16 unified JMAP management](https://www.stalwart.email/blog/stalwart-0-16/)
- [Stalwart Domain object](https://www.stalwart.email/docs/ref/object/domain/)
- [Stalwart Account object](https://www.stalwart.email/docs/ref/object/account/)
- [Stalwart API key permissions](https://www.stalwart.email/docs/auth/authentication/api-key/)
- [Managing accounts](https://www.stalwart.email/docs/auth/accounts/manage/)
\n\n## VYTRON webmail client

The owner-only mail workspace is available at `/app/mail`. It signs in to a mailbox with the mailbox's own Stalwart password (not the VYTRON password), then calls the account's JMAP API through FastAPI.

- `POST /v1/mail/session`: verify mailbox credentials and issue a 30-minute encrypted, HttpOnly cookie.
- `GET/DELETE /v1/mail/session`: inspect or end the current mailbox session.
- `GET /v1/mail/folders`: list folders and unread counts.
- `GET /v1/mail/messages?mailbox_id=<id>&q=<search>&limit=50`: list/search messages.
- `GET /v1/mail/messages/{message_id}`: read plain-text body and attachment metadata.
- `POST /v1/mail/messages/{message_id}/read`, `/unread`, `/flag`, `/trash`: change message state.
- `POST /v1/mail/send`: send text email with optional file attachments.
- `GET /v1/mail/messages/{message_id}/attachments/{blob_id}`: download an attachment belonging to that message.

### Mailbox session security

Generate a Fernet key and set it as `VYTRON_MAIL_SESSION_KEY`. The encrypted cookie contains the mailbox credential so FastAPI can authenticate to Stalwart without sending the password to the browser on every request. The cookie is HttpOnly, SameSite=Strict, and is bound to the authenticated VYTRON tenant and user. The mailbox-to-tenant mapping is rechecked on every request. Set `VYTRON_MAIL_COOKIE_SECURE=true` behind HTTPS; for local HTTP development only, set it to `false`. Do not rotate the key while active users have mail sessions, because those sessions will be invalidated.

The mail client is owner-only in this initial increment because the current Cassandra mailbox model has workspace-level ownership, not per-user mailbox ACLs. No mailbox password is saved in Cassandra or browser storage. The management API key is not used for user mail access. Mail bodies are returned as plain text and are not rendered as HTML. Attachments are limited to 10 MiB each and 20 MiB total per outgoing message.

### Applying the Cassandra schema to an existing Docker installation

The four Stalwart domain/mailbox ownership tables are already included in `database/schema.cql` and in the standalone `database/stalwart_mail_admin.cql` migration. After pulling the repository, apply the consolidated idempotent schema with:

```powershell
docker compose up --force-recreate --no-deps schema-init
```

Then rebuild/restart the API and frontend. This runs the repository's schema-init service against the running Cassandra container and applies the `CREATE TABLE IF NOT EXISTS` definitions. Back up Cassandra before schema changes. This command has to be run on the Docker host; a GitHub commit does not execute against your running Cassandra instance.
