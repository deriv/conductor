# Business Rules Agent (Write Access)

A specialized AI agent for managing GoRules decision tables with full GitHub integration, validation, and automation capabilities.

## Overview

The Business Rules Agent provides complete write access for managing GoRules business rules with:

- **GitHub Integration**: Fork, clone, branch, commit, push, and create pull requests
- **Validation**: Zen Rules Engine integration for decision table validation
- **File Operations**: Read, write, edit, and search rule files
- **Command Execution**: Controlled shell command execution
- **RAG Documentation**: Search across GoRules documentation

## Key Features

### 1. Complete GitHub Workflow

- Fork repositories from upstream
- Clone repositories using SSH
- Add and sync with upstream remotes
- Create feature branches
- Commit and push changes
- Create pull requests with descriptive information

### 2. GoRules Validation

- **Zen Rules Engine**: Validate individual rule files
- **Project Validation**: Validate entire GoRules projects
- **Real-time Feedback**: Immediate validation results
- **Error Details**: Comprehensive error messages and suggestions

### 3. File System Operations

- Read text files (with chunking support for large files)
- Write new rule files
- Edit existing files
- Search for files by pattern
- Create directories
- Move and delete files
- View directory tree structure

### 4. Command Line Tools

- Execute controlled shell commands
- Git operations
- Build and test commands
- Validation workflows

### 5. Documentation Search

- RAG-powered search across GoRules documentation
- Context-aware retrieval
- Best practices and patterns

## Workflow

### Standard Rule Modification Workflow

```
1. Fork repository (fork_repository)
2. Clone fork (clone_repository)
3. Add upstream remote (add_upstream_remote_and_pull)
4. Explore structure (directory_tree, read_text_file)
5. Create feature branch (create_branch)
6. Make changes to rules (edit_file or write_file)
7. Validate changes (validate_rules_file or validate_project)
8. Push changes (push_files)
9. Create pull request (create_pull_request)
```

### Example: Add New Business Rule

```
User: "Add a new rule for a quantity limit in the order_benefits decision table"

Agent workflow:
1. Search GoRules documentation for patterns
2. Fork and clone business-rules repository
3. Add upstream remote
4. Create branch: feature/add-quantity-limit-rule
5. Read current order_benefits.json file
6. Analyze decision table structure
7. Add new rule with proper conditions
8. Validate the modified file
9. If validation passes → Push changes
10. Create pull request with description
```

## Tools

### GitHub Operations

- **`fork_repository`**: Create fork of upstream repository
  - Forks from organization to user account
  - Required before cloning

- **`clone_repository`**: Clone repository using SSH URL
  - Uses SSH authentication
  - Clones to temporary workspace

- **`add_upstream_remote_and_pull`**: Link to upstream repository
  - Adds upstream remote
  - Pulls latest changes
  - Keeps fork in sync

- **`create_branch`**: Create new feature branch
  - Descriptive branch names
  - Based on latest main/master

- **`push_files`**: Commit and push changes
  - Descriptive commit messages
  - Pushes to fork

- **`create_pull_request`**: Create PR against upstream
  - Clear title and description
  - References issue numbers if applicable

### GoRules Validation

- **`validate_rules_file`**: Validate single rule file
  - Uses Zen Rules Engine
  - Returns validation results
  - Identifies syntax and logic errors

- **`validate_project`**: Validate entire project
  - Validates all rule files
  - Checks dependencies
  - Ensures consistency

### File System Operations

- **`read_text_file`**: Read file contents
  - Supports large files with chunking
  - Parameters: `file_path`, `start_line`, `max_lines`

- **`write_file`**: Create new files
  - Auto-formats JSON files
  - Creates parent directories if needed

- **`edit_file`**: Modify existing files
  - Preferred for rule modifications
  - Precise text replacement

- **`search_files`**: Find files by pattern
  - Glob pattern support
  - Recursive search

- **`directory_tree`**: View repository structure
  - Configurable depth
  - Excludes common directories (.git, node_modules)

- **`create_directory`**: Create directories
- **`move_file`**: Move/rename files
- **`delete_file`**: Delete files

### Command Execution

- **`run_command`**: Execute shell commands
  - Security controls
  - Timeout protection
  - Output capture

### Documentation Search

- **`search_gorules_documentation`**: RAG search
  - Semantic search across GoRules docs
  - Returns relevant context
  - Helps understand patterns and best practices

## Configuration

### Environment Variables

The agent uses settings from the root `.env` file:

```bash
# GitHub Configuration (GitHub App)
CONDUCTOR_GITHUB_APP_ID=your_github_app_id
CONDUCTOR_GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----"
GITHUB_ORG=your-org
GITHUB_USERNAME=your_username
GIT_USER_EMAIL=your_email@example.com
BUSINESS_RULES_GITHUB_REPOSITORY=business-rules

# LLM Configuration
OPENAI_BASE_URL=https://your-llm-api.com
OPENAI_API_KEY=your_api_key
BUSINESS_RULES_AGENT_MODEL=code-junkie  # LiteLLM proxy alias
BUSINESS_RULES_AGENT_TEMPERATURE=0.0

# Bot Registry (Optional)
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_API_KEY=your_supabase_key
BOT_ID=business_rules_agent
```

