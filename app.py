import io
import os
import tempfile
import urllib.parse
from datetime import date
import re
import html

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import pandas as pd
import psycopg
from psycopg.types.json import Json
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from importer import read_and_normalize_excel, map_row, upsert_project, upsert_snapshot, compute_deltas, _to_float
from meeting_minutes.router import router as meeting_minutes_router
from meeting_minutes.storage import ensure_meeting_minutes_storage
from notifications.service import build_notification_payload, fetch_pm_notifications
from reports.project_closures import (
    ensure_closed_hours_review_storage,
    fetch_closed_hours_tracking,
    fetch_vanished_closures,
    save_closed_hours_review,
    save_vanished_review,
)
from reports.router import router as reports_router
from reports.informe_direccion import ensure_informe_storage
from reports.informe_objetivos import ensure_objetivos_storage
from reports.informe_direccion_router import router as informe_direccion_router
from planning.router import router as planning_router
from planning.storage import ensure_project_gantt_storage, sync_checklist_milestone
from project_sheet.router import router as project_sheet_router
from project_sheet.storage import ensure_project_sheet_storage

app = FastAPI()
app.include_router(meeting_minutes_router)
app.include_router(reports_router)
app.include_router(informe_direccion_router)
app.include_router(planning_router)
app.include_router(project_sheet_router)

# Static + templates
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# DB
DB_DSN = os.environ.get("DB_DSN", "postgresql://postgres:TU_PASSWORD@localhost:5432/mecalux")


@app.on_event("startup")
def startup_init() -> None:
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_historical_storage(cur)
            ensure_project_tasks_storage(cur)
            ensure_project_color_storage(cur)
            ensure_project_notes_storage(cur)
            ensure_project_checklist_storage(cur)
            ensure_project_gantt_storage(cur)
            ensure_meeting_minutes_storage(cur)
            ensure_project_sheet_storage(cur)
            ensure_all_orders_snapshot_storage(cur)
            ensure_closed_hours_review_storage(cur)
            ensure_general_internal_project(cur)
            ensure_informe_storage(cur)
            ensure_objetivos_storage(cur)
        conn.commit()

PHASES = ("design", "development", "pem", "hypercare")
ROLES = ("pm", "consultant", "technician")


class AssignedHoursPhaseIn(BaseModel):
    phase: str
    hours: float | None = None


class AssignedHoursRoleIn(BaseModel):
    role: str
    hours: float | None = None


class ProjectStatusRoleEditIn(BaseModel):
    progress_pm: float
    progress_consultant: float
    progress_technician: float
    percentage_pm: float
    percentage_consultant: float
    percentage_technician: float


class ProjectCommentIn(BaseModel):
    comment_text: str | None = None


TASK_TYPES = {"TASK", "PP"}
TASK_OWNER_ROLES = {"PM", "CONSULTORIA", "TECH", "COMERCIAL", "CLIENTE"}
ROLE_PERCENTAGE_TOTAL_TOLERANCE = 0.001
TASK_STATUSES = {"OPEN", "IN_PROGRESS", "PAUSED", "CLOSED"}
NOTE_TYPES = {"GENERAL", "REUNION"}
GENERAL_INTERNAL_PROJECT_CODE = "AMPLIACIONES_VARIOS"
GENERAL_INTERNAL_PROJECT_NAME = "Ampliaciones Varios"
SUBTASKS_MARKER = "\n\n---SUBTASKS---\n"


INITIAL_CHECKLIST_TEMPLATE = [
    ("PRE KICK-OFF", "PM", "Both", "Verificar que el HVA está disponible"),
    ("PRE KICK-OFF", "PM", "Both", "Verificar que el HTD está disponible"),
    ("PRE KICK-OFF", "PM", "Both", "Verificar que el documento de transferencia a operaciones está disponible"),
    ("PRE KICK-OFF", "PM", "Both", "En almacenes con zonas operativas sujetas a condiciones especiales, p. ej. frío, asegurar que se asigna y está presente de forma constante un recurso preventivo de seguridad durante el acceso del personal. Si este recurso lo proporciona el equipo EasyWMS, como suele ocurrir en almacenes manuales, confirmar que las horas necesarias para duplicar recursos por turno se han planificado e incluido en la oferta."),
    ("PRE KICK-OFF", "PM", "Both", "Verificar que la oferta está disponible"),
    ("PRE KICK-OFF", "PM", "Both", "Verificar que hay una versión del layout disponible"),
    ("KICK-OFF", "PM", "Both", "Solicitar la creación del repositorio GIT"),
    ("KICK-OFF", "PM", "Both", "Comprobar si el proyecto existe en ITSM; si no, pedir al comercial un desglose correcto de la licencia de la aplicación"),
    ("KICK-OFF", "PM", "Both", "Kick-Off interno"),
    ("KICK-OFF", "PM", "Both", "Reunión Kick-Off con el cliente"),
    ("KICK-OFF", "PM", "Both", "Pestaña de gestión de alcance (primera versión)"),
    ("KICK-OFF", "PM", "Both", "Planificación del proyecto (primera versión)"),
    ("KICK-OFF", "PM", "Both", "Informe de progreso"),
    ("KICK-OFF", "PM", "Both", "Actualización del sitio MSSCC"),
    ("KICK-OFF", "CT", "Both", "Solicitud de datos maestros y documentación clave"),
    ("DISEÑO", "PM & CT", "MW", "Visita de captura de datos"),
    ("DISEÑO", "CT", "Both", "Documento de casos de uso"),
    ("DISEÑO", "CT", "Both", "Enfoque de solución funcional (antes de iniciar el AF, solo para proyectos categorizados como complejos)"),
    ("DISEÑO", "PM & CT", "Both", "Presentación del análisis funcional (AF) al responsable"),
    ("DISEÑO", "PM & CT & DT", "Both", "Reunión periódica de transferencia de conocimiento del análisis funcional"),
    ("DISEÑO", "PM & CT", "Both", "AF validado por al menos uno de los responsables"),
    ("DISEÑO", "PM & CT", "Both", "Firma del AF"),
    ("DISEÑO", "PM & CT", "Both", "Acuerdo sobre la interfaz de comunicación ERP"),
    ("DISEÑO", "PM & CT & DT", "AW", "Acuerdo sobre la interfaz de comunicación TMS (almacén automático o mixto)"),
    ("DISEÑO", "PM & CT", "Both", "Acuerdo sobre el diseño de entornos"),
    ("DISEÑO", "PM & CT & DT", "Both", "Acuerdo sobre cómo realizar el conteo inicial o la carga de datos maestros (ubicaciones dedicadas de picking, etc.)"),
    ("DISEÑO", "PM & CT & DT", "Both", "Acuerdo sobre el método de conexión con el cliente (las soluciones sin licencia están completamente prohibidas)"),
    ("DISEÑO", "PM", "Both", "Planificación ERP (primera versión)"),
    ("DISEÑO", "PM", "Both", "Hoja de gestión de alcance (actualización)"),
    ("DISEÑO", "PM", "Both", "Planificación del proyecto (actualización)"),
    ("DISEÑO", "PM", "Both", "Informe de progreso"),
    ("DISEÑO", "PM", "Both", "Actualización del sitio MSSCC"),
]

# Add repeated lifecycle controls for remaining phases.
INITIAL_CHECKLIST_TEMPLATE += [("DESARROLLO", r, w, t) for r,w,t in [
    ("DT","Both","Confirmación oficial por email tras la revisión del análisis funcional"),("CT","Both","Plan de pruebas EasyWMS"),("DT","Both","Confirmación oficial por email tras la revisión del plan de pruebas EasyWMS"),("DT","AW","Plan de pruebas TMS"),("DT","Both","Configuración EasyS"),("PM & DT","Both","Pruebas de carga"),("DT","Both","Documentación de código"),("DT","Both","Validaciones internas iterativas del equipo de desarrollo"),("DT","Both","Confirmación oficial por email tras la validación interna del equipo de desarrollo"),("CT","Both","Validaciones internas iterativas del consultor"),("CT","Both","Worklog oficial sobre el avance de las validaciones internas"),("CT & DT","Both","Validaciones iterativas con el cliente"),("PM & CT & DT","Both","Probar y validar la solución acordada para el conteo inicial o la carga de datos maestros"),("DT","Both","Despliegue del servidor de producción"),("PM","Both","Desglose de hardware"),("DT","Both","Configuración de hardware (impresoras, TRFs, etc.)"),("DT","Both","Documentación para formación de usuarios clave"),("DT","Both","Formación remota de usuarios clave"),("DT","Both","Despliegue del servidor de pruebas (si aplica)"),("DT","Both","Pruebas remotas TMS"),("PM","Both","Documentación CAE (proyectos españoles con personal MSS)"),("DT","Both","Instalar y configurar el módulo Datawarehouse"),("PM","Both","Gestión de visados u otra documentación requerida para viajar al extranjero (si aplica)"),("DT","Both","Verificar que la solución EasyWMS desplegada solo tiene el alcance acordado"),("PM","AW","Solicitar informe WCS (si aplica)"),("CT","Both","Análisis funcional (actualización)"),("PM","Both","Si hay áreas operativas con condiciones especiales, coordinar con PRL que todo el personal ha recibido la formación adecuada"),("PM","Both","Planificación ERP (actualización)"),("CT & DT","Both","Diseño de entornos (actualización)"),("PM","Both","Pestaña de gestión de alcance (actualización)"),("CT & DT","Both","Interfaz de comunicación ERP (actualización)"),("PM","Both","Planificación del proyecto (actualización)"),("PM","Both","Informe de progreso"),("PM","Both","Actualización del sitio MSSCC")]]
INITIAL_CHECKLIST_TEMPLATE += [("PREPARACIÓN", r, w, t) for r,w,t in [("DT","Both","Finalizar configuración de hardware (impresoras, TRFs, etc.)"),("DT","Both","Confirmar que los menús RF y SmartUI son los que usará el cliente"),("DT","Both","Configurar grupos de usuarios y permisos"),("DT","Both","Crear CIs en ITSM"),("DT","Both","Crear comprobaciones EasyMonitor en ITSM"),("DT","Both","Conteo inicial o primera carga de datos (stock, contenedores, etc.)"),("DT","Both","Carga de datos maestros"),("DT","AW","Pruebas TMS in situ"),("DT","Both","Formación in situ de usuarios clave"),("PM","Both","Añadir lista de usuarios clave en ITSM"),("DT","Both","Plan de recuperación ante desastres"),("CT","Both","UATs in situ"),("PM & CT & DT","Both","Dry-run"),("DT","Both","Guía de troubleshooting"),("PM & CT & DT","Both","Abrir ticket a SRE para seguimiento de estadísticas de rendimiento"),("CT","Both","Análisis funcional y plan de pruebas (actualización)"),("PM","Both","Pestaña de gestión de alcance (actualización)"),("CT & DT","Both","Interfaz de comunicación ERP (actualización)"),("CT & DT","Both","Diseño de entornos (actualización)"),("PM","Both","Informe de progreso"),("PM","Both","Actualización del sitio MSSCC")]]
INITIAL_CHECKLIST_TEMPLATE += [("HYPERCARE", r, w, t) for r,w,t in [("PM","Both","Firma de aceptación"),("PM","Both","Solicitar permiso al cliente para obtener archivos multimedia del almacén y asegurar su obtención"),("DT","Both","Solicitar transferencia a telemantenimiento N1"),("PM","Both","Lista de puntos abiertos"),("CT","Both","Análisis funcional y plan de pruebas (actualización)"),("PM","Both","Pestaña de gestión de alcance (actualización)"),("CT & DT","Both","Interfaz de comunicación ERP (actualización)"),("DT","Both","Guía de troubleshooting (actualización)"),("PM","Both","Informe de progreso Hypercare"),("PM","Both","Actualización del sitio MSSCC")]]
INITIAL_CHECKLIST_TEMPLATE += [("HYPERCARE REMOTO", r, w, t) for r,w,t in [("DT","Both","Transferencia a telemantenimiento N1"),("DT","Both","Solicitar transferencia a telemantenimiento N2"),("DT","Both","Transferencia a telemantenimiento N2"),("PM","Both","Impulsar presentación del servicio de telemantenimiento"),("PM","Both","Lista de puntos abiertos (actualización)"),("CT","Both","Análisis funcional y plan de pruebas (actualización)"),("PM","Both","Pestaña de gestión de alcance (actualización)"),("CT & DT","Both","Interfaz de comunicación ERP (actualización)"),("DT","Both","Guía de troubleshooting (actualización)"),("PM","Both","Informe de progreso Hypercare"),("PM","Both","Actualización del sitio MSSCC")]]


class ProjectTaskCreateIn(BaseModel):
    project_id: int
    type: str
    owner_role: str
    planned_date: str | None = None
    status: str = "OPEN"
    title: str
    description: str
    notes: str | None = None


class ProjectTaskStatusIn(BaseModel):
    status: str


class ProjectTaskNoteIn(BaseModel):
    notes: str


class ProjectTaskUpdateIn(BaseModel):
    type: str
    owner_role: str
    planned_date: str | None = None
    status: str
    title: str
    description: str
    notes: str | None = None


class ProjectTaskKanbanMoveIn(BaseModel):
    status: str | None = None
    planned_date: str | None = None


class ProjectColorIn(BaseModel):
    color: str | None = None


class ChecklistToggleIn(BaseModel):
    done: bool


class ProjectChecklistItemIn(BaseModel):
    phase: str
    role: str
    warehouse_type: str
    task: str
    comments: str | None = None
    completed: bool = False


class ProjectChecklistItemUpdateIn(BaseModel):
    phase: str | None = None
    role: str | None = None
    warehouse_type: str | None = None
    task: str | None = None
    comments: str | None = None
    completed: bool | None = None
    is_milestone: bool | None = None


class ChecklistTemplateItemIn(BaseModel):
    phase: str
    role: str
    warehouse_type: str
    task: str


class ChecklistTemplateItemUpdateIn(BaseModel):
    phase: str
    role: str
    warehouse_type: str
    task: str


class NoteChecklistItemIn(BaseModel):
    text: str
    done: bool = False


class NoteCreateIn(BaseModel):
    title: str
    comment: str | None = None
    date: str
    projectId: int | None = None
    type: str = "General"
    checklist: list[NoteChecklistItemIn] = []


class NoteUpdateIn(BaseModel):
    title: str
    comment: str | None = None
    date: str
    projectId: int | None = None
    type: str = "General"
    checklist: list[NoteChecklistItemIn] = []


