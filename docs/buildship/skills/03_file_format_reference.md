# File Format Reference

## File Format Reference

### meta.json
```json
{
  "name": "Workflow Display Name",
  "description": "Brief description of what the workflow does",
  "public": false
}
```

### inputs.json (Workflow Level)
```json
{
  "properties": {
    "query": {
      "buildship": {"index": 0, "sensitive": false},
      "default": {},
      "properties": {
        "param_name": {
          "type": "string",
          "description": "Parameter description"
        }
      },
      "title": "query",
      "type": "object"
    },
    "headers": {
      "buildship": {"index": 1, "sensitive": true},
      "default": {},
      "properties": {},
      "title": "headers",
      "type": "object"
    }
  },
  "required": [],
  "type": "object"
}
```

### output.json (Workflow Level)
```json
{
  "properties": {
    "output": {
      "buildship": {"index": 0},
      "properties": {
        "field1": {"type": "string", "description": "Field description"}
      },
      "title": "Output",
      "type": "object"
    }
  },
  "required": [],
  "type": "object"
}
```

### triggers.json (COMPLETE STRUCTURE REQUIRED)

**CRITICAL: Copy from reference workflow (`reference-workflow-qbkg`) and modify ONLY specific fields**

**DO NOT create `triggers.json` from scratch. ALWAYS use reference workflow as template.**

#### Why Complete Structure is Required

BuildShip expects a complete trigger configuration with all required objects. Missing any of these will cause deployment failures:
- ✅ `_libRef` - Library reference information
- ✅ `config` - Complete configuration with all properties, sections, structure
- ✅ `data` - Complete data schema including all headers (authorization, origin, x-cloud-trace-context)
- ✅ `meta` - Trigger metadata
- ✅ `response` - Response schema with all properties
- ✅ `defaultValues` - Default value expressions
- ✅ `dependencies` - NPM dependencies

#### Minimal Example (DO NOT USE - For reference only):
```json
[{
  "id": "YOUR-TRIGGER-UUID",  // ✅ MUST be UUID format
  "type": "http-v2",
  "label": "REST API Call",
  "order": 1,
  "integrity": "v3:dcdad5461af17e35bfc16ca499be92bf",
  "lifeCycleFunctions": ["onExecution", "onCreate", "onUpdate", "getData"],
  
  "_libRef": {
    "integrity": "v3:123fc3fcf3d83116010ceb2f48f6fe68",
    "isDirty": false,
    "libNodeRefId": "@buildship/http-v2",
    "libType": "public",
    "src": "https://storage.googleapis.com/...",
    "version": "2.0.0"
  },
  
  "config": {
    "properties": { /* Complete properties from reference */ },
    "required": ["path", "method"],
    "sections": { /* Complete sections from reference */ },
    "structure": [ /* Complete structure array from reference */ ],
    "type": "object"
  },
  
          "data": {
    "buildship": {},
    "description": "Named URL parameters",
    "properties": {
      "body": { /* ... */ },
      "headers": {
        "buildship": {},
        "default": {},
        "description": "Headers of the request",
        "properties": {
          "authorization": { /* REQUIRED */ },
          "origin": { /* REQUIRED */ },
          "x-cloud-trace-context": { /* REQUIRED */ }
          // ... other headers from reference
        },
        "title": "Headers",
        "type": "object"
      },
      "params": { /* ... */ },
      "query": { /* ... */ },
      "requestPath": { /* ... */ }
    },
    "required": ["body"],
    "title": "Request",
        "type": "object"
  },
  
  "meta": {
    "description": "Create an API / HTTP endpoint as a trigger or starting point for your workflow. This will generate a unique URL that you can call from anywhere. [Full documentation available on the website](https://docs.buildship.com/trigger-nodes/rest-api-trigger).",
    "fileUploadLimit": false,
    "icon": {
      "svg": "",
      "type": "SVG"
    },
    "id": "http-v2",
    "name": "REST API Call",
    "payloadLimit": true
  },
  
  "response": {
        "properties": {
      "body": { /* Complete body schema from reference */ },
      "cacheMaxAge": { /* Complete cacheMaxAge schema */ },
      "status": { /* Complete status with all status codes */ }
    },
    "required": ["body"],
    "sections": {},
    "structure": [ /* Complete structure array */ ],
    "title": "Response",
        "type": "object"
      },
  
  "defaultValues": {
    "inputs": "{ _$expression_: 'ctx?.[\"root\"]?.[\"' + props.triggerId + '\"]?.[\"' + (props.method === 'GET' ? 'query' : 'body') + '\"].' + props.inputKey }",
    "path": "'/' + props.wfName + '-' + props.triggerId.split('-').slice(-1).join('')"
  },
  
  "dependencies": {
    "co-body": "6.2.0",
    "import": "0.0.6",
    "require": "2.4.20"
  },
  
  "description": "Create an API / HTTP endpoint as a trigger...",
  "groupId": null
}]
```

