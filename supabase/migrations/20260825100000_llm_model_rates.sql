-- Dashboard-editable LLM model rates ($/MTok).
-- Cost page: Langfuse usage tokens × these rates (missing rate = Unknown).

CREATE TABLE IF NOT EXISTS public.llm_model_rates (
    model                 TEXT           PRIMARY KEY,
    input_per_mtok        NUMERIC(18, 6) NOT NULL CHECK (input_per_mtok >= 0),
    output_per_mtok       NUMERIC(18, 6) NOT NULL CHECK (output_per_mtok >= 0),
    cache_read_per_mtok   NUMERIC(18, 6) NOT NULL DEFAULT 0 CHECK (cache_read_per_mtok >= 0),
    cache_write_per_mtok  NUMERIC(18, 6) NOT NULL DEFAULT 0 CHECK (cache_write_per_mtok >= 0),
    updated_at            TIMESTAMPTZ    NOT NULL DEFAULT now(),
    updated_by            TEXT
);

ALTER TABLE public.llm_model_rates ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.llm_model_rates;
CREATE POLICY service_role_full_access ON public.llm_model_rates
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.llm_model_rates TO service_role;
