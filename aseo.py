"""Lógica de negocio del módulo de personal de aseo.

No importa Streamlit: la usan el panel de administración (app.py, mediante
aseo_admin.py) y el portal de trabajadoras (portal_aseo.py), y se puede
probar contra una base PostgreSQL desechable.

Cada función recibe una conexión con la interfaz de app.py
(``execute(sql, params)``, ``commit()``, ``rollback()``) y completa su propia
transacción. Las reglas críticas (cupos, montos, unicidad) también están
garantizadas en la base por migrations/003_cleaning_staff.sql; aquí se
validan antes para dar mensajes claros.

Convenciones SQL: se usa ``%s`` como marcador y nunca ``?`` ni ``%`` literal,
porque la conexión de app.py convierte ``?`` en ``%s``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2

# =========================================================
# CONSTANTES
# =========================================================

CL_TODAY = "(NOW() AT TIME ZONE 'America/Santiago')::date"

ACTIVE_ASSIGNMENT = ("pendiente", "aprobada")
# Motivo con que se cierran las demás postulaciones al completarse los cupos.
# Quien quedó fuera así puede volver a postular si el aseo se libera.
ASSIGNED_TO_OTHER = "Se asignó a otra compañera"
OPEN_REQUEST = ("abierta", "en_proceso")

PBKDF2_ITERATIONS = 390_000
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15
SESSION_HOURS = 12
REMEMBER_DAYS = 14
MIN_PASSWORD_LENGTH = 10
# Las trabajadoras eligen su propia clave al primer ingreso: basta con 8
# caracteres con letras y números para que sea fácil de escribir en el celular.
WORKER_MIN_PASSWORD_LENGTH = 8
# Clave con la que se crea (o restablece) toda cuenta de trabajadora; el
# portal obliga a cambiarla en el primer ingreso.
DEFAULT_WORKER_PASSWORD = "clave1234"

GENERAL_ACTIVITIES = (
    "Barrido y aspirado",
    "Trapeado de pisos",
    "Baño completo",
    "Cocina y loza",
    "Refrigerador",
    "Polvo de muebles y superficies",
    "Hacer camas",
    "Retiro de basura",
    "Terraza o balcón",
    "Reposición de insumos",
)
COMPLIANCE_OPTIONS = ("Completo", "Parcial", "No realizado")
WINDOWS_OPTIONS = ("Sí", "No", "No me correspondía")
FINAL_STATUS_OPTIONS = ("Completado", "Completado con observaciones", "Incompleto")
PAYMENT_METHODS = ("Transferencia", "Efectivo", "Otro")

PRICE_SOURCE_LABELS = {
    "liquidacion": "Liquidación de la reserva",
    "departamento": "Valor del aseo del departamento",
    "manual": "Definido por la administración",
    "sin_precio": "Por definir",
}

ASSIGNMENT_STATUS_LABELS = {
    "pendiente": "Pendiente de aprobación",
    "aprobada": "Aprobada",
    "rechazada": "Rechazada",
    "retirada": "Retirada",
    "cancelada": "Cancelada",
}

ADMIN_FILTERS = (
    "Todas",
    "Disponibles",
    "Tomadas",
    "Pendientes de aprobación",
    "Aprobadas",
    "Rechazadas",
    "En proceso",
    "Finalizadas",
    "Canceladas",
    "Vencidas sin asignar",
)

_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,40}$")


class AseoError(ValueError):
    """Error de negocio con un mensaje apto para mostrar en pantalla."""


class AuthError(AseoError):
    """Fallo de autenticación (mensaje deliberadamente genérico)."""


# =========================================================
# FUNCIONES PURAS
# =========================================================

def _sin_tildes(value) -> str:
    texto = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(c for c in texto if not unicodedata.combining(c))


def normalize_username(value) -> str:
    # Acepta "María" o " Maria " al ingresar: minúsculas y sin tildes.
    username = _sin_tildes(value).strip().lower()
    if not _USERNAME_RE.fullmatch(username):
        raise AseoError(
            "El usuario debe tener entre 3 y 40 caracteres: letras minúsculas, "
            "números, punto, guion o guion bajo, sin espacios."
        )
    return username


def validate_password(password, username="", min_length=MIN_PASSWORD_LENGTH) -> str:
    password = str(password or "")
    if len(password) < min_length:
        raise AseoError(
            f"La contraseña debe tener al menos {min_length} caracteres."
        )
    if len(password) > 128:
        raise AseoError("La contraseña no puede superar los 128 caracteres.")
    if not re.search(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]", password) or not re.search(r"\d", password):
        raise AseoError("La contraseña debe combinar letras y números.")
    if username and str(username).lower() in password.lower():
        raise AseoError("La contraseña no puede contener el nombre de usuario.")
    return password


def hash_password(password, *, iterations=PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password, stored) -> bool:
    try:
        algorithm, iterations, salt_b64, digest_b64 = str(stored).split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        digest = hashlib.pbkdf2_hmac(
            "sha256", str(password).encode("utf-8"), salt, int(iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


_DUMMY_HASH = None


def _dummy_verify(password):
    """Iguala el tiempo de respuesta cuando el usuario no existe."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("contraseña-inexistente-0")
    verify_password(password, _DUMMY_HASH)


def token_digest(token) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def split_by_percent(price, percents):
    """Reparte ``price`` según porcentajes, sin superar nunca el precio.

    Si los porcentajes suman 100, la suma de los montos es exactamente el
    precio (el resto del redondeo va a las fracciones mayores).
    """
    if price is None:
        raise AseoError("Define el precio del aseo antes de distribuirlo.")
    price = int(price)
    values = [Decimal(str(p)) for p in percents]
    if any(p < 0 or p > 100 for p in values):
        raise AseoError("Cada porcentaje debe estar entre 0 y 100.")
    total_percent = sum(values, Decimal(0))
    if total_percent > 100:
        raise AseoError("Los porcentajes no pueden sumar más de 100.")
    raw = [Decimal(price) * p / 100 for p in values]
    amounts = [int(x.to_integral_value(rounding=ROUND_FLOOR)) for x in raw]
    if total_percent == 100:
        remainder = price - sum(amounts)
        order = sorted(range(len(raw)), key=lambda i: raw[i] - amounts[i], reverse=True)
        for i in order[:remainder]:
            amounts[i] += 1
    return amounts


def validate_distribution(price, amounts):
    """Valida montos por trabajadora contra el precio único del servicio."""
    if price is None:
        raise AseoError("Define el precio del aseo antes de distribuirlo.")
    cleaned = []
    for amount in amounts:
        amount = int(amount)
        if amount < 0:
            raise AseoError("Los montos no pueden ser negativos.")
        cleaned.append(amount)
    if sum(cleaned) > int(price):
        raise AseoError(
            "La suma distribuida supera el precio del servicio "
            f"({sum(cleaned)} > {int(price)})."
        )
    return cleaned


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def request_state(req, today) -> tuple[str, str]:
    """Estado visible de una solicitud y su clase CSS (ok/warn/danger/'')."""
    status = req["status"]
    if status == "cancelada":
        return "Cancelada", "danger"
    if status == "finalizada":
        return "Finalizada", "ok"
    if status == "en_proceso":
        return "En proceso", "warn"
    free = int(req["slots"]) - int(req.get("approved_count") or 0)
    if int(req.get("pending_count") or 0):
        return "Pendiente de aprobación", "warn"
    if free <= 0:
        return "Asignada", "ok"
    if _as_date(req["service_date"]) < today:
        return "Vencida sin asignar", "danger"
    if int(req.get("approved_count") or 0):
        return "Cupo disponible", ""
    return "Disponible", ""


def matches_admin_filter(req, choice, today) -> bool:
    status = req["status"]
    pending = int(req.get("pending_count") or 0)
    approved = int(req.get("approved_count") or 0)
    free = int(req["slots"]) - approved  # una postulación pendiente no ocupa cupo
    date_ok = _as_date(req["service_date"]) >= today
    if choice == "Todas":
        return True
    if choice == "Disponibles":
        return status in OPEN_REQUEST and free > 0 and date_ok
    if choice == "Tomadas":
        return status in OPEN_REQUEST and (pending + approved) > 0
    if choice == "Pendientes de aprobación":
        return status in OPEN_REQUEST and pending > 0
    if choice == "Aprobadas":
        return status == "abierta" and approved > 0
    if choice == "Rechazadas":
        return int(req.get("rejected_count") or 0) > 0
    if choice == "En proceso":
        return status == "en_proceso"
    if choice == "Finalizadas":
        return status == "finalizada"
    if choice == "Canceladas":
        return status == "cancelada"
    if choice == "Vencidas sin asignar":
        return status == "abierta" and approved == 0 and not date_ok
    return True


def chronological(rows, today, key="service_date"):
    """Primero lo de hoy en adelante, del más próximo al más lejano; después
    lo pasado, del más reciente al más antiguo."""
    def orden(row):
        fecha = _as_date(row[key])
        return (0, fecha.toordinal()) if fecha >= today else (1, -fecha.toordinal())
    return sorted(rows, key=orden)


def my_assignment_groups(rows, today):
    """Agrupa las asignaciones de una trabajadora en las secciones de 'Mis aseos'."""
    groups = {
        "Pendientes de aprobación": [],
        "Aprobados": [],
        "Próximos aseos": [],
        "En proceso": [],
        "Finalizados": [],
        "Historial": [],
    }
    for row in rows:
        a_status = row["assignment_status"]
        r_status = row["request_status"]
        groups["Historial"].append(row)
        if r_status == "cancelada":
            continue
        if a_status == "pendiente":
            groups["Pendientes de aprobación"].append(row)
        elif a_status == "aprobada":
            if row.get("finished_at"):
                groups["Finalizados"].append(row)
            elif row.get("started_at"):
                groups["En proceso"].append(row)
                groups["Aprobados"].append(row)
            else:
                groups["Aprobados"].append(row)
                if _as_date(row["service_date"]) >= today:
                    groups["Próximos aseos"].append(row)
    return {name: chronological(items, today) for name, items in groups.items()}


def income_summary(rows):
    """Totales de ingresos de una trabajadora.

    Generado: servicios finalizados con monto asignado. Pendiente: generado
    sin pago vigente. Pagado: incluido en un pago no anulado. Por confirmar:
    monto ya definido de un servicio que aún no termina.
    """
    summary = {
        "services_done": 0, "generated": 0, "pending": 0, "paid": 0,
        "upcoming": 0,
    }
    for row in rows:
        amount = int(row.get("amount") or 0)
        if row.get("request_status") == "finalizada":
            if not row.get("extra_kind"):  # sábanas y ventanas no son aseos aparte
                summary["services_done"] += 1
            summary["generated"] += amount
            if row.get("payment_id"):
                summary["paid"] += amount
            else:
                summary["pending"] += amount
        elif row.get("request_status") in OPEN_REQUEST:
            summary["upcoming"] += amount
    return summary


def money(value) -> str:
    if value is None:
        return "Por definir"
    return f"${int(value):,}".replace(",", ".")


_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre")
_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_TZ_CL = ZoneInfo("America/Santiago")


def fecha_larga(value) -> str:
    """'sábado 3 de enero de 2027'."""
    d = _as_date(value)
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]} de {d.year}"


def fecha_corta(value) -> str:
    """'sáb 3 ene'."""
    d = _as_date(value)
    return f"{_DIAS[d.weekday()][:3]} {d.day} {_MESES[d.month - 1][:3]}"


def cleaning_dates(row) -> dict:
    """Entre qué fechas se hace un aseo: desde cuándo está libre el
    departamento y cuándo llegan los turistas para los que se prepara."""
    def hour(time, default):
        return (time or "").strip() or default

    def text(day, time):
        return f"{fecha_larga(day).rsplit(' de ', 1)[0]}, {time}"
    free = _as_date(row["prev_check_out"]) if row.get("prev_check_out") else None
    arrives = _as_date(row["next_check_in"]) if row.get("next_check_in") else None
    arrival_hour = hour(row.get("next_check_in_time"), "15:00")
    return {
        "free_from": (text(free, hour(row.get("prev_check_out_time"), "11:00"))
                      if free else "sin reserva anterior"),
        "arrives": text(arrives, arrival_hour) if arrives else "sin reserva próxima",
        # Solo si el día del aseo es el de la llegada; una fecha fijada a mano
        # puede ser anterior.
        "ready_by": (f"Debe estar listo antes de las {arrival_hour}"
                     if arrives == _as_date(row["service_date"]) else ""),
        "same_day": arrives is not None and arrives == free,
    }


def fecha_hora(value) -> str:
    """Fecha y hora en Chile: '03/01/2027 14:05'."""
    if not value:
        return "—"
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_TZ_CL)
        return value.strftime("%d/%m/%Y %H:%M")
    return _as_date(value).strftime("%d/%m/%Y")


_PORTADA_URI = {}


