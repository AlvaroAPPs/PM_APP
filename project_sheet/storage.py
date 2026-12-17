"""Ficha de proyecto: alcance, fuera de alcance, desviaciones y bitacora.

Es un documento vivo que mantiene el PM durante toda la vida del proyecto.
Vive en sus propias tablas, ligadas a `projects.id`, y nunca escribe en los
datos importados de OTS/AllOrders: las importaciones no pueden pisar lo que
escribe el PM. Al pasar el proyecto a historicos la ficha se conserva
(queda en solo lectura) porque es justo el documento que se archiva.

Cada coleccion editable se describe en COLLECTIONS: tabla, campos
editables y como se validan. Asi el router expone un CRUD generico y
anadir un campo nuevo es tocar una sola linea aqui.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import psycopg

SCOPE_KINDS = ("DEV", "LICENSE", "HARDWARE")  # DEV = "Horas proyecto"
# Tipo de las lineas de Horas proyecto: Desarrollo suma en "Desarrollo" y PEM en "Hypercare".
WORK_TYPES = ("DESARROLLO", "PEM")
OOS_STATUSES = ("VALORANDO", "PENDIENTE", "ACEPTADO", "RECHAZADO")
DEVIATION_CAUSES = ("CLIENTE", "MECALUX", "TERCEROS")
LOG_TYPES = ("HECHO", "DECISION", "RIESGO", "CAMBIO")
COMMENT_SECTIONS = ("SCOPE", "DEV", "LICENSE", "HARDWARE", "OOS", "DEVIATION", "LOG")

# Un fuera de alcance que lleva mas de estos dias esperando respuesta del cliente genera aviso.
OOS_PENDING_WARNING_DAYS = 30
# Margen (horas) a partir del cual la desviacion real no explicada genera aviso.
UNEXPLAINED_DEVIATION_TOLERANCE_H = 8.0


@dataclass(frozen=True)
class Collection:
    table: str
    # campo -> tipo: text | number | date | choice:<A,B> | int
    fields: dict[str, str]
    order_by: str
    numbered: bool = False  # tiene Nº correlativo por proyecto (columna seq)
    defaults: dict[str, object] = field(default_factory=dict)


COLLECTIONS: dict[str, Collection] = {
    "scope": Collection(
        table="project_sheet_scope_lines",
        fields={
            "kind": "choice:" + ",".join(SCOPE_KINDS),
            "name": "text",
            "quantity": "number",  # licencias y hardware
            "hours_n": "number",  # horas proyecto: normales
            "hours_e": "number",  # horas proyecto: festivas
            "work_type": "choice:" + ",".join(WORK_TYPES),
            "comment": "text",
        },
        order_by="kind, position, id",
    ),
    "oos": Collection(
        table="project_sheet_out_of_scope",
        fields={
            "title": "text",
            "status": "choice:" + ",".join(OOS_STATUSES),
            "hours": "number",
            "comment": "text",
            "order_number": "text",
            "detected_on": "date",
        },
        order_by="seq, id",
        numbered=True,
        defaults={"status": "VALORANDO"},
    ),
    "deviation": Collection(
        table="project_sheet_deviations",
        fields={
            "title": "text",
            "description": "text",
            "responsible": "text",
            "cause": "choice:" + ",".join(DEVIATION_CAUSES),
            "hours": "number",
            "deviation_date": "date",
            "out_of_scope_id": "int",
        },
        order_by="seq, id",
        numbered=True,
    ),
    "log": Collection(
        table="project_sheet_log_entries",
        fields={
            "entry_date": "date",
            "entry_type": "choice:" + ",".join(LOG_TYPES),
            "title": "text",
            "description": "text",
            "decisions_actions": "text",
        },
        order_by="entry_date DESC, id DESC",
        defaults={"entry_type": "HECHO"},
    ),
}


def ensure_project_sheet_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS project_sheet_scope_lines (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('DEV', 'LICENSE', 'HARDWARE')),
            name TEXT NOT NULL DEFAULT '',
            quantity NUMERIC,
            comment TEXT NOT NULL DEFAULT '',
            position INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_sheet_scope_project ON project_sheet_scope_lines (project_id, kind, position);
        ALTER TABLE project_sheet_scope_lines
            ADD COLUMN IF NOT EXISTS hours_n NUMERIC,
            ADD COLUMN IF NOT EXISTS hours_e NUMERIC,
            ADD COLUMN IF NOT EXISTS work_type TEXT NOT NULL DEFAULT 'DESARROLLO'
                CHECK (work_type IN ('DESARROLLO', 'PEM'));
        -- Las lineas creadas antes de separar N/E guardaban las horas en quantity.
        UPDATE project_sheet_scope_lines
        SET hours_n = quantity, quantity = NULL
        WHERE kind = 'DEV' AND hours_n IS NULL AND quantity IS NOT NULL;

        CREATE TABLE IF NOT EXISTS project_sheet_out_of_scope (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'VALORANDO'
                CHECK (status IN ('VALORANDO', 'PENDIENTE', 'ACEPTADO', 'RECHAZADO')),
            hours NUMERIC,
            comment TEXT NOT NULL DEFAULT '',
            order_number TEXT NOT NULL DEFAULT '',
            detected_on DATE NOT NULL DEFAULT CURRENT_DATE,
            status_changed_on DATE NOT NULL DEFAULT CURRENT_DATE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, seq)
        );

        CREATE TABLE IF NOT EXISTS project_sheet_deviations (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            responsible TEXT NOT NULL DEFAULT '',
            cause TEXT CHECK (cause IS NULL OR cause IN ('CLIENTE', 'MECALUX', 'TERCEROS')),
            hours NUMERIC,
            deviation_date DATE DEFAULT CURRENT_DATE,
            out_of_scope_id BIGINT REFERENCES project_sheet_out_of_scope(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, seq)
        );

        CREATE TABLE IF NOT EXISTS project_sheet_log_entries (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            entry_date DATE NOT NULL DEFAULT CURRENT_DATE,
            entry_type TEXT NOT NULL DEFAULT 'HECHO' CHECK (entry_type IN ('HECHO', 'DECISION', 'RIESGO', 'CAMBIO')),
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            decisions_actions TEXT NOT NULL DEFAULT '',
            meeting_minutes_id BIGINT REFERENCES meeting_minutes(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_sheet_log_project ON project_sheet_log_entries (project_id, entry_date);

        CREATE TABLE IF NOT EXISTS project_sheet_comments (
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            section TEXT NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, section)
        );
        """
    )


