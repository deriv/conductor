# SKILL 24: Workflow inputs.json Format

## Overview
This skill covers the **CORRECT format** for workflow-level `inputs.json` file, which defines the input schema for REST API workflows including query parameters, headers, body, and path parameters.

---

## ⚠️ CRITICAL: Workflow-Level vs Node-Level inputs.json

**There are TWO different `inputs.json` files:**

1. **Workflow-level** (`workflows/workflow-name/inputs.json`)
   - Defines what the REST API endpoint accepts
   - Configures query parameters, headers, body structure
   - This is what this skill covers

2. **Node-level** (`workflows/workflow-name/nodes/node-name/inputs.json`)
   - Defines what a specific script node accepts
   - Different format (covered in Skill 04)

**This skill is ONLY about workflow-level inputs.json!**

---

## Standard Format for REST API Workflows

### Complete Working Example

**Typical REST API workflow (e.g. `get-profile`, `get-user-status`):**

```json
{
  "type": "object",
  "required": [],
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
    },
    "query": {
      "type": "object",
      "title": "query",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 2,
        "sensitive": true
      }
    }
  }
}
```

### Key Points:

1. **Root Level:**
   - `type: "object"` (MANDATORY)
   - `required: []` (usually empty array)
   - `properties: {...}` (defines input categories)

2. **Properties Object:**
   - `headers` - For HTTP headers (authorization, x-client-id, etc.)
   - `query` - For URL query parameters (client_id, user_id, etc.)
   - `body` - For POST/PUT request body (optional)
   - `params` - For path parameters (optional)

3. **Each Property:**
   - `type: "object"`
   - `title` - Property name as string
   - `default: {}` - Empty object default
   - `properties: {}` - **Usually empty** (BuildShip handles internally)
   - `buildship` object with:
     - `index` - Number (0, 1, 2, 3...)
     - `sensitive` - Boolean (true for headers, false for query usually)

---

## Alternative Format: With Request Wrapper

**Seen in some scaffolded workflows:**

```json
{
  "type": "object",
  "required": ["object"],
  "properties": {
    "request": {
      "type": "object",
      "title": "request",
      "properties": {},
      "buildship": {
        "index": 0
      }
    }
  }
}
```

### When to Use:
- ⚠️ **DEPRECATED** - This format with `request` wrapper is NOT standard
- Use the direct access format instead (headers, query, body, params directly under inputs)
- **RECOMMENDED** - Use Format 1 (direct access) for all new workflows

---

## 🚨 MANDATORY Fields (For Each Input Category)

For EACH property (headers, query, body, params):

1. ✅ `type`: "object" (MANDATORY)
2. ✅ `title`: Property name as string (MANDATORY)
3. ✅ `default`: {} (MANDATORY - empty object)
4. ✅ `properties`: {} (MANDATORY - usually empty)
5. ✅ `buildship`: Object with (MANDATORY):
   - `index`: Number (determines order)
   - `sensitive`: Boolean (true/false)

---

## Common Input Patterns

### Pattern 1: GET Endpoint with Query Parameters

**Endpoint:** `GET /user-profile?client_id=123&user_id=456`

**inputs.json:**
```json
{
  "type": "object",
  "required": [],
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
    },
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

**Accessing in schema.json:**
```json
{
  "node-uuid": {
    "client_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.client_id",
      "hasErrors": false,
      "type": "javascript"
    },
    "user_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.user_id",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

### Pattern 2: POST Endpoint with Body

**Endpoint:** `POST /create-user` with JSON body

**inputs.json:**
```json
{
  "type": "object",
  "required": [],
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
    },
    "body": {
      "type": "object",
      "title": "body",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 1,
        "sensitive": false
      }
    },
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

**Accessing in schema.json:**
```json
{
  "node-uuid": {
    "user_data": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]",
      "hasErrors": false,
      "type": "javascript"
    },
    "email": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]?.email",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

### Pattern 3: Endpoint with Path Parameters

**Endpoint:** `GET /users/:user_id/profile`

