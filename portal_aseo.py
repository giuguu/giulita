"""Portal del personal de aseo (app Streamlit independiente).

Se despliega como una segunda app del mismo repositorio, con archivo
principal ``portal_aseo.py`` y el mismo DATABASE_URL en Secrets. No da acceso
al panel de administración: solo usa aseo.py y valida en el servidor, en cada
carga, que la sesión siga vigente y la cuenta activa.

    streamlit run portal_aseo.py
"""

import json
from html import escape

import streamlit as st

import aseo
from aseo_conexion import conexion

st.set_page_config(
    page_title="Aseo · Arriendos",
    page_icon="🌸",
    layout="centered",
    initial_sidebar_state="collapsed",
)

FUCHSIA = "#C93A7E"
FUCHSIA_DARK = "#A92C69"
PLUM = "#4A1434"
PINK_LIGHT = "#FBE6F0"
PINK_SOFT = "#FBF7F9"
LINE = "#E8DAE2"
TEXT = "#2E2130"
MUTED = "#6F5F6C"
GREEN = "#11704B"
GREEN_BG = "#E6F5EE"
ORANGE = "#8F5500"
ORANGE_BG = "#FFF1D6"
RED = "#B32F49"
RED_BG = "#FCE9ED"

# Puntos de quiebre del diseño adaptable: celular, tablet y computador.
MOBILE_MAX = 768
DESKTOP_WIDTH = 1180