#### Fields You MUST Change:
1. `id` - Your generated UUID (not simple string)
2. `config.properties.path.default` - Your endpoint path (e.g., "/your-endpoint")
3. `config.properties.method.default` - HTTP method (GET, POST, etc.)
4. `description` - Your workflow description (optional)

#### Fields You MUST KEEP from Reference:
- ✅ All of `_libRef` (library reference info)
- ✅ All of `config` structure (properties, sections, structure arrays)
- ✅ All of `data` structure (especially complete `headers` properties)
- ✅ All of `meta` object
- ✅ All of `response` object (with complete status code options)
- ✅ All of `defaultValues` object
- ✅ All of `dependencies` object

#### Critical: Complete `data.properties.headers`

The `headers` object MUST include these properties (from reference):
```json
{
  "headers": {
      "properties": {
      "authorization": {
        "buildship": {},
        "description": "Authorization header",
        "title": "Authorization",
        "type": "string"
      },
      "origin": {
        "buildship": {},
        "description": "Origin of request",
        "title": "Origin",
        "type": "string"
      },
      "x-cloud-trace-context": {
        "buildship": {},
        "description": "Cloud trace context",
        "title": "X-Cloud-Trace-Context",
        "type": "string"
      }
      // ... other headers from reference
    }
  }
}
```

#### ❌ FORBIDDEN:
- Creating `triggers.json` from scratch
- Omitting any of the required objects: `_libRef`, `config`, `data`, `meta`, `response`, `defaultValues`, `dependencies`
- Using incomplete `data.properties.headers` (must include authorization, origin, x-cloud-trace-context)
- Missing `config.sections` or `config.structure` arrays
- Missing `response.properties.status` with all status code options
- Using non-UUID format for `id`

#### ✅ BEST PRACTICE:
1. Copy entire `triggers.json` from `reference-workflow-qbkg`
2. Change ONLY: `id` (to your UUID), `config.properties.path.default`, `config.properties.method.default`
3. Keep everything else EXACTLY as is
4. Validate that trigger UUID matches UUID used in `schema.json` and `meta.json`

### schema.json (Complete Structure)
```json
{
  "description": "",  // ✅ MANDATORY
  "env": {},
  "id": "workflow-id",
  "name": "workflow-name",
  "nodeValues": {
    "script-node-id": {
      "input-param": {
        "_$keys_": ["previous-node", "output"],
        "type": "path"
      }
    },
    "branch-node-id": {
      "condition": {
        "_$conditions_": [{
          "_$and_": [{
            "_$path_": {"_$keys_": ["validate-node", "valid"], "type": "path"},
            "_$op_": "==",
            "_$target_": {"type": "boolean", "value": true}
          }]
        }],
        "type": "condition"
      }
    },
    "output-node-id": {
      "_$bsStatusCode_": "200",
      "output": {
        "_$keys_": ["format-node", "data"],
        "type": "path"
      }
    },
    "trigger-id": {
      "config.method": "GET",
      "config.path": "/endpoint-path",
      "config.requestContentType": "application/json",
      "inputs.query": {
        "_$expression_": "ctx?.[\"root\"]?.[\"trigger-id\"]?.[\"query\"].query"
      },
      "outputs.body": {"_$keys": ["output"]},
      "outputs.cacheMaxAge": {"_$keys": ["state", "_$bsCacheMaxAge_"]},
      "outputs.status": {"_$keys": ["state", "_$bsStatusCode_"]}
    }
  },
  "runtimeVersion": "v3",
  "stickyNotes": {},
  "testExamples": {},
  "variables": {  // ✅ MUST be populated
    "_$bsCacheMaxAge_": {
      "buildship": {"index": 0},
      "default": 0,
      "title": "Flow Output Cache Time",
      "type": "number"
    },
    "_$bsStatusCode_": {
      "buildship": {"index": 0},
      "title": "Flow Output Status Code",
      "type": "string"
    },
    "output": {
      "buildship": {},
      "type": "object"
    }
  }
}
```
