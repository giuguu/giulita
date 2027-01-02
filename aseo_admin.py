"""Sección "Aseos" del panel de administración.

app.py la llama desde su router con sus propios componentes visuales (portada
y cifras), de modo que la sección nueva usa exactamente el mismo estilo sin
modificar ninguna pantalla existente. Toda la lógica vive en aseo.py.
"""

from datetime import timedelta
from html import escape

import pandas as pd
import streamlit as st

import aseo
import aseo_pdf

STATE_REQUEST = "aseo_selected_request"
STATE_WORKER = "aseo_selected_worker"

ACTION_LABELS = {
    "creada": "Solicitud creada desde la reserva",
    "cobro_adicional": "Cobro adicional (sábanas o ventanas)",
    "valores_adicionales_actualizados": "Valores de sábanas y ventanas",
    "tomada": "Cupo tomado",
    "postulacion_aprobada": "Postulación aprobada",
    "postulacion_rechazada": "Postulación rechazada",
    "postulacion_retirada": "Postulación retirada por la trabajadora",
    "postulacion_cancelada": "Postulación cancelada",
    "asignacion_cancelada": "Asignación cancelada",
    "segundo_cupo_habilitado": "Segundo cupo habilitado",
    "segundo_cupo_retirado": "Segundo cupo retirado",
    "fecha_cambiada": "Fecha cambiada",
    "departamento_cambiado": "Departamento cambiado",
    "precio_actualizado": "Precio actualizado",
    "instrucciones_editadas": "Instrucciones editadas",
    "notas_internas_editadas": "Notas internas editadas",
    "cancelada": "Solicitud cancelada",
    "reabierta": "Solicitud reabierta",
    "aviso": "Aviso",
    "servicio_iniciado": "Servicio iniciado",
    "registro_limpieza_general": "Registro de limpieza general",
    "registro_ventanas": "Registro de ventanas",
    "registro_lavanderia": "Registro de sábanas y lavandería",
    "servicio_finalizado": "Servicio finalizado por la trabajadora",
    "finalizada": "Aseo finalizado",
    "calificacion_registrada": "Calificación registrada",
    "calificacion_editada": "Calificación modificada",
    "distribucion_ingresos": "Distribución del ingreso",
    "ingreso_asignado": "Ingreso asignado",
    "cuenta_creada": "Cuenta creada",
    "cuenta_editada": "Datos editados",
    "cuenta_activada": "Cuenta activada",
    "cuenta_desactivada": "Cuenta desactivada",
    "contrasena_restablecida": "Contraseña restablecida",
    "contrasena_cambiada": "Contraseña cambiada por la trabajadora",
    "bloqueo_temporal": "Bloqueo temporal por intentos fallidos",
    "pago_registrado": "Pago registrado",
    "pago_anulado": "Pago anulado",
    "llaves_actualizadas": "Llaves",
    "valor_aseo_actualizado": "Valor del aseo del departamento",
}


def esc(value):
    return escape("" if value is None else str(value))


def _section(title, note=""):
    note_html = f'<span class="section-note">{esc(note)}</span>' if note else ""
    st.markdown(f'<div class="section-title">{esc(title)}{note_html}</div>',
                unsafe_allow_html=True)


def _box(rows):
    body = "".join(
        f'<div class="detail-label">{esc(k)}</div><div class="detail-value">{esc(v)}</div><br>'
        for k, v in rows if v not in (None, "")
    )
    st.markdown(f'<div class="detail-box">{body[:-4] if body.endswith("<br>") else body}</div>',
                unsafe_allow_html=True)


def _card(html):
    """Dibuja una tarjeta. Se quitan las líneas vacías (un dato opcional que
    falta): Streamlit mostraría lo que sigue como código."""
    lines = (line.strip() for line in html.splitlines())
    st.markdown(" ".join(line for line in lines if line), unsafe_allow_html=True)


def _run(action, success, *args, **kwargs):
    """Ejecuta una acción con una conexión nueva y muestra el resultado."""
    try:
        with _CTX["db"]() as conn:
            result = action(conn, *args, **kwargs)
    except aseo.AseoError as exc:
        st.error(str(exc))
        return None
    st.toast(success)
    st.rerun()
    return result


_CTX = {}


def asegurar_base(db_connection):
    """Aplica al abrir el panel las migraciones automáticas del módulo de aseo
    (precios, llaves y protección contra borrados). Nunca impide usar el panel."""
    try:
        with db_connection() as conn:
            if aseo.module_ready(conn):
                aseo.ensure_prices_keys(conn)
    except Exception:  # el panel sigue funcionando; la sección Aseos lo reintenta
        pass


def render(db_connection, header, metric_grid):
    """Punto de entrada llamado por app.py."""
    _CTX.update(db=db_connection, metric_grid=metric_grid)
    header(
        "Aseos",
        "Solicitudes generadas desde las reservas, personal de aseo, registros e ingresos.",
    )
    with db_connection() as conn:
        ready = aseo.module_ready(conn)
    if not ready:
        st.warning(
            "El módulo de aseo aún no está instalado en la base de datos. Ejecuta "
            "migrations/003_cleaning_staff.sql en el editor SQL de Supabase y recarga."
        )
        return
    if "aseo_view" not in st.session_state:
        st.session_state.aseo_view = "Solicitudes"
    with db_connection() as conn:
        aseo.ensure_prices_keys(conn)
    view = st.segmented_control(
        "Vista de aseos",
        ["Solicitudes", "Trabajadoras", "Pagos al personal", "Precios", "Llaves"],
        key="aseo_view", label_visibility="collapsed",
    )
    if view == "Trabajadoras":
        _workers_view()
    elif view == "Pagos al personal":
        _payments_view()
    elif view == "Precios":
        _prices_view()
    elif view == "Llaves":
        _keys_view()
    else:
        _requests_view()


# =========================================================
# SOLICITUDES
# =========================================================