st.markdown(
    f"""
    <style>
    /* Sin la barra superior de Streamlit (botón Deploy, menú ⋮). */
    [data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"],
    [data-testid="stSidebar"], [data-testid="stExpandSidebarButton"] {{ display: none !important; }}
    html, body, [data-testid="stApp"] {{ overflow-x: hidden; }}
    [data-testid="stMainBlockContainer"] {{
        max-width: {DESKTOP_WIDTH}px; padding: 4.6rem 2rem 3rem !important;
    }}
    @media (max-width: {MOBILE_MAX}px) {{
        [data-testid="stMainBlockContainer"] {{ padding: 1.2rem .9rem 7rem !important; }}
    }}
    [data-testid="stMainBlockContainer"] * {{ max-width: 100%; }}
    /* Tarjetas en cuadrícula: 1 columna en celular, 2 en tablet, 3 en computador. */
    [class*="st-key-grid_"] {{
        display: grid !important; gap: 1rem;
        grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
        align-items: start;
    }}
    [class*="st-key-grid_"] > div {{ width: 100% !important; min-width: 0; }}
    @media (max-width: 720px) {{
        [class*="st-key-grid_"] {{ grid-template-columns: minmax(0, 1fr); }}
    }}
    [data-baseweb="tab-list"] {{ flex-wrap: wrap; gap: 2px 4px; }}
    [data-baseweb="tab-list"] button {{ padding-left: 8px; padding-right: 8px; }}
    [data-testid="stButtonGroup"] > div {{ flex-wrap: wrap; gap: 6px; }}
    [data-testid="stButtonGroup"] button {{ border-radius: 999px !important; border: 1px solid {LINE} !important; }}
    /* Formularios y detalle: columna cómoda de leer en pantallas grandes. */
    .st-key-card_login, .st-key-card_first_password, .st-key-card_profile,
    [class*="st-key-detail_wrap"] {{ max-width: 760px; margin-left: auto; margin-right: auto; width: 100%; }}
    .p-login-hero {{ max-width: 760px; margin-left: auto !important; margin-right: auto !important; }}
    @media (min-width: {MOBILE_MAX + 1}px) {{
        .st-key-card_login, .st-key-card_first_password {{ padding: 18px 20px !important; }}
        .p-metrics {{ grid-template-columns: repeat(4, minmax(0, 1fr)) !important; }}
    }}
    [data-testid="stMarkdownContainer"]:has(> div:last-child:not(.p-section)) {{ margin-bottom: 0; }}
    [class*="st-key-card_"] {{ background: #FFFFFF; }}
    .stButton button, .stFormSubmitButton button {{ min-height: 46px; font-weight: 600; }}

    .p-brand {{ font-size: 1.35rem; font-weight: 800; color: {FUCHSIA_DARK}; letter-spacing: -.02em; }}
    .p-brand small {{ display: block; color: {MUTED}; font-size: .9rem; font-weight: 500; letter-spacing: 0; }}
    .p-hero {{ background: {PLUM}; color: #FFFFFF; border-radius: 18px; padding: 22px 22px 20px; margin-bottom: 14px; }}
    .p-hero h1 {{ color: #FFFFFF; font-size: 1.65rem; font-weight: 800; letter-spacing: -.03em; margin: 0; padding: 0; line-height: 1.15; }}
    .p-hero p {{ color: #FFE3F0; margin: 6px 0 0; font-size: .97rem; }}
    .p-section {{ font-size: 1.15rem; font-weight: 700; margin: 1.3rem 0 .4rem; }}
    .p-login-hero {{
        min-height: 250px; border-radius: 26px; overflow: hidden; color: #FFFFFF;
        display: flex; flex-direction: column; justify-content: flex-end; padding: 26px 24px;
        background: linear-gradient(180deg, rgba(74,20,52,.05) 0%, rgba(74,20,52,.5) 50%,
                                    rgba(74,20,52,.93) 100%), var(--portada, {PLUM});
        background-size: cover; background-position: center;
        box-shadow: 0 18px 44px rgba(74,20,52,.2); margin-bottom: 18px;
    }}
    .p-login-hero .kicker {{ font-size: .74rem; font-weight: 700; letter-spacing: .13em;
        text-transform: uppercase; color: #FFD6E8; margin-bottom: 6px; }}
    .p-login-hero h1 {{ color: #FFFFFF; font-size: 2rem; font-weight: 800; line-height: 1.05;
        letter-spacing: -.035em; margin: 0; padding: 0; }}
    .p-login-hero p {{ color: #FFE9F3; margin: 8px 0 0; font-size: .98rem; }}
    .st-key-card_login {{ border-radius: 22px !important; padding: 8px 6px !important;
        box-shadow: 0 12px 32px rgba(74,20,52,.08); }}
    .st-key-card_login input {{ min-height: 48px; font-size: 1.05rem; }}
    .st-key-card_login [data-testid="stForm"] {{ border: 0; padding: 0; }}
    .st-key-card_login button[kind="primaryFormSubmit"] {{ min-height: 52px; font-size: 1.05rem;
        font-weight: 700; border-radius: 14px; }}
    [class*="st-key-av_actions_"] {{ gap: .6rem; flex-wrap: nowrap; }}
    [class*="st-key-av_actions_"] > div {{ flex: 1 1 0; min-width: 0; }}
    [class*="st-key-av_actions_"] > div:first-child {{ flex: 2 1 0; }}
    [class*="st-key-av_actions_"] button {{ min-height: 52px; font-size: 1.02rem; font-weight: 700;
        border-radius: 14px; }}
    .p-note {{ color: {MUTED}; font-size: .9rem; }}

    .p-metrics {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-bottom: 6px; }}
    .p-metric {{ background: #FFFFFF; border: 1px solid {LINE}; border-radius: 14px; padding: 13px 15px; }}
    .p-metric span {{ color: {MUTED}; font-size: .84rem; font-weight: 500; display: block; }}
    .p-metric b {{ font-size: 1.35rem; font-weight: 750; letter-spacing: -.02em; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }}
    .p-metric.accent {{ background: {FUCHSIA_DARK}; border-color: {FUCHSIA_DARK}; }}
    .p-metric.accent span {{ color: #FFE3F0; }}
    .p-metric.accent b {{ color: #FFFFFF; }}

    .job-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }}
    .job-title {{ font-size: 1.12rem; font-weight: 700; line-height: 1.3; overflow-wrap: anywhere; }}
    .job-place {{ color: {MUTED}; font-size: .92rem; }}
    .job-price {{ font-size: 1.3rem; font-weight: 800; color: {FUCHSIA_DARK}; white-space: nowrap; font-variant-numeric: tabular-nums; }}
    .job-date {{ font-weight: 600; margin-top: 8px; }}
    .job-facts {{ margin-top: 8px; font-size: .92rem; }}
    .job-facts > div {{ display: flex; justify-content: space-between; gap: 12px; padding: 5px 0; border-top: 1px solid {LINE}; }}
    .job-facts > div:first-child {{ border-top: 0; }}
    .job-facts span {{ color: {MUTED}; }}
    .job-facts b {{ font-weight: 600; text-align: right; overflow-wrap: anywhere; }}
    .job-instr {{ background: {PINK_SOFT}; border-radius: 10px; padding: 9px 12px; margin-top: 9px; font-size: .92rem; white-space: pre-wrap; overflow-wrap: anywhere; }}
    .job-instr strong {{ display: block; color: {FUCHSIA_DARK}; font-size: .82rem; margin-bottom: 2px; }}

    .pill {{ display: inline-block; white-space: nowrap; border-radius: 999px; padding: 3px 10px; font-size: .8rem; font-weight: 600; color: {FUCHSIA_DARK}; background: {PINK_LIGHT}; }}
    .pill.ok {{ color: {GREEN}; background: {GREEN_BG}; }}
    .pill.warn {{ color: {ORANGE}; background: {ORANGE_BG}; }}
    .pill.danger {{ color: {RED}; background: {RED_BG}; }}
    .stars {{ color: {FUCHSIA}; font-size: 1.15rem; letter-spacing: 2px; }}

    /* Navegación: barra superior en tablet y computador, barra inferior en celular. */
    .st-key-bottom_nav {{
        display: flex !important; position: fixed; top: 0; left: 0; right: 0;
        z-index: 999990; background: #FFFFFF; border-bottom: 1px solid {LINE};
        box-shadow: 0 4px 18px rgba(74, 20, 52, .06);
        padding: 8px max(16px, calc((100% - {DESKTOP_WIDTH}px) / 2 + 2rem));
        gap: 4px !important; justify-content: flex-start; flex-wrap: nowrap;
    }}
    .st-key-bottom_nav > div {{ width: auto !important; min-width: 0; }}
    .st-key-bottom_nav a {{
        align-items: center; gap: 6px; padding: 8px 14px !important;
        margin: 0 !important; border-radius: 999px;
    }}
    .st-key-bottom_nav a span[data-testid="stIconMaterial"] {{ font-size: 1.25rem; margin: 0 !important; color: {MUTED}; }}
    .st-key-bottom_nav a p {{ font-size: .95rem !important; font-weight: 600; color: {MUTED}; white-space: nowrap; }}
    .st-key-bottom_nav a[aria-current="page"] {{ background: {PINK_LIGHT}; }}
    .st-key-bottom_nav a[aria-current="page"] p,
    .st-key-bottom_nav a[aria-current="page"] span[data-testid="stIconMaterial"] {{ color: {FUCHSIA_DARK}; }}
    @media (max-width: {MOBILE_MAX}px) {{
        .st-key-bottom_nav {{
            top: auto; bottom: 0; border-bottom: 0; border-top: 1px solid {LINE};
            box-shadow: 0 -4px 18px rgba(74, 20, 52, .08);
            padding: 5px 4px calc(6px + env(safe-area-inset-bottom));
            gap: 0 !important; justify-content: space-around;
        }}
        .st-key-bottom_nav > div {{ flex: 1 1 0; }}
        .st-key-bottom_nav a {{
            flex-direction: column; justify-content: center; gap: 1px;
            padding: 5px 0 !important; border-radius: 10px;
        }}
        .st-key-bottom_nav a span[data-testid="stIconMaterial"] {{ font-size: 1.45rem; }}
        .st-key-bottom_nav a p {{
            font-size: .66rem !important; line-height: 1.15;
            overflow: hidden; text-overflow: ellipsis; max-width: 100%;
        }}
    }}

    @media (max-width: 640px) {{
        .p-hero h1 {{ font-size: 1.4rem; }}
        .p-metric b {{ font-size: 1.15rem; }}
        .job-price {{ font-size: 1.12rem; }}
    }}
    </style>
    """,
    unsafe_allow_html=True,
)

TOKEN_KEY = "aseo_token"
COOKIE = "aseo_sesion"
DETAIL_KEY = "portal_detail"
DETAIL_PARAM = "aseo"  # el aseo abierto también va en la URL: sobrevive a recargas


def open_detail(assignment_id):
    st.session_state[DETAIL_KEY] = int(assignment_id)


def close_detail():
    st.session_state.pop(DETAIL_KEY, None)
    st.query_params.pop(DETAIL_PARAM, None)


