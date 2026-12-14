import type { M2MAuthSyncDefinition } from "../_shared/m2m-auth-sync.ts";
import { serveM2MAuthSync } from "../_shared/m2m-auth-sync.ts";

const definition = {
  functionName: "sync-m2m-auth",
  defaultConfig: {
    owner: "your-org",
    repo: "your-m2m-auth-repo",
    branch: "master",
    tableName: "m2m_auth_files",
    batchSize: 25,
  },
  env: {
    batchSize: "M2M_AUTH_SYNC_BATCH_SIZE",
    githubOwner: "M2M_AUTH_GITHUB_OWNER",
    githubRepo: "M2M_AUTH_GITHUB_REPO",
    githubBranch: "M2M_AUTH_GITHUB_BRANCH",
    tableName: "M2M_AUTH_SUPABASE_TABLE",
  },
} satisfies M2MAuthSyncDefinition;

serveM2MAuthSync(definition);
