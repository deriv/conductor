## Summary

### Critical Rules Recap

1. **UUID Format for All IDs (MOST CRITICAL):**
   - ✅ ALL trigger IDs must use UUID format (36 characters with hyphens)
   - ✅ ALL node IDs must use UUID format
   - ✅ NO simple strings like "node-001" or "trigger-id"
   - ✅ Generate with `uuidgen` or online tools
   - ✅ Same UUID must be used consistently across all files

2. **Workflow Creation Method:**
   - ✅ ALWAYS start from `reference-workflow-qbkg`
   - ✅ NEVER create workflows from scratch
   - ✅ Copy complete structure and modify only specific fields
   - ✅ Keep all required objects in `triggers.json` intact

3. **triggers.json Completeness:**
   - ✅ Must include: `_libRef`, `config`, `data`, `meta`, `response`, `defaultValues`, `dependencies`
   - ✅ Complete `data.properties.headers` with authorization, origin, x-cloud-trace-context
   - ✅ Complete `response` with all status code options
   - ✅ Only change: `id` (UUID), `config.path`, `config.method`

4. **schema.json Format:**
   - ✅ `description` field mandatory
   - ✅ `variables` object populated
   - ✅ All node IDs in `nodeValues` are UUIDs
   - ✅ Using consistent approach (JavaScript Expressions OR Structured Format)

5. **nodes.json Format:**
   - ✅ All node IDs are UUIDs (not simple strings)
   - ✅ Choose ONE format (Inline Object Arrays OR String Reference OR Path-Based)
   - ✅ Inline Object Arrays: `then`/`else` contain arrays of node objects (most common)
   - ✅ String Reference: `then`/`else` are string node IDs
   - ✅ Path-Based: `then`/`else` are empty arrays `[]`
   - ✅ Every node must be reachable from trigger

6. **Folder Structure:**
   - ✅ Only script nodes have folders in `nodes/`
   - ✅ All other node types defined in `nodes.json` only

7. **Architecture:**
   - ✅ Runtime version `'v3'`
   - ✅ Workflow `id` and `name` mandatory
   - ✅ Define `inputs.json` and `output.json`
   - ✅ Validate all external inputs
   - ✅ Implement error handling

8. **Security:**
   - ✅ Use Google Cloud Secret Manager for secrets
   - ✅ Validate and sanitize all inputs
   - ✅ Implement authentication
   - ✅ Use HTTPS for external calls

### Before Every Deployment

1. **Verify UUID Format:** All node and trigger IDs use proper UUID format (not simple strings)
2. **Check ID Consistency:** Same UUIDs used across `triggers.json`, `schema.json`, `nodes.json`, `meta.json`
3. **Validate triggers.json Completeness:** All required objects present (meta, response, defaultValues, dependencies, complete headers)
4. Run validation tools on workflow directory
5. Verify all checklist items pass
6. Test with sample data
7. Ensure all unit tests pass
8. Review security requirements
9. Check for orphaned nodes
10. Validate schema.json format
11. Confirm consistent nodes.json format
12. **Confirm workflow created from reference:** Used `reference-workflow-qbkg` as starting point (not created from scratch)

---

**Document Version:** 2.0  
**Last Updated:** 2026-02-11  
**Source:** your-org repositories and BuildShip documentation