def current_detail():
    """Aseo abierto en 'Mis aseos'. Se guarda en la URL para que al recargar la
    página o al reiniciarse la app vuelva al mismo aseo (la base valida que
    sea de esta trabajadora)."""
    detail = st.session_state.get(DETAIL_KEY)
    if detail is None:
        raw = st.query_params.get(DETAIL_PARAM, "")
        detail = int(raw) if str(raw).isdigit() else None
        if detail is not None:
            st.session_state[DETAIL_KEY] = detail
    if detail is not None and st.query_params.get(DETAIL_PARAM) != str(detail):
        st.query_params[DETAIL_PARAM] = str(detail)
    return detail
WORKER = None  # trabajadora autenticada en esta ejecución
PAGES = {}


def window_head(row):
    """Encabezado de la tarjeta: día del aseo y su ventana de trabajo."""
    w = aseo.cleaning_window(row)
    day = aseo.fecha_larga(row["service_date"])
    span = f"de {w['start_time']} a {w['deadline_time']}" if w["same_day"] else f"desde {w['start_time']}"
    return f"Aseo: {day} · {span}"


def window_html(row):
    """Encabezado con la pastilla «Urgente» si el siguiente huésped llega ese día."""
    urgent = aseo.cleaning_window(row)["same_day"]
    return (f'<div class="job-date">{esc(window_head(row))}'
            + (' <span class="pill danger">Urgente</span>' if urgent else "")
            + "</div>")


def arrival_fact(row):
    w = aseo.cleaning_window(row)
    if not w["deadline_date"]:
        return ("Llega huésped", "Sin próximo ingreso")
    when = aseo.fecha_larga(w["deadline_date"]).split(" de ")[0]
    return ("Llega huésped", f"{when}, {w['deadline_time']}")


def esc(value):
    return escape("" if value is None else str(value))


def metrics(items, accent_first=False):
    html = "".join(
        f'<div class="p-metric{" accent" if accent_first and i == 0 else ""}">'
        f"<span>{esc(label)}</span><b>{esc(value)}</b></div>"
        for i, (label, value) in enumerate(items)
    )
    st.markdown(f'<div class="p-metrics">{html}</div>', unsafe_allow_html=True)


def section(title):
    st.markdown(f'<div class="p-section">{esc(title)}</div>', unsafe_allow_html=True)


def facts(rows):
    body = "".join(
        f"<div><span>{esc(k)}</span><b>{esc(v)}</b></div>" for k, v in rows if v not in (None, "")
    )
    return f'<div class="job-facts">{body}</div>' if body else ""


def instructions_box(title, text):
    if not text:
        return ""
    return f'<div class="job-instr"><strong>{esc(title)}</strong>{esc(text)}</div>'


def stars(score):
    score = int(score or 0)
    return f'<span class="stars" aria-label="{score} de 5">{"★" * score}{"☆" * (5 - score)}</span>'


def assignment_pill(row):
    if row["request_status"] == "cancelada":
        return "Aseo cancelado", "danger"
    status = row["assignment_status"]
    if status == "aprobada":
        if row.get("finished_at"):
            return "Finalizado", "ok"
        if row.get("started_at"):
            return "En proceso", "warn"
        return "Aprobado", "ok"
    if status == "pendiente":
        return "Pendiente de aprobación", "warn"
    return aseo.ASSIGNMENT_STATUS_LABELS.get(status, status), "danger"


# =========================================================
# INICIO DE SESIÓN
# =========================================================

def page_login():
    portada = aseo.portada_data_uri()
    fondo = f"url('{portada}')" if portada else PLUM
    st.markdown(
        f'''<div class="p-login-hero" style="--portada: {fondo}">
            <div class="kicker">🌸 Arriendos · Personal de aseo</div>
            <h1>¡Hola! Qué bueno verte.</h1>
            <p>Ingresa para ver los aseos disponibles y tus servicios.</p>
        </div>''',
        unsafe_allow_html=True,
    )
    notice = st.session_state.pop("login_notice", None)
    if notice:
        st.info(notice)
    with st.container(border=True, key="card_login"):
        with st.form("worker_login", border=False):
            username = st.text_input("Usuario", autocomplete="username", icon=":material/person:",
                                     placeholder="Ej.: maria")
            password = st.text_input("Contraseña", type="password", autocomplete="current-password",
                                     icon=":material/lock:")
            remember = st.checkbox("Mantener la sesión iniciada en este dispositivo", value=True,
                                   help="No la marques en un dispositivo compartido.")
            sent = st.form_submit_button("Ingresar", type="primary", width="stretch")
        if sent:
            try:
                with conexion() as conn:
                    _, token = aseo.authenticate(conn, username, password, remember=remember)
            except aseo.AseoError as exc:
                st.error(str(exc))
            else:
                st.session_state[TOKEN_KEY] = token
                if remember:
                    st.session_state["portal_cookie"] = token
                st.rerun()
        st.caption("¿Olvidaste tu contraseña? Pide a la administración que la restablezca.  \n"
                   "Acceso exclusivo para el personal de aseo autorizado.")


def page_first_password():
    st.markdown(
        '<div class="p-brand">🌸 Arriendos<small>Portal del personal de aseo</small></div>',
        unsafe_allow_html=True,
    )
    st.write("")
    with st.container(border=True, key="card_first_password"):
        st.markdown(f"#### Hola, {esc(WORKER['full_name'].split()[0])}")
        st.write("Antes de continuar, elige tu propia clave.")
        st.caption(
            f"Al menos {aseo.WORKER_MIN_PASSWORD_LENGTH} caracteres, con letras y números."
        )
        password_form("first_password", first=True)
        if st.button("Salir", width="stretch"):
            do_logout()


def password_form(key, first=False):
    """Cambio de clave. En el primer ingreso no se pide la actual (la acaba de escribir)."""
    with st.form(key, clear_on_submit=True):
        current = None
        if not first:
            current = st.text_input("Contraseña actual", type="password",
                                    autocomplete="current-password")
        new = st.text_input("Nueva contraseña", type="password", autocomplete="new-password")
        repeat = st.text_input("Repite la nueva contraseña", type="password", autocomplete="new-password")
        sent = st.form_submit_button("Guardar contraseña", type="primary", width="stretch")
    if sent:
        if new != repeat:
            st.error("Las contraseñas nuevas no coinciden.")
            return
        try:
            with conexion() as conn:
                aseo.change_own_password(conn, WORKER["id"], current, new,
                                         keep_token=st.session_state.get(TOKEN_KEY))
        except aseo.AseoError as exc:
            st.error(str(exc))
        else:
            st.toast("Contraseña actualizada.")
            st.rerun()