def portada_data_uri():
    """Imagen de portada del panel (portada.jpg) como data URI, o None."""
    if "uri" not in _PORTADA_URI:
        _PORTADA_URI["uri"] = None
        base = Path(__file__).resolve().parent
        tipos = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                 ".webp": "image/webp"}
        for carpeta in (base, base / "assets"):
            if not carpeta.is_dir():
                continue
            for archivo in sorted(carpeta.iterdir()):
                if (archivo.is_file() and archivo.suffix.lower() in tipos
                        and archivo.stem.lower().startswith("portada")):
                    datos = base64.b64encode(archivo.read_bytes()).decode("ascii")
                    _PORTADA_URI["uri"] = f"data:{tipos[archivo.suffix.lower()]};base64,{datos}"
                    return _PORTADA_URI["uri"]
    return _PORTADA_URI["uri"]


def today_cl() -> date:
    return datetime.now(_TZ_CL).date()


# =========================================================
# INFRAESTRUCTURA DE TRANSACCIONES
# =========================================================

def _db_message(exc) -> str:
    diag = getattr(exc, "diag", None)
    message = getattr(diag, "message_primary", None) if diag else None
    return message or str(exc).strip().splitlines()[0]


@contextmanager
def _transaction(conn):
    try:
        yield
        conn.commit()
    except AseoError:
        conn.rollback()
        raise
    except psycopg2.errors.UniqueViolation as exc:
        conn.rollback()
        raise AseoError(_unique_message(exc)) from exc
    except psycopg2.errors.CheckViolation as exc:
        conn.rollback()
        raise AseoError(_db_message(exc)) from exc
    except Exception:
        conn.rollback()
        raise


def _unique_message(exc) -> str:
    name = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
    if "active_slot" in name:
        return "Este cupo acaba de ser tomado por otra trabajadora."
    if "active_worker" in name:
        return "Ya tienes un cupo en este aseo."
    if "username" in name:
        return "Ese nombre de usuario ya está en uso."
    if "email" in name:
        return "Ese correo ya está registrado en otra cuenta."
    return "El registro ya existe."


def _row(cur):
    row = cur.fetchone()
    return dict(row) if row else None


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


def _audit(conn, entity, entity_id, action, details, actor):
    conn.execute(
        """
        INSERT INTO audit_log (entity, entity_id, action, details, actor)
        VALUES (%s, %s, %s, %s::jsonb, %s)
        """,
        (entity, entity_id, action,
         json.dumps(details or {}, ensure_ascii=False, default=str), actor),
    )


def worker_actor(worker_id) -> str:
    return f"trabajadora:{int(worker_id)}"


def module_ready(conn) -> bool:
    row = _row(conn.execute(
        "SELECT to_regclass('public.cleaning_requests') IS NOT NULL AS ready"
    ))
    return bool(row and row["ready"])


# =========================================================
# AUTENTICACIÓN DE TRABAJADORAS
# =========================================================

_WORKER_PUBLIC = """
    id, full_name, username, email, phone, active, must_change_password,
    last_login_at, created_at, updated_at, deactivated_at, notes
"""


def authenticate(conn, username, password, remember=False):
    """Valida usuario y contraseña. Devuelve (trabajadora, token de sesión).

    Con ``remember`` la sesión dura REMEMBER_DAYS días (dispositivo propio);
    si no, SESSION_HOURS horas.
    """
    generic = "Usuario o contraseña incorrectos, o cuenta no habilitada."
    try:
        username = normalize_username(username)
    except AseoError:
        _dummy_verify(password)
        raise AuthError(generic) from None

    with _transaction(conn):
        worker = _row(conn.execute(
            """
            SELECT id, password_hash, active, failed_attempts,
                   locked_until > NOW() AS locked
            FROM cleaning_workers WHERE username=%s FOR UPDATE
            """,
            (username,),
        ))
        if not worker:
            _dummy_verify(password)
            raise AuthError(generic)
        if worker["locked"]:
            raise AuthError(
                "Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo."
            )

    if not verify_password(password, worker["password_hash"]):
        with _transaction(conn):
            attempts = int(worker["failed_attempts"]) + 1
            if attempts >= MAX_FAILED_ATTEMPTS:
                conn.execute(
                    f"""
                    UPDATE cleaning_workers
                    SET failed_attempts=0,
                        locked_until=NOW() + INTERVAL '{LOCK_MINUTES} minutes'
                    WHERE id=%s
                    """,
                    (worker["id"],),
                )
                _audit(conn, "cleaning_worker", worker["id"], "bloqueo_temporal",
                       {"intentos": attempts}, "sistema")
            else:
                conn.execute(
                    "UPDATE cleaning_workers SET failed_attempts=%s WHERE id=%s",
                    (attempts, worker["id"]),
                )
        raise AuthError(generic)

    if not worker["active"]:
        raise AuthError(generic)

    token = secrets.token_urlsafe(32)
    lifetime = f"{REMEMBER_DAYS} days" if remember else f"{SESSION_HOURS} hours"
    with _transaction(conn):
        conn.execute(
            """
            UPDATE cleaning_workers
            SET failed_attempts=0, locked_until=NULL, last_login_at=NOW()
            WHERE id=%s
            """,
            (worker["id"],),
        )
        conn.execute(
            f"""
            INSERT INTO cleaning_worker_sessions (worker_id, token_hash, expires_at)
            VALUES (%s, %s, NOW() + INTERVAL '{lifetime}')
            """,
            (worker["id"], token_digest(token)),
        )
        conn.execute(
            "DELETE FROM cleaning_worker_sessions WHERE worker_id=%s AND expires_at < NOW() - INTERVAL '7 days'",
            (worker["id"],),
        )
    return get_worker(conn, worker["id"]), token


def worker_from_session(conn, token):
    """Trabajadora activa de una sesión vigente, o None. Se valida en cada carga."""
    if not token:
        return None
    with _transaction(conn):
        row = _row(conn.execute(
            f"""
            SELECT s.id AS session_id, {", ".join("w." + c.strip() for c in _WORKER_PUBLIC.split(","))}
            FROM cleaning_worker_sessions s
            JOIN cleaning_workers w ON w.id = s.worker_id
            WHERE s.token_hash=%s AND s.revoked_at IS NULL
              AND s.expires_at > NOW() AND w.active
            """,
            (token_digest(token),),
        ))
        if row:
            conn.execute(
                """
                UPDATE cleaning_worker_sessions SET last_seen_at=NOW()
                WHERE id=%s AND last_seen_at < NOW() - INTERVAL '1 minute'
                """,
                (row["session_id"],),
            )
    if row:
        row.pop("session_id", None)
    return row


def logout(conn, token):
    if not token:
        return
    with _transaction(conn):
        conn.execute(
            "UPDATE cleaning_worker_sessions SET revoked_at=NOW() WHERE token_hash=%s AND revoked_at IS NULL",
            (token_digest(token),),
        )


def change_own_password(conn, worker_id, current_password, new_password, keep_token=None):
    """Cambia la contraseña propia.

    ``current_password=None`` solo se acepta en el primer ingreso (cuenta con
    clave inicial pendiente de cambio): la trabajadora acaba de escribirla.
    """
    with _transaction(conn):
        row = _row(conn.execute(
            "SELECT username, password_hash, must_change_password "
            "FROM cleaning_workers WHERE id=%s AND active FOR UPDATE",
            (int(worker_id),),
        ))
        if not row:
            raise AseoError("La contraseña actual no es correcta.")
        if current_password is None:
            if not row["must_change_password"]:
                raise AseoError("Ingresa tu contraseña actual.")
        elif not verify_password(current_password, row["password_hash"]):
            raise AseoError("La contraseña actual no es correcta.")
        _validate_worker_password(new_password, row["username"])
        if verify_password(new_password, row["password_hash"]):
            raise AseoError("La nueva contraseña debe ser distinta de la actual.")
        conn.execute(
            """
            UPDATE cleaning_workers
            SET password_hash=%s, must_change_password=FALSE, password_changed_at=NOW()
            WHERE id=%s
            """,
            (hash_password(new_password), int(worker_id)),
        )
        conn.execute(
            """
            UPDATE cleaning_worker_sessions SET revoked_at=NOW()
            WHERE worker_id=%s AND revoked_at IS NULL AND token_hash <> %s
            """,
            (int(worker_id), token_digest(keep_token or "")),
        )
        _audit(conn, "cleaning_worker", int(worker_id), "contrasena_cambiada", {},
               worker_actor(worker_id))


# =========================================================
# ADMINISTRACIÓN DE CUENTAS
# =========================================================

def _clean_email(email):
    email = str(email or "").strip().lower()
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise AseoError("Ingresa un correo válido o déjalo vacío.")
    return email


def _validate_worker_password(password, username):
    validate_password(password, username, WORKER_MIN_PASSWORD_LENGTH)
    if str(password).lower() == DEFAULT_WORKER_PASSWORD:
        raise AseoError("Elige una contraseña distinta de la clave inicial.")


def _initial_password(password):
    """Clave inicial: la indicada por la administración o la clave por defecto."""
    password = str(password or "") or DEFAULT_WORKER_PASSWORD
    if password != DEFAULT_WORKER_PASSWORD:
        validate_password(password, min_length=WORKER_MIN_PASSWORD_LENGTH)
    return password


def suggest_username(conn, full_name) -> str:
    """Usuario para ingresar a partir del nombre: 'María José Pérez' → 'maria'.

    Si ya existe (también entre cuentas desactivadas) se agrega la inicial del
    apellido y luego un número: 'mariap', 'maria2', 'maria3'...
    """
    partes = [re.sub(r"[^a-z0-9]", "", _sin_tildes(p).lower())
              for p in str(full_name or "").split()]
    partes = [p for p in partes if p]
    if not partes:
        raise AseoError("Ingresa el nombre de la trabajadora.")
    base = partes[0][:30]
    if len(base) < 3:
        base = (base + "".join(partes[1:]))[:30]
    base = base.ljust(3, "1")
    candidatos = [base]
    if len(partes) > 1:
        candidatos.append(base + partes[-1][0])
    candidatos += [f"{base}{n}" for n in range(2, 100)]
    usados = {r["username"] for r in _rows(conn.execute(
        "SELECT username FROM cleaning_workers WHERE username LIKE %s",
        (base + "%",),
    ))}
    for candidato in candidatos:
        if candidato not in usados:
            return candidato
    raise AseoError("No se pudo generar un usuario: indícalo a mano.")


