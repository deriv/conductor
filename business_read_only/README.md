# Business Rules Read-Only Agent

A read-only QA agent for querying and analyzing GoRules business rules engine decision tables using full-text search.

## Overview

This agent provides comprehensive querying capabilities for GoRules decision tables stored in a SQLite database with FTS5 (Full-Text Search) support. It uses class-based tools following the ADK BaseToolset pattern for efficient and intelligent rule searching.

## Features

- 🔍 **Full-Text Search**: Fuzzy matching with FTS5 for finding rules across all tables
- 📊 **Statistics**: Get insights into total rules, files, and nodes in the database
- 📁 **File/Node Browsing**: List and filter rules by file or decision table node
- 🎯 **Comprehensive Search Strategy**: Multi-keyword search approach for complete coverage
- 🧠 **Deep Analysis**: Parses raw JSON to extract business logic and relationships

## Setup

### Prerequisites

- Python 3.13+
- `uv` package manager
- Access to the business-rules repository

### 1. Clone the Business Rules Repository

First, clone the business-rules repository into the `rules` folder:

```bash
cd /path/to/conductor
mkdir -p rules
cd rules
git clone https://github.com/your-org/business-rules.git
```

Your directory structure should look like:
```
conductor/
├── business_read_only/
├── rules/
│   └── business-rules/
│       └── rules/
│           ├── config/
│           ├── decisions/
│           └── ...
└── go_rules.db (will be created)
```

### 2. Ingest Rules into Database

#### Option A: Supabase-backed index (recommended for shared/dev environments)

Apply the Supabase migration that creates the central read-only index:

```bash
supabase db push
```

Then ingest the GoRules repository into Supabase (dedicated ingestion
scripts are not bundled; this uses the same storage API the agent reads from,
with `CORE_AUTOMATION_SUPABASE_URL` / `CORE_AUTOMATION_SUPABASE_API_KEY` set to a
service-role key):

```bash
uv run python - <<'PY'
import json
from pathlib import Path

from business_read_only.storage import build_storage, iter_json_like_files

rules_dir = Path("rules/business-rules/rules")
storage = build_storage(db_backend="supabase")
for path in iter_json_like_files(rules_dir):
    storage.process_file(str(path.relative_to(rules_dir)), json.loads(path.read_text()))
PY
```

Configure the agent to read from Supabase instead of building local SQLite:

```bash
export BUSINESS_RULES_DB_BACKEND="supabase"
export CORE_AUTOMATION_SUPABASE_URL="https://your-project.supabase.co"
export CORE_AUTOMATION_SUPABASE_API_KEY="your-read-key-or-service-role-key"
```

The read-only agent will now check the Supabase table on startup and skip local DB rebuilds. If the table is empty, startup fails with instructions to run the ingestion step above.

#### Option B: Local SQLite index

Process all GoRules JSON files into a local SQLite database:

```bash
uv run python - <<'PY'
import json
from pathlib import Path

from business_read_only.storage import build_storage, iter_json_like_files

rules_dir = Path("rules/business-rules/rules")
storage = build_storage(db_backend="sqlite", db_path="go_rules.db")
for path in iter_json_like_files(rules_dir):
    storage.process_file(str(path.relative_to(rules_dir)), json.loads(path.read_text()))
PY
```

This will:
- Find all JSON files in `rules/business-rules/rules/`
- Optimize each file's decision tables and store them per file
- Create a SQLite database with FTS5 search at `go_rules.db`

### 3. Configure Database Path (Optional)

For the local SQLite option, the path is the `db_path` argument passed to
`build_storage(db_backend="sqlite", db_path=...)` (default example: `go_rules.db`
in the project root). There is no environment variable for it.

### 4. Run the Agent

Start the agent using the ADK CLI:

```bash
uv run adk dev business-read-only
```

