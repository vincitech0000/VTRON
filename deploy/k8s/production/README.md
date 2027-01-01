# VYTRON on K3s (production)

This deployment bundle targets a multi-node K3s cluster with an existing Traefik ingress controller and externally operated Cassandra, Kafka, Redis and MinIO services. It does not install or reconfigure the VPN, K3s control plane, databases, broker cluster or DNS. Those must be provisioned and verified first.

## Architecture

- Three API replicas and three Next.js frontend replicas, spread across Kubernetes nodes. API and frontend use ClusterIP Services only.
- One replica each for workflow, Customer 360 index/reconciliation, email inbox sync, campaign scheduling, campaign delivery and analytics report workers.
- Traefik provides HTTPS ingress, HTTP-to-HTTPS redirect, HSTS, nosniff, frame-deny and referrer-policy headers. Only the ingress controller publishes HTTP(S) ports.
- Stalwart is bundled as a single-replica StatefulSet with retained configuration/data PVCs. JMAP/Webmail is routed through Traefik; SMTP/Submission/IMAPS use a separate L4 LoadBalancer Service.
- All VYTRON application pods run non-root, drop Linux capabilities, use RuntimeDefault seccomp and do not mount a Kubernetes service-account token. Stalwart runs as its upstream UID/GID 2000 and retains only NET_BIND_SERVICE for mail listeners.


## Mail acceptance test after preflight

Record sanitized evidence in [MAIL_ACCEPTANCE_EVIDENCE_TEMPLATE.md](../../../docs/MAIL_ACCEPTANCE_EVIDENCE_TEMPLATE.md).

After DNS has propagated and Stalwart is Ready, use a controlled external mailbox (not a VYTRON tenant mailbox) to verify the complete mail path:

1. Send a message from an external provider to a test address hosted on Stalwart. Confirm it is accepted, DKIM-signed and visible over IMAPS/JMAP.
2. Reply from the hosted mailbox through authenticated Submission/465. Confirm the external recipient receives it and that SPF, DKIM and DMARC pass in the recipient's authentication results.
3. Verify TLS certificates and hostnames on SMTP/465, IMAPS/993 and HTTPS/443 from outside the VPN.
4. Confirm the VYTRON mailbox UI can authenticate and read the test mailbox, then confirm shared Inbox sync imports the message into the correct tenant and does not expose it to another tenant.
5. Record message IDs, timestamps and sanitized authentication results. Do not use real customer data for this acceptance test.


## Prerequisites

1. K3s cluster healthy and reachable from the deployment operator. Ensure at least three schedulable nodes for API/frontend replica spreading and disruption budgets.
2. Traefik installed with the traefik.io/v1alpha1 Middleware CRD. It serves the VYTRON application hostname; Stalwart publishes its own HTTPS listener directly through its mail LoadBalancer.
3. External Cassandra and Kafka reachable from every relevant worker pod; Redis and MinIO reachable from API/report workers.
4. MetalLB or an external L4 load balancer able to allocate a stable public IP to the `stalwart-mail` Service. For a multi-site VPN cluster, use a routed/BGP-capable design or an upstream L4 load balancer; do not assume MetalLB L2 announcements cross routed VPN segments. Allow inbound/outbound TCP/25 and inbound TCP/465, TCP/993 and TCP/443. Configure reverse DNS (PTR) for the allocated IP.
5. A default StorageClass with durable ReadWriteOnce volumes. The Stalwart StatefulSet requests 5 GiB for configuration and 100 GiB for mail data; resize before first deployment if necessary.
6. Complete Cassandra keyspace replication and all migrations in docs/PRODUCTION_RUNBOOK.md before starting application workloads.
7. Public DNS for app.example.com and mail.example.com. Obtain the app HTTPS certificate for the Traefik ingress; Stalwart obtains its own mail/WebUI certificate using DNS-01 ACME. Configure the mail domain's MX, SPF, DKIM, DMARC and PTR records. Replace the app hostname in ingress.yaml and both hostnames in the protected environment.
8. Build and push the backend and frontend images to a registry reachable by every K3s node. The frontend image must be built with NEXT_PUBLIC_API_BASE_URL=https://<your-domain> because that value is compiled into the Next.js browser bundle.

