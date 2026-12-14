---
name: "GoRules Business Rules Development"
description: "Use when creating decision tables, business rules, validation logic, and configuration management"
version: "2.3.0"
tool_type: "business-rules"
verified_against: "GoRules Documentation (October 2024)"
last_updated: "2025-12-22"
---

# GoRules Best Practices Guide

## Quick Reference

### Hit Policy Selection

| Hit Policy | Input Config | Returns | Use Case | Requirements |
|---|---|---|---|---|
| `collect` | Empty (`""`) | Array | Config tables (plans, add-ons) | Pair with filter, lowercase IDs |
| `first` | 2+ columns with selectors | Object/null | Decisions (risk, eligibility) | Stops at first match |

**Common Mistakes:**

| Wrong | Why It Fails | Correct |
|---|---|---|
| Single input with selector for config | Can't return all items | Empty input with collect |
| Collect without filter | Returns array not keyed object | Always pair with filter |
| Uppercase IDs (Plan001) | Inconsistent format | Lowercase (plan001) |
| First with empty input | Returns only first row | Use collect + filter |

### Passthrough Behavior

| Mode | Behavior | Default | Use When |
|---|---|---|---|
| **ON** | Merges input + output | Yes | Downstream needs original input |
| **OFF** | Output only | No | Performance critical, last node |

---

## Core Directives

### MUST Follow

**Architecture:**
* **Hit Policy:** Use `collect` with empty input for configs; `first` with 2+ inputs for logic.
* **Naming:** Use `snake_case` consistently.
    * Fields: `plan_code`, `quantity` (no abbreviations like `qty`).
    * Booleans: Prefix with `is_`, `has_`, `can_` (e.g., `is_eligible`).
    * Collections: Plural (e.g., `plans`).
* **Validation:** Wrap inputs in `try-catch` blocks and return safe defaults.
* **Timeouts:** Keep functions under **5000ms**.

**Testing Standards (Strict Runner)**
* **Exact Schema:** Expected output must match the graph output *exactly*. If the graph returns `{ a, b, c }` and you test for `\{ a \}`, it will **FAIL**.
* **No Undefined:** Use `null` or `""` for missing values. Never use `undefined`.
* **Error Matching:** Error strings in tests must match rule output character-for-character.

### NEVER Do
* **Duplicate Tables:** Use the Collection Pattern instead.
* **Hardcode Values:** Inside functions; pass them as parameters.
* **Ignore Config Registration:** Create a test file without adding it to `test-config.json`.

---

## Standard Patterns

### Pattern 1: Flexible Configuration (Lookup + List)

**Use:** Retrieving all or specific items from static tables.

**Config:**
- Hit Policy: `collect`
- Input Selector: `""` (required)
- Outputs: `[id, name, ...]`
- Passthrough: `true`
- ID Format: Lowercase (`plan001`)

**Filter Function:**

```javascript
export const handler = async ({ collection = [], id, fields, keyField = 'id' }) => {
  const filtered = id?.trim() ? collection.filter(i => i[keyField] === id) : collection;
  return filtered.reduce((acc, item) => {
    const key = item[keyField];
    if (!key) return acc;
    let res = fields?.length ? Object.fromEntries(fields.filter(f => f in item).map(f => [f, item[f]])) : item;
    acc[key] = { ...res, [keyField]: key };
    return acc;
  }, {});
};
```

---

### Pattern 2: Multi-Input Decision Table

**Use:** Single outcomes based on 2+ criteria (e.g., order risk).

**Config:**
- Hit Policy: `first` (ensures one result)
- Input Selectors: Map to specific fields (e.g., `customer_tier`, `risk_level`)
- Rule Ordering: High-probability/specific scenarios first

---

### Pattern 3: Input Validation (JSON Schema)

**Use:** Enforcing types, formats, required fields. **Preferred over JS nodes.**

**Keywords:** `type`, `required`, `enum`, `minimum/maximum`, `pattern`, `format`, `additionalProperties: false`

**Benefit:** Fails fast before rule execution.

---

### Pattern 4: Business Validation (Decision Table)

**Use:** Logic exceeds JSON Schema (cross-field/conditional validation).

**Config:**
- Hit Policy: `collect` (catch all errors)
- Input Selector: `""`
- Outputs: `[field, error_code, message, severity]`

**Flow:** JSON Schema → Decision Table → Process if no errors

---

## Unit Testing

### Test File Structure

**Location:** `/test-data/{decision-name}.json`

```json
{
  "functional": [
    {
      "name": "Order - Exceeds daily limit",
      "input": {
        "order": { "quantity": 50, "type": "standard" }
      },
      "expected": {
        "result": "denied",
        "error": {
          "code": "DailyLimitExceeded",
          "description": "50 items exceed the daily quantity"
        }
      }
    }
  ]
}
```

### Complete Example: Order Validation