def do_logout():
    token = st.session_state.pop(TOKEN_KEY, None)
    with conexion() as conn:
        aseo.logout(conn, token)
    for key in list(st.session_state):
        if key.startswith("portal_") or key.startswith("log_"):
            st.session_state.pop(key, None)
    st.session_state["login_notice"] = "Cerraste sesión."
    st.session_state["portal_clear_cookie"] = True
    st.rerun()


def _cookie_script(token, max_age):
    """Guarda o borra la cookie de sesión en este navegador.

    La cookie solo contiene el token aleatorio; el servidor lo valida (vigencia,
    revocación y cuenta activa) en cada carga.
    """
    st.html(
        "<script>document.cookie = " + json.dumps(f"{COOKIE}={token}; path=/; "
                                                  f"max-age={int(max_age)}; SameSite=Lax")
        + " + (location.protocol === 'https:' ? '; Secure' : '');</script>",
        unsafe_allow_javascript=True,
    )


def bottom_nav():
    """Navegación del portal: arriba en tablet y computador, abajo en celular."""
    with st.container(key="bottom_nav", horizontal=True):
        for key, label in (("inicio", "Inicio"), ("disponibles", "Disponibles"),
                           ("mis", "Mis aseos"), ("ingresos", "Ingresos"),
                           ("calificaciones", "Notas"), ("perfil", "Perfil")):
            st.page_link(PAGES[key], label=label, icon=PAGES[key].icon)


# =========================================================
# INICIO
# =========================================================

def page_inicio():
    today = aseo.today_cl()
    with conexion() as conn:
        available = aseo.available_requests(conn, WORKER["id"])
        mine = aseo.my_assignments(conn, WORKER["id"])
        income = aseo.income_summary(aseo.worker_earnings(conn, WORKER["id"]))
        keys = aseo.my_keys(conn, WORKER["id"])
    groups = aseo.my_assignment_groups(mine, today)
    first = WORKER["full_name"].split()[0]
    st.markdown(
        f'<div class="p-hero"><h1>Hola, {esc(first)}</h1>'
        f"<p>{esc(aseo.fecha_larga(today).capitalize())}</p></div>",
        unsafe_allow_html=True,
    )
    metrics([
        ("Aseos disponibles", len(available)),
        ("Por aprobar", len(groups["Pendientes de aprobación"])),
        ("Próximos aseos", len(groups["Próximos aseos"])),
        ("Pendiente de pago", aseo.money(income["pending"])),
    ], accent_first=True)

    working = groups["En proceso"]
    upcoming = groups["Próximos aseos"]
    if working:
        section("Aseo en proceso")
        my_card(working[0], "home_work")
    if upcoming:
        section("Tu próximo aseo")
        my_card(upcoming[0], "home_next")
    if not working and not upcoming:
        st.info("No tienes aseos aprobados por ahora.")
    if keys:
        section("Llaves en tu poder")
        with st.container(key="grid_keys"):
            for k in keys:
                with st.container(border=True, key=f"card_mykey_{k['department_id']}"):
                    st.markdown(
                        f'''<div class="job-head"><div><div class="job-title">{esc(k['name'])}</div>
                        <div class="job-place">{esc(k['condo'])}</div></div>
                        <span class="pill ok">Las tienes tú</span></div>'''
                        + instructions_box("Nota", k.get("note")),
                        unsafe_allow_html=True,
                    )
                    return_keys_form(k["department_id"], f"home_{k['department_id']}")
    st.write("")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Ver aseos disponibles", type="primary", width="stretch"):
            st.switch_page(PAGES["disponibles"])
    with c2:
        if st.button("Ir a Mis aseos", width="stretch"):
            st.switch_page(PAGES["mis"])


# =========================================================
# ASEOS DISPONIBLES
# =========================================================

def page_disponibles():
    st.markdown('<div class="p-hero"><h1>Aseos disponibles</h1>'
                "<p>Toma los aseos que quieras realizar. La administración confirma "
                "cada asignación.</p></div>", unsafe_allow_html=True)
    with conexion() as conn:
        rows = aseo.available_requests(conn, WORKER["id"])
        hidden = aseo.available_requests(conn, WORKER["id"], dismissed=True)
    if st.button("Actualizar lista", icon=":material/refresh:"):
        st.rerun()
    if not rows:
        st.info("No hay aseos disponibles en este momento. Vuelve a revisar más tarde.")
    else:
        st.caption("En orden de llegada: primero los huéspedes que ingresan antes. "
                   "✓ para tomarlo, ✗ para quitarlo de tu lista.")
    with st.container(key="grid_av"):
        for row in rows:
            with st.container(border=True, key=f"card_av_{row['id']}"):
                free = int(row["free_slots"])
                slots_text = (
                    "1 cupo" if int(row["slots"]) == 1
                    else f"{free} de {int(row['slots'])} cupos libres"
                )
                st.markdown(
                    f"""
                    <div class="job-head">
                        <div>
                            <div class="job-title">{esc(row['department_name'])}</div>
                            <div class="job-place">{esc(row['condo_name'])}</div>
                        </div>
                        <div class="job-price">{esc(aseo.money(row['price']))}</div>
                    </div>
                    {window_html(row)}
                    {facts([
                        arrival_fact(row),
                        ("Huéspedes", row.get("guests")),
                        ("Cupos", slots_text),
                    ])}
                    {instructions_box("Instrucciones", row.get("instructions"))}
                    """,
                    unsafe_allow_html=True,
                )
                with st.container(horizontal=True, key=f"av_actions_{row['id']}"):
                    take = st.button("Tomar aseo", key=f"take_{row['id']}", type="primary",
                                     icon=":material/check:", width="stretch")
                    skip = st.button("No", key=f"skip_{row['id']}", icon=":material/close:",
                                     width="stretch", help="Quitar de mi lista")
                if take:
                    try:
                        with conexion() as conn:
                            aid = aseo.take_request(conn, row["id"], WORKER["id"])
                    except aseo.AseoError as exc:
                        st.error(str(exc))
                    else:
                        open_detail(aid)
                        st.toast("¡Listo! Quedó pendiente de aprobación.")
                        st.switch_page(PAGES["mis"])
                if skip:
                    with conexion() as conn:
                        aseo.dismiss_request(conn, row["id"], WORKER["id"])
                    st.toast("Lo quitaste de tu lista. Puedes recuperarlo abajo.")
                    st.rerun()
    if hidden:
        with st.expander(f"Aseos que quitaste de tu lista ({len(hidden)})"):
            for row in hidden:
                c1, c2 = st.columns([3, 2], vertical_alignment="center")
                c1.markdown(f"**{esc(row['department_name'])}** · {esc(row['condo_name'])}  \n"
                            f"{esc(window_head(row))}")
                if c2.button("Volver a mostrar", key=f"restore_{row['id']}", width="stretch"):
                    with conexion() as conn:
                        aseo.restore_request(conn, row["id"], WORKER["id"])
                    st.rerun()
    st.caption("La dirección y las instrucciones de acceso se muestran cuando la "
               "administración aprueba tu postulación.")


