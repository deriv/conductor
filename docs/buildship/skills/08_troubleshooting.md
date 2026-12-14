## Troubleshooting

### Common Deployment Errors & Solutions

#### Error: "Something went wrong" (Cryptic Error)

**Cause:** Using non-UUID format for node or trigger IDs.

**Symptoms:**
- Deployment fails with vague "Something went wrong" message
- Workflow doesn't appear in BuildShip UI
- No specific error details provided

**Solution:**
```json
// ❌ WRONG: Simple string IDs
{"id": "trigger-001", "type": "http-v2"}
{"id": "output-node", "type": "output"}
{"id": "validate-input", "type": "script"}

// ✅ CORRECT: UUID format
{"id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890", "type": "http-v2"}
{"id": "b2c3d4e5-f6g7-8901-bcde-fg2345678901", "type": "output"}
{"id": "c3d4e5f6-g7h8-9012-cdef-gh3456789012", "type": "script"}
```

**Generate UUIDs:**
```bash
# Mac/Linux
uuidgen

# PowerShell
[guid]::NewGuid()

# Online
https://www.uuidgenerator.net/
```

#### Error: "Trigger fails to initialize" or "Invalid trigger configuration"

**Cause:** Incomplete `triggers.json` missing required fields.

**Missing Fields Checklist:**
- ❌ Missing `_libRef` object
- ❌ Missing `meta` object
- ❌ Missing `response` object with complete structure
- ❌ Missing `defaultValues` object
- ❌ Missing `dependencies` object
- ❌ Incomplete `data.properties.headers` (missing authorization, origin, x-cloud-trace-context)
- ❌ Missing `config.sections` or `config.structure` arrays

**Solution:** Copy entire `triggers.json` from `reference-workflow-qbkg` and only change:
1. `id` (to your UUID)
2. `config.properties.path.default` (your endpoint)
3. `config.properties.method.default` (GET/POST/etc)

#### Error: "Deployment failed" or "Query parameters not accessible in script nodes"

**Cause:** Incorrect format for accessing query parameters in script nodes.

**Symptoms:**
- Deployment fails with trigger state errors
- Workflow doesn't execute properly
- Query parameters are undefined in script nodes
- Script nodes receive empty or null values

**Common Mistakes:**
```json
// ❌ WRONG: Using trigger UUID with _$keys_
"email": {
  "_$keys_": ["trigger-uuid", "query", "email"],
  "type": "path"
}

// ❌ WRONG: Using "inputs" with _$keys_
"email": {
  "_$keys_": ["inputs", "query", "email"],
  "type": "path"
}

// ❌ WRONG: Missing _$expression_ wrapper
"email": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email"

// ❌ WRONG: Shorthand format
"email": "{}query?.email"
```

