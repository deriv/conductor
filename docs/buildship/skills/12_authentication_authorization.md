# SKILL 12: Authentication & Authorization Patterns

## Overview
This skill covers standard authentication flows, M2M token validation, token generation with caching, and authorization patterns used in production BuildShip workflows.

---

## M2M Token Validation Pattern

### Standard Authentication Flow (Complete 10-Step Pattern)
This is the **REQUIRED** flow for ALL protected API endpoints:

```
Step 1: Check Authorization Header Exists
  ↓
Step 2: Validate M2M Token (call-workflow: YOUR_VALIDATE_TOKEN_WF_ID)
  ↓
Step 3: Branch: Is Valid Token?
  ├─ NO → Error Response Generator → Output (401)
  └─ YES → Continue
      ↓
Step 4: Check x-client-id Header Exists
  ↓
Step 5: Branch: Has Client ID?
  ├─ NO → Error Response Generator → Output (401)
  └─ YES → Continue
      ↓
Step 6: Extract Headers (call-workflow: YOUR_EXTRACT_HEADERS_WF_ID)
  ↓
Step 7: Set Client ID Variable (set-variable node)
  ↓
Step 8: Branch: Client ID Not Null?
  ├─ NO → Error Response Generator → Output (401)
  └─ YES → Continue to Business Logic
      ↓
Step 9: Business Logic
  ↓
Step 10: Return Response
```

---

## M2M Token Validation - Critical Configuration

### ⚠️ MANDATORY: Call-Workflow Configuration Requirements

**All call-workflow nodes for M2M token validation MUST include these elements in schema.json:**

1. **_$bsAwait_ Property (CRITICAL)**
2. **Correct trigger input access** (using `request` level)
3. **Array format for allowed_scopes** (array of expression objects)

### Complete Configuration Example

```json
{
  "nodeValues": {
    "validate-m2m-token-node-id": {
      "_$bsAwait_": true,  // ✅ REQUIRED - wait for validation to complete
      "token": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization",
        "hasErrors": false,
        "type": "javascript"
      },
      "allowed_scopes": [
        {
          "_$expression_": "\"users:read\"",
          "hasErrors": false,
          "type": "javascript"
        }
      ]
    }
  }
}
```

### Key Requirements

**1. _$bsAwait_: true**
- ✅ MANDATORY for synchronous execution
- ✅ Ensures workflow waits for validation to complete
- ❌ Without it, workflow may proceed before validation finishes
- ❌ Causes race conditions and undefined behavior

**2. Token Access from Trigger**
- ✅ CORRECT: `ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization`
- ❌ WRONG: `ctx?.[\"root\"]?.[\"inputs\"]?.headers?.authorization` (missing `request` level)

**3. Allowed Scopes Format**
- ✅ CORRECT: Array of expression objects
- ❌ WRONG: Single expression with array string

```json
// ✅ CORRECT
"allowed_scopes": [
  {
    "_$expression_": "\"users:read\"",
    "hasErrors": false,
    "type": "javascript"
  }
]

// ❌ WRONG
"allowed_scopes": {
  "_$expression_": "[\"users:read\"]",
  "hasErrors": false,
  "type": "javascript"
}
```

### Multiple Scopes Example

```json
{
  "validate-m2m-token-node": {
    "_$bsAwait_": true,
    "token": {
      "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization",
      "hasErrors": false,
      "type": "javascript"
    },
    "allowed_scopes": [
      {
        "_$expression_": "\"users:read\"",
        "hasErrors": false,
        "type": "javascript"
      },
      {
        "_$expression_": "\"users:write\"",
        "hasErrors": false,
        "type": "javascript"
      }
    ]
  }
}
```

---

## Accessing M2M Validation Output

### ⚠️ CRITICAL: Call-workflow outputs are accessed DIRECTLY (NOT wrapped in .output)

The M2M validation workflow returns these properties at the root level:
- `is_valid_token` (boolean) - Whether token is valid
- `access_token` (string) - The validated M2M token
- `error` (string) - Error message if validation failed

