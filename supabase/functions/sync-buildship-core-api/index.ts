import type { BuildshipCoreApiSyncDefinition } from "../_shared/buildship-core-api-sync.ts";
import { serveBuildshipCoreApiSync } from "../_shared/buildship-core-api-sync.ts";

const definition = {
  functionName: "sync-buildship-core-api",
  defaultConfig: {
    domain: "core",
    owner: "your-org",
    repo: "your-api-repo",
    branches: ["main"],
    tableName: "buildship_core_api_files",
    batchSize: 25,
  },
  env: {
    batchSize: "INCIDENT_KB_SYNC_BATCH_SIZE",
    githubOwner: "INCIDENT_KB_GITHUB_OWNER",
    githubRepo: "INCIDENT_KB_GITHUB_REPO",
    branches: "INCIDENT_KB_BRANCHES",
    domain: "INCIDENT_KB_DOMAIN",
    tableName: "INCIDENT_KB_SUPABASE_TABLE",
  },
} satisfies BuildshipCoreApiSyncDefinition;

serveBuildshipCoreApiSync(definition);
