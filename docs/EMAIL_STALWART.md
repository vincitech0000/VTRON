# Stalwart mail service integration

VYTRON uses Stalwart as a separate mail transport and mailbox service. FastAPI remains the application/API layer, Cassandra remains the operational source of truth, and Kafka remains the workflow/event transport. Stalwart owns SMTP delivery and hosted mailboxes; it does not replace Cassandra or store VYTRON tenant, contact, OTP-challenge, or campaign state.

## Scope

- Outbound: signup verification codes, login OTPs, password-reset/notification mail when those flows are added, and campaign mail.
- Inbound/full hosting: public MX delivery, user mailboxes, aliases, IMAP over TLS, and JMAP/WebUI over HTTPS.
- Existing VYTRON OTP challenges remain in Cassandra as salted hashes with their current expiry and attempt limits.
- The current tenant SMTP campaign adapter remains separate from the platform-wide OTP sender. Campaign launch is not enabled by this integration alone.

## Docker Compose

For local development, Stalwart remains in the optional `mail` profile so a developer can start the mail server without changing the default development stack. The production Compose deployment includes Stalwart as a bundled service; see [STALWART_SELF_HOSTED_DEPLOYMENT.md](STALWART_SELF_HOSTED_DEPLOYMENT.md) for the production hostname, TLS, DNS and startup steps:

```powershell
# Development

docker compose --profile mail up -d stalwart
docker compose ps stalwart
docker logs vytron-stalwart

# Production (run on the mail host after preparing .env and .env.production)
docker compose --env-file .env -f docker-compose.production.yml up -d stalwart
```

The service uses the official `stalwartlabs/stalwart:v1` image and persistent named volumes:
- `stalwart_etc`: `/etc/stalwart`, including the generated configuration.
- `stalwart_data`: `/var/lib/stalwart`, including mail data and indexes.

Development host mappings are SMTP 25, authenticated SMTP submission 465, IMAPS 993, HTTPS 8443 (container 443), and setup HTTP 8080 bound to host loopback only. Override the development `STALWART_*_PORT` variables if a host port is already occupied. Production mappings are defined separately in `docker-compose.production.yml`: Caddy handles the public mail hostname on HTTPS/443, Stalwart publishes SMTP/25, submission/465 and IMAPS/993 directly, and setup HTTP/8080 is bound to host loopback port 8081. The production setup listener is not publicly exposed. See [STALWART_SELF_HOSTED_DEPLOYMENT.md](STALWART_SELF_HOSTED_DEPLOYMENT.md).

### First-time setup

1. Start the profile and read the one-time bootstrap credential from `docker logs vytron-stalwart`.
2. Open `http://127.0.0.1:8080/admin` on the Docker host, or use an SSH tunnel to loopback port 8080.
3. Set the real mail hostname (for example `mail.example.com`) and the hosted email domain. Do not use the example domain literally.
4. Keep automatic TLS certificate acquisition and DKIM key generation enabled where public DNS and ACME reachability are ready.
5. Use the default local RocksDB storage initially. It is internal to Stalwart and does not create a SQL dependency in VYTRON.
6. Create a dedicated low-privilege SMTP service account (for example `otp@your-domain`) and set its credential in the VYTRON environment. Do not use the Stalwart administrator account for application SMTP.
7. Restart Stalwart after completing bootstrap. Confirm SMTP submission and mailbox access before enabling production OTP delivery.

In production, the API and mail-sync worker share the private Docker network with the bundled Stalwart service. Set `SMTP_HOST` and `STALWART_API_URL` to the same mail hostname; the Compose network alias keeps the certificate hostname valid while routing those connections directly to Stalwart. For an external Stalwart deployment, use its private DNS name or private IP and enforce TLS.

## VYTRON SMTP environment

For the bundled Stalwart service, the example configuration uses implicit TLS on port 465:

```dotenv
SMTP_HOST=mail.your-domain.example
SMTP_PORT=465
SMTP_USERNAME=otp@your-domain.example
SMTP_PASSWORD=<secret-from-your-secret-manager>
SMTP_FROM=VYTRON <otp@your-domain.example>
SMTP_USE_SSL=true
SMTP_STARTTLS=false
SMTP_TIMEOUT=10
```