# =========================================================
# MIS ASEOS
# =========================================================

def my_card(row, prefix):
    label, css = assignment_pill(row)
    extra = []
    if row.get("partners"):
        extra.append(("Compartido con", row["partners"]))
    if row["request_status"] == "cancelada":
        extra.append(("Motivo", row.get("request_cancel_reason") or "Cancelado"))
    elif row["assignment_status"] in ("rechazada", "cancelada"):
        extra.append(("Motivo", row.get("decision_note") or row.get("cancel_reason") or "—"))
    with st.container(border=True, key=f"card_{prefix}_{row['assignment_id']}"):
        st.markdown(
            f"""
            <div class="job-head">
                <div>
                    <div class="job-title">{esc(row['department_name'])}</div>
                    <div class="job-place">{esc(row['condo_name'])}</div>
                </div>
                <span class="pill {css}">{esc(label)}</span>
            </div>
            {window_html(row)}
            {facts([arrival_fact(row), ("Precio del servicio", aseo.money(row['price'])), *extra])}
            """,
            unsafe_allow_html=True,
        )
        if st.button("Abrir", key=f"open_{prefix}_{row['assignment_id']}", width="stretch"):
            open_detail(row["assignment_id"])
            if prefix.startswith("home"):
                st.switch_page(PAGES["mis"])
            st.rerun()


def return_keys_form(department_id, key):
    """Formulario para registrar dónde dejó la trabajadora las llaves."""
    with st.popover("Entregué las llaves", icon=":material/key_off:", width="stretch"):
        place = st.selectbox("¿Dónde las dejaste?", aseo.KEY_RETURN_PLACES,
                             format_func=aseo.KEY_HOLDERS.get, key=f"kp_{key}")
        note = st.text_input("Nota (opcional)", key=f"kn_{key}",
                             placeholder="Ej.: se las entregué al conserje Juan")
        if st.button("Confirmar entrega", type="primary", key=f"kb_{key}", width="stretch"):
            try:
                with conexion() as conn:
                    aseo.worker_return_keys(conn, department_id, WORKER["id"], place, note)
            except aseo.AseoError as exc:
                st.error(str(exc))
            else:
                st.toast("Entrega de llaves registrada.")
                st.rerun()


def keys_section(assignment_id):
    """Llaves del departamento de un aseo aprobado: quién las tiene y
    botones para registrar que las recibió o dónde las dejó."""
    with conexion() as conn:
        k = aseo.keys_for_assignment(conn, assignment_id, WORKER["id"])
    if not k:
        return
    if k["mine"]:
        text, css = "Las tienes tú", "ok"
    elif k["holder"] == "trabajadora":
        text, css = f"Las tiene {k['worker_name']}", "warn"
    else:
        text, css = aseo.KEY_HOLDERS.get(k["holder"], k["holder"]), ""
    with st.container(border=True, key=f"card_keys_{assignment_id}"):
        st.markdown(
            f'''<div class="job-head"><div class="job-title">Llaves del departamento</div>
            <span class="pill {css}">{esc(text)}</span></div>'''
            + instructions_box("Nota", k.get("note"))
            + (f'<div class="p-note">Actualizado {esc(aseo.fecha_hora(k["updated_at"]))}</div>'
               if k.get("updated_at") else ""),
            unsafe_allow_html=True,
        )
        if k["mine"]:
            return_keys_form(k["department_id"], f"det_{assignment_id}")
        elif st.button("Recibí las llaves", icon=":material/key:", width="stretch",
                       key=f"keys_in_{assignment_id}"):
            try:
                with conexion() as conn:
                    aseo.worker_receive_keys(conn, assignment_id, WORKER["id"])
            except aseo.AseoError as exc:
                st.error(str(exc))
            else:
                st.toast("Quedó registrado que tienes las llaves.")
                st.rerun()


def page_mis_aseos():
    detail = current_detail()
    if detail:
        with st.container(key="detail_wrap"):
            assignment_detail(int(detail))
        return
    st.markdown('<div class="p-hero"><h1>Mis aseos</h1>'
                "<p>Tus postulaciones, aseos aprobados y el registro de cada servicio.</p></div>",
                unsafe_allow_html=True)
    with conexion() as conn:
        rows = aseo.my_assignments(conn, WORKER["id"])
    groups = aseo.my_assignment_groups(rows, aseo.today_cl())
    options = list(groups)
    choice = st.segmented_control(
        "Sección", options, default="Próximos aseos", key="portal_mis_tab",
        format_func=lambda o: f"{o} ({len(groups[o])})", label_visibility="collapsed",
    ) or "Próximos aseos"
    items = groups[choice]
    if not items:
        st.info("No hay aseos en esta sección.")
    with st.container(key="grid_mis"):
        for row in items:
            my_card(row, f"mis_{choice[:4]}")


