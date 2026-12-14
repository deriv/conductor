import type { BusinessRulesSyncDefinition } from "../_shared/business-rules-sync.ts";
import { serveBusinessRulesSync } from "../_shared/business-rules-sync.ts";

// Indexes GoRules decision graphs from each repository listed in
// BUSINESS_RULES_SYNC_SOURCES into `business_rule_files` (keyed by scope).
const definition = {
  functionName: "sync-business-rules",
  sourcesEnv: "BUSINESS_RULES_SYNC_SOURCES",
  defaults: {
    rulesDirPath: "rules",
    tableName: "business_rule_files",
    batchSize: 25,
  },
  env: {
    batchSize: "BUSINESS_RULES_SYNC_BATCH_SIZE",
    tableName: "BUSINESS_RULES_SUPABASE_TABLE",
  },
} satisfies BusinessRulesSyncDefinition;

serveBusinessRulesSync(definition);
