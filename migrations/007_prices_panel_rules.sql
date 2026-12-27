-- Migración: el panel «Precios» es la única fuente del precio del aseo.
--
-- Desde ahora el precio de cada solicitud de aseo vigente es exactamente el
-- valor del aseo de su departamento (cleaning_department_prices). Ya no se
-- toma del gasto de la liquidación ni del valor habitual, y no hay precios
-- distintos fijados a mano en solicitudes abiertas.
--
-- 1) Departamentos que aún no tienen valor: se rellenan con el último
--    precio que ya tenían sus solicitudes (no se inventan valores).
-- 2) Todas las solicitudes abiertas o en proceso pasan a tener el valor de
--    su departamento, dejando registro. Se exceptúan solo las que ya tienen
--    dinero distribuido entre trabajadoras (para no descuadrar el reparto).
-- 3) Los aseos finalizados o cancelados conservan su precio histórico.
--
-- No modifica las tablas ni los cálculos de liquidaciones.
-- El panel y el portal (aseo.ensure_prices_keys) la aplican solos si falta.
-- Es idempotente. No usar el signo de porcentaje en este archivo.

BEGIN;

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
    v_price BIGINT;
BEGIN
    -- Regla del panel «Precios»: el valor del aseo del departamento.
    SELECT dp.price INTO v_price
    FROM public.cleaning_department_prices dp
    WHERE dp.department_id = p_department_id;
    IF v_price IS NOT NULL AND v_price > 0 THEN
        price := v_price;
        source := 'departamento';
    ELSE
        price := NULL;
        source := 'sin_precio';
    END IF;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.cleaning_price_for(BIGINT, BIGINT) FROM PUBLIC;

-- 1) Rellenar los departamentos sin valor con el último precio usado.
INSERT INTO public.cleaning_department_prices (department_id, price)
SELECT DISTINCT ON (cr.department_id) cr.department_id, cr.price
FROM public.cleaning_requests cr
JOIN public.departments d ON d.id = cr.department_id
WHERE cr.price IS NOT NULL AND cr.price > 0 AND cr.status <> 'cancelada'
ORDER BY cr.department_id, cr.service_date DESC, cr.id DESC
ON CONFLICT (department_id) DO NOTHING;

-- 2) Solicitudes vigentes = valor del departamento (incluye las que tenían
--    un precio fijado a mano).
WITH target AS (
    SELECT cr.id, cr.price AS old_price, dp.price AS new_price
    FROM public.cleaning_requests cr
    LEFT JOIN public.cleaning_department_prices dp ON dp.department_id = cr.department_id
    WHERE cr.status IN ('abierta', 'en_proceso')
      AND NOT EXISTS (
          SELECT 1 FROM public.cleaning_earnings e
          JOIN public.cleaning_assignments a ON a.id = e.assignment_id
          WHERE a.request_id = cr.id
      )
      AND (cr.price IS DISTINCT FROM dp.price
           OR cr.price_source <> CASE WHEN dp.price IS NULL THEN 'sin_precio' ELSE 'departamento' END)
),
updated AS (
    UPDATE public.cleaning_requests cr
    SET price = t.new_price,
        price_source = CASE WHEN t.new_price IS NULL THEN 'sin_precio' ELSE 'departamento' END
    FROM target t
    WHERE cr.id = t.id
    RETURNING cr.id, t.old_price, t.new_price
)
INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
SELECT 'cleaning_request', u.id, 'precio_actualizado',
       jsonb_build_object('antes', u.old_price, 'ahora', u.new_price,
                          'origen', 'panel de precios'), 'sistema'
FROM updated u;

COMMIT;
