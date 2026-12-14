# SKILL 16: Complex Branch Conditions

## Overview
This skill covers advanced branch condition patterns including multi-condition logic, array operations, and complex JavaScript expressions in BuildShip workflows.

---

## Multi-Condition Logic

### Pattern: AND/OR Combinations

```json
{
  "condition": {
    "_$expression_": "const condition1 = ctx?.[\"root\"]?.[\"node1\"]?.is_valid === true; const condition2 = ctx?.[\"root\"]?.[\"node2\"]?.is_active === true; return condition1 && condition2;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Example: Order Operation Permissions Check

```json
{
  "condition": {
    "_$expression_": "const is_create_allowed = (ctx?.[\"root\"]?.[\"get-permissions-node\"]?.data?.permissions?.orders?.create === true && ctx?.[\"root\"]?.[\"validate-payload-node\"]?.payload?.operation === \"CREATE\"); \n\nconst is_cancel_allowed = (ctx?.[\"root\"]?.[\"get-permissions-node\"]?.data?.permissions?.orders?.cancel === true && ctx?.[\"root\"]?.[\"validate-payload-node\"]?.payload?.operation === \"CANCEL\"); \n\nreturn is_create_allowed || is_cancel_allowed;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

**Explanation:**
1. Check if order creation is allowed AND operation is CREATE
2. Check if order cancellation is allowed AND operation is CANCEL
3. Return true if either condition is met

---

## Array Operations

### Pattern: Array.some()

Check if ANY element matches a condition:

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"get-orders-node\"]?.data?.orders?.some(order => order.order_id === ctx?.[\"root\"]?.[\"validate-payload\"]?.payload?.order_id) === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Array.find()

Find specific element and check its properties:

```json
{
  "condition": {
    "_$expression_": "const order = ctx?.[\"root\"]?.[\"get-orders-node\"]?.data?.orders?.find(o => o.order_id === ctx?.[\"root\"]?.[\"inputs\"]?.query?.order_id); return order?.status === 'active' && order?.total > 0;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Array.every()

Check if ALL elements match a condition:

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"validation-results\"]?.checks?.every(check => check.passed === true) === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Array.filter() + length

Count elements matching a condition:

```json
{
  "condition": {
    "_$expression_": "const active_orders = ctx?.[\"root\"]?.[\"get-orders\"]?.data?.orders?.filter(o => o.status === 'active'); return active_orders?.length > 0;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Nested Property Access with Safety

### Pattern: Deep Optional Chaining

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"node1\"]?.data?.user?.profile?.account?.status === 'active'",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Default Values with OR Operator

```json
{
  "condition": {
    "_$expression_": "const status = ctx?.[\"root\"]?.[\"get-account\"]?.data?.account_status || 'inactive'; return status === 'active';",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Nullish Coalescing

```json
{
  "condition": {
    "_$expression_": "const itemCount = ctx?.[\"root\"]?.[\"get-items\"]?.data?.item_count ?? 0; return itemCount > 0;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## String Operations

### Pattern: String Includes

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"validate-token\"]?.data?.claims?.scope?.includes('write:accounts') === true",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: String StartsWith/EndsWith

```json
{
  "condition": {
    "_$expression_": "const sku = ctx?.[\"root\"]?.[\"inputs\"]?.query?.sku; return sku?.startsWith('item-') || sku?.startsWith('addon-');",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Regex Match

```json
{
  "condition": {
    "_$expression_": "const email = ctx?.[\"root\"]?.[\"inputs\"]?.body?.email; return /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}$/.test(email);",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Numeric Comparisons

### Pattern: Range Check

```json
{
  "condition": {
    "_$expression_": "const quantity = ctx?.[\"root\"]?.[\"inputs\"]?.body?.quantity; return quantity >= 1 && quantity <= 99;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Multiple Value Check (IN operator equivalent)

```json
{
  "condition": {
    "_$expression_": "const status = ctx?.[\"root\"]?.[\"get-status\"]?.data?.status; return ['active', 'pending', 'verified'].includes(status);",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Date/Time Comparisons

### Pattern: Date Range Check

```json
{
  "condition": {
    "_$expression_": "const quantity = Number(ctx?.[\"root\"]?.[\"inputs\"]?.body?.quantity); return quantity >= 1 && quantity <= 99;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Timestamp Comparison

```json
{
  "condition": {
    "_$expression_": "const expires_at = ctx?.[\"root\"]?.[\"get-token\"]?.data?.expires_at; return expires_at > Date.now();",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Object Operations

### Pattern: Check if Object Has Property

```json
{
  "condition": {
    "_$expression_": "const data = ctx?.[\"root\"]?.[\"fetch-data\"]?.data; return data && 'client_id' in data;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Check Object Empty

```json
{
  "condition": {
    "_$expression_": "const errors = ctx?.[\"root\"]?.[\"validate\"]?.errors; return errors && Object.keys(errors).length === 0;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Compare Objects

```json
{
  "condition": {
    "_$expression_": "const expected = {status: 'active', verified: true}; const actual = ctx?.[\"root\"]?.[\"get-status\"]?.data; return JSON.stringify(expected) === JSON.stringify(actual);",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Complex Multi-Step Conditions

### Pattern: Sequential Validation Checks

```json
{
  "condition": {
    "_$expression_": "// Step 1: Check token is valid\nconst is_token_valid = ctx?.[\"root\"]?.[\"validate-token\"]?.is_valid_token === true;\nif (!is_token_valid) return false;\n\n// Step 2: Check client exists\nconst client_id = ctx?.[\"root\"]?.[\"state\"]?.[\"client_id\"];\nif (!client_id) return false;\n\n// Step 3: Check permissions\nconst permissions = ctx?.[\"root\"]?.[\"get-permissions\"]?.data?.permissions;\nconst has_read = permissions?.accounts?.read === true;\nconst has_write = permissions?.accounts?.write === true;\n\nreturn has_read && has_write;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Business Logic Validation

```json
{
  "condition": {
    "_$expression_": "// Get account data\nconst account = ctx?.[\"root\"]?.[\"get-account\"]?.data;\n\n// Get order data\nconst order = ctx?.[\"root\"]?.[\"validate-payload\"]?.payload;\n\n// Business rules\nconst has_stock = account?.stock_available >= order?.quantity;\nconst is_account_active = account?.status === 'active';\nconst is_ordering_allowed = account?.permissions?.place_orders === true;\nconst within_daily_limit = account?.ordered_today + order?.quantity <= account?.daily_order_limit;\n\n// Return combined result\nreturn has_stock && is_account_active && is_ordering_allowed && within_daily_limit;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Error State Checks

### Pattern: Check for Any Error

```json
{
  "condition": {
    "_$expression_": "ctx?.[\"root\"]?.[\"operation-node\"]?.error !== undefined",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Check for Specific Error Code

```json
{
  "condition": {
    "_$expression_": "const error = ctx?.[\"root\"]?.[\"database-query\"]?.error; return error?.code === 'PGRST116' || error?.status === 404;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Pattern: Check Multiple Nodes for Errors

```json
{
  "condition": {
    "_$expression_": "const node1Error = ctx?.[\"root\"]?.[\"node1\"]?.error; const node2Error = ctx?.[\"root\"]?.[\"node2\"]?.error; const node3Error = ctx?.[\"root\"]?.[\"node3\"]?.error; return !node1Error && !node2Error && !node3Error;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Best Practices

### ✅ DO:
1. **Use optional chaining (`?.`)** - Prevent errors from undefined values
2. **Assign to variables first** - Makes complex conditions readable
3. **Use early returns** - For multi-step validations
4. **Add comments** - Explain complex business logic
5. **Use strict equality (`===`)** - Avoid type coercion bugs
6. **Use array methods** - `some()`, `every()`, `find()` for cleaner code
7. **Use nullish coalescing (`??`)** - For default values

### ❌ DON'T:
1. **Don't write long single-line expressions** - Break into variables
2. **Don't forget optional chaining** - Always use `?.` for nested access
3. **Don't use == (loose equality)** - Always use `===`
4. **Don't ignore edge cases** - Check for null, undefined, empty arrays
5. **Don't trust array existence** - Always check with `?.` before array methods
6. **Don't skip error handling** - Check for errors before using data

---

## Formatting Guidelines

### Multi-Line Conditions

Use `\n\n` for readability in JSON:

```json
{
  "condition": {
    "_$expression_": "const is_valid = ctx?.[\"root\"]?.[\"validate\"]?.valid === true; \n\nconst has_permission = ctx?.[\"root\"]?.[\"check-perms\"]?.allowed === true; \n\nreturn is_valid && has_permission;",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

### Indentation in JSON Strings

While JSON strings don't preserve indentation in the UI, use logical line breaks:

```json
{
  "_$expression_": "// Step 1: Validate\nconst valid = ctx?.[\"root\"]?.[\"node1\"]?.valid;\n\n// Step 2: Check permission\nconst allowed = ctx?.[\"root\"]?.[\"node2\"]?.allowed;\n\n// Step 3: Return result\nreturn valid && allowed;"
}
```

---

## Common Patterns Summary

| Pattern | Use Case | Example |
|---------|----------|---------|
| **AND (`&&`)** | All conditions must be true | `cond1 && cond2 && cond3` |
| **OR (`\|\|`)** | Any condition must be true | `cond1 \|\| cond2 \|\| cond3` |
| **NOT (`!`)** | Invert condition | `!error && !isEmpty` |
| **Ternary** | Conditional value | `isValid ? processData() : returnError()` |
| **Optional Chaining (`?.`)** | Safe nested access | `obj?.prop?.nestedProp` |
| **Nullish Coalescing (`??`)** | Default value | `value ?? defaultValue` |
| **Array.some()** | Any element matches | `arr.some(x => x.valid)` |
| **Array.every()** | All elements match | `arr.every(x => x.valid)` |
| **Array.find()** | Find first match | `arr.find(x => x.id === id)` |
| **Array.includes()** | Check if value exists | `arr.includes(value)` |

---

## Troubleshooting

### Issue: "Cannot read property of undefined"
**Cause**: Missing optional chaining  
**Fix**: Use `?.` for all nested property access

### Issue: Condition always false
**Cause**: Using `==` instead of `===` or wrong comparison  
**Fix**: Use strict equality `===` and check types

### Issue: Array method error
**Cause**: Calling array methods on undefined/null  
**Fix**: Use optional chaining before array methods: `arr?.some()`

---

## Summary
- Use **optional chaining (`?.`)** for all nested property access
- Break **complex conditions into variables** for readability
- Use **array methods** (`some`, `every`, `find`) for cleaner code
- Always use **strict equality (`===`)** to avoid type coercion
- Add **comments** for complex business logic
- Use **nullish coalescing (`??`)** for default values
- Check for **errors** before using node outputs
- Format **multi-line conditions** with `\n\n` for readability
