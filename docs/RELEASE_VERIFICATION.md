# Release verification

Verified on 10 November 2026 with real model access and isolated local services.
Tests used disposable sessions, workspaces, and a fresh local database. No Slack
messages were sent and no business repository or production database was changed.

## Results

| Check | Result |
| --- | --- |
| Python test suite | Over 4,100 passed; 2 optional skips; native PDF and real ADK graph regression checks passed |
| Registered specialists | All 16 imported, built real tool schemas, and produced real model responses |
| Slack-facing ADK backend | Real model request, `get_current_date` execution, accurate answer, and a second turn retaining session context |
| Native ADK web | Real model request, date tool execution, and multi-turn context through its HTTP API |
| Orchestrator routing | Real transfer to the Business Rules Engineer, execution of its own date tool, tool execution on a follow-up request, and a regression check against ADK's compiled routing graph |
| Browser tool | Real Chromium open, snapshot, discovered-link navigation, JavaScript evaluation, and PNG screenshot |
| Code executor | Real authenticated command and file roundtrip; missing authentication and path traversal rejected |
| Built browser and executor images | Real browser/JavaScript/screenshot and authenticated command execution |
| PDF handling | Native PDFium tests for ordered text, raster extraction/deduplication, sparse/vector page rendering, concurrency, and invalid input |
| Fresh PostgreSQL database | All 72 migrations applied; both pgTAP test files passed all 42 assertions |
| Available service credentials | Slack bot authentication, authenticated Supabase REST access, and GitHub App authentication/installation lookup passed |
| Python dependency audit | No known vulnerabilities after updating cryptography to the patched 50.x series |
| Browser dependency audit | No known vulnerabilities in the locked production Node dependencies |
| Secret scanning | Full reachable Git history passed Gitleaks after reviewing 10 invalid/public example matches; exceptions use exact historical fingerprints |
| Static checks | Ruff lint/format, Bandit, workflow syntax, and whitespace checks passed |

The optional Python skips concern an absent Datadog widget fixture and a cron
environment manifest that is not set in the example configuration. The SSH URL
property tests run with Hypothesis installed. These skips do not represent live
integration tests.

The specialist checks validate initialization, model compatibility, schema
registration, callbacks, and responses. They do not exercise every domain
workflow. Datadog, incident.io, GoRules deployment, BuildShip changes, TestMu
cloud execution, and write operations require their own configured environments
and separately scoped integration runs. Connection checks to an existing
Supabase service do not replace migration tests; migrations were tested against
the disposable local database.

## Reproducing checks

The [README verification commands](../README.md#verification) cover the test
suite, real service processes, browser execution, and live models. To test the
database using Supabase CLI 3.0 or later:

```bash
supabase db start
supabase test db
supabase stop --no-backup
```

Use a disposable local project for database tests; `--no-backup` discards its
local test database. CI uses a fresh runner. A Podman installation may require
`DOCKER_HOST` pointing to its Docker-compatible socket.

The API, Slack, and executor images use portable OpenSSL ARM code paths to avoid
illegal instructions on virtualized ARM CPUs while retaining current security
patches. Do not downgrade cryptography to work around this issue.

The repository remains private until its owner chooses to publish it. GitHub
private vulnerability reporting can be enabled when public; `SECURITY.md`
provides the organization's published security email as a working fallback.
