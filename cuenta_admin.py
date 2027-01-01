"""Sección "Mi cuenta": comisión ganada y saldo para comparar con el banco.

También entrega los controles de pago que app.py muestra en Liquidaciones.
Toda la lógica vive en cuenta.py.
"""

from datetime import timedelta

import streamlit as st

import aseo
import cuenta
from logic import format_clp


def _run(db_connection, action, success, *args):
    """Ejecuta una acción, avisa el resultado y recarga la página."""
    try:
        with db_connection() as conn:
            action(conn, *args)
    # La clase que usa cuenta.py: si Streamlit recarga solo aseo.py al publicar,
    # aseo.AseoError pasa a ser otra clase y el aviso se vería como un error.
    except cuenta.AseoError as exc:
        st.error(str(exc))
        return
    st.toast(success)
    st.rerun()


def _section(title):
    st.markdown(f'<div class="section-title">{title}</div>', unsafe_allow_html=True)


# =========================================================
# CONTROLES PARA LA SECCIÓN LIQUIDACIONES
# =========================================================

def _payment_form(key, amount, note=""):
    """Formulario de pago; devuelve (fecha, medio, referencia) al confirmar."""
    with st.form(key, border=False):
        if note:
            st.caption(note)
        paid_on = st.date_input("Fecha del pago", value=aseo.today_cl(),
                                max_value=aseo.today_cl(), format="DD/MM/YYYY")
        method = st.selectbox("Medio", cuenta.PAYMENT_METHODS,
                              help="Solo las transferencias se descuentan del saldo de Mi cuenta.")
        reference = st.text_input("Referencia (opcional)")
        if st.form_submit_button(f"Confirmar pago de {format_clp(amount)}", type="primary",
                                 width="stretch"):
            return paid_on, method, reference
    return None


def liquidation_payment(db_connection, item, section):
    """Estado de pago de una liquidación y botón para pagarla o anularla.
    ``section`` evita claves repetidas si sale dos veces en la página."""
    lid = int(item["id"])
    suffix = f"{section}_{lid}"
    if item["status"] == "Anulada":
        st.markdown('<span class="status-pill danger">Anulada</span>', unsafe_allow_html=True)
        return
    if not item["owner_payment_id"]:
        st.markdown('<span class="status-pill warn">Pendiente de pago</span>',
                    unsafe_allow_html=True)
        with st.popover("Marcar pagada", width="stretch"):
            data = _payment_form(
                f"liq_pay_form_{suffix}", item["owner_net"],
                f"Tu comisión de {format_clp(item['commission_amount'])} pasa a estar ganada.")
            if data:
                _run(db_connection, cuenta.pay_liquidations, "Pago al propietario registrado.",
                     [lid], *data)
        return
    prior = item["method"] == cuenta.PRIOR_METHOD
    label = "Pagada antes del saldo inicial" if prior else (
        f"Pagada el {aseo.fecha_hora(item['paid_on'])} · {item['method']}")
    st.markdown(f'<span class="status-pill ok">{label}</span>', unsafe_allow_html=True)
    with st.popover("Anular pago", width="stretch"):
        if item["payment_items"] > 1:
            st.warning(f"Este pago de {format_clp(item['payment_amount'])} incluye "
                       f"{item['payment_items']} liquidaciones. Todas volverán a quedar pendientes.")
        else:
            st.caption("El pago no se borra; la liquidación vuelve a quedar pendiente.")
        with st.form(f"liq_void_form_{suffix}", border=False):
            reason = st.text_input("Motivo (obligatorio)", key=f"liq_void_reason_{suffix}",
                                   placeholder="Ej.: me equivoqué de liquidación")
            confirmed = st.form_submit_button("Confirmar anulación", type="primary",
                                              key=f"liq_void_{suffix}", width="stretch")
        if confirmed:
            _run(db_connection, cuenta.void_owner_payment, "Pago anulado.",
                 item["owner_payment_id"], reason)