def assignment_detail(assignment_id):
    with conexion() as conn:
        row = aseo.get_my_assignment(conn, assignment_id, WORKER["id"])
        logs = aseo.get_logs(conn, assignment_id) if row else None
    if st.button("← Volver a Mis aseos"):
        close_detail()
        st.rerun()
    if not row:
        st.error("No encontramos este aseo.")
        return
    label, css = assignment_pill(row)
    st.markdown(
        f"""
        <div class="job-head" style="margin-top:6px">
            <div>
                <div class="job-title" style="font-size:1.35rem">{esc(row['department_name'])}</div>
                <div class="job-place">{esc(row['condo_name'])}</div>
            </div>
            <span class="pill {css}">{esc(label)}</span>
        </div>
        {window_html(row)}
        """,
        unsafe_allow_html=True,
    )
    approved = row["assignment_status"] == "aprobada" and row["request_status"] != "cancelada"
    info = [
        ("Precio del servicio", aseo.money(row["price"])),
        ("Te corresponde", aseo.money(row["earning_amount"]) if row.get("earning_amount") is not None else "Por definir"),
        arrival_fact(row),
        ("Huéspedes", row.get("guests")),
        ("Tomado el", aseo.fecha_hora(row["taken_at"])),
        ("Cupo", f"{row['slot_number']} de {row['slots']}"),
        ("Compartido con", row.get("partners")),
        ("Inicio", aseo.fecha_hora(row["started_at"]) if row.get("started_at") else None),
        ("Término", aseo.fecha_hora(row["finished_at"]) if row.get("finished_at") else None),
        ("Estado final", row.get("final_status")),
    ]
    if approved:
        info.insert(0, ("Dirección", row.get("address") or "Consulta a la administración"))
    with st.container(border=True, key=f"card_detail_{assignment_id}"):
        st.markdown(
            facts(info)
            + instructions_box("Instrucciones del servicio", row.get("instructions"))
            + (instructions_box("Acceso", row.get("access_instructions")) if approved else "")
            + instructions_box("Observaciones de la administración", row.get("decision_note")),
            unsafe_allow_html=True,
        )
    if row.get("schedule_changed_at") and row["request_status"] != "finalizada":
        st.warning("La fecha o el departamento de este aseo cambió después de publicarse. "
                   "Revisa los datos.")
    if row["request_status"] == "cancelada":
        st.error(f"Este aseo fue cancelado: {row.get('request_cancel_reason') or 'sin detalle'}.")
        return

    if row["assignment_status"] == "pendiente":
        st.info("Tu postulación está pendiente. Te avisaremos cuando la administración la revise.")
        with st.popover("Retirar mi postulación", width="stretch"):
            st.write("El cupo quedará libre para otra persona.")
            if st.button("Sí, retirar", key=f"withdraw_{assignment_id}", type="primary"):
                try:
                    with conexion() as conn:
                        aseo.withdraw_assignment(conn, assignment_id, WORKER["id"])
                except aseo.AseoError as exc:
                    st.error(str(exc))
                else:
                    close_detail()
                    st.toast("Postulación retirada.")
                    st.rerun()
        return
    if not approved:
        return

    keys_section(assignment_id)

    if row.get("finished_at"):
        section("Tu registro del servicio")
        show_logs(logs)
        return

    if not row.get("started_at"):
        if st.button("Iniciar aseo", type="primary", width="stretch",
                     icon=":material/play_arrow:"):
            try:
                with conexion() as conn:
                    aseo.start_service(conn, assignment_id, WORKER["id"])
            except aseo.AseoError as exc:
                st.error(str(exc))
            else:
                st.rerun()

    section("Registro del servicio")
    st.caption("Completa cada sección. Puedes guardar y volver a editar hasta que marques el aseo como terminado.")
    done = {k: bool(logs[k]) for k in ("general", "windows", "laundry")}
    mark = lambda ok: "✓ " if ok else ""
    tabs = st.tabs([
        f"{mark(done['general'])}General",
        f"{mark(done['windows'])}Ventanas",
        f"{mark(done['laundry'])}Sábanas",
        "Terminar",
    ])
    with tabs[0]:
        general_form(assignment_id, logs["general"])
    with tabs[1]:
        windows_form(assignment_id, logs["windows"])
    with tabs[2]:
        laundry_form(assignment_id, logs["laundry"])
    with tabs[3]:
        finish_form(assignment_id, done)


def _save(fn, assignment_id, message, **kwargs):
    try:
        with conexion() as conn:
            fn(conn, assignment_id, WORKER["id"], **kwargs)
    except aseo.AseoError as exc:
        st.error(str(exc))
    else:
        st.toast(message)
        st.rerun()


def general_form(aid, log):
    log = log or {}
    with st.form(f"log_general_{aid}"):
        st.markdown("**Actividades realizadas**")
        selected = []
        cols = st.columns(2)
        for i, activity in enumerate(aseo.GENERAL_ACTIVITIES):
            with cols[i % 2]:
                if st.checkbox(activity, value=activity in (log.get("activities") or []),
                               key=f"log_g_{aid}_{i}"):
                    selected.append(activity)
        other = st.text_input("Otras actividades", value=log.get("other_activities", ""))
        compliance = st.radio(
            "Estado de cumplimiento", aseo.COMPLIANCE_OPTIONS, horizontal=True,
            index=aseo.COMPLIANCE_OPTIONS.index(log["compliance"]) if log.get("compliance") else 0,
        )
        observations = st.text_area("Observaciones", value=log.get("observations", ""))
        problems = st.text_area("Problemas encontrados", value=log.get("problems", ""))
        incidents = st.text_area("Incidencias en el departamento",
                                 value=log.get("incidents", ""),
                                 placeholder="Daños, objetos olvidados, artefactos que no funcionan…")
        if st.form_submit_button("Guardar limpieza general", type="primary", width="stretch"):
            _save(aseo.save_general_log, aid, "Limpieza general guardada.",
                  activities=selected, compliance=compliance, other_activities=other,
                  observations=observations, problems=problems, incidents=incidents)


def windows_form(aid, log):
    log = log or {}
    with st.form(f"log_windows_{aid}"):
        cleaned = st.radio(
            "¿Se limpiaron las ventanas?", aseo.WINDOWS_OPTIONS, horizontal=True,
            index=aseo.WINDOWS_OPTIONS.index(log["windows_cleaned"]) if log.get("windows_cleaned") else 0,
        )
        count = st.number_input("¿Cuántas ventanas limpiaste?", min_value=0, step=1,
                                value=int(log.get("windows_count") or 0),
                                help="Solo si respondiste Sí.")
        pending = st.checkbox("Quedaron ventanas pendientes", value=bool(log.get("pending")))
        pending_detail = st.text_input("¿Cuáles quedaron pendientes y por qué?",
                                       value=log.get("pending_detail", ""))
        problems = st.text_area("Problemas encontrados", value=log.get("problems", ""),
                                placeholder="Vidrio trizado, manilla suelta, sin acceso exterior…")
        observations = st.text_area("Observaciones", value=log.get("observations", ""))
        if st.form_submit_button("Guardar ventanas", type="primary", width="stretch"):
            _save(aseo.save_windows_log, aid, "Registro de ventanas guardado.",
                  windows_cleaned=cleaned, windows_count=count if cleaned == "Sí" else None,
                  pending=pending, pending_detail=pending_detail,
                  problems=problems, observations=observations)