## Prepare images

Use an immutable release tag and the same backend image for API and all workers:

```bash
export REGISTRY=ghcr.io/vincitech0000
export RELEASE_TAG=vytron-release-1
export DOMAIN=app.example.com

docker build -f backend/Dockerfile -t "$REGISTRY/vtron-api:$RELEASE_TAG" backend
docker push "$REGISTRY/vtron-api:$RELEASE_TAG"

docker build -f frontend/Dockerfile \
  --build-arg NEXT_PUBLIC_API_BASE_URL="https://$DOMAIN" \
  -t "$REGISTRY/vtron-web:$RELEASE_TAG" frontend
docker push "$REGISTRY/vtron-web:$RELEASE_TAG"
```

Replace REPLACE_WITH_RELEASE_TAG in workloads.yaml, workers.yaml and preflight-job.example.yaml with the same immutable backend release tag; replace it in workloads.yaml for the frontend image with the frontend tag. The optional campaign-sender.example.yaml uses the backend tag. Do not use latest for production.

## Stalwart mail service

The default Kustomize bundle includes Stalwart. It is deliberately a single replica: the two PVCs preserve server configuration and mailbox data, but this is not clustered mail-store HA.

Before creating the namespace Secrets, add these non-placeholder values to the protected `.env.production` file used for `vytron-secrets`:

```dotenv
STALWART_HOSTNAME=mail.example.com
STALWART_PUBLIC_URL=https://mail.example.com
STALWART_API_URL=https://mail.example.com
STALWART_API_TOKEN=<dedicated-management-api-key>
STALWART_MAIL_DOMAIN=example.com
STALWART_DKIM_SELECTOR=<selector-published-by-Stalwart>
SMTP_HOST=mail.example.com
SMTP_PORT=465
SMTP_USERNAME=<dedicated-smtp-account>
SMTP_PASSWORD=<smtp-account-password>
SMTP_FROM=<verified-sender-address>
SMTP_USE_SSL=true
SMTP_STARTTLS=false
```

Keep `STALWART_API_TOKEN` least-privileged and server-side. It must never be exposed to the frontend. The API and email sync worker read these values from the same Kubernetes Secret.

The `stalwart-mail` Service is type LoadBalancer and uses `externalTrafficPolicy: Local` to preserve source IPs. Wait for MetalLB/the external L4 load balancer to assign its stable public IP. Point public DNS `mail.example.com` to that IP and set the mail domain MX record to `mail.example.com`; configure PTR at the IP provider. Publish the exact SPF/DKIM/DMARC records generated by Stalwart. The public service exposes SMTP/25, Submission/465, IMAPS/993 and HTTPS/443. Port 443 serves Stalwart Web/JMAP directly; no mail-host Ingress or Kubernetes TLS Secret is required. Stalwart manages its own protocol/Web certificate through DNS-01 ACME.

The `stalwart-internal` ClusterIP Service exposes HTTPS/443 and Submission/465 to VYTRON pods. Configure split-horizon cluster DNS so `mail.example.com` resolves to the ClusterIP of `stalwart-internal` from inside the cluster, while public DNS resolves it to the LoadBalancer IP. This keeps `SMTP_HOST` and `STALWART_API_URL` on the same certificate hostname and avoids depending on public-IP hairpin NAT. Keep TLS hostname verification enabled.

After applying the default bundle, bootstrap Stalwart through a temporary local port-forward:

```bash
kubectl -n vytron port-forward statefulset/stalwart 8081:8080
# In another terminal:
kubectl -n vytron logs statefulset/stalwart | grep -A8 'bootstrap mode'
```

