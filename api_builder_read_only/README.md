# API Builder Read-Only Agent

A read-only QA agent for querying and analyzing BuildShip API workflows using full-text search.

## Overview

This agent provides comprehensive querying capabilities for BuildShip workflow definitions stored in a Supabase-backed shared index or a local SQLite database with FTS5 (Full-Text Search) support. It follows the same storage-backend architecture as the business_read_only agent but is specifically designed for BuildShip workflows.

## Features

- 🔍 **Full-Text Search**: Fuzzy matching with FTS5 for finding workflows across all files
- 📊 **Statistics**: Get insights into total workflows and nodes in the database
- 📁 **Workflow Browsing**: List and explore BuildShip workflows
- 🎯 **Comprehensive Search Strategy**: Multi-keyword search for complete coverage
- 🧠 **Deep Analysis**: Parses workflow JSON to extract nodes, integrations, and data flows
- ⚡ **Token Optimization**: Uses JSON minification to reduce context length

## Architecture

### Components

- **BuildShipIngestor** (`data_ingestor.py`): Handles local SQLite database with FTS5 for full-text search
- **Workflow Storage** (`storage.py`): Selects Supabase or SQLite backends behind one query interface
- **Database Query Functions** (`tools/db_queries.py`): Function-based tools for querying workflows
- **Tool Manager** (`tools/tool_manager.py`): Configures and provides all agent tools
- **JSON Optimizer** (`json_optimiser.py`): Minifies BuildShip workflow JSON for efficiency
- **Agent Factory** (`agents/agent_factory.py`): Creates configured agent instances
- **Agent** (`agent.py`): Main agent configuration with LiteLLM model
- **Prompt** (`prompts/agent_prompt.yaml`): Detailed instructions for workflow analysis

### Database Schema

**Supabase Table: `buildship_workflow_files`**
- `branch`: BuildShip branch/environment
- `file_name`: Source file name/path
- `workflow_name`: Human-readable workflow name
- `workflow_id`: BuildShip workflow ID
- `source_repo`, `source_branch`, `source_sha`: Source metadata
- `optimized_content`: Token-efficient workflow representation
- `nodes`: JSONB summary of workflow nodes
- `ingested_at`: Timestamp

**SQLite Table: `workflows`**
- `file_name`: Source file name/path (primary key)
- `workflow_name`: Human-readable workflow name
- `workflow_id`: BuildShip workflow ID
- `optimized_content`: Token-efficient workflow representation
- `ingested_at`: Timestamp

**FTS5 Virtual Table: `workflows_fts`**
- `file_name`: File name (unindexed)
- `workflow_name`: Workflow name (indexed)
- `optimized_content`: Searchable optimized content
- Uses trigram tokenizer for fuzzy matching (fallback to porter stemmer)

## Setup

### Prerequisites

- Python 3.13+
- `uv` package manager
- Access to your API repository

### 1. Configuration

Add the following settings to your `.env` file or `src/config/settings.py`:

```bash
# BuildShip Workflow Storage Settings
BUILDSHIP_DB_BACKEND=supabase
BUILDSHIP_SUPABASE_TABLE=buildship_workflow_files
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_API_KEY=your-read-key-or-service-role-key

# Local SQLite fallback settings
BUILDSHIP_DB_BASE_PATH=/tmp/buildship_workflows

# BuildShip GitHub Listener Settings
BUILDSHIP_GITHUB_OWNER=your-org
BUILDSHIP_GITHUB_REPO=your-api-repo
BUILDSHIP_WORKFLOWS_DIR_PATH=

# BuildShip Documentation Path (optional; vendor docs are not bundled)
BUILDSHIP_DOCS_FOLDER=docs/buildship/documentations
```

BuildShip product documentation is not shipped with this repository; see the official docs at https://docs.buildship.com. The `search_buildship_documentation` tool indexes the bundled generic guides in `BUILDSHIP_BEST_PRACTICES_FOLDER` plus anything you place in `BUILDSHIP_DOCS_FOLDER` (for example via `scripts/buildship/crawl_buildship_documentation.py`, subject to the vendor's terms of use).

### 2. Initial Database Sync

With `BUILDSHIP_DB_BACKEND=supabase`, the agent reads from the central Supabase index and skips local repository cloning/rebuilds. Populate the `buildship_workflow_files` table through the matching Supabase sync job or ingestion process.