def laundry_form(aid, log):
    log = log or {}
    with st.form(f"log_laundry_{aid}"):
        handled = st.checkbox("Me encargué de sábanas, toallas o lavandería en este aseo",
                              value=bool(log.get("handled", True)))
        st.caption("Si no te correspondió, desmarca la casilla y guarda.")
        c1, c2 = st.columns(2)
        with c1:
            removed = st.checkbox("Retiré sábanas del departamento", value=bool(log.get("sheets_removed")))
        with c2:
            washed = st.checkbox("Lavé las sábanas", value=bool(log.get("sheets_washed")))
        st.markdown("**Juegos de sábanas**")
        c1, c2 = st.columns(2)
        values = {}
        with c1:
            values["sheet_sets_removed"] = st.number_input(
                "Retirados", min_value=0, step=1, value=int(log.get("sheet_sets_removed") or 0))
            values["sheet_sets_to_laundry"] = st.number_input(
                "Enviados a lavandería", min_value=0, step=1, value=int(log.get("sheet_sets_to_laundry") or 0))
        with c2:
            values["sheet_sets_delivered"] = st.number_input(
                "Limpios entregados", min_value=0, step=1, value=int(log.get("sheet_sets_delivered") or 0))
            left = st.number_input(
                "Limpios que quedan disponibles", min_value=0, step=1,
                value=int(log.get("clean_sets_left") or 0))
        st.markdown("**Toallas**")
        c1, c2, c3 = st.columns(3)
        with c1:
            values["towels_removed"] = st.number_input(
                "Retiradas", min_value=0, step=1, value=int(log.get("towels_removed") or 0))
        with c2:
            values["towels_delivered"] = st.number_input(
                "Entregadas", min_value=0, step=1, value=int(log.get("towels_delivered") or 0))
        with c3:
            values["towels_to_laundry"] = st.number_input(
                "A lavandería", min_value=0, step=1, value=int(log.get("towels_to_laundry") or 0))
        other_laundry = st.text_input("Otros textiles enviados a lavandería",
                                      value=log.get("other_textiles_to_laundry", ""),
                                      placeholder="Ej.: 2 cubrecamas, 1 mantel")
        other = st.text_input("Otros elementos textiles", value=log.get("other_textiles", ""),
                              placeholder="Ej.: cortina de baño manchada")
        observations = st.text_area("Observaciones", value=log.get("observations", ""))
        if st.form_submit_button("Guardar sábanas y lavandería", type="primary", width="stretch"):
            _save(aseo.save_laundry_log, aid, "Registro de lavandería guardado.",
                  handled=handled, sheets_removed=removed, sheets_washed=washed,
                  clean_sets_left=left, other_textiles_to_laundry=other_laundry,
                  other_textiles=other, observations=observations, **values)


def finish_form(aid, done):
    labels = {"general": "Limpieza general", "windows": "Ventanas", "laundry": "Sábanas y lavandería"}
    for key, label in labels.items():
        st.markdown(f"{'✅' if done[key] else '⬜'} {label}")
    ready = all(done.values())
    if not ready:
        st.caption("Guarda las tres secciones para poder finalizar.")
    with st.form(f"log_finish_{aid}"):
        final = st.radio("Estado final del servicio", aseo.FINAL_STATUS_OPTIONS)
        notes = st.text_area("Comentario final (opcional)")
        if st.form_submit_button("Marcar aseo como terminado", type="primary",
                                 width="stretch", disabled=not ready):
            _save(aseo.finish_service, aid, "¡Aseo finalizado! Gracias.",
                  final_status=final, final_notes=notes)


def show_logs(logs):
    g, w, l = logs["general"], logs["windows"], logs["laundry"]
    if g:
        with st.container(border=True, key="card_view_general"):
            st.markdown("**Limpieza general** · " + esc(g["compliance"]))
            st.write(", ".join(g["activities"]) or "—")
            for label, key in (("Otras", "other_activities"), ("Observaciones", "observations"),
                               ("Problemas", "problems"), ("Incidencias", "incidents")):
                if g.get(key):
                    st.caption(f"{label}: {g[key]}")
    if w:
        with st.container(border=True, key="card_view_windows"):
            st.markdown(f"**Ventanas** · {esc(w['windows_cleaned'])}"
                        + (f" · {w['windows_count']} limpiadas" if w.get("windows_count") is not None else ""))
            if w.get("pending"):
                st.caption(f"Pendientes: {w['pending_detail']}")
            for label, key in (("Problemas", "problems"), ("Observaciones", "observations")):
                if w.get(key):
                    st.caption(f"{label}: {w[key]}")
    if l:
        with st.container(border=True, key="card_view_laundry"):
            if not l["handled"]:
                st.markdown("**Sábanas y lavandería** · No me correspondió")
            else:
                st.markdown("**Sábanas y lavandería**")
                st.markdown(facts([
                    ("Juegos retirados", l["sheet_sets_removed"]),
                    ("Juegos a lavandería", l["sheet_sets_to_laundry"]),
                    ("Juegos limpios entregados", l["sheet_sets_delivered"]),
                    ("Juegos limpios disponibles", l["clean_sets_left"]),
                    ("Toallas retiradas / entregadas / lavandería",
                     f"{l['towels_removed']} / {l['towels_delivered']} / {l['towels_to_laundry']}"),
                    ("Otros a lavandería", l["other_textiles_to_laundry"]),
                    ("Otros textiles", l["other_textiles"]),
                ]), unsafe_allow_html=True)
            if l.get("observations"):
                st.caption(f"Observaciones: {l['observations']}")


# =========================================================
# MIS INGRESOS
# =========================================================

