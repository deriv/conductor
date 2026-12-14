# SKILL 11: Workflow Integration & Calling Patterns

## Overview
This skill covers how to integrate multiple workflows using the `call-workflow` node type for modular architecture patterns.

---

## Call-Workflow Node Type

### ⚠️ CRITICAL: Complete nodes.json Format (MANDATORY)

**ALL call-workflow nodes in `nodes.json` MUST have this EXACT structure:**

```json
{
  "type": "call-workflow",
  "id": "f783d50c-6d05-4107-8b0f-89f6ea39f119",
  "workflowId": "YOUR_VALIDATE_TOKEN_WF_ID",
  "label": "Validate M2M Token",
  "description": "Execute a BuildShip workflow from another workflow within your current workspace",
  "inputs": {
    "type": "object",
    "required": ["token", "allowed_scopes"],
    "properties": {
      "token": {
        "type": "string",
        "title": "token",
        "description": "",
        "default": "",
        "pattern": "",
        "buildship": {
          "index": 0,
          "sensitive": true,
          "defaultExpressionType": "",
          "placeholder": ""
        }
      },
      "allowed_scopes": {
        "type": "array",
        "title": "allowed_scopes",
        "description": "",
        "pattern": "",
        "buildship": {
          "index": 1,
          "sensitive": false,
          "defaultExpressionType": "",
          "placeholder": ""
        }
      }
    }
  },
  "output": {
    "type": "object",
    "buildship": {},
    "properties": {
      "output": {
        "title": "Output",
        "buildship": {
          "index": 0
        }
      }
    }
  }
}
```

### ⚠️ MANDATORY Fields - ALL MUST BE PRESENT

**❌ Missing ANY of these fields will cause validation errors!**

1. **`type`**: Always `"call-workflow"` (string)
2. **`id`**: UUID of this node (string)
3. **`workflowId`**: UUID of the target workflow to execute (string) - ⚠️ THIS IS CRITICAL
4. **`label`**: Descriptive label (string)
5. **`description`**: Description of what this node does (string)
6. **`inputs`**: COMPLETE object with:
   - `type`: "object"
   - `required`: Array of required parameter names
   - `properties`: Object with EACH input parameter having:
     - `type`: Parameter type (string, array, object, etc.)
     - `title`: Parameter title
     - `description`: Parameter description (can be empty string "")
     - `buildship`: Object with:
       - `index`: Number (parameter order: 0, 1, 2, ...)
       - `sensitive`: Boolean (true for tokens/secrets, false otherwise)
       - `defaultExpressionType`: String (usually empty "")
       - `placeholder`: String (usually empty "")
7. **`output`**: COMPLETE object with:
   - `type`: "object"
   - `buildship`: Empty object {}
   - `properties`: Object with:
     - `output`: Object with:
       - `title`: "Output"
       - `buildship`: Object with `index`: 0

### Common Mistakes (These Will Fail Validation)

**❌ WRONG - Simplified Format (Missing Required Fields):**
```json
{
  "type": "call-workflow",
  "id": "node-uuid",
  "workflowId": "target-uuid",
  "inputs": {
    "properties": {
      "token": {"type": "string"}
    }
  }
}
```
**Error:** Missing `buildship` metadata, missing `output`, missing `label`, missing `description`

**❌ WRONG - Missing workflowId:**
```json
{
  "type": "call-workflow",
  "id": "node-uuid",
  "label": "My Node"
}
```
**Error:** `workflowId` is MANDATORY - this tells BuildShip which workflow to call

**❌ WRONG - Incomplete inputs:**
```json
{
  "inputs": {
    "properties": {
      "token": {
        "type": "string"
        // Missing: buildship metadata, title, description
      }
    }
    // Missing: type, required
  }
}
```
**Error:** Each input parameter MUST have complete buildship metadata

---

## Critical: Call-Workflow Configuration in schema.json

### MANDATORY: _$bsAwait_ Property

**⚠️ ALL call-workflow nodes MUST include `_$bsAwait_` property in schema.json**

