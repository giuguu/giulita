"""Inicio de sesión del panel de administración, por RUT y contraseña.

Se llama desde app.py antes de dibujar cualquier sección: sin una sesión
válida solo se muestra la pantalla de ingreso. Reutiliza el cifrado de
contraseñas y el manejo de sesiones del módulo de aseo (aseo.py):

* contraseñas con PBKDF2-HMAC-SHA256 y sal propia;
* el token de sesión es aleatorio; en la base solo se guarda su SHA-256;
* la sesión se valida en el servidor en cada carga (vigencia, revocación y
  cuenta activa);
* 5 intentos fallidos bloquean la cuenta 15 minutos.

La primera vez que se abre el panel (sin ninguna cuenta creada) se muestra
el formulario para crear la cuenta de la administradora.
"""

import json
import logging
import re
import secrets
from pathlib import Path

import streamlit as st

from aseo import (
    AseoError,
    _audit,
    _dummy_verify,
    _row,
    _transaction,
    hash_password,
    token_digest,
    validate_password,
    verify_password,
)

COOKIE = "admin_sesion"
TOKEN_KEY = "admin_token"
SESSION_HOURS = 12
REMEMBER_DAYS = 14
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15
SCHEMA_FILE = Path(__file__).resolve().parent / "migrations" / "004_admin_login.sql"

_GENERIC = "RUT o contraseña incorrectos."
LOGGER = logging.getLogger("arriendos.acceso")


class AuthError(AseoError):
    """Error de inicio de sesión (mensaje genérico, apto para mostrar)."""


# =========================================================
# RUT
# =========================================================

def digito_verificador(cuerpo) -> str:
    """Dígito verificador (módulo 11) del cuerpo numérico de un RUT."""
    total, factor = 0, 2
    for digito in reversed(str(cuerpo)):
        total += int(digito) * factor
        factor = 2 if factor == 7 else factor + 1
    resto = 11 - total % 11
    return "0" if resto == 11 else "K" if resto == 10 else str(resto)


def normalizar_rut(valor) -> str:
    """Devuelve el RUT como '12345678-5'. Acepta puntos, guion y k minúscula."""
    limpio = re.sub(r"[^0-9kK]", "", str(valor or "")).upper()
    if len(limpio) < 2:
        raise AseoError("Ingresa un RUT válido.")
    cuerpo, dv = limpio[:-1].lstrip("0"), limpio[-1]
    if not cuerpo.isdigit() or not 6 <= len(cuerpo) <= 8:
        raise AseoError("Ingresa un RUT válido.")
    if digito_verificador(cuerpo) != dv:
        raise AseoError("El RUT no es válido: revisa el dígito verificador.")
    return f"{cuerpo}-{dv}"


def formatear_rut(rut) -> str:
    """'12345678-5' → '12.345.678-5'."""
    cuerpo, _, dv = str(rut).partition("-")
    return f"{int(cuerpo):,}".replace(",", ".") + f"-{dv}"


# =========================================================
# BASE DE DATOS
# =========================================================

def asegurar_esquema(conn):
    """Crea las tablas de acceso si aún no existen (migración 004)."""
    ready = _row(conn.execute(
        "SELECT to_regclass('public.admin_users') IS NOT NULL "
        "AND to_regclass('public.admin_sessions') IS NOT NULL AS ready"
    ))
    if ready and ready["ready"]:
        return
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    sql = re.sub(r"^\s*(BEGIN|COMMIT);\s*$", "", sql, flags=re.MULTILINE)
    with _transaction(conn):
        conn.execute(sql)


def hay_cuentas(conn) -> bool:
    row = _row(conn.execute("SELECT EXISTS (SELECT 1 FROM admin_users) AS hay"))
    return bool(row and row["hay"])


