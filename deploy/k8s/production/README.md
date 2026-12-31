# VYTRON on K3s (production)

This deployment bundle targets a multi-node K3s cluster with an existing Traefik ingress controller and externally operated Cassandra, Kafka, Redis and MinIO services. It does not install or reconfigure the VPN, K3s control plane, databases, broker cluster or DNS. Those must be provisioned and verified first.

## Architecture

- Three API replicas and three Next.js frontend replicas, spread across Kubernetes nodes. API and frontend use ClusterIP Services only.
- One replica each for workflow, Customer 360 index/reconciliation, email inbox sync, campaign scheduling, campaign delivery and analytics report workers.
- Traefik provides HTTPS ingress, HTTP-to-HTTPS redirect, HSTS, nosniff, frame-deny and referrer-policy headers. Only the ingress controller publishes public ports.
- All application pods run non-root, drop Linux capabilities, use RuntimeDefault seccomp and do not mount a Kubernetes service-account token.
- Cassandra, Kafka, Redis, MinIO and SMTP are reached over private VPN/network paths using credentials from Kubernetes Secrets and CA roots mounted read-only.

## Prerequisites

1. K3s cluster healthy and reachable from the deployment operator. Ensure at least three schedulable nodes for API/frontend replica spreading and disruption budgets.
2. Traefik installed with the traefik.io/v1alpha1 Middleware CRD. If using another ingress controller, translate ingress.yaml and keep the same HTTPS-only routes/security headers.
3. External Cassandra and Kafka reachable from every relevant worker pod; Redis and MinIO reachable from API/report workers; SMTP reachable from API pods.
4. Complete Cassandra keyspace replication and all migrations in docs/PRODUCTION_RUNBOOK.md before starting application workloads.
5. Public DNS for app.example.com and a valid TLS certificate. Replace the hostname in ingress.yaml and VYTRON_CORS_ORIGINS / VYTRON_FRONTEND_URL in the protected environment.
6. Build and push the backend and frontend images to a registry reachable by every K3s node. The frontend image must be built with NEXT_PUBLIC_API_BASE_URL=https://<your-domain> because that value is compiled into the Next.js browser bundle.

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

The Job checks Cassandra TLS/auth and NetworkTopologyStrategy RF>=3 in every expected DC, Kafka TLS/SASL metadata access, Redis TLS/PING, MinIO bucket access and authenticated SMTP TLS. It never sends email or publishes Kafka messages. If it fails, fix the external service, secret or trust root and rerun it. Do not publish Ingress after a failed preflight.

After all five checks pass, open public DNS/firewall 80/443 and apply Traefik Ingress:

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
