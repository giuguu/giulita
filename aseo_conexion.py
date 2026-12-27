"""Conexión a PostgreSQL para el portal de trabajadoras (portal_aseo.py).

El portal es una app Streamlit independiente y no puede importar app.py
(que ejecuta toda la interfaz de administración al importarse). Por eso usa
este pool propio, con la misma configuración que app.py: misma DATABASE_URL,
SSL obligatorio, keepalives y verificación de conexiones inactivas.

Ofrece la interfaz que espera aseo.py: execute(), cursor(), commit(),
rollback() y close().
"""

import os
import time
from contextlib import contextmanager

import psycopg2
import streamlit as st
from psycopg2.extras import DictCursor
from psycopg2.pool import ThreadedConnectionPool

IDLE_CHECK_SECONDS = 20


def _database_url():
    try:
        url = st.secrets["DATABASE_URL"]
    except Exception:
        url = os.getenv("DATABASE_URL")
    if not url:
        st.error("El portal no está configurado. Avisa a la administración.")
        st.stop()
    return str(url)


@st.cache_resource
def _pool():
    pool = ThreadedConnectionPool(
        minconn=1,
        maxconn=6,
        dsn=_database_url(),
        sslmode="require",
        connect_timeout=10,
        application_name="arriendos-portal-aseo",
        options="-c default_transaction_read_only=off -c statement_timeout=30000",
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=3,
        tcp_user_timeout=10000,
    )
    pool.last_used = {}
    return pool


class _Cursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=None):
        self._cursor.execute(sql, params or ())
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    @property
    def rowcount(self):
        return self._cursor.rowcount


class PortalConnection:
    def __init__(self):
        self._pool = _pool()
        self._broken = False
        while True:
            self._conn = self._pool.getconn()
            last = self._pool.last_used.pop(id(self._conn), None)
            if not self._conn.closed and (
                last is None or time.monotonic() - last < IDLE_CHECK_SECONDS
                or self._alive()
            ):
                break
            self._pool.putconn(self._conn, close=True)

    def _alive(self):
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT 1")
            self._conn.rollback()
            return True
        except psycopg2.Error:
            return False

    def cursor(self):
        return _Cursor(self._conn.cursor(cursor_factory=DictCursor))

    def execute(self, sql, params=None):
        try:
            return self.cursor().execute(sql, params)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            self._broken = True
            raise

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        if self._conn is None:
            return
        conn, self._conn = self._conn, None
        if self._broken or conn.closed:
            self._pool.putconn(conn, close=True)
            return
        try:
            conn.rollback()
        except Exception:
            self._pool.putconn(conn, close=True)
            return
        self._pool.last_used[id(conn)] = time.monotonic()
        self._pool.putconn(conn)


@contextmanager
def conexion():
    try:
        conn = PortalConnection()
    except Exception:
        st.error("No fue posible conectar con el servidor. Intenta nuevamente en un momento.")
        st.stop()
    try:
        yield conn
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