def normalize_comment(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return str(value)


def normalize_task_notes_log(value: object) -> list[dict[str, str | None]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, str | None]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        notes = item.get("notes")
        created_at = item.get("created_at") or item.get("saved_at")
        updated_at = item.get("updated_at") or item.get("saved_at") or created_at
        rows.append({
            "notes": "" if notes is None else str(notes),
            "created_at": None if created_at is None else str(created_at),
            "updated_at": None if updated_at is None else str(updated_at),
            "saved_at": None if updated_at is None else str(updated_at),
        })
    return rows


def latest_task_notes(value: object) -> str:
    rows = normalize_task_notes_log(value)
    if not rows:
        return ""
    return rows[-1].get("notes") or ""


def to_float(value: object) -> float | None:
    if value is None:
        return None
    return float(value)


def _percentage_factor(value: object) -> float:
    numeric = to_float(value)
    if numeric is None:
        return 0.0
    return numeric if abs(numeric) <= 1 else numeric / 100.0


def _percentage_value(value: object) -> float:
    return to_float(value) or 0.0


def _allocate_rounded_total(raw_values: dict, total: float, increment: float, prefer_non_pm: bool = False) -> dict:
    total_units = round(total / increment)
    raw_total = sum(raw_values.values())
    if not raw_total:
        return {role: 0.0 for role in raw_values}
    normalized = {
        role: (value * total / raw_total if raw_total else 0.0)
        for role, value in raw_values.items()
    }
    allocated_units = {role: int(value / increment) for role, value in normalized.items()}
    remaining_units = total_units - sum(allocated_units.values())
    priority = {"technician": 0, "consultant": 1, "pm": 2}
    roles = sorted(
        normalized,
        key=lambda role: (
            priority[role] if prefer_non_pm else -(normalized[role] / increment - allocated_units[role]),
            -(normalized[role] / increment - allocated_units[role]) if prefer_non_pm else priority[role],
        ),
    )
    for index in range(remaining_units):
        allocated_units[roles[index % len(roles)]] += 1
    return {role: units * increment for role, units in allocated_units.items()}


def _deviation_projection_stage(progress: float, design_ok: object, validation_ok: object) -> float:
    if design_ok is False or progress < 20.0:
        return 20.0
    if validation_ok is False or progress < 70.0:
        return 70.0
    return 100.0


def project_status_role_values(latest: dict) -> tuple[dict, dict, dict, dict]:
    role_fields = {
        "pm": ("dist_pm", "progress_pm", "deviation_pmd"),
        "consultant": ("dist_c", "progress_c", "deviation_cd"),
        "technician": ("dist_e", "progress_e", "deviation_ed"),
    }
    total_assigned = to_float(latest.get("ordered_total")) or 0.0
    total_consumed = to_float(latest.get("real_hours")) or 0.0
    assigned_percentage_role = {}
    raw_assigned = {}
    raw_consumed = {}
    deviation_role = {"total": round(_percentage_value(latest.get("deviation_td")), 2)}
    for role, (distribution_field, progress_field, deviation_field) in role_fields.items():
        assigned_factor = _percentage_factor(latest.get(distribution_field))
        progress = _percentage_value(latest.get(progress_field))
        deviation = _percentage_value(latest.get(deviation_field))
        assigned_percentage_role[role] = assigned_factor * 100.0
        raw_assigned[role] = total_assigned * assigned_factor
        deviation_role[role] = round(deviation, 2)
        stage = _deviation_projection_stage(progress, latest.get("design_ok"), latest.get("validation_ok"))
        # Invert the OTS deviation formula to recover incurred role hours before normalization.
        raw_consumed[role] = max(0.0, raw_assigned[role] * (progress / 100.0) * (1.0 - deviation / stage))

    assigned_hours_role = _allocate_rounded_total(raw_assigned, round(total_assigned), 1.0, prefer_non_pm=True)
    # If OTS cannot reconstruct any role consumption, assigned distribution is the safest normalization fallback.
    stored_consumed = {
        role: latest.get(f"status_consumed_hours_{role}")
        for role in ROLES
    }
    if all(value is not None for value in stored_consumed.values()):
        consumed_hours_role = {role: to_float(value) or 0.0 for role, value in stored_consumed.items()}
    else:
        consumed_source = raw_consumed if sum(raw_consumed.values()) else raw_assigned
        consumed_hours_role = _allocate_rounded_total(consumed_source, total_consumed, 0.25)
    return assigned_hours_role, consumed_hours_role, deviation_role, assigned_percentage_role


def project_status_progress_values(latest: dict) -> dict:
    return {
        "total": round(_percentage_value(latest.get("progress_w")), 2),
        "pm": round(_percentage_value(latest.get("progress_pm")), 2),
        "consultant": round(_percentage_value(latest.get("progress_c")), 2),
        "technician": round(_percentage_value(latest.get("progress_e")), 2),
    }


def project_status_progress_review(latest: dict) -> dict:
    review = {}
    for role, suffix in ROLE_PROGRESS_SUFFIXES.items():
        excel_value = to_float(latest.get(f"excel_progress_{suffix}"))
        review_value = to_float(latest.get(f"review_progress_{suffix}"))
        review[role] = {
            "manual": bool(latest.get(f"manual_progress_{suffix}")),
            "excel": round(excel_value, 2) if excel_value is not None else None,
            "excel_decreased": round(review_value, 2) if review_value is not None else None,
        }
    return review


def project_status_consumed_role_increment(current: dict, previous: dict | None) -> dict:
    if previous is None:
        return {role: 0.0 for role in current}
    return {role: round(hours - previous.get(role, 0.0), 2) for role, hours in current.items()}


def project_status_role_edit_values(latest: dict, payload: ProjectStatusRoleEditIn) -> dict:
    progress = {
        "pm": payload.progress_pm,
        "consultant": payload.progress_consultant,
        "technician": payload.progress_technician,
    }
    percentage = {
        "pm": payload.percentage_pm,
        "consultant": payload.percentage_consultant,
        "technician": payload.percentage_technician,
    }
    if any(not 0 <= value <= 100 for value in (*progress.values(), *percentage.values())):
        raise ValueError("Role progress and percentages must be between 0 and 100")
    if abs(sum(percentage.values()) - 100.0) > ROLE_PERCENTAGE_TOTAL_TOLERANCE:
        raise ValueError("Assigned role percentages must total 100")

    _, consumed_hours_role, _, _ = project_status_role_values(latest)
    total_assigned = to_float(latest.get("ordered_total")) or 0.0
    total_consumed = to_float(latest.get("real_hours")) or 0.0
    weighted_progress = sum((percentage[role] / 100.0) * progress[role] for role in ROLES)
    theoretical_total = total_assigned * (weighted_progress / 100.0)
    deviation_h = total_consumed - theoretical_total
    deviation_pct = (deviation_h / theoretical_total) * 100.0 if theoretical_total else None

    role_deviation = {}
    for role in ROLES:
        theoretical = total_assigned * (percentage[role] / 100.0) * (progress[role] / 100.0)
        stage = _deviation_projection_stage(progress[role], latest.get("design_ok"), latest.get("validation_ok"))
        # OTS deviation is undefined at zero theoretical hours; retain consumed hours and expose a safe zero deviation.
        role_deviation[role] = stage * (1.0 - consumed_hours_role[role] / theoretical) if theoretical else 0.0
    deviation_total = sum((percentage[role] / 100.0) * role_deviation[role] for role in ROLES)

    return {
        "progress_w": weighted_progress,
        "progress_pm": progress["pm"],
        "progress_c": progress["consultant"],
        "progress_e": progress["technician"],
        "dist_pm": percentage["pm"],
        "dist_c": percentage["consultant"],
        "dist_e": percentage["technician"],
        "deviation_td": deviation_total,
        "deviation_pmd": role_deviation["pm"],
        "deviation_cd": role_deviation["consultant"],
        "deviation_ed": role_deviation["technician"],
        "horas_teoricas": theoretical_total,
        "desviacion_h": deviation_h,
        "desviacion_pct": deviation_pct,
        "status_consumed_hours_pm": consumed_hours_role["pm"],
        "status_consumed_hours_consultant": consumed_hours_role["consultant"],
        "status_consumed_hours_technician": consumed_hours_role["technician"],
    }


def project_status_pm_deviation(latest: dict, consumed_hours_role: dict) -> dict:
    role_fields = {
        "pm": ("dist_pm", "progress_pm"),
        "consultant": ("dist_c", "progress_c"),
        "technician": ("dist_e", "progress_e"),
    }
    total_assigned = to_float(latest.get("ordered_total")) or 0.0
    theoretical_role = {
        role: total_assigned * _percentage_factor(latest.get(distribution_field)) * (_percentage_value(latest.get(progress_field)) / 100.0)
        for role, (distribution_field, progress_field) in role_fields.items()
    }
    deviation = {
        role: round(((theoretical - consumed_hours_role.get(role, 0.0)) / theoretical) * 100.0, 2)
        if theoretical else 0.0
        for role, theoretical in theoretical_role.items()
    }
    total_theoretical = sum(theoretical_role.values())
    total_consumed = sum(consumed_hours_role.values())
    deviation["total"] = round(((total_theoretical - total_consumed) / total_theoretical) * 100.0, 2) if total_theoretical else 0.0
    return deviation


def to_date_iso(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.isoformat()


def _pdf_escape(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return re.sub(r"[\x00-\x1F]", " ", text)


def _pdf_text(
    stream: list[str],
    x: float,
    y: float,
    text: str,
    size: int = 9,
    bold: bool = False,
    color_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> None:
    font = "F2" if bold else "F1"
    stream.extend([
        "BT",
        f"/{font} {size} Tf",
        f"{color_rgb[0]:.2f} {color_rgb[1]:.2f} {color_rgb[2]:.2f} rg",
        f"1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(text)}) Tj",
        "ET",
    ])


def _pdf_rect(stream: list[str], x: float, y: float, w: float, h: float, fill_rgb: tuple[float, float, float] | None = None,
              stroke_rgb: tuple[float, float, float] | None = (0.82, 0.85, 0.90), line_width: float = 0.7) -> None:
    if fill_rgb is not None:
        stream.append(f"{fill_rgb[0]:.2f} {fill_rgb[1]:.2f} {fill_rgb[2]:.2f} rg")
    if stroke_rgb is not None:
        stream.append(f"{stroke_rgb[0]:.2f} {stroke_rgb[1]:.2f} {stroke_rgb[2]:.2f} RG")
        stream.append(f"{line_width:.2f} w")
    stream.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re {'B' if fill_rgb is not None and stroke_rgb is not None else 'f' if fill_rgb is not None else 'S'}")


def _pdf_status_color(status: str) -> tuple[float, float, float]:
    normalized = (status or "").lower()
    if normalized == "red":
        return (0.86, 0.26, 0.21)
    if normalized in {"amber", "orange"}:
        return (0.98, 0.66, 0.13)
    return (0.27, 0.61, 0.30)


def _pdf_multi_line_chart(
    stream: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    week_labels: list[str],
    series: list[tuple[str, tuple[float, float, float], list[float | None]]],
    show_value_labels: bool = False,
) -> None:
    _pdf_rect(stream, x, y, w, h, fill_rgb=(1.0, 1.0, 1.0), stroke_rgb=(0.86, 0.88, 0.92), line_width=0.8)
    _pdf_text(stream, x + 8, y + h - 14, title, size=9, bold=True)

    chart_x = x + 28
    chart_y = y + 18
    chart_w = w - 42
    chart_h = h - 42

    numeric = [value for _name, _color, values in series for value in values if value is not None]
    if len(numeric) < 1:
        _pdf_text(stream, x + 8, y + 8, "Sin datos", size=8)
        return

    vmin = min(numeric)
    vmax = max(numeric)
    if vmin == vmax:
        vmin -= 1.0
        vmax += 1.0
    pad = (vmax - vmin) * 0.05
    vmin -= pad
    vmax += pad

    for idx in range(5):
        gy = chart_y + (chart_h * idx / 4)
        stream.append("0.93 0.94 0.96 RG 0.4 w")
        stream.append(f"{chart_x:.2f} {gy:.2f} m {chart_x + chart_w:.2f} {gy:.2f} l S")

    stream.append("0.60 0.64 0.72 RG 0.7 w")
    stream.append(f"{chart_x:.2f} {chart_y:.2f} m {chart_x:.2f} {chart_y + chart_h:.2f} l S")
    stream.append(f"{chart_x:.2f} {chart_y:.2f} m {chart_x + chart_w:.2f} {chart_y:.2f} l S")

    for idx, label in enumerate(week_labels):
        px = chart_x + (chart_w * idx / max(1, len(week_labels) - 1))
        stream.append("0.80 0.82 0.88 RG 0.3 w")
        stream.append(f"{px:.2f} {chart_y:.2f} m {px:.2f} {chart_y - 3:.2f} l S")
        if idx % max(1, len(week_labels) // 6) == 0 or idx == len(week_labels) - 1:
            _pdf_text(stream, px - 10, chart_y - 12, label, size=7)

    for tick in range(5):
        value = vmin + ((vmax - vmin) * tick / 4)
        py = chart_y + (chart_h * tick / 4)
        _pdf_text(stream, x + 2, py - 2, f"{value:.0f}", size=7)

    legend_slot = 92
    legend_x = x + (w - (len(series) * legend_slot)) / 2
    legend_y = y + h - 26
    for name, color, values in series:
        stream.append(f"{color[0]:.2f} {color[1]:.2f} {color[2]:.2f} rg")
        stream.append(f"{legend_x:.2f} {legend_y:.2f} 8.00 3.00 re f")
        _pdf_text(stream, legend_x + 11, legend_y - 1, name, size=7)
        legend_x += legend_slot

        points: list[tuple[float, float, float]] = []
        for idx, value in enumerate(values):
            if value is None:
                continue
            px = chart_x + (chart_w * idx / max(1, len(values) - 1))
            py = chart_y + ((value - vmin) / (vmax - vmin)) * chart_h
            points.append((px, py, value))
        if len(points) >= 2:
            stream.append(f"{color[0]:.2f} {color[1]:.2f} {color[2]:.2f} RG 1.2 w")
            p0x, p0y, _p0v = points[0]
            stream.append(f"{p0x:.2f} {p0y:.2f} m")
            for px, py, _v in points[1:]:
                stream.append(f"{px:.2f} {py:.2f} l")
            stream.append("S")
        for px, py, value in points:
            stream.append(f"{color[0]:.2f} {color[1]:.2f} {color[2]:.2f} rg")
            stream.append(f"{px - 1.8:.2f} {py - 1.8:.2f} 3.60 3.60 re f")
            if show_value_labels:
                _pdf_text(stream, px - 8, py + 4, f"{value:,.0f}".replace(",", "."), size=6, color_rgb=color)


def _pdf_grouped_bar_chart(
    stream: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    week_labels: list[str],
    series: list[tuple[str, tuple[float, float, float], list[float | None]]],
    show_value_labels: bool = False,
) -> None:
    _pdf_rect(stream, x, y, w, h, fill_rgb=(1.0, 1.0, 1.0), stroke_rgb=(0.86, 0.88, 0.92), line_width=0.8)
    _pdf_text(stream, x + 8, y + h - 14, title, size=9, bold=True)

    chart_x = x + 28
    chart_y = y + 18
    chart_w = w - 42
    chart_h = h - 42

    numeric = [value for _name, _color, values in series for value in values if value is not None]
    if len(numeric) < 1:
        _pdf_text(stream, x + 8, y + 8, "Sin datos", size=8)
        return

    vmin = min(0.0, min(numeric))
    vmax = max(numeric)
    if vmax <= vmin:
        vmax = vmin + 1.0
    pad = (vmax - vmin) * 0.05
    vmax += pad

    for idx in range(5):
        gy = chart_y + (chart_h * idx / 4)
        stream.append("0.93 0.94 0.96 RG 0.4 w")
        stream.append(f"{chart_x:.2f} {gy:.2f} m {chart_x + chart_w:.2f} {gy:.2f} l S")

    stream.append("0.60 0.64 0.72 RG 0.7 w")
    stream.append(f"{chart_x:.2f} {chart_y:.2f} m {chart_x:.2f} {chart_y + chart_h:.2f} l S")
    stream.append(f"{chart_x:.2f} {chart_y:.2f} m {chart_x + chart_w:.2f} {chart_y:.2f} l S")

    group_count = max(1, len(week_labels))
    group_w = chart_w / group_count
    bar_w = max(4.0, min(14.0, group_w / max(2, len(series) + 1)))
    legend_slot = 96
    legend_x = x + (w - (len(series) * legend_slot)) / 2
    legend_y = y + h - 26
    for name, color, _values in series:
        stream.append(f"{color[0]:.2f} {color[1]:.2f} {color[2]:.2f} rg")
        stream.append(f"{legend_x:.2f} {legend_y:.2f} 8.00 3.00 re f")
        _pdf_text(stream, legend_x + 11, legend_y - 1, name, size=7)
        legend_x += legend_slot

    for group_idx, label in enumerate(week_labels):
        gx = chart_x + group_w * group_idx
        center = gx + (group_w / 2)
        _pdf_text(stream, center - 12, chart_y - 12, label, size=7)
        for series_idx, (_name, color, values) in enumerate(series):
            if group_idx >= len(values) or values[group_idx] is None:
                continue
            value = values[group_idx] or 0
            bar_h = ((value - vmin) / (vmax - vmin)) * chart_h
            bx = gx + 4 + (series_idx * (bar_w + 2))
            stream.append(f"{color[0]:.2f} {color[1]:.2f} {color[2]:.2f} rg")
            stream.append(f"{bx:.2f} {chart_y:.2f} {bar_w:.2f} {bar_h:.2f} re f")
            if show_value_labels:
                _pdf_text(stream, bx + (bar_w / 2) - 3, chart_y + bar_h + 3, f"{value:.0f}", size=6)

    for tick in range(5):
        value = vmin + ((vmax - vmin) * tick / 4)
        py = chart_y + (chart_h * tick / 4)
        _pdf_text(stream, x + 2, py - 2, f"{value:.0f}", size=7)


def build_snapshot_report_pdf(payload: dict) -> bytes:
    project = payload["project"]
    latest = payload["latest"]
    weekly = payload["weekly"]
    phases = payload["phases"]

    snapshot_label = f"{latest.get('snapshot_year')}-W{int(latest.get('snapshot_week') or 0):02d}"
    ordered_total = latest.get("ordered_total")
    if ordered_total is None and (latest.get("ordered_n") is not None or latest.get("ordered_e") is not None):
        ordered_total = float(latest.get("ordered_n") or 0) + float(latest.get("ordered_e") or 0)
    progress = to_float(latest.get("progress_w"))
    real_hours = to_float(latest.get("real_hours"))
    theoretical = to_float(latest.get("horas_teoricas"))
    deviation = to_float(latest.get("desviacion_pct"))
    if theoretical is None and ordered_total is not None and progress is not None:
        theoretical = float(ordered_total) * (progress / 100.0)
    if deviation is None and theoretical not in (None, 0) and real_hours is not None:
        deviation = ((real_hours - theoretical) / theoretical) * 100.0

    def fmt_num(val: float | None) -> str:
        return "N/A" if val is None else f"{val:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")

    def fmt_pct(val: float | None) -> str:
        return "N/A" if val is None else f"{val:.2f} %"

    def add_week(year: int, week: int) -> tuple[int, int]:
        next_week = week + 1
        next_year = year
        if next_week > 52:
            next_week = 1
            next_year += 1
        return next_year, next_week

    def is_likely_cumulative(values: list[float | None]) -> bool:
        numeric_values = [value for value in values if value is not None]
        if len(numeric_values) < 3:
            return False
        non_decreasing = 0
        negative = 0
        diffs: list[float] = []
        for idx in range(1, len(values)):
            prev = values[idx - 1]
            curr = values[idx]
            if prev is None or curr is None:
                continue
            diff = curr - prev
            diffs.append(abs(diff))
            if diff >= 0:
                non_decreasing += 1
            else:
                negative += 1
        effective_diffs = len(diffs) or 1
        avg_diff = sum(diffs) / effective_diffs
        first = numeric_values[0]
        last = numeric_values[-1]
        mostly_non_decreasing = negative <= max(1, int(effective_diffs * 0.2))
        return mostly_non_decreasing and last >= first and last >= avg_diff * 2

    def to_delta_series(values: list[float | None]) -> list[float | None]:
        if not values:
            return []
        result: list[float | None] = []
        for idx, value in enumerate(values):
            if value is None:
                result.append(None)
                continue
            if idx == 0:
                result.append(value)
                continue
            prev = values[idx - 1]
            if prev is None:
                result.append(None)
                continue
            result.append(value - prev)
        return result

    def safe_weekly_series(values: list[float | None]) -> list[float | None]:
        return to_delta_series(values) if is_likely_cumulative(values) else values

    def compute_projection_meta() -> tuple[float | None, str]:
        if not weekly:
            return None, "N/A"
        if ordered_total is None:
            return None, "N/A"
        latest_progress = progress_series[-1] if progress_series else None
        latest_real = real_series[-1] if real_series else None
        if latest_progress is None or latest_real is None:
            return None, "N/A"
        pending_percent = max(0.0, 100.0 - latest_progress)
        estimated_close_hours = latest_real + (pending_percent / 100.0) * float(ordered_total)

        if len(weekly) < 2:
            return estimated_close_hours, "N/A"
        progress_deltas: list[float] = []
        for idx in range(1, len(progress_series)):
            curr = progress_series[idx]
            prev = progress_series[idx - 1]
            if curr is None or prev is None:
                continue
            delta = curr - prev
            if delta > 0:
                progress_deltas.append(delta)
        if not progress_deltas:
            return estimated_close_hours, "N/A"
        avg_weekly = sum(progress_deltas) / len(progress_deltas)
        if avg_weekly <= 0:
            return estimated_close_hours, "N/A"
        weeks_remaining = int((max(0.0, 100.0 - latest_progress) + avg_weekly - 1) // avg_weekly)
        year = int(weekly[-1].get("year") or 0)
        week = int(weekly[-1].get("week") or 0)
        if year <= 0 or week <= 0:
            return estimated_close_hours, "N/A"
        for _ in range(weeks_remaining):
            year, week = add_week(year, week)
        return estimated_close_hours, f"{year}-W{week:02d}"

    week_labels = [f"W{int(item.get('week') or 0):02d}" for item in weekly]

    content: list[str] = []
    _pdf_rect(content, 20, 20, 555, 802, fill_rgb=(0.96, 0.97, 0.98), stroke_rgb=(0.93, 0.94, 0.97), line_width=0.5)

    _pdf_rect(content, 32, 686, 531, 78, fill_rgb=(0.89, 0.90, 0.92), stroke_rgb=(0.80, 0.83, 0.88))
    _pdf_text(content, 40, 744, f"Proyecto: {project.get('project_name') or 'N/A'}", size=13, bold=True)
    header_lines = [
        f"Semana: {snapshot_label}",
        f"Codigo / ID: {project.get('project_code') or 'N/A'}",
        f"Cliente: {project.get('client') or 'N/A'}",
        f"Equipo: {project.get('team') or 'N/A'}",
        f"Project Manager: {project.get('project_manager') or 'N/A'}",
        f"Consultor: {project.get('consultant') or 'N/A'}",
    ]
    _pdf_text(content, 40, 727, header_lines[0], size=8)
    _pdf_text(content, 200, 727, header_lines[1], size=8)
    _pdf_text(content, 390, 727, header_lines[2], size=8)
    _pdf_text(content, 40, 711, header_lines[3], size=8, bold=True)
    _pdf_text(content, 220, 711, header_lines[4], size=8, bold=True)
    _pdf_text(content, 420, 711, header_lines[5], size=8, bold=True)

    _pdf_text(content, 32, 674, "HITOS", size=10, bold=True)
    latest_phase = phases[-1] if phases else {}
    for idx, (key, label) in enumerate(PHASES_INFO):
        cx = 32 + (idx * 89)
        _pdf_rect(content, cx, 628, 82, 40, fill_rgb=(0.89, 0.90, 0.92), stroke_rgb=(0.82, 0.84, 0.88))
        phase_value = latest_phase.get(key) or "N/A"
        _pdf_text(content, cx + 6, 652, label, size=7, bold=True)
        _pdf_text(content, cx + 6, 637, phase_value, size=8, bold=True)

    _pdf_text(content, 32, 615, "Datos Proyecto", size=10, bold=True)
    kpi_items = [
        ("Avance", fmt_pct(progress)),
        ("Horas proyecto", fmt_num(to_float(ordered_total))),
        ("Horas teoricas", fmt_num(theoretical)),
        ("Horas reales", fmt_num(real_hours)),
        ("Desviacion", fmt_pct(deviation)),
    ]
    card_w = 101
    for idx, (label, value) in enumerate(kpi_items):
        cx = 32 + (idx * (card_w + 8))
        _pdf_rect(content, cx, 562, card_w, 48, fill_rgb=(0.89, 0.90, 0.92), stroke_rgb=(0.82, 0.84, 0.88))
        _pdf_text(content, cx + 6, 592, label, size=7, bold=True)
        _pdf_text(content, cx + 6, 572, value, size=14, bold=True)

    indicators = payload.get("indicators") or {}
    _pdf_text(content, 32, 552, "Indicadores", size=10, bold=True)
    indicator_cards = [
        ("Productividad", indicators.get("productivity") or "N/A"),
        ("Desviacion", indicators.get("deviation") or "N/A"),
        ("Planificación", indicators.get("phase") or "N/A"),
    ]
    for idx, (label, value) in enumerate(indicator_cards):
        cx = 32 + (idx * 180)
        color = _pdf_status_color(value)
        _pdf_rect(content, cx, 514, 171, 34, fill_rgb=(0.89, 0.90, 0.92), stroke_rgb=(0.82, 0.84, 0.88))
        _pdf_rect(content, cx + 6, 526, 8, 8, fill_rgb=color, stroke_rgb=color)
        _pdf_text(content, cx + 20, 530, label, size=8, bold=True)
        # El color del cuadrado ya representa el estado del indicador.

    progress_series = [to_float(item.get("progress_w")) for item in weekly]
    deviation_series = [to_float(item.get("desviacion_pct")) for item in weekly]
    real_series = [to_float(item.get("real_hours")) for item in weekly]
    theor_series = [to_float(item.get("horas_teoricas")) for item in weekly]
    real_weekly_series = safe_weekly_series(real_series)
    theor_weekly_series = safe_weekly_series(theor_series)

    # Solo se representan las ultimas CHART_WEEKS semanas en las graficas
    # (para que no queden apelotonadas); las proyecciones e indicadores usan
    # siempre el historico completo.
    CHART_WEEKS = 10
    display_week_labels = week_labels[-CHART_WEEKS:]
    display_progress = progress_series[-CHART_WEEKS:]
    display_deviation = deviation_series[-CHART_WEEKS:]
    display_real_weekly = real_weekly_series[-CHART_WEEKS:]
    display_theor_weekly = theor_weekly_series[-CHART_WEEKS:]

    _pdf_text(content, 32, 501, "Graficas", size=10, bold=True)
    _pdf_multi_line_chart(
        content,
        32,
        352,
        258,
        140,
        "Progreso semanal",
        display_week_labels,
        [("Avance", (0.15, 0.39, 0.92), display_progress)],
        show_value_labels=True,
    )
    _pdf_multi_line_chart(
        content,
        305,
        352,
        258,
        140,
        "Desviación semanal",
        display_week_labels,
        [("Desv %", (0.86, 0.15, 0.15), display_deviation)],
        show_value_labels=True,
    )
    # Se recalculan aqui (en vez de usar payload["assigned_hours_role"] /
    # payload["consumed_hours_role"], que venian de columnas manuales de
    # `projects` casi siempre a 0) para que coincidan con lo que ya muestra
    # la vista "Estado proyecto" en pantalla.
    assigned_hours_role, consumed_hours_role, _pm_deviation_role, _assigned_pct_role = project_status_role_values(latest)
    role_labels = ["PM", "Consultor", "Tecnico"]
    assigned_role_series = [
        to_float(assigned_hours_role.get("pm")) or 0.0,
        to_float(assigned_hours_role.get("consultant")) or 0.0,
        to_float(assigned_hours_role.get("technician")) or 0.0,
    ]
    consumed_role_series = [
        to_float(consumed_hours_role.get("pm")) or 0.0,
        to_float(consumed_hours_role.get("consultant")) or 0.0,
        to_float(consumed_hours_role.get("technician")) or 0.0,
    ]
    _pdf_grouped_bar_chart(
        content,
        32,
        206,
        258,
        140,
        "Horas asignadas vs consumidas por rol",
        role_labels,
        [
            ("Asignadas", (0.11, 0.31, 0.85), assigned_role_series),
            ("Consumidas", (0.98, 0.45, 0.09), consumed_role_series),
        ],
        True,
    )
    _pdf_grouped_bar_chart(
        content,
        305,
        206,
        258,
        140,
        "Horas reales vs Teoricas",
        display_week_labels,
        [("Horas reales", (0.11, 0.31, 0.85), display_real_weekly), ("Horas teoricas", (0.98, 0.45, 0.09), display_theor_weekly)],
        True,
    )

    estimated_close_hours, expected_close_week = compute_projection_meta()

    # Curva S: acumulado real de horas (no la suma de porcentajes de avance,
    # que no tiene unidades de horas y disparaba el eje muy por encima de lo
    # razonable), con una proyeccion que llega hasta las horas estimadas de
    # finalizacion en la semana esperada de cierre.
    curve_labels = list(display_week_labels)
    curve_actual = list(real_series[-CHART_WEEKS:])
    curve_projection = [None] * len(curve_actual)
    last_known = next((v for v in reversed(curve_actual) if v is not None), None)
    if estimated_close_hours is not None and last_known is not None and expected_close_week not in (None, "N/A"):
        curve_labels = curve_labels + [expected_close_week]
        curve_actual = curve_actual + [None]
        curve_projection[-1] = last_known
        curve_projection = curve_projection + [estimated_close_hours]
    _pdf_multi_line_chart(
        content,
        32,
        92,
        531,
        108,
        "Curva S con proyección",
        curve_labels,
        [("Acumulado", (0.15, 0.39, 0.92), curve_actual), ("Proyeccion", (0.98, 0.45, 0.09), curve_projection)],
        show_value_labels=True,
    )

    _pdf_text(
        content,
        40,
        84,
        f"Horas estimadas de finalizacion: {fmt_num(estimated_close_hours) if estimated_close_hours is not None else 'N/A'}",
        size=8,
        bold=True,
    )
    _pdf_text(
        content,
        310,
        84,
        f"Semana esperada de finalizacion: {expected_close_week}",
        size=8,
        bold=True,
    )

    stream = "\n".join(content).encode("latin-1", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{idx} 0 obj\n".encode("ascii"))
        pdf.extend(obj)
        pdf.extend(b"\nendobj\n")
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)


def fetch_deviations_results(
    teams: list[str],
    phases: list[str],
) -> tuple[list[dict], list[str], set[str], list[str | None]]:
    where_clauses = []
    params: list[object] = []
    if teams:
        where_clauses.append("s.team = ANY(%s::text[])")
        params.append(teams)
    if phases:
        where_clauses.append("s.order_phase = ANY(%s::text[])")
        params.append(phases)
    where_sql = "WHERE COALESCE(p.is_historical, FALSE) = FALSE"
    if where_clauses:
        where_sql += " AND " + " AND ".join(where_clauses)

    sql = f"""
    WITH ranked AS (
        SELECT
            p.id AS project_id,
            p.project_code,
            p.project_name,
            s.team,
            s.order_phase,
            s.ordered_total,
            s.real_hours,
            s.desviacion_pct,
            s.progress_w,
            s.report_date,
            s.comments,
            s.snapshot_year,
            s.snapshot_week,
            s.snapshot_at,
            ROW_NUMBER() OVER (
                PARTITION BY p.id
                ORDER BY s.snapshot_year DESC, s.snapshot_week DESC, s.snapshot_at DESC
            ) AS rn
        FROM projects p
        JOIN project_snapshot s ON s.project_id = p.id
        {where_sql}
    ),
    eligible_projects AS (
        SELECT project_id
        FROM ranked
        WHERE rn <= 2
        GROUP BY project_id
        HAVING BOOL_OR(COALESCE(desviacion_pct, 0) > 0)
    )
    SELECT r.*
    FROM ranked r
    JOIN eligible_projects e ON e.project_id = r.project_id
    WHERE r.rn <= 5
    """
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
            colnames = [desc[0] for desc in cur.description]

    grouped: dict[int, list[dict]] = {}
    for row in rows:
        record = dict(zip(colnames, row))
        grouped.setdefault(record["project_id"], []).append(record)

    columns = [
        "Proyecto",
        "Código",
        "Equipo",
        "Order phase",
        "Fecha",
        "H.Total",
        "H.Real",
    ]

    latest_snapshot = None
    for items in grouped.values():
        for item in items:
            key = (item.get("snapshot_year") or 0, item.get("snapshot_week") or 0)
            if latest_snapshot is None or key > latest_snapshot:
                latest_snapshot = key

    def prev_week_label(week: int, offset: int) -> str:
        week_value = week - offset
        while week_value <= 0:
            week_value += 52
        return f"W{week_value:02d}"

    start_week = latest_snapshot[1] if latest_snapshot and latest_snapshot[1] else 5
    snapshot_labels = [prev_week_label(int(start_week), idx) for idx in range(5)]
    snapshot_deviation_columns = [f"{label} Desviación" for label in snapshot_labels]
    snapshot_real_columns = [f"{label} H.Real" for label in snapshot_labels]
    snapshot_progress_columns = [f"{label} Avance" for label in snapshot_labels]
    for deviation_col, real_col, progress_col in zip(
        snapshot_deviation_columns,
        snapshot_real_columns,
        snapshot_progress_columns,
    ):
        columns.append(deviation_col)
        columns.append(real_col)
        columns.append(progress_col)
    columns.append("Comentario")
    numeric_columns = set(columns) - {"Proyecto", "Código", "Equipo", "Order phase", "Fecha", "Comentario"}

    results = []
    row_styles: list[str | None] = []
    for items in grouped.values():
        items_sorted = sorted(items, key=lambda item: item["rn"])
        latest = next((item for item in items_sorted if item["rn"] == 1), None)
        prev = next((item for item in items_sorted if item["rn"] == 2), None)
        if latest is None or prev is None:
            continue
        latest_dev = to_float(latest.get("desviacion_pct"))
        prev_dev = to_float(prev.get("desviacion_pct"))
        row_style = None
        if latest_dev is not None and prev_dev is not None:
            if latest_dev > prev_dev:
                row_style = "danger"
            elif latest_dev == prev_dev:
                row_style = "warning"
            else:
                row_style = "success"
        row = {
            "Proyecto": latest.get("project_name"),
            "Código": latest.get("project_code"),
            "Equipo": latest.get("team"),
            "Order phase": latest.get("order_phase"),
            "Fecha": latest.get("report_date"),
            "H.Total": to_float(latest.get("ordered_total")),
            "H.Real": to_float(latest.get("real_hours")),
            "_project_id": latest.get("project_id"),
            "_project_code": latest.get("project_code"),
            "_ordered_total": to_float(latest.get("ordered_total")),
        }

        by_label: dict[str, dict[str, float | None]] = {}
        for snapshot in items_sorted:
            snapshot_week = snapshot.get("snapshot_week")
            if snapshot_week is None:
                continue
            try:
                label = f"W{int(snapshot_week):02d}"
            except (TypeError, ValueError):
                continue
            if label not in by_label:
                by_label[label] = {
                    "deviation": to_float(snapshot.get("desviacion_pct")),
                    "real": to_float(snapshot.get("real_hours")),
                    "progress": to_float(snapshot.get("progress_w")),
                }

        for label, deviation_col, real_col, progress_col in zip(
            snapshot_labels,
            snapshot_deviation_columns,
            snapshot_real_columns,
            snapshot_progress_columns,
        ):
            weekly_values = by_label.get(label) or {}
            row[deviation_col] = weekly_values.get("deviation")
            row[real_col] = weekly_values.get("real")
            row[progress_col] = weekly_values.get("progress")
        row["Comentario"] = normalize_comment(latest.get("comments"))
        results.append(row)
        row_styles.append(row_style)

    sorted_pairs = sorted(
        zip(results, row_styles),
        key=lambda item: (item[0].get("Proyecto") or "").lower(),
    )
    if sorted_pairs:
        results = [pair[0] for pair in sorted_pairs]
        row_styles = [pair[1] for pair in sorted_pairs]
    else:
        results = []
        row_styles = []
    return results, columns, numeric_columns, row_styles


def qualifies_increased_hours_without_progress(
    latest_real_hours: object,
    previous_real_hours: object,
    latest_progress: object,
    previous_progress: object,
) -> bool:
    latest_real = to_float(latest_real_hours)
    previous_real = to_float(previous_real_hours)
    latest_progress_value = to_float(latest_progress)
    previous_progress_value = to_float(previous_progress)
    if (
        latest_real is None
        or previous_real is None
        or latest_progress_value is None
        or previous_progress_value is None
    ):
        return False
    return latest_real > previous_real and latest_progress_value <= previous_progress_value


def fetch_increased_hours_without_progress_results(
    teams: list[str],
    project_name: str = "",
    project_code: str = "",
    project_managers: list[str] | None = None,
) -> tuple[list[dict], list[str], set[str], list[str | None]]:
    where_clauses = ["COALESCE(p.is_historical, FALSE) = FALSE"]
    params: list[object] = []
    project_managers = project_managers or []
    project_name = (project_name or "").strip()
    project_code = (project_code or "").strip()
    if project_name:
        where_clauses.append("p.project_name ILIKE %s")
        params.append(f"%{project_name}%")
    if project_code:
        where_clauses.append("p.project_code = %s")
        params.append(project_code)
    if teams:
        where_clauses.append("latest.team = ANY(%s::text[])")
        params.append(teams)
    if project_managers:
        where_clauses.append("p.project_manager = ANY(%s::text[])")
        params.append(project_managers)
    where_sql = "WHERE " + " AND ".join(where_clauses)

    sql = f"""
    SELECT p.id AS project_id,
           p.project_code,
           p.project_name,
           latest.team,
           p.project_manager,
           latest.ordered_total,
           latest.progress_w AS latest_progress,
           latest.real_hours AS latest_real_hours,
           previous.progress_w AS previous_progress,
           previous.real_hours AS previous_real_hours
    FROM projects p
    JOIN LATERAL (
        SELECT ps.team,
               ps.ordered_total,
               ps.progress_w,
               ps.real_hours,
               ps.snapshot_year,
               ps.snapshot_week,
               ps.snapshot_at
        FROM project_snapshot ps
        WHERE ps.project_id = p.id
        ORDER BY ps.snapshot_year DESC, ps.snapshot_week DESC, ps.snapshot_at DESC
        LIMIT 1
    ) latest ON TRUE
    JOIN LATERAL (
        SELECT ps.progress_w,
               ps.real_hours
        FROM project_snapshot ps
        WHERE ps.project_id = p.id
        ORDER BY ps.snapshot_year DESC, ps.snapshot_week DESC, ps.snapshot_at DESC
        LIMIT 1 OFFSET 1
    ) previous ON TRUE
    {where_sql}
      AND latest.real_hours > previous.real_hours
      AND latest.progress_w <= previous.progress_w
    ORDER BY p.project_name ASC, p.project_code ASC
    """

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    columns = [
        "Código",
        "Proyecto",
        "Equipo",
        "PM",
        "% Avance",
        "Desvío H.Real",
        "H.Real actual",
        "H.Real anterior",
    ]
    numeric_columns = {"% Avance", "Desvío H.Real", "H.Real actual", "H.Real anterior"}
    results: list[dict] = []
    row_styles: list[str | None] = []
    for row in rows:
        latest_real = to_float(row[7])
        previous_progress = to_float(row[8])
        previous_real = to_float(row[9])
        latest_progress = to_float(row[6])
        if not qualifies_increased_hours_without_progress(
            latest_real, previous_real, latest_progress, previous_progress
        ):
            continue
        results.append(
            {
                "Código": row[1],
                "Proyecto": row[2],
                "Equipo": row[3],
                "PM": row[4],
                "% Avance": latest_progress,
                "Desvío H.Real": latest_real - previous_real,
                "H.Real actual": latest_real,
                "H.Real anterior": previous_real,
                "_project_id": row[0],
                "_project_code": row[1],
                "_ordered_total": to_float(row[5]),
            }
        )
        row_styles.append(None)

    return results, columns, numeric_columns, row_styles


def fetch_filter_options() -> tuple[list[str], list[str], list[str]]:
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT team
                FROM project_snapshot
                WHERE team IS NOT NULL AND team <> ''
                ORDER BY team
                """
            )
            teams = [row[0] for row in cur.fetchall()]
            cur.execute(
                """
                SELECT DISTINCT order_phase
                FROM project_snapshot
                WHERE order_phase IS NOT NULL AND order_phase <> ''
                ORDER BY order_phase
                """
            )
            phases = [row[0] for row in cur.fetchall()]
            cur.execute(
                """
                SELECT DISTINCT project_manager
                FROM projects
                WHERE project_manager IS NOT NULL AND project_manager <> ''
                ORDER BY project_manager
                """
            )
            project_managers = [row[0] for row in cur.fetchall()]
    return teams, phases, project_managers


def ensure_details_columns(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        ALTER TABLE projects
        ADD COLUMN IF NOT EXISTS comments TEXT,
        ADD COLUMN IF NOT EXISTS hours_design NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_development NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_pem NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_hypercare NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_pm NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_consultant NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS hours_technician NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS consumed_hours_pm NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS consumed_hours_consultant NUMERIC DEFAULT 0,
        ADD COLUMN IF NOT EXISTS consumed_hours_technician NUMERIC DEFAULT 0;
        """
    )


def ensure_project_snapshot_status_columns(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        ALTER TABLE project_snapshot
        ALTER COLUMN dist_pm TYPE NUMERIC USING dist_pm::numeric,
        ALTER COLUMN dist_c TYPE NUMERIC USING dist_c::numeric,
        ALTER COLUMN dist_e TYPE NUMERIC USING dist_e::numeric;
        """
    )
    cur.execute(
        """
        ALTER TABLE project_snapshot
        ADD COLUMN IF NOT EXISTS status_consumed_hours_pm NUMERIC,
        ADD COLUMN IF NOT EXISTS status_consumed_hours_consultant NUMERIC,
        ADD COLUMN IF NOT EXISTS status_consumed_hours_technician NUMERIC;
        """
    )
    # excel_progress_*: avance por rol tal como venía en el Excel del snapshot.
    # manual_progress_*: el avance efectivo es un valor introducido a mano.
    # review_progress_*: el Excel bajó respecto al anterior; valor pendiente de revisión.
    cur.execute(
        """
        ALTER TABLE project_snapshot
        ADD COLUMN IF NOT EXISTS excel_progress_pm NUMERIC,
        ADD COLUMN IF NOT EXISTS excel_progress_c NUMERIC,
        ADD COLUMN IF NOT EXISTS excel_progress_e NUMERIC,
        ADD COLUMN IF NOT EXISTS manual_progress_pm BOOLEAN NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS manual_progress_c BOOLEAN NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS manual_progress_e BOOLEAN NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS review_progress_pm NUMERIC,
        ADD COLUMN IF NOT EXISTS review_progress_c NUMERIC,
        ADD COLUMN IF NOT EXISTS review_progress_e NUMERIC;
        """
    )


ROLE_PROGRESS_SUFFIXES = {"pm": "pm", "consultant": "c", "technician": "e"}
ROLE_PROGRESS_TOLERANCE = 0.001


def resolve_role_progress(new_excel: dict, reference: dict | None) -> dict:
    """Decide el avance efectivo por rol al importar un snapshot.

    new_excel: {sufijo: avance del Excel nuevo}. reference: fila del snapshot
    anterior (o el de la misma semana si se reimporta). Reglas por rol:
      - Excel sube respecto al Excel anterior -> se usa el Excel.
      - Excel igual -> se mantiene el valor anterior (manual o no).
      - Excel baja -> se mantiene el valor anterior y se marca para revisión.
    """
    result = {}
    for suffix, excel_value in new_excel.items():
        excel_value = to_float(excel_value)
        if excel_value is None:
            continue
        entry = {"excel": excel_value, "effective": excel_value, "manual": False, "review": None}
        if reference is not None:
            prev_effective = to_float(reference.get(f"progress_{suffix}"))
            prev_excel = to_float(reference.get(f"excel_progress_{suffix}"))
            if prev_excel is None:
                prev_excel = prev_effective
            if prev_effective is not None and prev_excel is not None:
                prev_manual = bool(reference.get(f"manual_progress_{suffix}"))
                if excel_value < prev_excel - ROLE_PROGRESS_TOLERANCE:
                    entry.update(effective=prev_effective, manual=prev_manual, review=excel_value)
                elif excel_value <= prev_excel + ROLE_PROGRESS_TOLERANCE:
                    entry.update(
                        effective=prev_effective,
                        manual=prev_manual,
                        review=to_float(reference.get(f"review_progress_{suffix}")),
                    )
        result[suffix] = entry
    return result


def apply_role_progress_review(
    cur: psycopg.Cursor,
    project_id: int,
    snapshot_year: int,
    snapshot_week: int,
    snapshot_fields: dict,
) -> dict:
    """Ajusta snapshot_fields con el avance efectivo por rol antes de guardarlo.

    Devuelve los campos de control (excel_/manual_/review_progress_*) que hay que
    persistir tras el upsert con save_role_progress_review.
    """
    cur.execute(
        """
        SELECT progress_pm, progress_c, progress_e,
               excel_progress_pm, excel_progress_c, excel_progress_e,
               manual_progress_pm, manual_progress_c, manual_progress_e,
               review_progress_pm, review_progress_c, review_progress_e
        FROM project_snapshot
        WHERE project_id = %s
          AND (snapshot_year, snapshot_week) <= (%s, %s)
        ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
        LIMIT 1
        """,
        (project_id, snapshot_year, snapshot_week),
    )
    row = cur.fetchone()
    reference = dict(zip([desc[0] for desc in cur.description], row)) if row else None
    resolved = resolve_role_progress(
        {suffix: snapshot_fields.get(f"progress_{suffix}") for suffix in ROLE_PROGRESS_SUFFIXES.values()},
        reference,
    )

    overridden = False
    control = {}
    for suffix, entry in resolved.items():
        if abs(entry["effective"] - entry["excel"]) > ROLE_PROGRESS_TOLERANCE:
            overridden = True
        snapshot_fields[f"progress_{suffix}"] = entry["effective"]
        control[f"excel_progress_{suffix}"] = entry["excel"]
        control[f"manual_progress_{suffix}"] = entry["manual"]
        control[f"review_progress_{suffix}"] = entry["review"]

    if overridden:
        _recompute_snapshot_progress(snapshot_fields)
    return control


def _recompute_snapshot_progress(fields: dict) -> None:
    # Misma fórmula que importer.map_row, aplicada al avance efectivo.
    factors = [_percentage_factor(fields.get(f"dist_{suffix}")) for suffix in ROLE_PROGRESS_SUFFIXES.values()]
    progresses = [to_float(fields.get(f"progress_{suffix}")) for suffix in ROLE_PROGRESS_SUFFIXES.values()]
    if any(value is None for value in progresses) or not sum(factors):
        return
    progress_w = sum(factor * progress for factor, progress in zip(factors, progresses))
    fields["progress_w"] = progress_w
    ordered_total = to_float(fields.get("ordered_total"))
    if ordered_total is None:
        return
    horas_teoricas = ordered_total * (progress_w / 100.0)
    fields["horas_teoricas"] = horas_teoricas
    real_hours = to_float(fields.get("real_hours"))
    if real_hours is not None:
        fields["desviacion_h"] = real_hours - horas_teoricas
        fields["desviacion_pct"] = (fields["desviacion_h"] / horas_teoricas) * 100.0 if horas_teoricas else None


def save_role_progress_review(cur: psycopg.Cursor, snapshot_id: int, control: dict) -> None:
    if not control:
        return
    assignments = ", ".join(f"{column} = %({column})s" for column in control)
    cur.execute(
        f"UPDATE project_snapshot SET {assignments} WHERE id = %(snapshot_id)s",
        {**control, "snapshot_id": snapshot_id},
    )


def import_snapshot_with_role_progress(
    cur: psycopg.Cursor,
    project_id: int,
    import_file_id: int,
    snapshot_year: int,
    snapshot_week: int,
    snapshot_fields: dict,
) -> dict:
    control = apply_role_progress_review(cur, project_id, snapshot_year, snapshot_week, snapshot_fields)
    snapshot_fields = compute_deltas(cur, project_id, snapshot_year, snapshot_week, snapshot_fields)
    snapshot_id = upsert_snapshot(cur, project_id, import_file_id, snapshot_year, snapshot_week, snapshot_fields)
    save_role_progress_review(cur, snapshot_id, control)
    return snapshot_fields


def ensure_historical_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        ALTER TABLE projects
        ADD COLUMN IF NOT EXISTS is_historical BOOLEAN NOT NULL DEFAULT FALSE;
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS projects_historical (
            id BIGSERIAL PRIMARY KEY,
            project_code TEXT NOT NULL UNIQUE,
            project_name TEXT,
            client TEXT,
            company TEXT,
            team TEXT,
            project_manager TEXT,
            consultant TEXT,
            status TEXT,
            moved_to_historical_week TEXT NOT NULL,
            progress_w NUMERIC NOT NULL DEFAULT 100,
            ordered_total NUMERIC,
            real_hours NUMERIC,
            desviacion_pct NUMERIC,
            moved_to_historical_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_import_filename TEXT
        );
        """
    )


    cur.execute(
        """
        ALTER TABLE projects_historical
        ADD COLUMN IF NOT EXISTS progress_w NUMERIC NOT NULL DEFAULT 100;
        """
    )

    cur.execute(
        """
        ALTER TABLE projects_historical
        ADD COLUMN IF NOT EXISTS ordered_total NUMERIC,
        ADD COLUMN IF NOT EXISTS real_hours NUMERIC,
        ADD COLUMN IF NOT EXISTS desviacion_pct NUMERIC;
        """
    )

    cur.execute(
        """
        ALTER TABLE projects_historical
        ADD COLUMN IF NOT EXISTS closed_hours_override NUMERIC;
        """
    )

    cur.execute(
        """
        UPDATE projects_historical h
        SET ordered_total = s.ordered_total,
            real_hours = s.real_hours,
            desviacion_pct = s.desviacion_pct
        FROM projects p
        JOIN LATERAL (
            SELECT ordered_total, real_hours, desviacion_pct
            FROM project_snapshot
            WHERE project_id = p.id
            ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
            LIMIT 1
        ) s ON TRUE
        WHERE p.project_code = h.project_code
          AND (h.ordered_total IS NULL OR h.real_hours IS NULL OR h.desviacion_pct IS NULL);
        """
    )


DEFAULT_PM_NAME = "Alvaro Blanco Pérez"
APP_SETTING_PM_NAME = "pm_name"


def ensure_app_settings_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )


def get_configured_pm_name() -> str:
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_app_settings_storage(cur)
            cur.execute("SELECT value FROM app_settings WHERE key = %s", (APP_SETTING_PM_NAME,))
            row = cur.fetchone()
        conn.commit()
    return (row[0] or "").strip() if row and row[0] else DEFAULT_PM_NAME


def fetch_project_manager_options() -> list[str]:
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT BTRIM(project_manager)
                FROM projects
                WHERE NULLIF(BTRIM(project_manager), '') IS NOT NULL
                  AND LOWER(BTRIM(project_manager)) NOT IN ('nan', 'none', 'null', 'interno')
                """
            )
            return sorted((row[0] for row in cur.fetchall()), key=str.lower)


def ensure_project_tasks_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS project_tasks (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            type TEXT NOT NULL CHECK (type IN ('TASK', 'PP')),
            owner_role TEXT NOT NULL CHECK (owner_role IN ('PM', 'CONSULTORIA', 'TECH', 'COMERCIAL', 'CLIENTE')),
            planned_date DATE,
            status TEXT NOT NULL CHECK (status IN ('OPEN', 'IN_PROGRESS', 'PAUSED', 'CLOSED')) DEFAULT 'OPEN',
            title TEXT,
            description TEXT NOT NULL,
            notes_log JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    cur.execute(
        """
        ALTER TABLE project_tasks
        ADD COLUMN IF NOT EXISTS title TEXT;
        """
    )
    cur.execute(
        """
        UPDATE project_tasks
        SET title = LEFT(description, 120)
        WHERE title IS NULL OR BTRIM(title) = '';
        """
    )
    cur.execute(
        """
        ALTER TABLE project_tasks
        ADD COLUMN IF NOT EXISTS notes_log JSONB NOT NULL DEFAULT '[]'::jsonb;
        """
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_project_tasks_project_status
        ON project_tasks (project_id, status);
        """
    )


PROJECT_COLOR_PALETTE = (
    "#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c", "#0891b2",
    "#ca8a04", "#db2777", "#4f46e5", "#059669", "#7c3aed", "#b45309",
)
PROJECT_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
KANBAN_DONE_DAYS = 14


def ensure_project_color_storage(cur: psycopg.Cursor) -> None:
    cur.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS color TEXT;")


def normalize_project_color(value: object) -> str | None:
    text = str(value or "").strip()
    return text.lower() if PROJECT_COLOR_RE.match(text) else None


def resolve_project_color(project_id: int, stored_color: object) -> str:
    return normalize_project_color(stored_color) or PROJECT_COLOR_PALETTE[int(project_id) % len(PROJECT_COLOR_PALETTE)]


def kanban_column(status: str, planned_date: date | None, today: date) -> str:
    """Columna del Kanban: HOY agrupa lo abierto con fecha de hoy o anterior."""
    if status == "CLOSED":
        return "DONE"
    if status == "IN_PROGRESS":
        return "IN_PROGRESS"
    if status == "PAUSED":
        return "WAITING"
    if planned_date is not None and planned_date <= today:
        return "TODAY"
    return "TODO"


def kanban_days_overdue(status: str, planned_date: date | None, today: date) -> int:
    if status == "CLOSED" or planned_date is None or planned_date >= today:
        return 0
    return (today - planned_date).days




def ensure_project_notes_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS project_notes (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT REFERENCES projects(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            comment TEXT,
            note_type TEXT NOT NULL DEFAULT 'GENERAL' CHECK (note_type IN ('GENERAL', 'REUNION')),
            note_date DATE NOT NULL,
            checklist JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    cur.execute(
        """
        ALTER TABLE project_notes
        ADD COLUMN IF NOT EXISTS project_id BIGINT REFERENCES projects(id) ON DELETE SET NULL;
        """
    )
    cur.execute(
        """
        ALTER TABLE project_notes
        ADD COLUMN IF NOT EXISTS note_type TEXT NOT NULL DEFAULT 'GENERAL';
        """
    )
    cur.execute(
        """
        UPDATE project_notes
        SET note_type = 'GENERAL'
        WHERE note_type IS NULL OR BTRIM(note_type) = '';
        """
    )


def _normalize_note_payload(payload: NoteCreateIn | NoteUpdateIn) -> tuple[int | None, str, str | None, str, date, list[dict[str, object]]]:
    title = (payload.title or "").strip()
    comment = (payload.comment or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if not payload.date:
        raise HTTPException(status_code=400, detail="Date is required")
    try:
        parsed_date = date.fromisoformat(payload.date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date")

    project_id = payload.projectId if payload.projectId and payload.projectId > 0 else None
    note_type = (payload.type or "General").strip().upper()
    if note_type not in NOTE_TYPES:
        raise HTTPException(status_code=400, detail="Invalid note type")

    checklist: list[dict[str, object]] = []
    for item in payload.checklist or []:
        text = (item.text or "").strip()
        if not text:
            continue
        checklist.append({"text": text, "done": bool(item.done)})

    return project_id, title, (comment or None), note_type, parsed_date, checklist


def _split_description_subtasks(raw_description: str | None) -> tuple[str, list[dict[str, object]]]:
    text = (raw_description or "")
    marker_idx = text.find(SUBTASKS_MARKER)
    if marker_idx < 0:
        return text, []
    description = text[:marker_idx].rstrip()
    tail = text[marker_idx + len(SUBTASKS_MARKER):]
    subtasks: list[dict[str, object]] = []
    for line in tail.splitlines():
        row = line.strip()
        if row.startswith("[ ] "):
            subtasks.append({"text": row[4:].strip(), "done": False})
        elif row.startswith("[x] ") or row.startswith("[X] "):
            subtasks.append({"text": row[4:].strip(), "done": True})
    return description, [item for item in subtasks if item.get("text")]


def _compose_description_subtasks(description: str, subtasks: list[dict[str, object]]) -> str:
    clean_description = (description or "").strip()
    clean_subtasks = [item for item in subtasks if (item.get("text") or "").strip()]
    if not clean_subtasks:
        return clean_description
    lines = [f"[{'x' if bool(item.get('done')) else ' '}] {(item.get('text') or '').strip()}" for item in clean_subtasks]
    return clean_description + SUBTASKS_MARKER + '\n'.join(lines)

def ensure_all_orders_snapshot_storage(cur: psycopg.Cursor) -> None:
    """Foto completa e independiente de cada importacion ALL (AllOrders).

    A diferencia de project_snapshot (pensado para el seguimiento semanal
    incremental de OTS, con COALESCE entre importaciones), aqui cada fila
    de cada AllOrders se guarda tal cual viene, sin mezclarse con datos de
    otras importaciones. Los informes que necesiten "que dice el AllOrders
    ahora mismo" o "que decia hace N semanas" consultan esta tabla en vez
    de reconstruir el estado desde project_snapshot.
    """
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS all_orders_snapshot (
            id BIGSERIAL PRIMARY KEY,
            import_file_id BIGINT REFERENCES import_file(id) ON DELETE CASCADE,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            project_code TEXT NOT NULL,
            project_name TEXT,
            client TEXT,
            company TEXT,
            team TEXT,
            project_manager TEXT,
            consultant TEXT,
            project_type TEXT,
            service_type TEXT,
            internal_status TEXT,
            order_phase TEXT,
            offer_code TEXT,
            date_kickoff DATE,
            date_design DATE,
            date_validation DATE,
            date_golive DATE,
            date_reception DATE,
            date_end DATE,
            ordered_n NUMERIC,
            ordered_e NUMERIC,
            ordered_total NUMERIC,
            real_hours NUMERIC,
            progress_w NUMERIC,
            comments TEXT
        );
        """
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_all_orders_snapshot_import
        ON all_orders_snapshot (import_file_id);
        """
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_all_orders_snapshot_code_time
        ON all_orders_snapshot (project_code, imported_at DESC);
        """
    )
    # Campos del AllOrders que usa el informe de direccion: avance (Status %),
    # importe del pedido (Payment Total) y % facturado (Payment Inv.).
    cur.execute(
        """
        ALTER TABLE all_orders_snapshot
        ADD COLUMN IF NOT EXISTS status_pct NUMERIC,
        ADD COLUMN IF NOT EXISTS payment_total NUMERIC,
        ADD COLUMN IF NOT EXISTS payment_inv NUMERIC,
        ADD COLUMN IF NOT EXISTS kickoff_ok BOOLEAN,
        ADD COLUMN IF NOT EXISTS design_ok BOOLEAN,
        ADD COLUMN IF NOT EXISTS validation_ok BOOLEAN,
        ADD COLUMN IF NOT EXISTS golive_ok BOOLEAN,
        ADD COLUMN IF NOT EXISTS reception_ok BOOLEAN,
        ADD COLUMN IF NOT EXISTS end_ok BOOLEAN;
        """
    )


def ensure_general_internal_project(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        INSERT INTO projects (project_code, project_name, team, project_manager, consultant, status, is_historical)
        VALUES (%s, %s, %s, %s, %s, %s, FALSE)
        ON CONFLICT (project_code)
        DO UPDATE SET
            project_name = EXCLUDED.project_name,
            team = EXCLUDED.team,
            status = EXCLUDED.status,
            is_historical = FALSE
        """,
        (
            GENERAL_INTERNAL_PROJECT_CODE,
            GENERAL_INTERNAL_PROJECT_NAME,
            "AMPLIACIONES",
            "INTERNO",
            "INTERNO",
            "ACTIVE",
        ),
    )


def historical_week_label(snapshot_year: int, snapshot_week: int) -> str:
    return f"{snapshot_year}-W{snapshot_week:02d}"


def move_project_to_historical(
    cur: psycopg.Cursor,
    project_id: int,
    project_fields: dict,
    moved_to_historical_week: str,
    filename: str,
) -> None:
    cur.execute(
        """
        UPDATE projects
        SET is_historical = TRUE
        WHERE id = %s
        """,
        (project_id,),
    )
    cur.execute(
        """
        SELECT ordered_total, real_hours, desviacion_pct
        FROM project_snapshot
        WHERE project_id = %s
        ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
        LIMIT 1
        """,
        (project_id,),
    )
    latest_snapshot = cur.fetchone()
    ordered_total = latest_snapshot[0] if latest_snapshot else None
    real_hours = latest_snapshot[1] if latest_snapshot else None
    desviacion_pct = latest_snapshot[2] if latest_snapshot else None

    cur.execute(
        """
        INSERT INTO projects_historical (
            project_code, project_name, client, company, team, project_manager,
            consultant, status, moved_to_historical_week, progress_w,
            ordered_total, real_hours, desviacion_pct,
            moved_to_historical_at, last_import_filename
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 100, %s, %s, %s, now(), %s)
        ON CONFLICT (project_code)
        DO UPDATE SET
            project_name = EXCLUDED.project_name,
            client = EXCLUDED.client,
            company = EXCLUDED.company,
            team = EXCLUDED.team,
            project_manager = EXCLUDED.project_manager,
            consultant = EXCLUDED.consultant,
            status = EXCLUDED.status,
            moved_to_historical_week = EXCLUDED.moved_to_historical_week,
            progress_w = 100,
            ordered_total = EXCLUDED.ordered_total,
            real_hours = EXCLUDED.real_hours,
            desviacion_pct = EXCLUDED.desviacion_pct,
            moved_to_historical_at = now(),
            last_import_filename = EXCLUDED.last_import_filename
        """,
        (
            project_fields.get("project_code"),
            project_fields.get("project_name"),
            project_fields.get("client"),
            project_fields.get("company"),
            project_fields.get("team"),
            project_fields.get("project_manager"),
            project_fields.get("consultant"),
            project_fields.get("status"),
            moved_to_historical_week,
            ordered_total,
            real_hours,
            desviacion_pct,
            filename,
        ),
    )


def restore_project_from_historical(cur: psycopg.Cursor, project_code: str) -> None:
    cur.execute(
        """
        UPDATE projects
        SET is_historical = FALSE
        WHERE project_code = %s
        """,
        (project_code,),
    )
    cur.execute(
        """
        DELETE FROM projects_historical
        WHERE project_code = %s
        """,
        (project_code,),
    )

PHASES_INFO = (
    ("date_kickoff", "Kick-off"),
    ("date_design", "Design"),
    ("date_validation", "Validation"),
    ("date_golive", "Go-live"),
    ("date_reception", "Reception"),
    ("date_end", "End"),
)


def _indicator_to_color(status: str) -> str:
    if status == "red":
        return "red"
    if status in {"orange", "amber"}:
        return "orange"
    return "green"


def compute_productivity_indicator(weekly: list[dict]) -> str:
    if len(weekly) < 2:
        return "orange"
    latest = weekly[-1]
    prev = weekly[-2]

    latest_real = to_float(latest.get("real_hours"))
    prev_real = to_float(prev.get("real_hours"))
    latest_theoretical = to_float(latest.get("horas_teoricas"))
    prev_theoretical = to_float(prev.get("horas_teoricas"))

    if (
        latest_real is None
        or prev_real is None
        or latest_theoretical is None
        or prev_theoretical is None
    ):
        return "orange"

    gradient_real = latest_real - prev_real
    gradient_theoretical = latest_theoretical - prev_theoretical
    if gradient_theoretical < gradient_real:
        return "red"
    return "green"


def compute_deviation_indicator(weekly: list[dict]) -> str:
    if len(weekly) < 1:
        return "orange"
    latest = weekly[-1]

    latest_dev = to_float(latest.get("desviacion_pct"))
    if latest_dev is None:
        return "orange"
    if latest_dev > 0:
        return "red"
    return "green"


def compute_phase_indicator(phases_history: list[dict]) -> str:
    if len(phases_history) < 2:
        return "orange"

    prev = phases_history[-2]
    curr = phases_history[-1]
    for key, _label in PHASES_INFO:
        if prev.get(key) != curr.get(key):
            return "red"
    return "green"


def compute_area_personal_indicator_status(*indicator_statuses: str) -> str:
    red_count = sum(1 for status in indicator_statuses if _indicator_to_color(status) == "red")
    if red_count >= 2:
        return "red"
    if red_count == 1:
        return "orange"
    return "green"


def stopped_unplanned_row_class(is_stopped: bool, is_unplanned: bool) -> str:
    # Stopped takes precedence when a project matches both conditions.
    if is_stopped:
        return "row-stopped"
    if is_unplanned:
        return "row-unplanned"
    return ""


# ---------- WEB ----------
@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    q: str = Query(""),
    my_projects: bool = Query(True),
    include_historical: bool = Query(False),
    team_filter: list[str] = Query(default=[]),
):
    pm_name = get_configured_pm_name()
    team_options = [
        {"label": "BD1", "value": "BD1", "patterns": ["BD1", "%Badajo%T1%"]},
        {"label": "BD2", "value": "BD2", "patterns": ["BD2", "%Badajo%T2%"]},
        {"label": "T1", "value": "T1", "patterns": ["Ampliaciones T1"]},
        {"label": "T2", "value": "T2", "patterns": ["Ampliaciones T2"]},
        {"label": "T3", "value": "T3", "patterns": ["Ampliaciones T3"]},
        {"label": "T4", "value": "T4", "patterns": ["Ampliaciones T4"]},
    ]
    team_options_by_value = {option["value"]: option for option in team_options}
    selected_team_filters = [
        value for value in team_filter if value in team_options_by_value
    ]
    selected_team_patterns = [
        pattern
        for value in selected_team_filters
        for pattern in team_options_by_value[value]["patterns"]
    ]
    projects = fetch_project_list(
        search_query=q,
        pm_name=pm_name if my_projects else None,
        include_historical=include_historical,
        team_filters=selected_team_patterns,
    )
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "projects": projects,
            "pm_name": pm_name,
            "q": (q or "").strip(),
            "my_projects": my_projects,
            "include_historical": include_historical,
            "team_options": team_options,
            "selected_team_filters": selected_team_filters,
        },
    )


@app.get("/estado-proyecto", response_class=HTMLResponse)
def estado_proyecto(request: Request):
    return templates.TemplateResponse("project.html", {"request": request})


@app.get("/consultas", response_class=HTMLResponse)
def consultas(request: Request):
    supported_queries = {
        "desviaciones": "Desviaciones",
        "stopped_unplanned": "Stopped / No planificados",
        "hours_without_progress": "Horas reales sin avance",
    }
    consulta = request.query_params.get("consulta")
    if consulta not in supported_queries:
        consulta = None
    applied = request.query_params.get("applied") == "1"

    selected_teams = [
        value for value in request.query_params.getlist("equipo") if value
    ]
    selected_phases = [
        value for value in request.query_params.getlist("order_phase") if value
    ]
    selected_status = (request.query_params.get("status") or "both").strip().lower()
    if selected_status not in {"planned", "stopped", "both"}:
        selected_status = "both"
    selected_project_managers = [
        value for value in request.query_params.getlist("pm") if value
    ]
    selected_project_name = (request.query_params.get("project_name") or "").strip()
    selected_project_code = (request.query_params.get("project_code") or "").strip()

    if consulta == "desviaciones" and applied:
        results, columns, numeric_columns, row_styles = fetch_deviations_results(
            selected_teams, selected_phases
        )
    elif consulta == "stopped_unplanned" and applied:
        results, columns, numeric_columns, row_styles = fetch_stopped_unplanned_results(
            selected_teams,
            selected_status,
        )
    elif consulta == "hours_without_progress" and applied:
        results, columns, numeric_columns, row_styles = fetch_increased_hours_without_progress_results(
            selected_teams,
            selected_project_name,
            selected_project_code,
            selected_project_managers,
        )
    else:
        results, columns, numeric_columns, row_styles = [], [], set(), []

    teams, phases, project_managers = fetch_filter_options()
    export_params = {"consulta": consulta} if consulta else {}
    if selected_teams:
        export_params["equipo"] = selected_teams
    if consulta == "desviaciones" and selected_phases:
        export_params["order_phase"] = selected_phases
    if consulta == "stopped_unplanned":
        export_params["status"] = selected_status
    if consulta == "hours_without_progress":
        if selected_project_name:
            export_params["project_name"] = selected_project_name
        if selected_project_code:
            export_params["project_code"] = selected_project_code
        if selected_project_managers:
            export_params["pm"] = selected_project_managers
    export_url = "/consultas/export"
    if export_params:
        export_url = f"{export_url}?{urllib.parse.urlencode(export_params, doseq=True)}"

    return templates.TemplateResponse(
        "queries.html",
        {
            "request": request,
            "results": results,
            "columns": columns,
            "numeric_columns": numeric_columns,
            "teams": teams,
            "phases": phases,
            "project_managers": project_managers,
            "selected_teams": selected_teams,
            "selected_phases": selected_phases,
            "selected_status": selected_status,
            "selected_project_managers": selected_project_managers,
            "selected_project_name": selected_project_name,
            "selected_project_code": selected_project_code,
            "selected_query": consulta,
            "supported_queries": supported_queries,
            "export_url": export_url,
            "show_results": applied and consulta in supported_queries,
            "row_styles": row_styles,
        },
    )


@app.get("/consultas/export")
def consultas_export(request: Request):
    consulta = request.query_params.get("consulta", "desviaciones")
    selected_teams = [
        value for value in request.query_params.getlist("equipo") if value
    ]
    selected_phases = [
        value for value in request.query_params.getlist("order_phase") if value
    ]
    selected_status = (request.query_params.get("status") or "both").strip().lower()
    selected_project_managers = [
        value for value in request.query_params.getlist("pm") if value
    ]
    selected_project_name = (request.query_params.get("project_name") or "").strip()
    selected_project_code = (request.query_params.get("project_code") or "").strip()

    if consulta == "desviaciones":
        results, columns, _numeric_columns, row_styles = fetch_deviations_results(
            selected_teams, selected_phases
        )
        filename = "consultas_desviaciones.xlsx"
    elif consulta == "stopped_unplanned":
        results, columns, _numeric_columns, row_styles = fetch_stopped_unplanned_results(
            selected_teams,
            selected_status,
        )
        filename = "consultas_stopped_unplanned.xlsx"
    elif consulta == "hours_without_progress":
        results, columns, _numeric_columns, row_styles = fetch_increased_hours_without_progress_results(
            selected_teams,
            selected_project_name,
            selected_project_code,
            selected_project_managers,
        )
        filename = "consultas_horas_sin_avance.xlsx"
    else:
        raise HTTPException(status_code=400, detail="Consulta no soportada")

    clean_results = [
        {key: value for key, value in row.items() if not str(key).startswith("_")}
        for row in results
    ]
    df = pd.DataFrame(clean_results, columns=columns)
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Consultas")
        worksheet = writer.sheets["Consultas"]
        header_fill = PatternFill("solid", fgColor="E5E7EB")
        header_font = Font(bold=True)
        header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        thin = Side(border_style="thin", color="D1D5DB")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        for col_idx, col_name in enumerate(columns, start=1):
            cell = worksheet.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment
            cell.border = border
            max_len = len(str(col_name))
            for value in df[col_name].astype(str).tolist():
                max_len = max(max_len, len(value))
            width = min(max_len + 2, 60 if col_name == "Comentario" else 24)
            worksheet.column_dimensions[get_column_letter(col_idx)].width = max(10, width)

        comment_idx = columns.index("Comentario") + 1 if "Comentario" in columns else None
        for row_idx in range(2, len(df) + 2):
            excel_row_style = row_styles[row_idx - 2] if row_idx - 2 < len(row_styles) else None
            fill = None
            if excel_row_style == "danger":
                fill = PatternFill("solid", fgColor="F8D7DA")
            elif excel_row_style == "warning":
                fill = PatternFill("solid", fgColor="FFF3CD")
            elif excel_row_style == "success":
                fill = PatternFill("solid", fgColor="D1E7DD")
            elif excel_row_style == "info":
                fill = PatternFill("solid", fgColor="D6E4FF")
            for col_idx in range(1, len(columns) + 1):
                cell = worksheet.cell(row=row_idx, column=col_idx)
                cell.border = border
                if fill is not None:
                    cell.fill = fill
                if col_idx == comment_idx:
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
    buffer.seek(0)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"'
    }
    return StreamingResponse(
        buffer,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers=headers,
    )


@app.get("/projects/{project_code}/indicators", response_class=HTMLResponse)
def project_indicators(request: Request, project_code: str):
    project_name = None
    try:
        with psycopg.connect(DB_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT project_name
                    FROM projects
                    WHERE project_code = %s
                      AND COALESCE(is_historical, FALSE) = FALSE
                    """,
                    (project_code,),
                )
                row = cur.fetchone()
                if row:
                    project_name = row[0]
    except Exception:
        project_name = None
    return templates.TemplateResponse(
        "indicators.html",
        {"request": request, "project_code": project_code, "project_name": project_name},
    )

@app.get("/importacion", response_class=HTMLResponse)
def importacion(request: Request):
    return templates.TemplateResponse("import.html", {"request": request})

def fetch_project_list(
    search_query: str = "",
    pm_name: str | None = None,
    include_historical: bool = False,
    team_filters: list[str] | None = None,
) -> list[dict]:
    where_clauses = []
    params: list[object] = []
    if include_historical:
        where_clauses.append("COALESCE(p.is_historical, FALSE) = TRUE")
    else:
        where_clauses.append("COALESCE(p.is_historical, FALSE) = FALSE")
    if pm_name:
        where_clauses.append("(p.project_manager = %s OR p.project_code = %s)")
        params.append(pm_name)
        params.append(GENERAL_INTERNAL_PROJECT_CODE)
    selected_team_patterns = [value for value in (team_filters or []) if value]
    if selected_team_patterns:
        where_clauses.append("BTRIM(p.team) ILIKE ANY(%s::text[])")
        params.append(selected_team_patterns)
    query = (search_query or "").strip()
    if query:
        where_clauses.append("(p.project_name ILIKE %s OR p.project_code ILIKE %s)")
        like = f"%{query}%"
        params.extend([like, like])
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_meeting_minutes_storage(cur)
            cur.execute(
                f"""
                SELECT p.id,
                       p.project_code,
                       p.project_name,
                       p.client,
                       p.team,
                       s.ordered_total,
                       s.ordered_n,
                       s.ordered_e,
                       s.real_hours,
                       s.desviacion_pct,
                       s.progress_w,
                       s.payment_inv,
                       COALESCE(task_counts.task_open_count, 0) AS task_open_count,
                       COALESCE(task_counts.pp_open_count, 0) AS pp_open_count,
                       COALESCE(notes_counts.notes_count, 0) AS notes_count,
                       COALESCE(minutes_counts.minutes_count, 0) AS minutes_count,
                       h.moved_to_historical_week
                FROM projects p
                LEFT JOIN projects_historical h ON UPPER(BTRIM(h.project_code)) = UPPER(BTRIM(p.project_code))
                LEFT JOIN LATERAL (
                    SELECT ordered_total,
                           ordered_n,
                           ordered_e,
                           real_hours,
                           desviacion_pct,
                           progress_w,
                           payment_inv
                    FROM project_snapshot
                    WHERE project_id = p.id
                    ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                    LIMIT 1
                ) s ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) FILTER (WHERE t.type = 'TASK' AND t.status <> 'CLOSED') AS task_open_count,
                           COUNT(*) FILTER (WHERE t.type = 'PP' AND t.status <> 'CLOSED') AS pp_open_count
                    FROM project_tasks t
                    WHERE t.project_id = p.id
                ) task_counts ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) AS notes_count
                    FROM project_notes n
                    WHERE n.project_id = p.id
                ) notes_counts ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) AS minutes_count
                    FROM meeting_minutes m
                    WHERE m.project_id = p.id
                ) minutes_counts ON TRUE
                {where_sql}
                """,
                params,
            )
            rows = cur.fetchall()

            projects = []
            for row in rows:
                project_id = row[0]
                cur.execute(
                    """
                    SELECT progress_w, desviacion_pct, real_hours, horas_teoricas
                    FROM project_snapshot
                    WHERE project_id = %s
                    ORDER BY snapshot_year ASC, snapshot_week ASC
                    """,
                    (project_id,),
                )
                weekly = [
                    {
                        "progress_w": r[0],
                        "desviacion_pct": r[1],
                        "real_hours": r[2],
                        "horas_teoricas": r[3],
                    }
                    for r in cur.fetchall()
                ]

                cur.execute(
                    """
                    SELECT date_kickoff, date_design, date_validation,
                           date_golive, date_reception, date_end
                    FROM project_snapshot
                    WHERE project_id = %s
                    ORDER BY snapshot_year ASC, snapshot_week ASC
                    """,
                    (project_id,),
                )
                phases_history = [
                    {
                        "date_kickoff": r[0],
                        "date_design": r[1],
                        "date_validation": r[2],
                        "date_golive": r[3],
                        "date_reception": r[4],
                        "date_end": r[5],
                    }
                    for r in cur.fetchall()
                ]

                productivity_status = compute_productivity_indicator(weekly)
                deviation_status = compute_deviation_indicator(weekly)
                phase_status = compute_phase_indicator(phases_history)
                overall_status = compute_area_personal_indicator_status(
                    productivity_status,
                    deviation_status,
                    phase_status,
                )
                if productivity_status == "green" and deviation_status == "green":
                    overall_status = "green"

                ordered_total = row[5]
                if ordered_total is None and (row[6] is not None or row[7] is not None):
                    ordered_total = (row[6] or 0) + (row[7] or 0)
                projects.append(
                    {
                        "project_id": project_id,
                        "project_code": row[1],
                        "project_name": row[2],
                        "client": row[3],
                        "team": row[4],
                        "ordered_total": ordered_total,
                        "real_hours": row[8],
                        "desviacion_pct": row[9],
                        "progress_w": row[10],
                        "payment_inv": row[11],
                        "tasks_count": int(row[12] or 0),
                        "pp_count": int(row[13] or 0),
                        "notes_count": int(row[14] or 0),
                        "minutes_count": int(row[15] or 0),
                        "moved_to_historical_week": row[16],
                        "indicator_status": overall_status,
                    }
                )

    return sorted(projects, key=lambda item: (item["project_name"] or "").lower())


@app.get("/menu-personal", response_class=HTMLResponse)
def menu_personal(request: Request):
    pm_name = get_configured_pm_name()
    projects = fetch_project_list(pm_name=pm_name)
    return templates.TemplateResponse(
        "menu_personal.html",
        {"request": request, "pm_name": pm_name, "projects": projects},
    )


def fetch_stopped_unplanned_results(
    teams: list[str],
    status: str,
) -> tuple[list[dict], list[str], set[str], list[str | None]]:
    selected_status = (status or "both").strip().lower()
    if selected_status not in {"planned", "stopped", "both"}:
        selected_status = "both"

    where_clauses = [
        "COALESCE(p.is_historical, FALSE) = FALSE",
        "NOT EXISTS (SELECT 1 FROM projects_historical h WHERE UPPER(BTRIM(h.project_code)) = UPPER(BTRIM(p.project_code)))",
    ]
    params: list[object] = []
    if teams:
        where_clauses.append("p.team = ANY(%s::text[])")
        params.append(teams)
    if selected_status == "stopped":
        where_clauses.append("s.order_phase = 'Stopped'")
    elif selected_status == "planned":
        where_clauses.append("s.date_end IS NULL")
    else:
        where_clauses.append("(s.order_phase = 'Stopped' OR s.date_end IS NULL)")

    where_sql = "WHERE " + " AND ".join(where_clauses)

    sql = f"""
    SELECT p.id AS project_id,
           p.project_code,
           p.project_name,
           p.team,
           s.order_phase,
           s.ordered_total,
           s.ordered_n,
           s.ordered_e,
           s.real_hours,
           s.desviacion_pct,
           s.progress_w,
           s.payment_inv,
           s.report_date,
           s.date_end,
           s.last_hito,
           COALESCE(task_counts.task_open_count, 0) AS task_open_count,
           COALESCE(task_counts.pp_open_count, 0) AS pp_open_count,
           COALESCE(notes_counts.notes_count, 0) AS notes_count
    FROM projects p
    LEFT JOIN LATERAL (
        SELECT ps.ordered_total,
               ps.ordered_n,
               ps.ordered_e,
               ps.real_hours,
               ps.desviacion_pct,
               ps.progress_w,
               ps.payment_inv,
               ps.report_date,
               ps.order_phase,
               ps.date_end,
               milestone.last_hito
        FROM project_snapshot ps
        LEFT JOIN LATERAL (
            SELECT m.title AS last_hito
            FROM (
                VALUES
                    ('Kick-off', ps.kickoff_ok, ps.date_kickoff, 1),
                    ('Design', ps.design_ok, ps.date_design, 2),
                    ('Validation', ps.validation_ok, ps.date_validation, 3),
                    ('Go-live', ps.golive_ok, ps.date_golive, 4),
                    ('Reception', ps.reception_ok, ps.date_reception, 5),
                    ('End', ps.end_ok, ps.date_end, 6)
            ) AS m(title, done, completed_at, seq)
            WHERE m.done IS TRUE
            ORDER BY m.completed_at DESC NULLS LAST, m.seq DESC
            LIMIT 1
        ) milestone ON TRUE
        WHERE ps.project_id = p.id
        ORDER BY ps.snapshot_year DESC, ps.snapshot_week DESC, ps.snapshot_at DESC
        LIMIT 1
    ) s ON TRUE
    LEFT JOIN LATERAL (
        SELECT COUNT(*) FILTER (WHERE t.type = 'TASK' AND t.status <> 'CLOSED') AS task_open_count,
               COUNT(*) FILTER (WHERE t.type = 'PP' AND t.status <> 'CLOSED') AS pp_open_count
        FROM project_tasks t
        WHERE t.project_id = p.id
    ) task_counts ON TRUE
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS notes_count
        FROM project_notes n
        WHERE n.project_id = p.id
    ) notes_counts ON TRUE
    {where_sql}
    ORDER BY s.report_date DESC, p.id DESC
    """

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    columns = [
        "Proyecto",
        "Código",
        "Equipo",
        "Order phase",
        "Date",
        "Hito",
        "H.Total",
        "H.Real",
        "Desviación",
        "% Avance",
        "% Facturación",
        "Nº Tasks",
        "Nº PP",
        "Nº Notes",
    ]
    numeric_columns = {"H.Total", "H.Real", "Desviación", "% Avance", "% Facturación"}
    results: list[dict] = []
    row_styles: list[str | None] = []

    for row in rows:
        ordered_total = row[5]
        if ordered_total is None and (row[6] is not None or row[7] is not None):
            ordered_total = (row[6] or 0) + (row[7] or 0)

        weekly = []
        phases_history = []
        with psycopg.connect(DB_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT progress_w, desviacion_pct, real_hours, horas_teoricas
                    FROM project_snapshot
                    WHERE project_id = %s
                    ORDER BY snapshot_year ASC, snapshot_week ASC
                    """,
                    (row[0],),
                )
                weekly_rows = cur.fetchall()
                weekly = [
                    {
                        "progress_w": r[0],
                        "desviacion_pct": r[1],
                        "real_hours": r[2],
                        "horas_teoricas": r[3],
                    }
                    for r in weekly_rows
                ]

                cur.execute(
                    """
                    SELECT date_kickoff, date_design, date_validation,
                           date_golive, date_reception, date_end
                    FROM project_snapshot
                    WHERE project_id = %s
                    ORDER BY snapshot_year ASC, snapshot_week ASC
                    """,
                    (row[0],),
                )
                phase_rows = cur.fetchall()
                phases_history = [
                    {
                        "date_kickoff": r[0],
                        "date_design": r[1],
                        "date_validation": r[2],
                        "date_golive": r[3],
                        "date_reception": r[4],
                        "date_end": r[5],
                    }
                    for r in phase_rows
                ]

        productivity_status = compute_productivity_indicator(weekly)
        deviation_status = compute_deviation_indicator(weekly)
        phase_status = compute_phase_indicator(phases_history)
        overall_status = compute_area_personal_indicator_status(
            productivity_status,
            deviation_status,
            phase_status,
        )
        if productivity_status == "green" and deviation_status == "green":
            overall_status = "green"

        is_stopped = row[4] == "Stopped"
        is_unplanned = row[13] is None
        row_class = stopped_unplanned_row_class(is_stopped, is_unplanned)
        row_style = "danger" if row_class == "row-stopped" else "info" if row_class == "row-unplanned" else None

        results.append(
            {
                "Proyecto": row[2],
                "Código": row[1],
                "Equipo": row[3],
                "Order phase": row[4],
                "Date": row[12],
                "Hito": row[14],
                "H.Total": to_float(ordered_total),
                "H.Real": to_float(row[8]),
                "Desviación": to_float(row[9]),
                "% Avance": to_float(row[10]),
                "% Facturación": to_float(row[11]),
                "Nº Tasks": int(row[15] or 0),
                "Nº PP": int(row[16] or 0),
                "Nº Notes": int(row[17] or 0),
                "_project_id": row[0],
                "_project_code": row[1],
                "_ordered_total": to_float(ordered_total),
                "_indicator_status": overall_status,
            }
        )
        row_styles.append(row_style)

    return results, columns, numeric_columns, row_styles


