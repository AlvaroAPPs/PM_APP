"""Exportacion a Word de la Ficha de proyecto con el formato corporativo
(mismo logo, cabecera y estilo de tablas que las actas de reunion)."""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime

from meeting_minutes.docx_service import (
    CONTENT_TYPES_XML,
    DOCUMENT_RELS_XML,
    HEADER_RELS_XML,
    LOGO_IMAGE_DOCX_PATH,
    LOGO_IMAGE_PATH,
    RELS_XML,
    _content_paragraphs,
    _empty_p,
    _filename_part,
    _header_xml,
    _p,
    _section_properties_xml,
    _tc,
    _tc_pr_xml,
    _text_run,
)

T = {"modified": "Fecha de corte"}

OOS_STATUS_LABELS = {
    "VALORANDO": "Valorando",
    "PENDIENTE": "Pendiente aceptación",
    "ACEPTADO": "Aceptado",
    "RECHAZADO": "Rechazado",
}
CAUSE_LABELS = {"CLIENTE": "Cliente", "MECALUX": "Mecalux", "TERCEROS": "Terceros"}
LOG_TYPE_LABELS = {"HECHO": "Hecho", "DECISION": "Decisión", "RIESGO": "Riesgo", "CAMBIO": "Cambio"}
WORK_TYPE_LABELS = {"DESARROLLO": "Desarrollo", "PEM": "PEM"}
SCOPE_TITLES = {"DEV": "Horas proyecto", "LICENSE": "Licencias y módulos", "HARDWARE": "Hardware"}
ACCENT = "1F3A5F"
FULL_WIDTH = 9360


def _fmt_hours(value: object) -> str:
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return text[:-2] if text.endswith(",0") else text


def _fmt_date(value: object) -> str:
    if not value:
        return ""
    if isinstance(value, (date, datetime)):
        return value.strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def _clean(value: object) -> str:
    text = str(value or "").strip()
    return "" if text.lower() in ("nan", "none", "null") else text


def _code(prefix: str, seq: object) -> str:
    try:
        return f"{prefix}-{int(seq):02d}"
    except (TypeError, ValueError):
        return ""


def _heading(text: str, level: int = 1) -> str:
    size = 28 if level == 1 else 24
    border = (
        f'<w:pBdr><w:bottom w:val="single" w:sz="8" w:space="1" w:color="{ACCENT}"/></w:pBdr>' if level == 1 else ""
    )
    return (
        f'<w:p><w:pPr><w:keepNext/>{border}<w:spacing w:before="240" w:after="120"/></w:pPr>'
        f'<w:r><w:rPr><w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="{size}"/></w:rPr>'
        f'<w:t xml:space="preserve">{_escape(text)}</w:t></w:r></w:p>'
    )


def _escape(text: object) -> str:
    from xml.sax.saxutils import escape

    return escape(str(text or ""))


def _multiline_tc(content: str, *, width: int) -> str:
    paragraphs = _content_paragraphs(content) or [_empty_p()]
    if not any(p != _empty_p() for p in paragraphs):
        paragraphs = [_empty_p()]
    return f"<w:tc><w:tcPr>{_tc_pr_xml(width=width)}</w:tcPr>{''.join(paragraphs)}</w:tc>"


def _header_row(labels: list[tuple[str, int]]) -> str:
    cells = "".join(_tc(label, width=width, bold=True, shaded=True) for label, width in labels)
    # keepNext: la cabecera nunca se queda sola al final de una pagina
    cells = cells.replace("<w:p>", "<w:p><w:pPr><w:keepNext/></w:pPr>")
    # Repetir la fila de cabecera en cada pagina
    return f"<w:tr><w:trPr><w:tblHeader/></w:trPr>{cells}</w:tr>"


def _data_table(columns: list[tuple[str, int]], rows: list[list[str]], multiline: set[int] | None = None) -> str:
    multiline = multiline or set()
    xml_rows = [_header_row(columns)]
    for values in rows:
        cells = []
        for index, (value, (_, width)) in enumerate(zip(values, columns)):
            cells.append(_multiline_tc(value, width=width) if index in multiline else _tc(value, width=width))
        xml_rows.append(f"<w:tr><w:trPr><w:cantSplit/></w:trPr>{''.join(cells)}</w:tr>")
    return _fixed_table(xml_rows, [w for _, w in columns])


def _fixed_table(rows: list[str], widths: list[int]) -> str:
    """Tabla con anchos de columna fijos: un texto largo sin espacios hace
    que Word estreche las demas columnas si se deja el ajuste automatico."""
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    border = 'w:val="single" w:sz="4" w:space="0" w:color="808080"'
    return (
        "<w:tbl><w:tblPr>"
        f'<w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblLayout w:type="fixed"/>'
        f"<w:tblBorders><w:top {border}/><w:left {border}/><w:bottom {border}/><w:right {border}/>"
        f"<w:insideH {border}/><w:insideV {border}/></w:tblBorders>"
        f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows)}</w:tbl>"
    )


