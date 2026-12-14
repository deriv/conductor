# SKILL 23: REST API Trigger Input Structure

## Overview
This skill covers the **CORRECT pattern** for accessing REST API trigger inputs (query parameters, headers, body, path params) in BuildShip workflows.

---

## ⚠️ CRITICAL: Direct Access Pattern (NO "request" wrapper)

**The REST API trigger exposes input data DIRECTLY at `ctx.root.inputs`, NOT through a "request" wrapper.**

### **Correct Access Patterns:**

```javascript
// ✅ CORRECT - Direct access
ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization
ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id
ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]?.email
ctx?.[\"root\"]?.[\"inputs\"]?.[\"params\"]?.id
```

### **WRONG Patterns (DO NOT USE):**

```javascript
// ❌ WRONG - Has "request" wrapper (doesn't exist!)
ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers.authorization
ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].query.user_id
ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].body.email
```

**Why "request" level is WRONG:**
- BuildShip REST API triggers expose data directly
- There is NO "request" intermediate object
- Accessing `ctx.root.inputs.request.query` returns `undefined`
- This causes runtime errors: "Cannot read property 'query' of undefined"

---

## Complete Trigger Input Structure

The REST API trigger (`http-v2`) exposes these properties directly under `ctx.root.inputs`:

```
ctx.root.inputs
├── headers     (object) - HTTP headers
├── query       (object) - URL query parameters
├── body        (object) - Request body (POST/PUT)
├── params      (object) - Path parameters (/users/:id)
└── requestPath (string) - Full request path
```

---

## Correct Access Patterns by Input Type

### **1. Query Parameters**

**Access pattern:**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
  "hasErrors": false,
  "type": "javascript"
}
```

**Example - Accessing multiple query parameters:**
```json
{
  "user_id": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
    "hasErrors": false,
    "type": "javascript"
  },
  "client_id": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.client_id",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

### **2. Headers**

**Access pattern:**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization",
  "hasErrors": false,
  "type": "javascript"
}
```

**Example - Accessing authorization header:**
```json
{
  "token": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

### **3. Request Body (POST/PUT)**

**Access pattern:**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]",
  "hasErrors": false,
  "type": "javascript"
}
```

**Example - Accessing body fields:**
```json
{
  "email": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]?.email",
    "hasErrors": false,
    "type": "javascript"
  },
  "full_body": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

### **4. Path Parameters**

