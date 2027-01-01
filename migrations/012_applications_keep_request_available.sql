-- =========================================================
-- 012. EL ASEO SIGUE DISPONIBLE HASTA QUE SE APRUEBA A ALGUIEN
-- =========================================================
-- Una postulación pendiente ya no ocupa el cupo: varias trabajadoras pueden
-- postular al mismo aseo y solo la aprobada lo ocupa. No borra datos.
-- El código la aplica sola al abrir el panel o el portal.

BEGIN;

DROP INDEX IF EXISTS public.cleaning_assignments_active_slot_key;
CREATE UNIQUE INDEX cleaning_assignments_active_slot_key
    ON public.cleaning_assignments (request_id, slot_number)
    WHERE status = 'aprobada';

-- El número de cupo definitivo se asigna al aprobar.
UPDATE public.cleaning_assignments
SET slot_number = 1
WHERE status = 'pendiente' AND slot_number <> 1;

COMMIT;
