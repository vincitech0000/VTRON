# VYTRON Mail workspace

## Scope

The first VYTRON webmail client uses Stalwart's JMAP API through the FastAPI backend. It deliberately does not embed Stalwart's admin UI or admin API token in the frontend.

Implemented:
- Owner mailbox sign-in using the mailbox's own Stalwart credentials.
- Short-lived encrypted HttpOnly mailbox session cookie.
- Tenant-owned mailbox mapping checked on every mail request.
- Folder listing with unread counts.
- Message list/search and plain-text message detail.
- Mark read/unread, flag and move to Trash.
- Compose and send email through JMAP submission.
- Upload/download attachments with bounded payload sizes.

Stalwart JMAP exposes Mailbox/get, Email/query, Email/get, Email/set and EmailSubmission/set. It serves the same mailbox data as IMAP; a read or folder change is visible to other mail clients for that account.

## API routes

All endpoints require a valid VYTRON owner bearer token. Mail operations additionally require an active mailbox session cookie.

| Method | Route | Purpose |
|---|---|---|
| POST | `/v1/mail/session` | Verify mailbox credentials and start session |
| GET | `/v1/mail/session` | Read current mailbox session |
| DELETE | `/v1/mail/session` | End current mailbox session |
| GET | `/v1/mail/folders` | List folders and unread counts |
| GET | `/v1/mail/messages?mailbox_id=ID&q=words&limit=50` | List and search a folder |
| GET | `/v1/mail/messages/{message_id}` | Read message body and attachment metadata |
| POST | `/v1/mail/messages/{message_id}/read` | Mark read |
| POST | `/v1/mail/messages/{message_id}/unread` | Mark unread |
| POST | `/v1/mail/messages/{message_id}/flag?flagged=true` | Set or clear flagged status |
| POST | `/v1/mail/messages/{message_id}/trash` | Move message to Trash |
| POST | `/v1/mail/send` | Compose/send multipart email |
| GET | `/v1/mail/messages/{message_id}/attachments/{blob_id}` | Download an attachment |

## Session model

The browser submits mailbox email/password once to `POST /v1/mail/session`. Stalwart checks Basic authentication over HTTPS. The API verifies that the account ID returned by the JMAP session matches the account ID stored for the current VYTRON tenant mailbox.

FastAPI then puts the credential in a Fernet-encrypted, 30-minute HttpOnly cookie. The cookie is SameSite=Strict and path-limited to `/v1/mail`. Every request separately requires the signed VYTRON bearer token, checks the tenant/user identity embedded in the cookie, and rechecks the active mailbox mapping in Cassandra.

No mailbox password is written to Cassandra, localStorage, application JSON responses or logs. The browser's password field is cleared after sign-in. Because the existing mailbox schema has workspace-level ownership only, the first client release is owner-only. Add explicit per-user mailbox permissions before opening mail access to other workspace roles.

## Secrets and deployment

Generate a key:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set in the API's `.env`/secret store:
- `VYTRON_MAIL_SESSION_KEY`: generated Fernet key.
- `VYTRON_MAIL_COOKIE_SECURE=true`: required when the app is served over HTTPS; set false only for local HTTP development.
- `STALWART_API_URL`: HTTPS mail hostname used by Stalwart management and user JMAP.
- `STALWART_API_TOKEN`: management key remains in the backend only.

Rotating the Fernet key invalidates all current mailbox web sessions. Set secrets before deploying the API. Do not expose `STALWART_API_TOKEN` in frontend environment variables.

## Attachments and message rendering

Outgoing attachments are limited to 10 MiB each and 20 MiB in total. Message bodies are limited to 200,000 characters. The initial client returns plain-text message bodies only; it does not inject arbitrary email HTML into the DOM. Attachment download verifies the blob ID belongs to the requested message before accessing Stalwart's JMAP download endpoint.

## Existing Cassandra install

The four domain/mailbox ownership tables are in `database/schema.cql` and `database/stalwart_mail_admin.cql`. After pulling the current repo and taking a backup, run:

```powershell
docker compose up --force-recreate --no-deps schema-init
```

No further Cassandra tables are required for this mailbox client. The command must run on the machine hosting Docker Desktop/Cassandra; pushing GitHub commits does not change a running database by itself.

## Validation

CI includes mocked tests for Basic authentication, JMAP session/account selection, HTTP error sanitization, encrypted cookie issuance, tenant/user binding, inactive mailbox rejection, and the draft/import/submission sequence. External live Stalwart testing remains a deployment acceptance requirement: mailbox sign-in, folder reads, inbound message sync, sending, MX receipt, and attachment round-trip.


## Live mailbox synchronization

Stalwart's JMAP session advertises an EventSource URL. VYTRON proxies a filtered `Email,Mailbox` Server-Sent Events stream through FastAPI so the browser never receives mailbox credentials or a Stalwart Authorization header.

- `POST /v1/mail/events-ticket`: owner-authenticated request that requires the active encrypted mailbox session and returns a signed 20-minute stream ticket.
- `GET /v1/mail/events?ticket=<ticket>`: verifies the ticket and HttpOnly mailbox cookie, rechecks the tenant-to-mailbox mapping, then proxies Stalwart's advertised same-origin JMAP EventSource.
- The Stalwart URL must be HTTPS and match the configured mail host; an unexpected cross-origin event URL is rejected.
- The proxy requests only `Email,Mailbox` changes, uses `closeafter=state` and a 45-second keep-alive ping. The browser's EventSource reconnects after a state notification and VYTRON refreshes the current folder/messages.
- The browser rotates the short-lived ticket periodically while the mailbox is open. The existing manual Refresh control remains available as a fallback.

The stream ticket contains only tenant, user, mailbox and expiry claims, is signed with `VYTRON_TOKEN_SECRET`, and is useful only together with the encrypted mailbox cookie. It never contains the mailbox password. Backend tests cover signature tampering, expiry, tenant/account binding, event URL origin validation, Basic auth to Stalwart and SSE framing.