### ✅ CORRECT Access Patterns

**In Branch Conditions:**
```json
{
  "branch-node-id": {
    "condition": {
      "_$expression_": "ctx?.[\"root\"]?.[\"validate-m2m-node-id\"]?.is_valid_token",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Passing Token to API Calls:**
```json
{
  "api-call-node-id": {
    "authorization": {
      "_$expression_": "\"Bearer \" + ctx?.[\"root\"]?.[\"validate-m2m-node-id\"]?.access_token",
      "hasErrors": false,
      "type": "javascript"
    }
  }
}
```

**Using _$keys_ for Script Nodes:**
```json
{
  "script-node-id": {
    "m2m_token": {
      "_$keys_": ["validate-m2m-node-id", "access_token"],
      "type": "path"
    }
  }
}
```

### ❌ Common Mistakes

**Mistake 1: Using .output wrapper**
```json
// ❌ WRONG - Call-workflow outputs are NOT wrapped in .output
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.output.is_valid_token"
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.output.access_token"

// ✅ CORRECT - Access properties directly
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.is_valid_token"
"ctx?.[\"root\"]?.[\"validate-m2m-node\"]?.access_token"
```

**Mistake 2: Using .output with _$keys_**
```json
// ❌ WRONG
{
  "_$keys_": ["validate-m2m-node", "output", "access_token"],
  "type": "path"
}

