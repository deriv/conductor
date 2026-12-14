# Error Response Standardization (Complete Patterns)

**Skill 17: Error Response Standardization**

**When to use:** When implementing error handling, building error response nodes, or standardizing API error responses across workflows.

---

## Table of Contents

1. [Overview](#overview)
2. [Standard Error Structure](#standard-error-structure)
3. [Error Response Generator Node](#error-response-generator-node)
4. [Response Builder Pattern](#response-builder-pattern)
5. [Database Error Mapping](#database-error-mapping)
6. [Complete Implementation Examples](#complete-implementation-examples)
7. [Testing Error Responses](#testing-error-responses)
8. [Common Mistakes](#common-mistakes)

---

## Overview

Error response standardization ensures consistent, predictable error handling across all API endpoints. This skill covers the complete patterns for implementing standardized error responses in BuildShip workflows.

### Core Principles

1. **One Error Code Per HTTP Status**: Each HTTP status maps to exactly one error code
2. **Always Return Arrays**: Even single errors are wrapped in arrays
3. **Specificity Through Messages**: Use detailed messages, not multiple error codes
4. **Security First**: Never expose sensitive system details in production
5. **Localization Ready**: Include `i18n_key` for user-facing errors

---

## Standard Error Structure

### Complete Error Object Schema

```json
{
  "errors": [
    {
      "status": <number>,           // Required: HTTP status code
      "code": "<string>",            // Required: PascalCase error category
      "i18n_key": "<string>",        // Optional: Localization key
      "message": "<string>",         // Required: Human-readable English
      "field": "<string>",           // Optional: Field name (validation only)
      "details": {<object>}          // Optional: Additional context
    }
  ]
}
```

### Field Usage Guidelines

| Field | Required | When to Use | Example |
|-------|----------|-------------|---------|
| `status` | ✅ Yes | Always | `400`, `404`, `500` |
| `code` | ✅ Yes | Always | `BadRequest`, `NotFound` |
| `i18n_key` | ⚪ Optional | User-facing errors | `validation.email_invalid` |
| `message` | ✅ Yes | Always | `Email is required` |
| `field` | ⚪ Optional | Validation errors (400) only | `email`, `workspace.region` |
| `details` | ⚪ Optional | Additional context needed | `{"limit": 100, "window": "1h"}` |

### 12 Standard Error Codes

| HTTP | Code | Use For |
|------|------|---------|
| 400 | BadRequest | Validation failures, malformed input |
| 401 | Unauthorized | Missing/invalid credentials, expired tokens |
| 403 | Forbidden | Insufficient permissions, restricted access |
| 404 | NotFound | Resource doesn't exist |
| 409 | Conflict | Duplicates, concurrent modifications |
| 422 | UnprocessableEntity | Valid input but business logic prevents processing |
| 429 | TooManyRequests | Rate limits, quota exceeded |
| 500 | InternalServerError | Unexpected server errors |
| 502 | BadGateway | External service failures |
| 503 | ServiceUnavailable | Maintenance, temporary unavailability |
| 504 | GatewayTimeout | Operation timeouts |
| 507 | InsufficientStorage | Storage quota exceeded |

---

## Error Response Generator Node

### Node Structure

**File: `nodes/error-response-generator-<uuid>/config.json`**

```json
{
  "id": "error-response-generator-<uuid>",
  "type": "script",
  "label": "Error Response Generator",
  "description": "Generates standardized error responses following API specification",
  "inputs": {
    "properties": {
      "status": {
        "type": "number",
        "title": "HTTP Status Code",
        "description": "HTTP status code (400-599)",
        "buildship": {
          "sensitive": false
        }
      },
      "code": {
        "type": "string",
        "title": "Error Code",
        "description": "PascalCase error category (e.g., BadRequest, NotFound)",
        "buildship": {
          "sensitive": false
        }
      },
      "message": {
        "type": "string",
        "title": "Error Message",
        "description": "Human-readable error message in English",
        "buildship": {
          "sensitive": false
        }
      },
      "i18n_key": {
        "type": "string",
        "title": "Localization Key",
        "description": "Optional i18n key for frontend translation (e.g., validation.email_invalid)",
        "buildship": {
          "sensitive": false
        }
      },
      "field": {
        "type": "string",
        "title": "Field Name",
        "description": "Optional field name for validation errors (use dot notation for nested fields)",
        "buildship": {
          "sensitive": false
        }
      },
      "details": {
        "type": "object",
        "title": "Additional Details",
        "description": "Optional object with additional context (never include sensitive data)",
        "buildship": {
          "sensitive": false
        }
      }
    },
    "required": ["status", "code", "message"],
    "type": "object"
  },
  "output": {
    "type": "object",
    "title": "Error Response",
    "description": "Standardized error response object"
  }
}
```

**File: `nodes/error-response-generator-<uuid>/main.ts`**

```typescript
import { getBuildShipFile, logging } from "@buildship/utils";

type NodeInputs = {
  status: number;
  code: string;
  message: string;
  i18n_key?: string;
  field?: string;
  details?: Record<string, any>;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  errors: Array<{
    status: number;
    code: string;
    message: string;
    i18n_key?: string;
    field?: string;
    details?: Record<string, any>;
  }>;
};

export default async function errorResponseGenerator(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { status, code, message, i18n_key, field, details } = nodeInputs;
  const { logging } = options;

  // Validate required fields
  if (!status || !code || !message) {
    logging.error("Missing required fields for error response");
    throw new Error("status, code, and message are required");
  }

  // Validate status code range
  if (status < 400 || status > 599) {
    logging.error(`Invalid HTTP status code: ${status}`);
    throw new Error("Status code must be between 400 and 599");
  }

  // Build error object
  const errorObject: any = {
    status,
    code,
    message,
  };

  // Add optional fields only if provided
  if (i18n_key) {
    errorObject.i18n_key = i18n_key;
  }

  if (field) {
    errorObject.field = field;
  }

  if (details && Object.keys(details).length > 0) {
    errorObject.details = details;
  }

  // Log error for monitoring (sanitize sensitive data)
  logging.info("Generated error response", {
    status,
    code,
    field: field || "none",
    has_details: !!details,
  });

  // Return standardized error response
  return {
    errors: [errorObject],
  };
}
```

---

## Response Builder Pattern

### Complete Response Builder Node

This pattern creates a reusable node that handles both success and error responses with consistent structure.

**File: `nodes/response-builder-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  success: boolean;
  status: number;
  data?: any;
  error_code?: string;
  error_message?: string;
  i18n_key?: string;
  field?: string;
  details?: Record<string, any>;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  status: number;
  body: any;
};

export default async function responseBuilder(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    success,
    status,
    data,
    error_code,
    error_message,
    i18n_key,
    field,
    details,
  } = nodeInputs;
  const { logging } = options;

  if (success) {
    // Build success response
    logging.info("Building success response", { status });

    return {
      status,
      body: data || {},
    };
  } else {
    // Build error response
    if (!error_code || !error_message) {
      logging.error("Missing error_code or error_message for error response");
      throw new Error("error_code and error_message are required for error responses");
    }

    const errorObject: any = {
      status,
      code: error_code,
      message: error_message,
    };

    if (i18n_key) {
      errorObject.i18n_key = i18n_key;
    }

    if (field) {
      errorObject.field = field;
    }

    if (details && Object.keys(details).length > 0) {
      errorObject.details = details;
    }

    logging.info("Building error response", {
      status,
      code: error_code,
      field: field || "none",
    });

    return {
      status,
      body: {
        errors: [errorObject],
      },
    };
  }
}
```

---

## Database Error Mapping

### PostgreSQL Error Code to HTTP Status Mapping

**Complete Mapping Table:**

| PostgreSQL Code | Error Name | HTTP Status | Error Code | Use Case |
|-----------------|------------|-------------|------------|----------|
| 23505 | unique_violation | 409 | Conflict | Duplicate records |
| 23503 | foreign_key_violation | 422 | UnprocessableEntity | Invalid reference |
| 23502 | not_null_violation | 400 | BadRequest | Missing required field |
| 23514 | check_violation | 400 | BadRequest | Constraint violation |
| 42501 | insufficient_privilege | 403 | Forbidden | Permission denied |
| 42P01 | undefined_table | 404 | NotFound | Table not found |
| 40001 | serialization_failure | 409 | Conflict | Concurrent modification |
| 40P01 | deadlock_detected | 409 | Conflict | Deadlock |
| 53300 | too_many_connections | 503 | ServiceUnavailable | Connection limit |
| 57014 | query_canceled | 504 | GatewayTimeout | Query timeout |
| 53100 | disk_full | 507 | InsufficientStorage | Storage full |
| 08000 | connection_exception | 503 | ServiceUnavailable | Connection failed |
| 08006 | connection_failure | 503 | ServiceUnavailable | Connection lost |
| 22P02 | invalid_text_representation | 400 | BadRequest | Invalid data format |
| 22003 | numeric_value_out_of_range | 400 | BadRequest | Number out of range |
| 22007 | invalid_datetime_format | 400 | BadRequest | Invalid date format |
| 22032 | invalid_json_text | 400 | BadRequest | Malformed JSON |

---

## Complete Implementation Examples

### Example 1: Validation Error Response

```json
{
  "status": 400,
  "code": "BadRequest",
  "message": "Email must be a valid email address",
  "i18n_key": "validation.email_invalid",
  "field": "email",
  "details": {
    "format": "email",
    "example": "user@example.com"
  }
}
```

### Example 2: Multiple Validation Errors

```json
{
  "errors": [
    {
      "status": 400,
      "code": "BadRequest",
      "message": "Email must be a valid email address",
      "i18n_key": "validation.email_invalid",
      "field": "email"
    },
    {
      "status": 400,
      "code": "BadRequest",
      "message": "Password must be at least 8 characters",
      "i18n_key": "validation.password_too_short",
      "field": "password"
    }
  ]
}
```

### Example 3: Business Logic Error (422)

```json
{
  "errors": [
    {
      "status": 422,
      "code": "UnprocessableEntity",
      "message": "Not enough items in stock to complete the order",
      "i18n_key": "order.insufficient_stock",
      "details": {
        "requested_quantity": 10,
        "available_quantity": 7,
        "sku": "item-1",
        "shortfall": 3
      }
    }
  ]
}
```

### Example 4: Rate Limit Error (429)

```json
{
  "errors": [
    {
      "status": 429,
      "code": "TooManyRequests",
      "message": "Too many requests. Please try again later",
      "i18n_key": "rate_limit.exceeded",
      "details": {
        "limit": 100,
        "window": "1h",
        "retry_after_seconds": 3600,
        "reset_at": "2024-01-15T11:00:00Z"
      }
    }
  ]
}
```

---

## Testing Error Responses

### Manual Testing Checklist

- [ ] **400 BadRequest**: Test with invalid input data
- [ ] **401 Unauthorized**: Test with missing/invalid auth token
- [ ] **403 Forbidden**: Test with insufficient permissions
- [ ] **404 NotFound**: Test with non-existent resource ID
- [ ] **409 Conflict**: Test with duplicate data
- [ ] **422 UnprocessableEntity**: Test business rule violations
- [ ] **429 TooManyRequests**: Test rate limiting
- [ ] **500 InternalServerError**: Test error handling
- [ ] **Verify**: All errors return arrays
- [ ] **Verify**: No sensitive data in error responses
- [ ] **Verify**: i18n_key present for user-facing errors
- [ ] **Verify**: Field names present for validation errors

---

## Common Mistakes

### ❌ Mistake 1: Not Using Arrays

**Wrong:**
```json
{
  "error": {
    "status": 400,
    "message": "Invalid email"
  }
}
```

**Correct:**
```json
{
  "errors": [
    {
      "status": 400,
      "code": "BadRequest",
      "message": "Invalid email",
      "field": "email"
    }
  ]
}
```

### ❌ Mistake 2: Exposing Sensitive Data

**Wrong:**
```json
{
  "errors": [
    {
      "status": 500,
      "code": "InternalServerError",
      "message": "Database error",
      "details": {
        "stack": "Error at /usr/src/app/db.js:42",
        "query": "SELECT * FROM users WHERE password = '...'"
      }
    }
  ]
}
```

**Correct:**
```json
{
  "errors": [
    {
      "status": 500,
      "code": "InternalServerError",
      "message": "A database error occurred. Please try again",
      "details": {
        "error_category": "database"
      }
    }
  ]
}
```

---

## Summary

### Key Takeaways

1. **Always use the errors array** - Even for single errors
2. **One error code per HTTP status** - Use messages for specificity
3. **Include i18n_key for user-facing errors** - Enable frontend localization
4. **Use field only for validation errors (400)** - Not for other error types
5. **Never expose sensitive data** - Especially in production
6. **Map database errors consistently** - Use the provided mapping table
7. **Test all error scenarios** - Ensure consistent error handling
8. **Use the Error Response Generator node** - For standardized error creation
9. **Implement the Response Builder pattern** - For unified response handling
10. **Log errors appropriately** - For monitoring and debugging

### Quick Reference

**Error Response Structure:**
```json
{
  "errors": [
    {
      "status": <number>,
      "code": "<PascalCase>",
      "message": "<string>",
      "i18n_key": "<optional>",
      "field": "<optional, validation only>",
      "details": {<optional>}
    }
  ]
}
```

**When to Include Fields:**
- `status`: Always
- `code`: Always
- `message`: Always
- `i18n_key`: User-facing errors
- `field`: Validation errors (400) only
- `details`: When additional context helps

---

**Related Skills:**
- Skill 01: Critical Rules
- Skill 05: Standard Patterns
- Skill 07: Validation & Testing
- Skill 14: Complex Validation
- Skill 15: Error Standardization (library nodes)
- Skill 16: Complex Branch Conditions
