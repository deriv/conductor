-- Migration: storage_messages.id default
-- Description: Ensure new message rows get a UUID when id is omitted on INSERT
-- Created: 2026-06-10

ALTER TABLE storage_messages
  ALTER COLUMN id SET DEFAULT gen_random_uuid();
