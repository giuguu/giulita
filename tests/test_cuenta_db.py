"""Pagos a propietarios y saldo contra PostgreSQL real y desechable.

Usa ASEO_TEST_DATABASE_URL igual que test_aseo_db.py (nunca producción).
"""

import sys
import unittest
from datetime import timedelta
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import aseo  # noqa: E402
import cuenta  # noqa: E402
from test_aseo_db import BASE_DSN, DB_NAME, TODAY, Conn, load_app_functions  # noqa: E402

DB = DB_NAME.replace("aseo", "cuenta")


def admin_sql(*statements):
    admin = psycopg2.connect(BASE_DSN + " dbname=postgres")
    admin.autocommit = True
    with admin.cursor() as cur:
        for sql in statements:
            cur.execute(sql)
    admin.close()


@unittest.skipUnless(BASE_DSN, "Define ASEO_TEST_DATABASE_URL para las pruebas de integración")
class CuentaIntegrationTests(unittest.TestCase):
    def setUp(self):
        admin_sql(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)", f"CREATE DATABASE {DB}")
        dsn = BASE_DSN + f" dbname={DB}"
        self.conn = Conn(dsn)
        for path in ("tests/fixtures/base_schema.sql", "migrations/001_improvements.sql",
                     "migrations/002_owner_bank_details.sql", "migrations/003_cleaning_staff.sql"):
            with self.conn._conn.cursor() as cur:
                cur.execute((ROOT / path).read_text(encoding="utf-8"))
            self.conn.commit()
        aseo.ensure_prices_keys(self.conn)
        cuenta.ensure_schema(self.conn)
        aseo._apply_sql_file(self.conn, cuenta.SCHEMA)  # idempotente
        self.owner = self.one("INSERT INTO owners (full_name) VALUES ('Dueño') RETURNING id")
        self.dept = self.one("INSERT INTO departments (condo, name, capacity) "
                             "VALUES ('Mar', '101', 4) RETURNING id")
        self.app = load_app_functions(dsn)
        cuenta.set_opening(self.conn, TODAY - timedelta(days=1), 500000, 20000)
        self.start = 3

    def tearDown(self):
        self.conn.close()
        admin_sql(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")

    def one(self, sql, params=()):
        value = self.conn.execute(sql, params).fetchone()[0]
        self.conn.commit()
        return value

    def liquidation(self, method="Transferencia"):
        """Arriendo $100.000, comisión $10.000, gastos $20.000, neto $70.000."""
        ci = TODAY + timedelta(days=self.start)
        self.start += 3
        rid = self.app["save_reservation"](
            self.dept, "Huésped", "", ci, "15:00", ci + timedelta(days=2), "11:00", 2, 50000, 30)
        self.conn.execute("INSERT INTO payments (reservation_id, amount, payment_date, method) "
                          "VALUES (%s, 100000, %s, %s)", (rid, TODAY, method))
        self.conn.commit()
        self.save(rid)
        return rid, self.one("SELECT id FROM owner_liquidations WHERE reservation_id=%s", (rid,))

    def save(self, rid, expense=20000):
        reservation = dict(self.conn.execute(
            "SELECT * FROM reservations WHERE id=%s", (rid,)).fetchone())
        self.conn.rollback()
        self.app["save_owner_liquidation"](
            reservation, "Dueño", 10, [{"concept": "Aseo", "amount": expense}], "", {})

    def statement(self, *lids):
        sid = self.one("INSERT INTO owner_statements (owner_id, period_start, period_end) "
                       "VALUES (%s, %s, %s) RETURNING id", (self.owner, TODAY, TODAY))
        for lid in lids:
            self.conn.execute("""
                INSERT INTO owner_statement_items (statement_id, reservation_id,
                    owner_liquidation_id, check_in, check_out, commission_amount, net_total)
                SELECT %s, reservation_id, id, check_in::date, check_out::date,
                       commission_amount, owner_net FROM owner_liquidations WHERE id=%s
            """, (sid, lid))
        self.conn.commit()
        return sid

    def status(self, sid):
        return self.one("SELECT status FROM owner_statements WHERE id=%s", (sid,))

    def totals(self):
        opening = cuenta.get_opening(self.conn)
        balance = cuenta.account_balance(opening, cuenta.list_movements(self.conn), TODAY)["balance"]
        summary = cuenta.commission_summary(
            cuenta.liquidations(self.conn),
            cuenta.manual_movements(self.conn, "retiro_comision"), opening)
        self.conn.rollback()
        return balance, summary

    def test_individual_payment_void_and_edit_lock(self):
        rid, lid = self.liquidation()
        self.assertEqual(self.totals()[0], 600000)
        pid = cuenta.pay_liquidations(self.conn, [lid], TODAY)
        balance, summary = self.totals()
        self.assertEqual((balance, summary["earned"], summary["available"]), (530000, 10000, 30000))
        with self.assertRaises(aseo.AseoError):
            cuenta.pay_liquidations(self.conn, [lid], TODAY)
        with self.assertRaisesRegex(ValueError, "pagada"):
            self.save(rid)
        with self.assertRaises(aseo.AseoError):
            cuenta.void_owner_payment(self.conn, pid, " ")
        cuenta.void_owner_payment(self.conn, pid, "Error")
        self.assertEqual(self.totals()[0], 600000)
        self.save(rid, expense=0)

    def test_monthly_payment_never_discounts_twice(self):
        _, a = self.liquidation()
        _, b = self.liquidation()
        first, second = self.statement(a, b), self.statement(a, b)
        cuenta.pay_liquidations(self.conn, [a], TODAY)
        self.assertEqual(cuenta.statement_pending(self.conn, first), {"count": 1, "amount": 70000})
        pid = cuenta.pay_statement(self.conn, first, TODAY)
        self.assertEqual(self.totals()[0], 700000 - 140000)
        self.assertIsNone(cuenta.pay_statement(self.conn, second, TODAY))
        self.assertEqual(self.totals()[0], 700000 - 140000)
        with self.assertRaises(aseo.AseoError):
            cuenta.pay_statement(self.conn, first, TODAY)
        cuenta.void_owner_payment(self.conn, pid, "Error")
        self.assertEqual((self.status(first), self.status(second)), ("Emitida", "Emitida"))
        self.assertEqual(self.totals()[0], 700000 - 70000)

    def test_outdated_statement_is_rejected(self):
        rid, lid = self.liquidation()
        sid = self.statement(lid)
        self.save(rid, expense=5000)
        with self.assertRaisesRegex(aseo.AseoError, "cambió"):
            cuenta.pay_statement(self.conn, sid, TODAY)
        self.assertEqual(self.totals()[0], 600000)

    def test_previously_paid_does_not_move_balance(self):
        _, lid = self.liquidation()
        self.conn.execute("UPDATE owner_liquidations SET check_in=%s WHERE id=%s",
                          ((TODAY - timedelta(days=30)).isoformat(), lid))
        self.conn.commit()
        sid = self.statement(lid)
        self.conn.execute("UPDATE owner_statements SET status='Pagada' WHERE id=%s", (sid,))
        self.conn.commit()
        found = cuenta.previously_paid_candidates(self.conn, cuenta.get_opening(self.conn))
        self.assertEqual([(r["id"], r["in_paid_statement"]) for r in found], [(lid, True)])
        cuenta.mark_previously_paid(self.conn, [lid])
        balance, summary = self.totals()
        self.assertEqual((balance, summary["earned"], summary["available"]), (600000, 10000, 20000))

    def test_movements_cash_and_worker_payments(self):
        self.liquidation(method="Efectivo")
        self.assertEqual(self.totals()[0], 500000)
        worker = aseo.create_worker(self.conn, "Ana Pérez", "ana", "limpieza2026")
        worker = worker["id"] if isinstance(worker, dict) else worker
        self.conn.execute("INSERT INTO cleaning_worker_payments (worker_id, amount, paid_on) "
                          "VALUES (%s, 30000, %s)", (worker, TODAY))
        self.conn.commit()
        cuenta.add_movement(self.conn, "ingreso", 7000, TODAY, "Venta")
        out = cuenta.add_movement(self.conn, "retiro_comision", 15000, TODAY)
        balance, summary = self.totals()
        self.assertEqual((balance, summary["available"]), (462000, 5000))
        cuenta.void_movement(self.conn, out, "Error")
        self.assertEqual(self.totals()[0], 477000)
        for args in (("gasto", 100, TODAY, ""), ("gasto", 0, TODAY, "x"),
                     ("gasto", 100, TODAY + timedelta(days=1), "x")):
            with self.assertRaises(aseo.AseoError):
                cuenta.add_movement(self.conn, *args)

    def test_records_cannot_be_deleted(self):
        _, lid = self.liquidation()
        cuenta.pay_liquidations(self.conn, [lid], TODAY)
        for table in ("owner_payments", "account_openings"):
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                self.conn.execute(f"DELETE FROM {table}")
            self.conn.rollback()


if __name__ == "__main__":
    unittest.main()
