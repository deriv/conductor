# Slack Bot Authorization Setup

This document explains how to control who can use the Slack bot.

## Overview

Every Slack user gets one of three access levels:

1. **Write**: full access to all agents
2. **Read**: only the agents listed in `CONDUCTOR_READ_ONLY_AGENTS` (alias `OKTA_READ_ONLY_AGENTS`)
3. **Access request**: anyone else may only ask for access (the orchestrator files a Conductor access request for an approver)

Where the access level comes from, in order:

| Source | When it is used | Good for |
|--------|-----------------|----------|
| **Okta groups** | `OKTA_DOMAIN`, `OKTA_API_TOKEN`, `OKTA_READ_GROUP`, `OKTA_WRITE_GROUP` are all set | Organisations that already manage access in Okta |
| **Built-in user lists** | `CONDUCTOR_WRITE_USERS` / `CONDUCTOR_READ_USERS` name at least one email | Local use, small teams, any deployment without an identity provider |
| **Nothing configured** | neither of the above | The bot fails closed: it replies that authorization is not configured and runs nothing (only bots in `SLACK_BOTS_USER_ID` are served) |

There is deliberately no "allow everyone" switch.

**Important**: Authorization is enforced at the orchestrator level when transferring to specific agents. The bot will check permissions before allowing access to business_rules, security_reviewer, code_reviewer, and other agents.

## Quick start: built-in user lists

Add to `slack_app/.env.slackapp`:

```bash
# Comma-separated emails, matched case-insensitively against each user's Slack profile email
CONDUCTOR_WRITE_USERS=you@example.com,teammate@example.com
CONDUCTOR_READ_USERS=viewer@example.com
SLACK_AUTH_SECRET_KEY=   # openssl rand -hex 32
```

Restart the bot. Changing the lists also needs a restart. The bot needs the `users:read.email` Slack scope (already in the app manifest), and each user needs an email on their Slack profile.

Okta, when configured, takes precedence and the lists are ignored (a warning is logged).

## How It Works

When a user mentions the bot:

1. The bot retrieves the user's email from Slack
2. The bot looks up the user's groups: from the built-in lists, or from Okta when configured
3. Based on group membership, the bot determines access level:
   - **Write**: Full access to all agents
   - **Read**: Limited access to agents specified in `CONDUCTOR_READ_ONLY_AGENTS`
   - **Neither**: Access-request only
4. When the orchestrator attempts to transfer to a specific agent, authorization is validated
5. If the user doesn't have permission for that agent, an authorization error is returned

## Optional: Okta

The rest of this document covers Okta.

## Environment Variables

Add these environment variables to your `.env` file:

```bash
# Okta Configuration
OKTA_DOMAIN=https://your-domain.okta.com
OKTA_API_TOKEN=your_okta_api_token_here
OKTA_READ_GROUP=conductor read
OKTA_WRITE_GROUP=conductor write
OKTA_READ_ONLY_AGENTS=business_read_only,api_builder_readonly,api_agent,slack_orchestrator

# Okta Rate Limiting (DoS Protection)
OKTA_RATE_LIMIT_MAX_REQUESTS=20
OKTA_RATE_LIMIT_WINDOW=60

# Okta Authorization Timeout
OKTA_AUTHORIZATION_TIMEOUT=10.0

# Authorization Data Security (TOCTOU Protection)
SLACK_AUTH_SECRET_KEY=your_secret_key_here  # Generate with: openssl rand -hex 32
SLACK_AUTH_DATA_TTL=300  # Time-to-live in seconds (default: 5 minutes)
```

### Variable Descriptions

| Variable | Required | Description | Example |
|----------|----------|-------------|---------|
| `OKTA_DOMAIN` | Yes | Your Okta domain URL | `https://company.okta.com` |
| `OKTA_API_TOKEN` | Yes | Okta API token with user/group read permissions | `00abc...xyz` |
| `OKTA_READ_GROUP` | Yes | Okta group name for read-only access | `conductor read` |
| `OKTA_WRITE_GROUP` | Yes | Okta group name for full access | `conductor write` |
| `OKTA_READ_ONLY_AGENTS` | No | Comma-separated list of agents read-only users can access | `agent1,agent2,agent3` |
| `OKTA_RATE_LIMIT_MAX_REQUESTS` | No | Maximum Okta API requests per user per window (default: 10) | `20` |
| `OKTA_RATE_LIMIT_WINDOW` | No | Rate limit window in seconds (default: 60) | `60` |
| `OKTA_AUTHORIZATION_TIMEOUT` | No | Timeout for authorization checks in seconds (default: 10.0) | `10.0` |
| `SLACK_AUTH_SECRET_KEY` | Yes | Secret key for HMAC signing of authorization data (min 32 bytes) | `64-char-hex-string` |
| `SLACK_AUTH_DATA_TTL` | No | Time-to-live for auth data in seconds (default: 300) | `300` |

