import type { XanoFilesSyncDefinition } from "../_shared/xano-files-sync.ts";
import { serveXanoFilesSync } from "../_shared/xano-files-sync.ts";

// Indexes Xano `.xs` sources from every repository listed in
// XANO_SYNC_SOURCES into the shared `xano_files` table (keyed by source_repo).
const definition = {
  functionName: "sync-xano-files",
  sourcesEnv: "XANO_SYNC_SOURCES",
  defaults: {
    tableName: "xano_files",
    batchSize: 25,
    fileExtensions: [".xs"],
  },
  env: {
    batchSize: "XANO_SYNC_BATCH_SIZE",
    tableName: "XANO_SUPABASE_TABLE",
    fileExtensions: "XANO_SYNC_FILE_EXTENSIONS",
  },
} satisfies XanoFilesSyncDefinition;

serveXanoFilesSync(definition);
