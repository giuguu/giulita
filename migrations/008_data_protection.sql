-- Migración: protección contra borrados y reinicios de datos.
--
-- Desde esta migración la base de datos rechaza cualquier DELETE o TRUNCATE
-- sobre las tablas con información del negocio, salvo que la operación lo
-- confirme explícitamente dentro de la misma transacción con:
--
--     SELECT set_config('arriendos.borrado_confirmado', 'si', true);
--
-- Solo las acciones de borrado del panel que la administradora confirma con
-- un botón (eliminar reserva, eliminar departamento, quitar temporada o
-- bloqueo, quitar el valor del aseo de un departamento) envían esa
-- confirmación. Un error de programación, una sincronización o una consulta
-- equivocada no pueden borrar ni vaciar datos.
--
-- Además:
-- * audit_log (historial) no se puede modificar ni borrar nunca.
-- * Los montos ya pagados a las trabajadoras no se pueden borrar; los aún no
--   pagados sí puede recalcularlos el sistema (reparto o cancelación).
-- * Las tablas que solo guardan estados temporales (sesiones, aseos ocultos
--   por una trabajadora, llaves actuales cuyo historial está en audit_log)
--   no se bloquean.
--
-- No modifica datos ni los cálculos de liquidaciones. Es idempotente.
-- El panel y el portal (aseo.ensure_prices_keys) la aplican solos si falta.
-- No usar el signo de porcentaje en este archivo.

BEGIN;

CREATE OR REPLACE FUNCTION public.arriendos_delete_confirmed()
RETURNS BOOLEAN
LANGUAGE sql
STABLE
AS $$
    SELECT COALESCE(current_setting('arriendos.borrado_confirmado', true), '') = 'si'
$$;

CREATE OR REPLACE FUNCTION public.arriendos_protect_delete()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NOT public.arriendos_delete_confirmed() THEN
        RAISE EXCEPTION USING
            MESSAGE = 'Borrado bloqueado en la tabla ' || TG_TABLE_NAME
                      || ': los datos solo se eliminan desde una acción confirmada del panel.',
            ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_LEVEL = 'STATEMENT' THEN
        RETURN NULL;
    END IF;
    RETURN OLD;
END;
$$;

-- Historial inmutable.
CREATE OR REPLACE FUNCTION public.arriendos_protect_audit()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    RAISE EXCEPTION 'El historial (audit_log) no se puede modificar ni borrar.'
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

-- Montos de trabajadoras: los pagados no se borran nunca.
CREATE OR REPLACE FUNCTION public.arriendos_protect_paid_earnings()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF OLD.payment_id IS NOT NULL THEN
        RAISE EXCEPTION 'No se puede borrar un monto ya pagado a una trabajadora.'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN OLD;
END;
$$;

DO $$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'reservations', 'payments', 'checklist', 'departments', 'owners',
        'seasons', 'department_blocks', 'condo_images',
        'owner_liquidations', 'owner_liquidation_settings',
        'owner_statements', 'owner_statement_items',
        'cleaning_workers', 'cleaning_requests', 'cleaning_assignments',
        'cleaning_log_general', 'cleaning_log_windows', 'cleaning_log_laundry',
        'cleaning_ratings', 'cleaning_worker_payments', 'cleaning_department_prices'
    ] LOOP
        IF to_regclass('public.' || t) IS NOT NULL THEN
            EXECUTE 'DROP TRIGGER IF EXISTS trg_protect_delete ON public.' || quote_ident(t);
            EXECUTE 'CREATE TRIGGER trg_protect_delete BEFORE DELETE ON public.'
                || quote_ident(t)
                || ' FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_delete()';
            EXECUTE 'DROP TRIGGER IF EXISTS trg_protect_truncate ON public.' || quote_ident(t);
            EXECUTE 'CREATE TRIGGER trg_protect_truncate BEFORE TRUNCATE ON public.'
                || quote_ident(t)
                || ' FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_delete()';
        END IF;
    END LOOP;

    IF to_regclass('public.cleaning_earnings') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS trg_protect_paid_earnings ON public.cleaning_earnings;
        CREATE TRIGGER trg_protect_paid_earnings BEFORE DELETE ON public.cleaning_earnings
            FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_paid_earnings();
        DROP TRIGGER IF EXISTS trg_protect_truncate ON public.cleaning_earnings;
        CREATE TRIGGER trg_protect_truncate BEFORE TRUNCATE ON public.cleaning_earnings
            FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_delete();
    END IF;

    IF to_regclass('public.audit_log') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS trg_protect_audit ON public.audit_log;
        CREATE TRIGGER trg_protect_audit BEFORE UPDATE OR DELETE ON public.audit_log
            FOR EACH ROW EXECUTE FUNCTION public.arriendos_protect_audit();
        DROP TRIGGER IF EXISTS trg_protect_audit_truncate ON public.audit_log;
        CREATE TRIGGER trg_protect_audit_truncate BEFORE TRUNCATE ON public.audit_log
            FOR EACH STATEMENT EXECUTE FUNCTION public.arriendos_protect_audit();
    END IF;
END;
$$;

COMMIT;
