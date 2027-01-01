"""Funciones puras del módulo de aseo (sin base de datos ni Streamlit)."""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aseo  # noqa: E402
import aseo_pdf  # noqa: E402

TODAY = date(2026, 12, 27)


def req(**kw):
    base = {"status": "abierta", "slots": 1, "pending_count": 0,
            "approved_count": 0, "rejected_count": 0, "service_date": "2026-12-30"}
    base.update(kw)
    return base


class PasswordTests(unittest.TestCase):
    def test_hash_roundtrip_and_salt(self):
        h1 = aseo.hash_password("clave123456", iterations=1000)
        h2 = aseo.hash_password("clave123456", iterations=1000)
        self.assertNotEqual(h1, h2)
        self.assertTrue(aseo.verify_password("clave123456", h1))
        self.assertFalse(aseo.verify_password("clave123457", h1))
        self.assertFalse(aseo.verify_password("x", "basura"))

    def test_strength_rules(self):
        for bad in ("corta1", "sololetrasaqui", "1234567890", "ana12345678"):
            with self.assertRaises(aseo.AseoError):
                aseo.validate_password(bad, "ana")
        self.assertEqual(aseo.validate_password("limpieza2026", "ana"), "limpieza2026")

    def test_username(self):
        self.assertEqual(aseo.normalize_username("  Ana.Perez "), "ana.perez")
        self.assertEqual(aseo.normalize_username("María"), "maria")
        self.assertEqual(aseo.normalize_username("ñandú"), "nandu")
        for bad in ("ab", "con espacio", "x" * 41):
            with self.assertRaises(aseo.AseoError):
                aseo.normalize_username(bad)


class MoneyTests(unittest.TestCase):
    def test_split_exact_when_100(self):
        self.assertEqual(aseo.split_by_percent(25000, [50, 50]), [12500, 12500])
        self.assertEqual(sum(aseo.split_by_percent(25001, [50, 50])), 25001)
        self.assertEqual(sum(aseo.split_by_percent(10000, [33.33, 66.67])), 10000)

    def test_split_never_exceeds(self):
        self.assertLessEqual(sum(aseo.split_by_percent(9999, [40, 40])), 9999)
        with self.assertRaises(aseo.AseoError):
            aseo.split_by_percent(1000, [60, 50])
        with self.assertRaises(aseo.AseoError):
            aseo.split_by_percent(None, [100])

    def test_validate_distribution(self):
        self.assertEqual(aseo.validate_distribution(100, [60, 40]), [60, 40])
        with self.assertRaises(aseo.AseoError):
            aseo.validate_distribution(100, [60, 41])
        with self.assertRaises(aseo.AseoError):
            aseo.validate_distribution(100, [-1])
        with self.assertRaises(aseo.AseoError):
            aseo.validate_distribution(None, [0])

    def test_income_summary(self):
        rows = [
            {"amount": 10000, "request_status": "finalizada", "payment_id": 1},
            {"amount": 8000, "request_status": "finalizada", "payment_id": None},
            {"amount": 5000, "request_status": "abierta", "payment_id": None},
            {"amount": 3000, "request_status": "cancelada", "payment_id": None},
        ]
        self.assertEqual(aseo.income_summary(rows), {
            "services_done": 2, "generated": 18000, "pending": 8000,
            "paid": 10000, "upcoming": 5000,
        })


class PendingPdfTests(unittest.TestCase):
    ITEMS = [
        {"request_id": 2, "service_date": "2026-12-20", "condo_name": "Mar & Sol",
         "department_name": "Depto 2", "amount": 20000},
        {"request_id": 1, "service_date": "2026-12-10", "condo_name": "Mar & Sol",
         "department_name": "Depto 1", "amount": 15000, "extra_kind": None},
        {"request_id": 2, "service_date": "2026-12-20", "condo_name": "Mar & Sol",
         "department_name": "Depto 2", "amount": 5000, "kind": "sabanas"},
        {"request_id": 1, "service_date": "2026-12-10", "condo_name": "Mar & Sol",
         "department_name": "Depto 1", "amount": 3000, "extra_kind": "ventanas"},
    ]

    def test_groups_by_service(self):
        rows = aseo_pdf.pending_services(self.ITEMS)
        self.assertEqual([r["request_id"] for r in rows], [1, 2])
        self.assertEqual(rows[0]["amounts"], {"aseo": 15000, "ventanas": 3000})
        self.assertEqual([r["total"] for r in rows], [18000, 25000])

    def test_pdf_and_filename(self):
        data = aseo_pdf.pending_statement_pdf("Ana <Pérez>", self.ITEMS, TODAY)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(aseo_pdf.pending_filename("Ana Pérez", TODAY),
                         "liquidacion_aseo_ana_perez_2026-12-27.pdf")