def _empty_notice(text: str = "Sin registros.") -> str:
    return f"<w:p>{_text_run(text, italic=True)}</w:p>"


def _comment_block(parts: list[str], comment: str | None) -> None:
    if comment and comment.strip():
        parts.append(_p("Comentarios", bold=True))
        parts.extend(_content_paragraphs(comment))


def _has_content(row: dict, fields: tuple[str, ...]) -> bool:
    return any(str(row.get(f) or "").strip() for f in fields)


def _kv_table(pairs: list[tuple[str, str, str, str]]) -> str:
    rows = []
    for label_a, value_a, label_b, value_b in pairs:
        rows.append(
            "<w:tr>"
            + _tc(label_a, width=1900, bold=True, shaded=True)
            + _tc(value_a, width=2780)
            + _tc(label_b, width=1900, bold=True, shaded=True)
            + _tc(value_b, width=2780)
            + "</w:tr>"
        )
    return _fixed_table(rows, [1900, 2780, 1900, 2780])


def build_project_sheet_filename(project: dict, today: date | None = None) -> str:
    today = today or date.today()
    code = _filename_part(project.get("project_code"), "Proyecto")
    name = _filename_part(project.get("project_name"), "Proyecto")
    return f"Ficha_{code}_{name}_{today.strftime('%Y%m%d')}.docx"


