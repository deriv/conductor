## Branch Condition Patterns

### ✅ CORRECT: Structured Conditions (Inline Object Array Format)

**Simple equality check:**
```json
{
  "condition": {
    "_$conditions_": [
      {
        "comparisonOperator": "===",
        "firstOperand": {
          "_$keys_": ["node-id", "valid"]
        },
        "secondOperand": "true"
      }
    ],
    "_$expression_": " ",
    "hasErrors": false,
    "type": "condition"
  }
}
```

**Key Requirements:**
- ✅ Use `comparisonOperator` (NOT `_$op_`)
- ✅ Use `firstOperand` with `_$keys_` array (NOT `_$path_`)
- ✅ Use `secondOperand` as string value (NOT object with type/value)
- ✅ Include `_$expression_: " "` (space string)
- ✅ Include `hasErrors: false`
- ✅ Include `type: "condition"`

**Supported comparison operators:**
- `===` - strict equals
- `!==` - strict not equals
- `>` - greater than
- `<` - less than
- `>=` - greater than or equal
- `<=` - less than or equal

**Multiple AND conditions:**
```json
{
  "condition": {
    "_$conditions_": [
      {
        "comparisonOperator": "===",
        "firstOperand": {
          "_$keys_": ["node-id", "status"]
        },
        "secondOperand": "active"
      },
      {
        "comparisonOperator": ">",
        "firstOperand": {
          "_$keys_": ["node-id", "count"]
        },
        "secondOperand": "0"
      }
    ],
    "_$expression_": " ",
    "hasErrors": false,
    "type": "condition"
  }
}
```

**❌ WRONG Format (DO NOT USE):**
```json
{
  "condition": {
    "_$conditions_": [{
      "_$and_": [{
        "_$path_": {"_$keys_": ["node-id", "valid"], "type": "path"},
        "_$op_": "==",
        "_$target_": {"type": "boolean", "value": true}
      }]
    }],
    "type": "condition"
  }
}
```

### 🔴 CRITICAL: Context Access for Nodes Inside Branches

**Nodes inside branches are accessed DIRECTLY via `ctx.root`, NOT through branch paths**

**✅ CORRECT - Direct Access:**
```json
{
  "output-node-id": {
    "output": {
      "_$expression_": "ctx?.[\"root\"]?.[\"validate-node-id\"]",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**❌ WRONG - Through Branch Path:**
```json
{
  "output-node-id": {
    "output": {
      "_$keys_": ["branch-id", "then", "node-id"],
      "type": "path"
    }
  }
}
```

**Important Note:** Even though nodes are nested inside branch `then`/`else` arrays in `nodes.json`, their outputs are accessible directly via `ctx.root['node-id']` in `schema.json`. The branch structure is for execution flow only, not for data access.

### ✅ ALSO VALID: JavaScript Expressions (Flexible Alternative)

**When to use:** For complex conditions, dynamic logic, or when structured format is too restrictive.

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"node-id\"]?.valid === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

**More complex example:**
```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"user\"]?.role === 'admin' && ctx?.[\"root\"]?.[\"user\"]?.active === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---