def statement_payment(db_connection, statement_id):
    """Botón para pagar lo que falta de un estado de cuenta mensual."""
    with db_connection() as conn:
        pending = cuenta.statement_pending(conn, statement_id)
    with st.popover("Marcar pagada", width="stretch"):
        note = (f"Una transferencia por lo que falta. Liquidaciones pendientes: {pending['count']}."
                if pending["count"] else
                "Todas sus liquidaciones ya están pagadas: no se descontará nada más.")
        data = _payment_form(f"stmt_pay_form_{statement_id}", pending["amount"], note)
        if data:
            _run(db_connection, cuenta.pay_statement, "Estado de cuenta pagado.",
                 int(statement_id), *data)


def previously_paid(db_connection):
    """Marca de una vez las liquidaciones pagadas antes del saldo inicial."""
    with db_connection() as conn:
        opening = cuenta.get_opening(conn)
        rows = cuenta.previously_paid_candidates(conn, opening) if opening else []
    if not rows:
        return
    options = {int(r["id"]): r for r in rows}
    with st.expander(f"Ya estaban pagadas: revisar liquidaciones antiguas ({len(rows)})"):
        st.caption("Marca las que pagaste al propietario hasta el "
                   f"{aseo.fecha_hora(opening['opening_date'])}. No cambian el saldo, porque "
                   "ese dinero ya había salido del banco.")
        with st.form("liq_prior_form", border=False):
            chosen = st.multiselect(
                "Liquidaciones ya pagadas", list(options),
                default=[i for i, r in options.items() if r["in_paid_statement"]],
                format_func=lambda i: (
                    f"{aseo.fecha_hora(aseo._as_date(options[i]['check_in']))} · "
                    f"{options[i]['department_name']} · {options[i]['guest_name']} · "
                    f"{format_clp(options[i]['owner_net'])}"))
            everything = st.checkbox("Marcar todas las de la lista")
            if st.form_submit_button("Ya estaban pagadas", type="primary"):
                ids = list(options) if everything else chosen
                if ids:
                    _run(db_connection, cuenta.mark_previously_paid,
                         "Liquidaciones marcadas como pagadas.", ids)
                else:
                    st.error("Elige al menos una liquidación.")


# =========================================================
# MI CUENTA
# =========================================================

def render(db_connection, header, metric_grid):
    header("Mi cuenta", "Compara la plata de tus arriendos con la de tu banco.")
    with db_connection() as conn:
        opening = cuenta.get_opening(conn)
        items = cuenta.liquidations(conn)
        movements = cuenta.list_movements(conn)
        manual = cuenta.manual_movements(conn)
    summary = cuenta.commission_summary(
        items, [m for m in manual if m["kind"] == "retiro_comision"], opening)

    _section("Arriendos y banco")
    if opening:
        _balance(opening, movements, summary, metric_grid)
    else:
        st.info("Para empezar, escribe cuánto había en tu cuenta al terminar un día. "
                "Desde el día siguiente la app suma y resta sola.")
    with st.expander("Cambiar el saldo inicial" if opening else "Registrar el saldo inicial",
                     expanded=not opening):
        _opening_form(db_connection, opening)

    _section("Mi comisión")
    metric_grid([
        ("Comisión ganada", format_clp(summary["earned"])),
        ("Por ganar", format_clp(summary["upcoming"])),
        ("Retirada", format_clp(summary["withdrawn"])),
        ("Disponible en la cuenta",
         "—" if summary["available"] is None else format_clp(summary["available"])),
    ], accent=True)
    st.caption("Ganada: de liquidaciones que ya pagaste al propietario. "
               "Por ganar: de liquidaciones guardadas que aún no pagas.")
    _commission_detail(items)

    _section("Registrar otro movimiento")
    _movement_form(db_connection, summary)
    if manual:
        with st.expander(f"Anular un movimiento ({len(manual)})"):
            _void_form(db_connection, manual)