Open `http://127.0.0.1:8081/admin`, complete the setup wizard using the exact `STALWART_HOSTNAME` and hosted mail domain, configure a DNS-01 ACME provider for Stalwart's SMTP/IMAPS/HTTPS certificate, and keep automatic DKIM signing enabled. Bootstrap mode serves only port 8080; the StatefulSet startup probe allows up to one hour for the one-time wizard. After finishing the wizard, restart the StatefulSet so Stalwart leaves bootstrap mode and starts its normal HTTPS/mail listeners:

```bash
kubectl -n vytron rollout restart statefulset/stalwart
kubectl -n vytron rollout status statefulset/stalwart --timeout=10m
```

Then confirm the pod is Ready and its `/healthz/live` HTTPS endpoint responds before proceeding. Change the temporary administrator password. Create a dedicated SMTP account and a dedicated JMAP management API key with only the permissions documented in `docs/STALWART_MAIL_ADMIN.md` and `docs/SHARED_EMAIL_INBOX.md`. Update the protected Secret and restart the API and email sync worker after credential rotation.

Stalwart terminates HTTPS itself on port 443 using its DNS-01 ACME certificate. VYTRON calls `https://mail.example.com` from inside the cluster through the split-horizon `stalwart-internal` ClusterIP mapping. Do not disable TLS verification or point the JMAP API at an untrusted certificate. The bootstrap/setup listener on port 8080 is not exposed by a Service or Ingress; access it only through the temporary port-forward.

The two PVCs are retained when the StatefulSet is deleted or scaled down. Use a CSI storage class with durable block storage and tested snapshots. Include both claims in encrypted backups and complete a Stalwart restore drill. One Stalwart replica is a single-writer service, not an HA mail cluster; do not copy its live RocksDB data directory between nodes.


### Stalwart backup snapshots

The Stalwart StatefulSet has two persistent claims: `stalwart-etc-stalwart-0` and `stalwart-data-stalwart-0`. Configure and test a CSI `VolumeSnapshotClass` whose snapshots are durable and independently copied off-cluster. The helper below briefly stops mail services so the configuration and RocksDB data snapshots represent one coordinated application-consistent point in time:

```bash
STALWART_VOLUME_SNAPSHOT_CLASS=<your-tested-snapshot-class> \
CONFIRM_STALWART_DOWNTIME=YES \
bash ops/backup/stalwart_volume_snapshots.sh
```

The script refuses to run without the explicit downtime acknowledgement, checks both PVCs and the snapshot API, creates both snapshot objects while Stalwart is stopped, then restarts Stalwart before waiting for the storage backend to finish snapshotting. An exit trap also attempts to restore the single replica if an earlier operation fails. It does not copy snapshots off-cluster, configure retention, or prove restoreability. Export/copy the snapshots using your CSI provider's supported mechanism, encrypt them, retain them off-site, and perform an isolated restore drill before launch and quarterly. Keep the original snapshot objects until the off-site copies and restore have been verified.

Inspect the two retained snapshot objects and their bound content objects with `kubectl -n vytron get volumesnapshot -l app.kubernetes.io/component=stalwart-backup -o wide` and `kubectl get volumesnapshotcontent`. Record the snapshot/content names and provider-side backup identifiers in the evidence template.


## Prepare Kubernetes Secrets

Create the namespace first. Use a secret manager or protected input files; never commit these files:

```bash
kubectl create namespace vytron
kubectl -n vytron create secret generic vytron-secrets --from-env-file=.env.production
kubectl -n vytron create secret generic vytron-ca-bundle \
  --from-file=cassandra-ca.pem=/secure/ca/cassandra-ca.pem \
  --from-file=kafka-ca.pem=/secure/ca/kafka-ca.pem \
  --from-file=redis-ca.pem=/secure/ca/redis-ca.pem \
  --from-file=minio-ca.pem=/secure/ca/minio-ca.pem
kubectl -n vytron create secret docker-registry vytron-registry \
  --docker-server=ghcr.io --docker-username="$REGISTRY_USER" \
  --docker-password="$REGISTRY_TOKEN"
kubectl -n vytron create secret tls vytron-tls \
  --cert=/secure/tls/fullchain.pem --key=/secure/tls/privkey.pem
```