@app.get("/tasks", response_class=HTMLResponse)
def tasks_view(request: Request):
    return templates.TemplateResponse("tasks.html", {"request": request})


@app.get("/calendar", response_class=HTMLResponse)
def calendar_view(request: Request):
    return templates.TemplateResponse("calendar.html", {"request": request})


@app.get("/kanban", response_class=HTMLResponse)
def kanban_view(request: Request):
    return templates.TemplateResponse("kanban.html", {"request": request})


@app.get("/historicals", response_class=HTMLResponse)
def historicals(request: Request, q: str = Query("")):
    query = (q or "").strip()
    query_like = f"%{query}%"
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_historical_storage(cur)
            cur.execute(
                """
                SELECT h.project_code,
                       h.project_name,
                       h.client,
                       h.team,
                       h.project_manager,
                       h.moved_to_historical_week,
                       h.progress_w,
                       h.ordered_total,
                       h.real_hours,
                       h.desviacion_pct,
                       h.closed_hours_override
                FROM projects_historical h
                WHERE (%s = '' OR h.project_code ILIKE %s OR h.project_name ILIKE %s)
                ORDER BY h.moved_to_historical_week DESC, h.project_name ASC
                """,
                (query, query_like, query_like),
            )
            rows = cur.fetchall()
            tracking = fetch_closed_hours_tracking(cur)
            vanished = fetch_vanished_closures(cur)

    pending_reviews = sorted(
        (entry for entry in tracking.values() if entry["pending_review"]),
        key=lambda entry: abs(_hours_diff(entry)),
        reverse=True,
    )
    pending_vanished = sorted(
        (entry for entry in vanished.values() if entry["pending_review"]),
        key=lambda entry: entry["latest_hours"] or 0.0,
        reverse=True,
    )

    projects = [
        {
            "project_code": r[0],
            "project_name": r[1],
            "client": r[2],
            "team": r[3],
            "project_manager": r[4],
            "moved_to_historical_week": r[5],
            "progress_w": float(r[6]) if r[6] is not None else None,
            "ordered_total": float(r[7]) if r[7] is not None else None,
            "real_hours": float(r[8]) if r[8] is not None else None,
            "desviacion_pct": float(r[9]) if r[9] is not None else None,
            "closed_hours_override": float(r[10]) if r[10] is not None else None,
            "frozen_hours": (tracking.get(r[0]) or {}).get("frozen_hours"),
        }
        for r in rows
    ]
    return templates.TemplateResponse(
        "historicals.html",
        {
            "request": request,
            "projects": projects,
            "q": query,
            "pending_reviews": pending_reviews,
            "pending_vanished": pending_vanished,
        },
    )


