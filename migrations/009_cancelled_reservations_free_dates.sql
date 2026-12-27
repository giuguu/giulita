-- =========================================================
-- 009. LAS RESERVAS CANCELADAS LIBERAN SUS FECHAS
-- =========================================================
-- La regla reservations_no_overlap impedía guardar una reserva nueva si sus
-- fechas se cruzaban con otra del mismo departamento, aunque esa otra
-- estuviera cancelada. El panel ya ignoraba las canceladas al revisar
-- cruces; esta migración deja la base de datos con el mismo criterio.
--
-- Solo cambia la regla: no modifica ni borra ninguna reserva. Una reserva
-- cancelada que se reactive vuelve a contar y no puede cruzarse con otra
-- vigente.
--
-- La app la aplica sola al abrir el panel. Se puede ejecutar más de una vez.

BEGIN;

ALTER TABLE public.reservations
    DROP CONSTRAINT IF EXISTS reservations_no_overlap;

ALTER TABLE public.reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        department_id WITH =,
        daterange(check_in_date, check_out_date, '[)') WITH &&
    ) WHERE (status <> 'Cancelada');

COMMIT;
