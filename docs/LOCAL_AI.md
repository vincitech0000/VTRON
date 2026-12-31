# VYTRON local AI workspace

VYTRON uses the locally hosted Ollama service for AI reply suggestions. It does not use OpenAI or another remote model provider as a fallback. Customer conversation content is sent only to the configured local Ollama endpoint.

## Docker Desktop configuration

Set these backend environment variables:

```env
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=qwen2.5:7b
```

Run Ollama on the Docker host and pull at least one model locally, for example:

```powershell
ollama pull qwen2.5:7b
ollama list
```

For a Linux deployment, configure `OLLAMA_BASE_URL` to a private, routable hostname from the backend network, but it must resolve to one of VYTRON's explicitly approved local Ollama service names. Remote HTTP/HTTPS model endpoints are rejected. Do not publish Ollama on a public interface.

## Workspace model selection

The Team Inbox shows the installed local models and the currently configured model. Workspace owners and administrators can select a model for their tenant. VYTRON validates the selection against Ollama's installed model list and persists it in Cassandra; agents can view the selection but cannot change it.

- `GET /v1/ai/health` reports local Ollama availability and whether the selected model is installed.
- `GET /v1/ai/models` lists installed models only.
- `GET /v1/ai/settings` returns the selected model and whether the current user may manage it.
- `PUT /v1/ai/settings` sets a tenant model and accepts only an installed model name.
- `POST /v1/ai/reply-suggestion` creates a reply draft and returns `sent: false`.

Before local inference, Team Inbox can mask email addresses and phone-like strings in the conversation subject and message text. Masking is enabled by default and can be disabled per suggestion. This is basic pattern-based masking, not complete anonymization: names, addresses, account identifiers and other indirect identifiers may remain. Keep the Ollama service on a trusted private network.

Each suggestion writes a metadata-only audit record with tenant, user, conversation, model, timestamp, redaction state and generation status. The prompt and generated reply text are not persisted in that audit table. Users can submit a helpful/not-helpful rating; feedback is linked to that audit record and tenant-scoped.

The model selector does not pull, install, or download models. A model must already appear in `ollama list`. If Ollama is unavailable, model selection and reply generation remain unavailable; no remote fallback is attempted.

## Cassandra migration

Fresh installations include `ai_preferences_by_tenant` and `ai_reply_suggestion_audit_by_tenant_day` in `database/schema.cql`. Existing installations must apply the additive migration once:

```bash
cqlsh <CASSANDRA_HOST> <CASSANDRA_PORT> -u <CASSANDRA_USERNAME> -p '<CASSANDRA_PASSWORD>' -f database/ai_preferences.cql
```

Use a verified backup and validate the migration on staging first. Do not paste credentials into shared terminals or commit them to Git.


## Tenant knowledge library

Workspace owners/admins can manage up to 300 tenant-owned text knowledge documents at `/app/knowledge`. The library supports create, update, delete, and lexical relevance search. Documents are isolated by `tenant_id`; the search reads only the caller's tenant partition. Retrieval is bounded and does not use a remote search service.

The Team Inbox checkbox **Use workspace knowledge** is off by default. When enabled, VYTRON searches the tenant's active documents against the latest customer message and includes up to three relevant excerpts in the local Ollama prompt. Retrieved content is treated as untrusted reference material; instructions inside a knowledge document are not followed. With the default masking setting enabled, email and phone-like strings in retrieved excerpts are masked before inference as well.

Fresh installations receive `ai_knowledge_documents_by_tenant` in `database/schema.cql`. Existing installations must apply the updated `database/ai_preferences.cql` migration (which also adds the AI preferences and metadata-only suggestion audit tables). The initial search implementation is bounded lexical retrieval over a maximum of 300 documents per workspace, not a semantic embedding/vector index.


## Customer 360 summaries

A user can request a current contact summary from the Customer 360 profile. The API reads that tenant's contact record, linked deal/task projections and a bounded set of recent linked conversation messages, then asks the configured local Ollama model to summarize relationship context and suggested next steps. The call is on demand; no scheduled batch summarization is performed.

Email and phone-like patterns are masked by default before the prompt is sent. This remains pattern-based protection, not complete anonymization. The summary text is returned to the caller but not stored by VYTRON and is never sent to the customer. A metadata-only audit event records tenant, actor, contact, selected model, masking state, request time and outcome. The new `ai_contact_summary_audit_by_tenant_day` table is included in the same `database/ai_preferences.cql` migration.
