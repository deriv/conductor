import type { CoreOpenApiSyncDefinition } from "../_shared/core-openapi-sync.ts";
import { serveCoreOpenApiSync } from "../_shared/core-openapi-sync.ts";

const definition = {
  functionName: "sync-core-openapi",
  defaultConfig: {
    owner: "your-org",
    repo: "your-openapi-specs-repo",
    branch: "master",
    sources: [
      "openapi/openapi.json",
      "openapi/identity_openapi.json",
      "openapi/pii_openapi.json",
    ],
    tableName: "openapi_endpoints",
    stateTableName: "openapi_sync_state",
    batchSize: 50,
  },
  env: {
    batchSize: "CORE_OPENAPI_SYNC_BATCH_SIZE",
    githubOwner: "CORE_OPENAPI_GITHUB_OWNER",
    githubRepo: "CORE_OPENAPI_GITHUB_REPO",
    githubBranch: "CORE_OPENAPI_GITHUB_BRANCH",
    filePaths: "CORE_OPENAPI_GITHUB_PATHS",
    tableName: "CORE_OPENAPI_SUPABASE_TABLE",
    stateTableName: "CORE_OPENAPI_SYNC_STATE_TABLE",
  },
} satisfies CoreOpenApiSyncDefinition;

serveCoreOpenApiSync(definition);