def crear_primera_cuenta(conn, rut, nombre, password):
    """Crea la cuenta inicial. Solo funciona si todavía no existe ninguna."""
    rut = normalizar_rut(rut)
    nombre = " ".join(str(nombre or "").split())
    if not nombre:
        raise AseoError("Ingresa tu nombre.")
    validate_password(password, rut.split("-")[0])
    with _transaction(conn):
        conn.execute("LOCK TABLE admin_users IN EXCLUSIVE MODE")
        if hay_cuentas(conn):
            raise AseoError("La cuenta de administración ya fue creada. Inicia sesión.")
        row = _row(conn.execute(
            "INSERT INTO admin_users (rut, full_name, password_hash) "
            "VALUES (%s, %s, %s) RETURNING id",
            (rut, nombre, hash_password(password)),
        ))
        _audit(conn, "admin_user", row["id"], "cuenta_creada",
               {"rut": rut, "nombre": nombre}, "admin")
    return row["id"]


def autenticar(conn, rut, password, remember=False):
    """Valida RUT y contraseña. Devuelve (cuenta, token de sesión)."""
    try:
        rut = normalizar_rut(rut)
    except AseoError:
        _dummy_verify(password)
        raise AuthError(_GENERIC) from None

    with _transaction(conn):
        cuenta = _row(conn.execute(
            "SELECT id, password_hash, active, failed_attempts, "
            "locked_until > NOW() AS locked "
            "FROM admin_users WHERE rut=%s FOR UPDATE",
            (rut,),
        ))
        if not cuenta:
            _dummy_verify(password)
            raise AuthError(_GENERIC)
        if cuenta["locked"]:
            raise AuthError(
                "Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo."
            )

    if not verify_password(password, cuenta["password_hash"]):
        with _transaction(conn):
            intentos = int(cuenta["failed_attempts"]) + 1
            if intentos >= MAX_FAILED_ATTEMPTS:
                conn.execute(
                    "UPDATE admin_users SET failed_attempts=0, "
                    f"locked_until=NOW() + INTERVAL '{LOCK_MINUTES} minutes' WHERE id=%s",
                    (cuenta["id"],),
                )
                _audit(conn, "admin_user", cuenta["id"], "bloqueo_temporal",
                       {"intentos": intentos}, "sistema")
            else:
                conn.execute(
                    "UPDATE admin_users SET failed_attempts=%s WHERE id=%s",
                    (intentos, cuenta["id"]),
                )
        raise AuthError(_GENERIC)

    if not cuenta["active"]:
        raise AuthError(_GENERIC)

    token = secrets.token_urlsafe(32)
    vigencia = f"{REMEMBER_DAYS} days" if remember else f"{SESSION_HOURS} hours"
    with _transaction(conn):
        conn.execute(
            "UPDATE admin_users SET failed_attempts=0, locked_until=NULL, "
            "last_login_at=NOW() WHERE id=%s",
            (cuenta["id"],),
        )
        conn.execute(
            "INSERT INTO admin_sessions (admin_id, token_hash, expires_at) "
            f"VALUES (%s, %s, NOW() + INTERVAL '{vigencia}')",
            (cuenta["id"], token_digest(token)),
        )
        conn.execute(
            "DELETE FROM admin_sessions WHERE admin_id=%s "
            "AND expires_at < NOW() - INTERVAL '7 days'",
            (cuenta["id"],),
        )
    return cuenta_de_sesion(conn, token), token


def cuenta_de_sesion(conn, token):
    """Cuenta activa de una sesión vigente, o None."""
    if not token:
        return None
    with _transaction(conn):
        row = _row(conn.execute(
            "SELECT s.id AS session_id, u.id, u.rut, u.full_name "
            "FROM admin_sessions s JOIN admin_users u ON u.id = s.admin_id "
            "WHERE s.token_hash=%s AND s.revoked_at IS NULL "
            "AND s.expires_at > NOW() AND u.active",
            (token_digest(token),),
        ))
        if row:
            conn.execute(
                "UPDATE admin_sessions SET last_seen_at=NOW() "
                "WHERE id=%s AND last_seen_at < NOW() - INTERVAL '1 minute'",
                (row.pop("session_id"),),
            )
    return row