def _num(value: object) -> float:
    try:
        return float(value) if value is not None and value != "" else 0.0
    except (TypeError, ValueError):
        return 0.0


def _opt_num(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def sheet_code(prefix: str, seq: object) -> str:
    try:
        return f"{prefix}-{int(seq):02d}"
    except (TypeError, ValueError):
        return f"{prefix}-?"


def compute_sold_hours(latest: dict | None) -> dict:
    """Horas vendidas segun Sales ALL: N = normales, E = festivas."""
    latest = latest or {}
    normal = _opt_num(latest.get("ordered_n"))
    holiday = _opt_num(latest.get("ordered_e"))
    total = _opt_num(latest.get("ordered_total"))
    if total is None and (normal is not None or holiday is not None):
        total = (normal or 0.0) + (holiday or 0.0)
    return {"normal": normal, "holiday": holiday, "total": total}


def compute_real_deviation_hours(latest: dict | None) -> float | None:
    """Horas de desviacion que calcula la app (reales - teoricas)."""
    latest = latest or {}
    stored = _opt_num(latest.get("desviacion_h"))
    if stored is not None:
        return stored
    real = _opt_num(latest.get("real_hours"))
    theoretical = _opt_num(latest.get("horas_teoricas"))
    if real is None or theoretical is None:
        return None
    return real - theoretical


def compute_summary(latest: dict | None, scope: list[dict], oos: list[dict], deviations: list[dict], today: date | None = None) -> dict:
    """KPIs e indicadores de la ficha y avisos (nunca bloqueantes)."""
    today = today or date.today()
    sold = compute_sold_hours(latest)

    project_lines = [r for r in scope if r.get("kind") == "DEV"]
    project_n = sum(_num(r.get("hours_n")) for r in project_lines)
    project_e = sum(_num(r.get("hours_e")) for r in project_lines)
    by_type = {work_type: 0.0 for work_type in WORK_TYPES}
    for row in project_lines:
        by_type[row.get("work_type") or "DESARROLLO"] += _num(row.get("hours_n")) + _num(row.get("hours_e"))
    dev_hours = by_type["DESARROLLO"]
    hypercare_hours = by_type["PEM"]
    project_hours = project_n + project_e
    oos_hours = {status: 0.0 for status in OOS_STATUSES}
    oos_count = {status: 0 for status in OOS_STATUSES}
    for row in oos:
        status = row.get("status") or "VALORANDO"
        oos_hours[status] = oos_hours.get(status, 0.0) + _num(row.get("hours"))
        oos_count[status] = oos_count.get(status, 0) + 1
    oos_open_hours = oos_hours["VALORANDO"] + oos_hours["PENDIENTE"]

    deviation_hours = sum(_num(r.get("hours")) for r in deviations)
    deviation_by_cause = {cause: 0.0 for cause in (*DEVIATION_CAUSES, "SIN_CAUSA")}
    for row in deviations:
        deviation_by_cause[row.get("cause") or "SIN_CAUSA"] += _num(row.get("hours"))

    real_deviation = compute_real_deviation_hours(latest)
    unexplained = None
    if real_deviation is not None:
        unexplained = real_deviation - deviation_hours

    warnings: list[dict] = []

    def warn(level: str, section: str, text: str) -> None:
        warnings.append({"level": level, "section": section, "text": text})

    for label, planned, sold_value in (
        ("normales (N)", project_n, sold["normal"]),
        ("festivas (E)", project_e, sold["holiday"]),
    ):
        if sold_value is not None and planned > sold_value + 0.01:
            warn(
                "warning",
                "scope",
                f"Las horas proyecto {label} suman {planned:g} h y superan las vendidas ({sold_value:g} h).",
            )
    for row in oos:
        code = sheet_code("FA", row.get("seq"))
        if row.get("status") == "ACEPTADO" and not str(row.get("order_number") or "").strip():
            warn("warning", "oos", f"{code} está aceptado pero no tiene Nº de orden.")
        if row.get("status") in ("ACEPTADO", "PENDIENTE") and row.get("hours") in (None, ""):
            warn("info", "oos", f"{code} no tiene horas valoradas.")
        if row.get("status") == "PENDIENTE":
            changed = row.get("status_changed_on")
            if isinstance(changed, str):
                try:
                    changed = date.fromisoformat(changed)
                except ValueError:
                    changed = None
            if isinstance(changed, date) and (today - changed).days > OOS_PENDING_WARNING_DAYS:
                warn(
                    "warning",
                    "oos",
                    f"{code} lleva {(today - changed).days} días pendiente de aceptación del cliente.",
                )
    for row in deviations:
        code = sheet_code("DV", row.get("seq"))
        if str(row.get("title") or "").strip() and not str(row.get("responsible") or "").strip():
            warn("info", "deviation", f"{code} no tiene responsable.")
    if unexplained is not None and unexplained > UNEXPLAINED_DEVIATION_TOLERANCE_H:
        warn(
            "warning",
            "deviation",
            f"La desviación real del proyecto es de {real_deviation:.1f} h y las desviaciones registradas "
            f"suman {deviation_hours:g} h: quedan {unexplained:.1f} h sin justificar.",
        )

    return {
        "sold_hours": sold,
        "real_hours": _opt_num((latest or {}).get("real_hours")),
        "theoretical_hours": _opt_num((latest or {}).get("horas_teoricas")),
        "progress": _opt_num((latest or {}).get("progress_w")),
        "deviation_pct": _opt_num((latest or {}).get("desviacion_pct")),
        "development_hours": dev_hours,
        "hypercare_hours": hypercare_hours,
        "project_hours": {"normal": project_n, "holiday": project_e, "total": project_hours},
        "oos_hours": oos_hours,
        "oos_count": oos_count,
        "oos_open_hours": oos_open_hours,
        "deviation_hours": deviation_hours,
        "deviation_by_cause": deviation_by_cause,
        "real_deviation_hours": real_deviation,
        "unexplained_deviation_hours": unexplained,
        "warnings": warnings,
    }