def _hours_diff(entry: dict) -> float:
    return (entry["latest_hours"] or 0.0) - (entry["frozen_hours"] or 0.0)


class VanishedReviewIn(BaseModel):
    action: str


@app.post("/historicals/{project_code}/vanished-review")
def review_vanished_closure(project_code: str, payload: VanishedReviewIn):
    if payload.action not in ("keep", "exclude"):
        raise HTTPException(status_code=400, detail="Accion no valida")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            save_vanished_review(cur, project_code, payload.action)
        conn.commit()
    return {"ok": True}


class HistoricalHoursReviewIn(BaseModel):
    action: str
    source_hours: float


@app.post("/historicals/{project_code}/hours-review")
def review_historical_closed_hours(project_code: str, payload: HistoricalHoursReviewIn):
    if payload.action not in ("keep", "accept"):
        raise HTTPException(status_code=400, detail="Accion no valida")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            save_closed_hours_review(cur, project_code, payload.action, payload.source_hours)
        conn.commit()
    return {"ok": True}


class HistoricalClosedHoursIn(BaseModel):
    closed_hours_override: float | None = None


@app.patch("/historicals/{project_code}")
def update_historical_closed_hours(project_code: str, payload: HistoricalClosedHoursIn):
    if payload.closed_hours_override is not None and payload.closed_hours_override < 0:
        raise HTTPException(status_code=400, detail="Las horas no pueden ser negativas")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_historical_storage(cur)
            cur.execute(
                """
                UPDATE projects_historical
                SET closed_hours_override = %s
                WHERE project_code = %s
                RETURNING id
                """,
                (payload.closed_hours_override, project_code),
            )
            updated = cur.fetchone()
        conn.commit()
    if not updated:
        raise HTTPException(status_code=404, detail="Proyecto histórico no encontrado")
    return {"ok": True, "closed_hours_override": payload.closed_hours_override}