// ✅ CORRECT
{
  "_$keys_": ["validate-m2m-node", "access_token"],
  "type": "path"
}
```

---

## Step 1: Check Authorization Header Exists

### nodes.json
```json
{
  "id": "branch-check-auth-header-001",
  "type": "branch",
  "label": "Check Authorization Header",
  "condition": true
}
```

### schema.json
```json
{
  "nodeValues": {
    "branch-check-auth-header-001": {
      "condition": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"request\"].headers?.authorization !== undefined",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

**Note:** The `request` level is REQUIRED when accessing trigger inputs (see Skill 23).

---

## Step 2: Validate M2M Token

### nodes.json
```json
{
  "id": "validate-token-001",
  "type": "call-workflow",
  "label": "Validate M2M Token",
  "workflowId": "YOUR_VALIDATE_TOKEN_WF_ID",
  "inputs": {
    "properties": {
      "token": {
        "type": "string",
        "buildship": {"sensitive": true}
      },
      "allowed_scopes": {
        "type": "array"
      }
    },
    "required": ["token", "allowed_scopes"]
  }
}
```

### schema.json
```json
{
  "nodeValues": {
    "validate-token-001": {
      "token": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.headers?.authorization",
        "hasErrors": false,
        "type": "javascript"
      },
      "allowed_scopes": {
        "_$expression_": "[\"read:accounts\", \"write:profile\"]",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

### Expected Output
```javascript
{
  is_valid_token: boolean,
  status: number,
  data: {
    claims: {
      client_id: string,
      scope: string,
      exp: number,
      iat: number
    }
  }
}
```

---

## Step 3: Branch on Token Validity

### nodes.json
```json
{
  "id": "branch-auth-002",
  "type": "branch",
  "label": "Check Token Valid",
  "condition": true,
  "then": [
    {
      "id": "extract-headers-003",
      "type": "call-workflow",
      "label": "Extract Headers"
    }
  ],
  "else": [
    {
      "id": "error-unauthorized-004",
      "type": "script",
      "label": "Format 401 Error"
    },
    {
      "id": "output-error-005",
      "type": "output"
    }
  ]
}
```

### schema.json
```json
{
  "nodeValues": {
    "branch-auth-002": {
      "condition": {
        "_$expression_": "ctx?.[\"root\"]?.[\"validate-token-001\"]?.is_valid_token === true",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## Step 4: Check x-client-id Header Exists

### nodes.json
```json
{
  "id": "branch-check-client-id-header-003",
  "type": "branch",
  "label": "Check x-client-id Header",
  "condition": true
}
```

### schema.json
```json
{
  "nodeValues": {
    "branch-check-client-id-header-003": {
      "condition": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.headers?.['x-client-id'] !== undefined",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## Step 5: Branch: Has Client ID?

This step branches based on whether the x-client-id header exists. If not, return 401.

---

## Step 6: Extract Headers

### Pattern
```json
{
  "id": "extract-headers-003",
  "type": "call-workflow",
  "label": "Extract Headers",
  "workflowId": "YOUR_EXTRACT_HEADERS_WF_ID",
  "inputs": {
    "properties": {
      "headers": {
        "type": "object"
      }
    }
  }
}
```

### Input Binding
```json
{
  "nodeValues": {
    "extract-headers-003": {
      "headers": {
        "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.headers",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

### Expected Output
```javascript
{
  client_id: string,
  trace: {
    x_trace_id: string,
    x_staff: boolean,
    x_app: string
  }
}
```

---

## Step 7: Set Client ID as Variable

### nodes.json
```json
{
  "id": "set-client-id-004",
  "type": "set-variable",
  "label": "Set Client ID",
  "inputs": {
    "properties": {
      "name": {
        "type": "string",
        "buildship": {"index": 0}
      },
      "value": {
        "type": "string",
        "buildship": {"index": 1}
      }
    },
    "required": ["name", "value"]
  }
}
```

### schema.json
```json
{
  "nodeValues": {
    "set-client-id-004": {
      "name": "client_id",
      "value": {
        "_$expression_": "ctx?.[\"root\"]?.[\"extract-headers-003\"]?.client_id",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## Step 8: Check Client ID Exists

### nodes.json
```json
{
  "id": "branch-client-id-005",
  "type": "branch",
  "label": "Check Client ID",
  "condition": true,
  "then": [
    {
      "id": "process-request-006",
      "type": "script",
      "label": "Process Request"
    }
  ],
  "else": [
    {
      "id": "error-bad-request-007",
      "type": "script",
      "label": "Format 400 Error"
    }
  ]
}
```

### schema.json
```json
{
  "nodeValues": {
    "branch-client-id-005": {
      "condition": {
        "_$expression_": "ctx?.[\"root\"]?.[\"state\"]?.[\"client_id\"] !== null && ctx?.[\"root\"]?.[\"state\"]?.[\"client_id\"] !== undefined",
        "hasErrors": false,
        "type": "javascript"
      }
    }
  }
}
```

---

## M2M Token Generation Pattern

### Advanced Caching Strategy (Complete Implementation)

**From `request-m2m-token`:**

BuildShip uses a **dual-layer caching** approach for M2M tokens:

1. **Layer 1**: LRU in-memory cache (fast, instance-specific, max 500 entries)
2. **Layer 2**: Upstash Redis (distributed, cross-instance)

### Dual-Layer Caching Implementation

```typescript
import { LRUCache } from "lru-cache";
import { Redis } from "@upstash/redis";

// Layer 1: LRU In-Memory Cache
global.m2mTokenCache = new LRUCache<string, CacheEntry>({
  max: 500,                              // Store up to 500 token combinations
  ttl: 3600000 - CACHE_TTL_BUFFER_MS,   // 1 hour TTL with 30s buffer
  allowStale: false,
  updateAgeOnGet: false,
  updateAgeOnHas: false
});

// Layer 2: Upstash Redis (Distributed)
const redis = new Redis({
  url: upstash_url,
  token: upstash_token
});
```

### Cache Key Generation (Scope-Based)

```typescript
const SCOPE_DELIMITER = "::";

function generateCacheKey(
  cache_id: string,
  client_id: string,
  scopes: string[]
): string {
  // Example: "prod::client-123::scope1::scope2::scope3"
  return `${cache_id}::${client_id}::${scopes.join(SCOPE_DELIMITER)}`;
}

// CRITICAL: Scopes are ALWAYS sorted for consistent cache keys
const requested_scopes = scope.trim().split(/\s+/).sort();
const cache_key = generateCacheKey(cache_id, client_id, requested_scopes);
```

**Example**:
```typescript
// Input: "write:profile read:accounts api:public"
const requested_scopes = "write:profile read:accounts api:public"
  .trim()
  .split(/\s+/)
  .sort();
// Result: ["api:public", "read:accounts", "write:profile"]

generateCacheKey("prod", "your-app", requested_scopes)
// Returns: "prod::your-app::api:public::read:accounts::write:profile"
```

---

## Token Expiry Buffer (30 Second Safety Margin)

### Pattern
```typescript
const CACHE_TTL_BUFFER_MS = 30000; // 30 seconds

function calculateExpiresAt(expires_in: number): number {
  return Date.now() + expires_in * 1000 - CACHE_TTL_BUFFER_MS;
}

// Upstash expiry also includes buffer
const expiry_seconds = Math.max(1, token_data.expires_in - 30);
await redis.setex(cache_key, expiry_seconds, JSON.stringify(token_data));
```

**Why**: Prevents race conditions where a token expires between cache retrieval and usage. The 30-second buffer ensures tokens are refreshed before they expire.

---

## Race Condition Prevention (Request Deduplication)

### Global Pending Requests Map
```typescript
// Global pending requests map (prevents duplicate token fetches)
global.m2mPendingRequests = new Map<string, Promise<TokenData>>();

// Check for existing request
const existingRequest = pendingRequests.get(cache_key);
if (existingRequest) {
  logging.log(`Waiting for pending token request for key: ${cache_key}`);
  return await existingRequest; // Wait for existing request instead of creating new one
}

// Store new request promise
const tokenRequestPromise = fetchAndCacheToken(...);
pendingRequests.set(cache_key, tokenRequestPromise);

// Clean up after completion
try {
  return await tokenRequestPromise;
} finally {
  pendingRequests.delete(cache_key);
}
```

**Purpose**: Prevents multiple simultaneous requests for the same token. If two requests for the same token come in at the same time, the second request waits for the first one instead of creating a duplicate fetch.

---

## Upstash Fallback Pattern

### Complete Cache Flow
```typescript
// 1. Check LRU cache first (fastest)
const cached_token = findValidCachedToken(cache, cache_key);
if (cached_token) {
  logging.log(`Using LRU cached token`);
  return cached_token; // Fastest path
}

// 2. Check Upstash (distributed cache)
const upstash_token_data = await getTokenFromUpstash(redis, cache_key, logging);
if (upstash_token_data) {
  logging.log(`Using Upstash cached token, storing in LRU`);
  // Store in LRU for faster future access
  cache.set(cache_key, {token_data: upstash_token_data, cached_at: Date.now()});
  return upstash_token_data;
}

// 3. Fetch new token from Auth0
logging.log(`No cached token found, fetching new token`);
const new_token = await fetchNewToken(...);

// 4. Store in BOTH caches
cache.set(cache_key, {token_data: new_token, cached_at: Date.now()});
await saveTokenToUpstash(redis, cache_key, new_token, logging);

return new_token;
```

---

## Retry Logic with Exponential Backoff

### Implementation
```typescript
const MAX_RETRIES = 2;
const RETRY_DELAY_MS = 25; // 25ms base delay

class RetryFetcher implements Fetcher {
  async fetch(uri: string): Promise<ArrayBuffer> {
    let lastError: any;
    
    for (let attempt = 0; attempt <= MAX_RETRIES; attempt++) {
      try {
        const response = await fetch(uri);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return await response.arrayBuffer();
      } catch (error) {
        lastError = error;
        if (attempt === MAX_RETRIES) break;
        
        // Exponential backoff: 25ms, 50ms
        await new Promise((r) => setTimeout(r, RETRY_DELAY_MS * (attempt + 1)));
      }
    }
    throw lastError;
  }
}
```

---

## Scope Matching Pattern

### Sorting Scopes for Consistency
```typescript
// Input: "write:profile read:accounts write:accounts"
const requested_scopes = scope.trim().split(/\s+/).sort();
// Result: ["read:accounts", "write:accounts", "write:profile"]
```

### Scope Validation
```typescript
function validateScopes(
  required_scopes: string[],
  token_scopes: string[]
): boolean {
  // Check if all required scopes are present in token scopes
  return required_scopes.every(scope => token_scopes.includes(scope));
}
```

### Example: Check if Token Has Required Scopes
```json
{
  "condition": {
    "_$expression_": "const token_scopes = ctx?.[\"root\"]?.[\"validate-token\"]?.data?.claims?.scope?.split(' ') || []; const required = ['read:accounts']; return required.every(s => token_scopes.includes(s));",
    "hasErrors": false,
    "type": "javascript"
  }
}
```

---

## Complete Authentication Example

### Full Workflow Structure
```json
[
  {
    "id": "validate-token-001",
    "type": "call-workflow",
    "label": "Validate M2M Token",
    "workflowId": "YOUR_VALIDATE_TOKEN_WF_ID"
  },
  {
    "id": "branch-auth-002",
    "type": "branch",
    "label": "Check Token Valid",
    "condition": true,
    "then": [
      {
        "id": "extract-headers-003",
        "type": "call-workflow",
        "label": "Extract Headers",
        "workflowId": "YOUR_EXTRACT_HEADERS_WF_ID"
      },
      {
        "id": "set-client-id-004",
        "type": "set-variable",
        "label": "Set Client ID"
      },
      {
        "id": "branch-client-id-005",
        "type": "branch",
        "label": "Check Client ID",
        "condition": true,
        "then": [
          {
            "id": "process-request-006",
            "type": "script",
            "label": "Process Request"
          },
          {
            "id": "output-success-007",
            "type": "output"
          }
        ],
        "else": [
          {
            "id": "error-bad-request-008",
            "type": "script",
            "label": "Format 400 Error"
          },
          {
            "id": "output-error-009",
            "type": "output"
          }
        ]
      }
    ],
    "else": [
      {
        "id": "error-unauthorized-010",
        "type": "script",
        "label": "Format 401 Error"
      },
      {
        "id": "output-error-011",
        "type": "output"
      }
    ]
  }
]
```

---

## Best Practices

### ✅ DO:
1. **Always validate tokens first** - No endpoint should skip token validation
2. **Use dual-layer caching** - In-memory + Redis for optimal performance
3. **Sort scopes consistently** - Ensures cache key consistency
4. **Add expiry buffer** - 30 seconds minimum to prevent edge cases
5. **Handle race conditions** - Use pending requests map
6. **Extract and store client_id** - Required for audit trails and RLS policies

### ❌ DON'T:
1. **Don't skip token validation** - Even for internal endpoints
2. **Don't cache tokens without expiry** - Always respect token TTL
3. **Don't ignore scope validation** - Check required scopes match
4. **Don't expose token claims directly** - Sanitize before logging
5. **Don't assume headers exist** - Always use optional chaining

---

## Troubleshooting

### Error: "Invalid token"
**Cause**: Token is expired, malformed, or has invalid signature  
**Fix**: Ensure token is fresh and properly formatted

### Error: "Insufficient scopes"
**Cause**: Token doesn't have required scopes  
**Fix**: Request token with correct scopes array

### Error: "Client ID not found"
**Cause**: Headers missing `x-client-id` or extraction failed  
**Fix**: Verify header extraction workflow and header presence

---

## Summary
- **Always follow the 5-step authentication flow** for protected endpoints
- Use **call-workflow** for token validation and header extraction
- Implement **dual-layer caching** with expiry buffer for token generation
- **Sort scopes** for consistent cache keys
- **Prevent race conditions** with pending requests map
- **Always validate** client_id exists before processing requests