def create_worker(conn, full_name, username=None, password=None, email="", phone="", notes=""):
    """Crea la cuenta. Sin usuario se genera desde el nombre; sin contraseña se
    usa DEFAULT_WORKER_PASSWORD. En ambos casos debe cambiarla al ingresar."""
    full_name = " ".join(str(full_name or "").split())
    if not full_name:
        raise AseoError("Ingresa el nombre completo.")
    username = normalize_username(username) if username else suggest_username(conn, full_name)
    password = _initial_password(password)
    email = _clean_email(email)
    with _transaction(conn):
        worker_id = _row(conn.execute(
            """
            INSERT INTO cleaning_workers
                (full_name, username, email, phone, password_hash, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (full_name, username, email, str(phone or "").strip(),
             hash_password(password), str(notes or "").strip()),
        ))["id"]
        _audit(conn, "cleaning_worker", worker_id, "cuenta_creada",
               {"usuario": username, "nombre": full_name}, "admin")
    return worker_id


def update_worker(conn, worker_id, full_name, username, email="", phone="", notes=""):
    full_name = " ".join(str(full_name or "").split())
    if not full_name:
        raise AseoError("Ingresa el nombre completo.")
    username = normalize_username(username)
    email = _clean_email(email)
    with _transaction(conn):
        before = _row(conn.execute(
            f"SELECT {_WORKER_PUBLIC} FROM cleaning_workers WHERE id=%s FOR UPDATE",
            (int(worker_id),),
        ))
        if not before:
            raise AseoError("La trabajadora no existe.")
        conn.execute(
            """
            UPDATE cleaning_workers
            SET full_name=%s, username=%s, email=%s, phone=%s, notes=%s
            WHERE id=%s
            """,
            (full_name, username, email, str(phone or "").strip(),
             str(notes or "").strip(), int(worker_id)),
        )
        changes = {
            key: {"antes": before[key], "ahora": value}
            for key, value in (("full_name", full_name), ("username", username),
                               ("email", email), ("phone", str(phone or "").strip()))
            if before[key] != value
        }
        if changes:
            _audit(conn, "cleaning_worker", int(worker_id), "cuenta_editada",
                   changes, "admin")


def set_worker_active(conn, worker_id, active):
    """Activa o desactiva una cuenta. Nunca borra su historial.

    Al desactivar se cierran sus sesiones y se liberan sus postulaciones
    pendientes; las asignaciones aprobadas quedan para que la administración
    decida.
    """
    with _transaction(conn):
        row = _row(conn.execute(
            "SELECT active FROM cleaning_workers WHERE id=%s FOR UPDATE",
            (int(worker_id),),
        ))
        if not row:
            raise AseoError("La trabajadora no existe.")
        if bool(row["active"]) == bool(active):
            return
        conn.execute(
            """
            UPDATE cleaning_workers
            SET active=%s, deactivated_at=CASE WHEN %s THEN NULL ELSE NOW() END
            WHERE id=%s
            """,
            (bool(active), bool(active), int(worker_id)),
        )
        if not active:
            conn.execute(
                "UPDATE cleaning_worker_sessions SET revoked_at=NOW() WHERE worker_id=%s AND revoked_at IS NULL",
                (int(worker_id),),
            )
            released = _rows(conn.execute(
                """
                UPDATE cleaning_assignments
                SET status='cancelada', cancelled_at=NOW(),
                    cancel_reason='Cuenta desactivada'
                WHERE worker_id=%s AND status='pendiente'
                RETURNING id, request_id
                """,
                (int(worker_id),),
            ))
            for item in released:
                _audit(conn, "cleaning_request", item["request_id"], "postulacion_cancelada",
                       {"asignacion": item["id"], "trabajadora": int(worker_id),
                        "motivo": "Cuenta desactivada"}, "admin")
        _audit(conn, "cleaning_worker", int(worker_id),
               "cuenta_activada" if active else "cuenta_desactivada", {}, "admin")


def reset_worker_password(conn, worker_id, password=None):
    """Vuelve a la clave inicial (por defecto DEFAULT_WORKER_PASSWORD)."""
    password = _initial_password(password)
    with _transaction(conn):
        row = _row(conn.execute(
            "SELECT username FROM cleaning_workers WHERE id=%s FOR UPDATE",
            (int(worker_id),),
        ))
        if not row:
            raise AseoError("La trabajadora no existe.")
        conn.execute(
            """
            UPDATE cleaning_workers
            SET password_hash=%s, must_change_password=TRUE,
                failed_attempts=0, locked_until=NULL
            WHERE id=%s
            """,
            (hash_password(password), int(worker_id)),
        )
        conn.execute(
            "UPDATE cleaning_worker_sessions SET revoked_at=NOW() WHERE worker_id=%s AND revoked_at IS NULL",
            (int(worker_id),),
        )
        _audit(conn, "cleaning_worker", int(worker_id), "contrasena_restablecida", {}, "admin")


def get_worker(conn, worker_id):
    return _row(conn.execute(
        f"SELECT {_WORKER_PUBLIC} FROM cleaning_workers WHERE id=%s",
        (int(worker_id),),
    ))


def list_workers(conn):
    return _rows(conn.execute(f"""
        SELECT {", ".join("w." + c.strip() for c in _WORKER_PUBLIC.split(","))},
            (SELECT COUNT(*) FROM cleaning_assignments a
               JOIN cleaning_requests cr ON cr.id=a.request_id
              WHERE a.worker_id=w.id AND a.status='aprobada'
                AND cr.status='finalizada') AS services_done,
            (SELECT COUNT(*) FROM cleaning_assignments a
               JOIN cleaning_requests cr ON cr.id=a.request_id
              WHERE a.worker_id=w.id AND a.status='aprobada'
                AND cr.status IN ('abierta', 'en_proceso')) AS services_open,
            (SELECT COUNT(*) FROM cleaning_assignments a
              WHERE a.worker_id=w.id AND a.status='pendiente') AS pending_count,
            (SELECT COUNT(*) FROM cleaning_assignments a
               JOIN cleaning_assignments b ON b.request_id=a.request_id
                AND b.id<>a.id AND b.status='aprobada'
              WHERE a.worker_id=w.id AND a.status='aprobada') AS shared_count,
            (SELECT ROUND(AVG(rt.score)::numeric, 1) FROM cleaning_ratings rt
               JOIN cleaning_assignments a ON a.id=rt.assignment_id
              WHERE a.worker_id=w.id) AS avg_score,
            (SELECT COUNT(*) FROM cleaning_ratings rt
               JOIN cleaning_assignments a ON a.id=rt.assignment_id
              WHERE a.worker_id=w.id) AS ratings_count
        FROM cleaning_workers w
        ORDER BY w.active DESC, w.full_name
    """))


# =========================================================
# SOLICITUDES DE ASEO
# =========================================================

def sync_requests(conn, since=None):
    """Reconcilia reservas y solicitudes (los triggers ya lo hacen en vivo)."""
    with _transaction(conn):
        row = _row(conn.execute("SELECT public.cleaning_sync_all(%s) AS n", (since,)))
    return int(row["n"]) if row else 0


# Entre qué reservas del departamento cae el aseo: la última salida hasta el
# día del aseo y la primera llegada desde ese día (incluida la propia reserva).
_STAY_DATES = """
    (SELECT MAX(left(r2.check_out, 10)) FROM reservations r2
      WHERE r2.department_id=cr.department_id AND r2.status <> 'Cancelada'
        AND left(r2.check_out, 10)::date <= cr.service_date) AS prev_check_out,
    (SELECT r2.check_out_time FROM reservations r2
      WHERE r2.department_id=cr.department_id AND r2.status <> 'Cancelada'
        AND left(r2.check_out, 10)::date <= cr.service_date
      ORDER BY left(r2.check_out, 10) DESC, r2.id DESC LIMIT 1) AS prev_check_out_time,
    (SELECT MIN(left(r2.check_in, 10)) FROM reservations r2
      WHERE r2.department_id=cr.department_id AND r2.status <> 'Cancelada'
        AND left(r2.check_in, 10)::date >= cr.service_date) AS next_check_in,
    (SELECT r2.check_in_time FROM reservations r2
      WHERE r2.department_id=cr.department_id AND r2.status <> 'Cancelada'
        AND left(r2.check_in, 10)::date >= cr.service_date
      ORDER BY left(r2.check_in, 10), r2.id LIMIT 1) AS next_check_in_time
"""


_REQUEST_COUNTS = """
    (SELECT COUNT(*) FROM cleaning_assignments a
      WHERE a.request_id=cr.id AND a.status='pendiente') AS pending_count,
    (SELECT COUNT(*) FROM cleaning_assignments a
      WHERE a.request_id=cr.id AND a.status='aprobada') AS approved_count,
    (SELECT COUNT(*) FROM cleaning_assignments a
      WHERE a.request_id=cr.id AND a.status='rechazada') AS rejected_count,
    (SELECT COUNT(*) FROM cleaning_assignments a
      WHERE a.request_id=cr.id) AS applications_count,
    (SELECT COALESCE(SUM(e.amount), 0) FROM cleaning_earnings e
       JOIN cleaning_assignments a ON a.id=e.assignment_id
      WHERE a.request_id=cr.id) AS distributed,
""" + _STAY_DATES


def list_requests(conn):
    """Todas las solicitudes con sus contadores (uso exclusivo del administrador)."""
    return _rows(conn.execute(f"""
        SELECT cr.*, r.guest, r.check_in, r.check_out, r.check_out_time,
               r.guests, r.status AS reservation_status,
               (SELECT string_agg(w.full_name, ', ' ORDER BY a.status, a.slot_number, a.id)
                  FROM cleaning_assignments a
                  JOIN cleaning_workers w ON w.id=a.worker_id
                 WHERE a.request_id=cr.id AND a.status IN ('pendiente', 'aprobada')
               ) AS active_workers,
               {_REQUEST_COUNTS}
        FROM cleaning_requests cr
        LEFT JOIN reservations r ON r.id=cr.reservation_id
        ORDER BY (cr.service_date < {CL_TODAY}),
                 CASE WHEN cr.service_date >= {CL_TODAY} THEN cr.service_date END,
                 cr.service_date DESC, cr.id
    """))


def get_request(conn, request_id):
    return _row(conn.execute(f"""
        SELECT cr.*, r.guest, r.check_in, r.check_out, r.check_in_time,
               r.check_out_time, r.guests, r.status AS reservation_status,
               d.address, d.access_instructions,
               {_REQUEST_COUNTS}
        FROM cleaning_requests cr
        LEFT JOIN reservations r ON r.id=cr.reservation_id
        LEFT JOIN departments d ON d.id=cr.department_id
        WHERE cr.id=%s
    """, (int(request_id),)))


def request_assignments(conn, request_id):
    return _rows(conn.execute("""
        SELECT a.*, w.full_name, w.username, w.active AS worker_active,
               e.id AS earning_id, e.amount AS earning_amount,
               e.percent AS earning_percent, e.payment_id,
               rt.score, rt.observations AS rating_observations,
               rt.positives, rt.improvements, rt.updated_at AS rated_at,
               (g.assignment_id IS NOT NULL) AS has_general,
               (wn.assignment_id IS NOT NULL) AS has_windows,
               (l.assignment_id IS NOT NULL) AS has_laundry
        FROM cleaning_assignments a
        JOIN cleaning_workers w ON w.id=a.worker_id
        LEFT JOIN cleaning_earnings e ON e.assignment_id=a.id
        LEFT JOIN cleaning_ratings rt ON rt.assignment_id=a.id
        LEFT JOIN cleaning_log_general g ON g.assignment_id=a.id
        LEFT JOIN cleaning_log_windows wn ON wn.assignment_id=a.id
        LEFT JOIN cleaning_log_laundry l ON l.assignment_id=a.id
        WHERE a.request_id=%s
        ORDER BY a.taken_at, a.id
    """, (int(request_id),)))


def request_history(conn, request_id):
    return _rows(conn.execute("""
        SELECT action, details, actor, created_at
        FROM audit_log
        WHERE entity='cleaning_request' AND entity_id=%s
        ORDER BY created_at, id
    """, (int(request_id),)))


def _lock_request(conn, request_id):
    req = _row(conn.execute(
        "SELECT * FROM cleaning_requests WHERE id=%s FOR UPDATE",
        (int(request_id),),
    ))
    if not req:
        raise AseoError("La solicitud de aseo no existe.")
    return req


def update_request_details(conn, request_id, instructions, internal_notes):
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        instructions = str(instructions or "").strip()
        internal_notes = str(internal_notes or "").strip()
        conn.execute(
            "UPDATE cleaning_requests SET instructions=%s, internal_notes=%s WHERE id=%s",
            (instructions, internal_notes, req["id"]),
        )
        if instructions != req["instructions"]:
            _audit(conn, "cleaning_request", req["id"], "instrucciones_editadas",
                   {"antes": req["instructions"], "ahora": instructions}, "admin")
        if internal_notes != req["internal_notes"]:
            _audit(conn, "cleaning_request", req["id"], "notas_internas_editadas", {}, "admin")


def set_request_price(conn, request_id, price):
    """Precio desde el detalle de una solicitud. El panel «Precios» manda:
    en un aseo abierto el valor se guarda como precio del departamento y se
    aplica a todos sus aseos abiertos y a las reservas futuras. En un aseo ya
    finalizado solo corrige el precio de ese aseo (registro histórico)."""
    if price is None or int(price) <= 0:
        raise AseoError("Ingresa un precio mayor que cero.")
    price = int(price)
    ensure_prices_keys(conn)
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] == "cancelada":
            raise AseoError("El aseo está cancelado.")
        if req["status"] in OPEN_REQUEST:
            _upsert_department_price(conn, req["department_id"], price, "admin")
            current = _row(conn.execute("SELECT price FROM cleaning_requests WHERE id=%s",
                                        (req["id"],)))
            if current["price"] != price:
                raise AseoError("Este aseo ya tiene dinero distribuido: ajusta primero la "
                                "distribución del ingreso.")
            return
        conn.execute(
            "UPDATE cleaning_requests SET price=%s, price_source='manual' WHERE id=%s",
            (price, req["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "precio_actualizado",
               {"antes": req["price"], "ahora": price, "origen": "manual"}, "admin")


def set_request_date(conn, request_id, service_date):
    """Fija la fecha del aseo o, con None, vuelve a la fecha de llegada de la reserva."""
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] not in OPEN_REQUEST:
            raise AseoError("Solo se cambia la fecha de un aseo abierto.")
        manual = service_date is not None
        if not manual:
            row = _row(conn.execute(
                "SELECT left(check_in, 10)::date AS d FROM reservations WHERE id=%s",
                (req["origin_reservation_id"],),
            ))
            if not row:
                raise AseoError("La reserva original ya no existe; fija la fecha a mano.")
            service_date = row["d"]
        conn.execute(
            """
            UPDATE cleaning_requests
            SET service_date=%s, service_date_manual=%s,
                schedule_changed_at=CASE WHEN service_date <> %s THEN NOW() ELSE schedule_changed_at END
            WHERE id=%s
            """,
            (service_date, manual, service_date, req["id"]),
        )
        if _as_date(service_date) != _as_date(req["service_date"]):
            _audit(conn, "cleaning_request", req["id"], "fecha_cambiada",
                   {"antes": req["service_date"], "ahora": service_date,
                    "manual": manual}, "admin")


def set_request_slots(conn, request_id, slots):
    slots = int(slots)
    if slots not in (1, 2):
        raise AseoError("Un aseo puede tener uno o dos cupos.")
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] not in OPEN_REQUEST:
            raise AseoError("Solo se cambian los cupos de un aseo abierto o en proceso.")
        if slots == req["slots"]:
            return
        busy = _row(conn.execute(
            """
            SELECT COUNT(*) AS n FROM cleaning_assignments
            WHERE request_id=%s AND status='aprobada' AND slot_number > %s
            """,
            (req["id"], slots),
        ))["n"]
        if busy:
            raise AseoError(
                "El segundo cupo está ocupado. Cancela primero a esa trabajadora."
            )
        conn.execute("UPDATE cleaning_requests SET slots=%s WHERE id=%s", (slots, req["id"]))
        _audit(conn, "cleaning_request", req["id"],
               "segundo_cupo_habilitado" if slots == 2 else "segundo_cupo_retirado",
               {"cupos": slots}, "admin")
        _close_if_full(conn, req["id"])


def cancel_request(conn, request_id, reason):
    reason = str(reason or "").strip() or "Cancelada por la administración"
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] != "abierta":
            raise AseoError("Solo se puede cancelar un aseo que no ha comenzado.")
        conn.execute(
            """
            UPDATE cleaning_requests
            SET status='cancelada', cancelled_at=NOW(), cancel_reason=%s,
                cancelled_by_reservation=FALSE
            WHERE id=%s
            """,
            (reason, req["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "cancelada", {"motivo": reason}, "admin")


def reopen_request(conn, request_id):
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] != "cancelada":
            raise AseoError("La solicitud no está cancelada.")
        if req["reservation_id"] is not None:
            res = _row(conn.execute(
                "SELECT status FROM reservations WHERE id=%s", (req["reservation_id"],)
            ))
            if res and res["status"] == "Cancelada":
                raise AseoError("La reserva sigue cancelada. Reactívala primero.")
        conn.execute(
            """
            UPDATE cleaning_requests
            SET status='abierta', cancelled_at=NULL, cancel_reason='',
                cancelled_by_reservation=FALSE
            WHERE id=%s
            """,
            (req["id"],),
        )
        _audit(conn, "cleaning_request", req["id"], "reabierta", {}, "admin")


# =========================================================
# DECISIONES DE LA ADMINISTRACIÓN SOBRE LOS CUPOS
# =========================================================

def _lock_assignment(conn, assignment_id):
    a = _row(conn.execute(
        "SELECT * FROM cleaning_assignments WHERE id=%s",
        (int(assignment_id),),
    ))
    if not a:
        raise AseoError("La postulación no existe.")
    # Siempre se bloquea primero la solicitud y después la asignación, en el
    # mismo orden que al tomar un cupo, para no provocar bloqueos cruzados.
    req = _lock_request(conn, a["request_id"])
    a = _row(conn.execute(
        "SELECT * FROM cleaning_assignments WHERE id=%s FOR UPDATE",
        (int(assignment_id),),
    ))
    return a, req


def _approved_slots(conn, request_id):
    return {r["slot_number"] for r in _rows(conn.execute(
        "SELECT slot_number FROM cleaning_assignments WHERE request_id=%s AND status='aprobada'",
        (int(request_id),),
    ))}


def _close_if_full(conn, request_id):
    """Con todos los cupos asignados, cierra las postulaciones que quedaron."""
    slots = _row(conn.execute(
        "SELECT slots FROM cleaning_requests WHERE id=%s", (int(request_id),)
    ))["slots"]
    if len(_approved_slots(conn, request_id)) < int(slots):
        return
    closed = _rows(conn.execute(
        """
        UPDATE cleaning_assignments
        SET status='cancelada', cancelled_at=NOW(), cancel_reason=%s
        WHERE request_id=%s AND status='pendiente'
        RETURNING id, worker_id
        """,
        (ASSIGNED_TO_OTHER, int(request_id)),
    ))
    for item in closed:
        _audit(conn, "cleaning_request", int(request_id), "postulacion_cancelada",
               {"asignacion": item["id"], "trabajadora": item["worker_id"],
                "motivo": ASSIGNED_TO_OTHER}, "sistema")


def approve_assignment(conn, assignment_id, note=""):
    """Asigna el aseo: recién aquí se ocupa el cupo y deja de estar disponible."""
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["status"] != "pendiente":
            raise AseoError("Esta postulación ya fue revisada.")
        if req["status"] not in OPEN_REQUEST:
            raise AseoError("El aseo ya no está abierto.")
        worker = _row(conn.execute(
            "SELECT active FROM cleaning_workers WHERE id=%s", (a["worker_id"],)
        ))
        if not worker or not worker["active"]:
            raise AseoError("La cuenta de la trabajadora está desactivada.")
        used = _approved_slots(conn, req["id"])
        free = [s for s in range(1, int(req["slots"]) + 1) if s not in used]
        if not free:
            raise AseoError("Este aseo ya no tiene cupos disponibles.")
        conn.execute(
            """
            UPDATE cleaning_assignments
            SET status='aprobada', slot_number=%s, decided_at=NOW(), decision_note=%s
            WHERE id=%s
            """,
            (free[0], str(note or "").strip(), a["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "postulacion_aprobada",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "cupo": free[0], "nota": str(note or "").strip()}, "admin")
        _close_if_full(conn, req["id"])


def reject_assignment(conn, assignment_id, note=""):
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["status"] != "pendiente":
            raise AseoError("Esta postulación ya fue revisada.")
        conn.execute(
            """
            UPDATE cleaning_assignments
            SET status='rechazada', decided_at=NOW(), decision_note=%s
            WHERE id=%s
            """,
            (str(note or "").strip(), a["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "postulacion_rechazada",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "cupo": a["slot_number"], "nota": str(note or "").strip()}, "admin")


def cancel_assignment(conn, assignment_id, reason):
    """Anula una asignación aprobada y libera el cupo, sin borrar registros."""
    reason = str(reason or "").strip()
    if not reason:
        raise AseoError("Indica el motivo de la cancelación.")
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["status"] != "aprobada":
            raise AseoError("Solo se cancelan asignaciones aprobadas.")
        if a["finished_at"]:
            raise AseoError("La trabajadora ya finalizó este aseo; no se puede cancelar.")
        earning = _row(conn.execute(
            "SELECT id, amount, payment_id FROM cleaning_earnings WHERE assignment_id=%s",
            (a["id"],),
        ))
        if earning and earning["payment_id"]:
            raise AseoError("La asignación tiene un pago registrado; anula el pago primero.")
        if earning:
            conn.execute("DELETE FROM cleaning_earnings WHERE id=%s", (earning["id"],))
        conn.execute(
            """
            UPDATE cleaning_assignments
            SET status='cancelada', cancelled_at=NOW(), cancel_reason=%s
            WHERE id=%s
            """,
            (reason, a["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "asignacion_cancelada",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "cupo": a["slot_number"], "motivo": reason,
                "monto_retirado": earning["amount"] if earning else None}, "admin")
        _refresh_progress(conn, req["id"])


def _refresh_progress(conn, request_id):
    """Recalcula en proceso/finalizada según las asignaciones aprobadas."""
    req = _row(conn.execute(
        "SELECT * FROM cleaning_requests WHERE id=%s", (int(request_id),)
    ))
    if req["status"] not in OPEN_REQUEST:
        return
    stats = _row(conn.execute(
        """
        SELECT COUNT(*) AS approved,
               COUNT(*) FILTER (WHERE started_at IS NOT NULL) AS started,
               COUNT(*) FILTER (WHERE finished_at IS NOT NULL) AS finished
        FROM cleaning_assignments
        WHERE request_id=%s AND status='aprobada'
        """,
        (req["id"],),
    ))
    if stats["approved"] and stats["finished"] == stats["approved"]:
        conn.execute(
            "UPDATE cleaning_requests SET status='finalizada', finished_at=NOW() WHERE id=%s",
            (req["id"],),
        )
        released = _rows(conn.execute(
            """
            UPDATE cleaning_assignments
            SET status='cancelada', cancelled_at=NOW(), cancel_reason='El aseo finalizó'
            WHERE request_id=%s AND status='pendiente'
            RETURNING id, worker_id
            """,
            (req["id"],),
        ))
        for item in released:
            _audit(conn, "cleaning_request", req["id"], "postulacion_cancelada",
                   {"asignacion": item["id"], "trabajadora": item["worker_id"],
                    "motivo": "El aseo finalizó"}, "sistema")
        _audit(conn, "cleaning_request", req["id"], "finalizada", {}, "sistema")
        _auto_single_earning(conn, req["id"])
    elif stats["started"] and req["status"] == "abierta":
        conn.execute(
            "UPDATE cleaning_requests SET status='en_proceso', started_at=COALESCE(started_at, NOW()) WHERE id=%s",
            (req["id"],),
        )
    elif not stats["started"] and req["status"] == "en_proceso":
        conn.execute(
            "UPDATE cleaning_requests SET status='abierta' WHERE id=%s",
            (req["id"],),
        )


def _auto_single_earning(conn, request_id):
    """Servicio de una sola trabajadora: recibe el monto completo."""
    req = _row(conn.execute(
        "SELECT price FROM cleaning_requests WHERE id=%s", (int(request_id),)
    ))
    approved = _rows(conn.execute(
        """
        SELECT a.id, a.worker_id, e.id AS earning_id
        FROM cleaning_assignments a
        LEFT JOIN cleaning_earnings e ON e.assignment_id=a.id
        WHERE a.request_id=%s AND a.status='aprobada'
        """,
        (int(request_id),),
    ))
    if req["price"] is None or len(approved) != 1 or approved[0]["earning_id"]:
        return
    conn.execute(
        "INSERT INTO cleaning_earnings (assignment_id, amount, percent) VALUES (%s, %s, 100)",
        (approved[0]["id"], int(req["price"])),
    )
    _audit(conn, "cleaning_request", int(request_id), "ingreso_asignado",
           {"asignacion": approved[0]["id"], "trabajadora": approved[0]["worker_id"],
            "monto": int(req["price"]), "automatico": True}, "sistema")


# =========================================================
# ACCIONES DE LA TRABAJADORA
# =========================================================

DISMISSALS_SCHEMA = Path(__file__).resolve().parent / "migrations" / "005_cleaning_dismissals.sql"


def ensure_dismissals(conn):
    """Crea la tabla de aseos descartados si aún no existe (migración 005)."""
    row = _row(conn.execute(
        "SELECT to_regclass('public.cleaning_dismissals') IS NOT NULL AS ready"
    ))
    if row and row["ready"]:
        return
    sql = re.sub(r"^\s*(BEGIN|COMMIT);\s*$", "", DISMISSALS_SCHEMA.read_text(encoding="utf-8"),
                 flags=re.MULTILINE)
    with _transaction(conn):
        conn.execute(sql)


def available_requests(conn, worker_id, dismissed=False):
    """Aseos con cupo sin asignar, por fecha de llegada de los turistas. Con
    ``dismissed`` devuelve solo los que la trabajadora descartó (✗).

    Un aseo sigue aquí hasta que la administración aprueba a alguien;
    ``applied`` indica que ella ya postuló y espera respuesta.

    No incluye dirección ni instrucciones de acceso: se muestran solo tras la
    aprobación.
    """
    ensure_dismissals(conn)
    dismissed_filter = "EXISTS" if dismissed else "NOT EXISTS"
    return _rows(conn.execute(f"""
        SELECT cr.id, cr.origin_reservation_id, cr.condo_name, cr.department_name,
               cr.service_date, cr.price, cr.slots, cr.instructions, cr.status,
               r.check_in, r.check_in_time, r.check_out_time, r.guests,
               cr.slots - (
                   SELECT COUNT(*) FROM cleaning_assignments a
                   WHERE a.request_id=cr.id AND a.status='aprobada'
               ) AS free_slots,
               EXISTS (
                   SELECT 1 FROM cleaning_assignments a
                   WHERE a.request_id=cr.id AND a.worker_id=%s AND a.status='pendiente'
               ) AS applied,
               {_STAY_DATES}
        FROM cleaning_requests cr
        LEFT JOIN reservations r ON r.id=cr.reservation_id
        WHERE cr.status IN ('abierta', 'en_proceso')
          AND cr.service_date >= {CL_TODAY}
          AND cr.slots > (
              SELECT COUNT(*) FROM cleaning_assignments a
              WHERE a.request_id=cr.id AND a.status='aprobada'
          )
          AND NOT EXISTS (
              SELECT 1 FROM cleaning_assignments a
              WHERE a.request_id=cr.id AND a.worker_id=%s
                AND a.status IN ('aprobada', 'rechazada', 'cancelada')
                AND a.cancel_reason <> %s
          )
          AND {dismissed_filter} (
              SELECT 1 FROM cleaning_dismissals d
              WHERE d.request_id=cr.id AND d.worker_id=%s
          )
        ORDER BY cr.service_date, cr.id
    """, (int(worker_id), int(worker_id), ASSIGNED_TO_OTHER, int(worker_id))))


def dismiss_request(conn, request_id, worker_id):
    """✗: oculta el aseo solo del tablero de esta trabajadora."""
    ensure_dismissals(conn)
    with _transaction(conn):
        conn.execute(
            "INSERT INTO cleaning_dismissals (worker_id, request_id) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (int(worker_id), int(request_id)),
        )


def restore_request(conn, request_id, worker_id):
    """Vuelve a mostrar un aseo descartado."""
    ensure_dismissals(conn)
    with _transaction(conn):
        conn.execute(
            "DELETE FROM cleaning_dismissals WHERE worker_id=%s AND request_id=%s",
            (int(worker_id), int(request_id)),
        )


def take_request(conn, request_id, worker_id):
    """Postula a un aseo; queda pendiente de la aprobación.

    No ocupa el cupo: el aseo sigue disponible para las demás hasta que la
    administración aprueba a alguien. La fila de la solicitud se bloquea
    (FOR UPDATE) para no cruzarse con una aprobación simultánea.
    """
    ensure_prices_keys(conn)
    ensure_dismissals(conn)
    with _transaction(conn):
        worker = _row(conn.execute(
            "SELECT active FROM cleaning_workers WHERE id=%s FOR SHARE",
            (int(worker_id),),
        ))
        if not worker or not worker["active"]:
            raise AseoError("Tu cuenta no está habilitada.")
        req = _row(conn.execute(
            f"""
            SELECT *, service_date >= {CL_TODAY} AS on_time
            FROM cleaning_requests WHERE id=%s FOR UPDATE
            """,
            (int(request_id),),
        ))
        if not req or req["status"] not in OPEN_REQUEST or not req["on_time"]:
            raise AseoError("Este aseo ya no está disponible.")
        previous = _rows(conn.execute(
            "SELECT status FROM cleaning_assignments "
            "WHERE request_id=%s AND worker_id=%s AND cancel_reason <> %s",
            (req["id"], int(worker_id), ASSIGNED_TO_OTHER),
        ))
        states = {p["status"] for p in previous}
        if states & set(ACTIVE_ASSIGNMENT):
            raise AseoError("Ya tomaste este aseo. Revísalo en Mis aseos.")
        if states & {"rechazada", "cancelada"}:
            raise AseoError("La administración ya resolvió tu participación en este aseo.")
        if len(_approved_slots(conn, req["id"])) >= int(req["slots"]):
            raise AseoError("Este aseo ya no tiene cupos disponibles.")
        assignment_id = _row(conn.execute(
            """
            INSERT INTO cleaning_assignments (request_id, worker_id, slot_number)
            VALUES (%s, %s, 1) RETURNING id, taken_at
            """,  # el cupo definitivo se asigna al aprobar
            (req["id"], int(worker_id)),
        ))["id"]
        conn.execute(
            "DELETE FROM cleaning_dismissals WHERE worker_id=%s AND request_id=%s",
            (int(worker_id), req["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "tomada",
               {"asignacion": assignment_id, "trabajadora": int(worker_id)},
               worker_actor(worker_id))
    return assignment_id


def withdraw_assignment(conn, assignment_id, worker_id):
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["worker_id"] != int(worker_id):
            raise AseoError("La postulación no existe.")
        if a["status"] != "pendiente":
            raise AseoError("Solo puedes retirar una postulación pendiente.")
        conn.execute(
            "UPDATE cleaning_assignments SET status='retirada', cancelled_at=NOW() WHERE id=%s",
            (a["id"],),
        )
        _audit(conn, "cleaning_request", req["id"], "postulacion_retirada",
               {"asignacion": a["id"], "trabajadora": a["worker_id"]},
               worker_actor(worker_id))


_MY_ASSIGNMENTS = """
    SELECT a.id AS assignment_id, a.status AS assignment_status, a.slot_number,
           a.taken_at, a.decided_at, a.decision_note, a.cancel_reason,
           a.started_at, a.finished_at, a.final_status, a.final_notes,
           cr.id AS request_id, cr.condo_name, cr.department_name,
           cr.service_date, cr.price, cr.status AS request_status,
           cr.instructions, cr.slots, cr.cancel_reason AS request_cancel_reason,
           cr.schedule_changed_at, r.check_in, r.check_in_time, r.check_out_time, r.guests,
           CASE WHEN a.status='aprobada' THEN (
               SELECT string_agg(w2.full_name, ', ' ORDER BY a2.slot_number)
               FROM cleaning_assignments a2
               JOIN cleaning_workers w2 ON w2.id=a2.worker_id
               WHERE a2.request_id=cr.id AND a2.id<>a.id AND a2.status='aprobada'
           ) END AS partners,
           e.amount AS earning_amount, e.payment_id,
           rt.score,
           (g.assignment_id IS NOT NULL) AS has_general,
           (wn.assignment_id IS NOT NULL) AS has_windows,
           (l.assignment_id IS NOT NULL) AS has_laundry,
""" + _STAY_DATES + """
    FROM cleaning_assignments a
    JOIN cleaning_requests cr ON cr.id=a.request_id
    LEFT JOIN reservations r ON r.id=cr.reservation_id
    LEFT JOIN cleaning_earnings e ON e.assignment_id=a.id
    LEFT JOIN cleaning_ratings rt ON rt.assignment_id=a.id
    LEFT JOIN cleaning_log_general g ON g.assignment_id=a.id
    LEFT JOIN cleaning_log_windows wn ON wn.assignment_id=a.id
    LEFT JOIN cleaning_log_laundry l ON l.assignment_id=a.id
"""


def my_assignments(conn, worker_id):
    """Servicios de una trabajadora (solo los suyos)."""
    return _rows(conn.execute(
        _MY_ASSIGNMENTS + f"""
        WHERE a.worker_id=%s
        ORDER BY (cr.service_date < {CL_TODAY}),
                 CASE WHEN cr.service_date >= {CL_TODAY} THEN cr.service_date END,
                 cr.service_date DESC, a.id""",
        (int(worker_id),),
    ))


def get_my_assignment(conn, assignment_id, worker_id):
    """Detalle de un servicio propio; los datos de acceso solo si está aprobado."""
    row = _row(conn.execute(
        _MY_ASSIGNMENTS + " WHERE a.id=%s AND a.worker_id=%s",
        (int(assignment_id), int(worker_id)),
    ))
    if not row:
        return None
    if row["assignment_status"] == "aprobada" and row["request_status"] != "cancelada":
        access = _row(conn.execute(
            """
            SELECT d.address, d.access_instructions
            FROM cleaning_requests cr
            JOIN departments d ON d.id=cr.department_id
            WHERE cr.id=%s
            """,
            (row["request_id"],),
        )) or {}
        row.update(access)
    return row


def _own_working_assignment(conn, assignment_id, worker_id):
    a, req = _lock_assignment(conn, assignment_id)
    if a["worker_id"] != int(worker_id):
        raise AseoError("El servicio no existe.")
    if a["status"] != "aprobada":
        raise AseoError("Solo puedes registrar trabajos de aseos aprobados.")
    if a["finished_at"]:
        raise AseoError("Ya finalizaste este aseo; el registro quedó cerrado.")
    if req["status"] not in OPEN_REQUEST:
        raise AseoError("Este aseo ya no está activo.")
    return a, req


def _mark_started(conn, a, req, worker_id):
    if a["started_at"]:
        return
    conn.execute(
        "UPDATE cleaning_assignments SET started_at=NOW() WHERE id=%s", (a["id"],)
    )
    _audit(conn, "cleaning_request", req["id"], "servicio_iniciado",
           {"asignacion": a["id"], "trabajadora": a["worker_id"]}, worker_actor(worker_id))
    _refresh_progress(conn, req["id"])


def start_service(conn, assignment_id, worker_id):
    with _transaction(conn):
        a, req = _own_working_assignment(conn, assignment_id, worker_id)
        _mark_started(conn, a, req, worker_id)


def _int_field(value, label, allow_none=False):
    if value is None or value == "":
        if allow_none:
            return None
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise AseoError(f"{label}: ingresa un número entero.") from None
    if number < 0:
        raise AseoError(f"{label}: no puede ser negativo.")
    return number


def _text(value):
    return str(value or "").strip()


def save_general_log(conn, assignment_id, worker_id, *, activities, compliance,
                     other_activities="", observations="", problems="", incidents=""):
    activities = [a for a in (activities or []) if a in GENERAL_ACTIVITIES]
    if compliance not in COMPLIANCE_OPTIONS:
        raise AseoError("Indica el estado de cumplimiento de la limpieza.")
    if compliance != "No realizado" and not activities and not _text(other_activities):
        raise AseoError("Escribe qué limpiaste.")
    with _transaction(conn):
        a, req = _own_working_assignment(conn, assignment_id, worker_id)
        _mark_started(conn, a, req, worker_id)
        conn.execute(
            """
            INSERT INTO cleaning_log_general
                (assignment_id, activities, other_activities, compliance,
                 observations, problems, incidents)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (assignment_id) DO UPDATE SET
                activities=EXCLUDED.activities,
                other_activities=EXCLUDED.other_activities,
                compliance=EXCLUDED.compliance,
                observations=EXCLUDED.observations,
                problems=EXCLUDED.problems,
                incidents=EXCLUDED.incidents
            """,
            (a["id"], activities, _text(other_activities), compliance,
             _text(observations), _text(problems), _text(incidents)),
        )
        _audit(conn, "cleaning_request", req["id"], "registro_limpieza_general",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "cumplimiento": compliance, "actividades": len(activities)},
               worker_actor(worker_id))


def save_windows_log(conn, assignment_id, worker_id, *, windows_cleaned,
                     windows_count=None, pending=False, pending_detail="",
                     problems="", observations=""):
    if windows_cleaned not in WINDOWS_OPTIONS:
        raise AseoError("Indica si se limpiaron las ventanas.")
    count = _int_field(windows_count, "Cantidad de ventanas", allow_none=True)
    if windows_cleaned != "Sí":
        count = None
    if pending and not _text(pending_detail):
        raise AseoError("Indica qué ventanas quedaron pendientes.")
    with _transaction(conn):
        a, req = _own_working_assignment(conn, assignment_id, worker_id)
        _mark_started(conn, a, req, worker_id)
        conn.execute(
            """
            INSERT INTO cleaning_log_windows
                (assignment_id, windows_cleaned, windows_count, pending,
                 pending_detail, problems, observations)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (assignment_id) DO UPDATE SET
                windows_cleaned=EXCLUDED.windows_cleaned,
                windows_count=EXCLUDED.windows_count,
                pending=EXCLUDED.pending,
                pending_detail=EXCLUDED.pending_detail,
                problems=EXCLUDED.problems,
                observations=EXCLUDED.observations
            """,
            (a["id"], windows_cleaned, count, bool(pending),
             _text(pending_detail) if pending else "", _text(problems), _text(observations)),
        )
        _audit(conn, "cleaning_request", req["id"], "registro_ventanas",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "limpiadas": windows_cleaned, "cantidad": count,
                "pendientes": bool(pending)}, worker_actor(worker_id))


LAUNDRY_COUNTS = (
    ("sheet_sets_removed", "Juegos de sábanas retirados"),
    ("sheet_sets_delivered", "Juegos de sábanas limpios entregados"),
    ("sheet_sets_to_laundry", "Juegos enviados a lavandería"),
    ("towels_removed", "Toallas retiradas"),
    ("towels_delivered", "Toallas entregadas"),
    ("towels_to_laundry", "Toallas enviadas a lavandería"),
)


def save_laundry_log(conn, assignment_id, worker_id, *, handled, sheets_removed=False,
                     sheets_washed=False, clean_sets_left=None,
                     other_textiles_to_laundry="", other_textiles="",
                     observations="", **counts):
    values = {
        key: (_int_field(counts.get(key), label) if handled else 0)
        for key, label in LAUNDRY_COUNTS
    }
    left = _int_field(clean_sets_left, "Juegos limpios que quedan", allow_none=True) if handled else None
    if handled and sheets_removed and values["sheet_sets_removed"] == 0:
        raise AseoError("Indica cuántos juegos de sábanas se retiraron.")
    with _transaction(conn):
        a, req = _own_working_assignment(conn, assignment_id, worker_id)
        _mark_started(conn, a, req, worker_id)
        conn.execute(
            """
            INSERT INTO cleaning_log_laundry
                (assignment_id, handled, sheets_removed, sheets_washed,
                 sheet_sets_removed, sheet_sets_delivered, sheet_sets_to_laundry,
                 clean_sets_left, towels_removed, towels_delivered,
                 towels_to_laundry, other_textiles_to_laundry, other_textiles,
                 observations)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (assignment_id) DO UPDATE SET
                handled=EXCLUDED.handled,
                sheets_removed=EXCLUDED.sheets_removed,
                sheets_washed=EXCLUDED.sheets_washed,
                sheet_sets_removed=EXCLUDED.sheet_sets_removed,
                sheet_sets_delivered=EXCLUDED.sheet_sets_delivered,
                sheet_sets_to_laundry=EXCLUDED.sheet_sets_to_laundry,
                clean_sets_left=EXCLUDED.clean_sets_left,
                towels_removed=EXCLUDED.towels_removed,
                towels_delivered=EXCLUDED.towels_delivered,
                towels_to_laundry=EXCLUDED.towels_to_laundry,
                other_textiles_to_laundry=EXCLUDED.other_textiles_to_laundry,
                other_textiles=EXCLUDED.other_textiles,
                observations=EXCLUDED.observations
            """,
            (a["id"], bool(handled), bool(handled and sheets_removed),
             bool(handled and sheets_washed),
             values["sheet_sets_removed"], values["sheet_sets_delivered"],
             values["sheet_sets_to_laundry"], left, values["towels_removed"],
             values["towels_delivered"], values["towels_to_laundry"],
             _text(other_textiles_to_laundry) if handled else "",
             _text(other_textiles) if handled else "", _text(observations)),
        )
        _audit(conn, "cleaning_request", req["id"], "registro_lavanderia",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "se_encargo": bool(handled), **values}, worker_actor(worker_id))


def _join(*parts):
    return " ".join(p.strip() for p in parts if p and p.strip())


def log_summary(logs):
    """Los tres registros de una trabajadora en frases cortas, para leerlos
    de un vistazo: [(sección, texto)]. Sección sin registro: «Sin registro»."""
    logs = logs or {}
    g, w, l = logs.get("general"), logs.get("windows"), logs.get("laundry")
    out = []
    if g:
        done = ", ".join(list(g["activities"] or []) + ([g["other_activities"]] if g["other_activities"] else []))
        notes = "; ".join(x for x in (g["observations"], g["problems"], g["incidents"]) if x)
        out.append(("Limpieza", _join(f"{g['compliance']}.", f"{done}." if done else "",
                                      f"Notas: {notes}." if notes else "")))
    else:
        out.append(("Limpieza", "Sin registro."))
    if w:
        text = w["windows_cleaned"] + (f", {w['windows_count']} ventanas" if w["windows_count"] else "")
        notes = "; ".join(x for x in (w["pending_detail"] if w["pending"] else "",
                                      w["problems"], w["observations"]) if x)
        out.append(("Ventanas", _join(f"{text}.", f"Notas: {notes}." if notes else "")))
    else:
        out.append(("Ventanas", "Sin registro."))
    if l and not l["handled"]:
        out.append(("Sábanas", "No le correspondió." + (f" Notas: {l['observations']}." if l["observations"] else "")))
    elif l:
        notes = "; ".join(x for x in (l["other_textiles_to_laundry"], l["other_textiles"],
                                      l["observations"]) if x)
        towels = (l["towels_removed"], l["towels_delivered"], l["towels_to_laundry"])
        out.append(("Sábanas", _join(
            f"{l['sheet_sets_removed']} juegos retirados, {l['sheet_sets_delivered']} "
            f"limpios puestos, {l['sheet_sets_to_laundry']} a lavandería.",
            (f"Toallas: {towels[0]} retiradas, {towels[1]} puestas, {towels[2]} a lavandería."
             if any(towels) else ""),
            f"Notas: {notes}." if notes else "")))
    else:
        out.append(("Sábanas", "Sin registro."))
    return out


def get_logs(conn, assignment_id):
    """Los tres registros de una asignación, cada uno por separado."""
    aid = (int(assignment_id),)
    return {
        "general": _row(conn.execute(
            "SELECT * FROM cleaning_log_general WHERE assignment_id=%s", aid)),
        "windows": _row(conn.execute(
            "SELECT * FROM cleaning_log_windows WHERE assignment_id=%s", aid)),
        "laundry": _row(conn.execute(
            "SELECT * FROM cleaning_log_laundry WHERE assignment_id=%s", aid)),
    }


def finish_service(conn, assignment_id, worker_id, final_status, final_notes=""):
    if final_status not in FINAL_STATUS_OPTIONS:
        raise AseoError("Indica el estado final del servicio.")
    with _transaction(conn):
        a, req = _own_working_assignment(conn, assignment_id, worker_id)
        logs = get_logs(conn, a["id"])
        missing = [
            label for key, label in (
                ("general", "limpieza general"), ("windows", "ventanas"),
                ("laundry", "sábanas y lavandería"),
            ) if not logs[key]
        ]
        if missing:
            raise AseoError("Antes de finalizar completa: " + ", ".join(missing) + ".")
        _mark_started(conn, a, req, worker_id)
        conn.execute(
            """
            UPDATE cleaning_assignments
            SET started_at=COALESCE(started_at, NOW()), finished_at=NOW(),
                final_status=%s, final_notes=%s
            WHERE id=%s
            """,
            (final_status, _text(final_notes), a["id"]),
        )
        _audit(conn, "cleaning_request", req["id"], "servicio_finalizado",
               {"asignacion": a["id"], "trabajadora": a["worker_id"],
                "estado_final": final_status}, worker_actor(worker_id))
        _refresh_progress(conn, req["id"])


# =========================================================
# CALIFICACIONES
# =========================================================

def save_rating(conn, assignment_id, score, observations="", positives="", improvements=""):
    try:
        score = int(score)
    except (TypeError, ValueError):
        raise AseoError("La calificación debe ser un número de 1 a 5.") from None
    if not 1 <= score <= 5:
        raise AseoError("La calificación debe ser un número de 1 a 5.")
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["status"] != "aprobada" or not a["finished_at"]:
            raise AseoError("Solo se califica a una trabajadora que finalizó su aseo.")
        before = _row(conn.execute(
            "SELECT score, observations, positives, improvements FROM cleaning_ratings WHERE assignment_id=%s",
            (a["id"],),
        ))
        conn.execute(
            """
            INSERT INTO cleaning_ratings
                (assignment_id, score, observations, positives, improvements)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (assignment_id) DO UPDATE SET
                score=EXCLUDED.score, observations=EXCLUDED.observations,
                positives=EXCLUDED.positives, improvements=EXCLUDED.improvements
            """,
            (a["id"], score, _text(observations), _text(positives), _text(improvements)),
        )
        _audit(conn, "cleaning_request", req["id"],
               "calificacion_editada" if before else "calificacion_registrada",
               {"asignacion": a["id"], "trabajadora": a["worker_id"], "nota": score,
                "anterior": before}, "admin")


def worker_ratings(conn, worker_id):
    return _rows(conn.execute("""
        SELECT rt.score, rt.observations, rt.positives, rt.improvements,
               rt.created_at, rt.updated_at,
               cr.condo_name, cr.department_name, cr.service_date, r.check_in
        FROM cleaning_ratings rt
        JOIN cleaning_assignments a ON a.id=rt.assignment_id
        JOIN cleaning_requests cr ON cr.id=a.request_id
        LEFT JOIN reservations r ON r.id=cr.reservation_id
        WHERE a.worker_id=%s
        ORDER BY cr.service_date DESC, rt.id DESC
    """, (int(worker_id),)))


# =========================================================
# DISTRIBUCIÓN DE INGRESOS Y PAGOS
# =========================================================

def set_distribution(conn, request_id, items):
    """Define cuánto recibe cada trabajadora aprobada de un servicio.

    ``items``: lista de dicts ``{"assignment_id", "amount", "percent"}``. La
    suma nunca supera el precio único del servicio (también lo verifica la
    base). Un monto ya pagado no se puede cambiar.
    """
    with _transaction(conn):
        req = _lock_request(conn, request_id)
        if req["status"] == "cancelada":
            raise AseoError("El aseo está cancelado.")
        approved = {
            r["id"]: r for r in _rows(conn.execute(
                """
                SELECT a.id, a.worker_id, e.id AS earning_id, e.amount, e.payment_id
                FROM cleaning_assignments a
                LEFT JOIN cleaning_earnings e ON e.assignment_id=a.id
                WHERE a.request_id=%s AND a.status='aprobada'
                """,
                (req["id"],),
            ))
        }
        wanted = {}
        for item in items:
            aid = int(item["assignment_id"])
            if aid not in approved:
                raise AseoError("Solo se asignan montos a trabajadoras aprobadas en este aseo.")
            percent = item.get("percent")
            wanted[aid] = (int(item["amount"]), None if percent is None else Decimal(str(percent)))
        final = {aid: (r["amount"] or 0) for aid, r in approved.items()}
        final.update({aid: amount for aid, (amount, _) in wanted.items()})
        validate_distribution(req["price"], final.values())
        for aid, (amount, _) in wanted.items():
            current = approved[aid]
            if current["payment_id"] and int(current["amount"]) != amount:
                raise AseoError("No se puede cambiar un monto que ya fue pagado.")
        # Primero las rebajas y después los aumentos: así la suma parcial
        # nunca supera el precio y el trigger de la base no se activa.
        order = sorted(wanted, key=lambda aid: wanted[aid][0] - int(approved[aid]["amount"] or 0))
        for aid in order:
            amount, percent = wanted[aid]
            conn.execute(
                """
                INSERT INTO cleaning_earnings (assignment_id, amount, percent)
                VALUES (%s, %s, %s)
                ON CONFLICT (assignment_id) DO UPDATE SET
                    amount=EXCLUDED.amount, percent=EXCLUDED.percent
                """,
                (aid, amount, percent),
            )
        _audit(conn, "cleaning_request", req["id"], "distribucion_ingresos",
               {"precio": req["price"], "montos": {
                   str(approved[aid]["worker_id"]): wanted[aid][0] for aid in wanted
               }}, "admin")


def worker_earnings(conn, worker_id):
    """Ingresos de una trabajadora: lo que le corresponde de cada aseo y los
    cobros adicionales (sábanas, ventanas) que la administradora decidió
    pagar. Los adicionales traen extra_kind; el monto del aseo, None."""
    ensure_prices_keys(conn)
    return _rows(conn.execute("""
        SELECT * FROM (
            SELECT e.id AS earning_id, NULL::BIGINT AS extra_id, NULL::TEXT AS extra_kind,
                   e.amount, e.percent, e.payment_id,
                   p.paid_on, p.method AS payment_method, p.reference AS payment_reference,
                   a.id AS assignment_id, cr.id AS request_id, cr.price,
                   cr.status AS request_status, cr.service_date, cr.condo_name,
                   cr.department_name, cr.finished_at, r.check_in
            FROM cleaning_earnings e
            JOIN cleaning_assignments a ON a.id=e.assignment_id
            JOIN cleaning_requests cr ON cr.id=a.request_id
            LEFT JOIN reservations r ON r.id=cr.reservation_id
            LEFT JOIN cleaning_worker_payments p ON p.id=e.payment_id
            WHERE a.worker_id=%s
            UNION ALL
            SELECT NULL, x.id, x.kind, x.amount, NULL, x.payment_id,
                   p.paid_on, p.method, p.reference,
                   a.id, cr.id, cr.price, cr.status, cr.service_date, cr.condo_name,
                   cr.department_name, cr.finished_at, r.check_in
            FROM cleaning_extras x
            JOIN cleaning_assignments a ON a.id=x.assignment_id
            JOIN cleaning_requests cr ON cr.id=a.request_id
            LEFT JOIN reservations r ON r.id=cr.reservation_id
            LEFT JOIN cleaning_worker_payments p ON p.id=x.payment_id
            WHERE a.worker_id=%s AND x.decision='pagar' AND x.amount > 0
        ) t
        ORDER BY service_date DESC, request_id DESC, extra_kind NULLS FIRST
    """, (int(worker_id), int(worker_id))))


def record_worker_payment(conn, worker_id, earning_ids, paid_on, method="Transferencia",
                          reference="", notes="", extra_ids=()):
    """Registra un pago a una trabajadora por montos de aseos (earning_ids)
    y por cobros adicionales marcados «pagar» (extra_ids)."""
    ids = sorted({int(i) for i in earning_ids})
    xids = sorted({int(i) for i in extra_ids})
    if not ids and not xids:
        raise AseoError("Selecciona al menos un servicio por pagar.")
    if xids:
        ensure_prices_keys(conn)
    with _transaction(conn):
        rows = _rows(conn.execute(
            """
            SELECT e.id, e.amount, e.payment_id, a.worker_id, cr.status
            FROM cleaning_earnings e
            JOIN cleaning_assignments a ON a.id=e.assignment_id
            JOIN cleaning_requests cr ON cr.id=a.request_id
            WHERE e.id = ANY(%s)
            FOR UPDATE OF e
            """,
            (ids,),
        )) if ids else []
        extras = _rows(conn.execute(
            """
            SELECT x.id, x.amount, x.payment_id, x.decision, a.worker_id, cr.status
            FROM cleaning_extras x
            JOIN cleaning_assignments a ON a.id=x.assignment_id
            JOIN cleaning_requests cr ON cr.id=a.request_id
            WHERE x.id = ANY(%s)
            FOR UPDATE OF x
            """,
            (xids,),
        )) if xids else []
        if len(rows) != len(ids) or len(extras) != len(xids):
            raise AseoError("Uno de los montos ya no existe. Actualiza la pantalla.")
        for row in rows + extras:
            if row["worker_id"] != int(worker_id):
                raise AseoError("Los montos seleccionados no son de esta trabajadora.")
            if row["payment_id"]:
                raise AseoError("Uno de los servicios ya fue pagado.")
            if row["status"] != "finalizada":
                raise AseoError("Solo se pagan servicios finalizados.")
        if any(x["decision"] != "pagar" for x in extras):
            raise AseoError("Solo se pagan los cobros adicionales que marcaste «Se paga».")
        total = sum(int(r["amount"]) for r in rows + extras)
        if total <= 0:
            raise AseoError("El total a pagar debe ser mayor que cero.")
        payment_id = _row(conn.execute(
            """
            INSERT INTO cleaning_worker_payments
                (worker_id, amount, paid_on, method, reference, notes)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (int(worker_id), total, paid_on, _text(method) or "Transferencia",
             _text(reference), _text(notes)),
        ))["id"]
        if ids:
            conn.execute(
                "UPDATE cleaning_earnings SET payment_id=%s WHERE id = ANY(%s)",
                (payment_id, ids),
            )
        if xids:
            conn.execute(
                "UPDATE cleaning_extras SET payment_id=%s WHERE id = ANY(%s)",
                (payment_id, xids),
            )
        details = {"pago": payment_id, "monto": total, "ingresos": ids}
        if xids:
            details["adicionales"] = xids
        _audit(conn, "cleaning_worker", int(worker_id), "pago_registrado", details, "admin")
    return payment_id


