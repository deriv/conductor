# SKILL 15: Error Response Standardization

## Overview
This skill covers standardized error response patterns, error code mapping, HTTP status codes, and reusable library nodes for error handling in BuildShip workflows.

---

## Standard Error Object Structure

### Format
```typescript
interface ErrorObject {
  status: number;           // HTTP status code
  code: string;            // Error code (e.g., "Unauthorized", "BadRequest")
  message: string;         // Human-readable error message
  field?: string;          // Optional: field that caused the error
  i18n_key?: string;       // Optional: i18n translation key
  details?: object;        // Optional: additional context
}
```

### Example
```json
{
  "status": 400,
  "code": "ValidationError",
  "message": "Invalid email format",
  "field": "email",
  "i18n_key": "validation.email_invalid",
  "details": {
    "pattern": "^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}$"
  }
}
```

---

## Common Error Codes

| HTTP Status | Error Code | Use Case | Example Message |
|-------------|-----------|----------|-----------------|
| **400** | `BadRequest` | Invalid input or malformed request | "Invalid request payload" |
| **400** | `ValidationError` | Field validation failed | "Email format is invalid" |
| **401** | `Unauthorized` | Missing or invalid authentication | "Invalid or expired token" |
| **403** | `Forbidden` | Insufficient permissions | "Access denied for this resource" |
| **403** | `PermissionDenied` | Specific permission missing | "Client does not have required scope" |
| **404** | `NotFound` | Resource doesn't exist | "User not found" |
| **409** | `Conflict` | Resource conflict (duplicate) | "Email already registered" |
| **422** | `UnprocessableEntity` | Semantic error in request | "Cannot request more items than are in stock" |
| **500** | `InternalServerError` | Unexpected server error | "An unexpected error occurred" |
| **503** | `ServiceUnavailable` | External service down | "Orders service temporarily unavailable" |

---

## Library Node: Error Response Generator

### Node Reference
```json
{
  "_libRef": {
    "buildHash": "f54dde567d3f505ccd565d081acfed5dc34f9a3288efe75135538c48d8b7b89f",
    "integrity": "v3:22cbd67c377a667218e58ae22d2053e1",
    "isDirty": false,
    "libNodeRefId": "@buildship-ecj697/errorresponsegenerator",
    "libType": "private",
    "version": "2.0.4"
  },
  "id": "error-node-uuid",
  "label": "Error Response Generator",
  "type": "script"
}
```

### Inputs
```typescript
{
  status: number,          // HTTP status code (e.g., 401, 400, 500)
  code: string,           // Error code (e.g., "Unauthorized")
  message: string,        // Error message
  field?: string,         // Optional field name
  i18n_key?: string,      // Optional i18n key
  details?: object        // Optional additional details
}
```

### Output
```typescript
{
  http_status_code: number,
  response: {
    errors: [{
      status: number,
      code: string,
      message: string,
      field?: string,
      i18n_key?: string,
      details?: object
    }]
  }
}
```

---

## Usage Example: 401 Unauthorized

### nodes.json
```json
{
  "_libRef": {
    "libNodeRefId": "@buildship-ecj697/errorresponsegenerator",
    "libType": "private",
    "version": "2.0.4"
  },
  "id": "error-unauthorized-001",
  "label": "Error Response Generator",
  "type": "script"
}
```

### schema.json
```json
{
  "nodeValues": {
    "error-unauthorized-001": {
      "status": "401",
      "code": "Unauthorized",
      "message": "Invalid or expired authentication token",
      "i18n_key": "auth.token_invalid"
    }
  }
}
```

---

## Response Builder Pattern

### Library Node Reference
```json
{
  "_libRef": {
    "libNodeRefId": "@buildship-ecj697/response-builder",
    "libType": "private",
    "version": "1.0.0"
  },
  "id": "response-builder-001",
  "label": "Response Builder",
  "type": "script"
}
```

### Inputs
```typescript
{
  is_success: boolean,     // Whether operation succeeded
  data: any[],            // Success data (if is_success = true)
  error_code: string,     // Error code (if is_success = false)
  errors: any[]           // Error objects (if is_success = false)
}
```

### Success Response
```json
{
  "http_status_code": 200,
  "response": {
    "data": [
      {
        "user_id": "123",
        "email": "user@example.com"
      }
    ]
  }
}
```

### Error Response
```json
{
  "http_status_code": 400,
  "response": {
    "errors": [
      {
        "status": 400,
        "code": "ValidationError",
        "field": "email",
        "message": "Invalid email format"
      }
    ]
  }
}
```

---

## Error Code Mapping

### Database Error Codes (PostgreSQL)
```typescript
function getErrorObject(code: string): ErrorObject[] {
  // Unauthorized
  if (code === "42501" || code === "PGRST301" || code === "unauthorized") {
    return [{
      status: 401,
      code: "Unauthorized",
      message: "Authentication required",
      i18n_key: "auth.required"
    }];
  }
  
  // Permission Denied (Supabase RLS)
  if (code?.match(/^(0L|0P)/)) {
    return [{
      status: 403,
      code: "PermissionDenied",
      message: "Access denied for this resource",
      i18n_key: "auth.permission_denied"
    }];
  }
  
  // Not Found
  if (code === "PGRST116") {
    return [{
      status: 404,
      code: "NotFound",
      message: "Resource not found",
      i18n_key: "error.not_found"
    }];
  }
  
  // Unique Violation (Duplicate)
  if (code === "23505") {
    return [{
      status: 409,
      code: "Conflict",
      message: "Resource already exists",
      i18n_key: "error.duplicate"
    }];
  }
  
  // Foreign Key Violation
  if (code === "23503") {
    return [{
      status: 400,
      code: "BadRequest",
      message: "Referenced resource does not exist",
      i18n_key: "error.invalid_reference"
    }];
  }
  
  // Default: Internal Server Error
  return [{
    status: 500,
    code: "InternalServerError",
    message: "An unexpected error occurred",
    i18n_key: "error.internal"
  }];
}
```

