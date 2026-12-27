-- Migración aditiva: módulo de personal de aseo.
--
-- Crea las tablas de trabajadoras, solicitudes de aseo, cupos/postulaciones,
-- registros de limpieza (general, ventanas y lavandería por separado),
-- calificaciones, distribución de ingresos y pagos al personal.
--
-- NO modifica ni elimina tablas, columnas o registros existentes. Solo agrega
-- triggers sobre `reservations` para generar y mantener la solicitud de aseo
-- de cada reserva. Esos triggers capturan cualquier error: una falla del
-- módulo de aseo nunca impide guardar, cancelar o eliminar una reserva.
--
-- No toca owner_liquidations, owner_liquidation_settings ni el PDF de
-- liquidaciones: solo LEE el precio habitual del aseo desde ellas.
--
-- Es idempotente: se puede ejecutar más de una vez.
-- Antes de ejecutarla en producción, haz un respaldo de la base.

BEGIN;

-- =========================================================
-- 1. TRABAJADORAS DE ASEO
-- =========================================================

CREATE TABLE IF NOT EXISTS cleaning_workers (
    id BIGSERIAL PRIMARY KEY,
    full_name TEXT NOT NULL,
    username TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    must_change_password BOOLEAN NOT NULL DEFAULT TRUE,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ,
    password_changed_at TIMESTAMPTZ,
    deactivated_at TIMESTAMPTZ,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_workers_name_check CHECK (btrim(full_name) <> ''),
    CONSTRAINT cleaning_workers_username_check
        CHECK (username ~ '^[a-z0-9._-]{3,40}$'),
    CONSTRAINT cleaning_workers_attempts_check CHECK (failed_attempts >= 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS cleaning_workers_username_key
    ON cleaning_workers (username);
CREATE UNIQUE INDEX IF NOT EXISTS cleaning_workers_email_key
    ON cleaning_workers (lower(email)) WHERE email <> '';

-- Sesiones del portal. Solo se guarda el hash SHA-256 del token.
CREATE TABLE IF NOT EXISTS cleaning_worker_sessions (
    id BIGSERIAL PRIMARY KEY,
    worker_id BIGINT NOT NULL REFERENCES cleaning_workers(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_cleaning_sessions_worker
    ON cleaning_worker_sessions (worker_id) WHERE revoked_at IS NULL;

-- =========================================================
-- 2. SOLICITUDES DE ASEO (UNA POR RESERVA)
-- =========================================================
-- origin_reservation_id nunca cambia y es único: garantiza una sola
-- solicitud por reserva aunque la reserva se edite muchas veces.
-- reservation_id es la relación viva; si la reserva se elimina queda NULL y
-- la solicitud conserva su historial con los nombres guardados.

CREATE TABLE IF NOT EXISTS cleaning_requests (
    id BIGSERIAL PRIMARY KEY,
    origin_reservation_id BIGINT NOT NULL,
    reservation_id BIGINT REFERENCES reservations(id) ON DELETE SET NULL,
    department_id BIGINT REFERENCES departments(id) ON DELETE SET NULL,
    condo_name TEXT NOT NULL DEFAULT '',
    department_name TEXT NOT NULL DEFAULT '',
    service_date DATE NOT NULL,
    service_date_manual BOOLEAN NOT NULL DEFAULT FALSE,
    price BIGINT,
    price_source TEXT NOT NULL DEFAULT 'sin_precio',
    slots SMALLINT NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'abierta',
    instructions TEXT NOT NULL DEFAULT '',
    internal_notes TEXT NOT NULL DEFAULT '',
    cancelled_at TIMESTAMPTZ,
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancelled_by_reservation BOOLEAN NOT NULL DEFAULT FALSE,
    schedule_changed_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_requests_origin_key UNIQUE (origin_reservation_id),
    CONSTRAINT cleaning_requests_reservation_key UNIQUE (reservation_id),
    CONSTRAINT cleaning_requests_price_check CHECK (price IS NULL OR price >= 0),
    CONSTRAINT cleaning_requests_price_source_check
        CHECK (price_source IN ('liquidacion', 'departamento', 'manual', 'sin_precio')),
    CONSTRAINT cleaning_requests_slots_check CHECK (slots BETWEEN 1 AND 2),
    CONSTRAINT cleaning_requests_status_check
        CHECK (status IN ('abierta', 'en_proceso', 'finalizada', 'cancelada'))
);

CREATE INDEX IF NOT EXISTS idx_cleaning_requests_date
    ON cleaning_requests (service_date, status);
CREATE INDEX IF NOT EXISTS idx_cleaning_requests_department
    ON cleaning_requests (department_id);

-- =========================================================
-- 3. CUPOS Y POSTULACIONES
-- =========================================================
-- Cada fila es una toma de un cupo por una trabajadora. Nunca se borra:
-- los rechazos, retiros y cancelaciones cambian el estado y liberan el cupo.
-- Una fila 'aprobada' es la asignación oficial.

CREATE TABLE IF NOT EXISTS cleaning_assignments (
    id BIGSERIAL PRIMARY KEY,
    request_id BIGINT NOT NULL REFERENCES cleaning_requests(id) ON DELETE RESTRICT,
    worker_id BIGINT NOT NULL REFERENCES cleaning_workers(id) ON DELETE RESTRICT,
    slot_number SMALLINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendiente',
    taken_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at TIMESTAMPTZ,
    decision_note TEXT NOT NULL DEFAULT '',
    cancelled_at TIMESTAMPTZ,
    cancel_reason TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    final_status TEXT,
    final_notes TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_assignments_slot_check CHECK (slot_number BETWEEN 1 AND 2),
    CONSTRAINT cleaning_assignments_status_check
        CHECK (status IN ('pendiente', 'aprobada', 'rechazada', 'retirada', 'cancelada')),
    CONSTRAINT cleaning_assignments_final_status_check
        CHECK (final_status IS NULL OR final_status IN
               ('Completado', 'Completado con observaciones', 'Incompleto')),
    CONSTRAINT cleaning_assignments_finish_check
        CHECK (finished_at IS NULL OR (started_at IS NOT NULL AND final_status IS NOT NULL))
);

-- Un cupo vigente (pendiente o aprobado) solo puede tenerlo una trabajadora.
CREATE UNIQUE INDEX IF NOT EXISTS cleaning_assignments_active_slot_key
    ON cleaning_assignments (request_id, slot_number)
    WHERE status IN ('pendiente', 'aprobada');
-- Una trabajadora no puede ocupar dos cupos del mismo aseo.
CREATE UNIQUE INDEX IF NOT EXISTS cleaning_assignments_active_worker_key
    ON cleaning_assignments (request_id, worker_id)
    WHERE status IN ('pendiente', 'aprobada');
CREATE INDEX IF NOT EXISTS idx_cleaning_assignments_worker
    ON cleaning_assignments (worker_id, status);

-- =========================================================
-- 4. REGISTROS DE LIMPIEZA (UNO POR TRABAJADORA Y SERVICIO)
-- =========================================================
-- Cada sección es una tabla independiente ligada a la asignación, es decir,
-- a la trabajadora que la completó. Dos trabajadoras nunca sobrescriben sus
-- datos entre sí.

CREATE TABLE IF NOT EXISTS cleaning_log_general (
    assignment_id BIGINT PRIMARY KEY REFERENCES cleaning_assignments(id) ON DELETE RESTRICT,
    activities TEXT[] NOT NULL DEFAULT '{}',
    other_activities TEXT NOT NULL DEFAULT '',
    compliance TEXT NOT NULL,
    observations TEXT NOT NULL DEFAULT '',
    problems TEXT NOT NULL DEFAULT '',
    incidents TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_log_general_compliance_check
        CHECK (compliance IN ('Completo', 'Parcial', 'No realizado'))
);

CREATE TABLE IF NOT EXISTS cleaning_log_windows (
    assignment_id BIGINT PRIMARY KEY REFERENCES cleaning_assignments(id) ON DELETE RESTRICT,
    windows_cleaned TEXT NOT NULL,
    windows_count INTEGER,
    pending BOOLEAN NOT NULL DEFAULT FALSE,
    pending_detail TEXT NOT NULL DEFAULT '',
    problems TEXT NOT NULL DEFAULT '',
    observations TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_log_windows_cleaned_check
        CHECK (windows_cleaned IN ('Sí', 'No', 'No me correspondía')),
    CONSTRAINT cleaning_log_windows_count_check
        CHECK (windows_count IS NULL OR windows_count >= 0)
);

CREATE TABLE IF NOT EXISTS cleaning_log_laundry (
    assignment_id BIGINT PRIMARY KEY REFERENCES cleaning_assignments(id) ON DELETE RESTRICT,
    handled BOOLEAN NOT NULL,
    sheets_removed BOOLEAN NOT NULL DEFAULT FALSE,
    sheets_washed BOOLEAN NOT NULL DEFAULT FALSE,
    sheet_sets_removed INTEGER NOT NULL DEFAULT 0,
    sheet_sets_delivered INTEGER NOT NULL DEFAULT 0,
    sheet_sets_to_laundry INTEGER NOT NULL DEFAULT 0,
    clean_sets_left INTEGER,
    towels_removed INTEGER NOT NULL DEFAULT 0,
    towels_delivered INTEGER NOT NULL DEFAULT 0,
    towels_to_laundry INTEGER NOT NULL DEFAULT 0,
    other_textiles_to_laundry TEXT NOT NULL DEFAULT '',
    other_textiles TEXT NOT NULL DEFAULT '',
    observations TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_log_laundry_counts_check CHECK (
        sheet_sets_removed >= 0 AND sheet_sets_delivered >= 0
        AND sheet_sets_to_laundry >= 0
        AND (clean_sets_left IS NULL OR clean_sets_left >= 0)
        AND towels_removed >= 0 AND towels_delivered >= 0
        AND towels_to_laundry >= 0
    )
);

-- =========================================================
-- 5. CALIFICACIONES (INDIVIDUALES, SOLO ADMINISTRACIÓN)
-- =========================================================

CREATE TABLE IF NOT EXISTS cleaning_ratings (
    id BIGSERIAL PRIMARY KEY,
    assignment_id BIGINT NOT NULL UNIQUE
        REFERENCES cleaning_assignments(id) ON DELETE RESTRICT,
    score SMALLINT NOT NULL,
    observations TEXT NOT NULL DEFAULT '',
    positives TEXT NOT NULL DEFAULT '',
    improvements TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_ratings_score_check CHECK (score BETWEEN 1 AND 5)
);

-- =========================================================
-- 6. PAGOS AL PERSONAL Y DISTRIBUCIÓN DE INGRESOS
-- =========================================================
-- Separado por completo de `payments` (ingresos de la plataforma).

CREATE TABLE IF NOT EXISTS cleaning_worker_payments (
    id BIGSERIAL PRIMARY KEY,
    worker_id BIGINT NOT NULL REFERENCES cleaning_workers(id) ON DELETE RESTRICT,
    amount BIGINT NOT NULL,
    paid_on DATE NOT NULL DEFAULT CURRENT_DATE,
    method TEXT NOT NULL DEFAULT 'Transferencia',
    reference TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    voided_at TIMESTAMPTZ,
    void_reason TEXT NOT NULL DEFAULT '',
    CONSTRAINT cleaning_worker_payments_amount_check CHECK (amount > 0)
);

-- Monto que le corresponde a cada trabajadora por un servicio. La suma de un
-- servicio nunca supera su precio (lo garantiza un trigger).
CREATE TABLE IF NOT EXISTS cleaning_earnings (
    id BIGSERIAL PRIMARY KEY,
    assignment_id BIGINT NOT NULL UNIQUE
        REFERENCES cleaning_assignments(id) ON DELETE RESTRICT,
    amount BIGINT NOT NULL,
    percent NUMERIC(5, 2),
    payment_id BIGINT REFERENCES cleaning_worker_payments(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT cleaning_earnings_amount_check CHECK (amount >= 0),
    CONSTRAINT cleaning_earnings_percent_check
        CHECK (percent IS NULL OR percent BETWEEN 0 AND 100)
);

CREATE INDEX IF NOT EXISTS idx_cleaning_earnings_payment
    ON cleaning_earnings (payment_id);
CREATE INDEX IF NOT EXISTS idx_audit_entity
    ON audit_log (entity, entity_id, created_at);

-- =========================================================
-- 7. updated_at
-- =========================================================

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'cleaning_workers', 'cleaning_requests', 'cleaning_assignments',
        'cleaning_log_general', 'cleaning_log_windows', 'cleaning_log_laundry',
        'cleaning_ratings', 'cleaning_earnings'
    ] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS trg_%s_updated_at ON %I', t, t);
        EXECUTE format(
            'CREATE TRIGGER trg_%s_updated_at BEFORE UPDATE ON %I '
            'FOR EACH ROW EXECUTE FUNCTION public.set_updated_at()', t, t);
    END LOOP;
END;
$$;

-- =========================================================
-- 8. REGLAS DE INTEGRIDAD
-- =========================================================

-- Un cupo vigente debe existir en la solicitud (no más trabajadoras que
-- cupos). Bloquea la fila de la solicitud para serializar tomas simultáneas.
CREATE OR REPLACE FUNCTION public.cleaning_assignment_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_slots SMALLINT;
BEGIN
    IF NEW.status IN ('pendiente', 'aprobada') THEN
        SELECT slots INTO v_slots
        FROM public.cleaning_requests
        WHERE id = NEW.request_id
        FOR UPDATE;
        IF NEW.slot_number > v_slots THEN
            RAISE EXCEPTION 'El cupo % no está habilitado en esta solicitud', NEW.slot_number
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_assignment_guard ON cleaning_assignments;
CREATE TRIGGER trg_cleaning_assignment_guard
BEFORE INSERT OR UPDATE OF status, slot_number, request_id ON cleaning_assignments
FOR EACH ROW EXECUTE FUNCTION public.cleaning_assignment_guard();

-- No se pueden quitar cupos ocupados ni bajar el precio por debajo de lo ya
-- distribuido entre las trabajadoras.
CREATE OR REPLACE FUNCTION public.cleaning_request_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_distributed BIGINT;
BEGIN
    IF NEW.slots < OLD.slots AND EXISTS (
        SELECT 1 FROM public.cleaning_assignments a
        WHERE a.request_id = NEW.id
          AND a.status IN ('pendiente', 'aprobada')
          AND a.slot_number > NEW.slots
    ) THEN
        RAISE EXCEPTION 'No se puede quitar un cupo que está ocupado'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.price IS DISTINCT FROM OLD.price THEN
        SELECT COALESCE(SUM(e.amount), 0) INTO v_distributed
        FROM public.cleaning_earnings e
        JOIN public.cleaning_assignments a ON a.id = e.assignment_id
        WHERE a.request_id = NEW.id;
        IF v_distributed > COALESCE(NEW.price, 0) THEN
            RAISE EXCEPTION 'El precio no puede ser menor que lo ya distribuido'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_request_guard ON cleaning_requests;
CREATE TRIGGER trg_cleaning_request_guard
BEFORE UPDATE ON cleaning_requests
FOR EACH ROW EXECUTE FUNCTION public.cleaning_request_guard();

-- La suma de la distribución nunca supera el precio del servicio, y solo
-- reciben dinero las trabajadoras aprobadas. Un monto ya pagado no cambia.
CREATE OR REPLACE FUNCTION public.cleaning_earnings_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_request_id BIGINT;
    v_status TEXT;
    v_price BIGINT;
    v_total BIGINT;
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.payment_id IS NOT NULL
       AND NEW.amount IS DISTINCT FROM OLD.amount THEN
        RAISE EXCEPTION 'No se puede cambiar un monto que ya fue pagado'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT a.request_id, a.status INTO v_request_id, v_status
    FROM public.cleaning_assignments a WHERE a.id = NEW.assignment_id;
    IF v_status <> 'aprobada' THEN
        RAISE EXCEPTION 'Solo se asignan ingresos a trabajadoras aprobadas'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT price INTO v_price
    FROM public.cleaning_requests WHERE id = v_request_id FOR UPDATE;
    SELECT COALESCE(SUM(e.amount), 0) INTO v_total
    FROM public.cleaning_earnings e
    JOIN public.cleaning_assignments a ON a.id = e.assignment_id
    -- Se excluye la fila de la misma asignación (única por asignación), así
    -- la regla funciona igual en INSERT, UPDATE e INSERT ... ON CONFLICT.
    WHERE a.request_id = v_request_id AND e.assignment_id <> NEW.assignment_id;
    IF v_total + NEW.amount > COALESCE(v_price, 0) THEN
        RAISE EXCEPTION 'La distribución supera el precio del servicio'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_earnings_guard ON cleaning_earnings;
CREATE TRIGGER trg_cleaning_earnings_guard
BEFORE INSERT OR UPDATE ON cleaning_earnings
FOR EACH ROW EXECUTE FUNCTION public.cleaning_earnings_guard();

-- =========================================================
-- 9. PRECIO DEL ASEO DESDE LA LÓGICA EXISTENTE (SOLO LECTURA)
-- =========================================================
-- 1) gasto "aseo" de la liquidación guardada para la reserva;
-- 2) valor habitual "aseo" del departamento (owner_liquidation_settings);
-- 3) sin precio: queda por definir. No se inventa un valor.

CREATE OR REPLACE FUNCTION public.cleaning_price_for(
    p_reservation_id BIGINT,
    p_department_id BIGINT,
    OUT price BIGINT,
    OUT source TEXT
)
LANGUAGE plpgsql
STABLE
SET search_path = ''
AS $$
DECLARE
    v_doc JSONB;
    v_text TEXT;
BEGIN
    SELECT ol.expenses INTO v_doc
    FROM public.owner_liquidations ol
    WHERE ol.reservation_id = p_reservation_id;
    IF jsonb_typeof(v_doc) = 'string' THEN
        v_doc := (v_doc #>> '{}')::jsonb;
    END IF;
    IF jsonb_typeof(v_doc) = 'array' THEN
        SELECT e ->> 'amount' INTO v_text
        FROM jsonb_array_elements(v_doc) e
        WHERE e ->> 'code' = 'aseo'
        LIMIT 1;
        IF v_text ~ '^[0-9]+$' AND v_text::BIGINT > 0 THEN
            price := v_text::BIGINT;
            source := 'liquidacion';
            RETURN;
        END IF;
    END IF;

    SELECT s.usual_costs INTO v_doc
    FROM public.owner_liquidation_settings s
    WHERE s.department_id = p_department_id;
    IF jsonb_typeof(v_doc) = 'string' THEN
        v_doc := (v_doc #>> '{}')::jsonb;
    END IF;
    IF jsonb_typeof(v_doc) = 'object' THEN
        v_text := v_doc ->> 'aseo';
        IF v_text ~ '^[0-9]+$' AND v_text::BIGINT > 0 THEN
            price := v_text::BIGINT;
            source := 'departamento';
            RETURN;
        END IF;
    END IF;

    price := NULL;
    source := 'sin_precio';
EXCEPTION WHEN OTHERS THEN
    -- Un JSON antiguo mal formado no debe impedir crear la solicitud.
    price := NULL;
    source := 'sin_precio';
END;
$$;

-- =========================================================
-- 10. SINCRONIZACIÓN RESERVA -> SOLICITUD DE ASEO
-- =========================================================
-- Crea la solicitud si no existe y la mantiene al día ante cambios de fecha,
-- de departamento, cancelación o reactivación, dejando cada cambio en
-- audit_log. El aseo se programa para el día del check-out.

CREATE OR REPLACE FUNCTION public.cleaning_sync_reservation(p_reservation_id BIGINT)
RETURNS BIGINT
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_res RECORD;
    v_req public.cleaning_requests%ROWTYPE;
    v_date DATE;
    v_price BIGINT;
    v_source TEXT;
    v_id BIGINT;
    v_cancelled BOOLEAN;
BEGIN
    SELECT r.id, r.department_id, r.check_out, r.status,
           d.condo, d.name
    INTO v_res
    FROM public.reservations r
    JOIN public.departments d ON d.id = r.department_id
    WHERE r.id = p_reservation_id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    v_date := left(v_res.check_out, 10)::DATE;
    v_cancelled := v_res.status = 'Cancelada';

    SELECT * INTO v_req
    FROM public.cleaning_requests
    WHERE origin_reservation_id = p_reservation_id
    FOR UPDATE;

    IF NOT FOUND THEN
        SELECT cp.price, cp.source INTO v_price, v_source
        FROM public.cleaning_price_for(p_reservation_id, v_res.department_id) cp;
        INSERT INTO public.cleaning_requests (
            origin_reservation_id, reservation_id, department_id,
            condo_name, department_name, service_date, price, price_source,
            status, cancelled_at, cancel_reason, cancelled_by_reservation
        ) VALUES (
            p_reservation_id, p_reservation_id, v_res.department_id,
            COALESCE(v_res.condo, ''), COALESCE(v_res.name, ''), v_date,
            v_price, v_source,
            CASE WHEN v_cancelled THEN 'cancelada' ELSE 'abierta' END,
            CASE WHEN v_cancelled THEN NOW() END,
            CASE WHEN v_cancelled THEN 'Reserva cancelada' ELSE '' END,
            v_cancelled
        )
        ON CONFLICT (origin_reservation_id) DO NOTHING
        RETURNING id INTO v_id;
        IF v_id IS NOT NULL THEN
            INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
            VALUES ('cleaning_request', v_id, 'creada', jsonb_build_object(
                'reserva', p_reservation_id, 'fecha', v_date,
                'precio', v_price, 'origen_precio', v_source
            ), 'sistema');
        END IF;
        RETURN v_id;
    END IF;

    -- Departamento de la reserva cambiado.
    IF v_req.department_id IS DISTINCT FROM v_res.department_id THEN
        UPDATE public.cleaning_requests
        SET department_id = v_res.department_id,
            schedule_changed_at = NOW()
        WHERE id = v_req.id;
        INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
        VALUES ('cleaning_request', v_req.id, 'departamento_cambiado', jsonb_build_object(
            'antes', v_req.condo_name || ' · ' || v_req.department_name,
            'ahora', COALESCE(v_res.condo, '') || ' · ' || COALESCE(v_res.name, '')
        ), 'sistema');
    END IF;
    IF v_req.condo_name <> COALESCE(v_res.condo, '')
       OR v_req.department_name <> COALESCE(v_res.name, '') THEN
        UPDATE public.cleaning_requests
        SET condo_name = COALESCE(v_res.condo, ''),
            department_name = COALESCE(v_res.name, '')
        WHERE id = v_req.id;
    END IF;

    -- Fecha de salida cambiada (salvo que la administración fijara la fecha).
    IF NOT v_req.service_date_manual AND v_req.service_date <> v_date
       AND v_req.status IN ('abierta', 'cancelada') THEN
        UPDATE public.cleaning_requests
        SET service_date = v_date, schedule_changed_at = NOW()
        WHERE id = v_req.id;
        INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
        VALUES ('cleaning_request', v_req.id, 'fecha_cambiada', jsonb_build_object(
            'antes', v_req.service_date, 'ahora', v_date
        ), 'sistema');
    END IF;

    -- Cancelación y reactivación de la reserva.
    IF v_cancelled AND v_req.status = 'abierta' THEN
        UPDATE public.cleaning_requests
        SET status = 'cancelada', cancelled_at = NOW(),
            cancel_reason = 'Reserva cancelada', cancelled_by_reservation = TRUE
        WHERE id = v_req.id;
        INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
        VALUES ('cleaning_request', v_req.id, 'cancelada',
                jsonb_build_object('motivo', 'Reserva cancelada'), 'sistema');
    ELSIF v_cancelled AND v_req.status = 'en_proceso' THEN
        INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
        VALUES ('cleaning_request', v_req.id, 'aviso',
                jsonb_build_object('motivo', 'La reserva se canceló con el aseo en proceso'),
                'sistema');
    ELSIF NOT v_cancelled AND v_req.status = 'cancelada'
          AND v_req.cancelled_by_reservation THEN
        UPDATE public.cleaning_requests
        SET status = 'abierta', cancelled_at = NULL, cancel_reason = '',
            cancelled_by_reservation = FALSE
        WHERE id = v_req.id;
        INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
        VALUES ('cleaning_request', v_req.id, 'reabierta',
                jsonb_build_object('motivo', 'Reserva reactivada'), 'sistema');
    END IF;

    -- Precio: se actualiza desde la fuente mientras no haya sido fijado a
    -- mano, el servicio no haya terminado y no exista distribución de dinero.
    IF v_req.price_source <> 'manual' AND v_req.status IN ('abierta', 'en_proceso')
       AND NOT EXISTS (
           SELECT 1 FROM public.cleaning_earnings e
           JOIN public.cleaning_assignments a ON a.id = e.assignment_id
           WHERE a.request_id = v_req.id
       ) THEN
        SELECT cp.price, cp.source INTO v_price, v_source
        FROM public.cleaning_price_for(p_reservation_id, v_res.department_id) cp;
        IF v_price IS DISTINCT FROM v_req.price OR v_source <> v_req.price_source THEN
            UPDATE public.cleaning_requests
            SET price = v_price, price_source = v_source
            WHERE id = v_req.id;
            INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
            VALUES ('cleaning_request', v_req.id, 'precio_actualizado', jsonb_build_object(
                'antes', v_req.price, 'ahora', v_price, 'origen', v_source
            ), 'sistema');
        END IF;
    END IF;

    RETURN v_req.id;
END;
$$;

-- Reconciliación: crea las solicitudes que falten y actualiza las vigentes.
-- p_since limita la revisión a reservas con salida desde esa fecha.
CREATE OR REPLACE FUNCTION public.cleaning_sync_all(p_since DATE DEFAULT NULL)
RETURNS INTEGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_id BIGINT;
    v_count INTEGER := 0;
BEGIN
    FOR v_id IN
        SELECT r.id FROM public.reservations r
        WHERE p_since IS NULL OR left(r.check_out, 10)::DATE >= p_since
           OR EXISTS (
               SELECT 1 FROM public.cleaning_requests cr
               WHERE cr.origin_reservation_id = r.id
                 AND cr.status IN ('abierta', 'en_proceso')
           )
        ORDER BY r.id
    LOOP
        PERFORM public.cleaning_sync_reservation(v_id);
        v_count := v_count + 1;
    END LOOP;
    RETURN v_count;
END;
$$;

-- Trigger de reservas: nunca debe impedir guardar la reserva.
CREATE OR REPLACE FUNCTION public.cleaning_on_reservation_change()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    BEGIN
        PERFORM public.cleaning_sync_reservation(NEW.id);
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'Aseo: no se pudo sincronizar la reserva %: %', NEW.id, SQLERRM;
    END;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_reservation_insert ON reservations;
CREATE TRIGGER trg_cleaning_reservation_insert
AFTER INSERT ON reservations
FOR EACH ROW EXECUTE FUNCTION public.cleaning_on_reservation_change();

DROP TRIGGER IF EXISTS trg_cleaning_reservation_update ON reservations;
CREATE TRIGGER trg_cleaning_reservation_update
AFTER UPDATE OF department_id, check_out, status ON reservations
FOR EACH ROW EXECUTE FUNCTION public.cleaning_on_reservation_change();

-- Al eliminar una reserva, su solicitud se cancela y conserva el historial.
CREATE OR REPLACE FUNCTION public.cleaning_on_reservation_delete()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_id BIGINT;
BEGIN
    BEGIN
        UPDATE public.cleaning_requests
        SET status = 'cancelada', cancelled_at = NOW(),
            cancel_reason = 'Reserva eliminada', cancelled_by_reservation = FALSE
        WHERE origin_reservation_id = OLD.id AND status = 'abierta'
        RETURNING id INTO v_id;
        IF v_id IS NOT NULL THEN
            INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
            VALUES ('cleaning_request', v_id, 'cancelada',
                    jsonb_build_object('motivo', 'Reserva eliminada', 'reserva', OLD.id),
                    'sistema');
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'Aseo: no se pudo cancelar el aseo de la reserva %: %', OLD.id, SQLERRM;
    END;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_cleaning_reservation_delete ON reservations;
CREATE TRIGGER trg_cleaning_reservation_delete
BEFORE DELETE ON reservations
FOR EACH ROW EXECUTE FUNCTION public.cleaning_on_reservation_delete();

-- =========================================================
-- 11. SOLICITUDES PARA LAS RESERVAS VIGENTES
-- =========================================================
-- Solo reservas con salida desde hoy: las estadías ya terminadas son
-- anteriores al módulo y no se publican como aseos disponibles.

SELECT public.cleaning_sync_all((NOW() AT TIME ZONE 'America/Santiago')::DATE);

-- =========================================================
-- 12. RLS Y PERMISOS
-- =========================================================
-- La app se conecta con el rol postgres (no pasa por RLS). La Data API de
-- Supabase no debe poder leer estas tablas con las claves públicas.

ALTER TABLE cleaning_workers ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_worker_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_log_general ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_log_windows ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_log_laundry ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_ratings ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_worker_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE cleaning_earnings ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format(
                'REVOKE ALL ON cleaning_workers, cleaning_worker_sessions, '
                'cleaning_requests, cleaning_assignments, cleaning_log_general, '
                'cleaning_log_windows, cleaning_log_laundry, cleaning_ratings, '
                'cleaning_worker_payments, cleaning_earnings FROM %I', r);
            EXECUTE format(
                'REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
        END IF;
    END LOOP;
END;
$$;

-- Las funciones se conceden a PUBLIC por defecto; solo el dueño (la app)
-- debe poder ejecutarlas.
REVOKE EXECUTE ON FUNCTION public.cleaning_sync_all(DATE) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.cleaning_sync_reservation(BIGINT) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.cleaning_price_for(BIGINT, BIGINT) FROM PUBLIC;

COMMIT;