def void_worker_payment(conn, payment_id, reason):
    reason = _text(reason)
    if not reason:
        raise AseoError("Indica el motivo de la anulación.")
    with _transaction(conn):
        pay = _row(conn.execute(
            "SELECT * FROM cleaning_worker_payments WHERE id=%s FOR UPDATE",
            (int(payment_id),),
        ))
        if not pay:
            raise AseoError("El pago no existe.")
        if pay["voided_at"]:
            return
        ids = [r["id"] for r in _rows(conn.execute(
            "SELECT id FROM cleaning_earnings WHERE payment_id=%s", (pay["id"],)
        ))]
        conn.execute(
            "UPDATE cleaning_worker_payments SET voided_at=NOW(), void_reason=%s WHERE id=%s",
            (reason, pay["id"]),
        )
        conn.execute(
            "UPDATE cleaning_earnings SET payment_id=NULL WHERE payment_id=%s", (pay["id"],)
        )
        if _row(conn.execute("SELECT to_regclass('public.cleaning_extras') IS NOT NULL AS ok"))["ok"]:
            conn.execute(
                "UPDATE cleaning_extras SET payment_id=NULL WHERE payment_id=%s", (pay["id"],)
            )
        _audit(conn, "cleaning_worker", pay["worker_id"], "pago_anulado",
               {"pago": pay["id"], "monto": pay["amount"], "ingresos": ids,
                "motivo": reason}, "admin")


