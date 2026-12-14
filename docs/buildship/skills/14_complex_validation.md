# SKILL 14: Complex Validation Patterns (COMPLETE)

## Overview
This skill covers robust validation patterns including dynamic and hardcoded Zod schemas, input sanitization, security threat detection (8 categories), profanity checking, field filtering, and error formatting.

**Example Nodes:**
- `validate-profile-payload` (update-profile) - Dynamic Zod schema
- `validate-order-payload` (create-checkout) - Hardcoded Zod schema
- `validate-inputs` - Security validation & threat detection
- `profanity-check` - Content moderation

---

## Pattern 1: Dynamic Zod Schema Generation

**Example: `validate-profile-payload` (update-profile workflow)**

### Field Definition Structure
```typescript
interface FieldDefinition {
  field: string;          // Field name in payload
  required: boolean;      // Whether field is mandatory
  type: string;          // Validation type (name, iso_date, email, etc.)
}
```

### Complete Type Conversion Function
```typescript
import { z } from "zod";

const convertFieldTypeToZod = ({type, required}: Omit<FieldDefinition, "field">) => {
  const field_types = {
    string: z.string(),
    number: z.number(),
    boolean: z.boolean(),
    url: z.string().url(),
    date: z.string().date(),
    time: z.string().time(),
    
    role: z.enum(["member", "admin"]),
    
    region_code: z.string().regex(/^[a-z]{2}$/),
    
    language: z.string().regex(/^[a-z]{2}$/, "Language must be a valid 2-letter code."),
    
    name: z.string()
      .trim()
      .min(1, "Name is required")
      .max(80, "Name too long")
      .regex(/^[\p{L}\s'",""''.\\-]+$/u, "Invalid characters"),
    
    iso_date: z.string()
      .regex(/^\d{4}-\d{2}-\d{2}$/, "Date must be in YYYY-MM-DD format")
  };

  const key = type as keyof typeof field_types;
  
  if (!field_types[key]) {
    throw new Error(`Unsupported type: ${type}`);
  }
  
  return required ? field_types[key] : field_types[key].optional();
};
```

### Generate Schema Function
```typescript
const generateSchema = (field_definitions: FieldDefinition[]) => {
  let schema: Record<string, any> = {};
  
  field_definitions.forEach((f) => {
    schema[f.field] = convertFieldTypeToZod({
      type: f.type,
      required: f.required,
    });
  });
  
  return z.object(schema).strip(); // .strip() removes unknown fields
};
```

### Usage in Workflow Node
```typescript
export default async function validatePayload(
  { field_definitions, payload }: NodeInputs,
  { logging, env }: NodeScriptOptions
): NodeOutput {
  const schema = generateSchema(field_definitions);
  const { success: is_valid, error, data } = schema.safeParse(payload);
  
  return {
    is_valid,
    errors: constructError(error),
    payload: data ?? payload
  };
}
```

### Passing Field Definitions in schema.json
```json
{
  "validate-node-uuid": {
    "field_definitions": {
      "_$expression_": "[\n  { field: 'display_name', required: true, type: 'name' },\n  { field: 'preferred_locale', required: false, type: 'language' },\n  { field: 'joined_on', required: false, type: 'iso_date' }\n]",
      "hasErrors": false,
      "type": "javascript"
    },
    "payload": {
      "_$keys": ["inputs", "body"]
    }
  }
}
```

---

## Pattern 2: Hardcoded Zod Schema

**Example: `validate-order-payload` (create-checkout workflow)**

### When to Use
- Validation rules are **fixed** and known at development time
- No need for dynamic field configuration
- Simpler and more explicit

### Implementation
```typescript
import { z } from "zod";

// Direct schema definition (not dynamic)
const schema = z.object({
  order_id: z.string().uuid("Order ID must be a valid UUID"),
  operation: z.enum(["PLACE", "CANCEL"], {
    errorMap: () => ({ message: "Operation must be either PLACE or CANCEL" })
  }),
  sku: z.string().min(1, "Item code is required"),
  theme: z.string().optional()
});

export default async function validatePayload(
  { payload }: NodeInputs,
  { logging, env }: NodeScriptOptions
): NodeOutput {
  const { success: is_valid, error, data } = schema.safeParse(payload);
  
  return {
    is_valid,
    errors: constructError(error),
    payload: data ?? payload
  };
}
```

### Comparison: Dynamic vs Hardcoded

