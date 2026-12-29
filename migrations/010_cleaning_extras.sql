-- =========================================================
-- 010. COBROS ADICIONALES: SÁBANAS Y VENTANAS
-- =========================================================
-- Además del precio del aseo, cada trabajadora de un servicio finalizado
-- puede recibir dos montos aparte: sábanas y ventanas. La administradora
-- decide en cada servicio si se pagan o no.
--
-- * cleaning_extra_prices: valor sugerido de sábanas y de ventanas por
--   departamento (vista «Precios»). Solo sugiere el monto; no paga nada.
-- * cleaning_extras: un cobro adicional por trabajadora y tipo. Solo los
--   marcados «pagar» suman a los ingresos y se pueden incluir en un pago.
--
-- No cambia el precio del aseo, la distribución, las reservas, las
-- liquidaciones ni su PDF. La app la aplica sola al abrir el panel. Se puede
-- ejecutar más de una vez.

BEGIN;

CREATE TABLE IF NOT EXISTS public.cleaning_extra_prices (
    department_id BIGINT PRIMARY KEY REFERENCES public.departments(id) ON DELETE RESTRICT,
    sheets_price BIGINT,
    windows_price BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by TEXT NOT NULL DEFAULT 'admin',
    CONSTRAINT cleaning_extra_prices_sheets_check CHECK (sheets_price IS NULL OR sheets_price >= 0),
    CONSTRAINT cleaning_extra_prices_windows_check CHECK (windows_price IS NULL OR windows_price >= 0)
);

CREATE TABLE IF NOT EXISTS public.cleaning_extras (
    id BIGSERIAL PRIMARY KEY,
    assignment_id BIGINT NOT NULL
        REFERENCES public.cleaning_assignments(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL,
    amount BIGINT NOT NULL DEFAULT 0,
    decision TEXT NOT NULL DEFAULT 'pendiente',
    note TEXT NOT NULL DEFAULT '',
    decided_at TIMESTAMPTZ,
    payment_id BIGINT REFERENCES public.cleaning_worker_payments(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_extras_kind_check CHECK (kind IN ('sabanas', 'ventanas')),
    CONSTRAINT cleaning_extras_decision_check
        CHECK (decision IN ('pendiente', 'pagar', 'no_pagar')),
    CONSTRAINT cleaning_extras_amount_check CHECK (amount >= 0),
    CONSTRAINT cleaning_extras_unique UNIQUE (assignment_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_cleaning_extras_payment ON public.cleaning_extras (payment_id);

-- Solo trabajadoras aprobadas de un aseo finalizado; un cobro ya pagado no
-- cambia, y solo se paga lo que la administradora marcó «pagar».
CREATE OR REPLACE FUNCTION public.cleaning_extras_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_assignment TEXT;
    v_request TEXT;
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.payment_id IS NOT NULL
       AND (NEW.amount IS DISTINCT FROM OLD.amount
            OR NEW.decision IS DISTINCT FROM OLD.decision
            OR NEW.kind IS DISTINCT FROM OLD.kind
            OR NEW.assignment_id IS DISTINCT FROM OLD.assignment_id) THEN
        RAISE EXCEPTION 'No se puede cambiar un cobro adicional que ya fue pagado'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.payment_id IS NOT NULL AND NEW.decision <> 'pagar' THEN
        RAISE EXCEPTION 'Solo se pagan los cobros adicionales marcados para pagar'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT a.status, cr.status INTO v_assignment, v_request
    FROM public.cleaning_assignments a
    JOIN public.cleaning_requests cr ON cr.id = a.request_id
    WHERE a.id = NEW.assignment_id;
    IF v_assignment IS DISTINCT FROM 'aprobada' THEN
        RAISE EXCEPTION 'Solo se asignan cobros adicionales a trabajadoras aprobadas'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' AND v_request IS DISTINCT FROM 'finalizada' THEN
        RAISE EXCEPTION 'Los cobros adicionales se definen en aseos finalizados'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_extras_guard ON public.cleaning_extras;
CREATE TRIGGER trg_cleaning_extras_guard
BEFORE INSERT OR UPDATE ON public.cleaning_extras
FOR EACH ROW EXECUTE FUNCTION public.cleaning_extras_guard();

-- Protección contra borrados (misma regla de la migración 008).
DROP TRIGGER IF EXISTS trg_protect_delete ON public.cleaning_extra_prices;
CREATE TRIGGER trg_protect_delete BEFORE DELETE ON public.cleaning_extra_prices
    FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_delete();
DROP TRIGGER IF EXISTS trg_protect_truncate ON public.cleaning_extra_prices;
CREATE TRIGGER trg_protect_truncate BEFORE TRUNCATE ON public.cleaning_extra_prices
    FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_delete();
DROP TRIGGER IF EXISTS trg_protect_delete ON public.cleaning_extras;
CREATE TRIGGER trg_protect_delete BEFORE DELETE ON public.cleaning_extras
    FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_delete();
DROP TRIGGER IF EXISTS trg_protect_paid_earnings ON public.cleaning_extras;
CREATE TRIGGER trg_protect_paid_earnings BEFORE DELETE ON public.cleaning_extras
    FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_paid_earnings();
DROP TRIGGER IF EXISTS trg_protect_truncate ON public.cleaning_extras;
CREATE TRIGGER trg_protect_truncate BEFORE TRUNCATE ON public.cleaning_extras
    FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_delete();

ALTER TABLE public.cleaning_extra_prices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cleaning_extras ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE 'REVOKE ALL ON public.cleaning_extra_prices FROM ' || quote_ident(r);
            EXECUTE 'REVOKE ALL ON public.cleaning_extras FROM ' || quote_ident(r);
            EXECUTE 'REVOKE ALL ON SEQUENCE public.cleaning_extras_id_seq FROM ' || quote_ident(r);
        END IF;
    END LOOP;
END;
$$;

COMMIT;