Alternatively, configure an authenticated STARTTLS listener on Stalwart and use port 587 with `SMTP_USE_SSL=false` and `SMTP_STARTTLS=true`. The default Stalwart listeners include SMTP 25 and implicit-TLS submission 465; port 587 is not created by default. Never enable both TLS modes simultaneously. Username and password must either both be present or both be absent.

The OTP sender uses Python's standard-library `smtplib`, validates port/timeout/TLS settings, uses a default certificate-verifying TLS context, authenticates with the dedicated service account, and does not log OTP contents. No new Python package or Cassandra migration is required.

## DNS and internet delivery prerequisites

For full inbound and outbound hosting, provision:
- `A`/ `AAAA` for `mail.your-domain` to the mail host.
- `MX` for the hosted domain pointing to `mail.your-domain`.
- SPF authorizing the mail host's public sending IP.
- DKIM public key published from the key generated by Stalwart.
- DMARC with reporting first, then an appropriately strict policy after alignment is verified.
- PTR/rDNS for the public IP pointing back to the mail hostname; forward and reverse DNS should agree.
- Valid TLS certificate for the mail hostname.
- Public static IP and bidirectional TCP port 25 reachability. Check that the hosting ISP/cloud provider permits outbound port 25.

For outbound-only use, inbound MX/IMAP is not required, but SPF, DKIM, DMARC, PTR/rDNS, TLS and outbound TCP 25 deliverability remain important. If the host cannot send directly to recipient MX servers, configure a trusted upstream relay in Stalwart; do not silently fall back to an untrusted relay.

## Architecture and responsibilities

```text
VYTRON Web / API
      |
      +-- FastAPI auth/signup/login
      |      +-- Cassandra OTP challenge (hash, expiry, attempts, consumed)
      |      +-- SMTP submission over TLS --> Stalwart
      |
      +-- Campaign sender (future activation)
             +-- tenant provider config in Cassandra
             +-- tenant secret resolver
             +-- SMTP adapter over TLS --> Stalwart

Internet MX servers <--> Stalwart SMTP :25
Mail clients       <--> Stalwart IMAPS :993 / JMAP HTTPS :443
```

VYTRON owns application identity and tenant authorization. Stalwart owns mailbox credentials, message storage, spam controls, transport queues and mail protocol access. Do not duplicate VYTRON users into Stalwart automatically without a separate mailbox-provisioning design. For multi-tenant campaign sending, retain VYTRON's tenant-bound secret references and per-tenant sender authorization; do not put tenant passwords in Cassandra or shared environment variables.

## Security controls

- Keep Stalwart bootstrap HTTP 8080 bound to loopback only; remove/disable it after setup.
- Expose only required listeners. Start with 25, 465, 993 and HTTPS 443; do not publish POP3 995 or ManageSieve 4190 unless explicitly needed.
- Require TLS for SMTP submission and IMAP. Keep certificate validation enabled in VYTRON.
- Use separate service accounts for OTP, campaign sending and administration. Grant only send permission to application accounts.
- Store SMTP credentials in a secret manager or protected deployment secret, not in Git, Docker image layers, Cassandra rows, logs or frontend settings. The committed `.env.example` contains placeholders only.
- Restrict SMTP submission to authenticated clients; configure sender/domain authorization and rate limits to prevent open relay and spoofing.
- Configure SPF, DKIM and DMARC; monitor queue depth, bounces, deferrals, abuse signals and disk usage.
- Persist both Stalwart volumes; back them up consistently and test restore. Protect backup encryption keys separately.
- Restrict the admin UI and mail-management APIs to trusted networks/VPN and strong unique credentials.
- Add application-level signup/login rate limiting before production. The existing OTP five-attempt/10-minute controls do not replace IP/email throttling or abuse detection.
- For inbound hosting, enable spam/virus controls appropriate to the deployment and define retention, mailbox quotas, deletion and backup policies.
- Avoid exposing internal Stalwart management endpoints to tenant browsers. VYTRON should broker only the mailbox/account operations explicitly authorized by a future product feature.

## Testing and acceptance plan