```json
{
  "functional": [
    {
      "name": "Order - Happy path within daily limit",
      "input": {
        "order": {
          "quantity": 5,
          "order_type": "standard",
          "period": "daily"
        },
        "customer": {
          "status": "active",
          "region": "us-east"
        }
      },
      "expected": {
        "customer_status": "active",
        "region": "us-east",
        "request_context": {
          "request": {
            "order": {
              "quantity": 5,
              "order_type": "standard",
              "period": "daily"
            },
            "customer": {
              "status": "active",
              "region": "us-east"
            }
          }
        },
        "error": {
          "code": null,
          "description": null,
          "context": null
        },
        "meta": {
          "order_allowed": true
        },
        "data": {
          "message": "Customer is allowed to place an order of 5 items",
          "context": "limit.order.daily"
        }
      }
    },
    {
      "name": "Order - Exceeds daily limit",
      "input": {
        "order": {
          "quantity": 50,
          "order_type": "standard",
          "period": "daily"
        },
        "customer": {
          "status": "active",
          "region": "us-east"
        }
      },
      "expected": {
        "customer_status": "active",
        "region": "us-east",
        "request_context": {
          "request": {
            "order": {
              "quantity": 50,
              "order_type": "standard",
              "period": "daily"
            },
            "customer": {
              "status": "active",
              "region": "us-east"
            }
          }
        },
        "error": {
          "code": "DailyLimitExceeded",
          "description": "50 items exceed the daily quantity",
          "context": "limit.order"
        },
        "meta": {
          "order_allowed": false
        },
        "data": {
          "message": null,
          "context": null
        }
      }
    },
    {
      "name": "Order - Customer suspended",
      "input": {
        "order": {
          "quantity": 1,
          "order_type": "standard",
          "period": "daily"
        },
        "customer": {
          "status": "suspended",
          "region": "us-east"
        }
      },
      "expected": {
        "customer_status": "suspended",
        "region": "us-east",
        "request_context": {
          "request": {
            "order": {
              "quantity": 1,
              "order_type": "standard",
              "period": "daily"
            },
            "customer": {
              "status": "suspended",
              "region": "us-east"
            }
          }
        },
        "error": {
          "code": "CustomerStatusBlocked",
          "description": "Orders are disabled for suspended customers",
          "context": "feature.orders"
        },
        "meta": {
          "order_allowed": false
        },
        "data": {
          "message": null,
          "context": null
        }
      }
    }
  ]
}
```

### MANDATORY: Registering the Test

The runner ignores tests not explicitly listed in `test-config.json`. You must append your new test definition to the `decision_graphs` array.

**Example: Adding "Order Validation" to the existing config:**

```json
// File: /test-data/test-config.json
{
  "decision_graphs": [
    // ... existing entries ...
    {
      "name": "config_product_catalog",
      "description": "Product catalog configuration",
      "path": "rules/config/product-catalog",
      "test_suites": {
        "functional": "test-data/config/product-catalog.json"
      }
    },
    // 👇 NEW ENTRY APPENDED HERE 👇
    {
      "name": "order_validation",
      "description": "Validates daily order limits",
      "path": "decisions/orders/order-validation.json",
      "test_suites": {
        "functional": "test-data/order-validation.test.json"
      }
    }
  ]
}

```

---

## Performance Optimization

**Hit Policies:**

* `first`: Stops at first match (fastest)
* `collect`: Evaluates all rows (use when all matches needed)

**Best Practices:**

* Order rules with common cases first
* Disable passthrough unless downstream needs input
* Cache static configs at application level
* Avoid nested loops in functions

---

## Decision Logic Reference

### When to Use Each Pattern

| Scenario | Pattern | Config |
|---|---|---|
| Static lookup tables | Flexible Configuration | `collect`, empty input, filter |
| Risk/eligibility decisions | Multi-Input Decision | `first`, 2+ inputs |
| Type/format validation | JSON Schema | Input node |
| Business rule validation | Business Validation | `collect`, empty input |

### Passthrough Decision

| Enable When | Disable When |
|---|---|
| Downstream needs original input | Last node in flow |
| Multiple tables merge data | Performance critical |
| Context needed later | Output-only nodes |

---

## Validation Checklist

Use this checklist before submitting a PR:

```yaml
architecture:
  - [ ] Hit policy is correct (collect=empty input, first=2+ inputs)
  - [ ] Collect tables use lowercase IDs
  - [ ] Filter function is attached to collect tables
  - [ ] Passthrough is disabled on the final node (if not needed)

code_quality:
  - [ ] Functions have JSDoc (params, returns)
  - [ ] Try-catch blocks used for all inputs
  - [ ] Naming is snake_case (no camelCase for fields)

testing:
  - [ ] Test file created in /test-data/
  - [ ] "expected" output matches graph schema exactly
  - [ ] Error messages match character-perfectly
  - [ ] ENTRY ADDED to /test-data/test-config.json

```

---

## Anti-Patterns to Avoid

| Anti-Pattern | Best Practice |
|---|---|
| Duplicate tables | Single collection + filter |
| Hardcoded values | Parameterized functions |
| No input validation | Try-catch with safe defaults |
| Abbreviations | Full descriptive names |
| Inconsistent naming | Project-wide snake_case |
| Testing only happy paths | Edge cases + error scenarios |
| Passthrough on all nodes | Enable only when needed |