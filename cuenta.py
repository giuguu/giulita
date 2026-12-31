"""Comisión ganada, pagos a propietarios y saldo de la cuenta bancaria.

No importa Streamlit. Cada función recibe una conexión con la interfaz de
app.py y completa su propia transacción, igual que aseo.py. Los errores para
mostrar a la administradora son aseo.AseoError.
"""

from pathlib import Path

import aseo
from aseo import AseoError, _apply_sql_file, _audit, _row, _rows, _text, _transaction

SCHEMA = Path(__file__).resolve().parent / "migrations" / "011_owner_payments_account.sql"

PAYMENT_METHODS = ("Transferencia", "Efectivo", "Otro")
# Liquidaciones que ya estaban pagadas antes de llevar el saldo: nunca lo mueven.
PRIOR_METHOD = "Anterior al saldo inicial"
MOVEMENT_KINDS = {
    "retiro_comision": "Retiro de mi comisión",
    "gasto": "Otro gasto",
    "ingreso": "Otro ingreso",
}
SOURCE_LABELS = {
    "huesped": "Abono de huésped",
    "dueno": "Pago a propietario",
    "aseo": "Pago al personal de aseo",
    **MOVEMENT_KINDS,
}
# Medios que pasan por la cuenta. Los movimientos manuales cuentan siempre.
_BANK_METHODS = {
    "huesped": ("Transferencia", "Depósito"),
    "dueno": ("Transferencia",),
    "aseo": ("Transferencia",),
}


def ensure_schema(conn):
    """Aplica la migración 011 si falta."""
    if not _row(conn.execute(
        "SELECT to_regclass('public.account_openings') IS NOT NULL AS ready"
    ))["ready"]:
        _apply_sql_file(conn, SCHEMA)


# =========================================================
# CÁLCULOS (sin base de datos)
# =========================================================

def counts_in_account(movement) -> bool:
    methods = _BANK_METHODS.get(movement["source"])
    return methods is None or movement["method"] in methods


def account_balance(opening, movements, today):
    """Saldo calculado y movimientos con saldo acumulado, del más antiguo al
    más nuevo. El saldo inicial es el del término del día: solo cuentan los
    movimientos de fechas posteriores y hasta hoy. ``skipped`` son los del
    mismo período que no pasan por el banco (efectivo, tarjeta...)."""
    start = aseo._as_date(opening["opening_date"])
    balance = int(opening["amount"])
    rows, skipped = [], []
    period = [m for m in movements if start < aseo._as_date(m["moved_on"]) <= today]
    for m in sorted(period, key=lambda m: (aseo._as_date(m["moved_on"]), m["amount"] < 0,
                                           m["source"], m["id"])):
        if not counts_in_account(m):
            skipped.append(m)
            continue
        balance += int(m["amount"])
        rows.append(dict(m, balance=balance))
    return {"balance": balance, "rows": rows, "skipped": skipped}


def commission_summary(liquidations, withdrawals, opening=None):
    """Ganada: liquidaciones ya pagadas al propietario. Por ganar: guardadas
    sin pagar. Disponible: lo que sigue en la cuenta (None sin saldo inicial)."""
    result = {"earned": 0, "upcoming": 0, "owed": 0, "available": None,
              "withdrawn": sum(int(w["amount"]) for w in withdrawals)}
    start = aseo._as_date(opening["opening_date"]) if opening else None
    available = int(opening["commission_included"]) if opening else 0
    for item in liquidations:
        if item["status"] == "Anulada":
            continue
        commission = int(item["commission_amount"])
        if not item["owner_payment_id"]:
            result["upcoming"] += commission
            result["owed"] += int(item["owner_net"])
            continue
        result["earned"] += commission
        if (start and item["method"] != PRIOR_METHOD
                and aseo._as_date(item["paid_on"]) > start):
            available += commission
    if opening:
        result["available"] = available - sum(
            int(w["amount"]) for w in withdrawals if aseo._as_date(w["moved_on"]) > start)
    return result


# =========================================================
# CONSULTAS
# =========================================================

def get_opening(conn):
    return _row(conn.execute("SELECT * FROM account_openings ORDER BY id DESC LIMIT 1"))