def _requests_view():
    selected = st.session_state.get(STATE_REQUEST)
    if selected:
        _request_detail(int(selected))
        return
    today = aseo.today_cl()
    with _CTX["db"]() as conn:
        try:
            aseo.sync_requests(conn, today - timedelta(days=1))
        except Exception:  # la reconciliación nunca debe impedir ver la lista
            pass
        rows = aseo.list_requests(conn)
    upcoming = [r for r in rows if aseo._as_date(r["service_date"]) >= today]
    month = [r for r in rows if r["status"] == "finalizada"
             and r["finished_at"] and r["finished_at"].date().replace(day=1) == today.replace(day=1)]
    _CTX["metric_grid"]([
        ("Disponibles", sum(aseo.matches_admin_filter(r, "Disponibles", today) for r in rows)),
        ("Por aprobar", sum(int(r["pending_count"]) for r in rows if r["status"] in aseo.OPEN_REQUEST)),
        ("En proceso", sum(r["status"] == "en_proceso" for r in rows)),
        ("Finalizados este mes", len(month)),
    ], accent=True)

    c1, c2, c3 = st.columns([2, 2, 1.2])
    with c1:
        choice = st.selectbox("Estado", aseo.ADMIN_FILTERS, key="aseo_filter")
    with c2:
        search = st.text_input("Buscar departamento, edificio o trabajadora", key="aseo_search")
    with c3:
        only_upcoming = st.toggle("Desde hoy", value=True, key="aseo_upcoming")
    base = upcoming if only_upcoming and choice not in ("Vencidas sin asignar", "Finalizadas") else rows
    base = aseo.chronological(base, today)
    needle = search.strip().casefold()
    shown = [
        r for r in base
        if aseo.matches_admin_filter(r, choice, today)
        and (not needle or needle in " ".join(
            str(r.get(k) or "") for k in ("condo_name", "department_name", "active_workers")
        ).casefold())
    ]
    st.caption(f"{len(shown)} solicitudes. Cada reserva genera una sola solicitud de aseo; "
               "se hace antes de que lleguen los turistas de esa reserva.")
    if not shown:
        if not rows:
            st.warning("No hay ninguna solicitud de aseo en la base de datos. Las solicitudes "
                       "se crean solas desde las reservas: revisa que los triggers de "
                       "migrations/003_cleaning_staff.sql estén instalados en Supabase.")
        else:
            st.info(f"No hay solicitudes para este filtro. Hay {len(rows)} solicitudes en "
                    f"total ({len(upcoming)} desde hoy). Prueba con el estado «Todas» o "
                    "apaga «Desde hoy».")
    for r in shown[:150]:
        label, css = aseo.request_state(r, today)
        dates = aseo.cleaning_dates(r)
        same_day = (' <span class="status-pill danger">Mismo día</span>'
                    if dates["same_day"] else "")
        col1, col2 = st.columns([5, 1], vertical_alignment="center")
        with col1:
            _card(
                f"""
                <div class="detail-box compact">
                    <div class="row-head">
                        <span class="row-name">{esc(r['condo_name'])} · {esc(r['department_name'])}</span>
                        <span class="status-pill {css}">{esc(label)}</span>
                    </div>
                    <div class="row-meta">
                        Aseo: <b>{esc(aseo.fecha_corta(r['service_date']))}</b>
                        {f"· {esc(dates['ready_by'])}" if dates['ready_by'] else ""}{same_day}
                    </div>
                    <div class="row-meta">
                        Libre desde: <b>{esc(dates['free_from'])}</b> ·
                        Llegan turistas: <b>{esc(dates['arrives'])}</b>
                    </div>
                    <div class="row-meta">
                        Precio <b>{esc(aseo.money(r['price']))}</b> ·
                        Cupos <b>{int(r['approved_count'])}/{int(r['slots'])}</b>
                    </div>
                    <div class="row-meta">{esc(r['active_workers'] or 'Sin trabajadoras')}
                        {f" · {int(r['pending_count'])} por aprobar" if int(r['pending_count']) else ""}</div>
                </div>
                """
            )
        with col2:
            if st.button("Gestionar", key=f"aseo_open_{r['id']}", width="stretch"):
                st.session_state[STATE_REQUEST] = int(r["id"])
                st.rerun()


def _request_detail(request_id):
    today = aseo.today_cl()
    with _CTX["db"]() as conn:
        req = aseo.get_request(conn, request_id)
        assignments = aseo.request_assignments(conn, request_id) if req else []
        history = aseo.request_history(conn, request_id) if req else []
        logs = {a["id"]: aseo.get_logs(conn, a["id"]) for a in assignments if a["status"] == "aprobada"}
        workers = {w["id"]: w["full_name"] for w in aseo.list_workers(conn)}
        extras = (aseo.request_extras(conn, request_id)
                  if req and req["status"] == "finalizada" else {})
    if st.button("← Volver a solicitudes"):
        st.session_state.pop(STATE_REQUEST, None)
        st.rerun()
    if not req:
        st.error("La solicitud no existe.")
        return
    label, css = aseo.request_state(req, today)
    st.markdown(
        f"""<div class="reservation-heading">
            <span class="reservation-heading-guest">{esc(req['condo_name'])} · {esc(req['department_name'])}</span>
            <span class="reservation-heading-place">Aseo N.º {req['id']}</span>
            <span class="status-pill {css}">{esc(label)}</span>
        </div>""",
        unsafe_allow_html=True,
    )
    if req["status"] == "cancelada":
        st.warning(f"Solicitud cancelada: {req['cancel_reason'] or 'sin detalle'}.")

    c1, c2 = st.columns(2)
    with c1:
        _box([
            ("Fecha del aseo", aseo.fecha_larga(req["service_date"]).capitalize()
             + (" (fijada a mano)" if req["service_date_manual"] else " (llegada de los turistas)")),
            ("Precio del servicio", aseo.money(req["price"])),
            ("Origen del precio", aseo.PRICE_SOURCE_LABELS.get(req["price_source"])),
            ("Cupos", f"{int(req['approved_count'])} ocupados de {req['slots']}"),
            ("Distribuido a trabajadoras", aseo.money(req["distributed"])),
        ])
    with c2:
        reservation = (
            f"N.º {req['origin_reservation_id']} · {req['guest']} · "
            f"{aseo.fecha_hora(req['check_in'])} → {aseo.fecha_hora(req['check_out'])}"
            if req.get("guest") is not None else
            f"N.º {req['origin_reservation_id']} (eliminada)"
        )
        dates = aseo.cleaning_dates(req)
        _box([
            ("Reserva asociada", reservation),
            ("Estado de la reserva", req.get("reservation_status")),
            ("Libre desde", dates["free_from"]),
            ("Llegan turistas", dates["arrives"] + (" (mismo día)" if dates["same_day"] else "")),
            ("Dirección", req.get("address")),
        ])
    if req.get("guest") is not None:
        st.button("Abrir la reserva", key=f"aseo_res_{req['id']}",
                  on_click=_open_reservation, args=(req["reservation_id"],))

    _slots_section(req, assignments)
    _applications_history(assignments)
    _settings_section(req)
    approved = [a for a in assignments if a["status"] == "aprobada"]
    if approved:
        _logs_section(approved, logs)
        _ratings_section(approved)
        _distribution_section(req, approved)
        if req["status"] == "finalizada":
            _extras_section(req, approved, extras, logs)
    _history_section(history, workers)
    _danger_section(req)


def _open_reservation(reservation_id):
    st.session_state.page = "Detalle"
    st.session_state.selected_reservation = reservation_id