**Rate Limiting**: Protects against DoS attacks via spam mentions by limiting how many Okta API calls can be made per user within the time window. The default settings allow 20 requests per user per 60 seconds.

**Authorization Timeout**: Prevents the Slack bot from being blocked if Okta is slow or unresponsive. If an authorization check takes longer than the timeout (default 10 seconds), access is denied with a user-friendly error message.

**TOCTOU Protection**: The `SLACK_AUTH_SECRET_KEY` is used to cryptographically sign authorization data when it's passed between threads, preventing Time-of-Check-Time-of-Use (TOCTOU) attacks. Generate a secure key with: `openssl rand -hex 32`. The `SLACK_AUTH_DATA_TTL` defines how long authorization data remains valid (default 5 minutes).

## Setting Up Okta

### 1. Create an API Token

1. Log in to your Okta Admin Console
2. Navigate to **Security** > **API** > **Tokens**
3. Click **Create Token**
4. Name it (e.g., "Slack Bot Authorization")
5. Copy the token value (you won't see it again!)
6. Set this value as `OKTA_API_TOKEN`

### 2. Create Okta Groups

1. Navigate to **Directory** > **Groups**
2. Click **Add Group**
3. Create two groups:
   - **Name**: `conductor read` (or your preferred name)
     - **Description**: "Read-only access to specific Conductor agents"
   - **Name**: `conductor write` (or your preferred name)
     - **Description**: "Full access to all Conductor agents"

### 3. Assign Users to Groups

1. Navigate to **Directory** > **Groups**
2. Click on a group
3. Click **Assign people**
4. Search for and add users

### 4. Configure Read-Only Agents (Optional)

If you want to restrict read-only users to specific agents, set the `OKTA_READ_ONLY_AGENTS` environment variable with a comma-separated list of agent names.

Example:
```bash
OKTA_READ_ONLY_AGENTS=business_read_only,api_builder_readonly,api_agent,slack_orchestrator
```

If not set, read-only users will be denied access to all agents (effectively no access).

## Testing Authorization

### Test Read-Only Access

1. Add a user to the read-only group in Okta
2. Ensure the user's email in Okta matches their Slack email
3. Have the user mention the bot in Slack
4. They should only be able to access agents listed in `OKTA_READ_ONLY_AGENTS`

### Test Write Access

1. Add a user to the write group in Okta
2. Ensure the user's email in Okta matches their Slack email
3. Have the user mention the bot in Slack
4. They should have access to all agents

### Test Access Denial

1. Create a user in Okta without adding them to any group
2. Have them mention the bot in Slack
3. They should receive an "Access denied" message

## Authorization Flow Diagram

```
User mentions bot in Slack
         |
         v
Get user's email from Slack
         |
         v
Query Okta for user's groups
         |
         v
Is user in write group? ──Yes──> Grant full access to all agents
         |
        No
         |
         v
Is user in read group? ──Yes──> Check if requested agent is in allowed list
         |                              |
        No                              v
         |                     Allowed? ──Yes──> Grant access
         |                              |
         v                             No
   Access denied                       |
                                       v
                               Access denied
```

## Security Considerations

1. **API Token Security**: The Okta API token has read access to users and groups. Keep it secure and rotate it regularly.
2. **Email Matching**: Authorization depends on email addresses matching between Slack and Okta. Ensure consistency.
3. **Group Membership**: Changes to group membership in Okta take effect immediately (no caching in the bot).
4. **Disable Authorization**: To disable authorization (allow all users), simply don't set the Okta environment variables.

## Troubleshooting

### "Access denied" for authorized users

**Possible causes:**
- Email mismatch between Slack and Okta
- User not in the correct Okta group
- Okta API token expired or invalid

**Solutions:**
1. Check Slack bot logs for the user's email
2. Verify the email in Okta matches
3. Confirm group membership in Okta Admin Console
4. Test Okta API token with a simple API call

### "Could not retrieve email from Slack"

**Possible causes:**
- Slack bot missing `users:read` and `users:read.email` scopes
- User's email is hidden in Slack

**Solutions:**
1. Add required scopes in Slack App settings
2. Reinstall the Slack app to update permissions
3. Ensure users have email addresses in their Slack profiles

### "Authorization is not configured" reply

**Cause:** neither the built-in user lists nor Okta are configured, so the bot fails closed.

**Solutions:**
1. Set `CONDUCTOR_WRITE_USERS` (and optionally `CONDUCTOR_READ_USERS`) plus `SLACK_AUTH_SECRET_KEY`, or configure Okta
2. Check the Slack bot startup logs: `authorization_source_user_lists`, `authorization_source_okta` or `authorization_not_configured_user_requests_refused`
3. With Okta, test Okta API connectivity

## API Permissions Required

### Slack API Scopes

The bot needs these OAuth scopes:
- `app_mentions:read` - To receive mentions
- `chat:write` - To send messages
- `users:read` - To get user information
- `users:read.email` - To get user email addresses

### Okta API Permissions

The API token needs read access to:
- Users (`okta.users.read`)
- Groups (`okta.groups.read`)

## Security Features

### TOCTOU (Time-of-Check-Time-of-Use) Protection

The Slack bot implements cryptographic signing to protect authorization data from TOCTOU attacks when passing between threads:

**How it works:**
1. **Authorization Check**: When a user mentions the bot, Okta is queried to determine access level
2. **Signing**: The authorization data (access level, allowed agents, user email) is signed with HMAC-SHA256 using the `SLACK_AUTH_SECRET_KEY`
3. **Timestamping**: A timestamp and nonce are added to prevent replay attacks
4. **Thread Transfer**: The signed data is passed to the async processing thread
5. **Validation**: Before use, the signature is verified and timestamp checked against `SLACK_AUTH_DATA_TTL`
6. **Rejection**: If the signature is invalid or data has expired, the request is rejected

**Configuration:**
- `SLACK_AUTH_SECRET_KEY`: Generate a secure 256-bit key with `openssl rand -hex 32`
- `SLACK_AUTH_DATA_TTL`: Default 300 seconds (5 minutes) - should be longer than typical request processing time

**Benefits:**
- Prevents tampering with authorization data between threads
- Prevents replay attacks with timestamping and nonces
- Limits the validity window of authorization grants
- Uses constant-time comparison to prevent timing attacks

## Example `.env` File

```bash
# Slack Configuration
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_APP_TOKEN=xapp-your-app-token

# ADK Configuration
ADK_BASE_URL=http://localhost:8000
ADK_AGENT_APP_NAME=slack_orchestrator

# Okta Authorization Configuration
OKTA_DOMAIN=https://yourcompany.okta.com
OKTA_API_TOKEN=00abcdefghijklmnopqrstuvwxyz123456789
OKTA_READ_GROUP=conductor read
OKTA_WRITE_GROUP=conductor write
OKTA_READ_ONLY_AGENTS=business_read_only,api_builder_readonly,api_agent,slack_orchestrator

# Okta Rate Limiting (DoS Protection)
OKTA_RATE_LIMIT_MAX_REQUESTS=20
OKTA_RATE_LIMIT_WINDOW=60

# Okta Authorization Timeout
OKTA_AUTHORIZATION_TIMEOUT=10.0

# Authorization Data Security (TOCTOU Protection)
SLACK_AUTH_SECRET_KEY=a64characterhexstringhere  # Generate with: openssl rand -hex 32
SLACK_AUTH_DATA_TTL=300
```

## Hosting

Set the same Okta variables in the environment of the process that runs the Slack bot (`slack_app/.env.slackapp` locally, your secret manager elsewhere). Do not commit tokens.

## Monitoring and Logging

The bot logs authorization decisions at the INFO level:

- User authorization checks
- Group membership
- Access granted/denied reasons

Example log entries:
```
INFO - User user@company.com has write access (member of 'conductor write')
INFO - User user@company.com has read access (member of 'conductor read')
WARNING - User user@company.com denied access: Access denied - not a member of required groups
```

Monitor these logs to:
- Track authorization decisions
- Identify misconfigured users
- Audit access attempts