def page_ingresos():
    st.markdown('<div class="p-hero"><h1>Mis ingresos</h1>'
                "<p>Solo lo generado por tus servicios de aseo.</p></div>",
                unsafe_allow_html=True)
    with conexion() as conn:
        rows = aseo.worker_earnings(conn, WORKER["id"])
    summary = aseo.income_summary(rows)
    metrics([
        ("Dinero generado", aseo.money(summary["generated"])),
        ("Aseos realizados", summary["services_done"]),
        ("Pendiente de pago", aseo.money(summary["pending"])),
        ("Pagado", aseo.money(summary["paid"])),
    ], accent_first=True)
    if summary["upcoming"]:
        st.caption(f"Además tienes {aseo.money(summary['upcoming'])} asignados en aseos que "
                   "aún no terminan; se suman al finalizar el servicio.")
    section("Historial")
    if not rows:
        st.info("Aún no tienes montos asignados. Aparecen cuando la administración define el pago de un aseo.")
    with st.container(key="grid_inc"):
        for row in rows:
            if row["request_status"] == "finalizada":
                label, css = ("Pagado", "ok") if row["payment_id"] else ("Pendiente de pago", "warn")
            elif row["request_status"] == "cancelada":
                label, css = "Aseo cancelado", "danger"
            else:
                label, css = "Por realizar", ""
            with st.container(border=True, key=f"card_inc_{row['earning_id']}"):
                st.markdown(
                    f"""
                    <div class="job-head">
                        <div>
                            <div class="job-title">{esc(row['department_name'])}</div>
                            <div class="job-place">{esc(row['condo_name'])} · Aseo {esc(aseo.fecha_corta(row['service_date']))}</div>
                        </div>
                        <span class="pill {css}">{esc(label)}</span>
                    </div>
                    {facts([
                        ("Precio del servicio", aseo.money(row['price'])),
                        ("Te corresponde", aseo.money(row['amount'])),
                        ("Pagado el", aseo.fecha_hora(row['paid_on']) if row.get('paid_on') else None),
                    ])}
                    """,
                    unsafe_allow_html=True,
                )


# =========================================================
# MIS CALIFICACIONES
# =========================================================

def page_calificaciones():
    st.markdown('<div class="p-hero"><h1>Mis calificaciones</h1>'
                "<p>Evaluaciones de la administración sobre tus aseos.</p></div>",
                unsafe_allow_html=True)
    with conexion() as conn:
        rows = aseo.worker_ratings(conn, WORKER["id"])
    if not rows:
        st.info("Todavía no tienes calificaciones.")
        return
    avg = sum(int(r["score"]) for r in rows) / len(rows)
    metrics([("Promedio", f"{avg:.1f} / 5"), ("Evaluaciones", len(rows))], accent_first=True)
    with st.container(key="grid_rate"):
        for i, row in enumerate(rows):
            with st.container(border=True, key=f"card_rate_{i}"):
                st.markdown(
                    f"""
                    <div class="job-head">
                        <div>
                            <div class="job-title">{esc(row['department_name'])}</div>
                            <div class="job-place">{esc(row['condo_name'])} · Aseo {esc(aseo.fecha_corta(row['service_date']))}</div>
                        </div>
                        {stars(row['score'])}
                    </div>
                    {instructions_box("Aspectos positivos", row.get("positives"))}
                    {instructions_box("Aspectos por mejorar", row.get("improvements"))}
                    {instructions_box("Observaciones", row.get("observations"))}
                    """,
                    unsafe_allow_html=True,
                )


# =========================================================
# MI PERFIL
# =========================================================

def page_perfil():
    st.markdown('<div class="p-hero"><h1>Mi perfil</h1></div>', unsafe_allow_html=True)
    with st.container(border=True, key="card_profile"):
        st.markdown(facts([
            ("Nombre", WORKER["full_name"]),
            ("Usuario", WORKER["username"]),
            ("Correo", WORKER.get("email") or "—"),
            ("Teléfono", WORKER.get("phone") or "—"),
            ("Cuenta creada", aseo.fecha_hora(WORKER["created_at"])),
        ]), unsafe_allow_html=True)
        st.caption("Para cambiar tus datos, habla con la administración.")
    section("Cambiar contraseña")
    password_form("change_password")
    st.write("")
    if st.button("Cerrar sesión", width="stretch", icon=":material/logout:"):
        do_logout()


# =========================================================
# CONTROL DE ACCESO Y NAVEGACIÓN
# =========================================================

def main():
    """Valida la sesión en el servidor en cada carga y muestra las páginas."""
    global WORKER, PAGES
    token = st.session_state.get(TOKEN_KEY)
    from_cookie = False
    if not token and not st.session_state.get("portal_clear_cookie"):
        token = st.context.cookies.get(COOKIE)
        from_cookie = bool(token)
    if token:
        with conexion() as _conn:
            WORKER = aseo.worker_from_session(_conn, token)
        if WORKER is None:
            st.session_state.pop(TOKEN_KEY, None)
            st.session_state["portal_clear_cookie"] = True
            if not from_cookie:
                st.session_state["login_notice"] = "Tu sesión terminó. Ingresa nuevamente."
        else:
            st.session_state[TOKEN_KEY] = token

    # Las páginas se registran siempre, con o sin sesión: así una dirección
    # como /disponibles nunca muestra «Page not found»; sin sesión se ve el
    # inicio de sesión y, al ingresar, se abre la página pedida.
    PAGES = {
        "inicio": st.Page(page_inicio, title="Inicio", icon=":material/home:", default=True),
        "disponibles": st.Page(page_disponibles, title="Aseos disponibles",
                               icon=":material/cleaning_services:", url_path="disponibles"),
        "mis": st.Page(page_mis_aseos, title="Mis aseos", icon=":material/task_alt:",
                       url_path="mis-aseos"),
        "ingresos": st.Page(page_ingresos, title="Mis ingresos", icon=":material/payments:",
                            url_path="ingresos"),
        "calificaciones": st.Page(page_calificaciones, title="Mis calificaciones",
                                  icon=":material/star:", url_path="calificaciones"),
        "perfil": st.Page(page_perfil, title="Mi perfil", icon=":material/person:",
                          url_path="perfil"),
    }
    page = st.navigation(list(PAGES.values()), position="hidden")

    if WORKER is None:
        if st.session_state.pop("portal_clear_cookie", False):
            _cookie_script("", 0)
        page_login()
        st.stop()

    if WORKER["must_change_password"]:
        page_first_password()
        st.stop()

    pending_cookie = st.session_state.pop("portal_cookie", None)
    if pending_cookie:
        _cookie_script(pending_cookie, aseo.REMEMBER_DAYS * 86400)
    bottom_nav()
    page.run()


# Streamlit ejecuta el archivo principal como __main__. Las pruebas pueden
# importar el módulo y llamar a una página sin pasar por la navegación.
if __name__ == "__main__":
    main()