### Agent Settings

Agent-specific configuration (defined centrally in `src/config/settings.py`, re-exported by `business_rules/config/settings.py`):

```python
# Model configuration
BUSINESS_RULES_AGENT_MODEL: str = "code-junkie"
BUSINESS_RULES_AGENT_TEMPERATURE: float = 0.0
BUSINESS_RULES_AGENT_EXTRA_HEADERS: dict = {}

# GitHub settings
GITHUB_ORG: str = "your-org"
BUSINESS_RULES_GITHUB_REPOSITORY: str = "business-rules"
ALLOWED_GITHUB_ORGS: str = "your-org"

# Bot configuration
BOT_ID: str = "business_rules_agent"
BOT_ENVIRONMENT: str = "production"

# Documentation (optional; vendor docs are not bundled with this repository)
GORULES_DOCS_FOLDER: str = "docs/gorules/documentations"
GORULES_BEST_PRACTICES_FOLDER: str = "docs/gorules/best_practices"
```

GoRules product documentation is **not** shipped with this repository. The
`search_gorules_documentation` tool indexes whatever markdown exists in
`GORULES_DOCS_FOLDER` plus the bundled generic guide in
`GORULES_BEST_PRACTICES_FOLDER`. For the official reference see
https://gorules.io/docs. If you want local copies indexed, populate
`GORULES_DOCS_FOLDER` yourself (e.g. with
`scripts/gorules/crawl_gorules_documentation.py`), subject to the vendor's terms
of use.

## Access Control

### Slack Access

**Authentication**: Slack workspace identity

**Authorization**: Okta group-based

**Configuration**:
```bash
OKTA_READ_GROUP=conductor read
OKTA_WRITE_GROUP=conductor write
```

### Slack Bot Access

**Authentication**: Slack OAuth

**Authorization**: Okta group-based

**Write Group** (full access):
```bash
OKTA_WRITE_GROUP=conductor write
```

**Read Group** (no access to this agent):
- Business Rules Agent requires write permissions
- Read-only users should use Business Rules Read-Only Agent

## GoRules Decision Tables

### Decision Table Structure

GoRules decision tables are JSON files with:

```json
{
  "contentType": "application/vnd.gorules.decision",
  "nodes": [
    {
      "id": "node-1",
      "name": "Decision Table Name",
      "type": "decisionTableNode",
      "content": {
        "hitPolicy": "first",
        "inputs": [...],
        "outputs": [...],
        "rules": [
          {
            "conditions": [...],
            "outputs": [...]
          }
        ]
      }
    }
  ]
}
```

### Validation Requirements

- Valid JSON structure
- Correct node types
- Consistent input/output definitions
- No duplicate rules
- Valid expressions and operators
- Proper hit policy (first, collect, etc.)

## Usage Examples

### Example 1: Add New Rule

```
User: "Add a rule for a quantity limit on plus accounts in order_benefits.json"

Agent workflow:
1. Search documentation for decision table patterns
2. Fork and clone repository
3. Navigate to rules/config/order_benefits.json
4. Read current file structure
5. Identify decision table node
6. Add new rule:
   - Condition: account_type = "plus"
   - Output: quantity_limit = 15
7. Validate modified file
8. Create branch: feature/add-plus-quantity-limit
9. Push changes
10. Create PR with description
```

### Example 2: Modify Existing Rule

```
User: "Update the quantity limit for the plus plan to 20"

Agent workflow:
1. Search for plan-limit files
2. Find rules/config/plan_limits.json
3. Read file and locate the plus plan rule
4. Modify output value to 20
5. Validate changes
6. Create branch: fix/update-plus-quantity-limit
7. Push changes
8. Create PR
```

### Example 3: Create New Decision Table

```
User: "Create a new decision table for plan availability"

Agent workflow:
1. Search documentation for table creation patterns
2. Create new file: rules/config/plan_availability.json
3. Define inputs (region, plan_code, account_type)
4. Define outputs (allowed, notes, alternate_plans)
5. Add initial rules
6. Validate project
7. Create branch: feature/plan-availability-table
8. Push changes
9. Create PR
```

## Best Practices

### 1. Always Validate Before Pushing

```python
# Validate single file
result = validate_rules_file("rules/config/order_benefits.json")

# Validate entire project
result = validate_project()

# Only push if validation passes
if result["status"] == "success":
    push_files(...)
```

### 2. Use Descriptive Branch Names

```bash
# Good branch names:
- feature/add-plus-quantity-limit
- fix/update-plus-quantity-limit
- refactor/consolidate-region-rules

# Bad branch names:
- test
- fix
- updates
```

### 3. Write Clear Commit Messages

```bash
# Good commit messages:
"Add quantity-limit rule for plus accounts

- Added new rule in order_benefits decision table
- Condition: account_type = 'plus'
- Output: quantity_limit = 15
- Validated with Zen Rules Engine"

# Bad commit messages:
"update file"
"fix rules"
```