For secret rotations, use kubectl create secret with --dry-run=client -o yaml piped to kubectl apply -f -, using a protected input file. Restrict Secret RBAC; Kubernetes Secrets are base64-encoded and must be protected with encryption at rest and least-privilege access.

## Deploy private workloads first

The Kustomize entrypoint deliberately excludes Ingress. Apply the private services and workers first:

```bash
kubectl apply -k deploy/k8s/production
kubectl -n vytron rollout status deployment/vytron-api
kubectl -n vytron rollout status deployment/vytron-frontend
kubectl -n vytron get pods -o wide
```

Run the live dependency preflight Job before creating any Ingress:

```bash
kubectl -n vytron delete job vytron-production-preflight --ignore-not-found
kubectl apply -f deploy/k8s/production/preflight-job.example.yaml
kubectl -n vytron wait --for=condition=complete job/vytron-production-preflight --timeout=300s
kubectl -n vytron logs job/vytron-production-preflight
```

The Job checks Cassandra TLS/auth and NetworkTopologyStrategy RF>=3 in every expected DC, Kafka TLS/SASL metadata access, Redis TLS/PING, MinIO bucket access, authenticated Stalwart JMAP management access, MX/SPF/DKIM/DMARC DNS records, and authenticated SMTP submission over TLS. It never sends email or publishes Kafka messages. If it fails, fix the external service, secret or trust root and rerun it. Do not publish Ingress after a failed preflight.

After all seven dependency checks pass, open public DNS/firewall 80/443 and apply Traefik Ingress:

```bash
kubectl apply -f deploy/k8s/production/ingress.yaml
kubectl -n vytron get ingress
kubectl -n vytron get pods -o wide
```

The API exposes /health/ready and /health/live. The /metrics endpoint is deliberately not exposed by Ingress; configure Prometheus to scrape it only inside the cluster with its bearer token.

## Campaign sender activation

The campaign sender is not included in the default Kustomize set. Resend Email is the only outbound campaign provider with provider-side idempotency; WhatsApp, Telegram and SMS remain fail-closed. After tenant credentials, signed Resend webhook, approved Email template and consent have been verified:

```bash
kubectl apply -f deploy/k8s/production/campaign-sender.example.yaml
kubectl -n vytron scale deployment/vytron-campaign-sender-worker --replicas=1
kubectl -n vytron rollout status deployment/vytron-campaign-sender-worker
```

Only set VYTRON_CAMPAIGN_SENDER_ENABLED=true in the protected Secret environment when that integration is intentionally enabled.

## Rollout and recovery

- Run one release at a time; keep the previous immutable image tags recorded for rollback.
- Watch kubectl rollout status, worker logs, Cassandra outbox lag and worker heartbeat tables.
- Keep external Cassandra RF, repair schedule, Kafka replication/min.insync.replicas, Redis HA and MinIO replication configured independently of K3s.
- Back up Cassandra and MinIO using ops/backup/; perform the isolated restore drill in docs/PRODUCTION_RUNBOOK.md.
- Configure PodDisruptionBudgets and spread constraints only after at least three suitable nodes are schedulable.
- A Kubernetes rollout or passing manifest validation is not proof that the VPN, databases, TLS, provider credentials or restore process work. Complete live preflight and recovery checks before production traffic.

## Important Cassandra topology note

NetworkTopologyStrategy RF=3 requires at least three replicas in every Cassandra datacenter. A five-node 3+2 placement across two distinct DCs does not satisfy RF=3 in both DCs. Choose the Cassandra DC/rack topology with the actual five-node placement, latency and failure domains before applying the production keyspace migration; do not relabel datacenters to bypass that requirement.
