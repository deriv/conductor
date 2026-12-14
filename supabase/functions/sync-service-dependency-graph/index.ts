import type { ServiceDependencySyncDefinition } from "../_shared/service-dependency-sync.ts";
import { serveServiceDependencySync } from "../_shared/service-dependency-sync.ts";

const definition = {
  functionName: "sync-service-dependency-graph",
  defaultConfig: {
    owner: "your-org",
    repo: "your-m2m-auth-repo",
    branch: "master",
    tableName: "service_dependency_edges",
    batchSize: 50,
  },
  env: {
    batchSize: "SERVICE_DEPENDENCY_SYNC_BATCH_SIZE",
    githubOwner: "SERVICE_DEPENDENCY_GITHUB_OWNER",
    githubRepo: "SERVICE_DEPENDENCY_GITHUB_REPO",
    githubBranch: "SERVICE_DEPENDENCY_GITHUB_BRANCH",
    tableName: "SERVICE_DEPENDENCY_SUPABASE_TABLE",
  },
} satisfies ServiceDependencySyncDefinition;

serveServiceDependencySync(definition);
