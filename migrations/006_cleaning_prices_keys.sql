-- Migración aditiva: valor del aseo por departamento y registro de llaves.
--
-- 1) cleaning_department_prices: lo que se paga por el aseo de cada
--    departamento. Toda reserva nueva toma este valor automáticamente.
--    Se rellena con los precios que ya existen en el sistema (valor
--    habitual «aseo» de la liquidación del departamento o, si no hay, el
--    último precio usado en una solicitud de ese departamento).
-- 2) department_keys: quién tiene hoy las llaves de cada departamento. Cada
--    cambio queda en audit_log (entity = 'department_keys').
--
-- No modifica las tablas ni los cálculos de liquidaciones: solo las lee.
-- La migración 007 reemplaza la regla de precio: el panel «Precios» es la
-- única fuente. Si se ejecuta este archivo a mano, ejecutar después el 007.
-- El panel y el portal (aseo.ensure_prices_keys) aplican este esquema si
-- falta, así que ejecutarlo a mano es opcional. Es idempotente.
-- No usar el signo de porcentaje en este archivo: se ejecuta a través de
-- psycopg2 sin parámetros.

BEGIN;

CREATE TABLE IF NOT EXISTS public.cleaning_department_prices (
    department_id BIGINT PRIMARY KEY REFERENCES public.departments(id) ON DELETE CASCADE,
    price BIGINT NOT NULL CHECK (price > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by TEXT NOT NULL DEFAULT 'sistema'
);

CREATE TABLE IF NOT EXISTS public.department_keys (
    department_id BIGINT PRIMARY KEY REFERENCES public.departments(id) ON DELETE CASCADE,
    holder TEXT NOT NULL DEFAULT 'administracion',
    worker_id BIGINT REFERENCES public.cleaning_workers(id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by TEXT NOT NULL DEFAULT 'admin',
    CONSTRAINT department_keys_holder_check CHECK (
        holder IN ('administracion', 'conserjeria', 'trabajadora', 'propietario', 'huesped', 'otro')
    ),
    CONSTRAINT department_keys_worker_check CHECK (
        (holder = 'trabajadora') = (worker_id IS NOT NULL)
    )
);

ALTER TABLE public.cleaning_department_prices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.department_keys ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE 'REVOKE ALL ON public.cleaning_department_prices FROM ' || quote_ident(r);
            EXECUTE 'REVOKE ALL ON public.department_keys FROM ' || quote_ident(r);
        END IF;
    END LOOP;
END;
$$;

-- Precio automático de una reserva, en este orden:
-- 1) valor del aseo del departamento (cleaning_department_prices);
-- 2) gasto «aseo» de la liquidación guardada para la reserva;
-- 3) valor habitual «aseo» del departamento en sus ajustes de liquidación;
-- 4) sin precio: queda por definir. No se inventa un valor.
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
    v_price BIGINT;
BEGIN
    SELECT dp.price INTO v_price
    FROM public.cleaning_department_prices dp
    WHERE dp.department_id = p_department_id;
    IF v_price IS NOT NULL AND v_price > 0 THEN
        price := v_price;
        source := 'departamento';
        RETURN;
    END IF;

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
    price := NULL;
    source := 'sin_precio';
END;
$$;

REVOKE EXECUTE ON FUNCTION public.cleaning_price_for(BIGINT, BIGINT) FROM PUBLIC;

-- Rellenar el valor por departamento con los precios que ya existen.
-- a) Valor habitual «aseo» de los ajustes de liquidación.
DO $$
DECLARE
    v_row RECORD;
    v_doc JSONB;
    v_text TEXT;
BEGIN
    FOR v_row IN SELECT s.department_id, s.usual_costs FROM public.owner_liquidation_settings s LOOP
        BEGIN
            v_doc := v_row.usual_costs::jsonb;
            IF jsonb_typeof(v_doc) = 'string' THEN
                v_doc := (v_doc #>> '{}')::jsonb;
            END IF;
            IF jsonb_typeof(v_doc) = 'object' THEN
                v_text := v_doc ->> 'aseo';
                IF v_text ~ '^[0-9]+$' AND v_text::BIGINT > 0 THEN
                    INSERT INTO public.cleaning_department_prices (department_id, price)
                    VALUES (v_row.department_id, v_text::BIGINT)
                    ON CONFLICT (department_id) DO NOTHING;
                END IF;
            END IF;
        EXCEPTION WHEN OTHERS THEN
            NULL;  -- un JSON antiguo mal formado no detiene la migración
        END;
    END LOOP;
END;
$$;

-- b) Si no hay valor habitual: el último precio usado en una solicitud del
--    departamento (fijado a mano o tomado de una liquidación).
INSERT INTO public.cleaning_department_prices (department_id, price)
SELECT DISTINCT ON (cr.department_id) cr.department_id, cr.price
FROM public.cleaning_requests cr
JOIN public.departments d ON d.id = cr.department_id
WHERE cr.price IS NOT NULL AND cr.price > 0 AND cr.status <> 'cancelada'
ORDER BY cr.department_id, cr.service_date DESC, cr.id DESC
ON CONFLICT (department_id) DO NOTHING;

-- Aplicar el valor a las solicitudes vigentes que no tienen precio fijado a
-- mano (la sincronización respeta los precios manuales y los aseos que ya
-- tienen dinero distribuido).
SELECT public.cleaning_sync_all((NOW() AT TIME ZONE 'America/Santiago')::DATE);

-- Aseos ya cerrados que quedaron sin precio: se completan con el valor del
-- departamento, dejando registro.
WITH filled AS (
    UPDATE public.cleaning_requests cr
    SET price = dp.price, price_source = 'departamento'
    FROM public.cleaning_department_prices dp
    WHERE dp.department_id = cr.department_id
      AND cr.price IS NULL AND cr.status = 'finalizada'
    RETURNING cr.id, cr.price
)
INSERT INTO public.audit_log (entity, entity_id, action, details, actor)
SELECT 'cleaning_request', f.id, 'precio_actualizado',
       jsonb_build_object('antes', NULL, 'ahora', f.price, 'origen', 'departamento'), 'sistema'
FROM filled f;

COMMIT;
