## Validation & Testing

### Pre-Deployment Validation Checklist

**UUID Format (CRITICAL):**
- [ ] All trigger IDs use UUID format `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
- [ ] All node IDs use UUID format (36 characters with hyphens)
- [ ] No simple string IDs like "node-001", "trigger-id", or "output-node"
- [ ] Trigger UUID in `triggers.json` matches trigger UUID in `schema.json`
- [ ] Node UUIDs in `nodes.json` match node UUIDs in `schema.json`
- [ ] `meta.json` `nodeIdToLabel` keys use correct UUIDs

**File Structure:**
- [ ] Only script nodes have folders in `nodes/`
- [ ] All script nodes have `config.json`, `inputs.json`, `output.json`, `main.ts`
- [ ] Root files exist: `meta.json`, `inputs.json`, `output.json`, `schema.json`, `triggers.json`, `nodes.json`
- [ ] Workflow was created from `reference-workflow-qbkg` (not from scratch)

**triggers.json Completeness:**
- [ ] `_libRef` object present with all required fields
- [ ] `config` object complete with properties, sections, structure arrays
- [ ] `data` object complete with all properties (body, headers, params, query, requestPath)
- [ ] `data.properties.headers` includes: authorization, origin, x-cloud-trace-context
- [ ] `meta` object present
- [ ] `response` object present with complete structure (body, cacheMaxAge, status)
- [ ] `response.properties.status` includes all status code options
- [ ] `defaultValues` object present
- [ ] `dependencies` object present
- [ ] All fields match `reference-workflow-qbkg` structure

**schema.json:**
- [ ] `description` field exists (can be empty string)
- [ ] `variables` object is populated (not empty `{}`)
- [ ] `runtimeVersion` is `"v3"`
- [ ] Workflow has `id` and `name`
- [ ] Using consistent approach (JavaScript Expressions OR Structured Format)
- [ ] All expressions include `hasErrors: false` if using JavaScript approach
- [ ] All node IDs in `nodeValues` are valid UUIDs

**Script Node Query Parameter Access (CRITICAL):**
- [ ] Query parameters use `_$expression_` format (NOT `_$keys_`)
- [ ] Expression uses `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.param_name`
- [ ] Expression includes `hasErrors: false`
- [ ] Expression includes `type: "javascript"`
- [ ] Expression includes newline and spaces after the path
- [ ] NOT using trigger UUID in the path
- [ ] NOT using `_$keys_` for query parameter access

**Script Node config.json (CRITICAL):**
- [ ] Includes `id` field matching node UUID
- [ ] Includes `label` field
- [ ] Includes `meta` object with description, id, name
- [ ] Includes `dependencies` object (even if empty)
- [ ] Includes `description` field
- [ ] Includes `type: "script"`
- [ ] ID in `id` field matches ID in `meta.id`

**Script Node main.ts (CRITICAL):**
- [ ] First parameter uses `NodeInputs` type
- [ ] Second parameter uses `NodeScriptOptions` type
- [ ] Return type is `NodeOutput`
- [ ] Uses `logging.log()` instead of `console.log()`
- [ ] Return object matches `output.json` schema

**nodes.json:**
- [ ] All node IDs are valid UUIDs (not simple strings)
- [ ] Using consistent format (Inline Object Arrays OR String Reference OR Path-Based, not mixed)
- [ ] If Inline Object Arrays: Branch `then`/`else` contain arrays of node objects
- [ ] If String Reference: Branch `then`/`else` are string node IDs
- [ ] If Path-Based: Branch nodes have empty `then`/`else` arrays `[]`
- [ ] All nodes are reachable from trigger
- [ ] No orphaned nodes
- [ ] All node types are valid
- [ ] All referenced node IDs exist
- [ ] Library nodes have `_libRef` structure

**ID Consistency Across Files:**
- [ ] Trigger UUID is identical in `triggers.json`, `schema.json`, and `meta.json`
- [ ] Node UUIDs are identical in `nodes.json`, `schema.json`, and `meta.json`
- [ ] No ID mismatches between files
- [ ] All UUIDs are properly formatted (36 characters)

**Security:**
- [ ] No hardcoded secrets
- [ ] Input validation in place
- [ ] Authentication implemented for endpoints
- [ ] HTTPS used for external calls

**Testing:**
- [ ] Unit tests written for critical logic
- [ ] All tests pass
- [ ] Tested with sample data

### Validation Commands

```bash
# Validate workflow file structure
validate_buildship_file --file schema.json

# Validate entire workflow directory
validate_buildship_directory --directory workflow-name-ID/

# Check for orphaned nodes
validate_buildship_file --file nodes.json --check-connectivity

# Validate context paths
validate_buildship_file --file schema.json --check-context-paths
```

### Unit Testing

**Test File Location:**
```
workflow-name-ID/
└── nodes/
    └── script-node-id/
        ├── main.ts
        └── main.test.ts  # Unit test file
