# Complex Branch Conditions (Deep Nesting Patterns)

**Skill 18: Complex Branch Conditions**

**When to use:** When implementing complex conditional logic, nested branches, multi-condition evaluations, or advanced business rule validation in workflows.

---

## Table of Contents

1. [Overview](#overview)
2. [Branch Condition Formats](#branch-condition-formats)
3. [Multi-Condition Logic (AND/OR)](#multi-condition-logic-andor)
4. [Array Operations](#array-operations)
5. [Nested Property Access](#nested-property-access)
6. [Deep Nesting Patterns](#deep-nesting-patterns)
7. [Business Logic Validation](#business-logic-validation)
8. [Complete Implementation Examples](#complete-implementation-examples)
9. [Testing Complex Conditions](#testing-complex-conditions)
10. [Common Mistakes](#common-mistakes)

---

## Overview

Complex branch conditions enable sophisticated decision-making in workflows. This skill covers advanced patterns for implementing multi-layered conditional logic, including nested branches, array operations, and complex business rule validation.

### Core Principles

1. **Structured Format**: Use inline object array format for conditions
2. **Direct Context Access**: Access nodes inside branches via `ctx.root['node-id']`
3. **Operator Consistency**: Use standard comparison operators
4. **Type Safety**: Ensure operand types match
5. **Readability**: Keep conditions clear and maintainable

---

## Branch Condition Formats

### Standard Branch Condition Structure

**In `nodes.json`:**

```json
{
  "id": "branch-uuid",
  "type": "branch",
  "label": "Check Condition",
  "description": "Evaluates condition and routes accordingly",
  "condition": {
    "type": "javascript",
    "_$expression_": "ctx.root['previous-node-uuid']?.valid === true"
  },
  "then": ["next-node-uuid"],
  "else": ["error-node-uuid"]
}
```

**In `schema.json` (Structured Format):**

```json
{
  "branch-uuid": {
    "condition": {
      "_$conditions_": [
        {
          "comparisonOperator": "===",
          "firstOperand": {
            "_$keys_": ["previous-node-uuid", "valid"]
          },
          "secondOperand": "true"
        }
      ],
      "_$expression_": " ",
      "hasErrors": false,
      "type": "condition"
    }
  }
}
```

### Comparison Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `===` | Strict equality | `status === "active"` |
| `!==` | Strict inequality | `status !== "deleted"` |
| `>` | Greater than | `quantity > 10` |
| `>=` | Greater than or equal | `score >= 10` |
| `<` | Less than | `count < 10` |
| `<=` | Less than or equal | `quantity <= 0` |
| `includes` | Array/string contains | `roles.includes("admin")` |
| `startsWith` | String starts with | `email.startsWith("admin")` |
| `endsWith` | String ends with | `file.endsWith(".pdf")` |
| `match` | Regex match | `sku.match(/^[a-z0-9-]+$/)` |

---

## Multi-Condition Logic (AND/OR)

### AND Logic (All Conditions Must Be True)

**Pattern: Multiple conditions in `_$conditions_` array**

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$conditions_": [
        {
          "comparisonOperator": "===",
          "firstOperand": {
            "_$keys_": ["validation-node-uuid", "valid"]
          },
          "secondOperand": "true"
        },
        {
          "comparisonOperator": ">",
          "firstOperand": {
            "_$keys_": ["validation-node-uuid", "quantity"]
          },
          "secondOperand": "0"
        },
        {
          "comparisonOperator": "!==",
          "firstOperand": {
            "_$keys_": ["validation-node-uuid", "status"]
          },
          "secondOperand": "blocked"
        }
      ],
      "_$expression_": " ",
      "hasErrors": false,
      "type": "condition"
    }
  }
}
```

**Equivalent JavaScript:**
```javascript
ctx.root['validation-node-uuid']?.valid === true &&
ctx.root['validation-node-uuid']?.quantity > 0 &&
ctx.root['validation-node-uuid']?.status !== "blocked"
```

### OR Logic (Any Condition Can Be True)

**Pattern: Use JavaScript expression for OR logic**

**In `nodes.json`:**

```json
{
  "id": "branch-uuid",
  "type": "branch",
  "label": "Check Any Condition",
  "condition": {
    "type": "javascript",
    "_$expression_": "ctx.root['node-uuid']?.status === 'active' || ctx.root['node-uuid']?.status === 'pending' || ctx.root['node-uuid']?.is_admin === true"
  },
  "then": ["success-node-uuid"],
  "else": ["error-node-uuid"]
}
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['node-uuid']?.status === 'active' || ctx.root['node-uuid']?.status === 'pending' || ctx.root['node-uuid']?.is_admin === true\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Complex AND/OR Combinations

**Pattern: Nested logical expressions**

```javascript
// (condition1 AND condition2) OR (condition3 AND condition4)
(ctx.root['node-uuid']?.valid === true && ctx.root['node-uuid']?.score >= 10) ||
(ctx.root['node-uuid']?.is_admin === true && ctx.root['node-uuid']?.verified === true)
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "(ctx.root['node-uuid']?.valid === true && ctx.root['node-uuid']?.score >= 10) || (ctx.root['node-uuid']?.is_admin === true && ctx.root['node-uuid']?.verified === true)\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Array Operations

### Array.some() - Check If Any Element Matches

**Use Case:** Check if at least one element in an array meets a condition

**Example: Check if user has any admin role**

```javascript
ctx.root['user-node-uuid']?.roles?.some(role => role === 'admin' || role === 'super_admin')
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['user-node-uuid']?.roles?.some(role => role === 'admin' || role === 'super_admin')\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Array.every() - Check If All Elements Match

**Use Case:** Verify all elements in an array meet a condition

**Example: Check if all items are in stock**

```javascript
ctx.root['order-node-uuid']?.items?.every(item => item.in_stock === true && item.quantity > 0)
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['order-node-uuid']?.items?.every(item => item.in_stock === true && item.quantity > 0)\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Array.find() - Check If Specific Element Exists

**Use Case:** Find if a specific element exists in an array

**Example: Check if specific permission exists**

```javascript
ctx.root['auth-node-uuid']?.permissions?.find(p => p.resource === 'users' && p.action === 'write') !== undefined
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['auth-node-uuid']?.permissions?.find(p => p.resource === 'users' && p.action === 'write') !== undefined\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Array.filter() - Count Matching Elements

**Use Case:** Check if a certain number of elements match

**Example: Check if user has at least 3 verified addresses**

```javascript
ctx.root['profile-node-uuid']?.addresses?.filter(addr => addr.verified === true).length >= 3
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['profile-node-uuid']?.addresses?.filter(addr => addr.verified === true).length >= 3\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Array.includes() - Check If Value Exists

**Use Case:** Check if array contains a specific value

**Example: Check if region is in the allowed list**

```javascript
['us-east', 'eu-west', 'ap-south'].includes(ctx.root['profile-node-uuid']?.region)
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "['us-east', 'eu-west', 'ap-south'].includes(ctx.root['profile-node-uuid']?.region)\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Nested Property Access

### Optional Chaining for Safe Access

**Pattern: Use `?.` to safely access nested properties**

**Example: Access deeply nested property**

```javascript
ctx.root['user-node-uuid']?.profile?.workspace?.region === 'us-east'
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "ctx.root['user-node-uuid']?.profile?.workspace?.region === 'us-east'\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Nullish Coalescing for Default Values

**Pattern: Use `??` to provide default values**

**Example: Check status with default**

```javascript
(ctx.root['status-node-uuid']?.status ?? 'pending') === 'active'
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "(ctx.root['status-node-uuid']?.status ?? 'pending') === 'active'\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Combining Optional Chaining and Nullish Coalescing

**Example: Complex nested access with defaults**

```javascript
(ctx.root['config-node-uuid']?.settings?.limits?.quantity_limit ?? 10) >= ctx.root['order-node-uuid']?.quantity
```

**In `schema.json`:**

```json
{
  "branch-uuid": {
    "condition": {
      "_$expression_": "(ctx.root['config-node-uuid']?.settings?.limits?.quantity_limit ?? 10) >= ctx.root['order-node-uuid']?.quantity\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Deep Nesting Patterns

### Pattern 1: Sequential Nested Branches

**Use Case:** Multi-step validation with different error paths

**Workflow Structure:**

```
Trigger
  → Branch 1: Check Authentication
      ├─ Yes → Branch 2: Check Authorization
      │         ├─ Yes → Branch 3: Check Business Rules
      │         │         ├─ Yes → Process Request
      │         │         └─ No → Business Rule Error
      │         └─ No → Authorization Error
      └─ No → Authentication Error
```

**In `nodes.json`:**

```json
[
  {
    "id": "auth-check-uuid",
    "type": "branch",
    "label": "Check Authentication",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['validate-token-uuid']?.valid === true"
    },
    "then": ["authz-check-uuid"],
    "else": ["auth-error-uuid"]
  },
  {
    "id": "authz-check-uuid",
    "type": "branch",
    "label": "Check Authorization",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['check-permissions-uuid']?.has_permission === true"
    },
    "then": ["business-rules-check-uuid"],
    "else": ["authz-error-uuid"]
  },
  {
    "id": "business-rules-check-uuid",
    "type": "branch",
    "label": "Check Business Rules",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['validate-rules-uuid']?.rules_met === true"
    },
    "then": ["process-request-uuid"],
    "else": ["business-error-uuid"]
  }
]
```

### Pattern 2: Parallel Validation with Aggregation

**Use Case:** Multiple independent validations that must all pass

**Workflow Structure:**

```
Trigger
  → Parallel Execution
      ├─ Path 1: Validate Email
      ├─ Path 2: Validate Display Name
      └─ Path 3: Validate Region
  → Branch: Check All Valid
      ├─ Yes → Process Registration
      └─ No → Validation Error
```

**In `nodes.json`:**

```json
[
  {
    "id": "parallel-validation-uuid",
    "type": "parallel",
    "label": "Parallel Validation",
    "paths": {
      "email_validation": ["validate-email-uuid"],
      "name_validation": ["validate-name-uuid"],
      "region_validation": ["validate-region-uuid"]
    }
  },
  {
    "id": "check-all-valid-uuid",
    "type": "branch",
    "label": "Check All Valid",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['validate-email-uuid']?.valid === true && ctx.root['validate-name-uuid']?.valid === true && ctx.root['validate-region-uuid']?.valid === true"
    },
    "then": ["process-registration-uuid"],
    "else": ["validation-error-uuid"]
  }
]
```

### Pattern 3: Nested Branches with Multiple Exit Points

**Use Case:** Complex decision tree with multiple outcomes

**Workflow Structure:**

```
Trigger
  → Branch 1: Check Account Type
      ├─ Plus → Branch 2: Check Plus Features
      │             ├─ Feature A → Process A
      │             └─ Feature B → Process B
      ├─ Standard → Branch 3: Check Standard Limits
      │             ├─ Within Limits → Process Standard
      │             └─ Exceeds Limits → Limit Prompt
      └─ Trial → Trial Limitations
```

**In `nodes.json`:**

```json
[
  {
    "id": "account-type-check-uuid",
    "type": "branch",
    "label": "Check Account Type",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['get-account-uuid']?.account_type === 'plus'"
    },
    "then": ["plus-features-check-uuid"],
    "else": [
      {
        "id": "standard-trial-check-uuid",
        "type": "branch",
        "label": "Check Standard or Trial",
        "condition": {
          "type": "javascript",
          "_$expression_": "ctx.root['get-account-uuid']?.account_type === 'standard'"
        },
        "then": ["standard-limits-check-uuid"],
        "else": ["trial-limitations-uuid"]
      }
    ]
  },
  {
    "id": "plus-features-check-uuid",
    "type": "branch",
    "label": "Check Plus Feature",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['inputs']?.feature === 'feature_a'"
    },
    "then": ["process-feature-a-uuid"],
    "else": ["process-feature-b-uuid"]
  },
  {
    "id": "standard-limits-check-uuid",
    "type": "branch",
    "label": "Check Standard Limits",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['check-limits-uuid']?.within_limits === true"
    },
    "then": ["process-standard-uuid"],
    "else": ["upgrade-prompt-uuid"]
  }
]
```

### Pattern 4: Loop with Conditional Processing

**Use Case:** Process array items with conditional logic per item

**Workflow Structure:**

```
Trigger
  → Loop Over Items
      → Branch: Check Item Type
          ├─ Type A → Process Type A
          └─ Type B → Process Type B
  → Aggregate Results
