# VYTRON production deployment and operations runbook

## Release status and boundaries

This repository now contains a production deployment profile, production startup guards, TLS-aware Cassandra/Kafka/Redis/MinIO clients, rate limiting, authentication session revocation, invitation/RBAC controls, worker services, and backup scripts. This is a production deployment candidate, not a declaration that your live environment has passed acceptance. A release is blocked until all external service credentials/approvals are installed and the verification gates below have passed.

The ordinary `docker-compose.yml` is development-only. It provisions Cassandra `SimpleStrategy` RF=1, single-node Kafka and local development defaults. Do not expose it publicly and do not use its Cassandra keyspace for production records. The selected multi-node production target is the five-node Ubuntu Server 24.04 K3s cluster (three control-plane nodes and two workers); the separate Windows 11 NVIDIA host remains outside K3s and is used only for private Ollama inference. The K3s deployment and Stalwart mail setup are documented in `deploy/k8s/production/README.md`. `docker-compose.production.yml` remains a single-host deployment profile and is not the selected production topology.

## Selected K3s production topology

- Three Ubuntu Server 24.04 K3s control-plane/etcd nodes at the low-latency control-plane site, plus two Ubuntu Server 24.04 worker nodes. Keep the cluster API and all data services private over the VPN; use a redundant VIP/load balancer for the K3s API endpoint.
- The Windows 11 NVIDIA host stays outside K3s and runs Ollama as a private inference endpoint. Do not schedule Linux workloads or Stalwart on Windows.
- Existing services remain online during staged migration. Do not move or recreate Cassandra/Kafka/Redis/MinIO until their HA, backups and restore paths have been verified.
- Follow `deploy/k8s/production/README.md` for immutable image publishing, Kubernetes Secrets, Stalwart StatefulSet bootstrap, the live dependency preflight Job and the staged Traefik ingress rollout. The default Kustomize bundle intentionally excludes public ingress until preflight succeeds.

## Required infrastructure

- Cassandra 5.x HA cluster, at least three nodes in each production DC, private/VPN-only reachability, authentication, TLS and `NetworkTopologyStrategy` RF=3 in every DC.
- Kafka HA cluster with replicated topics, `min.insync.replicas >= 2`, producer `acks=all`, authenticated TLS listeners, worker SASL_SSL credentials and private networking.
- Redis HA endpoint with TLS, authentication and persistence/failover appropriate for rate-limit state.
- MinIO/S3 endpoint with TLS, encryption at rest, versioning and a separate off-site replication/backup target.
- Public DNS for the application and mail hostnames. Traefik publishes the VYTRON application on TCP 80/443. The separate Stalwart L4 LoadBalancer publishes TCP 25, 465, 993 and 443 for SMTP, Submission, IMAPS and Web/JMAP. API, frontend, Cassandra, Kafka, Redis, MinIO, Stalwart setup listener (8080), and metrics must not be directly public.
- A stable public mail IP with inbound/outbound TCP/25, a PTR record, MX, SPF, DKIM and DMARC. Set `STALWART_MAIL_DOMAIN` and the exact `STALWART_DKIM_SELECTOR` published by Stalwart so the production preflight can verify all four DNS record types. SMTP TLS/authentication for OTP and invitations is provided by the bundled Stalwart service. Meta WhatsApp Business Platform credentials/template approvals, Telegram bot credentials, and approved email sender/domain configuration are external prerequisites for provider activation.

## Preflight secrets and files

For the selected K3s deployment, create the Kubernetes Secrets exactly as documented in `deploy/k8s/production/README.md`; do not create or commit plaintext secret files in the repository. The following `.env` steps apply only to the single-host Docker Compose alternative.

1. Create a root-level `.env` for Compose interpolation with `VYTRON_DOMAIN`, `ACME_EMAIL`, and host paths to the Cassandra, Kafka, Redis and MinIO CA files.
2. Copy `.env.production.example` to `.env.production`; fill every placeholder with unique secret values. Never commit either file.
3. Place CA certificates at the host paths referenced by the root `.env`. Certificates must chain to the actual services' server certificates and match their hostnames.
4. Make `.env.production` readable only by the deployment operator (for example, mode 600). Store production credentials in a secret manager where available; do not store passwords in Git.
5. Confirm the Docker host has persistent volumes and adequate disk, memory and I/O headroom. Configure log rotation and host monitoring.