---

## Complete Error Handling Pattern

### Step 1: Call API/Database
```json
{
  "id": "fetch-user-001",
  "type": "script",
  "label": "Fetch User from Database"
}
```

### Step 2: Check for Errors
```json
{
  "id": "branch-error-002",
  "type": "branch",
  "label": "Check Error",
  "condition": true,
  "then": [
    {
      "id": "error-handler-003",
      "type": "script",
      "label": "Error Response Generator"
    },
    {
      "id": "output-error-004",
      "type": "output"
    }
  ],
  "else": [
    {
      "id": "success-handler-005",
      "type": "script",
      "label": "Format Success Response"
    },
    {
      "id": "output-success-006",
      "type": "output"
    }
  ]
}
```

### schema.json - Error Branch Condition
```json
{
  "nodeValues": {
    "branch-error-002": {
      "condition": {
        "_$expression_": "ctx?.[\"root\"]?.[\"fetch-user-001\"]?.error !== undefined",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

### schema.json - Error Handler
```json
{
  "nodeValues": {
    "error-handler-003": {
      "status": {
        "_$expression_": "ctx?.[\"root\"]?.[\"fetch-user-001\"]?.error?.status || 500",
        "hasErrors": false,
        "type": "javascript"
      },
      "code": {
        "_$expression_": "ctx?.[\"root\"]?.[\"fetch-user-001\"]?.error?.code || 'InternalServerError'",
        "hasErrors": false,
        "type": "javascript"
      },
      "message": {
        "_$expression_": "ctx?.[\"root\"]?.[\"fetch-user-001\"]?.error?.message || 'An unexpected error occurred'",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## Using Response Builder

### Workflow Structure
```json
[
  {
    "id": "operation-001",
    "type": "script",
    "label": "Perform Operation"
  },
  {
    "id": "response-builder-002",
    "_libRef": {
      "libNodeRefId": "@buildship-ecj697/response-builder"
    },
    "type": "script",
    "label": "Response Builder"
  },
  {
    "id": "output-003",
    "type": "output"
  }
]
```

### schema.json - Success Case
```json
{
  "nodeValues": {
    "response-builder-002": {
      "is_success": {
        "_$expression_": "ctx?.[\"root\"]?.[\"operation-001\"]?.success === true",
        "hasErrors": false,
        "type": "javascript"
      },
      "data": {
        "_$expression_": "[ctx?.[\"root\"]?.[\"operation-001\"]?.data]",
        "hasErrors": false,
        "type": "javascript"
      },
      "error_code": "null",
      "errors": {
        "_$expression_": "[]",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

### schema.json - Error Case
```json
{
  "nodeValues": {
    "response-builder-002": {
      "is_success": "false",
      "data": {
        "_$expression_": "[]",
        "hasErrors": false,
        "type": "javascript"
      },
      "error_code": {
        "_$expression_": "ctx?.[\"root\"]?.[\"operation-001\"]?.error?.code || 'InternalServerError'",
        "hasErrors": false,
        "type": "javascript"
      },
      "errors": {
        "_$expression_": "[ctx?.[\"root\"]?.[\"operation-001\"]?.error]",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## Best Practices

### ✅ DO:
1. **Use standard error structure** - Always include status, code, message
2. **Map database errors** - Convert DB error codes to HTTP status codes
3. **Include i18n keys** - Support internationalization from the start
4. **Use library nodes** - Leverage `@buildship-ecj697/errorresponsegenerator`
5. **Return field names** - For validation errors, specify which field failed
6. **Log errors properly** - Include error details for debugging
7. **Use response builder** - Standardize all API responses

### ❌ DON'T:
1. **Don't expose internal details** - Sanitize error messages for clients
2. **Don't return stack traces** - Log them, but don't send to clients
3. **Don't use magic numbers** - Use named error codes, not just status codes
4. **Don't skip error handling** - Always handle errors explicitly
5. **Don't mix error formats** - Be consistent across all endpoints

---

## HTTP Status Code Reference

### 2xx Success
- **200 OK**: Standard success response
- **201 Created**: Resource successfully created
- **204 No Content**: Success with no response body

### 4xx Client Errors
- **400 Bad Request**: Invalid request syntax or parameters
- **401 Unauthorized**: Authentication required or invalid
- **403 Forbidden**: Authenticated but insufficient permissions
- **404 Not Found**: Resource doesn't exist
- **409 Conflict**: Request conflicts with current state
- **422 Unprocessable Entity**: Validation failed

### 5xx Server Errors
- **500 Internal Server Error**: Unexpected server error
- **502 Bad Gateway**: Invalid response from upstream server
- **503 Service Unavailable**: Temporary unavailable (maintenance, overload)
- **504 Gateway Timeout**: Upstream server timeout

---

## Summary
- Use **standard error object structure**: status, code, message, field, i18n_key, details
- Leverage **library nodes**: `@buildship-ecj697/errorresponsegenerator` and `response-builder`
- Map **database error codes** to HTTP status codes
- Always include **i18n keys** for translation support
- Use **response builder** for consistent success/error format
- Return **field names** for validation errors
- **Never expose internal details** in client error messages
- Always **handle errors explicitly** - no silent failures
