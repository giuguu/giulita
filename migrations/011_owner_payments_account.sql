-- =========================================================
-- 011. PAGOS A PROPIETARIOS Y SALDO DE LA CUENTA BANCARIA
-- =========================================================
-- * owner_payments: cada transferencia hecha a un propietario.
-- * owner_liquidations.owner_payment_id: el pago que cubre la liquidación.
--   Vacío = pendiente. Una liquidación solo puede estar en un pago vigente,
--   así que nunca se descuenta dos veces.
-- * account_movements: retiros de comisión, otros gastos y otros ingresos.
-- * account_openings: saldo real del banco desde el que se empieza a contar.
--   Rige el último registrado; los anteriores quedan como historial.
--
-- Solo agrega: no modifica liquidaciones ni pagos existentes. La app la
-- aplica sola al abrir el panel. Se puede ejecutar más de una vez.
-- Requiere la migración 008. No usar el signo de porcentaje en este archivo.

BEGIN;

SELECT pg_advisory_xact_lock(20261231011);

CREATE TABLE IF NOT EXISTS public.owner_payments (
    id BIGSERIAL PRIMARY KEY,
    owner_name TEXT NOT NULL DEFAULT '',
    amount BIGINT NOT NULL,
    paid_on DATE NOT NULL,
    method TEXT NOT NULL DEFAULT 'Transferencia',
    reference TEXT NOT NULL DEFAULT '',
    statement_id BIGINT REFERENCES public.owner_statements(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    voided_at TIMESTAMPTZ,
    void_reason TEXT NOT NULL DEFAULT '',
    CONSTRAINT owner_payments_amount_check CHECK (amount >= 0)
);

ALTER TABLE public.owner_liquidations
    ADD COLUMN IF NOT EXISTS owner_payment_id BIGINT
    REFERENCES public.owner_payments(id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS idx_owner_liquidations_payment
    ON public.owner_liquidations (owner_payment_id);

CREATE TABLE IF NOT EXISTS public.account_movements (
    id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL,
    amount BIGINT NOT NULL,
    moved_on DATE NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    voided_at TIMESTAMPTZ,
    void_reason TEXT NOT NULL DEFAULT '',
    CONSTRAINT account_movements_kind_check
        CHECK (kind IN ('retiro_comision', 'gasto', 'ingreso')),
    CONSTRAINT account_movements_amount_check CHECK (amount > 0)
);

CREATE TABLE IF NOT EXISTS public.account_openings (
    id BIGSERIAL PRIMARY KEY,
    opening_date DATE NOT NULL,
    amount BIGINT NOT NULL,
    commission_included BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT account_openings_commission_check
        CHECK (commission_included >= 0 AND commission_included <= amount)
);

DO $$
DECLARE
    t TEXT;
    r TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['owner_payments', 'account_movements', 'account_openings'] LOOP
        EXECUTE 'ALTER TABLE public.' || t || ' ENABLE ROW LEVEL SECURITY';
        EXECUTE 'DROP TRIGGER IF EXISTS trg_protect_delete ON public.' || t;
        EXECUTE 'CREATE TRIGGER trg_protect_delete BEFORE DELETE ON public.' || t
            || ' FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_delete()';
        EXECUTE 'DROP TRIGGER IF EXISTS trg_protect_truncate ON public.' || t;
        EXECUTE 'CREATE TRIGGER trg_protect_truncate BEFORE TRUNCATE ON public.' || t
            || ' FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_delete()';
        FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE 'REVOKE ALL ON public.' || t || ' FROM ' || quote_ident(r);
                EXECUTE 'REVOKE ALL ON SEQUENCE public.' || t || '_id_seq FROM ' || quote_ident(r);
            END IF;
        END LOOP;
    END LOOP;
END;
$$;

COMMIT;