Generate secrets with a password manager or cryptographically secure generator. For Fernet keys, run:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Cassandra keyspace and schema rollout

1. Take a complete, verified snapshot of every existing Cassandra node before any replication change.
2. Run `nodetool status` on every node and confirm the exact DC names. Edit `database/production_keyspace.cql` so its DC keys match the cluster.
3. Apply `database/production_keyspace.cql` using an authenticated TLS-enabled `cqlsh` connection. It upgrades an existing SimpleStrategy keyspace to NetworkTopologyStrategy RF=3. RF=3 requires sufficient live nodes in each DC.
4. Verify:
   ```sql
   SELECT keyspace_name, replication
   FROM system_schema.keyspaces WHERE keyspace_name='vytron';
   ```
   Every DC must show RF 3 and the class must be NetworkTopologyStrategy.
5. Apply `database/schema.cql` and each required additive migration under `database/` using the authenticated TLS CQL connection, including `database/customer360_index_outbox.cql`, `database/customer360_reconciliation.cql`, `database/ai_preferences.cql`, `database/analytics.cql`, `database/campaign_approvals.cql`, `database/campaign_send_windows.cql` and `database/campaign_schedule.cql` (which includes the scheduler heartbeat table). Because the production keyspace already exists, the development-only `CREATE KEYSPACE IF NOT EXISTS ... SimpleStrategy` line in `schema.cql` does not replace its production replication settings. Never create the production keyspace by running the development schema first.
6. Register all existing tenant UUIDs for bounded Customer 360 reconciliation. Supply explicit comma-separated IDs; the utility intentionally does not scan the whole Cassandra keyspace:
   ```bash
   VYTRON_ENVIRONMENT=production \
   VYTRON_TENANT_IDS=00000000-0000-0000-0000-000000000001,00000000-0000-0000-0000-000000000002 \
   python -m app.register_customer360_tenants
   ```
   Run this from the backend container or a secured environment with the same production environment variables and Cassandra CA file. New workspaces are registered automatically.
7. Run `nodetool repair vytron` according to the cluster's repair schedule after the replication change. Monitor streaming, compaction, disk and pending repairs.

8. Confirm the `analytics-rollup-worker` is running after the migration. It reads the immutable tenant/day event ledger and updates daily aggregates; dirty markers are removed only if no newer event changed the marker during the calculation. A dirty day is served directly from the ledger until its rollup succeeds.

## Deploy with Docker Compose (single-host alternative)

This section applies only to the single-host production Compose profile. For the selected multi-node K3s topology, use `deploy/k8s/production/README.md` instead.

First validate Compose expansion and the Caddy configuration. After dependencies are running, use the live dependency preflight; it does not send email or publish Kafka records:
```bash
docker compose --env-file .env -f docker-compose.production.yml config
# Start the private dependency clients, then validate all live dependencies.
docker compose --env-file .env -f docker-compose.production.yml up -d api frontend workflow-worker customer360-index-worker customer360-reconciliation-worker email-inbox-sync-worker campaign-scheduler-worker campaign-delivery-worker analytics-report-worker
docker compose --env-file .env -f docker-compose.production.yml run --rm api python -m app.production_preflight
# Only after all seven private dependency checks pass, open public DNS/firewall 80/443 and start Caddy.
docker compose --env-file .env -f docker-compose.production.yml up -d caddy
docker compose --env-file .env -f docker-compose.production.yml ps
```

Caddy obtains and renews HTTPS certificates automatically after public DNS points to this host and ports 80/443 are reachable. The site root redirects to `/app/`; do not publish API or frontend host ports. Backend and frontend containers run as unprivileged users with dropped Linux capabilities. The app startup refuses production when token secrets, Cassandra TLS/auth, RF strategy, Redis TLS, MinIO TLS, secure cookies, SMTP TLS or rate limiting are missing.