def worker_payments(conn, worker_id=None):
    ensure_prices_keys(conn)
    where = "WHERE p.worker_id=%s" if worker_id is not None else ""
    params = (int(worker_id),) if worker_id is not None else ()
    return _rows(conn.execute(f"""
        SELECT p.*, w.full_name,
               (SELECT COUNT(*) FROM cleaning_earnings e WHERE e.payment_id=p.id) AS items,
               (SELECT COUNT(*) FROM cleaning_extras x WHERE x.payment_id=p.id) AS extra_items
        FROM cleaning_worker_payments p
        JOIN cleaning_workers w ON w.id=p.worker_id
        {where}
        ORDER BY p.paid_on DESC, p.id DESC
    """, params))


def unpaid_earnings(conn):
    """Montos generados y aún sin pagar, de todas las trabajadoras (admin)."""
    return _rows(conn.execute("""
        SELECT e.id AS earning_id, e.amount, a.worker_id, w.full_name,
               cr.service_date, cr.condo_name, cr.department_name, cr.id AS request_id
        FROM cleaning_earnings e
        JOIN cleaning_assignments a ON a.id=e.assignment_id
        JOIN cleaning_workers w ON w.id=a.worker_id
        JOIN cleaning_requests cr ON cr.id=a.request_id
        WHERE e.payment_id IS NULL AND cr.status='finalizada' AND e.amount > 0
        ORDER BY w.full_name, cr.service_date
    """))


