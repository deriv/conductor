# BuildShip Skills Directory

This directory contains modular skill files extracted from the main BuildShip best practices document. Each skill file focuses on a specific aspect of BuildShip workflow development.

## Skills Overview

### 01_critical_rules.md
**When to use:** Before starting ANY workflow development
**Contains:**
- schema.json format requirements (JavaScript vs Structured)
- nodes.json structure requirements (3 valid formats)
- Node folder structure rules
- UUID format requirements
- REST API trigger context access patterns

### 02_creating_new_workflows.md
**When to use:** When creating a new workflow from scratch
**Contains:**
- The reference workflow method (mandatory approach)
- Step-by-step workflow creation process
- UUID generation instructions
- File-by-file update guide (meta.json, nodes.json, schema.json, triggers.json)

### 03_file_format_reference.md
**When to use:** When defining workflow files or needing format examples
**Contains:**
- meta.json format
- inputs.json and output.json formats
- triggers.json complete structure (with all required objects)
- schema.json complete structure

### 04_script_node_files.md
**When to use:** When creating or modifying script nodes
**Contains:**
- config.json required fields and structure
- inputs.json and output.json formats for nodes
- main.ts TypeScript type annotations (NodeInputs, NodeScriptOptions, NodeOutput)
- BuildShip utility functions (logging, env, getBuildShipFile)

### 05_standard_patterns.md
**When to use:** When implementing common workflow patterns
**Contains:**
- Pattern 1: Simple GET Endpoint
- Pattern 2: Workflow with Branch
- Pattern 3: Path-Based Workflows
- Pattern 4: Set Variable Node
- Pattern 5: Parallel Execution
- Pattern 6: Loop Node
- Pattern 7: Error Response Formatting
- Pattern 8: Execute Workflow
- Pattern 9: Library Nodes
- Pattern 10: Complete Working Example (Email Validation)
- Pattern Matching in Existing Workflows
- Context Access Patterns
- Common Mistakes When Modifying Workflows

### 06_branch_conditions.md
**When to use:** When implementing conditional logic with branch nodes
**Contains:**
- Structured branch conditions (Inline Object Array Format)
- Comparison operators (===, !==, >, <, >=, <=)
- Context access for nodes inside branches (direct access via ctx.root)
- JavaScript expression alternatives for complex conditions

### 07_validation_testing.md
**When to use:** Before deployment and when writing tests
**Contains:**
- Pre-deployment validation checklist (UUID, files, triggers.json, schema.json, nodes.json)
- Validation commands
- Unit testing setup and examples
- Test file structure

### 08_troubleshooting.md
**When to use:** When encountering deployment errors or workflow issues
**Contains:**
- Common deployment errors and solutions:
  - "Something went wrong" (UUID format issues)
  - "Trigger fails to initialize" (incomplete triggers.json)
  - "Deployment failed" (query parameter access issues)
  - "Script node missing required files"
  - "Branch condition not evaluating correctly"
  - "Workflow appears broken in UI" (ID mismatch)
  - "node.then?.map is not a function"
  - "Orphaned node detected"
  - "Invalid workflow graph"
  - Missing required fields
  - Invalid context paths
- Debugging tips

### 09_quick_reference.md
**When to use:** For quick lookups during development
**Contains:**
- UUID format quick reference
- Format decision tree (nodes.json)
- Node types quick reference
- Context access quick reference
- Type fields quick reference
- Operator quick reference (branch conditions)

### 10_summary.md
**When to use:** For high-level overview before starting work
**Contains:**
- Critical rules recap (prioritized)
- Before every deployment checklist
- Document version and source information

### 11_workflow_integration.md
**When to use:** When calling other workflows or building modular architectures
**Contains:**
- Call-workflow node type and structure
- Common reusable workflows (M2M token validation, header extraction, verification status)
- Accessing call-workflow outputs
- Multi-workflow integration patterns
- Best practices for workflow composition

### 12_authentication_authorization.md
**When to use:** When implementing authentication flows for protected endpoints
**Contains:**
- Standard M2M token validation flow (5-step pattern)
- Token generation with dual-layer caching (LRU + Redis)
- Race condition prevention for token requests
- Scope matching and validation patterns
- Client ID extraction and verification

### 13_parallel_execution.md
**When to use:** When executing multiple independent operations simultaneously
**Contains:**
- Parallel node structure with named paths (NOT arrays)
- Accessing parallel node outputs
- Common use cases (parallel API calls, token generation, validations)
- Error handling in parallel execution
- Performance considerations

