## Standard Patterns & Examples

### Pattern 1: Simple GET Endpoint (No Branch)

**nodes.json:**
```json
[
  {"id": "fetch-data", "type": "script", "label": "Fetch Data"},
  {"id": "output", "type": "output", "label": "Output"}
]
```

**schema.json nodeValues:**
```json
{
  "fetch-data": {
    "param": {
      "_$keys_": ["inputs", "query", "param"],
      "type": "path"
    }
  },
  "output": {
    "_$bsStatusCode_": "200",
    "output": {
      "_$keys_": ["fetch-data", "result"],
      "type": "path"
    }
  }
}
```

### Pattern 2: Workflow with Branch (Inline Object Array - CORRECTED)

**nodes.json:**
```json
[
  {
    "id": "validate-uuid",
    "type": "script",
    "label": "Validate Input"
  },
  {
    "id": "branch-uuid",
    "type": "branch",
    "label": "Check Valid",
    "condition": true,
    "description": "Check if validation passed",
    "then": [
      {
        "id": "success-output-uuid",
        "type": "output",
        "label": "Success Output"
      }
    ],
    "else": [
      {
        "id": "error-output-uuid",
        "type": "output",
        "label": "Error Output"
      }
    ]
  }
]
```

**schema.json nodeValues:**
```json
{
  "validate-uuid": {
    "input": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.param\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  },
  "branch-uuid": {
    "condition": {
      "_$conditions_": [
        {
          "comparisonOperator": "===",
          "firstOperand": {
            "_$keys_": ["validate-uuid", "valid"]
          },
          "secondOperand": "true"
        }
      ],
      "_$expression_": " ",
      "hasErrors": false,
      "type": "condition"
    }
  },
  "success-output-uuid": {
    "_$bsCacheMaxAge_": 0,
    "_$bsStatusCode_": "200",
    "output": {
      "_$expression_": "ctx?.[\"root\"]?.[\"validate-uuid\"]",
      "hasErrors": false,
      "type": "javascript"
    }
  },
  "error-output-uuid": {
    "_$bsCacheMaxAge_": 0,
    "_$bsStatusCode_": "400",
    "output": {
      "_$expression_": "{\n  \"errors\": [{\n    \"status\": 400,\n    \"code\": \"BadRequest\",\n    \"message\": ctx?.[\"root\"]?.[\"validate-uuid\"]?.error\n  }]\n}",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Key Success Factors:**
- ✅ Branch condition uses `comparisonOperator`, `firstOperand`, `secondOperand`
- ✅ Branch condition includes `_$expression_: " "` and `hasErrors: false`
- ✅ Query parameter accessed with `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]`
- ✅ Nodes inside branches accessed directly via `ctx.root['node-id']` (not through branch path)
- ✅ All IDs use UUID format

### Pattern 3: Workflow with Branch (Path-Based)

**nodes.json:**
```json
[
  {
    "node": {"id": "validate", "type": "script", "label": "Validate Input"},
    "path": [0]
  },
  {
    "node": {
      "id": "branch",
      "type": "branch",
      "label": "Check Valid",
      "condition": true,
      "then": [],
      "else": []
    },
    "path": [1]
  },
  {
    "node": {"id": "format-success", "type": "script", "label": "Format Success"},
    "path": [1, "then", 0]
  },
  {
    "node": {"id": "output-success", "type": "output", "label": "Output"},
    "path": [1, "then", 1]
  },
  {
    "node": {"id": "format-error", "type": "script", "label": "Format Error"},
    "path": [1, "else", 0]
  },
  {
    "node": {"id": "output-error", "type": "output", "label": "Output"},
    "path": [1, "else", 1]
  }
]
```

### Pattern 4: Set Variable Node

**In nodes.json:**
```json
{
  "id": "set-user-id",
  "type": "set-variable",
  "label": "Set User ID",
  "inputs": {
    "properties": {
      "name": {
        "buildship": {"index": 0},
        "description": "The name of the variable",
        "title": "Name",
        "type": "string"
      },
      "value": {
        "buildship": {"index": 1},
        "description": "The value to set the variable to",
        "title": "Value",
        "type": "string"
      }
    },
    "required": ["name", "value"],
    "type": "object"
  }
}
```

**In schema.json nodeValues:**
```json
{
  "set-user-id": {
    "name": "user_id",
    "value": {
      "_$keys_": ["inputs", "query", "user_id"],
      "type": "path"
    }
  }
}
```

### Pattern 5: Parallel Execution

**nodes.json:**
```json
{
  "id": "parallel-node",
  "type": "parallel",
  "label": "Parallel Execution",
  "paths": [
    [
      {"id": "fetch-user", "type": "script", "label": "Fetch User"},
      {"id": "process-user", "type": "script", "label": "Process User"}
    ],
    [
      {"id": "fetch-orders", "type": "script", "label": "Fetch Orders"},
      {"id": "process-orders", "type": "script", "label": "Process Orders"}
    ]
  ]
}
```

### Pattern 6: Loop Node

**nodes.json:**
```json
{
  "id": "loop-node",
  "type": "loop",
  "label": "Process Items",
  "nodes": [
    {"id": "process-item", "type": "script", "label": "Process Item"},
    {"id": "validate-item", "type": "script", "label": "Validate Item"}
  ]
}
```

**schema.json nodeValues:**
```json
{
  "loop-node": {
    "collection": {
      "_$keys_": ["fetch-data", "items"],
      "type": "path"
    }
  }
}
```

### Pattern 7: Standardized Error Response

**Error Formatter Node (main.ts):**
```typescript
export default async function formatError({
  status_code,
  error_code,
  message
}: {
  status_code: number;
  error_code: string;
  message: string;
}) {
        return { 
    status_code,
    message,
    error: {
      errors: [{
        status: status_code,
        code: error_code,
        message: message
      }]
    }
  };
}
```

### Pattern 8: Execute Workflow (Call Another Workflow)

**nodes.json:**
```json
{
  "id": "call-workflow",
  "type": "call-workflow",
  "label": "Call Sub-Workflow",
  "workflowId": "sub-workflow-id"
}
```

**schema.json nodeValues:**
```json
{
  "call-workflow": {
    "input-param": {
      "_$keys_": ["previous-node", "output"],
      "type": "path"
    }
  }
}
```

### Pattern 9: Library Nodes (Reusable Nodes from BuildShip Library)

**When to use:** Leverage pre-built nodes from BuildShip's public or private library instead of creating custom script nodes.

**Custom Script Node (in nodes.json):**
```json
{
  "id": "custom-node-id",
  "type": "script",
  "label": "Custom Node"
}
```

**Library Node (in nodes.json):**
```json
{
  "_libRef": {
    "buildHash": "hash-value",
    "integrity": "v3:integrity-hash",
    "isDirty": false,
    "libNodeRefId": "@buildship-ecj697/node-name",
    "libType": "private",
    "version": "1.0.0"
  },
  "id": "library-node-id",
  "type": "script",
  "label": "Library Node Label"
}
```

**Key Points:**
- Library nodes include `_libRef` metadata
- `libType` can be `"public"` (BuildShip official) or `"private"` (your organization)
- Library nodes do NOT need folders in `nodes/` directory
- The implementation is handled by BuildShip based on `libNodeRefId`
- Custom script nodes ALWAYS need folders with `config.json`, `inputs.json`, `output.json`, `main.ts`

**In Branch (Inline Object Array):**
```json
{
  "id": "branch-id",
  "type": "branch",
  "then": [
    {
      "_libRef": {
        "integrity": "v3:abc123...",
        "libNodeRefId": "@buildship/format-response",
        "libType": "public",
        "version": "2.0.1"
      },
      "id": "format-node-id",
      "type": "script",
      "label": "Format Response"
    }
  ],
  "else": []
}
```

### Pattern 10: Complete Working Example - GET Endpoint with Email Validation

**✅ PROVEN TO WORK - This is a tested, deployable workflow**

**Endpoint:** `GET /user-profile?email=<email>`

**Flow:**
1. REST API Trigger receives email query parameter
2. Validate Email script node validates the email
3. Output node returns validation result

#### File Structure
```
user-profile-lookup-a1w2/
├── inputs.json
├── output.json
├── meta.json
├── schema.json
├── triggers.json
├── nodes.json
└── nodes/
    └── 9c0d1e2f-3456-7890-abcd-ef1234567890/
        ├── config.json
        ├── inputs.json
        ├── output.json
        └── main.ts
