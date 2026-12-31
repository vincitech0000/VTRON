# VYTRON analytics ledger, rollups and exports

## Source of truth

The `analytics_events_by_tenant_day` table is the event ledger. It is tenant- and UTC-day-partitioned, and its deterministic event IDs make repeat writes idempotent. Metrics only include events recorded after analytics instrumentation was enabled; older history is not inferred.

Each event writer also upserts one replaceable dirty marker for its tenant/day in `analytics_rollup_dirty_by_shard`. The marker carries a random token. A single marker per tenant/day coalesces repeated activity without creating an unbounded queue of duplicate work.

## Rollup worker

Run the worker as a separate container:

```bash
docker compose up -d --build analytics-rollup-worker
docker compose logs -f analytics-rollup-worker
```

The polling interval is `VYTRON_ANALYTICS_ROLLUP_POLL_SECONDS` (default 60 seconds, bounded to 15–3600). The worker drains a bounded number of dirty entries per shard and counts each known metric partition from the authoritative event ledger. It writes a daily JSON aggregate and then conditionally removes the dirty marker only when its token still matches the token that was read before aggregation.

If a new event changes the token while aggregation is running, the conditional delete does not apply. The marker remains for a later pass. If aggregation fails, the dirty marker remains. The worker heartbeat is stored in `analytics_rollup_worker_heartbeat_by_environment`.

## Dashboard consistency behavior

`GET /v1/analytics/overview?days=7` first checks for a dirty marker for each tenant/day. If the day is clean and a rollup exists, the API reads the daily aggregate. If the day is dirty or has no completed aggregate yet, it reads the matching event-ledger metric partitions directly. This prevents a stale daily snapshot from hiding newer events.

The dashboard uses UTC event days. Campaign delivery and customer lifecycle dashboards use their own specialized tenant-partitioned event projections; the daily overview rollup does not replace those ledgers.

The worker is an aggregate materializer, not a historical source repairer: it can recompute daily totals from events that are present in the ledger, but it cannot recreate events that were never recorded or infer pre-instrumentation activity.

## Schema migration

Fresh installs include the rollup tables in `database/schema.cql`. Existing installations apply the updated additive migration:

```bash
cqlsh <CASSANDRA_HOST> <CASSANDRA_PORT> -u <CASSANDRA_USERNAME> -p '<CASSANDRA_PASSWORD>' -f database/analytics.cql
```

Take a verified backup and validate on staging before production. Run the worker only after the migration is applied.

## Export and retention

The analytics API includes CSV exports for overview, alert logs, alert audit and report runs, XLSX alert-management export, and PDF aggregate reports. Owner-only report download history and tenant-configurable report retention are supported. The scheduled analytics report worker removes expired artifacts from local archive storage or MinIO and expires the associated download metadata.

Report delivery via SMTP and MinIO archival still require live service configuration and acceptance testing. Export generation in CI does not verify external SMTP delivery or object-store durability.


## Agent workload

`GET /v1/analytics/agent-workload?days=30` groups recorded, actor-attributed CRM actions by actor UUID over a 1–30 day UTC window. The initial metric set is outbound messages, deals created and tasks created. Inbound customer messages are excluded; events without an actor are returned separately as unattributed. The endpoint has a hard 20,000-event scan budget and returns HTTP 413 when the request exceeds that budget. This is an operational activity count, not a productivity or quality score. It does not infer user names for deleted/deactivated accounts or actions that occurred before instrumentation.

## Revenue and pipeline snapshot

`GET /v1/analytics/revenue` reads the tenant's current CRM deals and groups won, open and lost opportunity values by currency. It never converts currencies or adds values across currencies. A deal is categorized using the normalized status/stage text; values whose decimal representation is invalid are counted separately and treated as zero for aggregation. The endpoint is bounded to 10,000 deal rows and returns HTTP 413 if the requested bound is exceeded.

This is a CRM opportunity-value snapshot, not recognized accounting revenue, invoices issued, payments received or cash collected. The exact monetary semantics depend on how the workspace records deal values and statuses.
