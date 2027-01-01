-- 013. EL ASEO SE HACE ANTES DE QUE LLEGUEN LOS TURISTAS
-- =========================================================
-- El aseo de una reserva deja de fecharse a la salida de sus huéspedes: su
-- fecha es el día de llegada, como límite. No borra datos.
-- El código la aplica sola al abrir el panel o el portal.

BEGIN;

CREATE OR REPLACE FUNCTION public.cleaning_sync_reservation(p_reservation_id BIGINT)
RETURNS BIGINT
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_res RECORD;
    v_req RECORD;
    v_date DATE;
    v_price BIGINT;
    v_source TEXT;
    v_id BIGINT;
    v_cancelled BOOLEAN;
BEGIN
    SELECT r.id, r.department_id, r.check_in, r.status,
           d.condo, d.name
    INTO v_res
    FROM public.reservations r
    JOIN public.departments d ON d.id = r.department_id
    WHERE r.id = p_reservation_id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    v_date := left(v_res.check_in, 10)::DATE;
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

    -- Fecha de llegada cambiada (salvo que la administración fijara la fecha).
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
-- p_since limita la revisión a reservas con llegada desde esa fecha.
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
        WHERE p_since IS NULL OR left(r.check_in, 10)::DATE >= p_since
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

DROP TRIGGER IF EXISTS trg_cleaning_reservation_update ON reservations;
CREATE TRIGGER trg_cleaning_reservation_update
AFTER UPDATE OF department_id, check_in, check_out, status ON reservations
FOR EACH ROW EXECUTE FUNCTION public.cleaning_on_reservation_change();

-- Los aseos con una trabajadora ya aprobada conservan el día acordado.
UPDATE public.cleaning_requests cr
SET service_date_manual = TRUE
WHERE cr.status = 'abierta' AND NOT cr.service_date_manual
  AND EXISTS (
      SELECT 1 FROM public.cleaning_assignments a
      WHERE a.request_id = cr.id AND a.status = 'aprobada'
  );

-- Los demás aseos abiertos pasan a la fecha de llegada (queda en audit_log).
SELECT public.cleaning_sync_all((NOW() AT TIME ZONE 'America/Santiago')::DATE);

COMMIT;