```

#### nodes.json
```json
[
  {
    "id": "9c0d1e2f-3456-7890-abcd-ef1234567890",
    "type": "script",
    "label": "Validate Email"
  },
  {
    "id": "8b9c0d1e-2f34-5678-90ab-cdef12345678",
    "label": "Flow Output",
    "type": "output"
  }
]
```

#### schema.json (key sections)
```json
{
  "description": "",
  "env": {},
  "id": "user-profile-lookup",
  "name": "user-profile-lookup",
  "nodeValues": {
    "7a8b9c0d-1e2f-3456-7890-abcdef123456": {
      "config.method": "GET",
      "config.path": "/user-profile",
      "config.requestContentType": "application/json",
      "outputs.body": {"_$keys_": ["output"]},
      "outputs.cacheMaxAge": {"_$keys_": ["state", "_$bsCacheMaxAge_"]},
      "outputs.status": {"_$keys_": ["state", "_$bsStatusCode_"]}
    },
    "9c0d1e2f-3456-7890-abcd-ef1234567890": {
      "email": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",
        "hasErrors": false,
        "type": "javascript"
      }
    },
    "8b9c0d1e-2f34-5678-90ab-cdef12345678": {
      "_$bsCacheMaxAge_": 0,
      "_$bsStatusCode_": "200",
      "output": {
        "_$keys_": ["9c0d1e2f-3456-7890-abcd-ef1234567890"],
        "type": "path"
      }
    }
  },
  "runtimeVersion": "v3",
  "variables": {
    "_$bsCacheMaxAge_": {
      "buildship": {"index": 0},
      "default": 0,
      "title": "Flow Output Cache Time",
      "type": "number"
    },
    "_$bsStatusCode_": {
      "buildship": {"index": 0},
      "title": "Flow Output Status Code",
      "type": "string"
    },
    "output": {
      "buildship": {},
      "type": "object"
    }
  }
}
```

#### nodes/9c0d1e2f-3456-7890-abcd-ef1234567890/config.json
```json
{
  "dependencies": {},
  "description": "Validates email parameter format and presence",
  "id": "9c0d1e2f-3456-7890-abcd-ef1234567890",
  "label": "Validate Email",
  "meta": {
    "description": "Validates email parameter format and presence",
    "id": "9c0d1e2f-3456-7890-abcd-ef1234567890",
    "name": "Validate Email"
  },
  "type": "script"
}
```

#### nodes/9c0d1e2f-3456-7890-abcd-ef1234567890/main.ts
```typescript
export default async function validateEmail(
  { email }: NodeInputs,
  {
    logging,
    env,
    getBuildShipFile,
  }: NodeScriptOptions,
): NodeOutput {
  
  logging.log("Validating email:", email);

  if (!email || email.trim() === '') {
    return {
      valid: false,
      email: '',
      error: 'Email parameter is required'
    };
  }

  const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  
  if (!emailRegex.test(email)) {
    return {
      valid: false,
      email: email,
      error: 'Invalid email format'
    };
  }

  const sanitizedEmail = email.trim().toLowerCase();

  return {
    valid: true,
    email: sanitizedEmail,
    error: ''
  };
}
```

**Key Success Factors:**
- ✅ Query parameter uses `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email` with `_$expression_`
- ✅ config.json includes all required fields (id, label, meta, dependencies)
- ✅ main.ts uses proper type annotations (NodeInputs, NodeScriptOptions, NodeOutput)
- ✅ Uses `logging.log()` instead of `console.log()`
- ✅ Output node accesses script node using `_$keys_`
- ✅ All IDs are in UUID format

---

## 🎯 CRITICAL: Pattern Matching in Existing Workflows

**MANDATORY: When adding nodes to existing workflows, ALWAYS match existing patterns**

### Why Pattern Matching is Critical

When modifying an existing workflow, you MUST analyze and match the data access patterns already in use. Mixing patterns causes:
- ❌ Data access inconsistencies
- ❌ Confusing workflow logic
- ❌ Maintenance difficulties
- ❌ Potential runtime errors

### Step 1: Analyze Existing Data Access Patterns

**Before adding a new node, identify how existing nodes access data:**

1. **Read ALL existing script nodes' `schema.json` configurations**
2. **Identify the data source pattern used:**
   - Query parameters: `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.param`
   - Body parameters: `ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]?.field`
   - Node outputs: `_$keys_: ["node-id", "property"]`
   - Mixed patterns: Document which nodes use which

3. **Use the SAME pattern for your new node when accessing the SAME data source**

### Example: Adding Node to Existing Workflow

**❌ WRONG - Mixing patterns:**
```json
// First node uses query params
"node-1": {
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",
    "hasErrors": false,
    "type": "javascript"
  }
}