# ---------- API: Import ----------
@app.post("/imports")
async def import_excel(
    file: UploadFile = File(...),
    snapshot_year: int = Form(...),
    snapshot_week: int = Form(...),
    sheet: str = Form(""),
    mapping_version: str = Form(""),
    import_type: str = Form("OTS"),
):
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="File must be .xlsx or .xls")

    import_type = (import_type or "OTS").strip().upper()
    if import_type not in {"OTS", "ALL"}:
        raise HTTPException(status_code=400, detail="Import type must be OTS or ALL")

    with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
        tmp_path = tmp.name
        content = await file.read()
        tmp.write(content)

    df = read_and_normalize_excel(tmp_path, sheet)

    imported = 0
    skipped = 0
    archived = 0
    restored = 0

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_historical_storage(cur)
            ensure_all_orders_snapshot_storage(cur)
            ensure_project_snapshot_status_columns(cur)
            cur.execute(
                """
                INSERT INTO import_file (filename, snapshot_year, snapshot_week, mapping_version)
                VALUES (%s, %s, %s, %s)
                RETURNING id;
                """,
                (file.filename, snapshot_year, snapshot_week, mapping_version),
            )
            import_file_id = cur.fetchone()[0]

            for _, row in df.iterrows():
                project_fields, snapshot_fields = map_row(row)

                code = (project_fields.get("project_code") or "").strip()
                name = project_fields.get("project_name")

                if (name is None) or (str(name).strip().lower() in ("", "nan", "none")):
                    project_fields["project_name"] = f"(SIN NOMBRE) {code}"

                if not code:
                    skipped += 1
                    continue

                if import_type == "OTS":
                    pid = upsert_project(cur, project_fields)
                    snapshot_fields = import_snapshot_with_role_progress(
                        cur, pid, import_file_id, snapshot_year, snapshot_week, snapshot_fields
                    )
                    imported += 1
                    continue

                # Foto completa e incondicional de esta fila del AllOrders, tal cual
                # viene, independiente de si el proyecto se archiva/restaura o no.
                cur.execute(
                    """
                    INSERT INTO all_orders_snapshot (
                        import_file_id, project_code, project_name, client, company, team,
                        project_manager, consultant, project_type, service_type, internal_status,
                        order_phase, offer_code,
                        date_kickoff, date_design, date_validation, date_golive, date_reception, date_end,
                        ordered_n, ordered_e, ordered_total, real_hours, progress_w, comments,
                        status_pct, payment_total, payment_inv,
                        kickoff_ok, design_ok, validation_ok, golive_ok, reception_ok, end_ok
                    ) VALUES (
                        %(import_file_id)s, %(project_code)s, %(project_name)s, %(client)s, %(company)s, %(team)s,
                        %(project_manager)s, %(consultant)s, %(project_type)s, %(service_type)s, %(internal_status)s,
                        %(order_phase)s, %(offer_code)s,
                        %(date_kickoff)s, %(date_design)s, %(date_validation)s, %(date_golive)s, %(date_reception)s, %(date_end)s,
                        %(ordered_n)s, %(ordered_e)s, %(ordered_total)s, %(real_hours)s, %(progress_w)s, %(comments)s,
                        %(status_pct)s, %(payment_total)s, %(payment_inv)s,
                        %(kickoff_ok)s, %(design_ok)s, %(validation_ok)s, %(golive_ok)s, %(reception_ok)s, %(end_ok)s
                    )
                    """,
                    {
                        **snapshot_fields,
                        "status_pct": _to_float(row.get("status_pct")),
                        "import_file_id": import_file_id,
                        "project_code": code,
                        "project_name": project_fields.get("project_name"),
                        "client": project_fields.get("client"),
                        "company": project_fields.get("company"),
                    },
                )

                internal_status = str(snapshot_fields.get("internal_status") or "").strip().lower()
                moved_to_historical_week = historical_week_label(snapshot_year, snapshot_week)
                cur.execute(
                    """
                    SELECT id, COALESCE(is_historical, FALSE)
                    FROM projects
                    WHERE project_code = %s
                    """,
                    (code,),
                )
                existing_project = cur.fetchone()
                existing_project_id = existing_project[0] if existing_project else None
                existing_is_historical = bool(existing_project[1]) if existing_project else False

                existing_has_snapshot = False
                if existing_project_id is not None:
                    cur.execute(
                        "SELECT 1 FROM project_snapshot WHERE project_id = %s LIMIT 1",
                        (existing_project_id,),
                    )
                    existing_has_snapshot = cur.fetchone() is not None

                # Los proyectos ya archivados y sin ninguna fila de snapshot (huecos
                # de datos de importaciones ALL antiguas, antes de este fix) se
                # reprocesan para rellenar sus datos reales en vez de saltarlos.
                if existing_is_historical and internal_status in {"closed", "hided"} and existing_has_snapshot:
                    skipped += 1
                    continue

                pid = upsert_project(cur, project_fields)

                if internal_status in {"closed", "hided"}:
                    snapshot_fields = import_snapshot_with_role_progress(
                        cur, pid, import_file_id, snapshot_year, snapshot_week, snapshot_fields
                    )
                    move_project_to_historical(
                        cur,
                        pid,
                        project_fields,
                        moved_to_historical_week,
                        file.filename,
                    )
                    archived += 1
                    continue

                if internal_status == "normal":
                    cur.execute(
                        """
                        SELECT 1
                        FROM projects_historical
                        WHERE project_code = %s
                        """,
                        (code,),
                    )
                    historical_row = cur.fetchone()
                    if historical_row:
                        restore_project_from_historical(cur, code)
                        restored += 1

                    snapshot_fields = import_snapshot_with_role_progress(
                        cur, pid, import_file_id, snapshot_year, snapshot_week, snapshot_fields
                    )
                    imported += 1
                    continue

                skipped += 1

        conn.commit()

    return {
        "status": "ok",
        "import_type": import_type,
        "imported_rows": imported,
        "archived_rows": archived,
        "restored_rows": restored,
        "skipped_rows": skipped,
        "sheet": sheet,
    }