def cerrar_sesion(conn, token):
    if not token:
        return
    with _transaction(conn):
        conn.execute(
            "UPDATE admin_sessions SET revoked_at=NOW() "
            "WHERE token_hash=%s AND revoked_at IS NULL",
            (token_digest(token),),
        )


def cambiar_contrasena(conn, admin_id, actual, nueva, conservar_token=None):
    """Cambia la contraseña propia y cierra las demás sesiones abiertas."""
    with _transaction(conn):
        row = _row(conn.execute(
            "SELECT rut, password_hash FROM admin_users WHERE id=%s FOR UPDATE",
            (admin_id,),
        ))
        if not row or not verify_password(actual, row["password_hash"]):
            raise AseoError("La contraseña actual no es correcta.")
        validate_password(nueva, row["rut"].split("-")[0])
        if verify_password(nueva, row["password_hash"]):
            raise AseoError("La nueva contraseña debe ser distinta de la actual.")
        conn.execute(
            "UPDATE admin_users SET password_hash=%s WHERE id=%s",
            (hash_password(nueva), admin_id),
        )
        conn.execute(
            "UPDATE admin_sessions SET revoked_at=NOW() "
            "WHERE admin_id=%s AND revoked_at IS NULL AND token_hash <> %s",
            (admin_id, token_digest(conservar_token or "")),
        )
        _audit(conn, "admin_user", admin_id, "contrasena_cambiada", {}, "admin")


# =========================================================
# INTERFAZ
# =========================================================

def _cookie(token, max_age):
    """Guarda o borra la cookie de sesión. Solo contiene el token aleatorio."""
    st.html(
        "<script>document.cookie = " + json.dumps(
            f"{COOKIE}={token}; path=/; max-age={int(max_age)}; SameSite=Lax")
        + " + (location.protocol === 'https:' ? '; Secure' : '');</script>",
        unsafe_allow_javascript=True,
    )


