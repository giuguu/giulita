"""Pruebas de integración del módulo de aseo contra PostgreSQL real.

Crea una base desechable, aplica el esquema base, las migraciones 001, 002 y
003, y ejercita las funciones REALES de reservas y liquidaciones de app.py
(extraídas del AST, sin levantar Streamlit) junto con aseo.py.

Se omite si no está definida ASEO_TEST_DATABASE_URL, por ejemplo:

    ASEO_TEST_DATABASE_URL="host=localhost port=54329 user=postgres sslmode=require"

NUNCA apuntar esta variable a la base de producción: el test crea y borra
bases de datos.
"""

import ast
import json
import os
import sys
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
from psycopg2.extras import DictCursor

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aseo  # noqa: E402
import logic  # noqa: E402

BASE_DSN = os.environ.get("ASEO_TEST_DATABASE_URL", "")
DB_NAME = f"aseo_test_{os.getpid()}"
TODAY = datetime.now(ZoneInfo("America/Santiago")).date()

APP_FUNCTIONS = {
    "recompute_reservation", "save_reservation", "cancel_reservation",
    "reactivate_reservation", "delete_reservation", "save_owner_liquidation",
    "STATUS_CANCELLED",
}


class Cur:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=None):
        self._cur.execute(sql.replace("?", "%s"), params or ())
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount


class Conn:
    """Misma interfaz que PgConnection de app.py."""

    def __init__(self, dsn):
        self._conn = psycopg2.connect(dsn)

    def cursor(self):
        return Cur(self._conn.cursor(cursor_factory=DictCursor))

    def execute(self, sql, params=None):
        return self.cursor().execute(sql, params)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def load_app_functions(dsn):
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    body = []
    for node in tree.body:
        name = getattr(node, "name", None)
        if isinstance(node, ast.Assign):
            name = getattr(node.targets[0], "id", None)
        if name in APP_FUNCTIONS:
            if isinstance(node, ast.FunctionDef):
                node.decorator_list = []
            body.append(node)
    ns = {
        "psycopg2": psycopg2, "json": json, "date": date,
        "db": lambda: Conn(dsn), "today_cl": lambda: TODAY,
        "payment_status": logic.payment_status,
        "calculate_owner_liquidation": logic.calculate_owner_liquidation,
        "money": logic.money,
    }
    exec(compile(ast.Module(body, []), "app.py", "exec"), ns)
    return ns