**inputs.json:**
```json
{
  "type": "object",
  "required": [],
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
    },
    "params": {
      "type": "object",
      "title": "params",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 1,
        "sensitive": false
      }
    },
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

**Accessing in schema.json:**
```json
{
  "node-uuid": {
    "user_id": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"params\"]?.user_id",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Index Values (Order Matters)

**Standard Order:**
```
0 = headers    (most important, comes first)
1 = body       (if POST/PUT)
1 = params     (if path parameters, alternative to body)
2 = query      (query string parameters)
```

**Why Index Matters:**
- Determines display order in BuildShip UI
- Should be consistent across workflows
- Headers should always be index 0

---

## Sensitive Flag Guidelines

| Input Type | sensitive Value | Reason |
|------------|----------------|---------|
| headers | `true` | Contains authorization tokens, API keys |
| query | `false` | Usually public data (IDs, filters) |
| body | `false` | Usually visible in logs/UI |
| params | `false` | Part of URL path |

**Exception:** If query/body contains sensitive data (passwords, tokens), set to `true`

---

## ❌ Common Mistakes

### Mistake 1: Missing buildship Metadata
```json
// ❌ WRONG - Missing buildship object
{
  "query": {
    "type": "object",
    "title": "query"
  }
}

// ✅ CORRECT - Has buildship metadata
{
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
```

### Mistake 2: Wrong Type
```json
// ❌ WRONG - Type is string
{
  "query": {
    "type": "string",
    ...
  }
}

// ✅ CORRECT - Type is object
{
  "query": {
    "type": "object",
    ...
  }
}
```

### Mistake 3: Trying to Define Specific Parameters
```json
// ❌ WRONG - Trying to define specific params in properties
{
  "query": {
    "type": "object",
    "properties": {
      "client_id": {"type": "string"},
      "user_id": {"type": "string"}
    }
  }
}

// ✅ CORRECT - Keep properties empty, access dynamically
{
  "query": {
    "type": "object",
    "properties": {},
    ...
  }
}
```

**Why:** BuildShip handles parameter extraction dynamically. You access them via `ctx.root.inputs.query?.param_name` regardless of what's in properties.

### Mistake 4: Missing default
```json
// ❌ WRONG - No default value
{
  "query": {
    "type": "object",
    "title": "query"
  }
}

// ✅ CORRECT - Has default empty object
{
  "query": {
    "type": "object",
    "title": "query",
    "default": {},
    ...
  }
}
```

---

## Complete Template (Copy-Paste Ready)

### For GET Endpoints:
```json
{
  "type": "object",
  "required": [],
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
    },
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

### For POST/PUT Endpoints:
```json
{
  "type": "object",
  "required": [],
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
    },
    "body": {
      "type": "object",
      "title": "body",
      "default": {},
      "properties": {},
      "buildship": {
        "index": 1,
        "sensitive": false
      }
    },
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

## Validation Checklist

Before committing workflow with inputs.json:

- [ ] File has `type: "object"` at root ✅
- [ ] File has `required: []` array at root ✅
- [ ] File has `properties` object at root ✅
- [ ] Each input category (headers, query, body, params) has:
  - [ ] `type: "object"` ✅
  - [ ] `title` matching property name ✅
  - [ ] `default: {}` ✅
  - [ ] `properties: {}` (empty) ✅
  - [ ] `buildship` object with `index` and `sensitive` ✅
- [ ] Index values are sequential (0, 1, 2, ...) ✅
- [ ] Headers has `sensitive: true` ✅
- [ ] File is valid JSON (no syntax errors) ✅

---

## How to Access These Inputs

**After defining inputs.json, access in schema.json:**

```json
{
  "some-node-uuid": {
    "authorization_header": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"].authorization",
      "hasErrors": false,
      "type": "javascript"
    },
    "client_id_query": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.client_id",
      "hasErrors": false,
      "type": "javascript"
    },
    "user_data_body": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"body\"]",
      "hasErrors": false,
      "type": "javascript"
    },
    "user_id_param": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"params\"]?.user_id",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Key Points:**
- ✅ Always use `ctx.root.inputs.*` format - NO "request" level (see Skill 23)
- ✅ Access is dynamic - doesn't need to be pre-defined in properties
- ✅ Use optional chaining (`?.`) throughout

---

## Integration with Other Skills

| Skill | Relationship |
|-------|-------------|
| **Skill 23** | REST API Trigger Inputs - Explains why `request` level is needed |
| **Skill 03** | File Format Reference - General file structure overview |
| **Skill 04** | Script Node Files - Different inputs.json format (node-level) |
| **Skill 01** | Critical Rules - Context access patterns |

---

## Best Practices

### ✅ DO:
1. **Copy from reference workflows** - Use known-working workflows as templates
2. **Keep properties empty** - BuildShip handles parameter extraction
3. **Use correct index order** - Headers: 0, Body/Params: 1, Query: 2
4. **Set headers as sensitive** - Protects authorization tokens
5. **Use consistent format** - Same structure across all workflows

### ❌ DON'T:
1. **Don't define specific parameters** - Keep properties: {} empty
2. **Don't forget buildship metadata** - Required for BuildShip UI
3. **Don't use wrong types** - Always use "object" type
4. **Don't skip default** - Always include default: {}
5. **Don't mix up index values** - Follow standard order

---

## Troubleshooting

### Error: "Cannot read property 'query' of undefined"
**Cause:** Using wrong access pattern or missing query in inputs.json  
**Fix:** Use `ctx.root.inputs.query` (NO "request" level - see Skill 23) and ensure query is defined in inputs.json

### Error: "Headers not accessible"
**Cause:** Missing `headers` property in inputs.json  
**Fix:** Add headers object with complete structure

### Error: "Query parameters not found"
**Cause:** Missing `query` property in inputs.json  
**Fix:** Add query object with complete structure

### Error: "Invalid inputs.json format"
**Cause:** Missing required fields (buildship, default, properties)  
**Fix:** Use complete template from this skill

---

## Summary

**Workflow-level inputs.json:**
- Defines REST API input structure (headers, query, body, params)
- Each input category needs: type, title, default, properties, buildship
- Properties should be empty ({}) - BuildShip handles extraction
- Access via `ctx.root.inputs.*` format - NO "request" level (see Skill 23)
- Copy complete template from this skill - don't construct manually

**Common Issues:**
- Missing buildship metadata → Use complete format
- Wrong type (string instead of object) → Always use "object"
- Trying to define specific params → Keep properties: {} empty
- Adding wrong "request" level → Use ctx.root.inputs.* directly

**Quick Fix:**
Copy the complete template from this skill based on your HTTP method (GET or POST/PUT) and customize only the index values if needed.