### Scheduled campaigns

The production Compose stack includes a dedicated `campaign-scheduler-worker`. It checks due campaigns every `VYTRON_CAMPAIGN_SCHEDULER_POLL_SECONDS` seconds and queues due Email sends through the same approved-template, consent and Resend idempotency gates. Paused campaigns are removed from the due index; campaigns awaiting missing provider configuration remain queued for another attempt. Schedule/reschedule, pause and resume operations update the sharded due index. Apply `database/campaign_schedule.cql` on existing clusters. Apply `database/campaign_template_subject.cql` only to legacy installations whose `templates_by_tenant` table does not yet have the `subject` column; fresh installations already get that column from `database/schema.cql`, so skip the ALTER migration when the column exists. Update legacy Email templates with a reviewed subject and body before approving them; VYTRON only sends the exact stored approved version. For campaigns already in `scheduled` state before the migration, populate the new due index using explicit tenant UUIDs (never a cluster-wide scan):
```bash
VYTRON_TENANT_IDS=<comma-separated-tenant-UUIDs> \\
VYTRON_ENVIRONMENT=production \\
python -m app.backfill_campaign_schedules
``` The backfill is bounded to 100,000 campaign rows per tenant by default; an operator may explicitly raise the limit up to 500,000. New schedule/reschedule operations add their index row automatically. Monitor `campaign_scheduler_worker_heartbeat_by_environment` for last success, due launches and deferred items.

### Resend Email campaign dispatch

The only outbound campaign provider currently enabled by code is Resend Email. WhatsApp, Telegram and SMS launches fail closed until provider-specific send idempotency and callback integrations are implemented.

1. Create the Resend API key and configure a Resend webhook subscribed to the delivery events supported by VYTRON. Set its target to `https://$VYTRON_DOMAIN/v1/webhooks/resend/<TENANT_UUID>`.
2. Store a tenant-bound JSON secret in `.env.production` under `VYTRON_TENANT_SECRET_<TENANT_UUID_WITHOUT_HYPHENS_UPPER>_RESEND_CONFIG`. The JSON must contain `api_key`, `from_email` and `webhook_secret`. Protect the file with mode 600; do not commit it.
3. As the workspace owner, configure `PUT /v1/campaign-providers/email` with `{"provider":"resend","credential_ref":"env://<TENANT_UUID>/RESEND_CONFIG","enabled":true}`. The API stores only the tenant-bound reference.
4. Create an Email template and mark it approved only after the content has been reviewed. Campaign content must carry its `template_id`, `subject` and `body`. Each recipient must have explicit Email consent.
5. Set `VYTRON_CAMPAIGN_SENDER_ENABLED=true` in `.env.production`, then start the isolated sender:
   ```bash
   docker compose --env-file .env -f docker-compose.production.yml --profile campaign-sender up -d --build campaign-sender-worker
   ```
6. Launch the campaign through `POST /v1/campaigns/{campaign_id}/launch`. The API validates the tenant provider, approved template and consent, then writes one idempotent dispatch/outbox reservation per recipient. The worker submits the messages; the public webhook verifies the raw Resend signature and the delivery worker applies the callback.
7. Confirm queued/sent/delivered/failed counts in Campaign Studio. Perform a test send to an owned mailbox before expanding the audience.

Do not enable the sender unless the provider credential, verified webhook, consent records, approved template and worker health are all confirmed. Campaign launch only queues durable work; provider calls happen in the separate sender worker.

## Backup schedule

### Cassandra snapshots (per node)

Run `bash ops/backup/cassandra_snapshot.sh` on every Cassandra node after configuring `nodetool`, `mc`, `BACKUP_ROOT`, `MINIO_ALIAS` and `BACKUP_BUCKET`. The script flushes the keyspace, creates a named node-local snapshot, archives SSTables, generates a SHA-256 checksum and uploads the archive and manifest. It intentionally retains the local snapshot until a separate retention job removes it.