| Aspect | Dynamic Schema | Hardcoded Schema |
|--------|----------------|------------------|
| **Use Case** | Field definitions vary or come from config | Validation rules are fixed |
| **Flexibility** | High - can change at runtime | Low - must redeploy to change |
| **Complexity** | Higher - requires field definition parsing | Lower - direct and explicit |
| **Performance** | Slightly slower (schema generation) | Faster (pre-compiled) |
| **Maintainability** | Centralized field definitions | Scattered across nodes |
| **Example** | Profile updates (many optional fields) | API request validation (fixed structure) |

---

## Pattern 3: Zod Error Formatting

### Complete Error Constructor
```typescript
const constructError = (zod_errors?: z.ZodError<{ [x: string]: any }>) => {
  const errors = zod_errors?.issues.map((issue) => {
    const { code } = issue;
    const field = issue.path[0];
    
    let message = "";
    
    switch (code) {
      case "invalid_type":
        if (issue.received === "undefined") {
          message = `${field} is required`;
        } else {
          message = `${field} must be a ${issue.expected}`;
        }
        break;
        
      case "invalid_enum_value":
        message = `${field} ${listValidValues(issue.options ?? [])}`;
        break;
        
      case "invalid_string":
        if (issue.validation === "email") {
          message = `${field} must be a valid email address`;
        } else if (issue.validation === "url") {
          message = `${field} must be a valid URL`;
        } else if (issue.validation === "uuid") {
          message = `${field} must be a valid UUID`;
        } else {
          message = `${field} is invalid`;
        }
        break;
        
      case "too_small":
        if (issue.type === "string") {
          message = `${field} must be at least ${issue.minimum} character(s) long`;
        } else if (issue.type === "number") {
          message = `${field} must be greater than or equal to ${issue.minimum}`;
        } else {
          message = `${field} has too few elements`;
        }
        break;
        
      case "too_big":
        if (issue.type === "string") {
          message = `${field} must be at most ${issue.maximum} character(s) long`;
        } else if (issue.type === "number") {
          message = `${field} must be less than or equal to ${issue.maximum}`;
        } else {
          message = `${field} has too many elements`;
        }
        break;
        
      case "invalid_date":
        message = `${field} must be a valid date`;
        break;
        
      case "custom":
        message = issue.message || `${field} is invalid`;
        break;
        
      default:
        message = `${field} is invalid`;
    }
    
    return {
      status: 400,
      code: "ValidationError",
      field,
      message
    };
  });
  
  return errors;
};

function listValidValues(enum_values: (string | number)[]): string {
  if (enum_values.length === 2) {
    return `must be either ${enum_values[0]} or ${enum_values[1]}`;
  } else if (enum_values.length > 2) {
    const last_value = enum_values[enum_values.length - 1];
    const first_values = enum_values.slice(0, -1).join(", ");
    return `must be ${first_values} or ${last_value}`;
  } else {
    return `must be a valid option`;
  }
}
```

### Example Error Output
```json
{
  "is_valid": false,
  "errors": [
    {
      "status": 400,
      "code": "ValidationError",
      "field": "order_id",
      "message": "order_id must be a valid UUID"
    },
    {
      "status": 400,
      "code": "ValidationError",
      "field": "operation",
      "message": "operation must be either PLACE or CANCEL"
    }
  ]
}
```

---

## Pattern 4: Field Filtering (Exclusion Pattern)

**Example: `validate-profile-payload`**

### Why Field Filtering?
- Certain fields (email, phone) are validated separately by different services
- Prevents duplicate validation
- Allows different validation rules for different field categories
- Supports partial validation (validate only subset of fields)

### Implementation
```typescript
// Define excluded field types and field names
const EXCLUDED_FIELD_TYPES = new Set([
  'email', 
  'phone_calling_code', 
  'phone_national_format', 
  'phone_region_code'
]);

const EXCLUDED_FIELD_NAMES = new Set([
  'email',
  'phone_calling_code', 
  'phone_national_format', 
  'phone_region_code',
  'locale'
]);

// Filter field definitions to exclude certain fields
const filterFieldDefinitions = (field_definitions: FieldDefinition[]): FieldDefinition[] => {
  return field_definitions.filter(def => {
    const isExcludedType = EXCLUDED_FIELD_TYPES.has(def.type);
    const isExcludedName = EXCLUDED_FIELD_NAMES.has(def.field);
    return !isExcludedType && !isExcludedName;
  });
};

// Filter payload to exclude certain fields
const filterPayload = (
  payload: Record<string, any>, 
  field_definitions: FieldDefinition[]
): Record<string, any> => {
  const filteredPayload: Record<string, any> = {};
  
  // Create a set of excluded field names
  const excludedFieldNames = new Set(
    field_definitions
      .filter(def => EXCLUDED_FIELD_TYPES.has(def.type) || EXCLUDED_FIELD_NAMES.has(def.field))
      .map(def => def.field)
  );
  
  // Include all fields that are not in the excluded list
  Object.keys(payload).forEach(key => {
    if (!excludedFieldNames.has(key) && !EXCLUDED_FIELD_NAMES.has(key)) {
      filteredPayload[key] = payload[key];
    }
  });
  
  return filteredPayload;
};

// Usage
const filteredFieldDefinitions = filterFieldDefinitions(field_definitions);
const filteredPayload = filterPayload(payload, field_definitions);
const schema = generateSchema(filteredFieldDefinitions);
const { success: is_valid, error, data } = schema.safeParse(filteredPayload);
```

