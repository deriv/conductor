# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed
- Admin dashboard (`dashboard/`)
- GitHub issue/PR templates (`.github/`)
- Agent eval datasets (`evals/`) and the write-agent-evals skill
- Unused k6 load-test action on `performance_tool`
- Slack `/affiliate-token-check` command and its BigQuery lookup endpoint
- AWS DevOps analyst, its ACP client, and the `DEVOPS_AGENT_*` settings
- Legacy `ICORE_APP_ID` / `ICORE_APP_PRIVATE_KEY` GitHub App env aliases
- `database_schema_files` knowledge-base table, including the migration that created it. A later migration drops the table if it already exists. GoRules queries read the rules you sync
- `MOBILE_TOOL_SECONDARY_POT_*` upload-fixture settings. Use `MOBILE_TOOL_SECONDARY_UPLOAD_VALID` and `MOBILE_TOOL_SECONDARY_UPLOAD_INVALID`
- Product-specific login field priming (`#login-identifier` and the matching test ids)
- The `trade-safety` quality-check name. Supply your own check files in the quality-automation pack

### Fixed
- ADK web `patched-sqlite://` sessions now create `.adk/` before opening the database
- `python -m slack_app.app` loads `slack_app/.env.slackapp`, the file the Slack setup docs tell you to fill in

### Changed
- Sample people, forms, and charts use a display name, a region, and an order count. They no longer use a personal name, a street address, a country, a price, or revenue
- Sample links say Orders. They no longer say Cart, and a live count replaces a stock price
- Catalog examples use an item quantity. They no longer use a price, a cart, or a purchase
- Rule and checkout examples use a quantity limit and a region. They no longer use a discount, a promo code, or a free-shipping rule
- Service examples use plans and a catalog. They no longer use a billing service, a payments service, or a tax rate
- Sample services and button labels use orders and item counts. They no longer use an exchange rate, a paywall, or a Trade button
- Bug-hunt and journey wording uses orders and plans. It no longer says money, billing, or a phone number
- Routing and incident examples use orders, inventory, and regions. They no longer use a payment service, a fraud check, or Stripe
- Checkout examples use an item code, a quantity, and a region. They no longer use a card number, a tax id, an age check, or a personal name
- Profile examples use a display name and a region code. They no longer use a date-of-birth type, a country code, or a personal name
- Signup examples check a display name and a region. They no longer check an age or a country restriction
- GoRules and onboarding examples use regions, plans, and quantities. They no longer use a currency code or a date of birth
- Order examples use a quantity and an item code. They no longer use a currency, a credit limit, or a purchase and refund pair
- Error and workflow examples use stock and orders. They no longer say insufficient funds or a balance check
- Playwright and BuildShip examples use orders, plans, and sample files. They no longer use a BTC rate, a verification tier, or identity documents
- BuildShip examples use regions and a date format. Discovery stops before a live purchase
- GoRules and Datadog examples use plans, add-ons, and service tags. Slack help asks about signups and checkout
- Cron examples and bug samples use signup, onboarding, and checkout. They no longer name deposit, withdraw, or trading
- Sample services, Slack help, and bug-priority wording use orders and signup. They no longer name a wallet, a bonus, or a money transfer
- Skill and OpenAPI examples describe a signed-in app and account transfers. They no longer name trading, KYC, or a Core catalog
- Discovery bug priorities describe a blocked task and a visual mismatch. They no longer mention funds or a squad
- BuildShip branch examples use `your-service-staging`
- Setup docs cover both interfaces: ADK web and Slack. Both talk to the same specialists
- Test-account credential keys use generic role names (`partner_*`, `test_client_*`)
- BigQuery and Compose comments no longer name a production cluster or service account
- The read-only business-rules path is one GoRules analyst pointed at `BUSINESS_RULES_GITHUB_REPOSITORY`
- Run the stack with Docker Compose or the local `uv` commands. This distribution does not include deployment manifests
- Okta group defaults are `conductor read` and `conductor write`

### Added
- Initial open-source release of Conductor
- [Developer guide](docs/DEVELOPER_GUIDE.md) for people changing the code
- Multi-agent orchestration via Google ADK
- Slack Bolt + Socket Mode interface
- Specialist agents for code review, security review, system and incident analysis, release automation, business rules, BuildShip APIs, web quality (Playwright, Lighthouse), issue-to-PR, spec-to-PR, GitHub project boards, and bug hunts
- GoRules integration for business rules management
- BuildShip workflow triggering and status tracking
- Datadog + incident.io investigation
- GitHub App token-based authentication (short-lived, per-org installation tokens)
- Supabase-backed conversation history, knowledge bases, and config-driven source sync Edge Functions
- Cloudflare Access JWT authentication on ADK server endpoints, internal service token for Slack bot → ADK server calls, and optional Okta group-based authorization for Slack users
- Documented `.env.example` files for the server, code executor, and Slack bot
- Docker Compose stack (adk-server, slack-bot, code-executor, openclaw-browser, dev ADK web UI) with no build-time SSH keys
- Org-skills sync (disabled by default; configure via `skills-lock.json`)
- MIT License

[Unreleased]: https://github.com/deriv-com/conductor/commits/master