def _pantalla_base():
    """Oculta el menú lateral en la pantalla de ingreso y centra el formulario."""
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
        [data-testid="stExpandSidebarButton"] { display: none; }
        .login-card-title { font-size: 1.45rem; font-weight: 800; margin: .4rem 0 .2rem; }
        .login-card-sub { color: #6F5F6C; margin-bottom: 1rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )
    _, centro, _ = st.columns([1, 1.3, 1])
    return centro


def _formulario_ingreso(db_connection):
    with _pantalla_base():
        st.markdown('<div class="brand">🌸 Arriendos</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="login-card-title">Iniciar sesión</div>'
            '<div class="login-card-sub">Panel de administración</div>',
            unsafe_allow_html=True,
        )
        aviso = st.session_state.pop("admin_login_notice", None)
        if aviso:
            st.info(aviso)
        with st.form("admin_login", border=True):
            rut = st.text_input("RUT", placeholder="12.345.678-9", autocomplete="username")
            password = st.text_input("Contraseña", type="password",
                                     autocomplete="current-password")
            recordar = st.checkbox("Mantener la sesión iniciada en este dispositivo",
                                   value=True,
                                   help="No la marques en un computador compartido.")
            enviado = st.form_submit_button("Ingresar", type="primary", width="stretch")
        if enviado:
            try:
                with db_connection() as conn:
                    _, token = autenticar(conn, rut, password, remember=recordar)
            except AseoError as exc:
                st.error(str(exc))
            else:
                st.session_state[TOKEN_KEY] = token
                if recordar:
                    st.session_state["admin_cookie_pending"] = token
                st.rerun()


def _formulario_primera_cuenta(db_connection):
    with _pantalla_base():
        st.markdown('<div class="brand">🌸 Arriendos</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="login-card-title">Crea tu cuenta de administración</div>'
            '<div class="login-card-sub">Es la primera vez que se abre el panel. '
            'Desde ahora se ingresará con este RUT y contraseña.</div>',
            unsafe_allow_html=True,
        )
        with st.form("admin_setup", border=True):
            nombre = st.text_input("Nombre completo")
            rut = st.text_input("RUT", placeholder="12.345.678-9")
            p1 = st.text_input("Contraseña", type="password",
                               help="Al menos 10 caracteres, con letras y números.")
            p2 = st.text_input("Repite la contraseña", type="password")
            enviado = st.form_submit_button("Crear cuenta", type="primary", width="stretch")
        if enviado:
            if p1 != p2:
                st.error("Las contraseñas no coinciden.")
                return
            try:
                with db_connection() as conn:
                    crear_primera_cuenta(conn, rut, nombre, p1)
            except AseoError as exc:
                st.error(str(exc))
            else:
                st.session_state["admin_login_notice"] = (
                    "Cuenta creada. Ingresa con tu RUT y contraseña."
                )
                st.rerun()


def exigir_sesion(db_connection):
    """Devuelve la cuenta con sesión válida; si no hay, muestra el ingreso y detiene."""
    token = st.session_state.get(TOKEN_KEY)
    desde_cookie = False
    if not token and not st.session_state.get("admin_clear_cookie"):
        token = st.context.cookies.get(COOKIE)
        desde_cookie = bool(token)

    try:
        with db_connection() as conn:
            asegurar_esquema(conn)
            cuenta = cuenta_de_sesion(conn, token) if token else None
            sin_cuentas = cuenta is None and not hay_cuentas(conn)
    except Exception:
        LOGGER.exception("Fallo al validar la sesión de administración")
        st.error(
            "No fue posible preparar el inicio de sesión. Ejecuta "
            "migrations/004_admin_login.sql en el editor SQL de Supabase."
        )
        st.stop()

    if cuenta:
        st.session_state[TOKEN_KEY] = token
        pendiente = st.session_state.pop("admin_cookie_pending", None)
        if pendiente:
            _cookie(pendiente, REMEMBER_DAYS * 86400)
        return cuenta

    if token:
        st.session_state.pop(TOKEN_KEY, None)
        st.session_state["admin_clear_cookie"] = True
        if not desde_cookie:
            st.session_state["admin_login_notice"] = "Tu sesión terminó. Ingresa nuevamente."
    if st.session_state.pop("admin_clear_cookie", False):
        _cookie("", 0)

    if sin_cuentas:
        _formulario_primera_cuenta(db_connection)
    else:
        _formulario_ingreso(db_connection)
    st.stop()


def _salir(db_connection):
    token = st.session_state.pop(TOKEN_KEY, None)
    try:
        with db_connection() as conn:
            cerrar_sesion(conn, token)
    finally:
        st.session_state["admin_clear_cookie"] = True
        st.session_state["admin_login_notice"] = "Cerraste sesión."


def menu_cuenta(cuenta, db_connection):
    """Bloque 'Mi cuenta' al final del menú lateral: cambiar contraseña y salir."""
    st.caption(f"{cuenta['full_name']} · {formatear_rut(cuenta['rut'])}")
    with st.expander("Mi cuenta"):
        with st.form("admin_password", clear_on_submit=True, border=False):
            actual = st.text_input("Contraseña actual", type="password")
            nueva = st.text_input("Nueva contraseña", type="password",
                                  help="Al menos 10 caracteres, con letras y números.")
            repetir = st.text_input("Repite la nueva", type="password")
            cambiar = st.form_submit_button("Cambiar contraseña", width="stretch")
        if cambiar:
            if nueva != repetir:
                st.error("Las contraseñas nuevas no coinciden.")
            else:
                try:
                    with db_connection() as conn:
                        cambiar_contrasena(conn, cuenta["id"], actual, nueva,
                                           st.session_state.get(TOKEN_KEY))
                except AseoError as exc:
                    st.error(str(exc))
                else:
                    st.success("Contraseña actualizada.")
        st.button("Cerrar sesión", key="admin_logout", width="stretch",
                  on_click=_salir, args=(db_connection,))