Run backups at least daily and before every schema/replication upgrade. Snapshot every node within one coordinated backup window. Keep immutable/off-site copies with documented retention and encryption. After upload, run `ops/backup/verify_remote_cassandra_backup.sh` with the exact host directory and snapshot tag. It downloads the remote archive, checksum and manifest, verifies the SHA-256 digest and tar structure, and emits a digest/size evidence summary. This verifies downloadability and archive integrity, not SSTable loadability or cluster-wide point-in-time consistency. See `ops/backup/README.md`.

### Stalwart mail data (selected K3s topology)

Use the coordinated CSI snapshot helper documented in `deploy/k8s/production/README.md` and `ops/backup/stalwart_volume_snapshots.sh`. It stops the single Stalwart replica briefly, creates both configuration and mail-data snapshot objects, restores the replica immediately, then waits for both snapshots to become ReadyToUse. An exit trap attempts to restore the replica if an earlier operation fails. Schedule this during a maintenance window because inbound delivery, IMAPS, Submission and webmail are unavailable during the snapshot window.

A Kubernetes VolumeSnapshot is not an off-site backup by itself. Configure the CSI provider's supported snapshot export/replication to an encrypted, separately administered location; define retention and deletion protection; and record snapshot IDs, PVC source names, storage class, creation time and copy status. Test restoring both snapshots together into an isolated namespace/cluster with the same Stalwart version before launch and quarterly. Verify mailbox login, folders and retrieval of known synthetic messages before declaring the restore successful. Do not restore over the live PVCs during a drill.

### MinIO objects

Enable bucket versioning and server-side encryption on the primary object store. Configure replication to an independent off-site bucket and monitor replication health. The `ops/backup/minio_mirror.sh` script mirrors current objects and prints source/destination sizes; it does not verify object content, preserve historical versions, or replace object-version replication or an application-level restore test. For a sample restore, download the object from the destination and compare it with a trusted source checksum; equal bucket sizes are not proof of integrity. See `ops/backup/README.md`.

Redis is operational rate-limit state and may be rebuilt; it is not the canonical VYTRON data store. Kafka must use replicated topics and durable broker storage with documented retention. Back up configuration and secrets through the organization's secret-management process, never by copying them into a public artifact bucket.

## Application rollback and Cassandra forward-fix strategy

VYTRON uses additive Cassandra migrations. The release process does not promise automatic schema downgrades: dropping columns/tables or reversing data migrations can destroy data written by a newer version. Database rollback is therefore a controlled forward-fix unless a migration-specific, reviewed reversible procedure is documented and tested.

### Before each release

1. Record the deployed Git SHA and pin the API, frontend and worker image digests. Never deploy mutable `latest` tags.
2. Take and verify the coordinated Cassandra snapshots and MinIO backup/replication checkpoint described above. Record Kafka topic retention/offset boundaries.
3. Apply additive CQL migrations to staging first. Run the full backend/frontend CI suite and migration smoke tests against a disposable cluster.
4. Confirm the previous application image digests remain available for a code-only rollback. Record schema compatibility of the previous release with every new column/table/query introduced by the candidate.

### Roll back application code

1. Stop campaign sender and scheduled campaign workers first. Do not blindly restart them against an older app during an in-flight send; provider-accepted messages cannot be recalled.
2. Preserve logs, queue state, dispatch IDs, worker heartbeats, and the failed release SHA. Pause scheduled workflows/campaigns if their semantics changed.
3. Roll API/frontend/worker services back together to the previous pinned image digests. Do not roll one worker independently if it shares a changed event/state contract.
4. Keep additive Cassandra tables and columns in place. The old code must be verified to tolerate them. Do not run ad-hoc `DROP`, `TRUNCATE`, reverse CQL or destructive data edits.
5. Verify readiness, auth, Inbox, Customer 360, workflow leases, campaign dispatch state, analytics and mail sync. Re-enable sender workers only after confirming no duplicate or ambiguous provider send can occur.

### Data recovery / forward-fix