def _slots_section(req, assignments):
    _section("Cupos y postulaciones")
    active = {a["slot_number"]: a for a in assignments if a["status"] == "aprobada"}
    is_open = req["status"] in aseo.OPEN_REQUEST
    # Primero los cupos; después cada postulación que espera aprobación.
    cards = [(f"Cupo {slot}", active.get(slot), slot) for slot in range(1, int(req["slots"]) + 1)]
    cards += [("Postulación", a, f"post_{a['id']}") for a in assignments
              if a["status"] == "pendiente"]
    for title, a, key in cards:
        with st.container(border=True, key=f"card_slot_{req['id']}_{key}"):
            if not a:
                st.markdown(f"**{title}** · <span class='status-pill'>Libre</span>",
                            unsafe_allow_html=True)
                st.caption("Visible para las trabajadoras en Aseos disponibles."
                           if is_open else "La solicitud no está abierta.")
                continue
            pill = "ok" if a["status"] == "aprobada" else "warn"
            st.markdown(
                f"**{title}** · {esc(a['full_name'])} (@{esc(a['username'])}) "
                f"<span class='status-pill {pill}'>{esc(aseo.ASSIGNMENT_STATUS_LABELS[a['status']])}</span>",
                unsafe_allow_html=True,
            )
            st.caption(
                f"Tomado el {aseo.fecha_hora(a['taken_at'])}"
                + (f" · Revisado el {aseo.fecha_hora(a['decided_at'])}" if a["decided_at"] else "")
                + (f" · Inició {aseo.fecha_hora(a['started_at'])}" if a["started_at"] else "")
                + (f" · Terminó {aseo.fecha_hora(a['finished_at'])}" if a["finished_at"] else "")
                + ("" if a["worker_active"] else " · Cuenta desactivada")
            )
            if a["status"] == "pendiente" and is_open:
                note = st.text_input("Observación para la trabajadora (opcional)",
                                     key=f"aseo_note_{a['id']}")
                b1, b2 = st.columns(2)
                with b1:
                    if st.button("Aprobar", key=f"aseo_ok_{a['id']}", type="primary",
                                 icon=":material/check:",
                                 width="stretch"):
                        _run(aseo.approve_assignment, "Postulación aprobada.", a["id"], note)
                with b2:
                    if st.button("Rechazar", key=f"aseo_no_{a['id']}", icon=":material/close:",
                                 width="stretch"):
                        _run(aseo.reject_assignment, "Postulación rechazada.",
                             a["id"], note)
            elif a["status"] == "aprobada" and not a["finished_at"] and is_open:
                with st.popover("Cancelar asignación"):
                    st.caption("El cupo vuelve a quedar disponible. Se conserva el registro.")
                    reason = st.text_input("Motivo", key=f"aseo_cancel_reason_{a['id']}")
                    if st.button("Confirmar cancelación", key=f"aseo_cancel_{a['id']}", type="primary"):
                        _run(aseo.cancel_assignment, "Asignación cancelada.", a["id"], reason)
    if is_open:
        if int(req["slots"]) == 1:
            if st.button("Habilitar segundo cupo", icon=":material/person_add:",
                         key=f"aseo_slot2_{req['id']}"):
                _run(aseo.set_request_slots, "Segundo cupo habilitado.", req["id"], 2)
        elif 2 not in active:
            if st.button("Quitar segundo cupo", key=f"aseo_slot1_{req['id']}"):
                _run(aseo.set_request_slots, "El aseo volvió a tener un cupo.", req["id"], 1)


def _applications_history(assignments):
    if not assignments:
        return
    with st.expander(f"Historial de postulaciones ({len(assignments)})"):
        for a in assignments:
            detail = a["decision_note"] or a["cancel_reason"]
            st.markdown(
                f"- **{esc(a['full_name'])}** · "
                + (f"cupo {a['slot_number']} · " if a["status"] == "aprobada" else "") +
                f"{esc(aseo.ASSIGNMENT_STATUS_LABELS[a['status']])} · tomado el "
                f"{aseo.fecha_hora(a['taken_at'])}"
                + (f" · revisado el {aseo.fecha_hora(a['decided_at'])}" if a["decided_at"] else "")
                + (f" · cancelado el {aseo.fecha_hora(a['cancelled_at'])}" if a["cancelled_at"] else "")
                + (f" · _{esc(detail)}_" if detail else "")
            )


def _settings_section(req):
    with st.expander("Instrucciones, precio y fecha"):
        with st.form(f"aseo_details_{req['id']}"):
            instructions = st.text_area(
                "Instrucciones para el personal (las ven las trabajadoras)",
                value=req["instructions"],
            )
            notes = st.text_area("Notas internas (solo administración)", value=req["internal_notes"])
            if st.form_submit_button("Guardar instrucciones"):
                _run(aseo.update_request_details, "Instrucciones guardadas.",
                     req["id"], instructions, notes)
        st.divider()
        p1, p2 = st.columns([2, 1], vertical_alignment="bottom")
        with p1:
            price = st.number_input("Precio del aseo", min_value=0, step=1000,
                                    value=int(req["price"] or 0), key=f"aseo_price_{req['id']}")
        with p2:
            if st.button("Fijar precio", key=f"aseo_price_set_{req['id']}", width="stretch"):
                _run(aseo.set_request_price, "Precio actualizado.", req["id"], int(price))
        if req["status"] in aseo.OPEN_REQUEST:
            st.caption("El precio lo manda la vista «Precios»: este valor se guarda como el "
                       "valor del aseo del departamento y se aplica a todos sus aseos abiertos "
                       "y a las reservas futuras.")
        else:
            st.caption("Aseo cerrado: el cambio corrige solo el precio de este aseo.")
        if req["status"] in aseo.OPEN_REQUEST:
            st.divider()
            d1, d2 = st.columns([2, 1], vertical_alignment="bottom")
            with d1:
                new_date = st.date_input("Fecha del aseo", value=aseo._as_date(req["service_date"]),
                                         key=f"aseo_date_{req['id']}", format="DD/MM/YYYY")
            with d2:
                if st.button("Cambiar fecha", key=f"aseo_date_set_{req['id']}", width="stretch"):
                    _run(aseo.set_request_date, "Fecha actualizada.", req["id"], new_date)
            if req["service_date_manual"]:
                if st.button("Usar la fecha de llegada de la reserva", key=f"aseo_date_auto_{req['id']}"):
                    _run(aseo.set_request_date, "Fecha restablecida.", req["id"], None)


def _logs_section(approved, logs):
    _section("Registro del aseo", "lo que anotó cada trabajadora")
    for a in approved:
        if a["finished_at"]:
            state = (f"Terminó el {aseo.fecha_hora(a['finished_at'])} · {a['final_status']}"
                     + (f" · {a['final_notes']}" if a["final_notes"] else ""))
        elif a["started_at"]:
            state = f"En proceso desde {aseo.fecha_hora(a['started_at'])}"
        else:
            state = "Aún no inicia"
        lines = "".join(
            f"<div><b>{esc(title)}:</b> {esc(text)}</div>"
            for title, text in aseo.log_summary(logs.get(a["id"]))
        )
        with st.container(border=True, key=f"card_log_{a['id']}"):
            st.markdown(f"**{esc(a['full_name'])}** · {esc(state)}{lines}",
                        unsafe_allow_html=True)