def unpaid_extras(conn):
    """Cobros adicionales marcados «Se paga» y aún sin pagar (admin)."""
    ensure_prices_keys(conn)
    return _rows(conn.execute("""
        SELECT x.id AS extra_id, x.kind, x.amount, a.worker_id, w.full_name,
               cr.service_date, cr.condo_name, cr.department_name, cr.id AS request_id
        FROM cleaning_extras x
        JOIN cleaning_assignments a ON a.id=x.assignment_id
        JOIN cleaning_workers w ON w.id=a.worker_id
        JOIN cleaning_requests cr ON cr.id=a.request_id
        WHERE x.payment_id IS NULL AND x.decision='pagar' AND x.amount > 0
          AND cr.status='finalizada'
        ORDER BY w.full_name, cr.service_date, x.kind
    """))


def extra_prices(conn):
    """Valor sugerido de sábanas y ventanas por departamento: {id: fila}."""
    ensure_prices_keys(conn)
    return {r["department_id"]: r for r in _rows(conn.execute(
        "SELECT department_id, sheets_price, windows_price FROM cleaning_extra_prices"
    ))}


def set_extra_prices(conn, department_id, sheets_price, windows_price, actor="admin"):
    """Fija el valor sugerido de sábanas y de ventanas de un departamento
    (None o 0 lo deja sin valor). No cambia ningún cobro ya definido."""
    def clean(v):
        v = int(v) if v else None
        if v is not None and v < 0:
            raise AseoError("Los valores no pueden ser negativos.")
        return v
    sheets_price, windows_price = clean(sheets_price), clean(windows_price)
    ensure_prices_keys(conn)
    with _transaction(conn):
        if not _row(conn.execute("SELECT 1 AS ok FROM departments WHERE id=%s",
                                 (int(department_id),))):
            raise AseoError("El departamento no existe.")
        old = _row(conn.execute(
            "SELECT sheets_price, windows_price FROM cleaning_extra_prices "
            "WHERE department_id=%s FOR UPDATE", (int(department_id),)))
        before = (old["sheets_price"], old["windows_price"]) if old else (None, None)
        if before == (sheets_price, windows_price):
            return False
        conn.execute("""
            INSERT INTO cleaning_extra_prices
                (department_id, sheets_price, windows_price, updated_at, updated_by)
            VALUES (%s, %s, %s, NOW(), %s)
            ON CONFLICT (department_id) DO UPDATE
               SET sheets_price=EXCLUDED.sheets_price, windows_price=EXCLUDED.windows_price,
                   updated_at=NOW(), updated_by=EXCLUDED.updated_by
        """, (int(department_id), sheets_price, windows_price, actor))
        _audit(conn, "department_price", int(department_id), "valores_adicionales_actualizados",
               {"sabanas_antes": before[0], "sabanas": sheets_price,
                "ventanas_antes": before[1], "ventanas": windows_price}, actor)
    return True


