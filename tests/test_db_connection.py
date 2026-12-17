"""Recuperación de conexiones perdidas en la capa de base de datos de app.py.

app.py ejecuta toda la interfaz al importarse, así que se extraen del AST solo
las definiciones necesarias. No usa Streamlit ni se conecta a Supabase.
"""

import ast
import logging
import time
import types
import unittest
from pathlib import Path

import psycopg2
from psycopg2.extensions import (
    TRANSACTION_STATUS_IDLE,
    TRANSACTION_STATUS_INTRANS,
)
from psycopg2.extras import DictCursor

ROOT = Path(__file__).resolve().parents[1]
NAMES = {
    "_convert_placeholders", "PgCursor", "PgConnection",
    "_is_connection_error", "POOL_IDLE_CHECK_SECONDS",
    "RESERVATION_SELECT", "get_reservations",
}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append(sql.strip())
        if self.conn.error is not None:
            raise self.conn.error
        self.conn.info.transaction_status = TRANSACTION_STATUS_INTRANS

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return ["reserva"]


class FakeConn:
    def __init__(self, error=None):
        self.error = error
        self.closed = 0
        self.executed = []
        self.info = types.SimpleNamespace(
            transaction_status=TRANSACTION_STATUS_IDLE
        )

    def cursor(self, cursor_factory=None):
        return FakeCursor(self)

    def rollback(self):
        self.info.transaction_status = TRANSACTION_STATUS_IDLE


class FakePool:
    def __init__(self, *conns):
        self.idle = list(conns)
        self.discarded = []
        self.last_used = {}

    def getconn(self):
        return self.idle.pop(0)

    def putconn(self, conn, close=False):
        (self.discarded if close else self.idle).append(conn)


def load(pool):
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    body = [
        node for node in tree.body
        if getattr(node, "name", None) in NAMES
        or (isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", None) in NAMES)
    ]
    logger = logging.getLogger("test-arriendos")
    logger.disabled = True
    ns = {
        "psycopg2": psycopg2, "time": time, "DictCursor": DictCursor,
        "TRANSACTION_STATUS_IDLE": TRANSACTION_STATUS_IDLE,
        "LOGGER": logger, "_connection_pool": lambda: pool,
    }
    exec(compile(ast.Module(body, []), "app.py", "exec"), ns)
    ns["db"] = ns["PgConnection"]
    return ns


class ConnectionRecoveryTests(unittest.TestCase):
    def test_get_reservations_recovers_from_lost_connection(self):
        for error in (
            psycopg2.DatabaseError("error with status PGRES_TUPLES_OK"),
            psycopg2.OperationalError("SSL SYSCALL error: EOF detected"),
            psycopg2.InterfaceError("connection already closed"),
        ):
            with self.subTest(type(error).__name__):
                dead, good = FakeConn(error), FakeConn()
                pool = FakePool(dead, good)
                self.assertEqual(load(pool)["get_reservations"](), ["reserva"])
                self.assertEqual(pool.discarded, [dead])
                self.assertEqual(pool.idle, [good])

    def test_retries_only_once(self):
        pool = FakePool(
            *(FakeConn(psycopg2.DatabaseError("caída")) for _ in range(3))
        )
        with self.assertRaises(psycopg2.DatabaseError):
            load(pool)["get_reservations"]()
        self.assertEqual(len(pool.discarded), 2)

    def test_query_errors_are_not_retried(self):
        conn = FakeConn(psycopg2.errors.UndefinedColumn("no existe"))
        pool = FakePool(conn, FakeConn())
        with self.assertRaises(psycopg2.errors.UndefinedColumn):
            load(pool)["get_reservations"]()
        self.assertEqual(len(conn.executed), 1)
        self.assertEqual(pool.discarded, [])

    def test_writes_are_never_retried(self):
        dead, good = FakeConn(psycopg2.OperationalError("EOF")), FakeConn()
        pool = FakePool(dead, good)
        conn = load(pool)["PgConnection"]()
        with self.assertRaises(psycopg2.OperationalError):
            conn.execute("UPDATE reservations SET notes=? WHERE id=?", ("", 1))
        conn.close()
        self.assertEqual(good.executed, [])
        self.assertEqual(pool.discarded, [dead])

    def test_select_inside_open_transaction_is_not_retried(self):
        first, good = FakeConn(), FakeConn()
        pool = FakePool(first, good)
        conn = load(pool)["PgConnection"]()
        conn.execute("UPDATE reservations SET notes=? WHERE id=?", ("", 1))
        first.error = psycopg2.OperationalError("EOF")
        with self.assertRaises(psycopg2.OperationalError):
            conn.execute("SELECT 1")
        conn.close()
        self.assertEqual(good.executed, [])

    def test_stale_connection_is_replaced_before_use(self):
        dead, good = FakeConn(psycopg2.OperationalError("EOF")), FakeConn()
        pool = FakePool(dead, good)
        pool.last_used[id(dead)] = time.monotonic() - 3600
        conn = load(pool)["PgConnection"]()
        self.assertIs(conn._conn, good)
        self.assertEqual(pool.discarded, [dead])

    def test_recently_used_connection_skips_check(self):
        recent = FakeConn()
        pool = FakePool(recent)
        pool.last_used[id(recent)] = time.monotonic()
        load(pool)["PgConnection"]()
        self.assertEqual(recent.executed, [])


if __name__ == "__main__":
    unittest.main()