# ---------- API: Search (opcional, por si luego quieres autocompletar) ----------
@app.get("/projects/search")
def search_projects(q: str = Query(..., min_length=1), limit: int = 20):
    q_like = f"%{q}%"
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, project_code, project_name, client, team, status
                FROM projects
                WHERE COALESCE(is_historical, FALSE) = FALSE
                  AND (project_code ILIKE %s
                   OR project_name ILIKE %s
                   OR COALESCE(client,'') ILIKE %s)
                ORDER BY project_code
                LIMIT %s
                """,
                (q_like, q_like, q_like, limit),
            )
            rows = cur.fetchall()

    return [
        {
            "id": r[0],
            "project_code": r[1],
            "project_name": r[2],
            "client": r[3],
            "team": r[4],
            "status": r[5],
        }
        for r in rows
    ]


# ---------- API: Project state ----------


@app.get("/projects/non-historical")
def list_non_historical_projects(limit: int = 500):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, project_code, project_name
                FROM projects
                WHERE COALESCE(is_historical, FALSE) = FALSE
                ORDER BY project_code ASC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()

    return [
        {
            "id": r[0],
            "project_code": r[1],
            "project_name": r[2],
        }
        for r in rows
    ]

@app.get("/projects/{project_code}/state")
def project_state(project_code: str, weeks_back: int = 20):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, project_code, project_name, client, company, team, project_manager, consultant, status
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            p = cur.fetchone()
            if not p:
                raise HTTPException(status_code=404, detail="Project not found")

            project_id = p[0]

            cur.execute(
                """
                SELECT *
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 1
                """,
                (project_id,),
            )
            latest = cur.fetchone()
            if not latest:
                raise HTTPException(status_code=404, detail="No snapshots for project")

            colnames = [desc[0] for desc in cur.description]
            latest_dict = dict(zip(colnames, latest))

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week, snapshot_at,
                       progress_c, deviation_cd, payment_pending,
                       dist_c, dist_pm, dist_e
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT %s
                """,
                (project_id, weeks_back),
            )
            series_rows = cur.fetchall()

    series = [
        {
            "year": r[0],
            "week": r[1],
            "snapshot_at": r[2].isoformat() if r[2] else None,
            "progress_c": float(r[3]) if r[3] is not None else None,
            "deviation_cd": float(r[4]) if r[4] is not None else None,
            "payment_pending": float(r[5]) if r[5] is not None else None,
            "dist_c": float(r[6]) if r[6] is not None else None,
            "dist_pm": float(r[7]) if r[7] is not None else None,
            "dist_e": float(r[8]) if r[8] is not None else None,
        }
        for r in series_rows
    ]
    series = list(reversed(series))

    project = {
        "id": p[0],
        "project_code": p[1],
        "project_name": p[2],
        "client": p[3],
        "company": p[4],
        "team": p[5],
        "project_manager": p[6],
        "consultant": p[7],
        "status": p[8],
    }

    return {"project": project, "latest": latest_dict, "series": series}