// New node uses node output (INCONSISTENT!)
"node-2": {
  "email": {
    "_$keys_": ["node-1", "email"],  // ❌ Different pattern for same data source!
    "type": "path"
  }
}
```

**✅ CORRECT - Consistent patterns:**
```json
// First node uses query params
"node-1": {
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",
    "hasErrors": false,
    "type": "javascript"
  }
}

// New node uses SAME pattern
"node-2": {
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",  // ✅ Same pattern!
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### When to Use Each Pattern

| Scenario | Pattern to Use | Example |
|----------|----------------|---------|
| Multiple nodes need same query param | Query param access | Both nodes get `email` from `query?.email` |
| Node transforms data for next node | Node output access | Node B gets transformed data from Node A |
| Node validates then passes through | Query param access | Both nodes access original query param |
| Node enriches data | Both patterns | Get original from query, get enrichment from previous node |

### Decision Tree for New Nodes

```
Does the new node need:
├─ The ORIGINAL input data (query/body)?
│   → Use query/body parameter access (same as first node)
│   → Example: Both validation and processing need original email
│
└─ TRANSFORMED data from previous node?
    → Use node output access (_$keys_)
    → Example: Node formats data, next node uses formatted version
```

### Step 2: Pattern Consistency Rules

**Rule 1: Same Source = Same Pattern**
- If multiple nodes need the same query parameter, ALL must use query param access
- If multiple nodes need output from Node A, ALL must use node output access

**Rule 2: Different Source = Different Pattern**
- Node getting query param uses `_$expression_` with `ctx.root.inputs`
- Node getting previous node's output uses `_$keys_` with node ID

**Rule 3: When Uncertain, Ask**
- Don't assume the data flow
- Ask: "Should this node get data from query parameters (like node X) or from the previous node's output?"
- Wait for clarification before implementing

### Common Workflow Patterns

**Pattern A: Sequential Validation & Processing (Same Source)**
```
Trigger (query.email)
  ↓
Validate Email (gets email from query.email)
  ↓
Branch (checks validation result)
  ├─ then → Fetch Profile (gets email from query.email)  ✅ NOT from Validate Email output
  └─ else → Error Output
```

**Pattern B: Transformation Pipeline (Node Outputs)**
```
Trigger (query.data)
  ↓
Parse Data (gets data from query.data)
  ↓
Transform Data (gets parsed data from Parse Data node)  ✅ Uses node output
  ↓
Format Output (gets transformed data from Transform Data node)  ✅ Uses node output
```

**Pattern C: Mixed Pattern (Both Sources)**
```
Trigger (query.email)
  ↓
Validate Email (gets email from query.email)
  ↓
Fetch Profile (gets email from query.email AND validation status from Validate Email node)
  ✅ Uses both patterns appropriately
```

---

## 📋 Pre-Implementation Checklist (Modifying Existing Workflows)

**Before writing ANY code when adding to an existing workflow, complete this checklist:**

**Workflow Analysis:**
- [ ] Read ALL existing script nodes' `schema.json` configurations
- [ ] Identify the data access pattern used by each node
- [ ] Document patterns in comments:
  - [ ] Query parameters? (`ctx.root.inputs.query`)
  - [ ] Body parameters? (`ctx.root.inputs.body`)
  - [ ] Node outputs? (`_$keys_: ["node-id", "property"]`)
  - [ ] Mixed patterns? (document which nodes use which)

**New Node Planning:**
- [ ] Determine what data the new node needs:
  - [ ] Original input data (query/body) → Use same pattern as first node
  - [ ] Transformed data from previous node → Use node output pattern
  - [ ] Both → Use both patterns appropriately
- [ ] Verify the chosen pattern matches existing usage for the same data source
- [ ] If uncertain, ask user: "Should this node get data from query parameters (like the first node) or from the previous node's output?"

**Pre-Commit Verification:**
- [ ] All nodes accessing the same data source use the same pattern
- [ ] No mixing of patterns for the same data source
- [ ] Pattern choice is documented in comments
- [ ] User confirmed the data flow if there was any ambiguity

---

## Context Access Patterns

### When to Use Each Format

| Source | Destination | Format | Example |
|--------|-------------|--------|---------|
| **Trigger → Script Node** | Query params | `_$expression_` | `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.param\n  ` |
| **Trigger → Script Node** | Body fields | `_$expression_` | `ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]?.field\n  ` |
| **Trigger → Script Node** | Headers | `_$expression_` | `ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"]?.header\n  ` |
| **Script Node → Script Node** | Node output | `_$keys_` | `["node-uuid", "property"]` |
| **Script Node → Output Node** | Entire output | `_$keys_` | `["node-uuid"]` |
| **Any → Any** | State variable | `_$keys_` | `["state", "variable_name"]` |

### Pattern Selection Rules (CRITICAL FOR CONSISTENCY)

**Rule 1: Consistency Within Workflow**
- If existing nodes use `_$expression_` for query params, new nodes MUST use the same
- If existing nodes use `_$keys_` for node outputs, new nodes MUST use the same
- **NEVER** mix patterns for accessing the SAME data source

**Rule 2: Source-Based Selection**
- **Original Request Data (query/body/headers):** ALWAYS use `_$expression_` with `ctx.root.inputs`
- **Node Output Data:** ALWAYS use `_$keys_` with node ID
- **Workflow State:** ALWAYS use `_$keys_` with `["state", "variable"]`

**Rule 3: When in Doubt**
1. Check how the FIRST script node accesses data
2. Use the SAME pattern for the same data source
3. If still unclear, ask the user before implementing
4. Document your understanding and get confirmation

### ✅ CORRECT: Accessing Trigger Query Parameters

**For query parameters from REST API trigger:**
```json
{
  "script-node-uuid": {
    "input-param": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.param_name\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Requirements:**
- ✅ Must use `_$expression_` (NOT `_$keys_`)
- ✅ Must include `"hasErrors": false`
- ✅ Must include `"type": "javascript"`
- ✅ Include newline and spaces after expression

### ✅ CORRECT: Accessing Node Outputs

**For accessing outputs from other nodes:**
```json
{
  "next-node-uuid": {
    "input-param": {
      "_$keys_": ["previous-node-uuid", "output_property"],
      "type": "path"
    }
  }
}
```

**For entire node output:**
```json
{
  "output-node-uuid": {
    "output": {
      "_$keys_": ["script-node-uuid"],
      "type": "path"
    }
  }
}
```

### ✅ CORRECT: Accessing Workflow State

```json
{
  "_$keys_": ["state", "_$bsStatusCode_"],
  "type": "path"
}
```

### ⚠️ ADVANCED: Using `_$expression_` for Complex Logic

**Complex transformations:**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"node-id\"]?.property?.toString()",
  "hasErrors": false,
  "type": "javascript"
}
```

**Building complex objects:**
```json
{
  "_$expression_": "{\n  \"errors\": [{\n    \"status\": ctx?.[\"root\"]?.[\"format-error\"]?.status_code,\n    \"code\": \"ErrorCode\",\n    \"message\": ctx?.[\"root\"]?.[\"format-error\"]?.message\n  }]\n}",
  "hasErrors": false,
  "type": "javascript"
}
```

**When to use `_$expression_`:**
- ✅ Accessing trigger query/body/headers (REQUIRED)
- ✅ Complex transformations or calculations
- ✅ Building nested objects dynamically
- ✅ Type conversions (e.g., `.toString()`)
- ✅ Conditional logic within expressions

**When to use `_$keys_`:**
- ✅ Simple node-to-node property access
- ✅ Direct value passing between nodes
- ✅ Accessing workflow state variables
- ✅ Accessing entire node outputs

**When NOT to use either (use structured format instead):**
- ❌ Branch conditions (use `_$conditions_` for type-safe conditions)

---

## ⚠️ Common Mistakes When Modifying Existing Workflows

### Mistake 1: Assuming Data Flow = Data Access

**Wrong Assumption:** "Node B comes after Node A, so Node B should get data from Node A"

**Reality:** Nodes in the same branch often access the SAME source (query params), not each other's outputs.

**Example of Correct Flow:**
```
Trigger (query.email)
  ↓
Validate Email (gets email from query.email)
  ↓
Branch (checks validation result)
  ├─ then → Fetch Profile (gets email from query.email)  ✅ NOT from Validate Email output
  │          ↓
  │        Success Output
  └─ else → Error Output
```

**Why This is Correct:**
- Validate Email checks if email is valid → returns `{valid: true/false, error: "..."}`
- Fetch Profile needs the ORIGINAL email address, not the validation result
- Both nodes access `query.email` independently
- Only the Branch node accesses Validate Email's output to check validity

**Wrong Implementation:**
```json
{
  "fetch-profile-node": {
    "email": {
      "_$keys_": ["validate-email-node", "email"],  // ❌ Wrong!
      "type": "path"
    }
  }
}
```

**Correct Implementation:**
```json
{
  "fetch-profile-node": {
    "email": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",  // ✅ Correct!
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Mistake 2: Not Analyzing Existing Patterns

**Wrong Approach:** "I'll use the pattern from the best practices guide"

**Why It's Wrong:**
- Different workflows may use different patterns
- Mixing patterns in one workflow causes inconsistency
- The best practice is to match the existing workflow's pattern

**Right Approach:**
1. Read the existing workflow's `schema.json`
2. Identify what pattern is being used
3. Match that pattern for consistency
4. Ask user if the pattern seems unusual or unclear

**Example:**
```bash
# Step 1: Analyze existing workflow
$ cat schema.json | grep -A 10 "first-node-uuid"

# Observe: Uses _$expression_ for query params
"first-node-uuid": {
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  "
  }
}