See `docs/supabase/buildship-workflows-edge-function.md` for the Supabase Edge Function deployment, local testing, and curl ingestion trigger flow.

With `BUILDSHIP_DB_BACKEND=sqlite`, the agent will automatically sync the repository and build local branch databases on first run when GitHub App credentials are configured:

```bash
export CONDUCTOR_GITHUB_APP_ID=your_github_app_id
export CONDUCTOR_GITHUB_APP_PRIVATE_KEY="$(cat app-private-key.pem)"
```

### 3. Run the Agent

Start the agent using the ADK CLI:

```bash
uv run adk dev api-builder-read-only
```

This will:
- Initialize the Read-Only API Builder Agent
- Load BuildShip documentation (if available)
- Set up function-based tools for querying workflows
- Start the web server (default: http://localhost:8080)

## Available Tools

The agent provides **5 optimized function-based tools** for querying workflows:

### Core Query Tools

| Tool | Description | Use Case |
|------|-------------|----------|
| `buildship_search_workflows` | Full-text search with optional content inclusion | Discovery phase - find relevant workflows |
| `buildship_list_workflows` | List all workflows in the database | Browse available workflows |
| `buildship_get_workflow` | Get detailed workflow content | Deep dive into specific workflow |
| `get_statistics` | Get database statistics | Overview of workflows and nodes |
| `count_items_in_list` | Count items in JSON arrays | Accurate counting |

## Usage Examples

### Search for Workflows

Ask the agent to search for specific workflows:

```
User: "Show me workflows that use Supabase"
```

The agent will:
1. Search with the keyword "supabase"
2. Extract workflow metadata and node information
3. Present organized findings with workflow details

### Get Workflow Details

```
User: "Show me the details of the authentication workflow"
```

### List All Workflows

```
User: "What workflows are available?"
```

### Get Statistics

```
User: "How many workflows are in the database?"
```

## Search Strategy

The agent follows a comprehensive search strategy:

1. **Initial Broad Search**: Main keyword from user's query
2. **Related Keyword Searches**: Integration names, node types, variations
3. **Context Expansion**: Related workflows, patterns, dependencies
4. **Verification Search**: Fill gaps and confirm completeness

## Workflow Structure

BuildShip workflows typically contain:

- **Metadata**: Name, ID, version
- **Trigger**: Type (HTTPS, schedule, etc.), path, method
- **Nodes**: Processing steps with:
  - Node ID and type
  - Integrations (Supabase, OpenAI, etc.)
  - Script/code content
  - Input/output configurations
- **Edges**: Connections between nodes showing data flow

## Development

### JSON Optimization

The `json_optimiser.py` module reduces token usage by:
- Extracting key metadata
- Summarizing node information
- Minifying code content
- Limiting output length

Example optimization results:
- Raw JSON: ~10,000 tokens
- Optimized: ~1,500 tokens
- **85% reduction** in token usage

### Adding New Tools

To add a new tool:

1. Add the function to `tools/db_queries.py`
2. Import and add it to `tools/tool_manager.py`
3. Update the prompt in `prompts/agent_prompt.yaml`

### Database Updates

The agent automatically checks for updates before each LLM request through the `update_db_callback`. You can also manually trigger updates:

```python
from api_builder_read_only.listener import RepoListener

listener = RepoListener()
listener.update_database()
```

## Configuration Options

All settings can be configured via environment variables or `src/config/settings.py`:

- **Database Path**: Location of SQLite database
- **GitHub Settings**: Repository owner, name, branch
- **Local Paths**: Where to clone repository, workflows directory
- **Poll Interval**: How often to check for updates (seconds)
- **Documentation**: Path to BuildShip documentation files

## Troubleshooting

### Database not found

The agent will automatically create and populate the database on first run if you have:
- Valid GitHub token configured
- Access to the repository
- Internet connectivity

### Import errors

The agent uses relative imports and should be run from the project root using the ADK CLI.

### Empty search results

- Check that workflows directory exists and contains JSON files
- Verify database was properly populated
- Try different search terms

## Security

This is a **read-only** agent:
- Cannot modify workflows
- Cannot create PRs
- Cannot access write operations
- Environment details are protected

## License

[Your License Here]

## Support

For issues or questions:
- Create an issue in the repository
- Contact the team