def liquidations(conn):
    """Liquidaciones con los datos de su pago vigente, si lo tienen."""
    return _rows(conn.execute("""
        SELECT l.id, l.owner_name, l.condo_name, l.department_name, l.guest_name,
               l.check_in, l.check_out, l.gross_total, l.commission_percent,
               l.commission_amount, l.expenses_total, l.owner_net, l.status,
               l.owner_payment_id, p.paid_on, p.method, p.reference,
               p.amount AS payment_amount,
               COUNT(*) OVER (PARTITION BY l.owner_payment_id) AS payment_items
        FROM owner_liquidations l
        LEFT JOIN owner_payments p ON p.id=l.owner_payment_id
        ORDER BY l.check_in DESC, l.id DESC
    """))


def manual_movements(conn, kind=None):
    rows = _rows(conn.execute(
        "SELECT * FROM account_movements WHERE voided_at IS NULL ORDER BY moved_on DESC, id DESC"
    ))
    return [r for r in rows if kind is None or r["kind"] == kind]


def list_movements(conn):
    """Todos los movimientos vigentes, con monto negativo si son salidas."""
    return _rows(conn.execute("""
        SELECT 'huesped' AS source, p.id, p.payment_date AS moved_on, p.amount, p.method,
               CONCAT_WS(' · ', NULLIF(r.guest, ''), d.condo, d.name) AS detail
        FROM payments p
        JOIN reservations r ON r.id=p.reservation_id
        JOIN departments d ON d.id=r.department_id
        WHERE p.voided_at IS NULL
        UNION ALL
        SELECT 'dueno', p.id, p.paid_on, -p.amount, p.method,
               CONCAT_WS(' · ', NULLIF(p.owner_name, ''),
                   (SELECT STRING_AGG(l.department_name || ' (' || l.guest_name || ')', ', '
                                      ORDER BY l.check_in)
                    FROM owner_liquidations l WHERE l.owner_payment_id=p.id),
                   NULLIF(p.reference, ''))
        FROM owner_payments p
        WHERE p.voided_at IS NULL
        UNION ALL
        SELECT 'aseo', p.id, p.paid_on, -p.amount, p.method,
               CONCAT_WS(' · ', w.full_name, NULLIF(p.reference, ''))
        FROM cleaning_worker_payments p
        JOIN cleaning_workers w ON w.id=p.worker_id
        WHERE p.voided_at IS NULL
        UNION ALL
        SELECT m.kind, m.id, m.moved_on,
               CASE WHEN m.kind='ingreso' THEN m.amount ELSE -m.amount END, '', m.description
        FROM account_movements m
        WHERE m.voided_at IS NULL
    """))


# =========================================================
# PAGOS A PROPIETARIOS
# =========================================================

def _past_date(value):
    day = aseo._as_date(value)
    if day > aseo.today_cl():
        raise AseoError("La fecha no puede ser futura.")
    return day


def _lock_liquidations(conn, ids):
    ids = sorted({int(i) for i in ids})
    rows = _rows(conn.execute(
        "SELECT * FROM owner_liquidations WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (ids,)
    ))
    if not rows or len(rows) != len(ids):
        raise AseoError("Una de las liquidaciones ya no existe. Recarga la página.")
    return rows


def _insert_payment(conn, rows, paid_on, method, reference="", statement_id=None):
    if any(r["owner_payment_id"] for r in rows):
        raise AseoError("Esta liquidación ya está pagada.")
    if any(r["status"] == "Anulada" for r in rows):
        raise AseoError("No se puede pagar una liquidación anulada.")
    total = sum(int(r["owner_net"]) for r in rows)
    if method == PRIOR_METHOD:
        total = max(total, 0)
    if total < 0:
        raise AseoError("Los descuentos superan el arriendo: no hay monto que transferir.")
    names = list(dict.fromkeys(r["owner_name"].strip() for r in rows if r["owner_name"].strip()))
    payment_id = _row(conn.execute("""
        INSERT INTO owner_payments (owner_name, amount, paid_on, method, reference, statement_id)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
    """, (", ".join(names), total, paid_on, method, _text(reference), statement_id)))["id"]
    ids = [r["id"] for r in rows]
    conn.execute("UPDATE owner_liquidations SET owner_payment_id=%s WHERE id = ANY(%s)",
                 (payment_id, ids))
    _audit(conn, "owner_payment", payment_id, "pago_propietario",
           {"monto": total, "liquidaciones": ids, "medio": method}, "admin")
    return payment_id


