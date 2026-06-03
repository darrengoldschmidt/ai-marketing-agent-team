-- Harden marketing.set_updated_at against search-path-based privilege escalation.
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511150944.
-- Resolves Supabase advisor lint 0011_function_search_path_mutable.
-- Reference: https://supabase.com/docs/guides/database/database-linter?lint=0011_function_search_path_mutable

CREATE OR REPLACE FUNCTION marketing.set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $func$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$func$;