def _ratings_section(approved):
    finished = [a for a in approved if a["finished_at"]]
    if not finished:
        return
    _section("Calificaciones", "individuales; la trabajadora solo puede leerlas")
    for a in finished:
        with st.expander(f"{a['full_name']} · "
                         + (f"{a['score']}/5" if a["score"] else "sin calificar")):
            with st.form(f"aseo_rate_{a['id']}"):
                score = st.slider("Calificación", 1, 5, int(a["score"] or 5))
                positives = st.text_area("Aspectos positivos", value=a["positives"] or "")
                improvements = st.text_area("Aspectos por mejorar", value=a["improvements"] or "")
                observations = st.text_area("Observaciones", value=a["rating_observations"] or "")
                if st.form_submit_button("Guardar calificación", type="primary"):
                    _run(aseo.save_rating, "Calificación guardada.", a["id"], score,
                         observations, positives, improvements)


def _distribution_section(req, approved):
    if len(approved) == 1:
        a = approved[0]
        with st.expander(f"Pago del aseo · {a['full_name']}: "
                         + (aseo.money(a["earning_amount"]) if a["earning_amount"] is not None
                            else "se asigna al finalizar")):
            st.caption("Con una sola trabajadora recibe el precio completo de forma automática.")
            _distribution_form(req, approved)
        return
    _section("Distribución del ingreso", "el precio es uno solo por servicio")
    _distribution_form(req, approved)


def _distribution_form(req, approved):
    if req["price"] is None:
        st.info("Define el precio del aseo para distribuirlo.")
        return
    price = int(req["price"])
    st.caption(f"Precio del servicio: {aseo.money(price)}. La suma nunca puede superar ese valor.")
    mode = st.radio("Distribuir por", ["Montos", "Porcentajes"], horizontal=True,
                    key=f"aseo_mode_{req['id']}")
    default_pct = round(100 / len(approved), 2)
    values = []
    cols = st.columns(len(approved))
    for col, a in zip(cols, approved):
        with col:
            locked = bool(a["payment_id"])
            if mode == "Porcentajes":
                current = float(a["earning_percent"]) if a["earning_percent"] is not None else default_pct
                values.append(st.number_input(
                    f"{a['full_name']} (%)", 0.0, 100.0, current, step=5.0,
                    key=f"aseo_pct_{a['id']}", disabled=locked))
            else:
                current = int(a["earning_amount"]) if a["earning_amount"] is not None else price // len(approved)
                values.append(st.number_input(
                    f"{a['full_name']} ($)", 0, price, min(current, price), step=500,
                    key=f"aseo_amt_{a['id']}", disabled=locked))
            if locked:
                st.caption("Pagado; no se puede modificar.")
    try:
        if mode == "Porcentajes":
            amounts = aseo.split_by_percent(price, values)
            percents = values
        else:
            amounts = aseo.validate_distribution(price, values)
            percents = [None] * len(values)
    except aseo.AseoError as exc:
        st.error(str(exc))
        return
    st.markdown(" · ".join(
        f"{esc(a['full_name'])}: **{aseo.money(x)}**" for a, x in zip(approved, amounts)
    ) + f" · Sin asignar: **{aseo.money(price - sum(amounts))}**")
    if st.button("Guardar distribución", type="primary", key=f"aseo_dist_{req['id']}"):
        items = [
            {"assignment_id": a["id"], "amount": amount, "percent": pct}
            for a, amount, pct in zip(approved, amounts, percents) if not a["payment_id"]
        ]
        _run(aseo.set_distribution, "Distribución guardada.", req["id"], items)


def _extra_log_hint(kind, log):
    """Lo que registró la trabajadora, para decidir el cobro adicional."""
    if kind == "ventanas":
        w = (log or {}).get("windows")
        if not w:
            return "No registró ventanas."
        return (f"Registró: ¿limpiadas? {w['windows_cleaned']}"
                + (f" · {w['windows_count']} ventanas" if w["windows_count"] is not None else "")
                + (" · quedaron pendientes" if w["pending"] else ""))
    l = (log or {}).get("laundry")
    if not l:
        return "No registró sábanas."
    if not l["handled"]:
        return "Registró que no le correspondieron sábanas."
    return (f"Registró: salieron {l['sheet_sets_removed']} juegos · a lavandería "
            f"{l['sheet_sets_to_laundry']} · entregados limpios {l['sheet_sets_delivered']}"
            + (" · sábanas lavadas" if l["sheets_washed"] else ""))


def _extras_section(req, approved, extras, logs):
    _section("Cobros adicionales", "sábanas y ventanas se pagan aparte; tú decides")
    st.caption("Son montos aparte del precio del aseo, para cada trabajadora. Solo los que "
               "marques «Se paga» suman a sus ingresos y aparecen en «Pagos al personal». "
               "El valor sugerido sale de la vista «Precios».")
    decisions = list(aseo.EXTRA_DECISIONS)
    for a in approved:
        items = extras.get(a["id"]) or {}
        summary = " · ".join(
            f"{aseo.EXTRA_KINDS[k]}: {aseo.EXTRA_DECISIONS[x['decision']].lower()}"
            + (f" {aseo.money(x['amount'])}" if x["decision"] == "pagar" else "")
            for k, x in items.items() if x.get("id")
        ) or "sin definir"
        with st.expander(f"{a['full_name']} · {summary}"):
            with st.form(f"aseo_extras_{a['id']}"):
                values = {}
                cols = st.columns(len(aseo.EXTRA_KINDS))
                for col, (kind, label) in zip(cols, aseo.EXTRA_KINDS.items()):
                    x = items.get(kind) or {}
                    locked = bool(x.get("payment_id"))
                    with col:
                        st.markdown(f"**{label}**")
                        st.caption(_extra_log_hint(kind, logs.get(a["id"])))
                        amount = st.number_input(
                            f"Monto {label.lower()} ($)", min_value=0, step=500,
                            value=int(x.get("amount") or 0), disabled=locked,
                            key=f"aseo_x_amt_{a['id']}_{kind}",
                            help=("Valor sugerido: " + aseo.money(x.get("suggested"))
                                  if x.get("suggested") else "Sin valor sugerido en «Precios»."))
                        decision = st.radio(
                            f"¿Pagar {label.lower()}?", decisions,
                            index=decisions.index(x.get("decision") or "pendiente"),
                            format_func=aseo.EXTRA_DECISIONS.get, horizontal=True,
                            disabled=locked, key=f"aseo_x_dec_{a['id']}_{kind}")
                        note = st.text_input(f"Nota {label.lower()}", value=x.get("note") or "",
                                             disabled=locked, key=f"aseo_x_note_{a['id']}_{kind}")
                        if locked:
                            st.caption("Pagado; no se puede modificar.")
                        else:
                            values[kind] = (amount, decision, note)
                if st.form_submit_button("Guardar cobros adicionales", type="primary",
                                         disabled=not values):
                    try:
                        with _CTX["db"]() as conn:
                            for kind, (amount, decision, note) in values.items():
                                aseo.set_extra(conn, a["id"], kind, amount, decision, note)
                    except aseo.AseoError as exc:
                        st.error(str(exc))
                    else:
                        st.toast("Cobros adicionales guardados.")
                        st.rerun()


