-- Seed llm_model_rates from public vendor $/MTok (short-context where dual-tier).
-- Source JSON was model ids only; aliases / TTS / image / unknown Cursor ids omitted.
-- Cache write left 0 when the vendor does not publish a write rate.

INSERT INTO public.llm_model_rates AS t (
    model,
    input_per_mtok,
    output_per_mtok,
    cache_read_per_mtok,
    cache_write_per_mtok,
    updated_at,
    updated_by
)
VALUES
    -- Anthropic (alias + keep existing if already set via ON CONFLICT DO UPDATE)
    ('claude-haiku-4-5', 1.0, 5.0, 0.1, 1.25, now(), 'seed:public-pricing'),
    ('claude-haiku-4-5-20251001', 1.0, 5.0, 0.1, 1.25, now(), 'seed:public-pricing'),
    ('claude-sonnet-5', 3.0, 15.0, 0.3, 3.75, now(), 'seed:public-pricing'),
    ('claude-opus-4-8', 15.0, 75.0, 1.5, 18.75, now(), 'seed:public-pricing'),
    -- xAI (<200k prompt band; long-context band not modeled in flat rates)
    ('grok-4.5', 2.0, 6.0, 0.3, 0, now(), 'seed:public-pricing'),
    ('grok-4.6', 2.0, 6.0, 0.5, 0, now(), 'seed:public-pricing'),
    ('grok-4.3', 1.25, 2.5, 0.2, 0, now(), 'seed:public-pricing'),
    -- OpenAI
    ('gpt-5.4-mini', 0.75, 4.5, 0.075, 0, now(), 'seed:public-pricing'),
    ('gpt-5.4-nano', 0.2, 1.25, 0.02, 0, now(), 'seed:public-pricing'),
    -- Google Gemini (cache read from vendor docs where published)
    ('gemini-3.5-flash', 1.5, 9.0, 0.15, 0, now(), 'seed:public-pricing'),
    ('gemini-3.5-flash-lite', 0.3, 2.5, 0.03, 0, now(), 'seed:public-pricing'),
    ('gemini-3.1-flash-lite', 0.25, 1.5, 0.025, 0, now(), 'seed:public-pricing'),
    ('gemini-3.6-flash', 1.5, 7.5, 0.15, 0, now(), 'seed:public-pricing'),
    ('gemini-3.7-flash', 0.75, 3.75, 0.075, 0, now(), 'seed:public-pricing'),
    -- DeepSeek
    ('deepseek-v4-pro', 0.435, 0.87, 0.003625, 0, now(), 'seed:public-pricing'),
    ('deepseek-v4-flash', 0.089, 0.177, 0.00089, 0, now(), 'seed:public-pricing')
ON CONFLICT (model) DO UPDATE SET
    input_per_mtok = EXCLUDED.input_per_mtok,
    output_per_mtok = EXCLUDED.output_per_mtok,
    cache_read_per_mtok = EXCLUDED.cache_read_per_mtok,
    cache_write_per_mtok = EXCLUDED.cache_write_per_mtok,
    updated_at = EXCLUDED.updated_at,
    updated_by = EXCLUDED.updated_by;
