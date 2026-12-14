# Creating New Workflows: The Reference Workflow Method

## Creating New Workflows: The Reference Workflow Method

**MANDATORY APPROACH: Always start from `reference-workflow-qbkg`**

### Why You MUST Use a Reference Workflow

❌ **Creating from scratch will fail** because:
- Missing critical fields in `triggers.json` (meta, response, defaultValues, dependencies)
- Incomplete `data.properties.headers` structure (missing authorization, origin, x-cloud-trace-context)
- Wrong ID format (simple strings instead of UUIDs)
- Oversimplified structure that BuildShip rejects

✅ **Using reference workflow succeeds** because:
- All required fields are present and complete
- Proper UUID format for all IDs
- Complete structure that BuildShip expects
- Proven to deploy successfully

### Step-by-Step Process

#### Step 1: Copy Reference Workflow
```bash
cp -r workflows/reference-workflow-qbkg workflows/your-workflow-name-ID
```

#### Step 2: Generate New UUIDs
Generate UUIDs for each node and trigger in your workflow:

```bash
# Mac/Linux - generate 2 UUIDs (trigger + output node)
uuidgen  # Copy this for trigger ID
uuidgen  # Copy this for output node ID

# Or use online tool
# https://www.uuidgenerator.net/
```

**Save your UUIDs:**
- Trigger UUID: `________-____-____-____-____________`
- Output UUID: `________-____-____-____-____________`

#### Step 3: Update `meta.json`
```json
{
  "gitIntegrationVersion": "v1",
  "hash": "",
  "hashVersion": "v1",
  "nodeIdToLabel": {
    "YOUR-TRIGGER-UUID": "rest-api-call-xxxx",
    "YOUR-OUTPUT-UUID": "flow-output-xxxx"
  }
}
```

#### Step 4: Update `nodes.json`
```json
[
  {
    "id": "YOUR-OUTPUT-UUID",  // ✅ Use your generated UUID
    "label": "Flow Output",
    "type": "output"
  }
]
```

#### Step 5: Update `schema.json`
Replace IDs with your generated UUIDs:

```json
{
  "description": "",
  "env": {},
  "id": "your-workflow-id",
  "name": "your-workflow-name",
  "nodeValues": {
    "YOUR-TRIGGER-UUID": {  // ✅ Use your trigger UUID
      "config.method": "GET",
      "config.path": "/your-endpoint-path",
      "config.requestContentType": "application/json",
      "outputs.body": {"_$keys_": ["output"]},
      "outputs.cacheMaxAge": {"_$keys_": ["state", "_$bsCacheMaxAge_"]},
      "outputs.status": {"_$keys_": ["state", "_$bsStatusCode_"]}
    },
    "YOUR-OUTPUT-UUID": {  // ✅ Use your output UUID
      "_$bsCacheMaxAge_": 0,
      "_$bsStatusCode_": "200"
    }
  },
  "runtimeVersion": "v3",
  "stickyNotes": {},
  "testExamples": {},
  "variables": {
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
      "type": "json",
      "value": "null"
    }
  }
}
```

#### Step 6: Update `triggers.json`
**CRITICAL:** Only change the `id` field. Keep ALL other fields from reference.

```json
[{
  "id": "YOUR-TRIGGER-UUID",  // ✅ Change ONLY this field
  "type": "http-v2",
  "label": "REST API Call",
  // ... keep ALL other fields from reference-workflow-qbkg ...
  // Including: _libRef, config, data, meta, response, defaultValues, dependencies
}]
```

#### Step 7: Keep `inputs.json` and `output.json` as-is
No changes needed for basic workflow.

### ❌ DO NOT:
- Create workflow files from scratch
- Use non-UUID IDs (like "node-001", "trigger-id")
- Omit any fields from `triggers.json`
- Simplify or minimize the structure
- Remove fields from `data.properties.headers`

### ✅ DO:
- Always copy from `reference-workflow-qbkg`
- Generate proper UUIDs for all IDs
- Keep complete structure from reference
- Only modify specific fields (IDs, paths, endpoint names)
- Validate ID consistency across all files