def _describe(details, workers):
    if not isinstance(details, dict):
        return ""
    parts = []
    for key, value in details.items():
        if value in (None, "", {}, []):
            continue
        if key == "trabajadora":
            value = workers.get(value, f"N.º {value}")
        if key in ("asignacion", "anterior"):
            continue
        if isinstance(value, dict):
            value = ", ".join(f"{workers.get(int(k), k) if str(k).isdigit() else k}: {v}"
                              for k, v in value.items())
        parts.append(f"{key.replace('_', ' ')}: {value}")
    return " · ".join(parts)


def _actor(actor, workers):
    if actor and actor.startswith("trabajadora:"):
        return workers.get(int(actor.split(":")[1]), "Trabajadora")
    return {"admin": "Administración", "sistema": "Sistema"}.get(actor, actor)


def _history_section(history, workers):
    with st.expander(f"Historial completo ({len(history)} eventos)"):
        for h in history:
            st.markdown(
                f"- {aseo.fecha_hora(h['created_at'])} · **{esc(ACTION_LABELS.get(h['action'], h['action']))}**"
                f" · {esc(_actor(h['actor'], workers))}"
                + (f" · {esc(_describe(h['details'], workers))}" if _describe(h["details"], workers) else "")
            )


def _danger_section(req):
    if req["status"] == "abierta":
        with st.expander("Cancelar esta solicitud de aseo"):
            st.caption("Se conserva todo el historial. Puedes reabrirla después.")
            reason = st.text_input("Motivo", key=f"aseo_req_cancel_reason_{req['id']}")
            if st.button("Cancelar solicitud", key=f"aseo_req_cancel_{req['id']}"):
                _run(aseo.cancel_request, "Solicitud cancelada.", req["id"], reason)
    elif req["status"] == "cancelada":
        if st.button("Reabrir solicitud", key=f"aseo_req_reopen_{req['id']}"):
            _run(aseo.reopen_request, "Solicitud reabierta.", req["id"])


# =========================================================
# TRABAJADORAS
# =========================================================

def _workers_view():
    selected = st.session_state.get(STATE_WORKER)
    if selected:
        _worker_detail(int(selected))
        return
    with _CTX["db"]() as conn:
        workers = aseo.list_workers(conn)
    created = st.session_state.pop("aseo_worker_created", None)
    if created:
        st.success(
            f"Cuenta creada para **{created['full_name']}**. Para ingresar al portal: "
            f"usuario **{created['username']}** y clave **{aseo.DEFAULT_WORKER_PASSWORD}**. "
            "Al entrar por primera vez elegirá su propia clave."
        )
    with st.expander(":material/person_add: Crear trabajadora", expanded=not workers):
        with st.form("aseo_new_worker", clear_on_submit=True):
            name = st.text_input("Nombre completo")
            st.caption("El usuario se crea a partir del nombre y la clave inicial es "
                       f"{aseo.DEFAULT_WORKER_PASSWORD}. Teléfono, correo y notas se pueden "
                       "agregar después en su ficha.")
            if st.form_submit_button("Crear cuenta", type="primary"):
                try:
                    with _CTX["db"]() as conn:
                        new_id = aseo.create_worker(conn, name)
                        st.session_state["aseo_worker_created"] = aseo.get_worker(conn, new_id)
                except aseo.AseoError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
    if not workers:
        st.info("Aún no hay trabajadoras registradas.")
        return
    _CTX["metric_grid"]([
        ("Trabajadoras activas", sum(1 for w in workers if w["active"])),
        ("Aseos en curso", sum(int(w["services_open"]) for w in workers)),
        ("Postulaciones por revisar", sum(int(w["pending_count"]) for w in workers)),
        ("Aseos realizados", sum(int(w["services_done"]) for w in workers)),
    ])
    for w in workers:
        col1, col2 = st.columns([5, 1], vertical_alignment="center")
        with col1:
            pill = ("ok", "Activa") if w["active"] else ("danger", "Inactiva")
            avg = f"{w['avg_score']}/5 ({w['ratings_count']})" if w["ratings_count"] else "sin calificaciones"
            _card(
                f"""
                <div class="detail-box compact">
                    <div class="row-head">
                        <span class="row-name">{esc(w['full_name'])}</span>
                        <span class="status-pill {pill[0]}">{pill[1]}</span>
                    </div>
                    <div class="row-meta">@{esc(w['username'])}{(' · ' + esc(w['phone'])) if w['phone'] else ''}
                        · último ingreso {esc(aseo.fecha_hora(w['last_login_at']))}</div>
                    <div class="row-meta">Realizados <b>{w['services_done']}</b> · En curso
                        <b>{w['services_open']}</b> · Compartidos <b>{w['shared_count']}</b> ·
                        Calificación <b>{esc(avg)}</b></div>
                </div>
                """
            )
        with col2:
            if st.button("Ver ficha", key=f"aseo_worker_{w['id']}", width="stretch"):
                st.session_state[STATE_WORKER] = int(w["id"])
                st.rerun()


def _open_request_from_worker(request_id):
    # Se ejecuta antes de dibujar la página: así se puede cambiar la vista
    # (el selector «aseo_view» ya no está dibujado todavía).
    st.session_state[STATE_REQUEST] = request_id
    st.session_state.aseo_view = "Solicitudes"


@st.cache_data(show_spinner=False, max_entries=64)
def _pending_pdf(worker_name, items, issued):
    return aseo_pdf.pending_statement_pdf(worker_name, items, issued)


def _pending_pdf_button(worker_id, worker_name, items, place):
    """Descarga la liquidación con todo lo pendiente de pago de la trabajadora."""
    if not items:
        return
    issued = aseo.today_cl()
    try:
        data = _pending_pdf(worker_name, items, issued)
    except ImportError:
        st.caption("Falta ReportLab para descargar PDFs.")
        return
    st.download_button(
        "Descargar liquidación en PDF", data=data,
        file_name=aseo_pdf.pending_filename(worker_name, issued),
        mime="application/pdf", key=f"aseo_pdf_{place}_{worker_id}",
        help="Incluye todos los aseos y adicionales pendientes de pago.",
        width="stretch",
    )


