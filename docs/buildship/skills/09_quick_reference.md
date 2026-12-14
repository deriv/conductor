
## Quick Reference

### UUID Format Quick Reference

**When to Use UUIDs:**
- ✅ ALL trigger IDs in `triggers.json`
- ✅ ALL node IDs in `nodes.json` (output, script, branch, etc.)
- ✅ ALL references in `schema.json` `nodeValues`
- ✅ ALL keys in `meta.json` `nodeIdToLabel`

**UUID Format:**
- **Pattern:** `xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx`
- **Example:** `a1b2c3d4-e5f6-7890-abcd-ef1234567890`
- **Length:** 36 characters (32 hex digits + 4 hyphens)

**How to Generate:**
```bash
# Mac/Linux
uuidgen

# PowerShell (Windows)
[guid]::NewGuid()

# JavaScript/Node.js
crypto.randomUUID()

# Python
import uuid; print(uuid.uuid4())

# Online tool
https://www.uuidgenerator.net/
```

**❌ NEVER Use:**
- Simple strings: `"node-001"`, `"trigger-id"`, `"output-node"`
- Sequential numbering: `"node-1"`, `"node-2"`, `"node-3"`
- Descriptive names: `"validate-input"`, `"format-response"`, `"return-output"`

**Why UUIDs are Required:**
- BuildShip's internal systems expect UUID format for node identification
- Non-UUID IDs cause deployment failures ("Something went wrong" errors)
- The UI won't recognize workflows with non-UUID node IDs
- UUID ensures global uniqueness across all workflows

---

### Format Decision Tree (nodes.json)

```
Are you creating the workflow in BuildShip UI?
├─ YES → Use Inline Object Arrays (UI Default)
│         - Flat array of node objects
│         - Branch then/else contain arrays of node objects
│         - Most common format
│         - Example: {"id": "branch", "then": [{"id": "node1", ...}], "else": [...]}
│
└─ NO → Creating manually or migrating?
    │
    ├─ Simple workflow (linear, single branch)?
    │   → Use String Reference Format
    │      - Flat array of node objects
    │      - Branch then/else are string node IDs
    │      - Example: {"id": "branch", "then": "node-id", "else": "other-id"}
    │
    └─ Complex workflow (multiple nested branches)?
        → Use Path-Based Format (Advanced)
           - Nodes wrapped in {"node": {...}, "path": [...]}
           - Branch then/else are empty arrays []
           - Path indicates node position
           - Example: {"node": {"id": "branch", "then": [], "else": []}, "path": [1]}
```

### Node Types Quick Reference

| Type | Purpose | Folder Required | Key Properties |
|------|---------|-----------------|----------------|
| `script` | Custom logic | ✅ YES | `id`, `type`, `label` |
| `branch` | Conditional logic | ❌ NO | `id`, `type`, `condition`, `then`, `else` |
| `output` | Return response | ❌ NO | `id`, `type`, `label` |
| `set-variable` | Set workflow variable | ❌ NO | `id`, `type`, `inputs` |
| `call-workflow` | Execute sub-workflow | ❌ NO | `id`, `type`, `workflowId` |
| `parallel` | Parallel execution | ❌ NO | `id`, `type`, `paths` |
| `loop` | Iterate collection | ❌ NO | `id`, `type`, `nodes` |
| `http` | HTTP request | ❌ NO | `id`, `type`, `config` |

### Context Access Quick Reference

| Use Case | Format | Type |
|----------|--------|------|
| Trigger input | `{"_$keys_": ["inputs", "query", "param"], "type": "path"}` | `"path"` |
| Node output | `{"_$keys_": ["node-id", "property"], "type": "path"}` | `"path"` |
| Workflow state | `{"_$keys_": ["state", "variable"], "type": "path"}` | `"path"` |
| Branch condition | `{"_$conditions_": [...], "type": "condition"}` | `"condition"` |
| Complex logic | `{"_$expression_": "...", "type": "javascript"}` | `"javascript"` |

### Type Fields Quick Reference

| Purpose | Type Value | Used With |
|---------|------------|-----------|
| Branch conditions | `"condition"` | `_$conditions_` array |
| Context access | `"path"` | `_$keys_` array |
| String values | `"text"` | `value` property |
| Numbers | `"number"` | `value` property |
| Booleans | `"boolean"` | `value` property |
| Objects/Arrays | `"json"` | `value` property |
| Complex expressions | `"javascript"` | `_$expression_` |

### Operator Quick Reference (Branch Conditions)

| Operator | Description | Example |
|----------|-------------|---------|
| `==` | Equals | `status == "active"` |
| `!=` | Not equals | `type != "guest"` |
| `>` | Greater than | `count > 10` |
| `<` | Less than | `quantity < 1` |
| `>=` | Greater than or equal | `score >= 100` |
| `<=` | Less than or equal | `quantity <= 50` |
| `contains` | String contains | `email contains "@example.com"` |
| `startsWith` | String starts with | `name startsWith "Admin"` |
| `endsWith` | String ends with | `file endsWith ".pdf"` |