**Access pattern:**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"params\"]?.user_id",
  "hasErrors": false,
  "type": "javascript"
}
```

**Example - For route `/users/:user_id/profile`:**
```json
{
  "user_id": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"params\"]?.user_id",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## ❌ Common Mistakes

### **Mistake 1: Using "request" wrapper**

```json
// ❌ WRONG - "request" wrapper doesn't exist
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].query?.user_id"
}

// ✅ CORRECT - Direct access
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id"
}
```

**Error this causes:** `TypeError: Cannot read property 'query' of undefined`

---

### **Mistake 2: Using `_$keys_` for trigger inputs**

```json
// ❌ WRONG - _$keys_ doesn't work for trigger inputs
{
  "_$keys_": ["inputs", "query", "user_id"],
  "type": "path"
}

// ✅ CORRECT - Use _$expression_ for trigger inputs
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
  "hasErrors": false,
  "type": "javascript"
}
```

**Why:** Trigger inputs require dynamic access with optional chaining, which `_$keys_` doesn't support correctly.

---

### **Mistake 3: Forgetting optional chaining**

```json
// ❌ WRONG - Missing optional chaining (?.)
{
  "_$expression_": "ctx[\"root\"][\"inputs\"][\"query\"].user_id"
}

// ✅ CORRECT - Has optional chaining throughout
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id"
}
```

**Why:** Without `?.`, the expression throws errors if any intermediate value is undefined.

---

### **Mistake 4: Accessing by trigger UUID**

```json
// ❌ WRONG - Trying to access by trigger node ID
{
  "_$expression_": "ctx?.[\"root\"]?.[\"trigger-uuid\"]?.query?.user_id"
}

// ✅ CORRECT - Use "inputs" directly
{
  "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id"
}
```

**Why:** Trigger data is always at `ctx.root.inputs`, not under the trigger node ID.

---

## Quick Reference Table

| Input Type | Correct Pattern | Common Mistake |
|------------|----------------|----------------|
| **Query param** | `ctx?.["root"]?.["inputs"]?.["query"]?.user_id` | Adding "request" level |
| **Header** | `ctx?.["root"]?.["inputs"]?.["headers"].authorization` | Adding "request" level |
| **Body** | `ctx?.["root"]?.["inputs"]?.["body"]?.email` | Adding "request" level |
| **Path param** | `ctx?.["root"]?.["inputs"]?.["params"]?.id` | Adding "request" level |
| **Full body** | `ctx?.["root"]?.["inputs"]?.["body"]` | Accessing by trigger UUID |

---

## Complete Working Example

### **Workflow: M2M Validation with Query Parameters**

**Endpoint:** `GET /validate-user?user_id=123&client_id=456`

**schema.json (nodeValues):**
```json
{
  "validate-m2m-token-node-uuid": {
    "_$bsAwait_": true,
    "token": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization",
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
  },
  "check-user-id-node-uuid": {
    "user_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
      "hasErrors": false,
      "type": "javascript"
    },
    "client_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.client_id",
      "hasErrors": false,
      "type": "javascript"
    }
  },
  "branch-validation-uuid": {
    "condition": {
      "_$expression_": "ctx?.[\"root\"]?.[\"validate-m2m-token-node-uuid\"]?.is_valid_token === true",
      "hasErrors": false,
      "type": "javascript"
    }
  },
  "format-response-node-uuid": {
    "user_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
      "hasErrors": false,
      "type": "javascript"
    },
    "timestamp": {
      "_$expression_": "new Date().toISOString()",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Key points:**
- ✅ Authorization header: `ctx.root.inputs.headers.authorization` (direct)
- ✅ Query parameters: `ctx.root.inputs.query.user_id` (direct)
- ✅ NO "request" wrapper anywhere
- ✅ All use `_$expression_` with optional chaining
- ✅ All have `hasErrors: false` and `type: "javascript"`

---

## Integration with Other Skills

| Skill | Relationship |
|-------|-------------|
| **Skill 24** | Workflow inputs.json - Defines the input schema that enables this access |
| **Skill 01** | Critical Rules - Section 7 covers context access patterns |
| **Skill 11** | Call-Workflow - Shows how to pass trigger inputs to called workflows |
| **Skill 12** | M2M Authentication - Uses trigger inputs for token validation |

---

## Troubleshooting

### **Error: "Cannot read property 'query' of undefined"**

**Cause:** Using `ctx.root.inputs.request.query` (wrong - has "request" wrapper)

**Fix:**
```json
// ❌ Remove "request" level
"ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].query?.user_id"

// ✅ Use direct access
"ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id"
```

---

### **Error: "Authorization header not accessible"**

**Cause 1:** Using `ctx.root.inputs.request.headers` (wrong - has "request" wrapper)

**Fix:**
```json
// ❌ Remove "request" level
"ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers.authorization"

// ✅ Use direct access
"ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization"
```

**Cause 2:** Missing `headers` in workflow inputs.json (see Skill 24)

**Fix:** Add headers to `workflows/your-workflow/inputs.json`:
```json
{
  "properties": {
    "headers": {
      "type": "object",
      "title": "headers",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 0,
        "sensitive": true
      }
    }
  }
}
```

---

### **Error: "Query parameters returning undefined"**

**Cause 1:** Using `ctx.root.inputs.request.query` (wrong - has "request" wrapper)

**Fix:** Use `ctx.root.inputs.query` (direct access)

**Cause 2:** Missing `query` in workflow inputs.json (see Skill 24)

**Fix:** Add query to `workflows/your-workflow/inputs.json`:
```json
{
  "properties": {
    "query": {
      "type": "object",
      "title": "query",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 2,
        "sensitive": false
      }
    }
  }
}
```

---

## Best Practices

### ✅ DO:
1. **Use direct access** - `ctx.root.inputs.headers`, `ctx.root.inputs.query`
2. **Use optional chaining** - `?.` throughout the expression
3. **Use `_$expression_`** - For all trigger input access (NOT `_$keys_`)
4. **Include metadata** - `hasErrors: false` and `type: "javascript"`
5. **Reference existing workflows** - Check working workflows in your project for correct patterns

### ❌ DON'T:
1. **Don't add "request" level** - It doesn't exist in BuildShip triggers
2. **Don't use `_$keys_`** - Doesn't work correctly for trigger inputs
3. **Don't access by trigger UUID** - Always use `ctx.root.inputs`
4. **Don't forget optional chaining** - Causes runtime errors
5. **Don't skip inputs.json** - Must define headers/query in workflow inputs.json (Skill 24)

---

## Summary

**Trigger Input Access:**
- ✅ Direct access: `ctx.root.inputs.headers`, `ctx.root.inputs.query`, `ctx.root.inputs.body`, `ctx.root.inputs.params`
- ❌ NO "request" wrapper: `ctx.root.inputs.request.*` is WRONG
- ✅ Use `_$expression_` with optional chaining throughout
- ✅ Must define input categories in workflow inputs.json (Skill 24)

**Common Pattern:**
```json
{
  "parameter_name": {
    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"INPUT_TYPE\"]?.parameter_name",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

**Where INPUT_TYPE is:** `headers`, `query`, `body`, or `params` (NOT `request.headers`, `request.query`, etc.)
