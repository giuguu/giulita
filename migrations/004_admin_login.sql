-- Migración aditiva: inicio de sesión del panel de administración (por RUT).
--
-- Crea las tablas de cuentas de administración y sus sesiones. No modifica
-- ni elimina tablas, columnas o registros existentes.
--
-- La app (acceso_admin.py) ejecuta este mismo esquema al arrancar si las
-- tablas no existen, así que aplicar este archivo a mano es opcional.
-- Es idempotente: se puede ejecutar más de una vez.

BEGIN;

CREATE TABLE IF NOT EXISTS public.admin_users (
    id BIGSERIAL PRIMARY KEY,
    rut TEXT NOT NULL UNIQUE CHECK (rut ~ '^[0-9]{6,8}-[0-9K]$'),
    full_name TEXT NOT NULL CHECK (length(btrim(full_name)) > 0),
    password_hash TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.admin_sessions (
    id BIGSERIAL PRIMARY KEY,
    admin_id BIGINT NOT NULL REFERENCES public.admin_users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_admin_sessions_admin ON public.admin_sessions (admin_id);

-- Las claves públicas de Supabase no deben poder leer estas tablas.
ALTER TABLE public.admin_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_sessions ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE 'REVOKE ALL ON public.admin_users, public.admin_sessions FROM '
                    || quote_ident(r);
            EXECUTE 'REVOKE ALL ON SEQUENCE public.admin_users_id_seq, '
                    'public.admin_sessions_id_seq FROM ' || quote_ident(r);
        END IF;
    END LOOP;
END;
$$;

COMMIT;