**Solution:**
```json
// ✅ CORRECT: Use _$expression_ format
{
  "script-node-uuid": {
    "email": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]?.email\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Verification Steps:**
1. ✅ Check that query parameter access uses `ctx?.[\"root\"]?.[\"inputs\"]?.[\"query\"]`
2. ✅ Verify `_$expression_` wrapper is present (not `_$keys_`)
3. ✅ Confirm `hasErrors: false` is included
4. ✅ Confirm `type: "javascript"` is set
5. ✅ Check for the newline and spaces after the expression

#### Error: "Script node missing required files"

**Cause:** Incomplete script node folder structure or missing files.

**Missing Files Checklist:**
- ❌ Missing `config.json`
- ❌ Missing `inputs.json`
- ❌ Missing `output.json`
- ❌ Missing `main.ts`
- ❌ `config.json` missing required fields (id, label, meta, dependencies)

**Solution:**
1. Create folder: `nodes/script-node-uuid/`
2. Add all required files with correct structure
3. Ensure `config.json` has complete structure (see Pattern 10 example)
4. Ensure `main.ts` uses proper type annotations (NodeInputs, NodeScriptOptions, NodeOutput)

**Verify config.json structure:**
```json
{
  "dependencies": {},        // ✅ Required (can be empty)
  "description": "...",      // ✅ Required
  "id": "node-uuid",         // ✅ Required (match node UUID)
  "label": "Node Name",      // ✅ Required
  "meta": {                  // ✅ Required
    "description": "...",
    "id": "node-uuid",
    "name": "Node Name"
  },
  "type": "script"           // ✅ Required
}
```

#### Error: "Branch condition not evaluating correctly"

**Cause:** Using incorrect condition structure format.

**Symptoms:**
- Branch always takes one path regardless of condition
- Workflow doesn't branch as expected
- Condition appears to be ignored

**Wrong Format:**
```json
{
  "_$conditions_": [{
    "_$and_": [{
      "_$path_": {"_$keys_": ["node", "valid"], "type": "path"},
      "_$op_": "==",
      "_$target_": {"type": "boolean", "value": true}
    }]
  }]
}
```

**Correct Format:**
```json
{
  "_$conditions_": [{
    "comparisonOperator": "===",
    "firstOperand": {"_$keys_": ["node", "valid"]},
    "secondOperand": "true"
  }],
  "_$expression_": " ",
  "hasErrors": false,
  "type": "condition"
}
```

**Solution Steps:**
1. Replace `_$and_` array with direct condition object
2. Use `comparisonOperator` instead of `_$op_`
3. Use `firstOperand` instead of `_$path_`
4. Use `secondOperand` as string instead of `_$target_` object
5. Add `_$expression_: " "` (space string)
6. Add `hasErrors: false`
7. Add `type: "condition"`

**Supported Comparison Operators:**
- `===` (strict equals)
- `!==` (strict not equals)
- `>` (greater than)
- `<` (less than)
- `>=` (greater than or equal)
- `<=` (less than or equal)

#### Error: "Workflow appears broken in UI" or "Nodes not connecting"

**Cause:** ID mismatch between files (different UUIDs used in different files).

**Check These ID Matches:**
- Trigger ID in `triggers.json` = Trigger ID in `schema.json` `nodeValues`
- Node ID in `nodes.json` = Node ID in `schema.json` `nodeValues`
- IDs in `meta.json` `nodeIdToLabel` = Actual node IDs in other files

**Solution:**
```json
// triggers.json
{"id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890", ...}

// schema.json nodeValues
{
  "a1b2c3d4-e5f6-7890-abcd-ef1234567890": {  // ✅ Same UUID
    "config.method": "GET",
    ...
  }
}

// meta.json
{
  "nodeIdToLabel": {
    "a1b2c3d4-e5f6-7890-abcd-ef1234567890": "rest-api-call-xxxx"  // ✅ Same UUID
  }
}
```

#### Error: "node.then?.map is not a function"

**Cause:** Branch node has incorrect `then`/`else` structure for chosen format.

**Solution:**
```json
// ❌ WRONG: Path-Based format with strings
{"then": "node-id", "else": "node-id"}

// ✅ CORRECT: Path-Based format
{"then": [], "else": []}

// ✅ CORRECT: String Reference format
{"then": "node-id", "else": "node-id"}
```

#### Error: "Orphaned node detected"

**Cause:** Node exists but is not connected to any execution path.

**Solution:**
1. Add the node to a branch path
2. Remove the node if it's not needed
3. Connect it to the workflow graph with proper path

#### Error: "Invalid workflow graph"

**Cause:** Workflow structure doesn't form a valid directed acyclic graph (DAG).

**Solution:**
1. Ensure trigger is at the root
2. Verify all nodes are reachable from trigger
3. Check that all branches lead to output nodes
4. Remove circular references

#### Error: "Missing required field: description"

**Cause:** `schema.json` is missing the `description` field.

**Solution:**
```json
{
  "description": "",  // ✅ Add this field (can be empty string)
  "variables": {...},
  "nodeValues": {...}
}
```

#### Error: "Variables object cannot be empty"

**Cause:** `schema.json` has empty `variables` object.

**Solution:**
```json
{
  "variables": {  // ✅ Populate with workflow variables
    "_$bsCacheMaxAge_": {"type": "number", "value": 0},
    "_$bsStatusCode_": {"type": "number", "value": 200},
    "output": {"type": "json", "value": "null"}
  }
}
```

#### Error: "Invalid context path"

**Cause:** Incorrect syntax for context access in `schema.json`.

**Solution - Option 1 (Structured Format):**
```json
{
  "_$keys_": ["node-id", "property"],
  "type": "path"
}
```

**Solution - Option 2 (JavaScript Expression):**
```json
{
  "_$expression_": "ctx?.[\"root\"]?.[\"node-id\"]?.property",
  "hasErrors": false,
  "type": "javascript"
}
```

**Common mistakes:**
- Missing optional chaining `?.`
- Incorrect quote escaping (use `\"` for quotes inside strings)
- Missing square bracket notation `[\"root\"]`

#### Error: "Branch condition validation failed"

**Cause:** Incorrect syntax or structure for branch conditions.

**Solution - Option 1 (Structured Format):**
```json
{
  "condition": {
    "_$conditions_": [{
      "_$and_": [{
        "_$path_": {"_$keys_": ["node", "valid"], "type": "path"},
        "_$op_": "==",
        "_$target_": {"type": "boolean", "value": true}
      }]
    }],
    "type": "condition"
  }
}
```

**Solution - Option 2 (JavaScript Expression):**
```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"node\"]?.valid === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

#### Error: "Node folder not found"

**Cause:** Script node is defined in `nodes.json` but folder is missing in `nodes/` directory.

**Solution:**
1. Create folder: `nodes/script-node-id/`
2. Add required files: `config.json`, `inputs.json`, `output.json`, `main.ts`

#### Error: "Invalid node type"

**Cause:** Using unsupported node type in `nodes.json`.

**Solution:** Use only valid types:
- `output`, `set-variable`, `call-workflow`, `http`, `loop`, `while-loop`, `switch`, `legacy-switch`, `script`, `branch`, `repeat`, `parallel`

#### Error: Various deployment failures (no specific error message)

**Cause:** Creating minimal/simplified workflow structure instead of using complete reference structure.

**Wrong Approach:**
> "Let me create a minimal workflow with just the essentials to keep it simple"

This will fail because BuildShip expects complete structure with all required fields.

**Correct Approach:**
> "Let me copy `reference-workflow-qbkg` and only change the specific fields I need (IDs, paths, names)"

**What to Copy:**
- ✅ Complete `triggers.json` with ALL objects (meta, response, defaultValues, dependencies)
- ✅ Complete `data.properties.headers` with ALL header properties
- ✅ Complete `config` with properties, sections, structure arrays
- ✅ Complete `response` with all status code options

**What to Change:**
- Only `id` fields (to your UUIDs)
- Only `config.properties.path.default` (your endpoint)
- Only `config.properties.method.default` (GET/POST/etc)
- Only workflow `name` and `description`

#### Error: Missing header properties in trigger

**Cause:** Incomplete `data.properties.headers` in `triggers.json`.

**Required headers (from reference):**
```json
{
  "data": {
    "properties": {
      "headers": {
        "properties": {
          "authorization": { /* Required */ },
          "origin": { /* Required */ },
          "x-cloud-trace-context": { /* Required */ }
          // ... other headers from reference
        }
      }
    }
  }
}
```

**Solution:** Copy complete `headers` structure from `reference-workflow-qbkg`.

### Debugging Tips

**Check workflow structure:**
1. Validate all files exist in correct locations
2. Verify `nodes.json` uses consistent format
3. Ensure all nodes are reachable from trigger
4. Check that branch nodes follow format rules

**Validate schema.json:**
1. Confirm `description` field exists
2. Verify `variables` object is populated
3. Check `runtimeVersion` is `"v3"`
4. Verify consistent approach (JavaScript Expressions OR Structured Format)
5. If using JavaScript approach, confirm `hasErrors: false` is included

**Test incrementally:**
1. Start with simple workflow (no branches)
2. Add complexity gradually
3. Test after each change
4. Validate before deployment

**Use validation tools:**
```bash
validate_buildship_directory --directory workflow-name-ID/
```