def _method(value):
    if value not in PAYMENT_METHODS:
        raise AseoError("Elige un medio de pago válido.")
    return value


def pay_liquidations(conn, liquidation_ids, paid_on, method="Transferencia", reference=""):
    """Registra una transferencia al propietario por una o más liquidaciones."""
    with _transaction(conn):
        rows = _lock_liquidations(conn, liquidation_ids)
        return _insert_payment(conn, rows, _past_date(paid_on), _method(method), reference)


def mark_previously_paid(conn, liquidation_ids):
    """Marca liquidaciones pagadas antes del saldo inicial, sin moverlo."""
    with _transaction(conn):
        opening = get_opening(conn)
        if not opening:
            raise AseoError("Primero registra el saldo inicial en Mi cuenta.")
        rows = _lock_liquidations(conn, liquidation_ids)
        for row in rows:
            _insert_payment(conn, [row], opening["opening_date"], PRIOR_METHOD)
        return len(rows)


def previously_paid_candidates(conn, opening):
    """Pendientes con llegada hasta el saldo inicial. ``in_paid_statement``
    indica que su estado de cuenta mensual ya figuraba como pagado."""
    return _rows(conn.execute("""
        SELECT l.*, EXISTS (
            SELECT 1 FROM owner_statement_items i
            JOIN owner_statements s ON s.id=i.statement_id
            WHERE i.owner_liquidation_id=l.id AND s.status='Pagada'
        ) AS in_paid_statement
        FROM owner_liquidations l
        WHERE l.owner_payment_id IS NULL AND l.status <> 'Anulada'
          AND LEFT(l.check_in, 10)::date <= %s
        ORDER BY l.check_in, l.id
    """, (opening["opening_date"],)))


def _statement_items(conn, statement_id):
    return _rows(conn.execute("""
        SELECT i.owner_liquidation_id, i.net_total, i.commission_amount AS saved_commission,
               l.owner_payment_id, l.owner_net, l.commission_amount
        FROM owner_statement_items i
        LEFT JOIN owner_liquidations l ON l.id=i.owner_liquidation_id
        WHERE i.statement_id=%s
    """, (int(statement_id),)))


def statement_pending(conn, statement_id):
    """Cuántas liquidaciones del estado mensual faltan por pagar y su monto."""
    pending = [i for i in _statement_items(conn, statement_id) if not i["owner_payment_id"]]
    return {"count": len(pending), "amount": sum(int(i["net_total"]) for i in pending)}


def pay_statement(conn, statement_id, paid_on, method="Transferencia", reference=""):
    """Paga lo que falte de un estado mensual. Devuelve el id del pago, o None
    si todas sus liquidaciones ya estaban pagadas (no se descuenta nada)."""
    with _transaction(conn):
        day = _past_date(paid_on)
        method = _method(method)
        statement = _row(conn.execute(
            "SELECT * FROM owner_statements WHERE id=%s FOR UPDATE", (int(statement_id),)))
        if not statement:
            raise AseoError("El estado de cuenta ya no existe.")
        if statement["status"] in ("Pagada", "Anulada"):
            raise AseoError(f"El estado de cuenta ya está {statement['status'].lower()}.")
        ids = [i["owner_liquidation_id"] for i in _statement_items(conn, statement_id)]
        if not ids or None in ids:
            raise AseoError("Falta una liquidación de este estado de cuenta. Guárdalo de nuevo.")
        locked = {r["id"]: r for r in _lock_liquidations(conn, ids)}
        for item in _statement_items(conn, statement_id):
            row = locked[item["owner_liquidation_id"]]
            if not row["owner_payment_id"] and (
                int(row["owner_net"]) != int(item["net_total"])
                or int(row["commission_amount"]) != int(item["saved_commission"])
            ):
                raise AseoError("Una liquidación cambió después de guardar este estado de cuenta. "
                                "Guárdalo de nuevo y paga el nuevo.")
        pending = [r for r in locked.values() if not r["owner_payment_id"]]
        payment_id = (_insert_payment(conn, pending, day, method, reference, statement["id"])
                      if pending else None)
        conn.execute("""
            UPDATE owner_statements SET status='Pagada', paid_at=%s, payment_reference=%s
            WHERE id=%s
        """, (day, _text(reference), statement["id"]))
        return payment_id