def _commission_detail(items):
    items = [i for i in items if i["status"] != "Anulada"]
    if not items:
        return
    with st.expander("Ver detalle por liquidación"):
        def month(i):
            return str(i["check_in"])[:7]
        months = sorted({month(i) for i in items}, reverse=True)
        chosen = st.selectbox(
            "Mes de llegada", ["Todos", *months], key="cuenta_month",
            format_func=lambda m: m if m == "Todos" else
            f"{aseo._MESES[int(m[5:7]) - 1].capitalize()} {m[:4]}")
        shown = [i for i in items if chosen in ("Todos", month(i))]
        st.dataframe([{
            "Llegada": aseo.fecha_hora(aseo._as_date(i["check_in"])),
            "Departamento": f"{i['condo_name']} · {i['department_name']}",
            "Huésped": i["guest_name"],
            "Arriendo": format_clp(i["gross_total"]),
            "Mi comisión": f"{format_clp(i['commission_amount'])} ({int(i['commission_percent'])}%)",
            "Al propietario": format_clp(i["owner_net"]),
            "Estado": "Ganada" if i["owner_payment_id"] else "Por ganar",
        } for i in shown], width="stretch", hide_index=True)
        st.markdown(f"**Total comisión: "
                    f"{format_clp(sum(int(i['commission_amount']) for i in shown))}**")


def _balance(opening, movements, summary, metric_grid):
    result = cuenta.account_balance(opening, movements, aseo.today_cl())
    bank = st.number_input("¿Qué saldo muestra tu banco hoy?", value=None, step=1000,
                           key="cuenta_bank", placeholder="Escribe el saldo del banco")
    diff = None if bank is None else int(bank) - result["balance"]
    label = "Diferencia"
    if diff:
        label = "Te sobra" if diff > 0 else "Te falta"
    metric_grid([
        ("Según los arriendos", format_clp(result["balance"])),
        ("En tu banco", "—" if bank is None else format_clp(bank)),
        (label, "—" if diff is None else format_clp(abs(diff))),
    ], accent=True)
    if diff is None:
        st.info("Escribe el saldo de tu banco para ver si te falta o te sobra plata.")
    elif diff == 0:
        st.success("Cuadra: no te falta ni te sobra plata.")
    elif diff > 0:
        st.warning(f"Te sobran {format_clp(diff)}: en el banco hay más de lo que debería haber "
                   "según los arriendos. Puede faltar registrar un abono u otro ingreso.")
    else:
        st.error(f"Te faltan {format_clp(-diff)}: en el banco hay menos de lo que debería haber "
                 "según los arriendos. Si no falta registrar un pago, un gasto o un retiro, "
                 "es plata que debes reponer en la cuenta.")
    st.caption(f"Según los arriendos: parte de {format_clp(opening['amount'])} al terminar el "
               f"{aseo.fecha_hora(opening['opening_date'])}, suma lo que entró y resta lo que "
               f"salió. Incluye {format_clp(summary['available'])} de tu comisión sin retirar. "
               "Las liquidaciones pendientes de pago a propietarios suman "
               f"{format_clp(summary['owed'])}.".replace("$", r"\$"))  # evita el modo fórmula
    if result["rows"]:
        st.dataframe([{
            "Fecha": aseo.fecha_hora(m["moved_on"]),
            "Movimiento": cuenta.SOURCE_LABELS[m["source"]],
            "Detalle": m["detail"],
            "Entra": format_clp(m["amount"]) if m["amount"] > 0 else "",
            "Sale": format_clp(-m["amount"]) if m["amount"] < 0 else "",
            "Saldo": format_clp(m["balance"]),
        } for m in reversed(result["rows"])], width="stretch", hide_index=True)
    else:
        st.caption("Todavía no hay movimientos después del saldo inicial.")
    if result["skipped"]:
        with st.expander(f"No contados en el saldo ({len(result['skipped'])})"):
            st.caption("Son en efectivo, con tarjeta u otro medio. Si el dinero llegó a la "
                       "cuenta, regístralo como «Otro ingreso».")
            st.dataframe([{
                "Fecha": aseo.fecha_hora(m["moved_on"]),
                "Movimiento": cuenta.SOURCE_LABELS[m["source"]],
                "Detalle": m["detail"], "Medio": m["method"],
                "Monto": format_clp(m["amount"]),
            } for m in reversed(result["skipped"])], width="stretch", hide_index=True)