class StateTests(unittest.TestCase):
    def test_states(self):
        self.assertEqual(aseo.request_state(req(), TODAY)[0], "Disponible")
        self.assertEqual(aseo.request_state(req(pending_count=1), TODAY)[0],
                         "Pendiente de aprobación")
        self.assertEqual(aseo.request_state(req(approved_count=1), TODAY)[0], "Asignada")
        self.assertEqual(aseo.request_state(req(slots=2, approved_count=1), TODAY)[0],
                         "Cupo disponible")
        self.assertEqual(aseo.request_state(req(service_date="2026-12-01"), TODAY)[0],
                         "Vencida sin asignar")
        self.assertEqual(aseo.request_state(req(status="cancelada"), TODAY)[0], "Cancelada")

    def test_admin_filters(self):
        free = req()
        taken = req(pending_count=1)
        self.assertTrue(aseo.matches_admin_filter(free, "Disponibles", TODAY))
        self.assertTrue(aseo.matches_admin_filter(taken, "Disponibles", TODAY))
        self.assertFalse(aseo.matches_admin_filter(req(approved_count=1), "Disponibles", TODAY))
        self.assertTrue(aseo.matches_admin_filter(taken, "Tomadas", TODAY))
        self.assertTrue(aseo.matches_admin_filter(taken, "Pendientes de aprobación", TODAY))
        self.assertTrue(aseo.matches_admin_filter(req(rejected_count=1), "Rechazadas", TODAY))

    def test_my_groups(self):
        rows = [
            {"assignment_status": "pendiente", "request_status": "abierta",
             "service_date": "2026-12-30"},
            {"assignment_status": "aprobada", "request_status": "abierta",
             "service_date": "2026-12-29", "started_at": None, "finished_at": None},
            {"assignment_status": "aprobada", "request_status": "en_proceso",
             "service_date": "2026-12-27", "started_at": "x", "finished_at": None},
            {"assignment_status": "aprobada", "request_status": "finalizada",
             "service_date": "2026-12-20", "started_at": "x", "finished_at": "y"},
            {"assignment_status": "rechazada", "request_status": "abierta",
             "service_date": "2026-12-30"},
        ]
        groups = aseo.my_assignment_groups(rows, TODAY)
        self.assertEqual(len(groups["Pendientes de aprobación"]), 1)
        self.assertEqual(len(groups["Próximos aseos"]), 1)
        self.assertEqual(len(groups["En proceso"]), 1)
        self.assertEqual(len(groups["Finalizados"]), 1)
        self.assertEqual(len(groups["Historial"]), 5)


class OrderTests(unittest.TestCase):
    def test_chronological_nearest_first_then_recent_past(self):
        rows = [{"service_date": date(2026, 12, d)} for d in (20, 30, 27, 25, 29)]
        self.assertEqual([r["service_date"].day for r in aseo.chronological(rows, TODAY)],
                         [27, 29, 30, 25, 20])


class CleaningDatesTests(unittest.TestCase):
    def test_free_from_and_arrival(self):
        self.assertEqual(aseo.cleaning_dates({
            "service_date": date(2027, 1, 9),
            "prev_check_out": "2027-01-07", "prev_check_out_time": "12:00",
            "next_check_in": "2027-01-09", "next_check_in_time": "16:00",
        }), {"free_from": "jueves 7 de enero, 12:00", "arrives": "sábado 9 de enero, 16:00",
             "ready_by": "Debe estar listo antes de las 16:00", "same_day": False})

    def test_same_day_and_default_times(self):
        self.assertEqual(aseo.cleaning_dates({
            "service_date": date(2027, 1, 30), "prev_check_out": "2027-01-30",
            "prev_check_out_time": None, "next_check_in": "2027-01-30", "next_check_in_time": "",
        }), {"free_from": "sábado 30 de enero, 11:00", "arrives": "sábado 30 de enero, 15:00",
             "ready_by": "Debe estar listo antes de las 15:00", "same_day": True})

    def test_without_neighbouring_reservations(self):
        self.assertEqual(aseo.cleaning_dates({"service_date": date(2027, 2, 9)}), {
            "free_from": "sin reserva anterior", "arrives": "sin reserva próxima",
            "ready_by": "", "same_day": False})

    def test_date_set_by_hand_before_arrival(self):
        self.assertEqual(aseo.cleaning_dates({
            "service_date": date(2027, 1, 8), "next_check_in": "2027-01-09"})["ready_by"], "")


if __name__ == "__main__":
    unittest.main()
