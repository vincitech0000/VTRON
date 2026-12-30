# Campaign audience segments

VYTRON supports reusable, tenant-scoped dynamic audience segments.

## API

- `POST /v1/segments` creates a saved segment.
- `GET /v1/segments` lists saved segments for the authenticated tenant.
- `GET /v1/segments/{segment_id}/preview?limit=100` previews matching contacts.
- Campaigns may set `audience: {"segment_id": "..."}`; campaign preview resolves the current segment membership and then independently checks consent for the campaign's channel.

Example segment body:

```json
{
  "name": "Active VIP customers",
  "match": "all",
  "conditions": [
    {"field": "status", "op": "eq", "value": "active"},
    {"field": "tags", "op": "contains", "value": "vip"}
  ]
}
```

Supported fields are `status`, `email`, `phone`, and `tags`. Supported operators are `eq`, `neq`, `contains` (tags only), and `exists`. A segment has 1–20 conditions and uses either `all` or `any` matching.

## Safety and current limits

- All segment reads and writes are scoped by the authenticated tenant ID.
- Segment evaluation reads only the tenant's Cassandra contact partition; it does not use `ALLOW FILTERING`.
- Segment evaluation is capped at 10,000 contacts. A larger result is rejected rather than silently truncated.
- Campaign preview is capped at 500 matched recipients.
- A segment is dynamic: membership is evaluated when the preview is requested, not frozen when the campaign draft is created.
- Every campaign preview independently checks `contact_channel_consent_by_contact`; consent for one channel never grants consent for another.
- This feature previews audiences only. It does not dispatch messages.

## Existing Cassandra deployments

Apply `database/campaign_segments.cql` to the existing VYTRON keyspace before using the segment API. Fresh installations receive the table through `database/schema.cql`.