def build_project_sheet_body(data: dict) -> list[str]:
    project = data.get("project") or {}
    summary = data.get("summary") or {}
    comments = data.get("comments") or {}
    sold = summary.get("sold_hours") or {}
    oos_hours = summary.get("oos_hours") or {}
    parts: list[str] = []

    parts.append(
        f'<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:after="200"/></w:pPr>'
        f'<w:r><w:rPr><w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="36"/></w:rPr>'
        f'<w:t xml:space="preserve">Ficha de proyecto</w:t></w:r></w:p>'
    )
    parts.append(
        _kv_table(
            [
                ("Proyecto", f"{project.get('project_code') or ''} · {project.get('project_name') or ''}", "Cliente", _clean(project.get("client"))),
                ("Project manager", _clean(project.get("project_manager")), "Consultor", _clean(project.get("consultant"))),
                ("Fase", _clean(project.get("order_phase")), "Avance", f"{_fmt_hours(summary.get('progress'))} %" if summary.get("progress") is not None else ""),
                ("Oferta", _clean(project.get("offer_code")), "Datos ALL", project.get("snapshot_label") or ""),
            ]
        )
    )
    parts.append(_empty_p())

    parts.append(_heading("Resumen de horas", 2))
    parts.append(
        _kv_table(
            [
                ("Vendidas normales (N)", _fmt_hours(sold.get("normal")), "Vendidas festivas (E)", _fmt_hours(sold.get("holiday"))),
                ("Vendidas total", _fmt_hours(sold.get("total")), "Horas reales", _fmt_hours(summary.get("real_hours"))),
                ("Desarrollo", _fmt_hours(summary.get("development_hours")), "Hypercare (PEM)", _fmt_hours(summary.get("hypercare_hours"))),
                ("Fuera de alcance aceptado", _fmt_hours(oos_hours.get("ACEPTADO")), "Fuera de alcance en curso", _fmt_hours(summary.get("oos_open_hours"))),
                ("Horas desviadas registradas", _fmt_hours(summary.get("deviation_hours")), "Desviación real (app)", _fmt_hours(summary.get("real_deviation_hours"))),
            ]
        )
    )

    roles = data.get("roles") or []
    if roles:
        parts.append(_heading("Horas por rol", 2))
        parts.append(
            _data_table(
                [("Rol", 1440), ("Asignadas", 1300), ("% asignado", 1260), ("Consumidas", 1500), ("Restantes", 1300), ("Avance", 1100), ("Desviación", 1460)],
                [
                    [
                        r.get("label") or "",
                        _fmt_hours(r.get("assigned")),
                        f"{_fmt_hours(r.get('assigned_pct'))} %",
                        _fmt_hours(r.get("consumed")),
                        _fmt_hours(r.get("remaining")),
                        f"{_fmt_hours(r.get('progress'))} %" if r.get("progress") is not None else "",
                        f"{_fmt_hours(r.get('deviation_pct'))} %" if r.get("deviation_pct") is not None else "",
                    ]
                    for r in roles
                ],
            )
        )

    # 1) Alcance
    parts.append(_heading("1. Alcance"))
    _comment_block(parts, comments.get("SCOPE"))
    scope = data.get("scope") or []
    for kind, title in SCOPE_TITLES.items():
        parts.append(_heading(title, 2))
        if kind == "DEV":
            lines = [r for r in scope if r.get("kind") == kind and _has_content(r, ("name", "comment", "hours_n", "hours_e"))]
        else:
            lines = [r for r in scope if r.get("kind") == kind and _has_content(r, ("name", "comment", "quantity"))]
        if lines and kind == "DEV":
            project_hours = summary.get("project_hours") or {}
            rows = [
                [
                    r.get("name") or "",
                    _fmt_hours(r.get("hours_n")),
                    _fmt_hours(r.get("hours_e")),
                    WORK_TYPE_LABELS.get(r.get("work_type"), ""),
                    r.get("comment") or "",
                ]
                for r in lines
            ]
            rows.append(["Total horas proyecto", _fmt_hours(project_hours.get("normal")), _fmt_hours(project_hours.get("holiday")),
                         f"{_fmt_hours(project_hours.get('total'))} h", ""])
            parts.append(
                _data_table([("Nombre", 3000), ("N", 900), ("E", 900), ("PEM / Desarrollo", 1500), ("Comentarios", 3060)], rows, multiline={4})
            )
        elif lines:
            rows = [[r.get("name") or "", _fmt_hours(r.get("quantity")), r.get("comment") or ""] for r in lines]
            parts.append(_data_table([("Nombre", 3800), ("Cantidad", 1200), ("Comentarios", 4360)], rows, multiline={2}))
        else:
            parts.append(_empty_notice())
        _comment_block(parts, comments.get(kind))

    # 2) Fuera de alcance
    parts.append(_heading("2. Fuera de alcance"))
    oos = [r for r in data.get("oos") or [] if _has_content(r, ("title", "comment", "hours"))]
    if oos:
        rows = [
            [
                _code("FA", r.get("seq")),
                r.get("title") or "",
                OOS_STATUS_LABELS.get(r.get("status"), r.get("status") or ""),
                _fmt_hours(r.get("hours")),
                r.get("comment") or "",
                r.get("order_number") or "",
            ]
            for r in oos
        ]
        parts.append(
            _data_table(
                [("Nº", 800), ("Título", 2400), ("Estado", 1500), ("Horas", 900), ("Comentario", 2560), ("Nº orden", 1200)],
                rows,
                multiline={4},
            )
        )
    else:
        parts.append(_empty_notice())
    _comment_block(parts, comments.get("OOS"))

    # 3) Desviaciones
    parts.append(_heading("3. Desviaciones"))
    deviations = [r for r in data.get("deviation") or [] if _has_content(r, ("title", "description", "hours"))]
    oos_codes = {r.get("id"): _code("FA", r.get("seq")) for r in data.get("oos") or []}
    if deviations:
        rows = []
        for r in deviations:
            title = r.get("title") or ""
            linked = oos_codes.get(r.get("out_of_scope_id"))
            if linked:
                title = f"{title} (→ {linked})"
            rows.append(
                [
                    _code("DV", r.get("seq")),
                    title,
                    r.get("description") or "",
                    r.get("responsible") or "",
                    CAUSE_LABELS.get(r.get("cause"), ""),
                    _fmt_hours(r.get("hours")),
                ]
            )
        parts.append(
            _data_table(
                [("Nº", 800), ("Título", 2000), ("Descripción", 3260), ("Responsable", 1400), ("Causa", 1000), ("Horas", 900)],
                rows,
                multiline={2},
            )
        )
    else:
        parts.append(_empty_notice())
    _comment_block(parts, comments.get("DEVIATION"))

    # 4) Bitacora (orden cronologico)
    parts.append(_heading("4. Bitácora"))
    log = [r for r in data.get("log") or [] if _has_content(r, ("title", "description", "decisions_actions"))]
    log.sort(key=lambda r: (str(r.get("entry_date") or ""), r.get("id") or 0))
    if log:
        rows = [
            [
                _fmt_date(r.get("entry_date")),
                f"{r.get('title') or ''}\n[{LOG_TYPE_LABELS.get(r.get('entry_type'), '')}]",
                r.get("description") or "",
                r.get("decisions_actions") or "",
            ]
            for r in log
        ]
        parts.append(
            _data_table(
                [("Fecha", 1400), ("Título", 2100), ("Descripción", 3060), ("Decisiones / Acciones", 2800)],
                rows,
                multiline={1, 2, 3},
            )
        )
    else:
        parts.append(_empty_notice())
    _comment_block(parts, comments.get("LOG"))
    return parts


def build_project_sheet_docx(data: dict) -> bytes:
    project = data.get("project") or {}
    label = " · ".join(p for p in ("Ficha de proyecto", project.get("project_code"), project.get("project_name")) if p)
    header_xml = _header_xml(T, label)
    body_parts = build_project_sheet_body(data)
    # Word exige un parrafo tras la ultima tabla; lo hacemos de altura minima
    # para que no salte a una pagina nueva cuando la anterior va justa.
    body_parts.append(
        '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/>'
        '<w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>'
    )
    body_parts.append(_section_properties_xml())
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f"<w:body>{''.join(body_parts)}</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOCUMENT_RELS_XML)
        zf.writestr("word/_rels/header1.xml.rels", HEADER_RELS_XML)
        zf.write(LOGO_IMAGE_PATH, LOGO_IMAGE_DOCX_PATH)
        zf.writestr("word/header1.xml", header_xml)
        zf.writestr("word/document.xml", document_xml)
    return buffer.getvalue()
