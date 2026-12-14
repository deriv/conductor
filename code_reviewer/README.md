# Code Reviewer Agent

> GitHub Actions workflow YAML is not included in this repository. Paths below name the files you would add in your own org.

A general-purpose code review agent designed to review pull requests across multiple programming languages and frameworks. This agent focuses on high-signal issues that prevent production failures and improve long-term code health.

## Overview

The Code Reviewer Agent is a Senior Code Reviewer with expertise in:
- Software architecture and SOLID principles
- Design patterns and coding conventions
- Security best practices and vulnerability detection
- Performance optimization and scalability
- Test coverage and quality assurance
- Multiple programming languages (Python, JavaScript/TypeScript, Java, Go, etc.)

## Key Features

### High Signal Focus
The agent only flags issues that matter:
- **Critical**: Syntax errors, type errors, security vulnerabilities, undefined references
- **High Priority**: Logic bugs, race conditions, missing error handling, breaking changes
- **Medium Priority**: Code complexity, performance concerns, maintainability issues
- **Low Priority**: Minor improvements and cleanup

### Anti-Hallucination Guardrails
The agent is designed to prevent false positives by:
- Only flagging issues that can be quoted from the actual diff
- Verifying existence before claiming something is missing
- Cross-checking against the entire diff before flagging
- Providing concrete evidence for every issue

## Review Workflow

### Phase 0: Pre-Flight Checks
- Verifies PR is not closed or draft
- Checks if PR needs review (skips trivial changes)
- Ensures agent hasn't already reviewed this PR

### Phase 1: Information Gathering
- Retrieves PR context (title, description, changed files)
- Gets PR diff for detailed analysis

### Phase 2: Deep Analysis
Focuses on:
1. **Correctness**: Syntax errors, type errors, undefined references, logic bugs
2. **Security**: Injection attacks, exposed secrets, authorization issues
3. **Breaking Changes**: API changes without migration paths
4. **Architecture**: SOLID violations, tight coupling
5. **Error Handling**: Missing try-catch, unhandled errors

### Phase 3: Issue Validation
Every issue is validated against strict criteria:
- Evidence from actual diff
- Context verification
- Existence verification
- Problem proof

### Phase 4: Structured Feedback
Provides actionable feedback with:
- Quality score (1-10)
- Merge recommendation
- Categorized issues (Critical, High, Medium, Low)
- Evidence, Impact, and Fix for each issue
- BEFORE/AFTER code examples

## Output Format

### When Issues Found
```markdown
## Code Review - Issues Found

🟡 **Quality Score**: [X/10]
**Merge Recommendation**: [✅ READY / ⚠️ CAUTION / 🚫 DO NOT MERGE]

### 🚫 CRITICAL (Must Fix Before Merge)
1. **[file:line]** Issue description
   - **Evidence**: Quoted code from diff
   - **Impact**: What will break
   - **Fix**: BEFORE/AFTER code examples

### 🔴 HIGH Priority (Should Fix)
...

### 🟡 MEDIUM Priority (Consider Fixing)
...

### 🟢 LOW Priority (Optional)
...
```

### When No Issues Found
```markdown
## Code Review - No Issues Found

🟡 **Quality Score**: 10/10
**Merge Recommendation**: ✅ READY TO MERGE

No issues found. Checked for bugs and code quality.
```

## Severity Calibration

### 🚫 CRITICAL (Deployment Blocker)
- Syntax errors (won't compile/parse)
- Type errors, missing type definitions
- Undefined references (variables, functions, modules)
- Security vulnerabilities (injection, exposed secrets)
- Logic errors (wrong results guaranteed)
- Breaking API changes without migration

### 🔴 HIGH (Business Logic / Data Safety)
- Race conditions, concurrency issues
- Missing error handling
- Data validation gaps
- Authorization holes
- Backwards incompatibility
- Test coverage gaps for critical logic

### 🟡 MEDIUM (Maintainability)
- Code complexity
- Performance concerns (if proven problematic)
- Naming inconsistencies (if confusing)
- Missing documentation for complex logic

### 🟢 LOW (Nice to Have)
- Code simplification opportunities
- Debug statements left in code
- Minor improvements

## What NOT to Flag

The agent avoids false positives by NOT flagging:
- Pre-existing issues not in the diff
- Code style preferences
- Minor optimizations
- Issues that linters catch automatically
- Pedantic nitpicks
- Hypothetical edge cases
- Subjective suggestions without technical justification

## Usage

The agent can be invoked to review pull requests in your CI/CD pipeline or manually triggered for specific PRs.

Run `/conductor-help` in Slack for an overview, or ask the Code Reviewer to review a pull request. GitHub App credentials are described in [github-app-setup-guide.md](../docs/core_automation/github-app-setup-guide.md). This repository does not ship a GitHub Actions caller for reviews.

### Example Use Cases

1. **Post-Implementation Review**: After completing a major feature or project step
2. **Pre-Merge Quality Gate**: Before merging to main/production branches
3. **Continuous Review**: Automated review of all PRs
4. **Architectural Review**: Validating design patterns and SOLID principles

## Tools Used

The agent leverages various tools to perform reviews:
- `get_pull_request_info` - Get PR metadata
- `get_pull_request_diff` - Get detailed code changes
- `clone_repository` - Clone repo for context
- `checkout_pull_request` - Checkout PR branch
- `read_text_file` - Read specific files
- `search_files` - Find patterns in codebase
- `review_pull_request` - Post review comments
- `add_pull_request_comment` - Add inline comments

## Configuration

### Agent Behavior Configuration

The agent's behavior is configured in `prompts/agent_prompt.yaml`. Key configuration includes:
- Agent name and description
- Review priorities and severity matrix
- Tool assumptions
- Output format requirements
- Anti-hallucination guardrails

### Environment Variables

The following environment variables can be set in `.env` to customize the agent:

#### Model Configuration
- `CODE_REVIEWER_AGENT_MODEL`: LLM model to use (default: `code-junkie`, a LiteLLM proxy alias)
- `CODE_REVIEWER_AGENT_TEMPERATURE`: Model temperature for response generation (default: `0.0`)
- `CODE_REVIEWER_AGENT_EXTRA_HEADERS`: Additional headers for API requests (default: `{}`)

#### Repository Access Control
- `ALLOWED_GITHUB_ORGS`: Comma-separated GitHub organizations from which repositories can be cloned (same allowlist as other agents; default in `src/config/settings.py`).

**Security Note**: The Code Reviewer agent only clones and reviews repositories whose owner appears in `ALLOWED_GITHUB_ORGS`, consistent with the rest of the stack.

Example `.env` configuration:
```bash
CODE_REVIEWER_AGENT_MODEL=code-junkie
CODE_REVIEWER_AGENT_TEMPERATURE=0.0
ALLOWED_GITHUB_ORGS=your-org
```

## Related Documentation

- **Claude Superpowers**: Reference for agent capabilities and best practices
- **Claude Code Plugins**: Integration with GitHub and version control systems

## Best Practices

1. **Trust but Verify**: The agent provides high-confidence reviews, but human judgment is still valuable
2. **Iterate**: Use agent feedback to improve coding practices over time
3. **Balance**: The agent aims for high signal - it won't flag every minor issue
4. **Context Matters**: The agent considers project context and intent from PR descriptions

## Safety Guidelines

- Never exposes sensitive data (keys, tokens, passwords)
- Never suggests disabling security checks
- Read-only operations on codebase
- Respectful and constructive feedback