def _income_cards(earnings, summary, payments):
    """Ingresos de la trabajadora: una tarjeta por aseo, con el monto del aseo
    y sus adicionales (sábanas, ventanas) sumados en un total."""
    if summary["upcoming"]:
        st.caption(f"Asignado en aseos aún no terminados: {aseo.money(summary['upcoming'])}.")
    if not earnings:
        st.info("Aún no tiene montos asignados.")
    services = {}
    for e in earnings:
        services.setdefault(e["request_id"], []).append(e)
    cols = st.columns(2)
    for i, items in enumerate(services.values()):
        base = next((e for e in items if not e.get("extra_kind")), items[0])
        total = sum(int(e["amount"] or 0) for e in items)
        paid = all(e["payment_id"] for e in items)
        some_paid = any(e["payment_id"] for e in items)
        if base["request_status"] != "finalizada":
            pill, label = "", "Aseo no finalizado"
        elif paid:
            pill, label = "ok", "Pagado"
        elif some_paid:
            pill, label = "warn", "Pago parcial"
        else:
            pill, label = "warn", "Pendiente de pago"
        lines = []
        for e in items:
            name = (f"Adicional {aseo.EXTRA_KINDS[e['extra_kind']].lower()}" if e.get("extra_kind")
                    else f"Aseo (precio {aseo.money(e['price'])})")
            state = (f" · pagado el {aseo.fecha_hora(e['paid_on'])}" if e["payment_id"] else "")
            lines.append(
                f"<div style='display:flex;justify-content:space-between;gap:8px'>"
                f"<span>{esc(name)}<small style='opacity:.7'>{esc(state)}</small></span>"
                f"<b>{aseo.money(e['amount'])}</b></div>")
        with cols[i % 2]:
            with st.container(border=True, key=f"aseo_inc_{base['request_id']}"):
                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;gap:8px'>"
                    f"<b>{esc(base['condo_name'])} · {esc(base['department_name'])}</b>"
                    f"<span class='status-pill {pill}'>{esc(label)}</span></div>"
                    f"<div style='opacity:.7;margin-bottom:6px'>"
                    f"{esc(aseo.fecha_corta(base['service_date']))}</div>"
                    + "".join(lines)
                    + f"<div style='display:flex;justify-content:space-between;border-top:1px solid rgba(0,0,0,.1);"
                    f"margin-top:6px;padding-top:6px'><span>Total</span><b>{aseo.money(total)}</b></div>",
                    unsafe_allow_html=True,
                )
    if payments:
        with st.expander(f"Pagos registrados ({len(payments)})"):
            for p in payments:
                voided = bool(p["voided_at"])
                st.markdown(
                    f'<div class="payment-row{" voided" if voided else ""}">'
                    f"<span>{aseo.fecha_hora(p['paid_on'])} · {esc(p['method'])}"
                    f"{(' · Ref. ' + esc(p['reference'])) if p['reference'] else ''}"
                    f"{(' · ANULADO: ' + esc(p['void_reason'])) if voided else ''}</span>"
                    f"<strong>{aseo.money(p['amount'])}</strong></div>",
                    unsafe_allow_html=True,
                )


def _worker_detail(worker_id):
    with _CTX["db"]() as conn:
        w = aseo.get_worker(conn, worker_id)
        services = aseo.my_assignments(conn, worker_id) if w else []
        earnings = aseo.worker_earnings(conn, worker_id) if w else []
        ratings = aseo.worker_ratings(conn, worker_id) if w else []
        history = aseo.worker_history(conn, worker_id) if w else []
        payments = aseo.worker_payments(conn, worker_id) if w else []
    if st.button("← Volver a trabajadoras"):
        st.session_state.pop(STATE_WORKER, None)
        st.rerun()
    if not w:
        st.error("La trabajadora no existe.")
        return
    pill = ("ok", "Activa") if w["active"] else ("danger", "Inactiva")
    st.markdown(
        f"""<div class="reservation-heading">
            <span class="reservation-heading-guest">{esc(w['full_name'])}</span>
            <span class="reservation-heading-place">@{esc(w['username'])}</span>
            <span class="status-pill {pill[0]}">{pill[1]}</span>
        </div>""",
        unsafe_allow_html=True,
    )
    summary = aseo.income_summary(earnings)
    _CTX["metric_grid"]([
        ("Aseos realizados", summary["services_done"]),
        ("Dinero generado", aseo.money(summary["generated"])),
        ("Pendiente de pago", aseo.money(summary["pending"])),
        ("Pagado", aseo.money(summary["paid"])),
    ], accent=True)

    tab_services, tab_income, tab_ratings, tab_account = st.tabs(
        ["Aseos", "Ingresos y pagos", "Calificaciones", "Cuenta"]
    )
    with tab_services:
        if not services:
            st.info("Sin aseos todavía.")
        for s in services:
            label = (
                "Aseo cancelado" if s["request_status"] == "cancelada"
                else "Finalizado" if s["finished_at"]
                else "En proceso" if s["started_at"] and s["assignment_status"] == "aprobada"
                else aseo.ASSIGNMENT_STATUS_LABELS[s["assignment_status"]]
            )
            cols = st.columns([5, 1], vertical_alignment="center")
            with cols[0]:
                st.markdown(
                    f"**{esc(s['condo_name'])} · {esc(s['department_name'])}** · "
                    f"{esc(aseo.fecha_corta(s['service_date']))} · {esc(label)}"
                    + (f" · compartido con {esc(s['partners'])}" if s["partners"] else "")
                    + (f" · {s['score']}/5" if s["score"] else "")
                )
            with cols[1]:
                st.button("Abrir", key=f"aseo_w_open_{s['assignment_id']}", width="stretch",
                          on_click=_open_request_from_worker, args=(int(s["request_id"]),))
    with tab_income:
        _pending_pdf_button(w["id"], w["full_name"], [
            e for e in earnings
            if e["request_status"] == "finalizada" and not e["payment_id"] and e["amount"]
        ], "ficha")
        _income_cards(earnings, summary, payments)
    with tab_ratings:
        if not ratings:
            st.info("Sin calificaciones.")
        for r in ratings:
            st.markdown(
                f"- **{r['score']}/5** · {esc(r['condo_name'])} · {esc(r['department_name'])} · "
                f"{esc(aseo.fecha_corta(r['service_date']))}"
                + (f" · + {esc(r['positives'])}" if r["positives"] else "")
                + (f" · a mejorar: {esc(r['improvements'])}" if r["improvements"] else "")
            )
    with tab_account:
        with st.form(f"aseo_edit_worker_{w['id']}"):
            c1, c2 = st.columns(2)
            with c1:
                name = st.text_input("Nombre completo", value=w["full_name"])
                username = st.text_input("Usuario", value=w["username"])
            with c2:
                email = st.text_input("Correo", value=w["email"])
                phone = st.text_input("Teléfono", value=w["phone"])
            notes = st.text_area("Notas internas", value=w["notes"])
            if st.form_submit_button("Guardar datos", type="primary"):
                _run(aseo.update_worker, "Datos actualizados.", w["id"], name, username,
                     email, phone, notes)
        st.caption(f"Cuenta creada el {aseo.fecha_hora(w['created_at'])}"
                   + (f" · desactivada el {aseo.fecha_hora(w['deactivated_at'])}" if w["deactivated_at"] else ""))
        c1, c2 = st.columns(2)
        with c1:
            if w["active"]:
                with st.popover("Desactivar cuenta", width="stretch"):
                    st.caption("Cierra sus sesiones y libera sus postulaciones pendientes. "
                               "Su historial, registros e ingresos se conservan.")
                    if st.button("Confirmar desactivación", key=f"aseo_deact_{w['id']}", type="primary"):
                        _run(aseo.set_worker_active, "Cuenta desactivada.", w["id"], False)
            else:
                if st.button("Activar cuenta", key=f"aseo_act_{w['id']}", width="stretch"):
                    _run(aseo.set_worker_active, "Cuenta activada.", w["id"], True)
        with c2:
            with st.popover("Restablecer contraseña", width="stretch"):
                st.caption(f"Su clave vuelve a ser {aseo.DEFAULT_WORKER_PASSWORD} y deberá "
                           "elegir una nueva al ingresar. Se cierran sus sesiones abiertas.")
                if st.button("Restablecer", key=f"aseo_pw_btn_{w['id']}", type="primary"):
                    _run(aseo.reset_worker_password,
                         f"Clave restablecida a {aseo.DEFAULT_WORKER_PASSWORD}.", w["id"])
        if history:
            with st.expander("Historial de la cuenta"):
                for h in history:
                    st.markdown(f"- {aseo.fecha_hora(h['created_at'])} · "
                                f"{esc(ACTION_LABELS.get(h['action'], h['action']))}")


