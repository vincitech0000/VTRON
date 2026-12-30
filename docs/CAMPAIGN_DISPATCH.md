# Campaign dispatch queue and provider contract

This increment adds the first durable queue reservation primitive. It does not
activate sending.

## Existing installations

Apply the expanded migration after the original campaign dispatch migration:

```sh
cqlsh <cassandra-host> 9042 -f database/campaign_dispatch_queue.cql
```

The idempotency reservation and outbox append use one Cassandra conditional
batch. Both tables share the same deterministic shard partition. The LWT
ensures only the first request for a tenant/campaign/contact/channel key
appends an outbox event; duplicate requests receive the original dispatch ID.

The outbox is a durable handoff, not proof of delivery. A consumer and
reconciliation process must materialize dispatch ledger rows and publish
Kafka events. No worker is enabled by this change.

## Provider contract

CampaignProviderAdapter defines send() and verify_webhook(). Adapters must be
registered explicitly at application startup. Configuration alone cannot
activate a provider: the matching adapter must also be installed. There are
no production adapters registered in this increment.

The next increment will add authenticated webhook verification, provider-event
deduplication, and a delivery-state transition service. Campaign launch remains
HTTP 503 until the full worker, provider approval, credential isolation,
dispatch-time checks and webhook path are implemented.
