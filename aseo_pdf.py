"""PDF de liquidación para el personal de aseo (sin Streamlit).

Mismo diseño que la liquidación de propietarios de app.py
(owner_liquidation_pdf): portada con datos, tabla de detalle y total.
"""

import re
from html import escape
from io import BytesIO

import aseo


def pending_services(items):
    """Agrupa los montos pendientes en una fila por aseo, del más antiguo al
    más nuevo. ``items`` acepta las filas de unpaid_earnings, unpaid_extras y
    worker_earnings (ya filtradas por pendientes)."""
    services = {}
    for item in items:
        kind = item.get("extra_kind") or item.get("kind") or "aseo"
        row = services.setdefault(item["request_id"], {
            "request_id": item["request_id"], "service_date": item["service_date"],
            "condo_name": item["condo_name"], "department_name": item["department_name"],
            "amounts": {}, "total": 0,
        })
        amount = int(item["amount"] or 0)
        row["amounts"][kind] = row["amounts"].get(kind, 0) + amount
        row["total"] += amount
    return sorted(services.values(),
                  key=lambda s: (str(s["service_date"]), s["request_id"]))


def pending_filename(worker_name, issued):
    slug = re.sub(r"[^a-z0-9]+", "_", aseo._sin_tildes(worker_name).lower()).strip("_")
    return f"liquidacion_aseo_{slug}_{issued.isoformat()}.pdf"


def pending_statement_pdf(worker_name, items, issued):
    """Liquidación de todo lo pendiente de pago de una trabajadora."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    services = pending_services(items)
    kinds = ["aseo", *aseo.EXTRA_KINDS]
    totals = {k: sum(s["amounts"].get(k, 0) for s in services) for k in kinds}
    grand_total = sum(s["total"] for s in services)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=19 * mm, rightMargin=19 * mm,
        topMargin=20 * mm, bottomMargin=18 * mm,
        title=f"Liquidación de aseos - {worker_name}",
        author="Administración de arriendos",
    )
    dark = colors.HexColor("#26212A")
    muted = colors.HexColor("#77717A")
    accent = colors.HexColor("#B83272")
    light = colors.HexColor("#FAF1F6")
    normal = ParagraphStyle("aseo_normal", fontName="Helvetica", fontSize=9.5,
                            leading=14, textColor=dark)
    small = ParagraphStyle("aseo_small", parent=normal, fontSize=8.5, leading=12,
                           textColor=muted)
    title = ParagraphStyle("aseo_title", parent=normal, fontName="Helvetica-Bold",
                           fontSize=19, leading=24)
    section = ParagraphStyle("aseo_section", parent=normal, fontName="Helvetica-Bold",
                             fontSize=10.5, spaceAfter=8)
    right = ParagraphStyle("aseo_right", parent=normal, alignment=TA_RIGHT)
    row = ParagraphStyle("aseo_row", parent=normal, fontSize=9, leading=13)
    bold = ParagraphStyle("aseo_bold", parent=row, fontName="Helvetica-Bold")
    amount = ParagraphStyle("aseo_amount", parent=row, alignment=TA_RIGHT)
    amount_bold = ParagraphStyle("aseo_amount_bold", parent=amount, fontName="Helvetica-Bold")
    head = ParagraphStyle("aseo_head", parent=bold, fontSize=8, textColor=accent)
    head_right = ParagraphStyle("aseo_head_right", parent=head, alignment=TA_RIGHT)
    total_left = ParagraphStyle("aseo_total", parent=bold, fontSize=11, leading=15)
    total_right = ParagraphStyle("aseo_total_right", parent=total_left, alignment=TA_RIGHT,
                                 textColor=accent)

    information = [("Trabajadora", worker_name), ("Fecha de emisión", aseo.fecha_hora(issued)),
                   ("Aseos incluidos", len(services))]
    if services:
        first, last = (aseo.fecha_hora(aseo._as_date(s["service_date"]))
                       for s in (services[0], services[-1]))
        information.append(("Período", first if first == last else f"{first} - {last}"))
    info = Table(
        [[Paragraph(f"<b>{label}</b>", normal), Paragraph(escape(str(value)), right)]
         for label, value in information],
        colWidths=[70 * mm, 102 * mm], hAlign="LEFT",
    )
    info.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, -1), (-1, -1), .6, colors.HexColor("#E3D8DF")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))

    def cell(value):
        return aseo.money(value) if value else "-"

    lines = [[Paragraph("FECHA", head), Paragraph("DEPARTAMENTO", head)]
             + [Paragraph(aseo.EXTRA_KINDS.get(k, "Aseo").upper(), head_right) for k in kinds]
             + [Paragraph("TOTAL", head_right)]]
    for s in services:
        lines.append(
            [Paragraph(aseo.fecha_hora(aseo._as_date(s["service_date"])), row),
             Paragraph(f"<b>{escape(str(s['department_name'] or ''))}</b><br/>"
                       f"<font size='8' color='#77717A'>{escape(str(s['condo_name'] or ''))}</font>",
                       row)]
            + [Paragraph(cell(s["amounts"].get(k)), amount) for k in kinds]
            + [Paragraph(aseo.money(s["total"]), amount_bold)])
    lines.append([Paragraph("Subtotales", bold), ""]
                 + [Paragraph(cell(totals[k]), amount_bold) for k in kinds]
                 + [Paragraph(aseo.money(grand_total), amount_bold)])
    lines.append([Paragraph("TOTAL PENDIENTE DE PAGO", total_left), "", "", "",
                  Paragraph(aseo.money(grand_total), total_right), ""])
    table = Table(lines, colWidths=[w * mm for w in (23, 53, 24, 24, 24, 24)],
                  hAlign="LEFT", repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), light),
        ("BACKGROUND", (0, -1), (-1, -1), light),
        ("LINEABOVE", (0, -1), (-1, -1), 1, accent),
        ("SPAN", (0, -2), (1, -2)),
        ("SPAN", (0, -1), (3, -1)),
        ("SPAN", (4, -1), (5, -1)),
        ("NOSPLIT", (0, -3), (-1, -1)),  # el total nunca queda solo en otra página
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 1), (-1, -3), .35, colors.HexColor("#E8E2E5")),
    ]))

    def footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#E4DCE1"))
        canvas.line(19 * mm, 15 * mm, 191 * mm, 15 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(muted)
        canvas.drawString(19 * mm, 11 * mm, "Arriendos temporales · Liquidación de aseos")
        canvas.drawRightString(191 * mm, 11 * mm, f"Página {document.page}")
        canvas.restoreState()

    doc.build([
        Paragraph("LIQUIDACIÓN DE ASEOS", title),
        Spacer(1, 4 * mm),
        Paragraph("Detalle de los aseos realizados y pendientes de pago", small),
        Spacer(1, 10 * mm),
        info,
        Spacer(1, 10 * mm),
        Paragraph("DETALLE POR ASEO", section),
        table,
        Spacer(1, 11 * mm),
        Paragraph("Documento interno de liquidación. No constituye boleta ni factura "
                  "tributaria, ni comprobante de pago.", small),
    ], onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
