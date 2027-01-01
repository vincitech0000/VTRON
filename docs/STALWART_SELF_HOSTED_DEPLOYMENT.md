# Bundled Stalwart deployment for VYTRON

VYTRON's production Compose deployment includes the official Stalwart Mail & Collaboration Server. The existing VYTRON mail APIs, mailbox workspace, owner-only domain/mailbox provisioning and shared-Inbox sync worker connect to this bundled service. Stalwart owns mail transport and mailbox content; VYTRON continues to own tenants, authorization, workflow state and the shared Inbox projection.

## Service layout

```text
Internet mail servers
       | SMTP TCP/25
       v
  Stalwart container  <--- SMTP submission/465 and IMAPS/993
       ^
       | private Docker network: mail.<domain> resolves to Stalwart
       |
  VYTRON API + email-inbox-sync-worker
       |
       +-- JMAP management/API over verified HTTPS/443

Browsers -- HTTPS/443 --> Caddy -- verified HTTPS/private network/443 --> Stalwart WebUI + JMAP

Admin bootstrap: SSH tunnel --> 127.0.0.1:8081 --> Stalwart setup listener/8080
```

The production Compose file publishes:
- TCP 25 for server-to-server SMTP delivery.
- TCP 465 for authenticated SMTP submission with implicit TLS.
- TCP 993 for IMAP with implicit TLS.
- Host loopback port 8081 (configurable) for first-run setup only.

Caddy owns public TCP 80/443. It serves the VYTRON application on `VYTRON_DOMAIN` and reverse-proxies `STALWART_MAIL_HOST` to Stalwart's private HTTPS listener on container port 443. Caddy verifies Stalwart's certificate and sends SNI for `STALWART_MAIL_HOST`; the upstream certificate must be trusted and match that hostname. Stalwart's HTTPS listener is not published on the host; VYTRON containers reach it over the private Docker network through the mail-host alias. Port 8080 is only for first-run setup/recovery and must never be used as the normal reverse-proxy upstream or published to a public interface.

The development Compose deployment remains opt-in through `docker compose --profile mail up -d stalwart`.

## Hostname and environment

Use two separate hostnames:
- `VYTRON_DOMAIN`: the public VYTRON application hostname, such as `app.example.com`.
- `STALWART_MAIL_HOST`: the public mail hostname, such as `mail.example.com`.

The mail hostname must be identical in all three locations:
1. Root `.env` as `STALWART_MAIL_HOST` (used by Compose and Caddy).
2. `.env.production` as `SMTP_HOST=mail.example.com`.
3. `.env.production` as `STALWART_API_URL=https://mail.example.com`.

Copy `.env.production.example` to `.env.production`, then fill every production secret and external service setting. Set the Compose variables in the root `.env` file (not only in `.env.production`):

```dotenv
VYTRON_DOMAIN=app.example.com
STALWART_MAIL_HOST=mail.example.com
ACME_EMAIL=ops@example.com
```

In `.env.production`, configure the platform SMTP identity and Stalwart management credentials:

```dotenv
SMTP_HOST=mail.example.com
SMTP_PORT=465
SMTP_USERNAME=vytron@example.com
SMTP_PASSWORD=<secret-for-dedicated-stalwart-smtp-account>
SMTP_FROM=vytron@example.com
SMTP_USE_SSL=true
SMTP_STARTTLS=false

STALWART_API_URL=https://mail.example.com
STALWART_API_TOKEN=<dedicated-management-api-key>
STALWART_API_TIMEOUT=12
VYTRON_MAIL_SESSION_KEY=<fernet-key>
VYTRON_MAIL_SYNC_KEY=<different-fernet-key>
```

Generate the two Fernet keys separately:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Do not use the Stalwart administrator login as the SMTP account or as the VYTRON management identity. Create a dedicated SMTP service account restricted to the VYTRON sender/domain. Create a separate management API key with only the domain/account/API-key privileges needed by the VYTRON owner provisioning and mailbox sync flows. The management token is available only to the backend and mail worker through `.env.production`; never add it to frontend variables or commit it.

The API and `email-inbox-sync-worker` already load `.env.production`. The Compose network alias maps `STALWART_MAIL_HOST` to the Stalwart container so SMTP and JMAP use the same hostname and a certificate-valid TLS connection without depending on public DNS hairpin NAT.

## DNS and firewall

Before enabling public mail service, configure the DNS zone for the hosted mail domain:

| Record | Example | Purpose |
|---|---|---|
| A | `mail.example.com -> <server-public-ipv4>` | Mail and WebUI host |
| AAAA | `mail.example.com -> <server-public-ipv6>` | Only when IPv6 is routed and firewalled correctly |
| MX | `example.com -> mail.example.com` (priority 10) | Inbound mail delivery |
| SPF | TXT at `example.com` authorizing the sending IP | Sender authorization |
| DKIM | TXT at the selector Stalwart generates | Message signing |
| DMARC | TXT at `_dmarc.example.com` | Alignment and reporting |
| PTR/rDNS | Public IP -> `mail.example.com` | Reverse DNS reputation |