```

**In `nodes.json`:**

```json
[
  {
    "id": "loop-items-uuid",
    "type": "loop",
    "label": "Loop Over Items",
    "items": {
      "_$keys_": ["inputs", "items"]
    },
    "children": [
      {
        "id": "item-type-check-uuid",
        "type": "branch",
        "label": "Check Item Type",
        "condition": {
          "type": "javascript",
          "_$expression_": "ctx.loop.item?.type === 'type_a'"
        },
        "then": ["process-type-a-uuid"],
        "else": ["process-type-b-uuid"]
      }
    ]
  },
  {
    "id": "aggregate-results-uuid",
    "type": "script",
    "label": "Aggregate Results"
  }
]
```

---

## Business Logic Validation

### Pattern 1: Plan tier validation

**Use Case:** Check if the account plan meets the requirement

**Example:**

```javascript
// Check if the plan tier is sufficient
const planRank = ctx.root['get-user-status-uuid']?.plan_rank ?? 0;
const requiredRank = 2;
const isActive = ctx.root['get-user-status-uuid']?.status === 'active';

planRank >= requiredRank && isActive
```

**In `schema.json`:**

```json
{
  "plan-check-uuid": {
    "condition": {
      "_$expression_": "(ctx.root['get-user-status-uuid']?.plan_rank ?? 0) >= 2 && ctx.root['get-user-status-uuid']?.status === 'active'\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Pattern 2: Quantity limit validation

**Use Case:** Validate an order against quantity limits

**Example:**

```javascript
// Check daily, monthly, and per-order quantity limits
const quantity = ctx.root['inputs']?.quantity ?? 0;
const dailyUsed = ctx.root['get-limits-uuid']?.daily_used ?? 0;
const monthlyUsed = ctx.root['get-limits-uuid']?.monthly_used ?? 0;
const dailyLimit = ctx.root['get-limits-uuid']?.daily_quantity_limit ?? 20;
const monthlyLimit = ctx.root['get-limits-uuid']?.monthly_limit ?? 100;
const perOrderLimit = ctx.root['get-limits-uuid']?.per_order_limit ?? 10;

quantity <= perOrderLimit &&
(dailyUsed + quantity) <= dailyLimit &&
(monthlyUsed + quantity) <= monthlyLimit
```

**In `schema.json`:**

```json
{
  "limits-check-uuid": {
    "condition": {
      "_$expression_": "(() => { const quantity = ctx.root['inputs']?.quantity ?? 0; const dailyUsed = ctx.root['get-limits-uuid']?.daily_used ?? 0; const monthlyUsed = ctx.root['get-limits-uuid']?.monthly_used ?? 0; const dailyLimit = ctx.root['get-limits-uuid']?.daily_quantity_limit ?? 20; const monthlyLimit = ctx.root['get-limits-uuid']?.monthly_limit ?? 100; const perOrderLimit = ctx.root['get-limits-uuid']?.per_order_limit ?? 10; return quantity <= perOrderLimit && (dailyUsed + quantity) <= dailyLimit && (monthlyUsed + quantity) <= monthlyLimit; })()\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Pattern 3: Geographic Restriction Validation

**Use Case:** Check if service is available in user's region

**Example:**

```javascript
// Check if the region is allowed
const allowedRegions = ['us-east', 'eu-west', 'ap-south'];
const blockedRegions = ['example-blocked'];
const userRegion = ctx.root['get-profile-uuid']?.region;

allowedRegions.includes(userRegion) && !blockedRegions.includes(userRegion)
```

**In `schema.json`:**

```json
{
  "geo-check-uuid": {
    "condition": {
      "_$expression_": "['us-east', 'eu-west', 'ap-south'].includes(ctx.root['get-profile-uuid']?.region) && !['example-blocked'].includes(ctx.root['get-profile-uuid']?.region)\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Pattern 4: Time-Based Validation

**Use Case:** Check if action is allowed based on time constraints

**Example:**

```javascript
// Check if within business hours and not on weekend
const now = new Date();
const hour = now.getHours();
const day = now.getDay();
const isBusinessHours = hour >= 9 && hour < 17;
const isWeekday = day >= 1 && day <= 5;

isBusinessHours && isWeekday
```

**In `schema.json`:**

```json
{
  "time-check-uuid": {
    "condition": {
      "_$expression_": "(() => { const now = new Date(); const hour = now.getHours(); const day = now.getDay(); return (hour >= 9 && hour < 17) && (day >= 1 && day <= 5); })()\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

### Pattern 5: Multi-Factor Validation

**Use Case:** Validate multiple factors for high-risk operations

**Example:**

```javascript
// Check authentication, authorization, plan, and risk score
const isAuthenticated = ctx.root['validate-token-uuid']?.valid === true;
const hasPermission = ctx.root['check-permissions-uuid']?.has_permission === true;
const isActive = ctx.root['get-user-status-uuid']?.status === 'active';
const planRank = (ctx.root['get-user-status-uuid']?.plan_rank ?? 0) >= 2;
const riskScore = (ctx.root['calculate-risk-uuid']?.risk_score ?? 100) < 50;
const twoFactorEnabled = ctx.root['get-security-uuid']?.two_factor_enabled === true;

isAuthenticated && hasPermission && isActive && planRank && riskScore && twoFactorEnabled
```

**In `schema.json`:**

```json
{
  "multi-factor-check-uuid": {
    "condition": {
      "_$expression_": "ctx.root['validate-token-uuid']?.valid === true && ctx.root['check-permissions-uuid']?.has_permission === true && ctx.root['get-user-status-uuid']?.status === 'active' && (ctx.root['get-user-status-uuid']?.plan_rank ?? 0) >= 2 && (ctx.root['calculate-risk-uuid']?.risk_score ?? 100) < 50 && ctx.root['get-security-uuid']?.two_factor_enabled === true\n  ",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Complete Implementation Examples

### Example 1: User Registration Validation

**Workflow:**

```
Trigger (POST /register)
  → Parallel Validation
      ├─ Validate Email Format
      ├─ Check Email Uniqueness
      ├─ Validate Password Strength
      └─ Validate Display Name
  → Branch: All Validations Passed?
      ├─ Yes → Branch: Check Region
      │         ├─ Allowed → Create Account
      │         └─ Not allowed → Region Error
      └─ No → Validation Error
```

**nodes.json:**

```json
[
  {
    "id": "parallel-validation-uuid",
    "type": "parallel",
    "label": "Parallel Validation",
    "paths": {
      "email_format": ["validate-email-format-uuid"],
      "email_unique": ["check-email-unique-uuid"],
      "password": ["validate-password-uuid"],
      "name": ["validate-name-uuid"]
    }
  },
  {
    "id": "all-valid-check-uuid",
    "type": "branch",
    "label": "All Validations Passed",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['validate-email-format-uuid']?.valid === true && ctx.root['check-email-unique-uuid']?.unique === true && ctx.root['validate-password-uuid']?.valid === true && ctx.root['validate-name-uuid']?.valid === true"
    },
    "then": ["region-check-uuid"],
    "else": ["validation-error-uuid"]
  },
  {
    "id": "region-check-uuid",
    "type": "branch",
    "label": "Check Region",
    "condition": {
      "type": "javascript",
      "_$expression_": "['us-east', 'eu-west'].includes(ctx.root['inputs']?.region) && !['example-blocked'].includes(ctx.root['inputs']?.region)"
    },
    "then": ["create-account-uuid"],
    "else": ["region-error-uuid"]
  }
]
```

### Example 2: Order quantity check

**Workflow:**

```
Trigger (POST /orders)
  → Validate Token
  → Branch: Token Valid?
      ├─ Yes → Get User Limits
      │         → Branch: Check Quantity Limits
      │             ├─ Within Limits → Branch: Check Plan
      │             │                   ├─ Allowed → Place Order
      │             │                   └─ Not allowed → Plan Error
      │             └─ Exceeds Limits → Limit Error
      └─ No → Auth Error
```

**nodes.json:**

```json
[
  {
    "id": "validate-token-uuid",
    "type": "script",
    "label": "Validate Token"
  },
  {
    "id": "token-check-uuid",
    "type": "branch",
    "label": "Token Valid",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['validate-token-uuid']?.valid === true"
    },
    "then": ["get-limits-uuid"],
    "else": ["auth-error-uuid"]
  },
  {
    "id": "get-limits-uuid",
    "type": "script",
    "label": "Get User Limits"
  },
  {
    "id": "limits-check-uuid",
    "type": "branch",
    "label": "Check Quantity Limits",
    "condition": {
      "type": "javascript",
      "_$expression_": "(() => { const quantity = ctx.root['inputs']?.quantity ?? 0; const dailyUsed = ctx.root['get-limits-uuid']?.daily_used ?? 0; const dailyLimit = ctx.root['get-limits-uuid']?.daily_quantity_limit ?? 20; const perOrderLimit = ctx.root['get-limits-uuid']?.per_order_limit ?? 10; return quantity <= perOrderLimit && (dailyUsed + quantity) <= dailyLimit; })()"
    },
    "then": ["verification-check-uuid"],
    "else": ["limit-error-uuid"]
  },
  {
    "id": "verification-check-uuid",
    "type": "branch",
    "label": "Check Plan",
    "condition": {
      "type": "javascript",
      "_$expression_": "(ctx.root['get-limits-uuid']?.plan_rank ?? 0) >= 2 && ctx.root['get-limits-uuid']?.account_status === 'active'"
    },
    "then": ["place-order-uuid"],
    "else": ["verification-error-uuid"]
  }
]
```

### Example 3: Content Moderation Pipeline

**Workflow:**

```
Trigger (POST /content)
  → Parallel Checks
      ├─ Check Profanity
      ├─ Check Spam Score
      └─ Check Image Safety
  → Branch: All Checks Passed?
      ├─ Yes → Branch: Check User Reputation
      │         ├─ High Reputation → Auto-Approve
      │         └─ Low Reputation → Manual Review
      └─ No → Branch: Check Severity
          ├─ High Severity → Auto-Reject
          └─ Low Severity → Manual Review
```

**nodes.json:**

```json
[
  {
    "id": "parallel-checks-uuid",
    "type": "parallel",
    "label": "Parallel Content Checks",
    "paths": {
      "profanity": ["check-profanity-uuid"],
      "spam": ["check-spam-uuid"],
      "image": ["check-image-uuid"]
    }
  },
  {
    "id": "all-checks-passed-uuid",
    "type": "branch",
    "label": "All Checks Passed",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['check-profanity-uuid']?.clean === true && ctx.root['check-spam-uuid']?.spam_score < 0.3 && ctx.root['check-image-uuid']?.safe === true"
    },
    "then": ["reputation-check-uuid"],
    "else": ["severity-check-uuid"]
  },
  {
    "id": "reputation-check-uuid",
    "type": "branch",
    "label": "Check User Reputation",
    "condition": {
      "type": "javascript",
      "_$expression_": "(ctx.root['inputs']?.user_reputation ?? 0) >= 80"
    },
    "then": ["auto-approve-uuid"],
    "else": ["manual-review-uuid"]
  },
  {
    "id": "severity-check-uuid",
    "type": "branch",
    "label": "Check Severity",
    "condition": {
      "type": "javascript",
      "_$expression_": "ctx.root['check-profanity-uuid']?.severity === 'high' || ctx.root['check-spam-uuid']?.spam_score > 0.8 || ctx.root['check-image-uuid']?.severity === 'high'"
    },
    "then": ["auto-reject-uuid"],
    "else": ["manual-review-uuid"]
  }
]
```

---

## Testing Complex Conditions

### Unit Test Template

**File: `workflows/<workflow-name>/tests/complex-conditions.test.ts`**

```typescript
import { describe, it, expect } from "@jest/globals";

describe("Complex Branch Conditions", () => {
  describe("Multi-Condition AND Logic", () => {
    it("should pass when all conditions are true", async () => {
      const response = await testWorkflow({
        body: {
          valid: true,
          quantity: 5,
          status: "active",
        },
      });

      expect(response.status).toBe(200);
      expect(response.body.success).toBe(true);
    });

    it("should fail when any condition is false", async () => {
      const response = await testWorkflow({
        body: {
          valid: true,
          quantity: 0, // Below threshold
          status: "active",
        },
      });

      expect(response.status).toBe(400);
    });
  });

  describe("Array Operations", () => {
    it("should pass when array.some() finds match", async () => {
      const response = await testWorkflow({
        body: {
          roles: ["user", "admin", "moderator"],
        },
      });

      expect(response.status).toBe(200);
    });

    it("should pass when array.every() all match", async () => {
      const response = await testWorkflow({
        body: {
          items: [
            { in_stock: true, quantity: 5 },
            { in_stock: true, quantity: 3 },
          ],
        },
      });

      expect(response.status).toBe(200);
    });

    it("should fail when array.every() not all match", async () => {
      const response = await testWorkflow({
        body: {
          items: [
            { in_stock: true, quantity: 5 },
            { in_stock: false, quantity: 0 },
          ],
        },
      });

      expect(response.status).toBe(400);
    });
  });

  describe("Nested Property Access", () => {
    it("should handle deeply nested properties", async () => {
      const response = await testWorkflow({
        body: {
          profile: {
            workspace: {
              region: "us-east",
            },
          },
        },
      });

      expect(response.status).toBe(200);
    });

    it("should handle missing nested properties gracefully", async () => {
      const response = await testWorkflow({
        body: {
          profile: {
            // workspace missing
          },
        },
      });

      // Should not throw error, should use default
      expect(response.status).toBe(200);
    });
  });

  describe("Business Logic Validation", () => {
    it("should validate plan requirements", async () => {
      const response = await testWorkflow({
        body: {
          plan_rank: 2,
          account_status: "active",
        },
      });

      expect(response.status).toBe(200);
    });

    it("should validate quantity limits", async () => {
      const response = await testWorkflow({
        body: {
          quantity: 2,
          daily_used: 8,
          daily_quantity_limit: 20,
          per_order_limit: 10,
        },
      });

      expect(response.status).toBe(200);
    });

    it("should reject when limits exceeded", async () => {
      const response = await testWorkflow({
        body: {
          quantity: 5,
          daily_used: 18,
          daily_quantity_limit: 20, // Would exceed
        },
      });

      expect(response.status).toBe(422);
    });
  });

  describe("Deep Nesting", () => {
    it("should handle 3-level nested branches", async () => {
      const response = await testWorkflow({
        body: {
          account_type: "plus",
          feature: "feature_a",
        },
      });

      expect(response.status).toBe(200);
      expect(response.body.processed_feature).toBe("feature_a");
    });

    it("should route to correct path in complex tree", async () => {
      const response = await testWorkflow({
        body: {
          account_type: "standard",
          usage: 80,
          limit: 100,
        },
      });

      expect(response.status).toBe(200);
      expect(response.body.path).toBe("standard_within_limits");
    });
  });
});
```

### Manual Testing Checklist

- [ ] **AND Logic**: Test all conditions true, test each condition false individually
- [ ] **OR Logic**: Test each condition true individually, test all false
- [ ] **Array.some()**: Test with matching element, test with no matches
- [ ] **Array.every()**: Test all match, test one doesn't match
- [ ] **Array.find()**: Test element exists, test element doesn't exist
- [ ] **Nested Properties**: Test valid path, test missing intermediate properties
- [ ] **Nullish Coalescing**: Test with null/undefined, test with valid value
- [ ] **Deep Nesting**: Test each branch path, verify correct routing
- [ ] **Business Logic**: Test edge cases, boundary values
- [ ] **Error Handling**: Verify appropriate errors for each failure path

---

## Common Mistakes

### ❌ Mistake 1: Wrong Condition Format

**Wrong:**
```json
{
  "branch-uuid": {
    "condition": {
      "_$op_": "===",
      "_$path_": ["node-uuid", "valid"],
      "value": "true"
    }
  }
}
```

**Correct:**
```json
{
  "branch-uuid": {
    "condition": {
      "_$conditions_": [
        {
          "comparisonOperator": "===",
          "firstOperand": {
            "_$keys_": ["node-uuid", "valid"]
          },
          "secondOperand": "true"
        }
      ],
      "_$expression_": " ",
      "hasErrors": false,
      "type": "condition"
    }
  }
}
```

### ❌ Mistake 2: Accessing Nodes Inside Branches Incorrectly

**Wrong:**
```javascript
ctx.root['branch-uuid']['then']['node-inside-branch-uuid']?.result
```

**Correct:**
```javascript
ctx.root['node-inside-branch-uuid']?.result
```

### ❌ Mistake 3: Not Using Optional Chaining

**Wrong:**
```javascript
ctx.root['node-uuid'].nested.property === 'value'
// Will throw error if nested is undefined
```

**Correct:**
```javascript
ctx.root['node-uuid']?.nested?.property === 'value'
```

### ❌ Mistake 4: Type Mismatch in Comparisons

**Wrong:**
```javascript
ctx.root['node-uuid']?.score === "10" // String comparison
```

**Correct:**
```javascript
ctx.root['node-uuid']?.score === 10 // Number comparison
// OR
parseInt(ctx.root['node-uuid']?.score) === 10
```

### ❌ Mistake 5: Complex Logic Without IIFE

**Wrong:**
```javascript
// Multiple statements in condition (won't work)
const quantity = ctx.root['inputs']?.quantity;
const limit = ctx.root['limits']?.quantity_limit;
quantity <= limit
```

**Correct:**
```javascript
// Use IIFE for complex logic
(() => {
  const quantity = ctx.root['inputs']?.quantity ?? 0;
  const limit = ctx.root['limits']?.quantity_limit ?? 10;
  return quantity <= limit;
})()
```

### ❌ Mistake 6: Not Handling Undefined Arrays

**Wrong:**
```javascript
ctx.root['node-uuid'].items.some(item => item.valid)
// Will throw if items is undefined
```

**Correct:**
```javascript
ctx.root['node-uuid']?.items?.some(item => item.valid) ?? false
```

---

## Summary

### Key Takeaways

1. **Use Structured Format** - Follow inline object array format for conditions
2. **Direct Context Access** - Access nodes inside branches via `ctx.root['node-id']`
3. **Optional Chaining** - Always use `?.` for safe property access
4. **Type Safety** - Ensure operand types match in comparisons
5. **Array Operations** - Use `.some()`, `.every()`, `.find()`, `.filter()` appropriately
6. **IIFE for Complex Logic** - Wrap multi-statement logic in IIFE
7. **Nullish Coalescing** - Use `??` for default values
8. **Test All Paths** - Ensure every branch path is tested
9. **Keep Conditions Readable** - Break complex conditions into multiple branches if needed
10. **Document Business Logic** - Add clear descriptions to complex conditions

### Quick Reference

**Basic Condition:**
```json
{
  "_$conditions_": [
    {
      "comparisonOperator": "===",
      "firstOperand": {"_$keys_": ["node-uuid", "field"]},
      "secondOperand": "value"
    }
  ],
  "_$expression_": " ",
  "hasErrors": false,
  "type": "condition"
}
```

**JavaScript Expression:**
```json
{
  "_$expression_": "ctx.root['node-uuid']?.field === 'value'\n  ",
  "hasErrors": false,
  "type": "javascript"
}
```

**Complex Logic with IIFE:**
```json
{
  "_$expression_": "(() => { const x = ctx.root['node-uuid']?.value ?? 0; return x > 10; })()\n  ",
  "hasErrors": false,
  "type": "javascript"
}
```

---

**Related Skills:**
- Skill 01: Critical Rules
- Skill 05: Standard Patterns
- Skill 06: Branch Conditions
- Skill 14: Complex Validation
- Skill 17: Error Response Standardization