### Local Docker smoke tests
1. Start Cassandra/Kafka/API as usual, then start Stalwart with the `mail` profile.
2. Complete bootstrap and verify both named volumes survive a container recreation.
3. Confirm ports 25/465/993/HTTPS are reachable as intended and port 8080 is reachable only from host loopback.
4. Create the restricted SMTP service account and confirm authenticated submission on 465 using TLS.
5. Send a test message to an external mailbox and inspect headers for SPF, DKIM and DMARC results.

### Automated backend tests
- OTP delivery through implicit TLS (465), including certificate context and SMTP authentication.
- OTP delivery through STARTTLS (587) when that listener is explicitly configured.
- Fail closed when TLS modes conflict, credentials are incomplete, host is missing, or port/timeout is invalid.
- Assert recipient/from/subject/body construction and ensure no OTP is written to application logs.
- Existing OTP tests: hash-only persistence, expiry, five-attempt lockout, consumed challenge rejection, and no user creation before successful signup verification.
- Campaign adapter tests: tenant isolation, disabled provider rejection, secret-reference resolution, TLS mode, send failure mapping and no cross-tenant credential reuse.

### Integration tests
- Signup -> Cassandra challenge -> Stalwart SMTP -> external test inbox -> OTP verification -> tenant/user creation.
- Login -> OTP -> bearer token issuance.
- Stalwart unavailable, TLS failure, authentication failure, rate limit and recipient rejection: API must return a controlled failure and must not report a successful signup/login email dispatch.
- Inbound mail: external test sender -> MX -> Stalwart mailbox -> IMAP/JMAP retrieval.
- Restart/recreate Stalwart and verify persisted configuration/mailbox data.
- Verify no inbound mail can be relayed to arbitrary third parties without authorization.

### Production gate
Do not switch production OTP traffic until DNS, static IP, PTR, port 25, TLS, SPF, DKIM, DMARC, backups, monitoring and external deliverability checks pass. The production Compose file now bundles Stalwart with persistent volumes and private VYTRON network access. Roll back mail delivery by restoring the previous SMTP host/credentials and stopping the Stalwart service; no Cassandra schema migration is needed for the deployment packaging change. Follow [STALWART_SELF_HOSTED_DEPLOYMENT.md](STALWART_SELF_HOSTED_DEPLOYMENT.md) for the full deployment procedure.

## Upstream references

- [Stalwart Docker deployment](https://www.stalwart.email/docs/install/platform/docker/)
- [Stalwart security and listener hardening](https://www.stalwart.email/docs/install/security/)
- [Stalwart protocol overview](https://www.stalwart.email/docs/)
- [Stalwart source repository](https://github.com/stalwartlabs/stalwart)


## VYTRON domain and mailbox management

The owner-only provisioning API and tenant mapping implementation are documented in [STALWART_MAIL_ADMIN.md](STALWART_MAIL_ADMIN.md). The backend now uses current JMAP management objects, not the removed legacy REST configuration API. Existing installations must apply `database/stalwart_mail_admin.cql`; fresh installs receive the tables from `database/schema.cql`.

Configure `STALWART_API_URL` and `STALWART_API_TOKEN` on the API container. The API URL must be HTTPS with a trusted certificate. The token must belong to a dedicated service account. Domain/account creation requires the matching `sysDomain*` and `sysAccount*` privileges, and Stalwart requires the caller to hold all permissions of accounts it creates or modifies. A limited key containing only `sysAccountCreate` may therefore fail for ordinary User accounts; use a dedicated provisioning principal with appropriate User permissions and a permission-scoped/inherited key, then verify the exact operation set against a staging server. Never use a frontend-visible tenant token as the management credential.


## Applying the VYTRON schema on an existing Docker install

After pulling the latest repository, run the schema-init job against your running Cassandra service:

```powershell
docker compose up --force-recreate --no-deps schema-init
```

The Stalwart domain and mailbox mapping definitions are included in `database/schema.cql`; the separate `database/stalwart_mail_admin.cql` file is provided for operators who prefer to apply that migration independently. Take a verified backup before changes. See [STALWART_MAIL_ADMIN.md](STALWART_MAIL_ADMIN.md) for mailbox management and [VYTRON_MAIL_CLIENT.md](VYTRON_MAIL_CLIENT.md) for the webmail client.