### 14_complex_validation.md
**When to use:** When implementing input validation and security checks
**Contains:**
- **Pattern 1**: Dynamic Zod schema generation for flexible validation
- **Pattern 2**: Hardcoded Zod schema for fixed API contracts  
- **Pattern 3**: Comprehensive Zod error formatting with human-readable messages
- **Pattern 4**: Field filtering to prevent duplicate validation
- **Pattern 5**: 8-category threat detection (Path Traversal, SQL, LDAP, Command, NoSQL, Null Bytes, XSS, File System)
- **Pattern 6**: Profanity checking with dual libraries (obscenity + leo-profanity)
- **Pattern 7**: Standardized validation result structure
- Input sanitization with sanitize-html (strict and permissive modes)
- Permissive field handling for address fields

### 15_error_standardization.md
**When to use:** When handling errors and formatting API responses
**Contains:**
- Standard error object structure (status, code, message, field, i18n_key)
- Error Response Generator library node
- Response Builder pattern for consistent API responses
- Database error code mapping to HTTP status codes
- Common error codes and use cases

### 16_complex_branch_conditions.md
**When to use:** When implementing complex conditional logic in workflows
**Contains:**
- Multi-condition logic (AND/OR combinations)
- Array operations (some, every, find, filter)
- Nested property access with optional chaining
- String, numeric, and date/time comparisons
- Business logic validation patterns
- Error state checks

### 17_error_standardization.md
**When to use:** When implementing error handling, building error response nodes, or standardizing API error responses
**Contains:**
- **Complete error object schema** with all 6 fields (status, code, message, i18n_key, field, details)
- **12 standard error codes** (400-507) with usage guidelines
- **Error Response Generator node** implementation (TypeScript)
- **Response Builder pattern** for unified success/error responses
- **PostgreSQL error mapping** (17 common codes → HTTP statuses)
- **Multiple validation errors** handling pattern
- **Business logic errors** (422) implementation
- **Rate limiting errors** (429) with retry details
- **Security best practices** (never expose sensitive data)
- **Testing checklist** for all error scenarios
- **Common mistakes** with correct/incorrect examples

### 18_complex_branch_conditions.md
**When to use:** When implementing complex conditional logic, nested branches, multi-condition evaluations, or advanced business rule validation
**Contains:**
- **10 comparison operators** (===, !==, >, >=, <, <=, includes, startsWith, endsWith, match)
- **Multi-condition AND/OR logic** with structured format and JavaScript expressions
- **Array operations** (some, every, find, filter, includes) with real-world examples
- **Nested property access** with optional chaining (`?.`) and nullish coalescing (`??`)
- **4 deep nesting patterns** (sequential branches, parallel validation, multiple exit points, loops)
- **5 business logic validation patterns** (verification, quantity limits, region checks, time-based, multi-factor)
- **3 complete implementation examples** (user registration, order checks, content moderation)
- **Unit test templates** and manual testing checklists
- **IIFE usage** for complex multi-statement logic
- **6 common mistakes** with correct/incorrect examples

### 19_meta_response_tracking.md
**When to use:** When implementing response metadata, tracking execution timing, adding endpoint information, monitoring performance, or providing debugging context
**Contains:**
- **Standard meta object schema** with 9 fields (request_id, timestamp, execution_time_ms, endpoint, timing, pagination, cache, performance, warnings)
- **3 timing tracking patterns** (basic tracker, workflow initializer, segment aggregator)
- **2 endpoint metadata patterns** (info extractor, API version manager)
- **2 request context patterns** (context builder, correlation ID propagator)
- **2 performance monitoring patterns** (metrics collector, threshold checker)
- **4 complete implementation examples** (basic meta, pagination, cache, performance monitoring)
- **Unit test templates** with 7 test categories
- **Manual testing checklist** (10 items)
- **5 common mistakes** with correct/incorrect examples
- **Production vs development** performance detail visibility

### 20_advanced_redis_caching.md
**When to use:** When implementing advanced caching strategies beyond basic lock/release, including cache-aside, rate limiting, and cache warming
**Contains:**
- **Cache-aside pattern** (generic, not token-specific) with automatic fallback
- **Sliding window rate limiting** (more accurate than fixed window) using Redis sorted sets
- **Multi-level cache invalidation** (invalidate related caches together) using SCAN/KEYS
- **Cache warming strategies** (pre-populate cache for performance) with batch processing
- **Complete node implementations** (4 production-ready TypeScript nodes)
- **Existing vs new comparison** (what's already in repo vs what's new)
- **Related to existing:** acquire-lock-in-redis, release-lock-in-redis, M2M token caching