This will:
- Initialize the Read-Only Business Rules QA Agent
- Load GoRules documentation
- Set up function-based tools for querying the database
- Start the web server (default: http://localhost:8080)

## Available Tools

The agent provides **8 optimized function-based tools** for querying the database:

### Core Query Tools

| Tool | Description | Use Case |
|------|-------------|----------|
| `gorules_search_rules` | Full-text search with optional metadata-only mode | Discovery phase - find relevant files |
| `gorules_list_files` | List all files in the database | Browse available rules files |
| `gorules_list_nodes` | List all decision table node names | Discover available node types |

### Optimized Extraction Tools (NEW ⭐)

| Tool | Description | Use Case |
|------|-------------|----------|
| `gorules_list_nodes_in_file` | List nodes in a specific file | Understand file structure |
| `gorules_get_node_from_file` | Extract single node from file | Get specific decision table |
| `gorules_query_decision_table` | Query with filters and column selection | **Most efficient** - query large tables with filters |
| `gorules_get_rules_by_file` | Get all rules from a file (legacy) | Small files only |
| `count_items_in_list` | Count items in JSON arrays | Verify counts accurately |

### Performance Benefits

The new optimized tools achieve **~99% token reduction** for targeted queries. For example:

- **Old approach**: Search for "plus" returns ~50,000 tokens (entire plan-limit table)
- **New approach**: Filtered query returns ~200 tokens (just the `plus` row with selected columns)

## Usage Examples

### Optimized Query Workflow (Recommended)

The new optimized tools enable efficient querying of large decision tables:

```
User: "What are the quantity limits for the plus plan?"

Agent workflow:
1. Search for relevant files (metadata only):
   gorules_search_rules("plus plan quantity limit", include_content=False)

2. Query specific data with filters:
   gorules_query_decision_table(
       file_name="rules/config/plan-limits",
       node_name="plans",
       filter_column="Plan",
       filter_value="plus",
       columns=["Plan", "Quantity limit", "Region", "Notes"]
   )

Result: Returns only the plus row with selected columns (~200 tokens vs ~50,000)
```

### Search for Rules

Ask the agent to search for specific business rules:

```
User: "Tell me about the plan eligibility rules"
```

The agent will:
1. Search with metadata-only mode to discover files
2. Use targeted extraction for specific data
3. Parse results to extract complete business logic
4. Present organized, comprehensive findings

### Get Statistics

```
User: "How many rules are in the database?"
```

### List Available Data

```
User: "What files are available?"
User: "What decision tables do we have?"
```

### Get Rules from Specific File

```
User: "Show me all rules from product-catalog.json"
```

## Search Strategy

The agent follows a comprehensive search strategy:

1. **Initial Broad Search**: Main keyword from user's query
2. **Related Keyword Searches**: Abbreviations, codes, variations
3. **Context Expansion**: Related entities, relationships, dependencies
4. **Verification Search**: Fill gaps and confirm completeness

This ensures thorough coverage and complete answers.

## Re-ingest Rules

To update the database after changes to the rules, re-run the ingestion snippet
from [Ingest Rules into Database](#2-ingest-rules-into-database). It processes
all files again and updates the stored content.

## Architecture

### Components

- **GoRulesIngestor** (`business_read_only/data_ingestor.py`): Handles SQLite database with FTS5 for full-text search
- **Database Query Functions** (`business_read_only/tools/db_queries.py`): Function-based tools for querying the database
- **Tool Manager** (`business_read_only/tools/tool_manager.py`): Configures and provides all agent tools
- **Agent** (`business_read_only/agent.py`): Main agent configuration with LiteLLM model
- **Prompt** (`business_read_only/prompts/agent_prompt.yaml`): Detailed instructions for comprehensive searching

### Database Schema

**Main Table: `rules`**
- `id`: Rule ID (primary key)
- `file_name`: Source file name
- `node_name`: Decision table node name
- `category`: Rule category
- `natural_language_desc`: Human-readable rule description (WHEN-THEN format)
- `raw_json`: Complete rule JSON
- `ingested_at`: Timestamp

**FTS5 Virtual Table: `rules_fts`**
- `id`: Rule ID (unindexed)
- `search_blob`: Searchable text combining node name and description
- Uses trigram tokenizer for fuzzy matching (fallback to porter stemmer)

## Configuration

### Environment Variables

The module supports configuration through environment variables. See [`config/settings.py`](config/settings.py) for the complete list of available settings.

Key configurable settings include:
- **Storage**: `BUSINESS_RULES_DB_BACKEND` (default `supabase`), `BUSINESS_RULES_SUPABASE_TABLE`, plus `CORE_AUTOMATION_SUPABASE_URL` / `CORE_AUTOMATION_SUPABASE_API_KEY`
- **Rule domain:** `GORULES_*` — `*_STORAGE_SCOPE`, `*_ALLOWED_FILE_PREFIX`, `*_PROJECT_ID`. Point the analyst at `BUSINESS_RULES_GITHUB_REPOSITORY`.
- **Agent configuration**: `BUSINESS_READ_ONLY_ORCHESTRATOR_MODEL`, `BUSINESS_READ_ONLY_LEAF_AGENT_MODEL`, `BUSINESS_RULES_AGENT_TEMPERATURE`

Create a `.env` file in the project root to override default settings:

```bash
# Example .env
GORULES_PROJECT_ID="your-gorules-project-id"
LOG_LEVEL="DEBUG"
```

### Settings File

`business_read_only/config/settings.py` re-exports the central settings, so
defaults live in `src/config/settings.py` (every field can be overridden by an
environment variable of the same name):

```python
# Agent settings (model names are LiteLLM proxy aliases)
BUSINESS_READ_ONLY_ORCHESTRATOR_MODEL: str = "code-junkie"
BUSINESS_READ_ONLY_LEAF_AGENT_MODEL: str = "code-junkie"

# Documentation paths (optional; GoRules vendor docs are not bundled — see below)
GORULES_DOCS_FOLDER: str = "docs/gorules/documentations"
```

GoRules product documentation is not shipped with this repository. Agents fall
back to pointing at the official docs (https://gorules.io/docs). To give the
agents local copies, populate `GORULES_DOCS_FOLDER` yourself (for example with
[`scripts/gorules/crawl_gorules_documentation.py`](../scripts/gorules/crawl_gorules_documentation.py)), subject to the vendor's
terms of use.

## Troubleshooting

### Database not found

```
Error: Database file not found: go_rules.db
```

**Solution**: Run the ingestion snippet from
[Ingest Rules into Database](#2-ingest-rules-into-database) first.

### Import errors

```
ModuleNotFoundError: No module named 'business_read_only'
```

**Solution**: Run commands from the project root with `uv run` so the repository packages are importable.

### Empty search results

**Solution**: 
1. Check that the database was properly created
2. Verify rules were ingested (re-run the ingestion snippet and check for errors)
3. Try different search terms or variations

## Development

### Adding New Tools

To add a new tool:

1. Add the function to `business_read_only/tools/db_queries.py`
2. Import and add it to the tools list in `business_read_only/tools/tool_manager.py`
3. Export it from `business_read_only/tools/__init__.py`
4. Update the prompt in `business_read_only/prompts/agent_prompt.yaml`

Example:
```python
def gorules_my_new_tool(param: str) -> dict[str, Any]:
    """Description of what the tool does.
    
    Args:
        param: Description of parameter
        
    Returns:
        Dictionary with status and results
    """
    try:
        # Implementation
        return {"status": "success", "result": "..."}
    except Exception as e:
        logger.error(f"Error in my_new_tool: {e}", exc_info=True)
        return {"status": "error", "error": str(e)}
```

### Running Tests

```bash
uv run pytest tests/business_read_only/
```

## License

[Your License Here]

## Support

For issues or questions:
- Create an issue in the repository
- Contact the team at [your-contact]