# ---------- API: Project details ----------
@app.get("/projects/{project_code}/details")
def project_details(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            ensure_project_snapshot_status_columns(cur)
            cur.execute(
                """
                SELECT id, project_code, project_name, client, company, team, project_manager, consultant, status,
                       comments,
                       hours_design, hours_development, hours_pem, hours_hypercare,
                       hours_pm, hours_consultant, hours_technician,
                       consumed_hours_pm, consumed_hours_consultant, consumed_hours_technician
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            p = cur.fetchone()
            if not p:
                raise HTTPException(status_code=404, detail="Project not found")

            project_id = p[0]

            cur.execute(
                """
                SELECT *
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 2
                """,
                (project_id,),
            )
            snapshots = cur.fetchall()
            if not snapshots:
                raise HTTPException(status_code=404, detail="No snapshots for project")

            colnames = [desc[0] for desc in cur.description]
            latest_dict = dict(zip(colnames, snapshots[0]))
            previous_dict = dict(zip(colnames, snapshots[1])) if len(snapshots) > 1 else None

            cur.execute(
                """
                SELECT comments
                FROM project_snapshot
                WHERE project_id = %s
                  AND comments IS NOT NULL
                  AND comments <> ''
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 1
                """,
                (project_id,),
            )
            latest_comment_row = cur.fetchone()

    assigned_hours_phase = {
        "design": float(p[10] or 0),
        "development": float(p[11] or 0),
        "pem": float(p[12] or 0),
        "hypercare": float(p[13] or 0),
    }

    assigned_hours_role, consumed_hours_role, deviation_role, assigned_percentage_role = project_status_role_values(latest_dict)
    previous_consumed_hours_role = project_status_role_values(previous_dict)[1] if previous_dict else None
    consumed_hours_role_increment = project_status_consumed_role_increment(consumed_hours_role, previous_consumed_hours_role)
    progress_role = project_status_progress_values(latest_dict)
    progress_role_review = project_status_progress_review(latest_dict)
    pm_deviation_role = project_status_pm_deviation(latest_dict, consumed_hours_role)

    project = {
        "id": p[0],
        "project_code": p[1],
        "project_name": p[2],
        "client": p[3],
        "company": p[4],
        "team": p[5],
        "project_manager": p[6],
        "consultant": p[7],
        "status": p[8],
    }

    project_comment = p[9] if p[9] is not None else latest_dict.get("comments")
    excel_comments = latest_comment_row[0] if latest_comment_row else latest_dict.get("comments")
    return {
        "project": project,
        "latest": latest_dict,
        "assigned_hours_phase": assigned_hours_phase,
        "assigned_hours_role": assigned_hours_role,
        "assigned_percentage_role": assigned_percentage_role,
        "consumed_hours_role": consumed_hours_role,
        "consumed_hours_role_increment": consumed_hours_role_increment,
        "progress_role": progress_role,
        "progress_role_review": progress_role_review,
        "deviation_role": deviation_role,
        "pm_deviation_role": pm_deviation_role,
        "project_comment": normalize_comment(project_comment),
        "excel_comments": normalize_comment(excel_comments),
    }




def build_snapshot_report_word(payload: dict) -> bytes:
    project = payload["project"]
    latest = payload["latest"]
    weekly = payload["weekly"]
    week_label = f"{latest.get('snapshot_year')}-W{int(latest.get('snapshot_week') or 0):02d}"
    rows = []
    for item in weekly:
        rows.append(
            f"<tr><td>{html.escape(str(item.get('year') or ''))}-W{int(item.get('week') or 0):02d}</td>"
            f"<td>{html.escape(str(item.get('progress_w') if item.get('progress_w') is not None else 'N/A'))}</td>"
            f"<td>{html.escape(str(item.get('real_hours') if item.get('real_hours') is not None else 'N/A'))}</td>"
            f"<td>{html.escape(str(item.get('horas_teoricas') if item.get('horas_teoricas') is not None else 'N/A'))}</td></tr>"
        )
    body = f"""
    <html><head><meta charset="utf-8"></head><body>
    <h1>Informe de proyecto</h1>
    <p><b>Proyecto:</b> {html.escape(str(project.get('project_name') or 'N/A'))}</p>
    <p><b>Código:</b> {html.escape(str(project.get('project_code') or 'N/A'))}</p>
    <p><b>Semana:</b> {html.escape(week_label)}</p>
    <h2>Snapshots</h2>
    <table border="1" cellspacing="0" cellpadding="4">
      <tr><th>Semana</th><th>Avance</th><th>Horas reales</th><th>Horas teóricas</th></tr>
      {''.join(rows)}
    </table>
    </body></html>
    """
    return body.encode("utf-8")


def build_report_filename(project_name: object, project_code: object, snapshot_week: object, extension: str) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(project_name or project_code or "proyecto")).strip("_") or "proyecto"
    safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", str(project_code or "codigo")).strip("_") or "codigo"
    week_label = f"W{int(snapshot_week or 0):02d}"
    return f"{safe_name}_{safe_code}_{week_label}.{extension}"

@app.get("/projects/{project_code}/report.pdf")
def project_snapshot_pdf(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            cur.execute(
                """
                SELECT id, project_code, project_name, client, team, project_manager, consultant
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            project_row = cur.fetchone()
            if not project_row:
                raise HTTPException(status_code=404, detail="Project not found")
            project_id = project_row[0]

            cur.execute(
                """
                SELECT hours_pm, hours_consultant, hours_technician,
                       consumed_hours_pm, consumed_hours_consultant, consumed_hours_technician
                FROM projects
                WHERE id = %s
                """,
                (project_id,),
            )
            role_hours_row = cur.fetchone()

            cur.execute(
                """
                SELECT *
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 1
                """,
                (project_id,),
            )
            latest = cur.fetchone()
            if not latest:
                raise HTTPException(status_code=404, detail="No snapshots for project")
            latest_cols = [desc[0] for desc in cur.description]
            latest_dict = dict(zip(latest_cols, latest))

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week,
                       progress_w, desviacion_pct,
                       real_hours, horas_teoricas
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year ASC, snapshot_week ASC
                """,
                (project_id,),
            )
            weekly_rows = cur.fetchall()

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week,
                       date_kickoff, date_design, date_validation,
                       date_golive, date_reception, date_end
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year ASC, snapshot_week ASC
                """,
                (project_id,),
            )
            phase_rows = cur.fetchall()

            cur.execute(
                """
                SELECT comments
                FROM project_snapshot
                WHERE project_id = %s
                  AND comments IS NOT NULL
                  AND comments <> ''
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 1
                """,
                (project_id,),
            )
            comment_row = cur.fetchone()

    weekly = [
        {
            "year": r[0],
            "week": r[1],
            "progress_w": to_float(r[2]),
            "desviacion_pct": to_float(r[3]),
            "real_hours": to_float(r[4]),
            "horas_teoricas": to_float(r[5]),
        }
        for r in weekly_rows
    ]
    phases_history = [
        {
            "year": r[0],
            "week": r[1],
            "date_kickoff": to_date_iso(r[2]),
            "date_design": to_date_iso(r[3]),
            "date_validation": to_date_iso(r[4]),
            "date_golive": to_date_iso(r[5]),
            "date_reception": to_date_iso(r[6]),
            "date_end": to_date_iso(r[7]),
        }
        for r in phase_rows
    ]

    project = {
        "id": project_row[0],
        "project_code": project_row[1],
        "project_name": project_row[2],
        "client": project_row[3],
        "team": project_row[4],
        "project_manager": project_row[5],
        "consultant": project_row[6],
    }
    comment_text = normalize_comment(comment_row[0]) if comment_row else normalize_comment(latest_dict.get("comments"))
    payload = {
        "project": project,
        "latest": latest_dict,
        "weekly": weekly,
        "phases": phases_history,
        "assigned_hours_role": {
            "pm": to_float(role_hours_row[0]) if role_hours_row else 0.0,
            "consultant": to_float(role_hours_row[1]) if role_hours_row else 0.0,
            "technician": to_float(role_hours_row[2]) if role_hours_row else 0.0,
        },
        "consumed_hours_role": {
            "pm": to_float(role_hours_row[3]) if role_hours_row else 0.0,
            "consultant": to_float(role_hours_row[4]) if role_hours_row else 0.0,
            "technician": to_float(role_hours_row[5]) if role_hours_row else 0.0,
        },
        "comment": comment_text,
        "indicators": {
            "productivity": compute_productivity_indicator(weekly),
            "deviation": compute_deviation_indicator(weekly),
            "phase": compute_phase_indicator(phases_history),
        },
    }
    pdf_bytes = build_snapshot_report_pdf(payload)
    filename = build_report_filename(project.get("project_name"), project_code, latest_dict.get("snapshot_week"), "pdf")
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/project-tasks")
def create_project_task(payload: ProjectTaskCreateIn):
    task_type = (payload.type or "").strip().upper()
    owner_role = (payload.owner_role or "").strip().upper()
    status = (payload.status or "OPEN").strip().upper()
    title = (payload.title or "").strip()
    description = (payload.description or "").strip()
    notes = (payload.notes or "").strip()

    if task_type not in TASK_TYPES:
        raise HTTPException(status_code=400, detail="Invalid task type")
    if owner_role not in TASK_OWNER_ROLES:
        raise HTTPException(status_code=400, detail="Invalid owner role")
    if status not in TASK_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if not description:
        raise HTTPException(status_code=400, detail="Description is required")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT id
                FROM projects
                WHERE id = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (payload.project_id,),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Project not found")

            cur.execute("SELECT now()")
            saved_at = cur.fetchone()[0].isoformat()
            notes_log = [] if not notes else [{"notes": notes, "created_at": saved_at, "updated_at": saved_at}]
            cur.execute(
                """
                INSERT INTO project_tasks (project_id, type, owner_role, planned_date, status, title, description, notes_log)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (payload.project_id, task_type, owner_role, payload.planned_date, status, title, description, Json(notes_log)),
            )
            row = cur.fetchone()
        conn.commit()
    return {"id": row[0], "status": "ok"}


@app.get("/project-tasks")
def list_project_tasks(
    project_id: int | None = None,
    include_closed: bool = False,
    task_type: str | None = Query(default=None, alias="type"),
    start_date: str | None = None,
    end_date: str | None = None,
):
    where = ["COALESCE(p.is_historical, FALSE) = FALSE"]
    params: list[object] = []
    if project_id is not None:
        where.append("t.project_id = %s")
        params.append(project_id)

    normalized_type = (task_type or "").strip().upper()
    if normalized_type:
        if normalized_type not in TASK_TYPES:
            raise HTTPException(status_code=400, detail="Invalid task type")
        where.append("t.type = %s")
        params.append(normalized_type)

    if not include_closed:
        where.append("t.status <> 'CLOSED'")

    parsed_start: date | None = None
    parsed_end: date | None = None
    if start_date:
        try:
            parsed_start = date.fromisoformat(start_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid start_date")
    if end_date:
        try:
            parsed_end = date.fromisoformat(end_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid end_date")
    if parsed_start and parsed_end and parsed_end < parsed_start:
        raise HTTPException(status_code=400, detail="Invalid date range")
    if parsed_start:
        where.append("t.planned_date >= %s")
        params.append(parsed_start)
    if parsed_end:
        where.append("t.planned_date <= %s")
        params.append(parsed_end)

    where_sql = " AND ".join(where)
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            ensure_project_color_storage(cur)
            cur.execute(
                f"""
                SELECT t.id, t.project_id, p.project_code, p.project_name,
                       t.type, t.owner_role, t.planned_date, t.status, t.title, t.description,
                       t.notes_log, t.created_at, t.updated_at, p.color
                FROM project_tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE {where_sql}
                ORDER BY t.created_at DESC, t.id DESC
                """,
                params,
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "project_id": r[1],
            "project_code": r[2],
            "project_name": r[3],
            "type": r[4],
            "owner_role": r[5],
            "planned_date": to_date_iso(r[6]),
            "status": r[7],
            "title": r[8],
            "description": r[9],
            "notes": latest_task_notes(r[10]),
            "notes_log": normalize_task_notes_log(r[10]),
            "created_at": r[11].isoformat() if r[11] else None,
            "updated_at": r[12].isoformat() if r[12] else None,
            "project_color": resolve_project_color(r[1], r[13]),
        }
        for r in rows
    ]


@app.get("/api/kanban/tasks")
def list_kanban_tasks(done_days: int = Query(default=KANBAN_DONE_DAYS, ge=0, le=365)):
    today = date.today()
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            ensure_project_color_storage(cur)
            cur.execute(
                """
                SELECT t.id, t.project_id, p.project_code, p.project_name, p.color,
                       t.type, t.owner_role, t.planned_date, t.status, t.title, t.description,
                       t.notes_log, t.updated_at
                FROM project_tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE COALESCE(p.is_historical, FALSE) = FALSE
                  AND (t.status <> 'CLOSED' OR t.updated_at >= now() - make_interval(days => %s))
                ORDER BY t.planned_date ASC NULLS LAST, t.id ASC
                """,
                (done_days,),
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "project_id": r[1],
            "project_code": r[2],
            "project_name": r[3],
            "project_color": resolve_project_color(r[1], r[4]),
            "type": r[5],
            "owner_role": r[6],
            "planned_date": to_date_iso(r[7]),
            "status": r[8],
            "title": r[9],
            "description": r[10],
            "notes": latest_task_notes(r[11]),
            "notes_log": normalize_task_notes_log(r[11]),
            "updated_at": r[12].isoformat() if r[12] else None,
            "column": kanban_column(r[8], r[7], today),
            "days_overdue": kanban_days_overdue(r[8], r[7], today),
        }
        for r in rows
    ]


@app.patch("/project-tasks/{task_id}/kanban")
def move_project_task_kanban(task_id: int, payload: ProjectTaskKanbanMoveIn):
    """Mueve una tarjeta: cambia estado y/o fecha prevista (planned_date null la deja sin fecha)."""
    sets: list[str] = []
    params: list[object] = []
    if payload.status is not None:
        status = payload.status.strip().upper()
        if status not in TASK_STATUSES:
            raise HTTPException(status_code=400, detail="Invalid status")
        sets.append("status = %s")
        params.append(status)
    if "planned_date" in payload.model_fields_set:
        planned_date = None
        if payload.planned_date:
            try:
                planned_date = date.fromisoformat(payload.planned_date)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid planned_date")
        sets.append("planned_date = %s")
        params.append(planned_date)
    if not sets:
        raise HTTPException(status_code=400, detail="Nothing to update")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                f"""
                UPDATE project_tasks t
                SET {", ".join(sets)},
                    updated_at = now()
                FROM projects p
                WHERE t.id = %s
                  AND p.id = t.project_id
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                RETURNING t.id
                """,
                (*params, task_id),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Task not found")
        conn.commit()
    return {"status": "ok"}


@app.put("/api/projects/{project_id}/color")
def update_project_color(project_id: int, payload: ProjectColorIn):
    raw = (payload.color or "").strip()
    color = normalize_project_color(raw)
    if raw and not color:
        raise HTTPException(status_code=400, detail="Invalid color")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_color_storage(cur)
            cur.execute("UPDATE projects SET color = %s WHERE id = %s RETURNING id", (color, project_id))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Project not found")
        conn.commit()
    return {"status": "ok", "color": resolve_project_color(project_id, color)}


@app.get("/project-tasks/open-projects")
def list_open_task_projects():
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT DISTINCT p.id, p.project_code, p.project_name
                FROM project_tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE COALESCE(p.is_historical, FALSE) = FALSE
                  AND t.status <> 'CLOSED'
                ORDER BY p.project_name ASC, p.project_code ASC
                """
            )
            rows = cur.fetchall()
    return [
        {
            "project_id": r[0],
            "project_code": r[1],
            "project_name": r[2],
        }
        for r in rows
    ]


@app.patch("/project-tasks/{task_id}/status")
def update_project_task_status(task_id: int, payload: ProjectTaskStatusIn):
    status = (payload.status or "").strip().upper()
    if status not in TASK_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                UPDATE project_tasks t
                SET status = %s,
                    updated_at = now()
                FROM projects p
                WHERE t.id = %s
                  AND p.id = t.project_id
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                RETURNING t.id
                """,
                (status, task_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
        conn.commit()
    return {"status": "ok"}


@app.put("/project-tasks/{task_id}")
def update_project_task(task_id: int, payload: ProjectTaskUpdateIn):
    task_type = (payload.type or "").strip().upper()
    owner_role = (payload.owner_role or "").strip().upper()
    status = (payload.status or "").strip().upper()
    title = (payload.title or "").strip()
    description = (payload.description or "").strip()

    if task_type not in TASK_TYPES:
        raise HTTPException(status_code=400, detail="Invalid task type")
    if owner_role not in TASK_OWNER_ROLES:
        raise HTTPException(status_code=400, detail="Invalid owner role")
    if status not in TASK_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if not description:
        raise HTTPException(status_code=400, detail="Description is required")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                UPDATE project_tasks t
                SET type = %s,
                    owner_role = %s,
                    planned_date = %s,
                    status = %s,
                    title = %s,
                    description = %s,
                    updated_at = now()
                FROM projects p
                WHERE t.id = %s
                  AND p.id = t.project_id
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                RETURNING t.id
                """,
                (task_type, owner_role, payload.planned_date, status, title, description, task_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
        conn.commit()
    return {"status": "ok"}


@app.delete("/project-tasks/{task_id}")
def delete_project_task(task_id: int):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                DELETE FROM project_tasks t
                USING projects p
                WHERE t.id = %s
                  AND p.id = t.project_id
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                RETURNING t.id
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
        conn.commit()
    return {"status": "ok"}


@app.post("/project-tasks/{task_id}/notes")
def add_project_task_note(task_id: int, payload: ProjectTaskNoteIn):
    notes = (payload.notes or "").strip()
    if not notes:
        raise HTTPException(status_code=400, detail="Notes are required")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT t.notes_log, now()
                FROM project_tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE t.id = %s
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
            saved_at = row[1].isoformat()
            notes_log = normalize_task_notes_log(row[0])
            notes_log.append({"notes": notes, "created_at": saved_at, "updated_at": saved_at})
            cur.execute(
                """
                UPDATE project_tasks
                SET notes_log = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (Json(notes_log), task_id),
            )
        conn.commit()
    return {"status": "ok", "notes": latest_task_notes(notes_log), "notes_log": notes_log}


@app.put("/project-tasks/{task_id}/notes/{note_index}")
def update_project_task_note(task_id: int, note_index: int, payload: ProjectTaskNoteIn):
    notes = (payload.notes or "").strip()
    if not notes:
        raise HTTPException(status_code=400, detail="Notes are required")

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT t.notes_log, now()
                FROM project_tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE t.id = %s
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
            notes_log = normalize_task_notes_log(row[0])
            if note_index < 0 or note_index >= len(notes_log):
                raise HTTPException(status_code=404, detail="Note not found")
            saved_at = row[1].isoformat()
            created_at = notes_log[note_index].get("created_at") or notes_log[note_index].get("saved_at") or saved_at
            notes_log[note_index] = {"notes": notes, "created_at": created_at, "updated_at": saved_at, "saved_at": saved_at}
            cur.execute(
                """
                UPDATE project_tasks
                SET notes_log = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (Json(notes_log), task_id),
            )
        conn.commit()
    return {"status": "ok", "notes": latest_task_notes(notes_log), "notes_log": notes_log}


@app.patch("/project-tasks/{task_id}/subtasks/{subtask_index}")
def toggle_project_task_subtask(task_id: int, subtask_index: int, payload: ChecklistToggleIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT description
                FROM project_tasks
                WHERE id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
            description, subtasks = _split_description_subtasks(row[0])
            if subtask_index < 0 or subtask_index >= len(subtasks):
                raise HTTPException(status_code=404, detail="Checklist item not found")
            subtasks[subtask_index]["done"] = bool(payload.done)
            cur.execute(
                """
                UPDATE project_tasks
                SET description = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (_compose_description_subtasks(description, subtasks), task_id),
            )
        conn.commit()
    return {"status": "ok"}


@app.patch("/project-notes/{note_id}/checklist/{item_index}")
@app.patch("/notes/{note_id}/checklist/{item_index}")
def toggle_note_checklist(note_id: int, item_index: int, payload: ChecklistToggleIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_notes_storage(cur)
            cur.execute(
                """
                SELECT checklist
                FROM project_notes
                WHERE id = %s
                """,
                (note_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Note not found")
            checklist = list(row[0] or [])
            if item_index < 0 or item_index >= len(checklist):
                raise HTTPException(status_code=404, detail="Checklist item not found")
            checklist[item_index]["done"] = bool(payload.done)
            cur.execute(
                """
                UPDATE project_notes
                SET checklist = %s::jsonb,
                    updated_at = now()
                WHERE id = %s
                """,
                (Json(checklist), note_id),
            )
        conn.commit()
    return {"status": "ok"}


@app.post("/notes")
@app.post("/project-notes")
def create_note(payload: NoteCreateIn):
    project_id, title, comment, note_type, parsed_date, checklist = _normalize_note_payload(payload)

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_notes_storage(cur)
            if project_id is not None:
                cur.execute(
                    """
                    SELECT id
                    FROM projects
                    WHERE id = %s
                      AND COALESCE(is_historical, FALSE) = FALSE
                    """,
                    (project_id,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail="Project not found")
            cur.execute(
                """
                INSERT INTO project_notes (project_id, title, comment, note_type, note_date, checklist)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (project_id, title, comment, note_type, parsed_date, Json(checklist)),
            )
            row = cur.fetchone()
        conn.commit()
    return {"id": row[0], "status": "ok"}


@app.put("/notes/{note_id}")
@app.put("/project-notes/{note_id}")
def update_note(note_id: int, payload: NoteUpdateIn):
    project_id, title, comment, note_type, parsed_date, checklist = _normalize_note_payload(payload)

    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_notes_storage(cur)
            if project_id is not None:
                cur.execute(
                    """
                    SELECT id
                    FROM projects
                    WHERE id = %s
                      AND COALESCE(is_historical, FALSE) = FALSE
                    """,
                    (project_id,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail="Project not found")
            cur.execute(
                """
                UPDATE project_notes
                SET project_id = %s,
                    title = %s,
                    comment = %s,
                    note_type = %s,
                    note_date = %s,
                    checklist = %s::jsonb,
                    updated_at = now()
                WHERE id = %s
                RETURNING id
                """,
                (project_id, title, comment, note_type, parsed_date, Json(checklist), note_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Note not found")
        conn.commit()
    return {"status": "ok"}


@app.delete("/notes/{note_id}")
@app.delete("/project-notes/{note_id}")
def delete_note(note_id: int):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_notes_storage(cur)
            cur.execute(
                """
                DELETE FROM project_notes
                WHERE id = %s
                RETURNING id
                """,
                (note_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Note not found")
        conn.commit()
    return {"status": "ok"}


@app.get("/notes")
@app.get("/project-notes")
def list_notes(start_date: str | None = None, end_date: str | None = None, projectId: int | None = None):
    parsed_start: date | None = None
    parsed_end: date | None = None
    if start_date:
        try:
            parsed_start = date.fromisoformat(start_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid start_date")
    if end_date:
        try:
            parsed_end = date.fromisoformat(end_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid end_date")
    if parsed_start and parsed_end and parsed_end < parsed_start:
        raise HTTPException(status_code=400, detail="Invalid date range")

    where: list[str] = []
    params: list[object] = []
    if parsed_start:
        where.append("n.note_date >= %s")
        params.append(parsed_start)
    if parsed_end:
        where.append("n.note_date <= %s")
        params.append(parsed_end)
    if projectId is not None:
        where.append("n.project_id = %s")
        params.append(projectId)

    where_sql = "" if not where else f"WHERE {' AND '.join(where)}"
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_notes_storage(cur)
            cur.execute(
                f"""
                SELECT n.id, n.project_id, p.project_code, p.project_name,
                       n.title, n.comment, n.note_type, n.note_date, n.checklist, n.created_at, n.updated_at
                FROM project_notes n
                LEFT JOIN projects p ON p.id = n.project_id
                {where_sql}
                ORDER BY n.note_date ASC, n.created_at DESC, n.id DESC
                """,
                params,
            )
            rows = cur.fetchall()

    return [
        {
            "id": r[0],
            "projectId": r[1],
            "project_code": r[2],
            "project_name": r[3],
            "title": r[4],
            "comment": normalize_comment(r[5]),
            "type": (r[6] or "GENERAL").capitalize(),
            "date": to_date_iso(r[7]),
            "checklist": r[8] or [],
            "created_at": r[9].isoformat() if r[9] else None,
            "updated_at": r[10].isoformat() if r[10] else None,
        }
        for r in rows
    ]


@app.get("/projects/{project_code}/task-counters")
def project_task_counters(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_tasks_storage(cur)
            cur.execute(
                """
                SELECT p.id
                FROM projects p
                WHERE p.project_code = %s
                  AND COALESCE(p.is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Project not found")
            project_id = row[0]

            cur.execute(
                """
                SELECT type, COUNT(*)
                FROM project_tasks
                WHERE project_id = %s
                  AND status <> 'CLOSED'
                GROUP BY type
                """,
                (project_id,),
            )
            counts = {r[0]: int(r[1]) for r in cur.fetchall()}
            ensure_project_notes_storage(cur)
            cur.execute(
                """
                SELECT COUNT(*)
                FROM project_notes
                WHERE project_id = %s
                """,
                (project_id,),
            )
            notes_count_row = cur.fetchone()

    return {
        "project_id": project_id,
        "task_open_count": counts.get("TASK", 0),
        "pp_open_count": counts.get("PP", 0),
        "notes_count": int(notes_count_row[0] if notes_count_row else 0),
    }


@app.get("/projects/{project_code}/metrics/weekly")
def project_weekly_metrics(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            project_row = cur.fetchone()
            if not project_row:
                raise HTTPException(status_code=404, detail="Project not found")
            project_id = project_row[0]

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week,
                       progress_w, progress_c, progress_pm, progress_e, desviacion_pct,
                       real_hours, horas_teoricas,
                       progress_w_delta, real_hours_delta,
                       horas_teoricas_delta, desviacion_pct_delta
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year ASC, snapshot_week ASC
                """,
                (project_id,),
            )
            rows = cur.fetchall()

    return [
        {
            "year": r[0],
            "week": r[1],
            "progress_w": to_float(r[2]),
            "progress_c": to_float(r[3]),
            "progress_pm": to_float(r[4]),
            "progress_e": to_float(r[5]),
            "desviacion_pct": to_float(r[6]),
            "real_hours": to_float(r[7]),
            "horas_teoricas": to_float(r[8]),
            "progress_w_delta": to_float(r[9]),
            "real_hours_delta": to_float(r[10]),
            "horas_teoricas_delta": to_float(r[11]),
            "desviacion_pct_delta": to_float(r[12]),
        }
        for r in rows
    ]


@app.get("/projects/{project_code}/metrics/phases")
def project_phase_history(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            project_row = cur.fetchone()
            if not project_row:
                raise HTTPException(status_code=404, detail="Project not found")
            project_id = project_row[0]

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week,
                       date_kickoff, date_design, date_validation,
                       date_golive, date_reception, date_end
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year ASC, snapshot_week ASC
                """,
                (project_id,),
            )
            rows = cur.fetchall()

    return [
        {
            "year": r[0],
            "week": r[1],
            "date_kickoff": to_date_iso(r[2]),
            "date_design": to_date_iso(r[3]),
            "date_validation": to_date_iso(r[4]),
            "date_golive": to_date_iso(r[5]),
            "date_reception": to_date_iso(r[6]),
            "date_end": to_date_iso(r[7]),
        }
        for r in rows
    ]


@app.post("/projects/{project_id}/status-role-values")
def update_project_status_role_values(project_id: int, payload: ProjectStatusRoleEditIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_project_snapshot_status_columns(cur)
            cur.execute(
                """
                SELECT *
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 2
                """,
                (project_id,),
            )
            snapshots = cur.fetchall()
            if not snapshots:
                raise HTTPException(status_code=404, detail="No snapshots for project")
            colnames = [desc[0] for desc in cur.description]
            latest = dict(zip(colnames, snapshots[0]))
            previous = dict(zip(colnames, snapshots[1])) if len(snapshots) > 1 else None
            try:
                values = project_status_role_edit_values(latest, payload)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            values["progress_w_delta"] = values["progress_w"] - to_float(previous.get("progress_w")) if previous and previous.get("progress_w") is not None else None
            values["horas_teoricas_delta"] = values["horas_teoricas"] - to_float(previous.get("horas_teoricas")) if previous and previous.get("horas_teoricas") is not None else None
            values["desviacion_pct_delta"] = values["desviacion_pct"] - to_float(previous.get("desviacion_pct")) if previous and previous.get("desviacion_pct") is not None and values["desviacion_pct"] is not None else None
            real_hours_delta = to_float(latest.get("real_hours_delta"))
            values["productividad_proyecto"] = real_hours_delta / values["horas_teoricas_delta"] if real_hours_delta is not None and values["horas_teoricas_delta"] not in (None, 0) else None
            values["snapshot_id"] = latest["id"]
            # Guardar a mano cuenta como revisión: se conserva el valor del Excel para
            # compararlo con el siguiente snapshot y se marca como manual lo que difiera.
            for suffix in ROLE_PROGRESS_SUFFIXES.values():
                excel_value = to_float(latest.get(f"excel_progress_{suffix}"))
                if excel_value is None:
                    excel_value = to_float(latest.get(f"progress_{suffix}"))
                values[f"excel_progress_{suffix}"] = excel_value
                values[f"manual_progress_{suffix}"] = (
                    excel_value is None
                    or abs(values[f"progress_{suffix}"] - excel_value) > ROLE_PROGRESS_TOLERANCE
                )
            cur.execute(
                """
                UPDATE project_snapshot SET
                    progress_w = %(progress_w)s, progress_pm = %(progress_pm)s, progress_c = %(progress_c)s, progress_e = %(progress_e)s,
                    dist_pm = %(dist_pm)s, dist_c = %(dist_c)s, dist_e = %(dist_e)s,
                    deviation_td = %(deviation_td)s, deviation_pmd = %(deviation_pmd)s, deviation_cd = %(deviation_cd)s, deviation_ed = %(deviation_ed)s,
                    horas_teoricas = %(horas_teoricas)s, desviacion_h = %(desviacion_h)s, desviacion_pct = %(desviacion_pct)s,
                    status_consumed_hours_pm = %(status_consumed_hours_pm)s,
                    status_consumed_hours_consultant = %(status_consumed_hours_consultant)s,
                    status_consumed_hours_technician = %(status_consumed_hours_technician)s,
                    progress_w_delta = %(progress_w_delta)s, horas_teoricas_delta = %(horas_teoricas_delta)s,
                    desviacion_pct_delta = %(desviacion_pct_delta)s, productividad_proyecto = %(productividad_proyecto)s,
                    excel_progress_pm = %(excel_progress_pm)s, excel_progress_c = %(excel_progress_c)s, excel_progress_e = %(excel_progress_e)s,
                    manual_progress_pm = %(manual_progress_pm)s, manual_progress_c = %(manual_progress_c)s, manual_progress_e = %(manual_progress_e)s,
                    review_progress_pm = NULL, review_progress_c = NULL, review_progress_e = NULL
                WHERE id = %(snapshot_id)s
                """,
                values,
            )
        conn.commit()
    return {"status": "ok"}


@app.post("/projects/{project_id}/assigned-hours/phase")
def update_assigned_hours_phase(project_id: int, payload: AssignedHoursPhaseIn):
    if payload.phase not in PHASES:
        raise HTTPException(status_code=400, detail="Invalid phase")
    hours = payload.hours if payload.hours is not None else 0
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            column_map = {
                "design": "hours_design",
                "development": "hours_development",
                "pem": "hours_pem",
                "hypercare": "hours_hypercare",
            }
            column = column_map[payload.phase]
            cur.execute(
                f"""
                UPDATE projects
                SET {column} = %s
                WHERE id = %s
                """,
                (hours, project_id),
            )
        conn.commit()
    return {"status": "ok"}


@app.post("/projects/{project_id}/assigned-hours/role")
def update_assigned_hours_role(project_id: int, payload: AssignedHoursRoleIn):
    if payload.role not in ROLES:
        raise HTTPException(status_code=400, detail="Invalid role")
    hours = payload.hours if payload.hours is not None else 0
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            column_map = {
                "pm": "hours_pm",
                "consultant": "hours_consultant",
                "technician": "hours_technician",
            }
            column = column_map[payload.role]
            cur.execute(
                f"""
                UPDATE projects
                SET {column} = %s
                WHERE id = %s
                """,
                (hours, project_id),
            )
        conn.commit()
    return {"status": "ok"}


@app.post("/projects/{project_id}/consumed-hours/role")
def update_consumed_hours_role(project_id: int, payload: AssignedHoursRoleIn):
    if payload.role not in ROLES:
        raise HTTPException(status_code=400, detail="Invalid role")
    hours = payload.hours if payload.hours is not None else 0
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            column_map = {
                "pm": "consumed_hours_pm",
                "consultant": "consumed_hours_consultant",
                "technician": "consumed_hours_technician",
            }
            column = column_map[payload.role]
            cur.execute(
                f"""
                UPDATE projects
                SET {column} = %s
                WHERE id = %s
                """,
                (hours, project_id),
            )
        conn.commit()
    return {"status": "ok"}



@app.post("/projects/{project_id}/comments")
def update_project_comment(project_id: int, payload: ProjectCommentIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            cur.execute(
                """
                UPDATE projects
                SET comments = %s
                WHERE id = %s
                """,
                (payload.comment_text, project_id),
            )
        conn.commit()
    return {"status": "ok"}


@app.get("/projects/{project_code}/report.word")
def project_snapshot_word(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_details_columns(cur)
            cur.execute(
                """
                SELECT id, project_code, project_name, client, team, project_manager, consultant
                FROM projects
                WHERE project_code = %s
                  AND COALESCE(is_historical, FALSE) = FALSE
                """,
                (project_code,),
            )
            project_row = cur.fetchone()
            if not project_row:
                raise HTTPException(status_code=404, detail="Project not found")
            project_id = project_row[0]

            cur.execute(
                """
                SELECT *
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year DESC, snapshot_week DESC, snapshot_at DESC
                LIMIT 1
                """,
                (project_id,),
            )
            latest = cur.fetchone()
            if not latest:
                raise HTTPException(status_code=404, detail="No snapshots for project")
            latest_cols = [desc[0] for desc in cur.description]
            latest_dict = dict(zip(latest_cols, latest))

            cur.execute(
                """
                SELECT snapshot_year, snapshot_week,
                       progress_w, desviacion_pct,
                       real_hours, horas_teoricas
                FROM project_snapshot
                WHERE project_id = %s
                ORDER BY snapshot_year ASC, snapshot_week ASC
                """,
                (project_id,),
            )
            weekly_rows = cur.fetchall()

    weekly = [
        {
            "year": r[0],
            "week": r[1],
            "progress_w": to_float(r[2]),
            "desviacion_pct": to_float(r[3]),
            "real_hours": to_float(r[4]),
            "horas_teoricas": to_float(r[5]),
        }
        for r in weekly_rows
    ]

    project = {
        "id": project_row[0],
        "project_code": project_row[1],
        "project_name": project_row[2],
        "client": project_row[3],
        "team": project_row[4],
        "project_manager": project_row[5],
        "consultant": project_row[6],
    }
    payload = {
        "project": project,
        "latest": latest_dict,
        "weekly": weekly,
    }
    word_bytes = build_snapshot_report_word(payload)
    filename = build_report_filename(project.get("project_name"), project_code, latest_dict.get("snapshot_week"), "doc")
    return StreamingResponse(
        io.BytesIO(word_bytes),
        media_type="application/msword",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def ensure_project_checklist_storage(cur: psycopg.Cursor) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS checklist_template_items (
            id BIGSERIAL PRIMARY KEY,
            phase TEXT NOT NULL,
            role TEXT NOT NULL,
            warehouse_type TEXT NOT NULL,
            task TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS project_checklist_items (
            id BIGSERIAL PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            template_item_id BIGINT REFERENCES checklist_template_items(id) ON DELETE SET NULL,
            phase TEXT NOT NULL,
            role TEXT NOT NULL,
            warehouse_type TEXT NOT NULL,
            task TEXT NOT NULL,
            comments TEXT NOT NULL DEFAULT '',
            completed BOOLEAN NOT NULL DEFAULT FALSE,
            is_custom BOOLEAN NOT NULL DEFAULT FALSE,
            deleted_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, template_item_id)
        );
        """
    )
    cur.execute(
        """
        ALTER TABLE project_checklist_items
        ADD COLUMN IF NOT EXISTS is_milestone BOOLEAN NOT NULL DEFAULT FALSE;
        """
    )
    cur.execute("SELECT COUNT(*) FROM checklist_template_items")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            """
            INSERT INTO checklist_template_items (phase, role, warehouse_type, task, position)
            VALUES (%s, %s, %s, %s, %s)
            """,
            [(phase, role, warehouse, task, index) for index, (phase, role, warehouse, task) in enumerate(INITIAL_CHECKLIST_TEMPLATE, start=1)],
        )


def fetch_project_by_code(cur: psycopg.Cursor, project_code: str) -> tuple[int, str | None]:
    cur.execute(
        """SELECT id, project_name FROM projects WHERE project_code = %s AND COALESCE(is_historical, FALSE) = FALSE""",
        (project_code,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Proyecto no encontrado")
    return row[0], row[1]


def sync_project_checklist(cur: psycopg.Cursor, project_id: int) -> None:
    cur.execute(
        """
        INSERT INTO project_checklist_items (project_id, template_item_id, phase, role, warehouse_type, task)
        SELECT %s, id, phase, role, warehouse_type, task
        FROM checklist_template_items
        WHERE active = TRUE
        ON CONFLICT (project_id, template_item_id) DO UPDATE
        SET phase = EXCLUDED.phase,
            role = EXCLUDED.role,
            warehouse_type = EXCLUDED.warehouse_type,
            task = EXCLUDED.task,
            updated_at = now()
        WHERE project_checklist_items.is_custom = FALSE
          AND project_checklist_items.deleted_at IS NULL
        """,
        (project_id,),
    )


@app.get("/projects/{project_code}/checklist", response_class=HTMLResponse)
def project_checklist_page(request: Request, project_code: str):
    return templates.TemplateResponse("project_checklist.html", {"request": request, "project_code": project_code})


@app.get("/configuracion", response_class=HTMLResponse)
def configuration_page(request: Request, saved: bool = Query(False)):
    pm_name = get_configured_pm_name()
    pm_options = fetch_project_manager_options()
    if pm_name not in pm_options:
        pm_options = sorted([*pm_options, pm_name], key=str.lower)
    return templates.TemplateResponse(
        "configuration.html",
        {"request": request, "pm_name": pm_name, "pm_options": pm_options, "saved": saved},
    )


@app.post("/configuracion/pm")
def save_configured_pm(pm_name: str = Form(...)):
    pm_name = pm_name.strip()
    if not pm_name:
        raise HTTPException(status_code=400, detail="Debes seleccionar un PM.")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            ensure_app_settings_storage(cur)
            cur.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (%s, %s, now())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                """,
                (APP_SETTING_PM_NAME, pm_name),
            )
        conn.commit()
    return RedirectResponse(url="/configuracion?saved=true", status_code=303)


@app.get("/api/notifications")
def pm_notifications(days: int = Query(7, ge=0, le=60)):
    pm_name = get_configured_pm_name()
    today = date.today()
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            items = fetch_pm_notifications(cur, pm_name, today, days)
    return build_notification_payload(pm_name, items, today, days)


@app.get("/configuracion/checklist", response_class=HTMLResponse)
def checklist_configuration_page(request: Request):
    return templates.TemplateResponse("checklist_config.html", {"request": request})


@app.get("/api/projects/{project_code}/checklist")
def get_project_checklist(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project_id, project_name = fetch_project_by_code(cur, project_code)
            sync_project_checklist(cur, project_id)
            cur.execute(
                """
                SELECT pci.id, pci.template_item_id, pci.phase, pci.role, pci.warehouse_type, pci.task,
                       pci.comments, pci.completed, pci.is_custom, COALESCE(cti.position, 1000000 + pci.id) AS position,
                       pci.is_milestone
                FROM project_checklist_items pci
                LEFT JOIN checklist_template_items cti ON cti.id = pci.template_item_id AND cti.active = TRUE
                WHERE pci.project_id = %s
                  AND pci.deleted_at IS NULL
                  AND (pci.is_custom = TRUE OR cti.id IS NOT NULL)
                ORDER BY position, pci.id
                """,
                (project_id,),
            )
            rows = cur.fetchall()
        conn.commit()
    return {"project": {"id": project_id, "project_code": project_code, "project_name": project_name}, "items": [
        {"id": r[0], "template_item_id": r[1], "phase": r[2], "role": r[3], "warehouse_type": r[4], "task": r[5], "comments": r[6], "completed": r[7], "is_custom": r[8], "is_milestone": r[10]} for r in rows
    ]}


@app.post("/api/projects/{project_code}/checklist")
def add_project_checklist_item(project_code: str, payload: ProjectChecklistItemIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project_id, _ = fetch_project_by_code(cur, project_code)
            cur.execute(
                """INSERT INTO project_checklist_items (project_id, phase, role, warehouse_type, task, comments, completed, is_custom) VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE) RETURNING id""",
                (project_id, payload.phase, payload.role, payload.warehouse_type, payload.task, payload.comments or "", payload.completed),
            )
            item_id = cur.fetchone()[0]
        conn.commit()
    return {"id": item_id}


@app.patch("/api/project-checklist-items/{item_id}")
def update_project_checklist_item(item_id: int, payload: ProjectChecklistItemUpdateIn):
    fields, values = [], []
    for name in ("phase", "role", "warehouse_type", "task", "comments", "completed", "is_milestone"):
        value = getattr(payload, name)
        if value is not None:
            fields.append(f"{name} = %s")
            values.append(value)
    if not fields:
        return {"ok": True}
    values.append(item_id)
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE project_checklist_items SET {', '.join(fields)}, updated_at = now() WHERE id = %s", values)
            if payload.is_milestone is not None:
                cur.execute(
                    "SELECT project_id, task FROM project_checklist_items WHERE id = %s",
                    (item_id,),
                )
                row = cur.fetchone()
                if row:
                    sync_checklist_milestone(cur, item_id, payload.is_milestone, row[0], row[1])
        conn.commit()
    return {"ok": True}


@app.delete("/api/project-checklist-items/{item_id}")
def delete_project_checklist_item(item_id: int):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE project_checklist_items SET deleted_at = now(), updated_at = now() WHERE id = %s", (item_id,))
        conn.commit()
    return {"ok": True}


@app.get("/api/checklist-template")
def get_checklist_template():
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, phase, role, warehouse_type, task, position FROM checklist_template_items WHERE active = TRUE ORDER BY position, id")
            rows = cur.fetchall()
    return {"items": [{"id": r[0], "phase": r[1], "role": r[2], "warehouse_type": r[3], "task": r[4], "position": r[5]} for r in rows]}


@app.post("/api/checklist-template")
def add_checklist_template_item(payload: ChecklistTemplateItemIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT MAX(position)
                FROM checklist_template_items
                WHERE active = TRUE AND LOWER(phase) = LOWER(%s)
                """,
                (payload.phase,),
            )
            phase_last_position = cur.fetchone()[0]
            if phase_last_position is None:
                cur.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM checklist_template_items")
                position = cur.fetchone()[0]
            else:
                position = phase_last_position + 1
                cur.execute(
                    """
                    UPDATE checklist_template_items
                    SET position = position + 1,
                        updated_at = now()
                    WHERE position >= %s
                    """,
                    (position,),
                )
            cur.execute(
                """
                INSERT INTO checklist_template_items (phase, role, warehouse_type, task, position)
                VALUES (%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (payload.phase, payload.role, payload.warehouse_type, payload.task, position),
            )
            item_id = cur.fetchone()[0]
        conn.commit()
    return {"id": item_id}


@app.patch("/api/checklist-template/{item_id}")
def update_checklist_template_item(item_id: int, payload: ChecklistTemplateItemUpdateIn):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE checklist_template_items SET phase=%s, role=%s, warehouse_type=%s, task=%s, updated_at=now() WHERE id=%s", (payload.phase, payload.role, payload.warehouse_type, payload.task, item_id))
        conn.commit()
    return {"ok": True}


@app.delete("/api/checklist-template/{item_id}")
def delete_checklist_template_item(item_id: int):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE checklist_template_items SET active=FALSE, updated_at=now() WHERE id=%s", (item_id,))
        conn.commit()
    return {"ok": True}