# =========================================================
# PAGOS AL PERSONAL
# =========================================================

def _payments_view():
    with _CTX["db"]() as conn:
        unpaid = [dict(e, key=("e", e["earning_id"]), label="Aseo")
                  for e in aseo.unpaid_earnings(conn)]
        unpaid += [dict(x, key=("x", x["extra_id"]), label=aseo.EXTRA_KINDS[x["kind"]])
                   for x in aseo.unpaid_extras(conn)]
        unpaid.sort(key=lambda i: (i["full_name"], str(i["service_date"]), i["key"]))
        payments = aseo.worker_payments(conn)
    st.caption("Pagos al personal de aseo. Están separados de los pagos de las reservas y "
               "de las liquidaciones de propietarios.")
    _section("Pendientes de pago")
    if not unpaid:
        st.success("No hay montos pendientes de pago.")
    by_worker = {}
    for e in unpaid:
        by_worker.setdefault((e["worker_id"], e["full_name"]), []).append(e)
    for (worker_id, name), items in by_worker.items():
        total = sum(int(i["amount"]) for i in items)
        services = sum(1 for i in items if i["key"][0] == "e")
        extra_count = len(items) - services
        with st.expander(f"{name} · {aseo.money(total)} ({services} aseos"
                         + (f" y {extra_count} adicionales" if extra_count else "") + ")"):
            _pending_pdf_button(worker_id, name, items, "pagos")
            options = {i["key"]: i for i in items}
            chosen = st.multiselect(
                "Servicios a pagar", list(options), default=list(options),
                format_func=lambda k: (
                    f"{aseo.fecha_corta(options[k]['service_date'])} · "
                    f"{options[k]['condo_name']} · {options[k]['department_name']} · "
                    f"{options[k]['label']} · {aseo.money(options[k]['amount'])}"
                ),
                key=f"aseo_pay_sel_{worker_id}",
            )
            c1, c2, c3 = st.columns(3)
            with c1:
                paid_on = st.date_input("Fecha del pago", value=aseo.today_cl(),
                                        key=f"aseo_pay_date_{worker_id}", format="DD/MM/YYYY")
            with c2:
                method = st.selectbox("Medio", aseo.PAYMENT_METHODS, key=f"aseo_pay_method_{worker_id}")
            with c3:
                reference = st.text_input("Referencia", key=f"aseo_pay_ref_{worker_id}")
            amount = sum(int(options[i]["amount"]) for i in chosen)
            if st.button(f"Registrar pago de {aseo.money(amount)}", type="primary",
                         key=f"aseo_pay_btn_{worker_id}", disabled=not chosen):
                _run(aseo.record_worker_payment, "Pago registrado.", worker_id,
                     [i for t, i in chosen if t == "e"], paid_on, method, reference,
                     extra_ids=[i for t, i in chosen if t == "x"])
    _section("Historial de pagos")
    if not payments:
        st.info("Aún no hay pagos registrados.")
    for p in payments:
        voided = bool(p["voided_at"])
        st.markdown(
            f'<div class="payment-row{" voided" if voided else ""}">'
            f"<span>{aseo.fecha_hora(p['paid_on'])} · {esc(p['full_name'])} · {esc(p['method'])}"
            f"{(' · Ref. ' + esc(p['reference'])) if p['reference'] else ''}</span>"
            f"<strong>{aseo.money(p['amount'])}</strong>"
            f"<span>{p['items']} aseos"
            f"{(' · ' + str(p['extra_items']) + ' adicionales') if p.get('extra_items') else ''}"
            f"{' · ANULADO' if voided else ''}</span></div>",
            unsafe_allow_html=True,
        )
        if not voided:
            with st.popover("Anular este pago"):
                st.caption("El pago no se borra; los montos vuelven a quedar pendientes.")
                reason = st.text_input("Motivo", key=f"aseo_void_reason_{p['id']}")
                if st.button("Confirmar anulación", key=f"aseo_void_{p['id']}", type="primary"):
                    _run(aseo.void_worker_payment, "Pago anulado.", p["id"], reason)


# =========================================================
# PRECIOS POR DEPARTAMENTO
# =========================================================