---

## Pattern 5: Input Sanitization & Security Validation

**From `validate-inputs` - COMPLETE IMPLEMENTATION**

### A. Threat Detection Categories (8 Categories)

```typescript
const threatPatterns = {
  // 1. Path traversal attacks
  pathTraversal: [
    /\.\.[\/\\]/g,
    /\.\.[\/\\]?$/,
    /[\/\\]\.\.[\/\\]/g,
    /%2e%2e[\/\\]/gi,
    /\.\\.%2f/gi,
    /\.\\.%5c/gi,
    /%252e%252e/gi,
    /\\/g
  ],
  
  // 2. LDAP injection
  ldapInjection: [
    /\*\)\(objectClass=/i,
    /\)\(\!/,
    /\|\(objectClass=/i,
    /\&\(objectClass=/i,
    /\(\|\(/,
    /\(\&\(/
  ],
  
  // 3. SQL injection patterns
  sqlInjection: [
    /(\bunion\b.*\bselect\b)|(\bselect\b.*\bunion\b)/i,
    /(\bor\b\s+\d+\s*=\s*\d+)|(\band\b\s+\d+\s*=\s*\d+)/i,
    /'(\s*or\s*'?\d+)/i,
    /;\s*(drop|delete|insert|update|create|alter)\b/i,
    /--/,
    /\/\*.*\*\//,
    /xp_/i
  ],
  
  // 4. Command injection
  commandInjection: [
    /[;&|`$<>]/,
    /\$\([^)]*\)/,
    /`[^`]*`/,
    /\|\|/,
    /&&/
  ],
  
  // 5. NoSQL injection
  noSqlInjection: [
    /\$where/i,
    /\$ne/i,
    /\$gt/i,
    /\$lt/i,
    /\$regex/i
  ],
  
  // 6. Null bytes and control characters
  nullBytesAndControl: [
    /\0/,
    /[\x00-\x08\x0B-\x0C\x0E-\x1F\x7F]/
  ],
  
  // 7. Script/code patterns (XSS)
  scriptPatterns: [
    /<script[\s\S]*?>/i,
    /javascript:/i,
    /on\w+\s*=/i,
    /<iframe/i,
    /eval\s*\(/i,
    /expression\s*\(/i
  ],
  
  // 8. File system patterns
  fileSystem: [
    /\/etc\/passwd/i,
    /\/etc\/shadow/i,
    /windows[\/\\]win\.ini/i,
    /windows[\/\\]system32/i,
    /boot\.ini/i,
    /\/proc\//i,
    /\/var\//i
  ]
};
```

### B. Threat Detection Function
```typescript
detectThreats(input: string) {
  if (typeof input !== 'string') return { isThreat: false, threats: [] };
  
  const detectedThreats = [];
  
  // Check each threat category
  for (const [category, patterns] of Object.entries(this.threatPatterns)) {
    for (const pattern of patterns) {
      if (pattern.test(input)) {
        detectedThreats.push(category);
        break; // Move to next category once found
      }
    }
  }
  
  // Check for excessive repetition of special characters
  const specialCharRepetition = /([^a-zA-Z0-9\s])\1{5,}/;
  if (specialCharRepetition.test(input)) {
    detectedThreats.push('excessiveRepetition');
  }
  
  // Check for suspicious length with special characters
  const specialCharCount = (input.match(/[^a-zA-Z0-9\s]/g) || []).length;
  const specialCharRatio = specialCharCount / input.length;
  if (input.length > 50 && specialCharRatio > 0.3) {
    detectedThreats.push('suspiciousCharacterRatio');
  }
  
  return {
    isThreat: detectedThreats.length > 0,
    threats: [...new Set(detectedThreats)] // Remove duplicates
  };
}
```