If the release wrote incompatible or corrupt data, stop the affected writer and record the exact tenant, partition keys, timestamps and IDs. Restore into an isolated cluster first, compare records, then use a reviewed and tenant-scoped repair/forward migration. A production restore requires an explicit maintenance window, verified backup, approved RPO/RTO, a reconciliation plan for writes made after the backup, and sign-off by the database owner. Never overwrite a live cluster directly as a rollback shortcut.

The rollback plan is documented but still requires change-board/operator approval and a witnessed rehearsal on the target topology. Until that is recorded, production release acceptance remains blocked.

## Restore drill (required before launch and quarterly)

1. Provision an isolated Cassandra restore cluster on the same Cassandra major/minor version, with a matching schema and DC/rack configuration. Never restore over production as a drill.
2. Download one Cassandra archive and checksum from the off-site target. Verify it:
   ```bash
   BACKUP_ARCHIVE=/restore/vytron_snapshot.tar.gz bash ops/backup/verify_snapshot.sh
   ```
3. Extract the archive into a staging directory, preserve the original SSTable/table directory layout, and use `sstableloader` from the matching Cassandra release to load each table directory into the isolated cluster. Do not copy SSTables into a running production data directory.
4. Validate row counts and application-level samples across tenants: contacts, conversations/messages, deals/tasks, workflow definitions/runs, campaigns/dispatch state, consent, audit records and mail sync mappings.
5. Restore MinIO objects from the replicated bucket/version and verify report downloads. Restore Kafka from its backup/replication strategy or document the replay boundary; validate durable Cassandra outboxes after Kafka recovery.
6. Bring up VYTRON against the isolated restore endpoints and verify health, tenant isolation, authentication, Customer 360, Inbox, report downloads and worker lag.
7. Record RPO, RTO, missing objects, row mismatches, elapsed times and corrective actions. After completing the isolated restore and application checks, append a passing or failed evidence record with `ops/backup/record_restore_evidence.sh`; the recorder rejects non-isolated targets and stores only operational metadata, not credentials or customer content. Protect and externally retain the evidence file and its SHA-256. See `ops/backup/README.md`. A snapshot is not considered a successful backup until a restore drill passes.

## Release acceptance checklist

- [ ] Correct NTS replication/RF verified on all nodes; repair schedule and consistency level approved.
- [ ] All API and worker Cassandra connections use TLS and authentication.
- [ ] Kafka listeners/clients use TLS with authentication; topic replication/min ISR reviewed.
- [ ] Redis and MinIO TLS/authentication, health/failover and quotas tested.
- [ ] SMTP OTP/invitation delivery, domain DNS and deliverability tested.
- [ ] Meta WhatsApp and Telegram provider accounts approved; webhook signatures, template status and test sends verified.
- [ ] Provider consent, unsubscribe, idempotency, retry and dead-letter paths verified with real provider test accounts.
- [ ] Caddy TLS, redirects, HSTS, DNS, firewall and external scan verified.
- [ ] Backup artifacts uploaded, checksums verified and restore drill recorded.
- [ ] Load, failover, worker restart, replay, tenant isolation and security tests pass.
- [ ] Alerts, dashboards, log retention, paging ownership and incident runbooks assigned.
- [x] Document code rollback and Cassandra forward-fix strategy; database downgrades are not assumed.
- [ ] Obtain database-owner/change-board approval and rehearse rollback/forward-fix on the target topology.

## Operational commands

```bash
# Inspect API and worker health
docker compose --env-file .env -f docker-compose.production.yml ps
docker compose --env-file .env -f docker-compose.production.yml logs --tail=200 api workflow-worker customer360-index-worker customer360-reconciliation-worker analytics-rollup-worker campaign-delivery-worker

# Verify public HTTPS and API readiness
curl -fsS https://$VYTRON_DOMAIN/health/ready

# Scrape metrics only from a private network; include the bearer token.
curl -fsS -H "Authorization: Bearer $VYTRON_METRICS_TOKEN" http://api:8000/metrics
```

Metrics are intentionally not routed through Caddy. They are low-cardinality service metrics, not a full tracing/logging deployment. Configure centralized logs/traces and paging in the production monitoring system before launch.
