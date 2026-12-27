"""Pruebas del inicio de sesión del panel de administración (acceso_admin.py).

Las de RUT siempre se ejecutan. Las de base de datos se omiten si no está
definida ASEO_TEST_DATABASE_URL (ver tests/test_aseo_db.py). NUNCA apuntar
esa variable a producción: se crea y borra una base desechable.
"""

import os
import sys
import unittest
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import acceso_admin as acc  # noqa: E402
from aseo import AseoError  # noqa: E402
from tests.test_aseo_db import Conn  # noqa: E402

BASE_DSN = os.environ.get("ASEO_TEST_DATABASE_URL", "")
DB_NAME = f"admin_test_{os.getpid()}"
PASSWORD = "clave segura 2026"


class RutTests(unittest.TestCase):
    def test_digito_verificador(self):
        self.assertEqual(acc.digito_verificador("12345678"), "5")
        self.assertEqual(acc.digito_verificador("11111111"), "1")
        self.assertEqual(acc.digito_verificador("10000013"), "K")
        self.assertEqual(acc.digito_verificador("6000005"), "0")

    def test_normalizar_acepta_formatos(self):
        for valor in ("12.345.678-5", "12345678-5", "123456785", " 12.345.678 - 5 "):
            self.assertEqual(acc.normalizar_rut(valor), "12345678-5")
        self.assertEqual(acc.normalizar_rut("10.000.013-k"), "10000013-K")

    def test_normalizar_rechaza_invalidos(self):
        for valor in ("", "5", "12.345.678-4", "abc", "1-9", "123456789012-3"):
            with self.assertRaises(AseoError):
                acc.normalizar_rut(valor)

    def test_formatear(self):
        self.assertEqual(acc.formatear_rut("12345678-5"), "12.345.678-5")
        self.assertEqual(acc.formatear_rut("6000005-0"), "6.000.005-0")


@unittest.skipUnless(BASE_DSN, "Define ASEO_TEST_DATABASE_URL para las pruebas de integración")
class AccesoDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin = psycopg2.connect(BASE_DSN + " dbname=postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {DB_NAME}")
            cur.execute(f"CREATE DATABASE {DB_NAME}")
        admin.close()
        cls.dsn = f"{BASE_DSN} dbname={DB_NAME}"
        conn = psycopg2.connect(cls.dsn)
        with conn, conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE audit_log (
                    id BIGSERIAL PRIMARY KEY, entity TEXT, entity_id BIGINT,
                    action TEXT, details JSONB, actor TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW())
            """)
        conn.close()

    @classmethod
    def tearDownClass(cls):
        admin = psycopg2.connect(BASE_DSN + " dbname=postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")
        admin.close()

    def setUp(self):
        self.conn = Conn(self.dsn)
        acc.asegurar_esquema(self.conn)
        acc.asegurar_esquema(self.conn)  # idempotente
        self.conn.execute("TRUNCATE admin_users RESTART IDENTITY CASCADE")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_primera_cuenta_solo_una_vez(self):
        self.assertFalse(acc.hay_cuentas(self.conn))
        acc.crear_primera_cuenta(self.conn, "12.345.678-5", "Ana Admin", PASSWORD)
        self.assertTrue(acc.hay_cuentas(self.conn))
        with self.assertRaises(AseoError):
            acc.crear_primera_cuenta(self.conn, "11.111.111-1", "Otra", PASSWORD)
        row = self.conn.execute("SELECT rut, password_hash FROM admin_users").fetchone()
        self.assertEqual(row["rut"], "12345678-5")
        self.assertNotIn(PASSWORD, row["password_hash"])

    def test_primera_cuenta_valida_datos(self):
        with self.assertRaises(AseoError):
            acc.crear_primera_cuenta(self.conn, "12.345.678-4", "Ana", PASSWORD)
        with self.assertRaises(AseoError):
            acc.crear_primera_cuenta(self.conn, "12.345.678-5", "Ana", "corta1")
        with self.assertRaises(AseoError):
            acc.crear_primera_cuenta(self.conn, "12.345.678-5", "", PASSWORD)
        self.assertFalse(acc.hay_cuentas(self.conn))

    def test_ingreso_y_sesion(self):
        acc.crear_primera_cuenta(self.conn, "12345678-5", "Ana Admin", PASSWORD)
        cuenta, token = acc.autenticar(self.conn, "12.345.678-5", PASSWORD)
        self.assertEqual(cuenta["full_name"], "Ana Admin")
        self.assertEqual(acc.cuenta_de_sesion(self.conn, token)["rut"], "12345678-5")
        stored = self.conn.execute("SELECT token_hash FROM admin_sessions").fetchone()
        self.assertNotEqual(stored["token_hash"], token)
        acc.cerrar_sesion(self.conn, token)
        self.assertIsNone(acc.cuenta_de_sesion(self.conn, token))
        self.assertIsNone(acc.cuenta_de_sesion(self.conn, "token-inventado"))

    def test_errores_genericos_y_bloqueo(self):
        acc.crear_primera_cuenta(self.conn, "12345678-5", "Ana Admin", PASSWORD)
        for rut in ("11.111.111-1", "rut malo"):
            with self.assertRaisesRegex(acc.AuthError, "RUT o contraseña incorrectos"):
                acc.autenticar(self.conn, rut, PASSWORD)
        for _ in range(acc.MAX_FAILED_ATTEMPTS):
            with self.assertRaises(acc.AuthError):
                acc.autenticar(self.conn, "12345678-5", "equivocada 123")
        with self.assertRaisesRegex(acc.AuthError, "Demasiados intentos"):
            acc.autenticar(self.conn, "12345678-5", PASSWORD)

    def test_cambio_de_contrasena_cierra_otras_sesiones(self):
        acc.crear_primera_cuenta(self.conn, "12345678-5", "Ana Admin", PASSWORD)
        cuenta, actual = acc.autenticar(self.conn, "12345678-5", PASSWORD)
        _, otra = acc.autenticar(self.conn, "12345678-5", PASSWORD)
        with self.assertRaises(AseoError):
            acc.cambiar_contrasena(self.conn, cuenta["id"], "mala clave 1", "nueva clave 2027")
        acc.cambiar_contrasena(self.conn, cuenta["id"], PASSWORD, "nueva clave 2027", actual)
        self.assertIsNotNone(acc.cuenta_de_sesion(self.conn, actual))
        self.assertIsNone(acc.cuenta_de_sesion(self.conn, otra))
        with self.assertRaises(acc.AuthError):
            acc.autenticar(self.conn, "12345678-5", PASSWORD)
        acc.autenticar(self.conn, "12345678-5", "nueva clave 2027")

    def test_cuenta_inactiva_no_ingresa(self):
        acc.crear_primera_cuenta(self.conn, "12345678-5", "Ana Admin", PASSWORD)
        _, token = acc.autenticar(self.conn, "12345678-5", PASSWORD)
        self.conn.execute("UPDATE admin_users SET active=FALSE")
        self.conn.commit()
        self.assertIsNone(acc.cuenta_de_sesion(self.conn, token))
        with self.assertRaises(acc.AuthError):
            acc.autenticar(self.conn, "12345678-5", PASSWORD)


if __name__ == "__main__":
    unittest.main()
