# Script Node Files

## Script Node Files

### nodes/script-node-id/config.json

**CRITICAL: config.json must include ALL required fields**

```json
{
  "dependencies": {},
  "description": "Detailed description of what this node does",
  "id": "node-uuid-here",
  "label": "Node Display Name",
  "meta": {
    "description": "Detailed description of what this node does",
    "id": "node-uuid-here",
    "name": "Node Display Name"
  },
  "type": "script"
}
```

**Required Fields:**
- ✅ `dependencies` - Object (can be empty `{}`)
- ✅ `description` - String (detailed description)
- ✅ `id` - String (must match node UUID)
- ✅ `label` - String (display name)
- ✅ `meta` - Object containing:
  - `description` - Same as parent description
  - `id` - Same as parent id
  - `name` - Same as label
- ✅ `type` - String (always `"script"`)

**Example from Working Workflow:**
```json
{
  "dependencies": {},
  "description": "Validates email parameter format and presence. Checks if email is provided and has valid format using regex pattern.",
  "id": "9c0d1e2f-3456-7890-abcd-ef1234567890",
  "label": "Validate Email",
  "meta": {
    "description": "Validates email parameter format and presence. Checks if email is provided and has valid format using regex pattern.",
    "id": "9c0d1e2f-3456-7890-abcd-ef1234567890",
    "name": "Validate Email"
  },
  "type": "script"
}
```

**❌ FORBIDDEN:**
- Missing `id` field
- Missing `label` field
- Missing `meta` object
- Missing `dependencies` object (even if empty)
- ID mismatch between `id` and `meta.id`

### nodes/script-node-id/inputs.json
```json
{
  "properties": {
    "param1": {
      "buildship": {
        "defaultExpressionType": "text",
        "index": 0,
        "sensitive": false
      },
      "title": "param1",
      "type": "string",
      "description": "Parameter description"
    }
  },
  "required": ["param1"],
  "sections": {},
  "structure": [
    {
      "depth": 0,
      "id": "param1",
      "index": 0,
      "parentId": null
    }
  ],
  "type": "object"
}
```

### nodes/script-node-id/output.json
```json
{
  "buildship": {},
  "properties": {
    "result": {
      "buildship": {"index": 0},
      "title": "result",
      "type": "string"
    }
  },
  "type": "object"
}
```

### nodes/script-node-id/main.ts

**CRITICAL: main.ts must use proper TypeScript type annotations**

```typescript
export default async function nodeName(
  { param1, param2 }: NodeInputs,  // First parameter: node inputs
  {
    logging,           // Utility for logging during execution
    env,              // Environment variable management utility
    getBuildShipFile, // File handling utility
  }: NodeScriptOptions, // Second parameter: BuildShip utilities
): NodeOutput {       // Return type annotation
  
  // Use logging.log() instead of console.log()
  logging.log("Input param1:", param1);
  
  // Your node logic here
  const result = processData(param1, param2);
  
  // Return must match output.json schema
    return {
    result: result
  };
}
```

**Required Type Annotations:**
- ✅ First parameter: `NodeInputs` - Contains all input parameters
- ✅ Second parameter: `NodeScriptOptions` - Contains BuildShip utilities
- ✅ Return type: `NodeOutput` - Matches output.json schema

**Available Utilities in NodeScriptOptions:**

1. **logging** - Use `logging.log()` instead of `console.log()`
   ```typescript
   logging.log("Message:", value);
   ```

2. **env** - Environment variable management
   ```typescript
   await env.set({name: "key", value: "val"});
   const val = env.get("key");
   await env.delete("key");
   ```

3. **getBuildShipFile** - File handling utility

**Example from Working Workflow:**
```typescript
export default async function validateEmail(
  { email }: NodeInputs,
  {
    logging,
    env,
    getBuildShipFile,
  }: NodeScriptOptions,
): NodeOutput {
  
  logging.log("Validating email:", email);

  if (!email || email.trim() === '') {
      return { 
      valid: false,
      email: '',
      error: 'Email parameter is required'
    };
  }

  const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  
  if (!emailRegex.test(email)) {
      return { 
      valid: false,
      email: email,
      error: 'Invalid email format'
    };
  }

  const sanitizedEmail = email.trim().toLowerCase();
    
    return { 
    valid: true,
    email: sanitizedEmail,
    error: ''
  };
}
```

**❌ FORBIDDEN:**
- Missing `NodeInputs` type annotation
- Missing `NodeScriptOptions` parameter
- Missing `NodeOutput` return type
- Using `console.log()` instead of `logging.log()`