### 4. Search Documentation First

```python
# Before making changes, search for patterns
search_gorules_documentation("decision table best practices")
search_gorules_documentation("how to add rules")
```

### 5. Sync with Upstream

```python
# After forking and cloning, always add upstream
add_upstream_remote_and_pull()

# This ensures you're working with latest changes
```

## Validation

### Zen Rules Engine

The agent uses Zen Rules Engine for validation:

**Installation**:
```bash
# Automatically installed via pyproject.toml
uv sync
```

**Usage**:
```python
from business_rules.tools.zen_engine import validate_rules_file

result = validate_rules_file("path/to/file.json")

if result["is_valid"]:
    print("✅ Validation passed")
else:
    print("❌ Validation errors:")
    for error in result["errors"]:
        print(f"  - {error}")
```

### Common Validation Errors

1. **Invalid JSON**: Syntax errors in JSON structure
2. **Missing Required Fields**: Inputs, outputs, or rules not defined
3. **Type Mismatches**: Incorrect data types in conditions/outputs
4. **Invalid Expressions**: Syntax errors in rule expressions
5. **Duplicate Rules**: Multiple rules with identical conditions

## Security

### Repository Restrictions

The agent can only access repositories from allowed organizations:

```bash
ALLOWED_GITHUB_ORGS=your-org
```

Any attempt to access repositories outside these organizations will be blocked.

### Authentication

- **GitHub**: Uses short-lived GitHub App installation tokens (`CONDUCTOR_GITHUB_APP_ID` / `CONDUCTOR_GITHUB_APP_PRIVATE_KEY`)
- **Slack**: Okta group membership verification

### Authorization

- **Write Access**: Required for this agent
- **Group Membership**: Verified on every request
- **Bot Logging**: All actions logged to Supabase bot registry

## Bot Registry

The agent registers itself with the Supabase bot registry:

**Registration Data**:
- Bot ID and name
- Bot type (automation)
- Expertise (GoRules, business rules)
- Responsibilities
- Team and department
- Slack handle and website

**Activity Tracking**:
- User interactions
- Actions performed
- Success/failure rates
- Performance metrics

## Monitoring & Telemetry

### OpenTelemetry Integration

```python
# Automatic tracing of:
- Tool calls
- GitHub operations
- File operations
- Validation runs
- API requests
```

### LangFuse Integration

```bash
# Enable in .env
ENABLE_LANGFUSE=true
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
```

### Structured Logging

```python
# JSON-formatted logs with:
- Timestamp
- Log level
- Message
- Context (user, action, result)
- Sanitized data (no secrets)
```

## Troubleshooting

### GitHub Authentication Failed

```
Error: fatal: could not read from remote repository
```

**Solution**:
1. Verify `CONDUCTOR_GITHUB_APP_ID` / `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` are set correctly
2. Ensure the GitHub App is installed on the organization with access to the repository
3. Ensure the App has **Contents: Read & write** (and **Pull requests: Read & write** for PRs)

### Validation Failed

```
Error: Zen Rules Engine validation failed
```

**Solution**:
1. Review validation error messages
2. Check JSON structure is valid
3. Verify all required fields are present
4. Ensure expressions use correct syntax
5. Check for type mismatches

### Permission Denied

```
Error: User not in required group: conductor
```

**Solution**:
- Contact admin to add to the Okta write group

### Fork Already Exists

```
Error: A repository with this name already exists
```

**Solution**:
1. Delete existing fork in GitHub (if outdated)
2. Or clone existing fork directly
3. Sync with upstream using `add_upstream_remote_and_pull`

## Testing

Run tests for the Business Rules Agent:

```bash
# Run all tests
pytest tests/business_rules/

# Run with coverage
pytest tests/business_rules/ --cov=business_rules --cov-report=html

# Run specific test file
pytest tests/business_rules/test_agent.py

```

## Development

### Adding New Tools

1. Implement tool in `business_rules/tools/`
2. Add to `tools/__init__.py`
3. Register in `tools/tool_manager.py`
4. Update agent prompt in `prompts/agent_prompt.yaml`
5. Add tests in `tests/business_rules/`

### Modifying Agent Behavior

1. Update prompt in `prompts/agent_prompt.yaml`
2. Adjust settings in `config/settings.py`
3. Test changes thoroughly
4. Update documentation

## Documentation

- **Agent Prompt**: [prompts/agent_prompt.yaml](prompts/agent_prompt.yaml)
- **GoRules Best Practices**: [docs/gorules/best_practices/](../docs/gorules/best_practices/)
- **Official GoRules Documentation**: https://gorules.io/docs

## Contributing

When contributing to the Business Rules Agent:

1. Follow existing code patterns
2. Add tests for new functionality
3. Update agent prompt for new capabilities
4. Maintain security controls
5. Document changes in this README

## License

This project is part of the Conductor repository.

## Support

For issues or questions:
1. Review this README and agent prompt
2. Check the official GoRules documentation (https://gorules.io/docs) and `docs/gorules/best_practices/`
3. Open an issue in the repository
4. Contact the development team