```json
{
  "nodeValues": {
    "call-workflow-node-id": {
      "_$bsAwait_": true,  // ✅ REQUIRED - controls synchronous execution
      "input-param-1": {...},
      "input-param-2": {...}
    }
  }
}
```

**Why This is Critical:**
- ❌ Without `_$bsAwait_`, the workflow may not wait for the called workflow to complete
- ❌ This causes race conditions and undefined behavior
- ✅ Always set to `true` for workflows that need to return data
- ✅ Required for ALL call-workflow nodes (no exceptions)

**Example - M2M Token Validation:**
```json
{
  "validate-m2m-token-node-id": {
    "_$bsAwait_": true,  // ✅ Wait for validation to complete
    "token": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization",
      "hasErrors": false,
      "type": "javascript"
    },
    "allowed_scopes": [
      {
        "_$expression_": "\"users:read\"",
        "hasErrors": false,
        "type": "javascript"
      }
    ]
  }
}
```

**Example - Extract Headers:**
```json
{
  "extract-headers-node-id": {
    "_$bsAwait_": true,  // ✅ Wait for extraction to complete
    "headers": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Common Reusable Workflows

### Standard Utility Workflows (your-org/your-api-repo)

| Workflow Name | Workflow ID | Purpose |
|---------------|-------------|---------|
| **Validate M2M Token** | `YOUR_VALIDATE_TOKEN_WF_ID` | Validates machine-to-machine tokens |
| **Extract Headers** | `YOUR_EXTRACT_HEADERS_WF_ID` | Extracts client_id and trace info from headers |
| **Request M2M Token** | `YOUR_REQUEST_TOKEN_WF_ID` | Fetches M2M access tokens with caching |
| **Get User Status** | `YOUR_USER_STATUS_WF_ID` | Retrieves whether an account is active |
| **Get App Config** | `YOUR_APP_CONFIG_WF_ID` | Fetches app configuration |

---

## Example: Validate M2M Token Pattern (COMPLETE FORMAT)

### nodes.json (⚠️ COPY THIS EXACT FORMAT)
**CRITICAL: This is the COMPLETE, WORKING format for call-workflow nodes**

```json
{
  "type": "call-workflow",
  "id": "f783d50c-6d05-4107-8b0f-89f6ea39f119",
  "workflowId": "YOUR_VALIDATE_TOKEN_WF_ID",
  "label": "Validate M2M Token",
  "description": "Execute a BuildShip workflow from another workflow within your current workspace",
  "inputs": {
    "type": "object",
    "required": ["token", "allowed_scopes"],
    "properties": {
      "token": {
        "type": "string",
        "title": "token",
        "description": "",
        "default": "",
        "pattern": "",
        "buildship": {
          "index": 0,
          "sensitive": true,
          "defaultExpressionType": "",
          "placeholder": ""
        }
      },
      "allowed_scopes": {
        "type": "array",
        "title": "allowed_scopes",
        "description": "",
        "pattern": "",
        "buildship": {
          "index": 1,
          "sensitive": false,
          "defaultExpressionType": "",
          "placeholder": ""
        }
      }
    }
  },
  "output": {
    "type": "object",
    "buildship": {},
    "properties": {
      "output": {
        "title": "Output",
        "buildship": {
          "index": 0
        }
      }
    }
  }
}
```

**What Changed from Simplified Version:**
- ✅ Added `type: "object"` to inputs and output
- ✅ Added complete `buildship` metadata with all fields (index, sensitive, defaultExpressionType, placeholder)
- ✅ Added `title`, `description`, `default`, `pattern` to each input property
- ✅ Added `title` to output property
- ✅ Added empty `buildship: {}` object to output root
- ⚠️ **These fields are MANDATORY - validation will fail without them!**

### schema.json - Passing Inputs
```json
{
  "nodeValues": {
    "f783d50c-6d05-4107-8b0f-89f6ea39f119": {
      "_$bsAwait_": true,  // ✅ REQUIRED
      "token": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization",
        "hasErrors": false,
        "type": "javascript"
      },
      "allowed_scopes": [
        {
          "_$expression_": "\"read:accounts\"",
          "hasErrors": false,
          "type": "javascript"
        },
        {
          "_$expression_": "\"write:accounts\"",
          "hasErrors": false,
          "type": "javascript"
        }
      ]
    }
  }
}
```

**Key Requirements:**
- ✅ `_$bsAwait_: true` - MANDATORY for synchronous execution
- ✅ token - Access from `ctx.root.inputs.request.headers.authorization` (note the `request` level)
- ✅ allowed_scopes - Array of expression objects (NOT single expression with array)

---

## Accessing Call-Workflow Outputs

### ⚠️ CRITICAL: Call-workflow outputs are accessed DIRECTLY (NOT wrapped in .output)

**Call-workflow nodes return properties directly at the root level, NOT inside an "output" object.**

### ❌ WRONG Pattern
```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.output.is_valid_token",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### ✅ CORRECT Pattern
```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.is_valid_token",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Common Call-Workflow Outputs

**M2M Token Validation** (`validate-m2m-token`):
- `.is_valid_token` (boolean) - Whether token is valid
- `.access_token` (string) - The validated M2M token
- `.error` (string) - Error message if validation failed

**Extract Headers** (`extract-headers`):
- `.client_id` (string) - Extracted client ID
- `.trace` (object) - Trace information (x-trace-id, x-staff, x-app)

**Get User Status** (`get-user-status`):
- `.account_status` (string) - whether the account is active, paused, or closed
- `.plan_rank` (number) - plan tier

### Example: Check Token Validity
```json
{
  "branch-node-id": {
    "condition": {
      "_$expression_": "ctx?.[\"root\"]?.[\"f783d50c-6d05-4107-8b0f-89f6ea39f119\"]?.is_valid_token",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Example: Access M2M Token
```json
{
  "api-call-node": {
    "authorization": {
      "_$expression_": "\"Bearer \" + ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.access_token",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Example: Using _$keys_ for Simple Properties
```json
{
  "script-node": {
    "client_id": {
      "_$keys_": ["extract-headers-node-id", "client_id"],
      "type": "path"
    }
  }
}
```

### ❌ Common Mistakes

**Mistake 1: Using .output wrapper**
```json
// ❌ WRONG
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.output.is_valid_token"
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.output.access_token"

// ✅ CORRECT
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.is_valid_token"
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.access_token"
```

**Mistake 2: Using .output with _$keys_**
```json
// ❌ WRONG
{
  "_$keys_": ["validate-m2m-node", "output", "access_token"],
  "type": "path"
}

// ✅ CORRECT
{
  "_$keys_": ["validate-m2m-node", "access_token"],
  "type": "path"
}
```

---

## Array Input Parameters (Critical for M2M Validation)

### MANDATORY: allowed_scopes Format

**When a call-workflow expects an array parameter (like `allowed_scopes`), use an array of expression objects:**

### ❌ WRONG - Single expression with array
```json
{
  "validate-m2m-node": {
    "allowed_scopes": {
      "_$expression_": "[\"users:read\"]",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### ✅ CORRECT - Array of expression objects
```json
{
  "validate-m2m-node": {
    "allowed_scopes": [
      {
        "_$expression_": "\"users:read\"",
        "hasErrors": false,
        "type": "javascript"
      }
    ]
  }
}
```

### Multiple Scopes Example
```json
{
  "validate-m2m-node": {
    "allowed_scopes": [
      {
        "_$expression_": "\"users:read\"",
        "hasErrors": false,
        "type": "javascript"
      },
      {
        "_$expression_": "\"users:write\"",
        "hasErrors": false,
        "type": "javascript"
      }
    ]
  }
}
```

**Why This Format:**
- ✅ Each scope is a separate expression object
- ✅ Allows BuildShip to properly validate and process each scope
- ❌ A single expression with an array string doesn't work
- ❌ BuildShip expects structured data, not serialized arrays

---

## Common Workflow Integration Pattern

### Standard Flow Structure (10-Step Complete Pattern)
```
1. Main Workflow (API Endpoint)
   ├─ Step 1: Check Authorization Header Exists
   ├─ Step 2: Validate M2M Token (call-workflow: YOUR_VALIDATE_TOKEN_WF_ID)
   ├─ Step 3: Branch: Is Valid Token?
   │  ├─ NO → Error Response Generator → Output (401)
   │  └─ YES → Continue
   ├─ Step 4: Check x-client-id Header Exists
   ├─ Step 5: Branch: Has Client ID?
   │  ├─ NO → Error Response Generator → Output (401)
   │  └─ YES → Continue
   ├─ Step 6: Extract Headers (call-workflow: YOUR_EXTRACT_HEADERS_WF_ID)
   ├─ Step 7: Set Client ID Variable (set-variable node)
   ├─ Step 8: Branch: Client ID Not Null?
   │  ├─ NO → Error Response Generator → Output (401)
   │  └─ YES → Continue to Business Logic
   ├─ Step 9: Business Logic (API calls, data processing)
   └─ Step 10: Return Response
```

### Example: Multi-Workflow Integration
```json
[
  {
    "id": "validate-token-001",
    "type": "call-workflow",
    "label": "Validate M2M Token",
    "workflowId": "YOUR_VALIDATE_TOKEN_WF_ID"
  },
  {
    "id": "branch-auth-002",
    "type": "branch",
    "condition": true,
    "then": [
      {
        "id": "extract-headers-003",
        "type": "call-workflow",
        "label": "Extract Headers",
        "workflowId": "YOUR_EXTRACT_HEADERS_WF_ID"
      },
      {
        "id": "get-user-status-004",
        "type": "call-workflow",
        "label": "Get User Status",
        "workflowId": "YOUR_USER_STATUS_WF_ID"
      },
      {
        "id": "output-success-005",
        "type": "output"
      }
    ],
    "else": [
      {
        "id": "error-unauthorized-006",
        "type": "script",
        "label": "Format 401 Error"
      },
      {
        "id": "output-error-007",
        "type": "output"
      }
    ]
  }
]
```

---

## Nested Workflow Calls Pattern

### Example: update-profile Workflow
```
Main Workflow (PUT /profile)
  ├─ Validate M2M Token (call-workflow: YOUR_VALIDATE_TOKEN_WF_ID)
  │  └─ Output: is_valid_token, status, data
  ├─ Extract Headers (call-workflow: YOUR_EXTRACT_HEADERS_WF_ID)
  │  └─ Output: client_id, trace
  ├─ Get User Status (call-workflow: YOUR_USER_STATUS_WF_ID)
  │  └─ Output: data.account_status
  ├─ Parallel Execution (get M2M tokens for downstream service)
  │  └─ Request M2M Token (call-workflow: YOUR_REQUEST_TOKEN_WF_ID)
  │     └─ Output: access_token
  └─ Update Profile (custom HTTP call with token from parallel)
```

### Accessing Nested Workflow Outputs
```json
{
  "account_active": {
    "_$expression_": "ctx?.[\"root\"]?.[\"get-user-status-node\"]?.data?.account_status === 'active'",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## ⚠️ VALIDATION CHECKLIST - Call-Workflow Nodes

**Before committing ANY workflow with call-workflow nodes, verify ALL of these:**

### nodes.json Validation (MANDATORY):
- [ ] **`type`** field is present and equals `"call-workflow"`
- [ ] **`id`** field is present and is a valid UUID
- [ ] **`workflowId`** field is present and is a valid UUID (⚠️ CRITICAL - most common error!)
- [ ] **`label`** field is present and is a descriptive string
- [ ] **`description`** field is present (can be empty string "")
- [ ] **`inputs`** object is present and complete:
  - [ ] Has `type: "object"`
  - [ ] Has `required` array with required parameter names
  - [ ] Has `properties` object with ALL input parameters
  - [ ] **Each property** in `properties` has:
    - [ ] `type` field (string, array, object, etc.)
    - [ ] `title` field (matches property name)
    - [ ] `description` field (can be empty "")
    - [ ] `buildship` object with:
      - [ ] `index` number (0, 1, 2, ...)
      - [ ] `sensitive` boolean
      - [ ] `defaultExpressionType` string (usually "")
      - [ ] `placeholder` string (usually "")
- [ ] **`output`** object is present and complete:
  - [ ] Has `type: "object"`
  - [ ] Has `buildship: {}` (empty object)
  - [ ] Has `properties` object
  - [ ] Has `properties.output` object with:
    - [ ] `title: "Output"`
    - [ ] `buildship.index: 0`

### schema.json Validation (MANDATORY):
- [ ] Call-workflow node configuration in `nodeValues` has `_$bsAwait_: true`
- [ ] Input parameters use correct format:
  - [ ] Simple values: `_$expression_` or `_$keys_`
  - [ ] Array parameters: Array of expression objects (NOT single expression)
- [ ] All expressions have `hasErrors: false` and `type: "javascript"`

### Common Validation Errors:
| Error Message | Missing Field | Fix |
|---------------|---------------|-----|
| "Call workflow node requires a workflow ID" | `workflowId` in nodes.json | Add `"workflowId": "UUID-HERE"` |
| "Invalid input" | Complete `inputs` object | Add full inputs with buildship metadata |
| "Invalid output" | Complete `output` object | Add full output with buildship metadata |
| "Missing required input: token" | Input parameter in schema.json | Add parameter to `nodeValues` |
| "Workflow execution timed out" | Missing `_$bsAwait_: true` | Add to schema.json nodeValues |

### Quick Validation Command:
```bash
# Check if call-workflow nodes have workflowId
grep -A 2 '"type": "call-workflow"' workflows/*/nodes.json | grep -c "workflowId"

# Should return same number as call-workflow nodes count
grep -c '"type": "call-workflow"' workflows/*/nodes.json
```

### Pre-Commit Checklist:
1. [ ] Run `validate_buildship_directory` on workflow
2. [ ] Manually verify `workflowId` is present in each call-workflow node
3. [ ] Verify `_$bsAwait_: true` is in schema.json for each call-workflow node
4. [ ] Test workflow deployment in BuildShip
5. [ ] Check call-workflow outputs are accessed correctly (direct, no `.output` wrapper)

---

## Best Practices

### ✅ DO:
1. **Reuse common workflows** - Use call-workflow for authentication, validation, token generation
2. **Document workflow IDs** - Maintain a registry of reusable workflow IDs (see Common Reusable Workflows table)
3. **Mark sensitive inputs** - Set `buildship.sensitive: true` for tokens, secrets
4. **Handle errors** - Always branch on call-workflow outputs to handle failures
5. **Use descriptive labels** - Make workflow purpose clear in the label field
6. **Follow the 10-step pattern** - For protected endpoints, use the complete authentication flow
7. **Parallelize token requests** - When multiple M2M tokens are needed, fetch them in parallel

### ❌ DON'T:
1. **Don't duplicate logic** - If functionality exists in another workflow, call it
2. **Don't hardcode workflow IDs** - Reference them from a central location or document them
3. **Don't assume success** - Always validate call-workflow outputs before proceeding
4. **Don't create deep nesting** - Keep workflow call chains shallow (max 3-4 levels)
5. **Don't skip header validation** - Always check for required headers (authorization, x-client-id)
6. **Don't bypass token validation** - Even internal endpoints should validate tokens

---

## Troubleshooting

### Error: "Workflow not found"
**Cause**: Invalid `workflowId` or workflow doesn't exist  
**Fix**: Verify the workflow ID exists and is deployed

### Error: "Missing required input"
**Cause**: Required input parameter not provided  
**Fix**: Ensure all required inputs are defined in schema.json nodeValues

### Error: "Circular workflow dependency"
**Cause**: Workflow A calls Workflow B which calls Workflow A  
**Fix**: Refactor to remove circular dependencies

---

## Summary
- Use `call-workflow` type for workflow integration
- Always specify `workflowId` and proper `inputs`/`output` schemas
- Access outputs via `ctx?.[\"root\"]?.[\"node-id\"]?.property`
- Reuse common utility workflows (token validation, header extraction, etc.)
- Document and centralize workflow ID references