Open inbound TCP 80/443 for Caddy and TCP 25/465/993 for Stalwart. Permit outbound TCP 25 from the mail host if Stalwart will deliver directly to recipient MX servers. Some VPS providers and ISPs block outbound TCP 25; arrange an approved relay or provider unblock before enabling direct delivery. Do not publish an AAAA record unless the host's IPv6 routing and firewall rules work end-to-end.

Caddy automatically manages the HTTPS certificate for the WebUI/JMAP public hostname through its own ACME flow. Stalwart separately needs a trusted certificate for SMTP/IMAPS and its internal HTTPS management/JMAP listener. Since Caddy owns host port 443, Stalwart's default TLS-ALPN-01 challenge cannot reach the Stalwart listener. During Stalwart setup, configure a supported DNS provider and use ACME DNS-01 for Stalwart's certificate, or install a trusted certificate manually and define its renewal/reload procedure. Do not assume the Caddy certificate is automatically shared with Stalwart.

## First-time bootstrap

1. Confirm ports 25, 465 and 993 are available on the host and the mail hostname resolves to the host's public IP.
2. Start Stalwart by itself:

   ```powershell
   docker compose --env-file .env -f docker-compose.production.yml up -d stalwart
   docker compose --env-file .env -f docker-compose.production.yml logs stalwart
   ```

3. Read the one-time bootstrap credential from the container logs. Do not paste it into chat or commit it.
4. From your workstation, open an SSH tunnel to the host:

   ```powershell
   ssh -L 8081:127.0.0.1:8081 <ssh-user>@<mail-server-host>
   ```

5. Open `http://127.0.0.1:8081/admin`. Complete the setup wizard using the actual mail hostname and default mail domain. Configure the DNS provider before selecting automatic TLS so Stalwart can use DNS-01. Keep automatic DKIM signing enabled.
6. Finish setup, change the bootstrap password, and confirm Stalwart has a valid certificate for `STALWART_MAIL_HOST`. The setup listener must remain bound to host loopback only; do not open port 8081 in the firewall.
7. In Stalwart, create the dedicated SMTP account and the dedicated management API key. Use the least-privilege permissions required by [STALWART_MAIL_ADMIN.md](STALWART_MAIL_ADMIN.md) and [SHARED_EMAIL_INBOX.md](SHARED_EMAIL_INBOX.md).
8. Fill `.env.production` with the real SMTP username/password, management API key and Fernet keys. Ensure SMTP host and JMAP URL use exactly the same hostname as `STALWART_MAIL_HOST`.
9. Start the full VYTRON production stack:

   ```powershell
   docker compose --env-file .env -f docker-compose.production.yml up -d --build
   docker compose --env-file .env -f docker-compose.production.yml ps
   ```

10. Open `https://mail.example.com/admin` through Caddy, verify the WebUI and JMAP sign-in, then test SMTP submission and IMAPS using a real mailbox. Update DNS SPF/DKIM/DMARC values with the exact records Stalwart generates.

## Verification

Run these from a machine outside the Docker host:

```bash
# Stalwart JMAP session must return HTTPS/JSON (the body may be inspected separately).
curl -fsS https://mail.example.com/jmap/session

# SMTP submission and IMAPS must present a trusted certificate for mail.example.com.
openssl s_client -connect mail.example.com:465 -servername mail.example.com
openssl s_client -connect mail.example.com:993 -servername mail.example.com
openssl s_client -starttls smtp -connect mail.example.com:25 -servername mail.example.com
```

From the VYTRON API container, verify that the same hostname resolves through the private Docker alias and the server certificate validates:

```powershell
docker compose --env-file .env -f docker-compose.production.yml exec api python -c "import urllib.request; print(urllib.request.urlopen('https://mail.example.com/jmap/session', timeout=10).status)"
```

The repository CI validates the Compose topology, local-only bootstrap binding, persistent volumes, Caddy route and hostname alignment. CI cannot prove public DNS, port-25 reachability, external deliverability, SPF/DKIM/DMARC alignment or a live ACME issuance; those remain deployment acceptance tests.

## Data durability and recovery

Stalwart's `stalwart_etc` and `stalwart_data` named volumes are persistent and must both be included in encrypted backups. The first contains the generated server configuration; the second contains mail data and indexes. Use a Stalwart-consistent backup/snapshot procedure, protect backup encryption keys separately, and perform a restore drill before production use. Never delete or recreate these volumes during an ordinary application upgrade.

The production service is a single Stalwart instance. The current bundle does not claim clustered mail-store HA. For host failure tolerance, add a separately designed Stalwart cluster/shared data-store deployment and a tested MX failover strategy; do not replicate the local RocksDB volume by copying live files between hosts.

## Upstream references

- [Official Stalwart Docker deployment](https://www.stalwart.email/docs/install/platform/docker/)
- [Stalwart security and default listener ports](https://www.stalwart.email/docs/install/security/)
- [Stalwart behind a reverse proxy](https://www.stalwart.email/docs/server/reverse-proxy/)
- [Stalwart ACME challenge types](https://www.stalwart.email/docs/server/tls/acme/challenges/)
- [Stalwart public URL environment variable](https://www.stalwart.email/docs/configuration/environment-variables/)
- [VYTRON mailbox/domain provisioning](STALWART_MAIL_ADMIN.md)
- [VYTRON shared email Inbox integration](SHARED_EMAIL_INBOX.md)
