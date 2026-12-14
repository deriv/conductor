# Workflow Quality Validation Tool

## Overview

The Workflow Quality Validation tool is an integrated component of the API Builder that performs comprehensive quality checks on BuildShip API workflows. It ensures workflows follow best practices for architecture, security, error handling, and serverless performance.

## Integration Architecture

```
api_builder/
├── tools/
│   ├── test_api_workflows.py      # Standalone testing script (imported)
│   ├── buildship_validator.py     # Integration wrapper
│   ├── tool_manager.py            # Tool registration
│   └── __init__.py                # Exports
└── agent.py                       # Agent with tool access
```

## Tool Function

### `validate_workflow_quality(workflows_directory: str) -> dict`

**Purpose**: Validates all workflows in a directory against BuildShip best practices.

**Parameters**:
- `workflows_directory` (str): Path to directory containing workflow folders

**Returns**:
```python
{
    "status": str,              # "success", "warning", or "error"
    "issues": List[dict],       # Detailed issues found
    "output": str,              # Human-readable summary
    "files_validated": int,     # Number of workflows tested
    "summary": {
        "passed": int,          # Number of passed checks
        "failed": int,          # Number of failed checks
        "warnings": int,        # Number of warnings
        "total_tests": int,     # Total checks performed
        "pass_rate": float      # Percentage of passed tests
    }
}
```

## Test Categories

The tool performs 9 categories of tests:

### 1. **Architecture** (ARCH-001 to ARCH-005)
- Runtime version validation
- Workflow structure compliance
- Node presence verification

### 2. **Schema** (SCHEMA-001 to SCHEMA-005)
- Input/output schema validation
- Type definitions
- Required field markers
- Sensitive field marking

### 3. **Security** (SEC-001 to SEC-002)
- Hardcoded credential detection
- HTTPS enforcement

### 4. **Error Handling** (ERR-001 to ERR-002)
- Error handling node presence
- Error response definitions

### 5. **Naming Conventions** (NAME-001 to NAME-002)
- Workflow naming patterns
- Node name descriptiveness

### 6. **Node Structure** (NODE-001)
- Valid node type verification

### 7. **Triggers** (TRIG-001)
- Trigger type validation

### 8. **API Standards** (API-001 to API-002)
- HTTP method validation
- Status code standardization

### 9. **Performance & Serverless** (PERF-001 to PERF-004)
- Global caching patterns
- API timeout configuration
- Promise handling
- Resource cleanup

## Usage by Agent

### Automatic Usage

The agent automatically invokes this tool when:

1. **Workflow Creation**: After generating new workflow files
2. **Workflow Modification**: After editing existing workflows
3. **Pull Request Review**: When reviewing workflow changes
4. **Quality Audits**: When explicitly asked to validate workflows
5. **Pre-deployment**: Before pushing changes to repository

### Example Agent Interactions

**User**: "Create a new API workflow for user authentication"

**Agent Actions**:
1. Creates workflow files
2. Calls `validate_workflow_quality("./workflows")`
3. Reviews results
4. Fixes any issues found
5. Re-validates until passing

**User**: "Review the workflows in ./api-workflows"

**Agent Actions**:
1. Calls `validate_workflow_quality("./api-workflows")`
2. Analyzes results
3. Reports issues to user
4. Suggests fixes

## Manual Usage

### Standalone Script

The validator module also has a CLI entry point:

```bash
# From the repository root
uv run python -m api_builder.tools.test_api_workflows ./workflows --output-dir ./reports --json
```

### Python API

```python
from api_builder.tools.buildship_validator import validate_workflow_quality

# Validate workflows
result = validate_workflow_quality("/path/to/workflows")

# Check status
if result["status"] == "success":
    print(f"✅ All {result['files_validated']} workflows passed!")
else:
    print(f"❌ Found {result['summary']['failed']} failures")
    for issue in result["issues"]:
        if issue["level"] == "error":
            print(f"  - {issue['message']}")
```