### C. Sanitization with sanitize-html
```typescript
import sanitizeHtml from 'sanitize-html';

// Strict sanitization (default)
const sanitizeOptions = {
  allowedTags: [],                   // No HTML tags allowed
  allowedAttributes: {},             // No attributes allowed
  disallowedTagsMode: 'discard',    // Remove disallowed tags
  allowedSchemes: [],                // No URL schemes allowed
  allowedSchemesAppliedToAttributes: [],
  allowProtocolRelative: false,      // No protocol-relative URLs
  enforceHtmlBoundary: false
};

// Permissive sanitization (for address fields)
const sanitizeOptionsPermissive = {
  allowedTags: [],
  allowedAttributes: {},
  disallowedTagsMode: 'discard',
  allowedSchemes: [],
  allowedSchemesAppliedToAttributes: [],
  allowProtocolRelative: false,
  enforceHtmlBoundary: false,
  textFilter: function(text) {
    // Allow common address characters
    return text.replace(/[^\w\s\-.,#\/()]/g, '');
  }
};

sanitize(input: string, permissive = false) {
  if (typeof input !== 'string') return input;
  
  let trimmedInput = this.trimString(input);
  const options = permissive ? this.sanitizeOptionsPermissive : this.sanitizeOptions;
  const sanitized = sanitizeHtml(trimmedInput, options);
  
  return sanitized.trim();
}
```

### D. Permissive Fields (Address Fields)
```typescript
const PERMISSIVE_FIELDS = [
  'address_line_1', 
  'address_line_2', 
  'address_city', 
  'address_state',
  'region'
];

const isPermissiveField = PERMISSIVE_FIELDS.includes(fieldName);

// Additional check for permissive fields (still block dangerous chars)
if (isPermissiveField) {
  const dangerousCharsInAddress = /[<>{}[\]\\]/;
  if (dangerousCharsInAddress.test(trimmedValue)) {
    result.isValid = false;
    result.threatDetected = true;
    result.errors.push(
      ErrorFormatter.formatValidationError(
        fieldName,
        `${fieldName} contains invalid characters`,
        { invalid_characters: '<>{}[]\\' }
      )
    );
    return result;
  }
}

const sanitizedValue = this.sanitize(trimmedValue, isPermissiveField);
```

### E. XSS Detection
```typescript
// Check if input was modified during sanitization
isSuspicious(input: string): boolean {
  if (typeof input !== 'string') return false;
  
  const sanitized = this.sanitize(input);
  
  // If sanitization changed the content significantly, it's suspicious
  return input.trim() !== sanitized || input.length > sanitized.length + 10;
}

// Usage in validation
if (this.isSuspicious(value)) {
  result.xssDetected = true;
  result.isValid = false;
  result.errors.push(
    ErrorFormatter.formatValidationError(
      fieldName,
      `${fieldName} contains potentially malicious content (XSS) and has been rejected`,
      { reason: 'xss_detected' }
    )
  );
}
```

---

## Pattern 6: Profanity/Content Moderation

**From `profanity-check`**

### NPM Dependencies
```json
{
  "dependencies": {
    "obscenity": "^0.2.0",
    "leo-profanity": "^1.7.0"
  }
}
```

### Implementation
```typescript
import { RegExpMatcher, englishDataset, englishRecommendedTransformers } from "obscenity";
import leoProfanity from "leo-profanity";

export default async function checkProfanity(
  { nickname }: { nickname: string }
): Promise<{ is_valid: boolean; errors?: any[] }> {
  // Prepare profanity matchers
  const matcher = new RegExpMatcher({
    ...englishDataset.build(),
    ...englishRecommendedTransformers
  });
  leoProfanity.loadDictionary("en");
  
  const original = nickname.toLowerCase();
  // Trim leading/trailing underscores, dots, or dashes
  const trimmed = original.replace(/^[_\.\-]+|[_\.\-]+$/g, "");
  
  let isBanned = false;
  
  // 1) Check against obscenity: exact match
  const matches = matcher.getAllMatches(trimmed);
  if (matches.some(m => m.matchedWord === trimmed)) {
    isBanned = true;
  }
  
  // 2) Check against leo-profanity: exact match
  if (leoProfanity.list().some(word => word === trimmed)) {
    isBanned = true;
  }
  
  // 3) Optional: add custom banned words
  const customBanned = ["retard"]; // Add explicitly if needed
  if (customBanned.includes(trimmed)) {
    isBanned = true;
  }
  
  if (isBanned) {
    return {
      is_valid: false,
      errors: [
        {
          status: 400,
          code: "InvalidNickname",
          message: "Nickname is not allowed."
        }
      ]
    };
  }
  
  return { is_valid: true };
}
```