def _opening_form(db_connection, opening):
    today = aseo.today_cl()
    with st.form("cuenta_opening_form", border=False):
        c1, c2, c3 = st.columns(3)
        with c1:
            day = st.date_input("Al terminar el día", value=today - timedelta(days=1),
                                max_value=today, format="DD/MM/YYYY")
        with c2:
            amount = st.number_input("Saldo en el banco", min_value=0, step=1000)
        with c3:
            commission = st.number_input(
                "De eso, mi comisión (opcional)", min_value=0, step=1000,
                help="Comisión ganada antes de esa fecha que todavía no retiras.")
        if opening:
            st.caption("El nuevo saldo inicial reemplaza al actual para el cálculo; "
                       "los movimientos no se borran.")
        if st.form_submit_button("Guardar saldo inicial", type="primary"):
            _run(db_connection, cuenta.set_opening, "Saldo inicial guardado.",
                 day, amount, commission)


def _movement_form(db_connection, summary):
    # Fuera de un form para poder avisar si el retiro supera lo disponible.
    c1, c2, c3 = st.columns(3)
    with c1:
        kind = st.selectbox("Tipo", list(cuenta.MOVEMENT_KINDS), key="cuenta_mov_kind",
                            format_func=cuenta.MOVEMENT_KINDS.get)
    with c2:
        amount = st.number_input("Monto", min_value=0, step=1000, key="cuenta_mov_amount")
    with c3:
        day = st.date_input("Fecha", value=aseo.today_cl(), max_value=aseo.today_cl(),
                            format="DD/MM/YYYY", key="cuenta_mov_date")
    detail = st.text_input("Detalle", key="cuenta_mov_detail",
                           placeholder="Ej.: compra de sábanas, lavandería, devolución")
    available = summary["available"]
    if kind == "retiro_comision" and available is not None and amount > max(available, 0):
        st.warning(f"Este retiro supera tu comisión disponible ({format_clp(available)}). "
                   "Puedes registrarlo igual.")
    st.button("Registrar movimiento", type="primary", key="cuenta_mov_btn",
              on_click=_save_movement, args=(db_connection, kind, amount, day, detail))
    message = st.session_state.pop("cuenta_mov_error", None)
    if message:
        st.error(message)


def _save_movement(db_connection, kind, amount, day, detail):
    """Callback: así puede vaciar los campos y evitar un registro repetido."""
    try:
        with db_connection() as conn:
            cuenta.add_movement(conn, kind, amount, day, detail)
    except cuenta.AseoError as exc:
        st.session_state["cuenta_mov_error"] = str(exc)
        return
    st.session_state["cuenta_mov_amount"] = 0
    st.session_state["cuenta_mov_detail"] = ""
    st.toast("Movimiento registrado.")


def _void_form(db_connection, manual):
    options = {int(m["id"]): m for m in manual}
    with st.form("cuenta_void_form", border=False):
        chosen = st.selectbox("Movimiento", list(options), format_func=lambda i: " · ".join(filter(None, (
            aseo.fecha_hora(options[i]["moved_on"]), cuenta.MOVEMENT_KINDS[options[i]["kind"]],
            options[i]["description"], format_clp(options[i]["amount"])))))
        reason = st.text_input("Motivo")
        if st.form_submit_button("Anular movimiento"):
            _run(db_connection, cuenta.void_movement, "Movimiento anulado.", chosen, reason)