```

**Example Test (main.test.ts):**
```typescript
import { describe, expect, test } from '@jest/globals';
import nodeName from './main';

describe('Node Name', () => {
  test('should process valid input', async () => {
    const result = await nodeName({ param1: 'test' });
    expect(result.success).toBe(true);
    expect(result.data).toBeDefined();
  });

  test('should handle invalid input', async () => {
    const result = await nodeName({ param1: '' });
    expect(result.success).toBe(false);
    expect(result.error).toBeDefined();
  });

  test('should handle edge cases', async () => {
    const result = await nodeName({ param1: null });
    expect(result).toBeDefined();
  });
});
```

**Unit Test Configuration (in BuildShip UI):**
```json
{
  "testCases": [
    {
      "name": "Valid Input Test",
      "input": {
        "param1": "test-value"
      },
      "expected": {
        "success": true,
        "data": "processed-value"
      }
    },
    {
      "name": "Invalid Input Test",
      "input": {
        "param1": ""
      },
      "expected": {
        "success": false,
        "error": "Invalid input"
      }
    }
  ]
}
```

---

## Best Practices

### Performance Optimization

**Use Parallel Execution When Possible:**
```json
{
  "id": "parallel-node",
  "type": "parallel",
  "paths": [
    [{"id": "fetch-user", "type": "script"}],
    [{"id": "fetch-orders", "type": "script"}]
  ]
}
```

**Batch API Calls:**
```typescript
// ❌ BAD: Sequential API calls
for (const item of items) {
  await fetch(`/api/${item.id}`);
}

// ✅ GOOD: Parallel API calls
const promises = items.map(item => fetch(`/api/${item.id}`));
const results = await Promise.all(promises);
```

**Cache Static Data:**
```typescript
// ✅ GOOD: Cache frequently accessed static data
let cachedConfig = null;

export default async function getConfig() {
  if (!cachedConfig) {
    cachedConfig = await fetchConfig();
  }
  return cachedConfig;
}
```

**Use Proper Async/Await:**
```typescript
// ❌ BAD: Not awaiting promises
export default function process() {
  fetch('/api/data');  // Missing await
  return { status: 'processing' };
}

// ✅ GOOD: Proper async/await
export default async function process() {
  const data = await fetch('/api/data');
  return { status: 'complete', data };
}
```

### Code Quality

**Reusable Nodes:**
- Extract common logic into separate nodes
- Use `call-workflow` for shared workflows
- Create library nodes for frequently used functionality

**Descriptive Names:**
- Node IDs: `validate-user-input-a1b2` (action-object-id)
- Node labels: `Validate User Input` (human-readable)
- Variable names: `user_id`, `order_count` (snake_case)

**Focused Logic:**
- Each node should have a single responsibility
- Keep node logic simple and testable
- Use multiple nodes for complex operations

**Documentation:**
- Add descriptions to all nodes
- Use sticky notes for complex sections
- Document expected inputs/outputs
- Include examples in node descriptions

### Maintainability

**Consistent Naming:**
- Use consistent naming patterns across workflows
- Follow same conventions for similar operations
- Use prefixes to group related nodes (e.g., `validate-`, `format-`, `fetch-`)

**Error Handling:**
```typescript
export default async function processData({ data }: { data: any }) {
  try {
    // Validate input
    if (!data || typeof data !== 'object') {
      return {
        success: false,
        error: 'Invalid input data',
        status_code: 400
      };
    }

    // Process data
    const result = await process(data);

    return {
      success: true,
      data: result,
      status_code: 200
    };
  } catch (error) {
    return {
      success: false,
      error: error.message,
      status_code: 500
    };
  }
}
```

**Version Control:**
- Commit workflow changes with descriptive messages
- Test changes before deployment
- Keep backups of working versions
- Use branches for experimental changes

### Security Best Practices

**Input Validation:**
```typescript
export default async function validateInput({ email }: { email: string }) {
  // Validate email format
  const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  if (!emailRegex.test(email)) {
    return { valid: false, error: 'Invalid email format' };
  }

  // Sanitize input
  const sanitized = email.trim().toLowerCase();

  return { valid: true, email: sanitized };
}
```

**Secrets Management:**
```typescript
// ❌ BAD: Hardcoded secrets
const apiKey = 'sk-1234567890abcdef';

// ✅ GOOD: Use secret manager
const apiKey = await getSecret('API_KEY');
```

**Authentication:**
```typescript
export default async function authenticate({ token }: { token: string }) {
  // Verify token
  const decoded = await verifyToken(token);
  
  if (!decoded) {
    return {
      authenticated: false,
      status_code: 401,
      error: 'Invalid token'
    };
  }

  return {
    authenticated: true,
    user: decoded.user
  };
}
```

**Data Sanitization:**
```typescript
export default async function sanitizeData({ input }: { input: string }) {
  // Remove HTML tags
  const sanitized = input.replace(/<[^>]*>/g, '');
  
  // Escape special characters
  const escaped = sanitized
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#x27;');

  return { sanitized: escaped };
}
```