### Integration with Other Tools

The validator can be combined with other BuildShip validation tools:

```python
from api_builder.tools.buildship_validator import (
    validate_buildship_directory,  # bs-node-test-suite + git-manager
    validate_workflow_quality,      # Best practices validation
)

# Run all validations
dir_result = validate_buildship_directory("./workflows")
quality_result = validate_workflow_quality("./workflows")

# Combine results
all_passed = (
    dir_result["status"] == "success" and 
    quality_result["status"] == "success"
)
```

## Configuration

### Logging

The tool uses the API Builder logging system:

```python
from src.logging import setup_logger
import logging

# Enable debug logging for detailed test output
logging.basicConfig(level=logging.DEBUG)

# Run validation with debug info
result = validate_workflow_quality("./workflows")
```

### Test Severity Levels

- **Error**: Must be fixed (fails validation)
- **Warning**: Should be fixed (doesn't fail validation)
- **Info**: Informational only

## Output Examples

### Success Case

```
=== Workflow Quality Validation Results ===
Workflows Tested: 25
Total Checks: 250
Passed: 250
Failed: 0
Warnings: 0
Pass Rate: 100.0%
```

### Failure Case

```
=== Workflow Quality Validation Results ===
Workflows Tested: 25
Total Checks: 250
Passed: 235
Failed: 10
Warnings: 5
Pass Rate: 94.0%

Workflows with Issues:
  - user-authentication: 3 failures, 1 warnings
  - order-processing: 2 failures, 2 warnings
  - data-export: 5 failures, 2 warnings
```

## Issue Format

Each issue in the `issues` array contains:

```python
{
    "level": "error" | "warning" | "info",
    "message": "Detailed description of the issue",
    "workflow": "workflow-name",      # Optional: specific workflow
    "test_id": "ARCH-001",            # Optional: test identifier
    "category": "Architecture"         # Optional: test category
}
```

## Best Practices for Tool Usage

### For Agent Developers

1. **Always validate after modifications**: Call this tool after creating or editing workflows
2. **Check status before proceeding**: Don't push changes if validation fails
3. **Report issues clearly**: Present validation errors to users in an understandable way
4. **Iterate until passing**: Fix issues and re-validate until all tests pass

### For Human Developers

1. **Run before committing**: Validate locally before pushing
2. **Review all errors**: Pay attention to error-level issues first
3. **Address warnings**: Even warnings should be fixed for production code
4. **Use with CI/CD**: Integrate into automated pipelines

## Maintenance

### Adding New Tests

To add new validation tests:

1. Edit `api_builder/tools/test_api_workflows.py`
2. Add test method to `APIWorkflowTester` class
3. Call method in `test_workflow()` method
4. Update this document

### Modifying Test Severity

Change severity levels in test methods:

```python
results.add_result(TestResult(
    test_id="YOUR-TEST-ID",
    test_name="Your Test Name",
    category="Category",
    passed=condition,
    message="Description",
    severity="error",  # Change to "warning" or "info"
))
```

## Troubleshooting

### ImportError: Cannot import APIWorkflowTester

**Cause**: The `test_api_workflows.py` module is not in the correct location.

**Solution**: Ensure file exists at `api_builder/tools/test_api_workflows.py`

### No workflows found

**Cause**: Directory path is incorrect or contains no workflow folders.

**Solution**: 
- Verify path exists
- Check directory contains workflow folders (each with `schema.json`, `nodes/`, etc.)

### Validation takes too long

**Cause**: Testing large numbers of workflows or complex scripts.

**Solution**:
- Run validation on specific workflow subdirectories
- Use parallel processing if available
- Optimize script parsing patterns

## Related Documentation

- [BuildShip Best Practices](../buildship/best_practices/main_reference_doc_for_skills.md)

---

*Last updated: 2026-02-05*