def _prices_view():
    with _CTX["db"]() as conn:
        rows = aseo.department_prices(conn)
        extra = aseo.extra_prices(conn)
    missing = sum(r["price"] is None for r in rows)
    _CTX["metric_grid"]([
        ("Departamentos", len(rows)),
        ("Con valor de aseo", len(rows) - missing),
        ("Sin valor", missing),
        ("Aseos abiertos sin precio", sum(int(r["open_without_price"]) for r in rows)),
    ], accent=True)
    st.caption("Lo que se paga por el aseo de cada departamento. Este valor manda: es el "
               "precio de todas sus solicitudes de aseo abiertas y de cada reserva nueva. "
               "Los aseos finalizados conservan su precio. No cambia las liquidaciones. "
               "Sábanas y ventanas son el valor sugerido de los cobros adicionales: se "
               "pagan aparte y solo si tú lo decides en cada aseo finalizado.")
    table = pd.DataFrame({
        "id": [r["department_id"] for r in rows],
        "Edificio": [r["condo"] or "" for r in rows],
        "Departamento": [r["name"] or "" for r in rows],
        "Valor del aseo": pd.array([r["price"] for r in rows], dtype="Int64"),
        "Sábanas": pd.array([(extra.get(r["department_id"]) or {}).get("sheets_price")
                             for r in rows], dtype="Int64"),
        "Ventanas": pd.array([(extra.get(r["department_id"]) or {}).get("windows_price")
                              for r in rows], dtype="Int64"),
        "Aseos abiertos sin precio": [int(r["open_without_price"]) for r in rows],
    })
    edited = st.data_editor(
        table, key="aseo_prices_editor", hide_index=True, width="stretch",
        disabled=["id", "Edificio", "Departamento", "Aseos abiertos sin precio"],
        column_config={
            "id": None,
            "Valor del aseo": st.column_config.NumberColumn(
                "Valor del aseo", min_value=0, step=1000, format="localized",
                help="Déjalo vacío o en 0 para quitar el valor."),
            "Sábanas": st.column_config.NumberColumn(
                "Sábanas (adicional)", min_value=0, step=500, format="localized",
                help="Valor sugerido del cobro adicional de sábanas. Se paga solo si lo apruebas."),
            "Ventanas": st.column_config.NumberColumn(
                "Ventanas (adicional)", min_value=0, step=500, format="localized",
                help="Valor sugerido del cobro adicional de ventanas. Se paga solo si lo apruebas."),
        },
    )
    def value(v):
        return None if pd.isna(v) or int(v) <= 0 else int(v)

    before = {int(i): value(v) for i, v in zip(table["id"], table["Valor del aseo"])}
    changes = [(int(i), value(v)) for i, v in zip(edited["id"], edited["Valor del aseo"])
               if value(v) != before.get(int(i))]
    extra_before = {int(i): (value(a), value(b)) for i, a, b in
                    zip(table["id"], table["Sábanas"], table["Ventanas"])}
    extra_changes = [(int(i), value(a), value(b)) for i, a, b in
                     zip(edited["id"], edited["Sábanas"], edited["Ventanas"])
                     if (value(a), value(b)) != extra_before.get(int(i))]
    total_changes = len(changes) + len(extra_changes)
    if st.button(f"Guardar cambios ({total_changes})", type="primary",
                 disabled=not total_changes, key="aseo_prices_save"):
        updated = 0
        try:
            with _CTX["db"]() as conn:
                for dept_id, value in changes:
                    updated += aseo.set_department_price(conn, dept_id, value)
                for dept_id, sheets, windows in extra_changes:
                    aseo.set_extra_prices(conn, dept_id, sheets, windows)
        except aseo.AseoError as exc:
            st.error(str(exc))
        else:
            st.toast(f"Valores guardados. {updated} aseos abiertos actualizados.")
            st.rerun()


# =========================================================
# LLAVES
# =========================================================

def _keys_view():
    with _CTX["db"]() as conn:
        rows = aseo.department_keys_list(conn)
        workers = aseo.list_workers(conn)
    names = {w["id"]: w["full_name"] for w in workers}
    with_workers = [r for r in rows if r["holder"] == "trabajadora"]
    _CTX["metric_grid"]([
        ("Departamentos", len(rows)),
        ("Llaves con trabajadoras", len(with_workers)),
        ("En conserjería", sum(r["holder"] == "conserjeria" for r in rows)),
        ("En administración", sum(r["holder"] == "administracion" for r in rows)),
    ], accent=True)
    st.caption("Quién tiene hoy las llaves de cada departamento. Las trabajadoras también "
               "pueden registrar desde su portal que las recibieron o dónde las dejaron. "
               "Cada cambio queda en el historial.")

    def holder_text(r):
        if r["holder"] == "trabajadora":
            return f"Trabajadora: {r['worker_name'] or 'sin nombre'}"
        return aseo.KEY_HOLDERS.get(r["holder"], r["holder"])

    st.dataframe([{
        "Edificio": r["condo"] or "",
        "Departamento": r["name"] or "",
        "Tiene las llaves": holder_text(r) + ("" if r["registered"] else " (sin registrar)"),
        "Nota": r["note"],
        "Actualizado": aseo.fecha_hora(r["updated_at"]) if r["updated_at"] else "—",
    } for r in rows], hide_index=True, width="stretch")
    if not rows:
        return

    _section("Registrar llaves")
    by_id = {r["department_id"]: r for r in rows}
    dept = st.selectbox(
        "Departamento", list(by_id), key="aseo_keys_dept",
        format_func=lambda d: f"{by_id[d]['condo']} · {by_id[d]['name']} — {holder_text(by_id[d])}",
    )
    current = by_id[dept]
    holders = list(aseo.KEY_HOLDERS)
    c1, c2 = st.columns(2)
    with c1:
        holder = st.selectbox("¿Quién tiene las llaves?", holders,
                              index=holders.index(current["holder"]),
                              format_func=aseo.KEY_HOLDERS.get, key=f"aseo_keys_holder_{dept}")
    worker_id = None
    with c2:
        if holder == "trabajadora":
            active = [w["id"] for w in workers if w["active"] or w["id"] == current["worker_id"]]
            if not active:
                st.warning("No hay trabajadoras creadas.")
            else:
                worker_id = st.selectbox(
                    "Trabajadora", active, format_func=names.get, key=f"aseo_keys_worker_{dept}",
                    index=active.index(current["worker_id"]) if current["worker_id"] in active else 0,
                )
    note = st.text_input("Nota (opcional)", value=current["note"], key=f"aseo_keys_note_{dept}",
                         placeholder="Ej.: juego de 2 llaves y tarjeta del estacionamiento")
    if st.button("Guardar llaves", type="primary", key=f"aseo_keys_save_{dept}"):
        _run(aseo.set_department_keys, "Llaves registradas.", dept, holder, worker_id, note)
    with _CTX["db"]() as conn:
        history = aseo.key_history(conn, dept)
    with st.expander(f"Historial de llaves de este departamento ({len(history)})"):
        if not history:
            st.caption("Sin movimientos registrados.")
        for h in history:
            d = h["details"] or {}
            who = aseo.KEY_HOLDERS.get(d.get("ahora"), d.get("ahora") or "")
            if d.get("ahora") == "trabajadora":
                who = names.get(d.get("trabajadora"), "Trabajadora")
            st.markdown(f"- {aseo.fecha_hora(h['created_at'])} · **{esc(who)}** · "
                        f"{esc(_actor(h['actor'], names))}"
                        + (f" · {esc(d.get('nota'))}" if d.get("nota") else ""))