def void_owner_payment(conn, payment_id, reason):
    """Anula el pago: sus liquidaciones y estados mensuales vuelven a quedar
    pendientes y el dinero vuelve al saldo calculado."""
    reason = _text(reason)
    if not reason:
        raise AseoError("Indica el motivo de la anulación.")
    with _transaction(conn):
        pay = _row(conn.execute(
            "SELECT * FROM owner_payments WHERE id=%s FOR UPDATE", (int(payment_id),)))
        if not pay:
            raise AseoError("El pago no existe.")
        if pay["voided_at"]:
            return
        ids = [r["id"] for r in _rows(conn.execute(
            "UPDATE owner_liquidations SET owner_payment_id=NULL "
            "WHERE owner_payment_id=%s RETURNING id", (pay["id"],)))]
        conn.execute("UPDATE owner_payments SET voided_at=NOW(), void_reason=%s WHERE id=%s",
                     (reason, pay["id"]))
        conn.execute("""
            UPDATE owner_statements SET status='Emitida', paid_at=NULL, payment_reference=''
            WHERE status='Pagada' AND id IN (
                SELECT statement_id FROM owner_statement_items
                WHERE owner_liquidation_id = ANY(%s))
        """, (ids,))
        _audit(conn, "owner_payment", pay["id"], "pago_propietario_anulado",
               {"monto": pay["amount"], "liquidaciones": ids, "motivo": reason}, "admin")


# =========================================================
# SALDO INICIAL Y MOVIMIENTOS MANUALES
# =========================================================

def set_opening(conn, opening_date, amount, commission_included=0):
    amount, commission = int(amount), int(commission_included or 0)
    if amount < 0:
        raise AseoError("El saldo inicial no puede ser negativo.")
    if not 0 <= commission <= amount:
        raise AseoError("Tu comisión incluida no puede superar el saldo inicial.")
    with _transaction(conn):
        day = _past_date(opening_date)
        opening_id = _row(conn.execute("""
            INSERT INTO account_openings (opening_date, amount, commission_included)
            VALUES (%s, %s, %s) RETURNING id
        """, (day, amount, commission)))["id"]
        _audit(conn, "account_opening", opening_id, "saldo_inicial",
               {"fecha": day, "monto": amount, "comision": commission}, "admin")
    return opening_id


def add_movement(conn, kind, amount, moved_on, description=""):
    if kind not in MOVEMENT_KINDS:
        raise AseoError("Elige un tipo de movimiento válido.")
    amount, description = int(amount or 0), _text(description)
    if amount <= 0:
        raise AseoError("El monto debe ser mayor que cero.")
    if kind != "retiro_comision" and not description:
        raise AseoError("Escribe un detalle para reconocer el movimiento.")
    with _transaction(conn):
        movement_id = _row(conn.execute("""
            INSERT INTO account_movements (kind, amount, moved_on, description)
            VALUES (%s, %s, %s, %s) RETURNING id
        """, (kind, amount, _past_date(moved_on), description)))["id"]
        _audit(conn, "account_movement", movement_id, "movimiento_registrado",
               {"tipo": kind, "monto": amount}, "admin")
    return movement_id


def void_movement(conn, movement_id, reason):
    reason = _text(reason)
    if not reason:
        raise AseoError("Indica el motivo de la anulación.")
    with _transaction(conn):
        done = _row(conn.execute("""
            UPDATE account_movements SET voided_at=NOW(), void_reason=%s
            WHERE id=%s AND voided_at IS NULL RETURNING id
        """, (reason, int(movement_id))))
        if done:
            _audit(conn, "account_movement", done["id"], "movimiento_anulado",
                   {"motivo": reason}, "admin")
