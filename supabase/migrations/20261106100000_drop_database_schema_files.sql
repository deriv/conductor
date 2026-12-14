-- Remove the unused database schema file index.
-- This distribution does not ship schema dumps or a sync job for them.

DROP TABLE IF EXISTS public.database_schema_files;
DROP FUNCTION IF EXISTS public.search_database_schema_files(text, text, integer, integer);
DROP FUNCTION IF EXISTS public.touch_database_schema_files_ingested_at();