def request_extras(conn, request_id):
    """Cobros adicionales de cada trabajadora aprobada de un aseo:
    {assignment_id: {kind: fila}}. Si aún no se definió, la fila trae el
    valor sugerido del departamento y decision 'pendiente' sin id."""
    ensure_prices_keys(conn)
    req = _row(conn.execute(
        "SELECT department_id FROM cleaning_requests WHERE id=%s", (int(request_id),)))
    if not req:
        return {}
    suggested = extra_prices(conn).get(req["department_id"]) or {}
    defaults = {"sabanas": suggested.get("sheets_price"),
                "ventanas": suggested.get("windows_price")}
    saved = _rows(conn.execute("""
        SELECT x.* FROM cleaning_extras x
        JOIN cleaning_assignments a ON a.id=x.assignment_id
        WHERE a.request_id=%s
    """, (int(request_id),)))
    approved = _rows(conn.execute(
        "SELECT id FROM cleaning_assignments WHERE request_id=%s AND status='aprobada' ORDER BY slot_number, id",
        (int(request_id),)))
    out = {}
    for a in approved:
        out[a["id"]] = {
            kind: {"id": None, "assignment_id": a["id"], "kind": kind,
                   "amount": defaults[kind], "decision": "pendiente", "note": "",
                   "payment_id": None, "decided_at": None, "suggested": defaults[kind]}
            for kind in EXTRA_KINDS
        }
    for x in saved:
        if x["assignment_id"] in out:
            x["suggested"] = defaults[x["kind"]]
            out[x["assignment_id"]][x["kind"]] = x
    return out


def set_extra(conn, assignment_id, kind, amount, decision, note=""):
    """La administradora define un cobro adicional (sábanas o ventanas) de
    una trabajadora en un aseo finalizado y decide si se paga."""
    if kind not in EXTRA_KINDS:
        raise AseoError("Tipo de cobro adicional no válido.")
    if decision not in EXTRA_DECISIONS:
        raise AseoError("Elige si se paga o no.")
    amount = int(amount or 0)
    if amount < 0:
        raise AseoError("El monto no puede ser negativo.")
    if decision == "pagar" and amount <= 0:
        raise AseoError(f"Indica el monto de {EXTRA_KINDS[kind].lower()} para pagarlo.")
    ensure_prices_keys(conn)
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["status"] != "aprobada":
            raise AseoError("Solo se definen cobros para trabajadoras aprobadas.")
        if req["status"] != "finalizada":
            raise AseoError("Los cobros adicionales se definen cuando el aseo está finalizado.")
        old = _row(conn.execute(
            "SELECT * FROM cleaning_extras WHERE assignment_id=%s AND kind=%s FOR UPDATE",
            (int(assignment_id), kind)))
        if old and old["payment_id"]:
            raise AseoError("Ese cobro ya fue pagado; anula el pago para cambiarlo.")
        if old and (old["amount"], old["decision"], old["note"]) == (amount, decision, _text(note)):
            return False
        conn.execute("""
            INSERT INTO cleaning_extras (assignment_id, kind, amount, decision, note, decided_at)
            VALUES (%s, %s, %s, %s, %s, CASE WHEN %s <> 'pendiente' THEN NOW() END)
            ON CONFLICT (assignment_id, kind) DO UPDATE
               SET amount=EXCLUDED.amount, decision=EXCLUDED.decision, note=EXCLUDED.note,
                   decided_at=EXCLUDED.decided_at
        """, (int(assignment_id), kind, amount, decision, _text(note), decision))
        _audit(conn, "cleaning_request", req["id"], "cobro_adicional", {
            "asignacion": int(assignment_id), "trabajadora": a["worker_id"],
            "tipo": kind, "monto": amount, "decision": decision,
            "antes": ({"monto": old["amount"], "decision": old["decision"]} if old else None),
        }, "admin")
    return True


def worker_history(conn, worker_id):
    """Eventos de la cuenta (creación, cambios, pagos)."""
    return _rows(conn.execute("""
        SELECT action, details, actor, created_at FROM audit_log
        WHERE entity='cleaning_worker' AND entity_id=%s
        ORDER BY created_at DESC, id DESC
    """, (int(worker_id),)))


# =========================================================
# VALOR DEL ASEO POR DEPARTAMENTO Y LLAVES (migración 006)
# =========================================================

PRICES_KEYS_SCHEMA = Path(__file__).resolve().parent / "migrations" / "006_cleaning_prices_keys.sql"

KEY_HOLDERS = {
    "administracion": "Administración",
    "conserjeria": "Conserjería",
    "trabajadora": "Trabajadora de aseo",
    "propietario": "Propietario",
    "huesped": "Huésped",
    "otro": "Otro",
}
# Dónde puede dejar las llaves una trabajadora al entregarlas.
KEY_RETURN_PLACES = ("administracion", "conserjeria", "propietario", "huesped", "otro")


PANEL_PRICES_SCHEMA = Path(__file__).resolve().parent / "migrations" / "007_prices_panel_rules.sql"
PROTECTION_SCHEMA = Path(__file__).resolve().parent / "migrations" / "008_data_protection.sql"
FREE_CANCELLED_SCHEMA = (Path(__file__).resolve().parent / "migrations"
                         / "009_cancelled_reservations_free_dates.sql")
EXTRAS_SCHEMA = Path(__file__).resolve().parent / "migrations" / "010_cleaning_extras.sql"
APPLICATIONS_SCHEMA = Path(__file__).resolve().parent / "migrations" / "012_applications_keep_request_available.sql"
BEFORE_ARRIVAL_SCHEMA = Path(__file__).resolve().parent / "migrations" / "013_cleaning_before_arrival.sql"

# Cobros adicionales de un aseo finalizado (migración 010).
EXTRA_KINDS = {"sabanas": "Sábanas", "ventanas": "Ventanas"}
EXTRA_DECISIONS = {"pendiente": "Por decidir", "pagar": "Se paga", "no_pagar": "No se paga"}

