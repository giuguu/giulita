-- Migración aditiva: aseos que una trabajadora descartó (botón ✗).
--
-- Solo oculta la solicitud del tablero de esa trabajadora; no cambia la
-- solicitud ni la ve nadie más. Puede volver a mostrarla cuando quiera.
--
-- El portal (aseo.ensure_dismissals) aplica este esquema solo si la tabla no
-- existe, así que ejecutarlo a mano es opcional. Es idempotente.

BEGIN;

CREATE TABLE IF NOT EXISTS public.cleaning_dismissals (
    worker_id BIGINT NOT NULL REFERENCES public.cleaning_workers(id) ON DELETE CASCADE,
    request_id BIGINT NOT NULL REFERENCES public.cleaning_requests(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (worker_id, request_id)
);

ALTER TABLE public.cleaning_dismissals ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE 'REVOKE ALL ON public.cleaning_dismissals FROM ' || quote_ident(r);
        END IF;
    END LOOP;
END;
$$;

COMMIT;
