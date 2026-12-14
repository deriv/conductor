# Slack App Setup

Slack is one of Conductor's two interfaces. Mentions of `@Conductor` go to the engineer manager, which routes to the same specialists you can also open in [ADK web](../../README.md#5-set-up-adk-web). This checklist is the Slack app. Starting the bot is [step 9](#9-start-the-bot).

## 1. Create Or Update The Slack App

1. Open [https://api.slack.com/apps](https://api.slack.com/apps).
2. Create a new app or select the existing Conductor app.
3. Prefer the manifest path when possible:
   - Open **App Manifest**.
   - Paste or sync [`slack_app/CONDUCTOR_APP_MANIFEST.json`](../../slack_app/CONDUCTOR_APP_MANIFEST.json).
   - Click **Save Changes**.

The manifest includes the bot user, App Home, Assistant surface, event subscriptions, Socket Mode, interactivity, OAuth scopes, and `/conductor-help` slash command.

## 2. Configure OAuth Scopes

Open **OAuth & Permissions** and make sure these Bot Token Scopes are present:

| Scope | Why it is needed |
|-------|------------------|
| `app_mentions:read` | Receive `@conductor` mentions in channels. |
| `assistant:write` | Stream and manage AI Assistant thread responses. |
| `channels:history` | Read public channel message history and thread context. |
| `channels:join` | Auto-join newly created `bughunt_*` channels (see `channel_created` listener below). |
| `channels:manage` | Create dedicated `bughunt_*` channels; `slack_create_channel` agent tool. |
| `channels:read` | Read public channel metadata. |
| `chat:write` | Send, update, and delete Slack messages. |
| `commands` | Receive the `/conductor-help` slash command. |
| `files:read` | Read metadata for user-uploaded files and images. |
| `files:write` | Upload files, images, charts, and reports back to Slack. |
| `im:history` | Process direct message events. |
| `im:read` | Read direct message metadata. |
| `im:write` | Send direct messages. |
| `reactions:write` | Add acknowledgement reactions to mentions; `slack_add_reaction` agent tool. |
| `users:read` | Read Slack user profiles for authorization; `slack_search_users` / `slack_read_user_profile` agent tools. |
| `users:read.email` | Resolve Slack user email addresses for Okta group lookup and user search. |
| `usergroups:read` | `slack_invite_usergroup_members` agent tool — look up a user group's members. |

### Extended Scopes (Phase 2 Agent Tools)

These extended scopes enable the Phase 2 agent tools. Each scope maps to a
concrete tool — no speculative scopes:

| Scope | Agent tool(s) it enables |
|-------|--------------------------|
| `reactions:read` | `slack_get_reactions` — read the reactions on a message. |
| `canvases:read` | `slack_read_canvas` — read canvas content. |
| `canvases:write` | `slack_create_canvas` / `slack_update_canvas`. |
| `emoji:read` | `slack_search_emojis` — find custom workspace emojis. |
| `groups:history` | Private-channel support for `slack_read_channel`. |
| `groups:read` | Private-channel support for `slack_list_channel_members` / `slack_search_channels`. |

**Never add `chat:write.public`.** The `slack_send_message` agent tool relies on
Slack rejecting posts to channels the bot is not a member of; `chat:write.public`
would let the bot post to any public channel and void that boundary. A unit test
guards the manifest against it.

After adding or changing scopes, reinstall the app to the workspace, then verify
the grants with `auth.test` plus a probe call (e.g. `reactions.get`). The bot
token normally stays the same after reinstall (`token_rotation_enabled` is
false); only update `SLACK_BOT_TOKEN` if Slack actually issued a new token.
Finally, set `SLACK_EXTENDED_SCOPES_ENABLED=true` so the Phase 2 agent tools
are registered.

## 3. Enable Socket Mode

1. Open **Settings -> Socket Mode**.
2. Toggle Socket Mode on.
3. Create an app-level token with the `connections:write` scope.
4. Save the token as `SLACK_APP_TOKEN`.

Socket Mode lets the bot receive events, interactivity payloads, and slash commands without exposing a public HTTP Request URL.

## 4. Enable Interactivity

1. Open **Features -> Interactivity & Shortcuts**.
2. Toggle interactivity on.

This is required for buttons such as *Stop Agent*, cron controls, and feedback actions.

## 5. Subscribe To Events

Open **Features -> Event Subscriptions** and subscribe the bot to:

- `app_home_opened`
- `app_mention`
- `channel_created`
- `message.channels`
- `message.im`

`channel_created` powers the bughunt auto-join feature: when a public channel
whose name starts with `SLACK_AUTOJOIN_CHANNEL_PREFIX` (default `bughunt_`) is
created, the bot joins it automatically via
[`slack_app/listeners/events/channel_created.py`](../../slack_app/listeners/events/channel_created.py).
Requires the `channels:join` scope above. Disable with
`SLACK_AUTOJOIN_ENABLED=false` if needed.

Inviting a team into a bughunt channel is a separate, explicit step, not part
of this auto-join listener: an agent skill (for example, a daily QA skill in
your org-skills repo) can call the `slack_invite_usergroup_members` agent tool
right after it creates a channel with `slack_create_channel`. The
`slack_invite_usergroup_members` tool itself is generic and reads no settings —
the skill sources the group ID
from `BUGHUNT_SLACK_USERGROUP_ID` (encoded Slack user group ID, e.g.
`S00000058`) via the `{BUGHUNT_SLACK_USERGROUP_ID}` skill placeholder (see
`_skill_placeholder_values` in `src/tools/bundles.py`) and passes it
explicitly; leave it empty to make the tool a no-op. Requires the
`usergroups:read` and `channels:manage` scopes above.

## 6. Enable The Help Slash Command

Open **Features -> Slash Commands** and create this command if you are not using the manifest:

| Field | Value |
|-------|-------|
| Command | `/conductor-help` |
| Short Description | `Show Conductor usage help.` |
| Usage Hint | Leave empty |
| Escape channels, users, and links sent to your app | Off |

No public Request URL is needed for the Socket Mode deployment.

## 7. Enable App Home

1. Open **Features -> App Home**.
2. Toggle **Home Tab** on.
3. Leave **Messages Tab** on so direct message threads keep working.

## 8. Install Or Reinstall

1. Open **OAuth & Permissions**.
2. Click **Install to Workspace** or **Reinstall to Workspace**.
3. Copy the Bot User OAuth Token into `SLACK_BOT_TOKEN`.

Reinstall whenever you add scopes, change slash commands, or update the manifest.

## 9. Start The Bot

`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `OPENAI_BASE_URL`, and `OPENAI_API_KEY` belong in `slack_app/.env.slackapp`. `ADK_INTERNAL_SERVICE_TOKEN` must match the value in the repo-root `.env`.

`uv run python -m slack_app.app` reads `.env` first, then fills any still-empty keys from `slack_app/.env.slackapp`. A value already set in the environment or in `.env` is kept. Compose injects `slack_app/.env.slackapp` into the `slack-bot` service on its own.

The example file sets `ADK_BASE_URL=http://127.0.0.1:8000` for a bot you start yourself. Compose replaces that with `http://adk-server:8000`.

```bash
# Docker Compose
docker compose up --build adk-server slack-bot code-executor openclaw-browser

# Podman. Deletes existing compose volumes first.
make slack-bot

# Two local processes
uv run python adk_server.py        # terminal 1
uv run python -m slack_app.app     # terminal 2
```

To run ADK web at the same time, start it on port 8080. `adk_server.py` keeps port 8000. See [Run both interfaces](../../README.md#run-both-interfaces).

## 10. Verify In Slack

1. Invite the app to a channel.
2. Run `/conductor-help` from the message composer, not inside a message thread.
3. Confirm Slack shows an ephemeral `Conductor help` response.
4. DM the app or mention `@conductor` in a channel where the app has been added.