### 21_advanced_rudderstack.md
**When to use:** When implementing advanced analytics patterns beyond basic event tracking, including batch events and lifecycle tracking
**Contains:**
- **Batch event tracking** (multiple events in one API call) to reduce network overhead
- **User lifecycle event sequencing** (track user progression) with state validation
- **Analytics retry with exponential backoff** (handle transient failures gracefully)
- **Complete node implementations** (3 production-ready TypeScript nodes)
- **Event validation** and state management patterns
- **Non-blocking analytics** (never breaks main workflow)
- **Related to existing:** track-event-rudderstack, identity-event-rudderstack

### 22_saga_pattern.md
**When to use:** When implementing multi-step transactions across services that need rollback capability and compensation logic
**Contains:**
- **Saga coordinator** (distributed transaction management) with automatic compensation
- **Transaction state tracking** in Redis with step-by-step monitoring
- **Automatic rollback on failure** (compensate completed steps in reverse order)
- **Saga recovery and resume** (recover from failures and resume execution)
- **Compensation action patterns** (define rollback logic for each step)
- **Complete node implementations** (2 production-ready TypeScript nodes)
- **Worked example** (external account provisioning with saga pattern)
- **Related to existing:** Sequential workflows, parallel execution, error handling

### 23_rest_api_trigger_inputs.md
**When to use:** When accessing REST API trigger data (query, body, headers, params), configuring call-workflow nodes with trigger data, or debugging "cannot read property 'query' of undefined" errors
**Contains:**
- **⚠️ CRITICAL: Direct access pattern - NO "request" wrapper** - The "request" level DOESN'T EXIST
- **Complete trigger input structure** (query, body, headers, params directly under ctx.root.inputs)
- **Correct access patterns:** `ctx.root.inputs.headers`, `ctx.root.inputs.query`, `ctx.root.inputs.body`, `ctx.root.inputs.params`
- **❌ WRONG pattern:** `ctx.root.inputs.request.*` (causes "Cannot read property 'query' of undefined")
- **Common mistakes** (adding wrong "request" level, using `_$keys_` for trigger inputs, accessing by trigger UUID)
- **Quick reference table** showing correct vs wrong patterns
- **Complete working example** with M2M validation and header extraction
- **Best practices** for trigger data access (always use direct access, never add "request")
- **Related to:** Skill 01 (Critical Rules - Section 7), Skill 11 (Call-Workflow), Skill 12 (M2M Authentication), Skill 24 (Workflow inputs.json)

### 24_workflow_inputs_json.md
**When to use:** When creating new workflows or fixing "cannot access query/headers" errors - defines the workflow-level inputs.json file format
**Contains:**
- **⚠️ CRITICAL: Workflow-level vs node-level inputs.json** - Two different files, don't confuse them
- **Complete working format** (copy-paste ready)
- **Standard templates** for GET endpoints (headers + query) and POST/PUT endpoints (headers + body + query)
- **Mandatory fields** for each input category with buildship metadata (index, sensitive)
- **Common patterns** (query parameters, request body, path parameters)
- **Index ordering** (headers: 0, body/params: 1, query: 2)
- **Sensitive flag guidelines** (headers: true, query/body: false usually)
- **Common mistakes** (missing buildship, wrong type, trying to define specific parameters in properties)
- **Integration with Skill 23** (how inputs.json format relates to ctx.root.inputs.request.* access)
- **Validation checklist** (11 items to verify before committing)
- **Troubleshooting** (cannot read property 'query', headers not accessible, etc.)
- **Related to:** Skill 23 (REST API Trigger Inputs), Skill 03 (File Format Reference), Skill 04 (Script Node Files)

## Usage Guidelines

1. **Start with 01_critical_rules.md** - Always review critical rules before any work
2. **Use 02_creating_new_workflows.md** - When creating new workflows
3. **Reference specific skills** - As needed during development
4. **Use 08_troubleshooting.md** - When errors occur
5. **Quick lookups** - Use 09_quick_reference.md for fast answers

## Skill Selection Strategy

- **Creating new workflow?** → 01, 02, 03, 23, 24 (inputs + trigger access)
- **Adding script nodes?** → 04, 05
- **Working with branches?** → 06, 16
- **Modifying existing workflow?** → 05 (Pattern Matching section)
- **Calling other workflows?** → 11
- **Adding authentication?** → 11, 12, 23, 24 (trigger inputs)
- **Parallel operations?** → 13
- **Input validation?** → 14
- **Error handling?** → 15
- **Complex conditions?** → 16
- **Pre-deployment?** → 07
- **Encountering errors?** → 08
- **Need quick answer?** → 09

## Important Notes

- All content is copied directly from `/docs/buildship/best_practices/main_reference_doc_for_skills.md`
- No modifications made to original content
- Original main.md file remains unchanged
- Skills are meant to be used by agents to retrieve focused, relevant information on-demand
