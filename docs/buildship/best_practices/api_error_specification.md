# API Error Response Standard - Summary for BuildShip

## Core Principle
**One error code per HTTP status** - Specificity comes from `message` and `details` fields, not multiple error codes.

## Error Structure
```json
{
  "errors": [
    {
      "status": <number>,           // Required: HTTP status code
      "code": "<string>",            // Required: PascalCase error category
      "i18n_key": "<string>",        // Optional: e.g., "validation.email_invalid"
      "message": "<string>",         // Required: Human-readable English
      "field": "<string>",           // Optional: Field name (validation only)
      "details": {<object>}          // Optional: Additional context
    }
  ]
}
```

## 12 Standard Error Codes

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

## Key Guidelines

### Field Usage
- **field**: Use only for validation errors (400), dot notation for nested: `"workspace.region"`
- **i18n_key**: Include for user-facing errors needing translation; omit for system errors
- **details**: Add context like rate limits, constraints, resource IDs (never sensitive data)

### Common Patterns

**Validation (400)**
```json
{"status": 400, "code": "BadRequest", "i18n_key": "validation.email_invalid", 
 "message": "Email must be valid", "field": "email"}
```

**Authentication (401)**
```json
{"status": 401, "code": "Unauthorized", "i18n_key": "auth.token_expired",
 "message": "Session expired. Please login again"}
```

**Authorization (403)**
```json
{"status": 403, "code": "Forbidden", "i18n_key": "authz.insufficient_permissions",
 "message": "You lack required permissions", 
 "details": {"required_permissions": ["admin"]}}
```

**Conflict (409)**
```json
{"status": 409, "code": "Conflict", "i18n_key": "resource.already_exists",
 "message": "Email already registered", "field": "email"}
```

**Business Logic (422)**
```json
{"status": 422, "code": "UnprocessableEntity", "i18n_key": "order.insufficient_stock",
 "message": "Not enough items in stock",
 "details": {"requested": 10, "available": 7, "sku": "item-1"}}
```

**Rate Limit (429)**
```json
{"status": 429, "code": "TooManyRequests", "i18n_key": "rate_limit.exceeded",
 "message": "Too many requests",
 "details": {"limit": 100, "window": "1h", "retry_after_seconds": 3600}}
```

### Security Rules
**Never expose in production:**
- Internal paths/configurations
- Database schema details
- Stack traces
- Security tokens
- Sensitive user data

### PostgreSQL Error Mapping (Key Examples)
- **23505** (unique_violation) → 409 Conflict
- **23503** (foreign_key_violation) → 422 UnprocessableEntity
- **23502** (not_null_violation) → 400 BadRequest
- **42501** (insufficient_privilege) → 403 Forbidden
- **42P01** (undefined_table) → 404 NotFound
- **40001** (serialization_failure) → 409 Conflict
- **53300** (too_many_connections) → 429 TooManyRequests or 503 ServiceUnavailable
- **57014** (query_canceled due to timeout) → 504 GatewayTimeout

### i18n_key Categories
- `auth.*` - Authentication errors
- `authz.*` - Authorization errors  
- `validation.*` - Input validation
- `order.*` - Order errors
- `resource.*` - Resource state errors
- `rate_limit.*` - Rate limiting
- `system.*` - System-level errors

**Always return errors as arrays** even for single errors for consistency and extensibility.