@unittest.skipUnless(BASE_DSN, "Define ASEO_TEST_DATABASE_URL para las pruebas de integración")
class AseoIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin = psycopg2.connect(BASE_DSN + " dbname=postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {DB_NAME}")
            cur.execute(f"CREATE DATABASE {DB_NAME}")
        admin.close()
        cls.dsn = BASE_DSN + f" dbname={DB_NAME}"
        raw = psycopg2.connect(cls.dsn)
        raw.autocommit = True
        with raw.cursor() as cur:
            for path in (
                ROOT / "tests" / "fixtures" / "base_schema.sql",
                ROOT / "migrations" / "001_improvements.sql",
                ROOT / "migrations" / "002_owner_bank_details.sql",
                ROOT / "migrations" / "003_cleaning_staff.sql",
                ROOT / "migrations" / "003_cleaning_staff.sql",  # idempotente
            ):
                cur.execute(path.read_text(encoding="utf-8"))
            cur.execute("""
                INSERT INTO departments (condo, name, capacity) VALUES
                    ('Edificio Mar', '101', 4), ('Edificio Mar', '202', 2)
                RETURNING id
            """)
            cls.dept_a, cls.dept_b = [r[0] for r in cur.fetchall()]
            cur.execute("""
                UPDATE departments
                SET address='Av. Costanera 123', access_instructions='Llaves en conserjería'
                WHERE id=%s
            """, (cls.dept_a,))
            cur.execute("""
                INSERT INTO owner_liquidation_settings (department_id, usual_costs)
                VALUES (%s, '{"aseo": 25000, "sabanas": 8000}'::jsonb)
            """, (cls.dept_a,))
        raw.close()
        cls.app = load_app_functions(cls.dsn)
        cls.conn = Conn(cls.dsn)
        aseo.ensure_prices_keys(cls.conn)
        cls.w1 = aseo.create_worker(cls.conn, "Ana Pérez", "ana", "limpieza2026", "ana@correo.cl")
        cls.w2 = aseo.create_worker(cls.conn, "Berta Soto", "berta", "limpieza2027")
        cls.w3 = aseo.create_worker(cls.conn, "Carla Ruiz", "carla", "limpieza2028")

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        admin = psycopg2.connect(BASE_DSN + " dbname=postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")
        admin.close()

    # ----------------------------------------------------- utilidades
    def reserve(self, dept=None, start=3, nights=2, guest="Huésped"):
        ci = TODAY + timedelta(days=start)
        return self.app["save_reservation"](
            dept or self.dept_a, guest, "", ci, "15:00", ci + timedelta(days=nights),
            "11:00", 2, 50000, 30,
        )

    def request_for(self, rid):
        return dict(self.conn.execute(
            "SELECT * FROM cleaning_requests WHERE origin_reservation_id=%s", (rid,)
        ).fetchone())

    def scalar(self, sql, params=()):
        value = self.conn.execute(sql, params).fetchone()[0]
        self.conn.rollback()
        return value

    def complete_logs(self, aid, worker):
        aseo.save_general_log(self.conn, aid, worker, activities=["Baño completo"],
                              compliance="Completo")
        aseo.save_windows_log(self.conn, aid, worker, windows_cleaned="Sí", windows_count=4)
        aseo.save_laundry_log(self.conn, aid, worker, handled=True, sheets_removed=True,
                              sheet_sets_removed=2, sheet_sets_delivered=2,
                              sheet_sets_to_laundry=2, towels_removed=4,
                              towels_delivered=4)

    # ----------------------------------------------------- 1, 13: una solicitud por reserva
    def test_01_reservation_creates_exactly_one_request(self):
        rid = self.reserve(start=5)
        req = self.request_for(rid)
        self.assertEqual(req["service_date"], TODAY + timedelta(days=5))  # llegada
        self.assertEqual(req["price"], 25000)
        self.assertEqual(req["price_source"], "departamento")
        # Editar la reserva varias veces no duplica la solicitud.
        for price in (60000, 70000):
            self.app["save_reservation"](
                self.dept_a, "Huésped", "", TODAY + timedelta(days=5), "15:00",
                TODAY + timedelta(days=7), "11:00", 2, price, 30, None, rid,
            )
        aseo.sync_requests(self.conn)
        aseo.sync_requests(self.conn)
        self.assertEqual(self.scalar(
            "SELECT COUNT(*) FROM cleaning_requests WHERE origin_reservation_id=%s", (rid,)
        ), 1)
        # La base impide una segunda solicitud para la misma reserva.
        with self.assertRaises(psycopg2.errors.UniqueViolation):
            self.conn.execute("""
                INSERT INTO cleaning_requests (origin_reservation_id, service_date)
                VALUES (%s, CURRENT_DATE)
            """, (rid,))
        self.conn.rollback()

    def test_02_department_without_price_is_not_invented(self):
        rid = self.reserve(dept=self.dept_b, start=4)
        req = self.request_for(rid)
        self.assertIsNone(req["price"])
        self.assertEqual(req["price_source"], "sin_precio")

    def test_03_saved_liquidation_does_not_override_prices_panel(self):
        aseo.ensure_prices_keys(self.conn)
        rid = self.reserve(start=30)
        reservation = dict(self.conn.execute(
            "SELECT * FROM reservations WHERE id=%s", (rid,)
        ).fetchone())
        self.conn.rollback()
        self.app["save_owner_liquidation"](
            reservation, "Dueño", 10,
            [{"code": "aseo", "concept": "Aseo", "amount": 32000}], "", {"aseo": 25000},
        )
        aseo.sync_requests(self.conn)
        req = self.request_for(rid)
        self.assertEqual((req["price"], req["price_source"]), (25000, "departamento"))
        # La liquidación quedó guardada igual que siempre.
        self.assertEqual(self.scalar(
            "SELECT expenses_total FROM owner_liquidations WHERE reservation_id=%s", (rid,)
        ), 32000)

    # ----------------------------------------------------- 2, 3, 4, 6
    def test_04_request_stays_available_until_approved(self):
        rid = self.reserve(start=8)
        req = self.request_for(rid)
        ids = lambda w: {r["id"] for r in aseo.available_requests(self.conn, w)}
        self.assertIn(req["id"], ids(self.w1))
        self.assertIn(req["id"], ids(self.w2))
        aid = aseo.take_request(self.conn, req["id"], self.w1)
        # Sigue disponible para todas hasta que se aprueba a alguien.
        applied = lambda w: {r["id"]: r["applied"]
                             for r in aseo.available_requests(self.conn, w)}[req["id"]]
        self.assertFalse(applied(self.w2))
        self.assertTrue(applied(self.w1))
        mine = [r for r in aseo.my_assignments(self.conn, self.w1) if r["assignment_id"] == aid]
        self.assertEqual(mine[0]["assignment_status"], "pendiente")
        self.assertIsNotNone(mine[0]["taken_at"])
        with self.assertRaises(aseo.AseoError):
            aseo.take_request(self.conn, req["id"], self.w1)  # no postula dos veces
        other = aseo.take_request(self.conn, req["id"], self.w2)
        aseo.approve_assignment(self.conn, aid, "Confirmada")
        for w in (self.w1, self.w2, self.w3):
            self.assertNotIn(req["id"], ids(w))
        closed = aseo.get_my_assignment(self.conn, other, self.w2)
        self.assertEqual((closed["assignment_status"], closed["cancel_reason"]),
                         ("cancelada", aseo.ASSIGNED_TO_OTHER))
        with self.assertRaises(aseo.AseoError):
            aseo.approve_assignment(self.conn, other)
        with self.assertRaises(aseo.AseoError):
            aseo.take_request(self.conn, req["id"], self.w3)
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_assignments WHERE id=%s", (aid,)
        ), "aprobada")
        # Solo tras aprobar se ven los datos de acceso.
        detail = aseo.get_my_assignment(self.conn, aid, self.w1)
        self.assertEqual(detail["access_instructions"], "Llaves en conserjería")
        self.assertIsNone(aseo.get_my_assignment(self.conn, aid, self.w2))
        # Si se anula la asignación, quien no fue elegida puede volver a postular.
        aseo.cancel_assignment(self.conn, aid, "No puede ir")
        self.assertIn(req["id"], ids(self.w2))
        self.assertNotIn(req["id"], ids(self.w1))
        aseo.take_request(self.conn, req["id"], self.w2)

    # ----------------------------------------------------- 5
    def test_05_concurrent_approvals_single_slot(self):
        rid = self.reserve(start=11)
        req_id = self.request_for(rid)["id"]
        applications = [aseo.take_request(self.conn, req_id, w)
                        for w in (self.w1, self.w2, self.w3)]
        barrier = threading.Barrier(3)
        results = []

        def approve(aid):
            conn = Conn(self.dsn)
            try:
                barrier.wait()
                results.append(("ok", aseo.approve_assignment(conn, aid)))
            except aseo.AseoError as exc:
                results.append(("error", str(exc)))
            finally:
                conn.close()

        threads = [threading.Thread(target=approve, args=(a,)) for a in applications]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for r in results if r[0] == "ok"), 1, results)
        self.assertEqual(self.scalar("""
            SELECT COUNT(*) FROM cleaning_assignments
            WHERE request_id=%s AND status IN ('pendiente', 'aprobada')
        """, (req_id,)), 1)

    def test_06_db_blocks_more_workers_than_slots(self):
        rid = self.reserve(start=14)
        req_id = self.request_for(rid)["id"]
        aseo.approve_assignment(self.conn, aseo.take_request(self.conn, req_id, self.w1))
        with self.assertRaises(psycopg2.errors.UniqueViolation):
            self.conn.execute("""
                INSERT INTO cleaning_assignments (request_id, worker_id, slot_number, status)
                VALUES (%s, %s, 1, 'aprobada')
            """, (req_id, self.w2))
        self.conn.rollback()
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.conn.execute("""
                INSERT INTO cleaning_assignments (request_id, worker_id, slot_number)
                VALUES (%s, %s, 2)
            """, (req_id, self.w2))
        self.conn.rollback()

    # ----------------------------------------------------- 7, 8
    def test_07_two_slots_and_rejection_frees_slot(self):
        rid = self.reserve(start=17)
        req_id = self.request_for(rid)["id"]
        a1 = aseo.take_request(self.conn, req_id, self.w1)
        aseo.approve_assignment(self.conn, a1)
        aseo.set_request_slots(self.conn, req_id, 2)
        # La primera trabajadora conserva su asignación.
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_assignments WHERE id=%s", (a1,)), "aprobada")
        a2 = aseo.take_request(self.conn, req_id, self.w2)
        aseo.reject_assignment(self.conn, a2, "Otra fecha")
        a3 = aseo.take_request(self.conn, req_id, self.w3)
        with self.assertRaises(aseo.AseoError):  # rechazada no puede volver a tomar
            aseo.take_request(self.conn, req_id, self.w2)
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_assignments WHERE id=%s", (a2,)), "rechazada")
        aseo.approve_assignment(self.conn, a3)
        self.assertEqual(self.scalar(
            "SELECT slot_number FROM cleaning_assignments WHERE id=%s", (a3,)), 2)
        with self.assertRaises(aseo.AseoError):
            aseo.set_request_slots(self.conn, req_id, 1)  # cupo 2 ocupado
        self.assertEqual(self.scalar(
            "SELECT COUNT(*) FROM cleaning_requests WHERE origin_reservation_id=%s", (rid,)), 1)
        partners = {r["assignment_id"]: r["partners"] for r in aseo.my_assignments(self.conn, self.w1)}
        self.assertEqual(partners[a1], "Carla Ruiz")

    # ----------------------------------------------------- 9, 10, 11, 12
    def test_08_logs_ratings_and_income_split(self):
        rid = self.reserve(start=20)
        req_id = self.request_for(rid)["id"]
        aseo.set_request_slots(self.conn, req_id, 2)
        a1 = aseo.take_request(self.conn, req_id, self.w1)
        a2 = aseo.take_request(self.conn, req_id, self.w2)
        aseo.approve_assignment(self.conn, a1)
        aseo.approve_assignment(self.conn, a2)

        with self.assertRaises(aseo.AseoError):  # faltan secciones
            aseo.finish_service(self.conn, a1, self.w1, "Completado")
        with self.assertRaises(aseo.AseoError):  # no puede escribir en el de otra
            aseo.save_general_log(self.conn, a2, self.w1, activities=["Baño completo"],
                                  compliance="Completo")
        self.complete_logs(a1, self.w1)
        aseo.save_general_log(self.conn, a2, self.w2, activities=["Cocina y loza"],
                              compliance="Parcial", problems="Falta detergente")
        aseo.save_windows_log(self.conn, a2, self.w2, windows_cleaned="No me correspondía")
        aseo.save_laundry_log(self.conn, a2, self.w2, handled=False)
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_requests WHERE id=%s", (req_id,)), "en_proceso")

        logs1, logs2 = aseo.get_logs(self.conn, a1), aseo.get_logs(self.conn, a2)
        self.assertEqual(logs1["general"]["activities"], ["Baño completo"])
        self.assertEqual(logs2["general"]["activities"], ["Cocina y loza"])
        self.assertEqual(logs1["windows"]["windows_count"], 4)
        self.assertEqual(logs2["windows"]["windows_cleaned"], "No me correspondía")
        self.assertEqual(logs1["laundry"]["sheet_sets_to_laundry"], 2)
        self.assertFalse(logs2["laundry"]["handled"])

        aseo.finish_service(self.conn, a1, self.w1, "Completado")
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_requests WHERE id=%s", (req_id,)), "en_proceso")
        with self.assertRaises(aseo.AseoError):  # registro cerrado
            aseo.save_general_log(self.conn, a1, self.w1, activities=["Baño completo"],
                                  compliance="Completo")
        aseo.finish_service(self.conn, a2, self.w2, "Completado con observaciones")
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_requests WHERE id=%s", (req_id,)), "finalizada")
        # Dos trabajadoras: no hay reparto automático, lo define la administración.
        self.assertEqual(self.scalar("""
            SELECT COUNT(*) FROM cleaning_earnings e
            JOIN cleaning_assignments a ON a.id=e.assignment_id WHERE a.request_id=%s
        """, (req_id,)), 0)

        # Calificaciones individuales.
        aseo.save_rating(self.conn, a1, 5, positives="Muy prolija")
        aseo.save_rating(self.conn, a2, 3, improvements="Revisar cocina")
        self.assertEqual([r["score"] for r in aseo.worker_ratings(self.conn, self.w1)
                          if r["service_date"] == TODAY + timedelta(days=20)], [5])
        self.assertEqual([r["score"] for r in aseo.worker_ratings(self.conn, self.w2)
                          if r["service_date"] == TODAY + timedelta(days=20)], [3])

        # Distribución: nunca supera el precio (25.000) y no se duplica.
        with self.assertRaises(aseo.AseoError):
            aseo.set_distribution(self.conn, req_id, [
                {"assignment_id": a1, "amount": 15000}, {"assignment_id": a2, "amount": 15000}])
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.conn.execute(
                "INSERT INTO cleaning_earnings (assignment_id, amount) VALUES (%s, 30000)", (a1,))
        self.conn.rollback()
        amounts = aseo.split_by_percent(25000, [60, 40])
        aseo.set_distribution(self.conn, req_id, [
            {"assignment_id": a1, "amount": amounts[0], "percent": 60},
            {"assignment_id": a2, "amount": amounts[1], "percent": 40}])
        # Invertir el reparto funciona (rebajas antes que aumentos).
        aseo.set_distribution(self.conn, req_id, [
            {"assignment_id": a1, "amount": 10000}, {"assignment_id": a2, "amount": 15000}])
        with self.assertRaises(aseo.AseoError):  # precio menor que lo distribuido
            aseo.set_request_price(self.conn, req_id, 20000)

        rows1 = [r for r in aseo.worker_earnings(self.conn, self.w1) if r["request_id"] == req_id]
        self.assertEqual(rows1[0]["amount"], 10000)
        pay = aseo.record_worker_payment(self.conn, self.w1, [rows1[0]["earning_id"]], TODAY)
        with self.assertRaises(aseo.AseoError):  # monto pagado no cambia
            aseo.set_distribution(self.conn, req_id, [{"assignment_id": a1, "amount": 9000}])
        summary = aseo.income_summary(aseo.worker_earnings(self.conn, self.w1))
        self.assertGreaterEqual(summary["paid"], 10000)
        aseo.void_worker_payment(self.conn, pay, "Error de transferencia")
        rows1 = [r for r in aseo.worker_earnings(self.conn, self.w1) if r["request_id"] == req_id]
        self.assertIsNone(rows1[0]["payment_id"])
        self.assertIsNotNone(self.scalar(
            "SELECT voided_at FROM cleaning_worker_payments WHERE id=%s", (pay,)))

    def test_09_single_worker_gets_full_price_automatically(self):
        rid = self.reserve(start=23)
        req_id = self.request_for(rid)["id"]
        aid = aseo.take_request(self.conn, req_id, self.w3)
        aseo.approve_assignment(self.conn, aid)
        aseo.start_service(self.conn, aid, self.w3)
        self.complete_logs(aid, self.w3)
        aseo.finish_service(self.conn, aid, self.w3, "Completado")
        self.assertEqual(self.scalar(
            "SELECT amount FROM cleaning_earnings WHERE assignment_id=%s", (aid,)), 25000)

    # ----------------------------------------------------- 14: historial y cambios de reserva
    def test_10_reservation_changes_keep_history(self):
        rid = self.reserve(start=26)
        req = self.request_for(rid)
        aid = aseo.take_request(self.conn, req["id"], self.w1)
        # Cambio de fecha.
        self.app["save_reservation"](
            self.dept_a, "Huésped", "", TODAY + timedelta(days=26), "15:00",
            TODAY + timedelta(days=29), "11:00", 2, 50000, 30, None, rid,
        )
        req = self.request_for(rid)  # alargar la estadía no mueve el aseo
        self.assertEqual(req["service_date"], TODAY + timedelta(days=26))
        self.assertIsNone(req["schedule_changed_at"])
        self.app["save_reservation"](
            self.dept_a, "Huésped", "", TODAY + timedelta(days=27), "15:00",
            TODAY + timedelta(days=29), "11:00", 2, 50000, 30, None, rid,
        )
        req = self.request_for(rid)
        self.assertEqual(req["service_date"], TODAY + timedelta(days=27))
        self.assertIsNotNone(req["schedule_changed_at"])
        # Cancelación y reactivación.
        self.app["cancel_reservation"](rid, "No viajó")
        self.assertEqual(self.request_for(rid)["status"], "cancelada")
        self.assertNotIn(req["id"], {r["id"] for r in aseo.available_requests(self.conn, self.w2)})
        self.app["reactivate_reservation"](rid)
        self.assertEqual(self.request_for(rid)["status"], "abierta")
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_assignments WHERE id=%s", (aid,)), "pendiente")
        actions = [h["action"] for h in aseo.request_history(self.conn, req["id"])]
        for expected in ("creada", "tomada", "fecha_cambiada", "cancelada", "reabierta"):
            self.assertIn(expected, actions)

    def test_11_deleting_reservation_keeps_request(self):
        rid = self.reserve(start=40)
        req_id = self.request_for(rid)["id"]
        self.app["delete_reservation"](rid)  # el flujo original sigue funcionando
        req = dict(self.conn.execute(
            "SELECT * FROM cleaning_requests WHERE id=%s", (req_id,)).fetchone())
        self.conn.rollback()
        self.assertIsNone(req["reservation_id"])
        self.assertEqual(req["origin_reservation_id"], rid)
        self.assertEqual((req["status"], req["cancel_reason"]), ("cancelada", "Reserva eliminada"))

    def test_12_cancel_assignment_frees_slot_and_keeps_record(self):
        rid = self.reserve(start=44)
        req_id = self.request_for(rid)["id"]
        aid = aseo.take_request(self.conn, req_id, self.w1)
        aseo.approve_assignment(self.conn, aid)
        aseo.cancel_assignment(self.conn, aid, "Cambio de turno")
        self.assertIn(req_id, {r["id"] for r in aseo.available_requests(self.conn, self.w2)})
        self.assertEqual(self.scalar(
            "SELECT cancel_reason FROM cleaning_assignments WHERE id=%s", (aid,)), "Cambio de turno")

    # ----------------------------------------------------- autenticación y cuentas
    def test_13_authentication_sessions_and_lockout(self):
        wid = aseo.create_worker(self.conn, "Dora Lagos", "dora", "segura12345")
        worker, token = aseo.authenticate(self.conn, "Dora", "segura12345")
        self.assertEqual(worker["id"], wid)
        self.assertTrue(worker["must_change_password"])
        self.assertNotIn("password_hash", worker)
        self.assertEqual(aseo.worker_from_session(self.conn, token)["id"], wid)
        stored = self.scalar("SELECT password_hash FROM cleaning_workers WHERE id=%s", (wid,))
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertNotIn("segura12345", stored)
        aseo.change_own_password(self.conn, wid, "segura12345", "nuevaClave99", keep_token=token)
        self.assertIsNotNone(aseo.worker_from_session(self.conn, token))
        for _ in range(aseo.MAX_FAILED_ATTEMPTS):
            with self.assertRaises(aseo.AuthError):
                aseo.authenticate(self.conn, "dora", "incorrecta123")
        with self.assertRaises(aseo.AuthError):  # bloqueada aunque la clave sea correcta
            aseo.authenticate(self.conn, "dora", "nuevaClave99")
        self.conn.execute("UPDATE cleaning_workers SET locked_until=NULL WHERE id=%s", (wid,))
        self.conn.commit()
        aseo.set_worker_active(self.conn, wid, False)
        self.assertIsNone(aseo.worker_from_session(self.conn, token))
        with self.assertRaises(aseo.AuthError):
            aseo.authenticate(self.conn, "dora", "nuevaClave99")
        # Su historial se conserva.
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM cleaning_workers WHERE id=%s", (wid,)), 1)
        aseo.logout(self.conn, token)

    def test_14_workers_cannot_touch_others(self):
        rid = self.reserve(start=47)
        req_id = self.request_for(rid)["id"]
        aid = aseo.take_request(self.conn, req_id, self.w1)
        with self.assertRaises(aseo.AseoError):
            aseo.withdraw_assignment(self.conn, aid, self.w2)
        with self.assertRaises(aseo.AseoError):  # aún no aprobada
            aseo.start_service(self.conn, aid, self.w1)
        aseo.withdraw_assignment(self.conn, aid, self.w1)
        self.assertEqual(self.scalar(
            "SELECT status FROM cleaning_assignments WHERE id=%s", (aid,)), "retirada")

    # ----------------------------------------------------- cuentas simples
    def test_15_default_password_and_auto_username(self):
        wid = aseo.create_worker(self.conn, "María José Pérez")
        worker = aseo.get_worker(self.conn, wid)
        self.assertEqual(worker["username"], "maria")
        self.assertTrue(worker["must_change_password"])
        # Mismo nombre: usuario distinto. "María" con tilde también ingresa.
        other = aseo.get_worker(self.conn, aseo.create_worker(self.conn, "María Soto"))
        self.assertEqual(other["username"], "marias")
        _, token = aseo.authenticate(self.conn, "María", aseo.DEFAULT_WORKER_PASSWORD)
        # Primer ingreso: elige su clave sin repetir la inicial.
        with self.assertRaises(aseo.AseoError):
            aseo.change_own_password(self.conn, wid, None, aseo.DEFAULT_WORKER_PASSWORD, token)
        aseo.change_own_password(self.conn, wid, None, "casa2027", token)
        self.assertFalse(aseo.get_worker(self.conn, wid)["must_change_password"])
        # Después ya no se puede cambiar sin la clave actual.
        with self.assertRaises(aseo.AseoError):
            aseo.change_own_password(self.conn, wid, None, "otra2028", token)
        aseo.authenticate(self.conn, "maria", "casa2027")
        # Restablecer vuelve a la clave inicial y obliga a cambiarla.
        aseo.reset_worker_password(self.conn, wid)
        self.assertTrue(aseo.get_worker(self.conn, wid)["must_change_password"])
        aseo.authenticate(self.conn, "maria", aseo.DEFAULT_WORKER_PASSWORD)

    def test_16_dismiss_hides_only_for_that_worker(self):
        rid = self.reserve(start=40)
        req = self.request_for(rid)

        def ids(worker, dismissed=False):
            return {r["id"] for r in aseo.available_requests(self.conn, worker, dismissed)}

        aseo.dismiss_request(self.conn, req["id"], self.w3)
        aseo.dismiss_request(self.conn, req["id"], self.w3)  # repetir no falla
        self.assertNotIn(req["id"], ids(self.w3))
        self.assertIn(req["id"], ids(self.w3, dismissed=True))
        self.assertIn(req["id"], ids(self.w2))  # las demás lo siguen viendo
        aseo.restore_request(self.conn, req["id"], self.w3)
        self.assertIn(req["id"], ids(self.w3))

    def test_17_lists_by_cleaning_date(self):
        for start in (60, 50, 55):
            self.reserve(start=start)
        board = [r["service_date"] for r in aseo.available_requests(self.conn, self.w2)]
        self.assertEqual(board, sorted(board))
        rows = aseo.list_requests(self.conn)
        n = sum(r["service_date"] >= TODAY for r in rows)
        self.assertTrue(all(r["service_date"] >= TODAY for r in rows[:n]))
        upcoming = [r["service_date"] for r in rows[:n]]
        self.assertEqual(upcoming, sorted(upcoming))
        past = [r["service_date"] for r in rows[n:]]
        self.assertEqual(past, sorted(past, reverse=True))
        shown = aseo.chronological(list(reversed(rows)), TODAY)
        self.assertEqual([r["service_date"] for r in shown], [r["service_date"] for r in rows])

    # ----------------------------------------------------- valor del aseo por departamento
    def test_18_prices_panel_rules_every_open_request(self):
        aseo.ensure_prices_keys(self.conn)
        prices = {r["department_id"]: r["price"] for r in aseo.department_prices(self.conn)}
        self.assertEqual(prices[self.dept_a], 25000)  # rellenado desde el valor habitual
        a_rid = self.reserve(dept=self.dept_a, start=70)
        b_rid = self.reserve(dept=self.dept_b, start=75)
        self.assertEqual(self.request_for(a_rid)["price"], 25000)
        # Una liquidación con otro gasto «Aseo» ya no cambia el precio: manda el panel.
        reservation = dict(self.conn.execute(
            "SELECT * FROM reservations WHERE id=%s", (a_rid,)).fetchone())
        self.conn.rollback()
        self.app["save_owner_liquidation"](
            reservation, "Dueño", 10,
            [{"code": "aseo", "concept": "Aseo", "amount": 40000}], "", {"aseo": 25000},
        )
        aseo.sync_requests(self.conn)
        self.assertEqual(self.request_for(a_rid)["price"], 25000)
        # Fijar el valor en el panel lo aplica a todos los aseos abiertos del
        # departamento y a las reservas nuevas.
        aseo.set_department_price(self.conn, self.dept_b, 30000)
        self.assertEqual(self.request_for(b_rid)["price"], 30000)
        new = self.request_for(self.reserve(dept=self.dept_b, start=80))
        self.assertEqual((new["price"], new["price_source"]), (30000, "departamento"))
        # Todas las solicitudes abiertas coinciden con el panel.
        prices = {r["department_id"]: r["price"] for r in aseo.department_prices(self.conn)}
        for req in aseo.list_requests(self.conn):
            if req["status"] in aseo.OPEN_REQUEST and not int(req["distributed"]):
                self.assertEqual(req["price"], prices.get(req["department_id"]), req["id"])
        with self.assertRaises(aseo.AseoError):
            aseo.set_department_price(self.conn, self.dept_b, -5)
        self.assertGreaterEqual(self.scalar(
            "SELECT COUNT(*) FROM audit_log WHERE entity='department_price' AND entity_id=%s",
            (self.dept_b,)), 1)

    def test_19_request_price_updates_the_panel(self):
        rid = self.reserve(dept=self.dept_b, start=90)
        other = self.reserve(dept=self.dept_b, start=95)
        aseo.set_request_price(self.conn, self.request_for(rid)["id"], 32000)
        prices = {r["department_id"]: r["price"] for r in aseo.department_prices(self.conn)}
        self.assertEqual(prices[self.dept_b], 32000)
        self.assertEqual(self.request_for(rid)["price"], 32000)
        self.assertEqual(self.request_for(other)["price"], 32000)
        with self.assertRaises(aseo.AseoError):
            aseo.set_request_price(self.conn, self.request_for(rid)["id"], 0)

    def test_21_migration_007_aligns_existing_requests(self):
        # Base con la regla anterior: un precio a mano distinto del panel.
        sql = (ROOT / "migrations" / "006_cleaning_prices_keys.sql").read_text(encoding="utf-8")
        self.conn.execute(sql.replace("BEGIN;", "").replace("COMMIT;", ""))
        self.conn.commit()
        rid = self.reserve(dept=self.dept_a, start=110)
        req = self.request_for(rid)
        self.conn.execute("UPDATE cleaning_requests SET price=11000, price_source='manual' WHERE id=%s",
                          (req["id"],))
        self.conn.commit()
        aseo.ensure_prices_keys(self.conn)  # detecta la regla anterior y aplica 007
        self.assertEqual(self.request_for(rid)["price"], 25000)
        self.assertEqual(self.request_for(rid)["price_source"], "departamento")
        aseo.ensure_prices_keys(self.conn)  # idempotente
        self.assertEqual(self.request_for(rid)["price"], 25000)

    # ----------------------------------------------------- llaves
    def test_20_keys_are_tracked_per_department(self):
        req = self.request_for(self.reserve(dept=self.dept_b, start=100))
        a1 = aseo.take_request(self.conn, req["id"], self.w1)
        # Sin aprobación no puede registrar que tiene las llaves.
        with self.assertRaises(aseo.AseoError):
            aseo.worker_receive_keys(self.conn, a1, self.w1)
        aseo.approve_assignment(self.conn, a1)
        k = aseo.keys_for_assignment(self.conn, a1, self.w1)
        self.assertEqual((k["holder"], k["mine"]), ("administracion", False))
        aseo.worker_receive_keys(self.conn, a1, self.w1)
        self.assertTrue(aseo.keys_for_assignment(self.conn, a1, self.w1)["mine"])
        self.assertEqual([r["department_id"] for r in aseo.my_keys(self.conn, self.w1)],
                         [self.dept_b])
        # Otra trabajadora no puede registrar la entrega de llaves ajenas ni ver
        # el servicio de otra.
        with self.assertRaises(aseo.AseoError):
            aseo.worker_return_keys(self.conn, self.dept_b, self.w2, "conserjeria")
        self.assertIsNone(aseo.keys_for_assignment(self.conn, a1, self.w2))
        with self.assertRaises(aseo.AseoError):
            aseo.worker_return_keys(self.conn, self.dept_b, self.w1, "trabajadora")
        aseo.worker_return_keys(self.conn, self.dept_b, self.w1, "conserjeria", "Conserje Juan")
        self.assertEqual(aseo.my_keys(self.conn, self.w1), [])
        row = {r["department_id"]: r for r in aseo.department_keys_list(self.conn)}[self.dept_b]
        self.assertEqual((row["holder"], row["note"]), ("conserjeria", "Conserje Juan"))
        # La administración asigna las llaves a una trabajadora.
        with self.assertRaises(aseo.AseoError):
            aseo.set_department_keys(self.conn, self.dept_b, "trabajadora")
        aseo.set_department_keys(self.conn, self.dept_b, "trabajadora", self.w2)
        self.assertEqual([r["department_id"] for r in aseo.my_keys(self.conn, self.w2)],
                         [self.dept_b])
        k = aseo.keys_for_assignment(self.conn, a1, self.w1)
        self.assertEqual((k["mine"], k["worker_name"]), (False, "Berta"))
        history = aseo.key_history(self.conn, self.dept_b)
        self.assertEqual(len(history), 3)
        self.assertEqual(history[0]["actor"], "admin")
        self.assertEqual(history[-1]["actor"], aseo.worker_actor(self.w1))
        # La base impide una trabajadora sin nombre o un lugar inválido.
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.conn.execute("UPDATE department_keys SET worker_id=NULL WHERE department_id=%s",
                              (self.dept_b,))
        self.conn.rollback()


    # ----------------------------------------------------- protección de datos
    def test_24_cancelled_reservation_frees_its_dates(self):
        # Regla de producción: sin WHERE, contaba también las canceladas.
        self.conn.execute("""
            CREATE OR REPLACE FUNCTION test_fill_dates() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                NEW.check_in_date := NEW.check_in::date;
                NEW.check_out_date := NEW.check_out::date;
                RETURN NEW; END $$;
            DROP TRIGGER IF EXISTS test_fill_dates ON reservations;
            CREATE TRIGGER test_fill_dates BEFORE INSERT OR UPDATE ON reservations
                FOR EACH ROW EXECUTE FUNCTION test_fill_dates();
            UPDATE reservations SET check_in = check_in;
            ALTER TABLE reservations DROP CONSTRAINT IF EXISTS reservations_no_overlap;
            ALTER TABLE reservations ADD CONSTRAINT reservations_no_overlap
                EXCLUDE USING gist (department_id WITH =,
                    daterange(check_in_date, check_out_date, '[)') WITH &&);
        """)
        self.conn.commit()
        dept = self.dept_b
        first = self.reserve(dept=dept, start=200, nights=8, guest="Cancelado")
        self.app["cancel_reservation"](first, "prueba")
        with self.assertRaises(ValueError):  # antes de la migración 009
            self.reserve(dept=dept, start=204, nights=3, guest="Nuevo")
        aseo.ensure_prices_keys(self.conn)  # aplica la migración 009
        self.assertIn("Cancelada", self.scalar(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname='reservations_no_overlap'"))
        second = self.reserve(dept=dept, start=204, nights=3, guest="Nuevo")
        self.assertTrue(second)
        # Dos reservas vigentes siguen sin poder cruzarse.
        with self.assertRaises(ValueError):
            self.reserve(dept=dept, start=205, nights=1, guest="Otro")
        # Reactivar la cancelada, que ahora choca, se rechaza con un aviso claro.
        with self.assertRaises(ValueError):
            self.app["reactivate_reservation"](first)
        self.assertEqual(self.scalar("SELECT status FROM reservations WHERE id=%s", (first,)),
                         "Cancelada")
        # Aplicarla de nuevo no hace nada.
        aseo.ensure_prices_keys(self.conn)

    def test_25_extras_sheets_and_windows_paid_only_if_admin_decides(self):
        aseo.set_extra_prices(self.conn, self.dept_a, 5000, 3000)
        rid = self.reserve(start=230)
        req_id = self.request_for(rid)["id"]
        aid = aseo.take_request(self.conn, req_id, self.w3)
        aseo.approve_assignment(self.conn, aid)
        with self.assertRaises(aseo.AseoError):  # aún no finaliza
            aseo.set_extra(self.conn, aid, "sabanas", 5000, "pagar")
        aseo.start_service(self.conn, aid, self.w3)
        self.complete_logs(aid, self.w3)
        aseo.finish_service(self.conn, aid, self.w3, "Completado")
        extras = aseo.request_extras(self.conn, req_id)[aid]
        self.assertEqual(extras["sabanas"]["amount"], 5000)  # valor sugerido
        self.assertEqual(extras["ventanas"]["decision"], "pendiente")
        # Sin decisión no suma nada a sus ingresos.
        before = aseo.income_summary(aseo.worker_earnings(self.conn, self.w3))
        aseo.set_extra(self.conn, aid, "sabanas", 6000, "pagar", "3 juegos")
        aseo.set_extra(self.conn, aid, "ventanas", 3000, "no_pagar")
        with self.assertRaises(aseo.AseoError):
            aseo.set_extra(self.conn, aid, "ventanas", 0, "pagar")
        rows = aseo.worker_earnings(self.conn, self.w3)
        mine = [r for r in rows if r["request_id"] == req_id]
        self.assertEqual(sorted((r["extra_kind"] or "", r["amount"]) for r in mine),
                         [("", 25000), ("sabanas", 6000)])
        after = aseo.income_summary(rows)
        self.assertEqual(after["generated"] - before["generated"], 6000)
        self.assertEqual(after["services_done"], before["services_done"])
        # El precio del aseo no cambia por los adicionales.
        self.assertEqual(aseo.get_request(self.conn, req_id)["price"], 25000)
        unpaid = [x for x in aseo.unpaid_extras(self.conn) if x["request_id"] == req_id]
        self.assertEqual([(x["kind"], x["amount"]) for x in unpaid], [("sabanas", 6000)])
        windows_id = self.scalar("SELECT id FROM cleaning_extras WHERE assignment_id=%s "
                                 "AND kind='ventanas'", (aid,))
        with self.assertRaises(aseo.AseoError):  # «No se paga» no entra en un pago
            aseo.record_worker_payment(self.conn, self.w3, [], TODAY, extra_ids=[windows_id])
        earning = [r for r in mine if not r["extra_kind"]][0]["earning_id"]
        pay = aseo.record_worker_payment(self.conn, self.w3, [earning], TODAY,
                                         extra_ids=[unpaid[0]["extra_id"]])
        self.assertEqual(self.scalar("SELECT amount FROM cleaning_worker_payments WHERE id=%s",
                                     (pay,)), 31000)
        with self.assertRaises(aseo.AseoError):  # pagado: no se cambia
            aseo.set_extra(self.conn, aid, "sabanas", 1000, "no_pagar")
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            self.conn.execute(aseo.CONFIRM_DELETE_SQL)
            self.conn.execute("DELETE FROM cleaning_extras WHERE id=%s", (unpaid[0]["extra_id"],))
        self.conn.rollback()
        aseo.void_worker_payment(self.conn, pay, "prueba")
        self.assertIsNone(self.scalar("SELECT payment_id FROM cleaning_extras WHERE id=%s",
                                      (unpaid[0]["extra_id"],)))

    def test_22_data_cannot_be_deleted_or_reset_without_confirmation(self):
        aseo.ensure_prices_keys(self.conn)  # aplica la migración 008
        rid = self.reserve(dept=self.dept_b, start=120)
        req = self.request_for(rid)
        blocked = psycopg2.errors.InsufficientPrivilege
        for sql, params in (
            ("DELETE FROM reservations WHERE id=%s", (rid,)),
            ("DELETE FROM cleaning_requests WHERE id=%s", (req["id"],)),
            ("DELETE FROM cleaning_workers WHERE id=%s", (self.w3,)),
            ("DELETE FROM departments WHERE id=%s", (self.dept_b,)),
            ("TRUNCATE reservations CASCADE", ()),
            ("TRUNCATE cleaning_requests CASCADE", ()),
            ("TRUNCATE owner_liquidations CASCADE", ()),
            ("UPDATE audit_log SET action='x'", ()),
            ("DELETE FROM audit_log", ()),
        ):
            with self.assertRaises(blocked, msg=sql):
                self.conn.execute(sql, params)
            self.conn.rollback()
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM reservations WHERE id=%s", (rid,)), 1)
        # Con la confirmación de la administradora (botón del panel) sí se puede.
        self.app["delete_reservation"](rid)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM reservations WHERE id=%s", (rid,)), 0)
        # La solicitud de aseo de la reserva eliminada se conserva (historial).
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM cleaning_requests WHERE id=%s",
                                     (req["id"],)), 1)
        # La confirmación vale solo para esa transacción.
        other = self.reserve(dept=self.dept_b, start=125)
        with self.assertRaises(blocked):
            self.conn.execute("DELETE FROM reservations WHERE id=%s", (other,))
        self.conn.rollback()
        # Quitar el valor del aseo de un departamento (acción del panel) funciona.
        aseo.set_department_price(self.conn, self.dept_b, 31000)
        aseo.set_department_price(self.conn, self.dept_b, None)
        self.assertIsNone({r["department_id"]: r["price"]
                           for r in aseo.department_prices(self.conn)}[self.dept_b])
        aseo.set_department_price(self.conn, self.dept_b, 30000)
        # Los montos pagados a trabajadoras no se pueden borrar.
        paid = self.scalar("SELECT MIN(id) FROM cleaning_earnings WHERE payment_id IS NOT NULL")
        if paid:
            self.conn.execute(aseo.CONFIRM_DELETE_SQL)
            with self.assertRaises(blocked):
                self.conn.execute("DELETE FROM cleaning_earnings WHERE id=%s", (paid,))
            self.conn.rollback()
        # La migración se puede volver a ejecutar sin problemas.
        sql = (ROOT / "migrations" / "008_data_protection.sql").read_text(encoding="utf-8")
        self.conn.execute(sql.replace("BEGIN;", "").replace("COMMIT;", ""))
        self.conn.commit()

    # ----------------------------------------------------- fechas que ven las trabajadoras
    def test_24_taking_one_cleaning_keeps_the_dates_of_the_next(self):
        first = self.request_for(self.reserve(dept=self.dept_b, start=211, nights=6))
        cancelled = self.reserve(dept=self.dept_b, start=220)
        self.app["cancel_reservation"](cancelled, "Prueba")
        second = self.request_for(self.reserve(dept=self.dept_b, start=230, nights=10))
        arrival = (TODAY + timedelta(days=211)).isoformat()

        def board(worker):
            return {r["id"]: r for r in aseo.available_requests(self.conn, worker)}

        before = board(self.w2)
        self.assertEqual(before[first["id"]]["next_check_in"], arrival)
        self.assertEqual(before[first["id"]]["next_check_in_time"], "15:00")
        # El segundo queda libre al salir el primero; la cancelada no cuenta.
        self.assertEqual(before[second["id"]]["prev_check_out"],
                         (TODAY + timedelta(days=217)).isoformat())
        self.assertEqual(before[second["id"]]["next_check_in"],
                         (TODAY + timedelta(days=230)).isoformat())
        aid = aseo.take_request(self.conn, first["id"], self.w3)
        self.assertIn(first["id"], board(self.w2))
        aseo.approve_assignment(self.conn, aid)
        after = board(self.w2)
        self.assertNotIn(first["id"], after)
        self.assertEqual(aseo.cleaning_dates(after[second["id"]]),
                         aseo.cleaning_dates(before[second["id"]]))
        mine = aseo.get_my_assignment(self.conn, aid, self.w3)
        self.assertEqual(aseo.cleaning_dates(mine), aseo.cleaning_dates(before[first["id"]]))
        self.assertEqual(aseo.get_request(self.conn, first["id"])["next_check_in"], arrival)

    def test_26_same_day_turnover(self):
        self.reserve(dept=self.dept_b, start=250, nights=3)
        req = self.request_for(self.reserve(dept=self.dept_b, start=253))
        dates = aseo.cleaning_dates(aseo.get_request(self.conn, req["id"]))
        self.assertTrue(dates["same_day"])
        self.assertEqual(dates["ready_by"], "Debe estar listo antes de las 15:00")

    def test_27_manual_date_returns_to_arrival(self):
        req = self.request_for(self.reserve(dept=self.dept_b, start=260))
        aseo.set_request_date(self.conn, req["id"], TODAY + timedelta(days=259))
        aseo.sync_requests(self.conn)
        self.assertEqual(self.request_for(req["origin_reservation_id"])["service_date"],
                         TODAY + timedelta(days=259))
        aseo.set_request_date(self.conn, req["id"], None)
        self.assertEqual(self.request_for(req["origin_reservation_id"])["service_date"],
                         TODAY + timedelta(days=260))

    def test_28_migration_013_moves_only_unapproved(self):
        sql = (ROOT / "migrations" / "003_cleaning_staff.sql").read_text(encoding="utf-8")
        with self.conn._conn.cursor() as cur:
            cur.execute(sql)  # regla anterior
        self.conn.commit()
        free, pending, approved, started = [
            self.reserve(dept=self.dept_b, start=s) for s in (300, 310, 320, 330)]
        ids = {r: self.request_for(r)["id"] for r in (free, pending, approved, started)}
        self.assertEqual(self.request_for(free)["service_date"], TODAY + timedelta(days=302))
        for r in (pending, approved, started):
            self.conn.execute("INSERT INTO cleaning_assignments (request_id, worker_id, slot_number, "
                              "status) VALUES (%s, %s, 1, %s)",
                              (ids[r], self.w1, "pendiente" if r == pending else "aprobada"))
        self.conn.execute("UPDATE cleaning_requests SET status='en_proceso' WHERE id=%s",
                          (ids[started],))
        self.conn.commit()
        for _ in range(2):  # se aplica sola y es idempotente
            aseo.ensure_prices_keys(self.conn)
            aseo.sync_requests(self.conn)
            got = [(self.request_for(r)["service_date"] - TODAY).days
                   for r in (free, pending, approved, started)]
            self.assertEqual(got, [300, 310, 322, 332])
        aseo._apply_sql_file(self.conn, aseo.BEFORE_ARRIVAL_SCHEMA)
        self.assertEqual((self.request_for(approved)["service_date"] - TODAY).days, 322)
        self.assertEqual(self.request_for(approved)["status"], "abierta")


if __name__ == "__main__":
    unittest.main()