### Usage in Workflow
```json
{
  "branch-check-profanity": {
    "condition": {
      "_$expression_": "ctx?.[\"root\"]?.[\"profanity-check-node\"]?.is_valid === true",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

---

## Pattern 7: Validation Result Structure

### Standard Output Format
```typescript
interface ValidationOutput {
  is_valid: boolean;
  errors: Array<{
    status: number;          // HTTP status code (usually 400)
    code: string;           // Error code (e.g., "ValidationError", "BadRequest")
    field: string;          // Field name that failed validation
    message: string;        // Human-readable error message
    i18n_key?: string;      // Optional: i18n translation key
    details?: object;       // Optional: additional context
  }>;
  payload: Record<string, any>;  // Sanitized/validated payload
  warnings?: string[];           // Optional: non-blocking warnings
}
```

### Example Success Response
```json
{
  "is_valid": true,
  "errors": [],
  "payload": {
    "display_name": "Ada",
    "joined_on": "2024-05-15"
  }
}
```

### Example Error Response
```json
{
  "is_valid": false,
  "errors": [
    {
      "status": 400,
      "code": "ValidationError",
      "field": "joined_on",
      "message": "Date must be in YYYY-MM-DD format.",
      "i18n_key": "validation.date_format"
    },
    {
      "status": 400,
      "code": "BadRequest",
      "field": "nickname",
      "message": "nickname contains potentially malicious content (XSS)",
      "i18n_key": "validation.xss_detected",
      "details": {
        "reason": "xss_detected"
      }
    }
  ],
  "payload": {
    "display_name": "Ada",
    "joined_on": "not-a-date",
    "nickname": "<script>alert('xss')</script>"
  }
}
```

---

## Complete Validation Workflow Example

### nodes.json
```json
[
  {
    "id": "validate-security-001",
    "type": "script",
    "label": "Validate Security (Threat Detection)"
  },
  {
    "id": "branch-security-002",
    "type": "branch",
    "label": "Check Security Valid",
    "condition": true,
    "then": [
      {
        "id": "validate-schema-003",
        "type": "script",
        "label": "Validate Schema (Zod)"
      },
      {
        "id": "branch-schema-004",
        "type": "branch",
        "label": "Check Schema Valid",
        "condition": true,
        "then": [
          {
            "id": "check-profanity-005",
            "type": "script",
            "label": "Check Profanity"
          },
          {
            "id": "branch-profanity-006",
            "type": "branch",
            "label": "Check Profanity Valid",
            "condition": true,
            "then": [
              {
                "id": "process-data-007",
                "type": "script",
                "label": "Process Data"
              }
            ],
            "else": [
              {
                "id": "error-profanity-008",
                "type": "script",
                "label": "Format Profanity Error"
              }
            ]
          }
        ],
        "else": [
          {
            "id": "error-schema-009",
            "type": "script",
            "label": "Format Schema Error"
          }
        ]
      }
    ],
    "else": [
      {
        "id": "error-security-010",
        "type": "script",
        "label": "Format Security Error"
      }
    ]
  }
]
```

---

## Best Practices

### ✅ DO:
1. **Use dynamic schemas** for flexible validation (profile updates, configurable fields)
2. **Use hardcoded schemas** for fixed API contracts (order requests, authentication)
3. **Always sanitize before validation** - Threat detection first, then schema validation
4. **Check for profanity** in user-generated content (nicknames, comments)
5. **Use permissive validation** for address fields (allow more characters)
6. **Return detailed errors** with field names and i18n keys
7. **Filter excluded fields** to prevent duplicate validation
8. **Log security threats** for monitoring and analysis

### ❌ DON'T:
1. **Don't skip sanitization** - Even trusted inputs should be sanitized
2. **Don't trust client-side validation** - Always validate on server
3. **Don't expose internal errors** - Use i18n keys for user-facing messages
4. **Don't validate excluded fields** - Filter them out first
5. **Don't block legitimate addresses** - Use permissive mode for address fields
6. **Don't forget XSS detection** - Check if sanitization modified input significantly
7. **Don't mix validation concerns** - Separate security, schema, and content checks

---

## Summary
- **Pattern 1**: Dynamic Zod schema generation for flexible validation
- **Pattern 2**: Hardcoded Zod schema for fixed API contracts
- **Pattern 3**: Comprehensive Zod error formatting with human-readable messages
- **Pattern 4**: Field filtering to prevent duplicate validation
- **Pattern 5**: 8-category threat detection with sanitization (Path Traversal, SQL Injection, LDAP, Command, NoSQL, Null Bytes, XSS, File System)
- **Pattern 6**: Profanity checking with dual libraries (obscenity + leo-profanity)
- **Pattern 7**: Standardized validation result structure

These patterns can be adapted to any BuildShip project.