# Step 2: Match this pattern for new node
"new-node-uuid": {
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  "  // ✅ Same pattern
  }
}
```

### Mistake 3: Overcomplicating Data Access

**Wrong:** Adding intermediate nodes just to pass data between nodes

**Example of Overcomplication:**
```
Trigger (query.email)
  ↓
Store Email Node (saves query.email to variable)  // ❌ Unnecessary!
  ↓
Validate Email (gets email from Store Email Node)  // ❌ Unnecessary indirection!
  ↓
Fetch Profile (gets email from Store Email Node)  // ❌ Unnecessary indirection!
```

**Right:** Multiple nodes accessing the same query parameter directly

**Simplified Correct Flow:**
```
Trigger (query.email)
  ↓
Validate Email (gets email directly from query.email)  // ✅ Direct access
  ↓
Fetch Profile (gets email directly from query.email)  // ✅ Direct access
```

**Why Direct Access is Better:**
- Fewer nodes to maintain
- Clearer data flow
- Less chance of errors
- Better performance

### Mistake 4: Not Asking When Uncertain

**Wrong Behavior:**
- Making assumptions about data flow
- Implementing based on guesses
- Not clarifying ambiguous requirements

**Right Behavior:**
- Ask clarifying questions BEFORE implementing
- Confirm understanding with user
- Document assumptions and get approval

**Good Questions to Ask:**
- "Should this node get email from query parameters (like the Validate Email node does)?"
- "Should this node use the output from the previous node?"
- "I see the existing nodes access data using pattern X. Should I follow the same pattern?"
- "The workflow has mixed patterns - which one should I use for this new node?"

**Example Interaction:**
```
User: "Add a Fetch Profile node after the Validate Email node"

