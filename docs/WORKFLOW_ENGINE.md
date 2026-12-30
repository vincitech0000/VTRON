# VYTRON workflow execution engine

## Architecture

Workflow definitions and run history remain in Cassandra. Domain writes and manual run requests enqueue a deterministic event in `workflow_outbox_by_shard`; the separate worker publishes outbox records to Kafka topic `vytron.workflow.events`. The worker consumes from a dedicated consumer group.

- Cassandra outbox: durable bridge from API writes to Kafka; outbox rows are deleted only after Kafka acknowledges publication.
- Kafka: durable event transport and consumer redelivery.
- `workflow_run_state_by_id`: persisted step index, workflow snapshot, payload, status and retry count.
- `workflow_waits_by_shard`: due-time queue; wait steps do not block a worker thread.
- `workflow_trigger_runs_by_event`: stable mapping prevents one repeated domain event from creating a second run for the same workflow.
- `workflow_runs_by_workflow`: customer-visible run history.\n- `workflow_versions_by_tenant`: immutable JSON snapshot captured on each publish; workers execute the version recorded on the run.
- `notifications_by_tenant` and `notifications_by_id`: private in-app notification records and read-state lookup; `/app/notifications` is the user inbox.

## Supported triggers

- Manual run
- Contact created / updated
- Conversation created / resolved
- Deal stage changed

Unsupported triggers are not offered in the builder. Scheduled and overdue triggers need a separate scheduler implementation.

## Supported actions

- `create_task`: creates a tenant-scoped task; linked tasks also update Customer 360's task index.
- `add_tag`: adds a tag to a tenant-owned contact.
- `send_notification`: creates a private in-app notification for the triggering user or an explicit workspace member.
- `wait`: stores a due time in Cassandra and resumes from the persisted next step.
- `condition`: evaluates a dotted payload field and executes nested `then_steps` or `else_steps`. Wait steps are restricted to the top level.

Task and notification IDs are deterministic per run/step. Reprocessing a Kafka message therefore upserts the same resource rather than creating a duplicate.

## Local setup

The development Compose file adds a single-node Kafka KRaft broker and `workflow-worker` container. It is a development topology, not production HA.

Fresh installations receive all worker tables from `database/schema.cql`. Existing installations must apply:

```bash
cqlsh <CASSANDRA_HOST> <CASSANDRA_PORT> -u <CASSANDRA_USERNAME> -p '<CASSANDRA_PASSWORD>' -f database/workflows.cql
```

Then rebuild/start the local stack:

```bash
docker compose up -d --build
docker compose logs -f workflow-worker
```

The API does not require a live Kafka connection: it writes to Cassandra outbox. The worker requires Kafka and Cassandra. Do not deploy the development single-node Kafka broker as a production cluster.

## Operational behavior and limits

- Failed steps are retried through Kafka redelivery up to five attempts; after that the run is marked failed and the consumer offset is committed.
- Wait state survives worker restarts.
- Outbox publication is at-least-once. Duplicate events are handled through stable event/run mappings and deterministic action IDs.
- No external email, WhatsApp, Telegram or SMS is sent by workflow actions. Notifications are in-app only.
- Workflow definitions are read at run start and the version is checked. Editing a published workflow is blocked.
- There is not yet an operator-facing dead-letter queue, lease dashboard, run cancellation, workflow version snapshots, or scheduled/overdue trigger scheduler. Review failed run history and worker logs.
- Multi-node production Kafka, TLS/SASL, replication, monitoring and backpressure tuning are required before production use.
