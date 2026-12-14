# Supabase Configuration for Conversation History

## Overview

The application uses dedicated Supabase configuration for conversation history storage, allowing you to:
- Use a dedicated Supabase project for session data
- Isolate conversation history from other application data
- Apply different security policies or resource limits

## Environment Variables

### Conversation History Configuration (Required)

```bash
# Dedicated Supabase instance for conversation history
CORE_AUTOMATION_SUPABASE_URL=https://your-conversation-project.supabase.co
CORE_AUTOMATION_SUPABASE_API_KEY=your-service-role-key
```

**Note:** Session and memory storage use `CORE_AUTOMATION_SUPABASE_URL` and
`CORE_AUTOMATION_SUPABASE_API_KEY` only. Those keys are checked when the first
session or memory call runs (`adk_server.get_session_service` /
`get_memory_service`), not at process import. `SUPABASE_URL` / `SUPABASE_API_KEY`
are separate settings for other integrations; they are not required to boot
`adk-server`.

## Setup

### Configure Conversation History Supabase

You can use either a dedicated or the same Supabase project as your main instance:

**Setup Steps:**
1. Choose or create a Supabase project for conversation history
2. Apply the migrations in `supabase/migrations/`:
   ```bash
   supabase link --project-ref your-project-ref
   supabase db push
   ```
3. Set environment variables:
   ```bash
   CORE_AUTOMATION_SUPABASE_URL=https://your-conversation-project.supabase.co
   CORE_AUTOMATION_SUPABASE_API_KEY=eyJhbGci...  # Service role key
   ```

**Tip:** For better isolation, use a dedicated Supabase project with:
- ✅ Independent scaling and resource limits
- ✅ Separate billing and monitoring
- ✅ Different security policies per environment

## Security Considerations

### Service Role Key Required

The conversation history service requires a **service role key** (not anon key) because:
- Backend service needs to create/read sessions for any user
- Service role bypasses RLS policies (see the policies in `supabase/migrations/`)
- Enables proper multi-user session management

### Environment-Specific Configuration

**Development:**
```bash
CORE_AUTOMATION_SUPABASE_URL=https://dev-conversations.supabase.co
CORE_AUTOMATION_SUPABASE_API_KEY=dev_service_role_key
```

**Production:**
```bash
CORE_AUTOMATION_SUPABASE_URL=https://prod-conversations.supabase.co
CORE_AUTOMATION_SUPABASE_API_KEY=prod_service_role_key
```

## Validation

The application validates the conversation-history key on first use, not at import:

```python
# From adk_server.py — get_session_service() / get_memory_service()
if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
    raise ValueError(
        "CORE_AUTOMATION_SUPABASE_API_KEY is required but not set in environment variables"
    )
```

If the conversation history API key is not set, the first session or memory call fails with that error.

## Database Schema

Conversation history uses the Google ADK storage tables created in
`supabase/migrations/`:

```
storage_sessions (app_name, user_email, id, name, state, create_time, update_time)
    └── storage_messages (session-scoped turns)
storage_app_states, storage_user_states
storage_memories (+ embeddings) when ADK memory is enabled
```

See `supabase/migrations/20260506092515_remote_schema.sql` and later migrations for the full schema.

## Troubleshooting

### Error: "CORE_AUTOMATION_SUPABASE_API_KEY is required"

**Solution:** Set the conversation history API key:
```bash
export CORE_AUTOMATION_SUPABASE_API_KEY=your-service-role-key
export CORE_AUTOMATION_SUPABASE_URL=https://your-project.supabase.co
```

### Error: "Failed to create Supabase client"

**Solution:** Verify your URL and API key are correct:
1. Check the URL format: `https://[project-ref].supabase.co`
2. Ensure you're using the **service role key**, not the anon key
3. Find keys in Supabase Dashboard → Settings → API

### RLS Policy Errors

If you see permission errors when creating sessions:

**Solution:** Ensure all migrations (including RLS policies) are applied with `supabase db push`.

## Example .env File

```bash
# Main Supabase configuration
SUPABASE_URL=https://main-project.supabase.co
SUPABASE_API_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...

# Conversation history Supabase (required)
CORE_AUTOMATION_SUPABASE_URL=https://conversations-project.supabase.co
CORE_AUTOMATION_SUPABASE_API_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...

# Other settings...
HOST=0.0.0.0
ADK_SERVER_PORT=8000
```


## Knowledge-Base Sync Functions

The knowledge-base tables (`xano_files`, `business_rule_files`, and others)
are filled by generic, config-driven Edge Functions. See [sync-edge-functions.md](sync-edge-functions.md) for the
function catalog, the `*_SYNC_SOURCES` JSON source lists, and cron scheduling.