❌ Bad Response: *implements immediately using node output pattern*

✅ Good Response: 
"I see the Validate Email node gets the email from query parameters. 
Should the new Fetch Profile node also get the email from query parameters 
(like Validate Email does), or should it get the email from the Validate 
Email node's output? The Validate Email node returns {valid: true/false, 
error: '...'}, so if you want the original email, I should access query 
parameters directly."
```

### Mistake 5: Ignoring Validation Node Output Structure

**Wrong Assumption:** "Validation nodes pass through the input data"

**Reality:** Validation nodes typically return validation results, NOT the original data

**Common Validation Output Structure:**
```json
{
  "valid": true,
  "email": "sanitized@email.com",  // May be transformed
  "error": ""
}
```

**Key Questions:**
- Does the next node need the ORIGINAL input?
  → Access query parameters directly
- Does the next node need the SANITIZED/TRANSFORMED input?
  → Access validation node's output
- Does the next node need to know IF validation passed?
  → Access validation node's `valid` field

**Example:**
```json
{
  "branch-node": {
    "condition": {
      "_$conditions_": [{
        "comparisonOperator": "===",
        "firstOperand": {"_$keys_": ["validate-node", "valid"]},  // ✅ Get validation result
        "secondOperand": "true"
      }]
    }
  },
  "fetch-profile-node": {
    "email": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  "  // ✅ Get original email
    }
  }
}
```

### Quick Reference: When to Access What

| Node Needs | Access Pattern | Example |
|------------|----------------|---------|
| Original query param | `ctx.root.inputs.query.param` | Multiple nodes need original email |
| Validation result | `_$keys_: ["validate-node", "valid"]` | Branch checking if valid |
| Sanitized data | `_$keys_: ["validate-node", "sanitizedField"]` | Using cleaned/transformed data |
| Transformed data | `_$keys_: ["transform-node", "result"]` | Output of data transformation |
| Previous calculation | `_$keys_: ["calc-node", "result"]` | Result of computation |