# Confirmación de borrado (migración 008): solo una acción que la
# administradora confirma en el panel la envía, dentro de su transacción.
CONFIRM_DELETE_SQL = "SELECT set_config('arriendos.borrado_confirmado', 'si', true)"


def _apply_sql_file(conn, path):
    sql = re.sub(r"^\s*(BEGIN|COMMIT);\s*$", "", path.read_text(encoding="utf-8"),
                 flags=re.MULTILINE)
    with _transaction(conn):
        conn.execute(sql)


def ensure_prices_keys(conn):
    """Crea las tablas de valor por departamento y de llaves si faltan
    (migración 006), deja el panel «Precios» como única fuente del precio
    (migración 007) activa la protección contra borrados (migración 008), hace que las
    reservas canceladas liberen sus fechas (migración 009), crea los cobros
    adicionales de sábanas y ventanas (migración 010), hace que una
    postulación pendiente no ocupe el cupo (migración 012) y fecha cada aseo
    en la llegada de los turistas (migración 013).
    Cada paso se aplica una sola vez."""
    row = _row(conn.execute("""
        SELECT to_regclass('public.cleaning_department_prices') IS NOT NULL
           AND to_regclass('public.department_keys') IS NOT NULL AS ready
    """))
    if not (row and row["ready"]):
        _apply_sql_file(conn, PRICES_KEYS_SCHEMA)
    row = _row(conn.execute("""
        SELECT COALESCE(bool_or(position('owner_liquidations' in p.prosrc) > 0), FALSE) AS old_rule
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='cleaning_price_for'
    """))
    if row and row["old_rule"]:
        _apply_sql_file(conn, PANEL_PRICES_SCHEMA)
    row = _row(conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='trg_protect_audit') AS ready"
    ))
    if not (row and row["ready"]):
        _apply_sql_file(conn, PROTECTION_SCHEMA)
    # Migración 009: la regla anti-cruce de reservas no debe contar las
    # canceladas. Solo se aplica si la regla existe y aún las cuenta.
    row = _row(conn.execute("""
        SELECT position('Cancelada' in pg_get_constraintdef(c.oid)) = 0 AS counts_cancelled
        FROM pg_constraint c
        WHERE c.conrelid = 'public.reservations'::regclass
          AND c.conname = 'reservations_no_overlap'
    """))
    if row and row["counts_cancelled"]:
        _apply_sql_file(conn, FREE_CANCELLED_SCHEMA)
    row = _row(conn.execute(
        "SELECT to_regclass('public.cleaning_extras') IS NOT NULL AS ready"
    ))
    if not (row and row["ready"]):
        _apply_sql_file(conn, EXTRAS_SCHEMA)
    row = _row(conn.execute("""
        SELECT position('pendiente' in pg_get_indexdef(
            to_regclass('public.cleaning_assignments_active_slot_key'))) > 0 AS old_rule
    """))
    if row and row["old_rule"]:
        _apply_sql_file(conn, APPLICATIONS_SCHEMA)
    row = _row(conn.execute("""
        SELECT COALESCE(bool_or(position('v_res.check_out' in p.prosrc) > 0), FALSE) AS old_rule
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='cleaning_sync_reservation'
    """))
    if row and row["old_rule"]:
        _apply_sql_file(conn, BEFORE_ARRIVAL_SCHEMA)


def department_prices(conn):
    """Departamentos activos con el valor de su aseo (None = sin definir)."""
    ensure_prices_keys(conn)
    return _rows(conn.execute("""
        SELECT d.id AS department_id, d.condo, d.name, dp.price, dp.updated_at,
               (SELECT COUNT(*) FROM cleaning_requests cr
                 WHERE cr.department_id=d.id AND cr.status IN ('abierta', 'en_proceso')
                   AND cr.price IS NULL) AS open_without_price
        FROM departments d
        LEFT JOIN cleaning_department_prices dp ON dp.department_id=d.id
        WHERE COALESCE(d.active, 1) = 1
        ORDER BY d.condo, d.name, d.id
    """))


def _refresh_department_requests(conn, department_id):
    """Deja los aseos abiertos del departamento con el valor del panel
    «Precios» (salvo los que ya tienen dinero distribuido). Devuelve cuántos
    cambiaron. Debe llamarse dentro de una transacción."""
    rows = _rows(conn.execute("""
        SELECT cr.id, cr.price, cr.price_source, cp.price AS new_price, cp.source AS new_source
        FROM cleaning_requests cr
        CROSS JOIN LATERAL public.cleaning_price_for(cr.origin_reservation_id, cr.department_id) cp
        WHERE cr.department_id=%s AND cr.status IN ('abierta', 'en_proceso')
          AND NOT EXISTS (
              SELECT 1 FROM cleaning_earnings e
              JOIN cleaning_assignments a ON a.id=e.assignment_id
              WHERE a.request_id=cr.id
          )
        FOR UPDATE OF cr
    """, (int(department_id),)))
    changed = 0
    for r in rows:
        if r["new_price"] == r["price"] and r["new_source"] == r["price_source"]:
            continue
        conn.execute("UPDATE cleaning_requests SET price=%s, price_source=%s WHERE id=%s",
                     (r["new_price"], r["new_source"], r["id"]))
        _audit(conn, "cleaning_request", r["id"], "precio_actualizado",
               {"antes": r["price"], "ahora": r["new_price"], "origen": r["new_source"]}, "sistema")
        changed += 1
    return changed


def _upsert_department_price(conn, department_id, price, actor):
    old = _row(conn.execute(
        "SELECT price FROM cleaning_department_prices WHERE department_id=%s FOR UPDATE",
        (int(department_id),),
    ))
    old_price = old["price"] if old else None
    if price is None:
        conn.execute(CONFIRM_DELETE_SQL)
        conn.execute("DELETE FROM cleaning_department_prices WHERE department_id=%s",
                     (int(department_id),))
    else:
        conn.execute("""
            INSERT INTO cleaning_department_prices (department_id, price, updated_at, updated_by)
            VALUES (%s, %s, NOW(), %s)
            ON CONFLICT (department_id) DO UPDATE
               SET price=EXCLUDED.price, updated_at=NOW(), updated_by=EXCLUDED.updated_by
        """, (int(department_id), int(price), actor))
    if old_price != price:
        _audit(conn, "department_price", int(department_id), "valor_aseo_actualizado",
               {"antes": old_price, "ahora": price}, actor)
    return _refresh_department_requests(conn, department_id)


def set_department_price(conn, department_id, price, actor="admin"):
    """Fija el valor del aseo de un departamento (None o 0 lo quita). Las
    reservas futuras lo toman solas y todos sus aseos abiertos pasan a ese
    valor. Devuelve cuántas solicitudes cambiaron."""
    price = int(price) if price else None
    if price is not None and price < 0:
        raise AseoError("El valor del aseo no puede ser negativo.")
    ensure_prices_keys(conn)
    with _transaction(conn):
        exists = _row(conn.execute("SELECT 1 AS ok FROM departments WHERE id=%s",
                                   (int(department_id),)))
        if not exists:
            raise AseoError("El departamento no existe.")
        return _upsert_department_price(conn, department_id, price, actor)


# ---------------- Llaves

def _key_row(conn, department_id, lock=False):
    return _row(conn.execute(
        "SELECT * FROM department_keys WHERE department_id=%s" + (" FOR UPDATE" if lock else ""),
        (int(department_id),),
    ))


def _write_keys(conn, department_id, holder, worker_id, note, actor):
    if holder not in KEY_HOLDERS:
        raise AseoError("Elige quién tiene las llaves.")
    if holder == "trabajadora" and not worker_id:
        raise AseoError("Elige la trabajadora que tiene las llaves.")
    if holder != "trabajadora":
        worker_id = None
    note = (note or "").strip()[:300]
    old = _key_row(conn, department_id, lock=True)
    conn.execute("""
        INSERT INTO department_keys (department_id, holder, worker_id, note, updated_at, updated_by)
        VALUES (%s, %s, %s, %s, NOW(), %s)
        ON CONFLICT (department_id) DO UPDATE
           SET holder=EXCLUDED.holder, worker_id=EXCLUDED.worker_id, note=EXCLUDED.note,
               updated_at=NOW(), updated_by=EXCLUDED.updated_by
    """, (int(department_id), holder, int(worker_id) if worker_id else None, note, actor))
    _audit(conn, "department_keys", int(department_id), "llaves_actualizadas", {
        "antes": old["holder"] if old else None,
        "antes_trabajadora": old["worker_id"] if old else None,
        "ahora": holder, "trabajadora": int(worker_id) if worker_id else None, "nota": note,
    }, actor)


def set_department_keys(conn, department_id, holder, worker_id=None, note="", actor="admin"):
    """La administración registra quién tiene las llaves de un departamento."""
    ensure_prices_keys(conn)
    with _transaction(conn):
        if not _row(conn.execute("SELECT 1 AS ok FROM departments WHERE id=%s",
                                 (int(department_id),))):
            raise AseoError("El departamento no existe.")
        if worker_id and not _row(conn.execute(
                "SELECT 1 AS ok FROM cleaning_workers WHERE id=%s", (int(worker_id),))):
            raise AseoError("La trabajadora no existe.")
        _write_keys(conn, department_id, holder, worker_id, note, actor)


def department_keys_list(conn):
    """Llaves de cada departamento activo (uso de la administración)."""
    ensure_prices_keys(conn)
    return _rows(conn.execute("""
        SELECT d.id AS department_id, d.condo, d.name,
               COALESCE(k.holder, 'administracion') AS holder, k.worker_id,
               w.full_name AS worker_name, COALESCE(k.note, '') AS note,
               k.updated_at, k.updated_by, (k.department_id IS NOT NULL) AS registered
        FROM departments d
        LEFT JOIN department_keys k ON k.department_id=d.id
        LEFT JOIN cleaning_workers w ON w.id=k.worker_id
        WHERE COALESCE(d.active, 1) = 1
        ORDER BY d.condo, d.name, d.id
    """))


def key_history(conn, department_id):
    return _rows(conn.execute("""
        SELECT action, details, actor, created_at FROM audit_log
        WHERE entity='department_keys' AND entity_id=%s
        ORDER BY created_at DESC, id DESC
    """, (int(department_id),)))


def keys_for_assignment(conn, assignment_id, worker_id):
    """Estado de las llaves del departamento de un servicio propio, visto por
    la trabajadora: 'mias', 'otra' (otra trabajadora) o el lugar."""
    ensure_prices_keys(conn)
    row = _row(conn.execute("""
        SELECT cr.department_id, COALESCE(k.holder, 'administracion') AS holder,
               k.worker_id, w.full_name AS worker_name, COALESCE(k.note, '') AS note,
               k.updated_at
        FROM cleaning_assignments a
        JOIN cleaning_requests cr ON cr.id=a.request_id
        LEFT JOIN department_keys k ON k.department_id=cr.department_id
        LEFT JOIN cleaning_workers w ON w.id=k.worker_id
        WHERE a.id=%s AND a.worker_id=%s
    """, (int(assignment_id), int(worker_id))))
    if not row:
        return None
    row["mine"] = row["holder"] == "trabajadora" and row["worker_id"] == int(worker_id)
    if row["holder"] == "trabajadora" and not row["mine"]:
        row["worker_name"] = (row["worker_name"] or "otra trabajadora").split()[0]
    return row


def worker_receive_keys(conn, assignment_id, worker_id, note=""):
    """La trabajadora registra que recibió las llaves del departamento de un
    aseo aprobado suyo."""
    ensure_prices_keys(conn)
    with _transaction(conn):
        a, req = _lock_assignment(conn, assignment_id)
        if a["worker_id"] != int(worker_id):
            raise AseoError("El servicio no existe.")
        if a["status"] != "aprobada" or req["status"] == "cancelada":
            raise AseoError("Solo puedes registrar llaves de aseos aprobados.")
        _write_keys(conn, req["department_id"], "trabajadora", worker_id,
                    note or "Recibidas por la trabajadora", worker_actor(worker_id))


def worker_return_keys(conn, department_id, worker_id, place, note=""):
    """La trabajadora registra dónde dejó las llaves que tenía."""
    ensure_prices_keys(conn)
    if place not in KEY_RETURN_PLACES:
        raise AseoError("Elige dónde dejaste las llaves.")
    with _transaction(conn):
        k = _key_row(conn, department_id, lock=True)
        if not k or k["holder"] != "trabajadora" or k["worker_id"] != int(worker_id):
            raise AseoError("No tienes registradas las llaves de este departamento.")
        _write_keys(conn, department_id, place, None, note, worker_actor(worker_id))


def my_keys(conn, worker_id):
    """Departamentos cuyas llaves tiene registradas la trabajadora."""
    ensure_prices_keys(conn)
    return _rows(conn.execute("""
        SELECT d.id AS department_id, d.condo, d.name, k.note, k.updated_at
        FROM department_keys k
        JOIN departments d ON d.id=k.department_id
        WHERE k.holder='trabajadora' AND k.worker_id=%s
        ORDER BY d.condo, d.name
    """, (int(worker_id),)))
