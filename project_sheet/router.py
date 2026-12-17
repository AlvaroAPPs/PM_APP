from __future__ import annotations

import io
import os
from datetime import date
from decimal import Decimal

import psycopg
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from project_sheet.docx import build_project_sheet_docx, build_project_sheet_filename
from project_sheet.storage import COLLECTIONS, COMMENT_SECTIONS, compute_summary

router = APIRouter(tags=["project_sheet"])
templates = Jinja2Templates(directory="templates")

DB_DSN = os.environ.get("DB_DSN", "postgresql://postgres:TU_PASSWORD@localhost:5432/mecalux")


class SheetCommentIn(BaseModel):
    comment: str = ""


# ---------------------------------------------------------------- helpers


def _jsonable(value: object) -> object:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _fetch_project(cur: psycopg.Cursor, project_code: str) -> dict:
    """Incluye proyectos en historicos: la ficha se archiva al cerrar."""
    cur.execute(
        """
        SELECT id, project_code, project_name, client, company, team, project_manager, consultant,
               status, COALESCE(is_historical, FALSE)
        FROM projects
        WHERE project_code = %s
        """,
        (project_code,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Proyecto no encontrado")
    keys = ("id", "project_code", "project_name", "client", "company", "team", "project_manager", "consultant", "status", "is_historical")
    return dict(zip(keys, row))


def _fetch_latest_snapshot(cur: psycopg.Cursor, project_id: int) -> dict | None:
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
    row = cur.fetchone()
    if not row:
        return None
    return dict(zip([d[0] for d in cur.description], row))


ROLE_LABELS = (("pm", "PM"), ("consultant", "Consultoría"), ("technician", "Tech"))


def role_hours(latest: dict | None) -> list[dict]:
    """Horas por rol con el mismo calculo que la pantalla Estado proyecto
    (asignadas segun distribucion, consumidas, avance y desviacion OTS)."""
    if not latest:
        return []
    # Import diferido: app.py importa este router al arrancar.
    from app import project_status_progress_values, project_status_role_values

    assigned, consumed, deviation, percentage = project_status_role_values(latest)
    progress = project_status_progress_values(latest)
    return [
        {
            "role": role,
            "label": label,
            "assigned": round(float(assigned.get(role) or 0.0), 2),
            "assigned_pct": round(float(percentage.get(role) or 0.0), 2),
            "consumed": round(float(consumed.get(role) or 0.0), 2),
            "remaining": round(float(assigned.get(role) or 0.0) - float(consumed.get(role) or 0.0), 2),
            "progress": progress.get(role),
            "deviation_pct": deviation.get(role),
        }
        for role, label in ROLE_LABELS
    ]


def _select_rows(cur: psycopg.Cursor, collection_key: str, project_id: int) -> list[dict]:
    col = COLLECTIONS[collection_key]
    cur.execute(f"SELECT * FROM {col.table} WHERE project_id = %s ORDER BY {col.order_by}", (project_id,))
    names = [d[0] for d in cur.description]
    return [{k: _jsonable(v) for k, v in zip(names, row)} for row in cur.fetchall()]


def _load_collections(cur: psycopg.Cursor, project_id: int) -> dict[str, list[dict]]:
    return {key: _select_rows(cur, key, project_id) for key in COLLECTIONS}


def _load_comments(cur: psycopg.Cursor, project_id: int) -> dict[str, str]:
    cur.execute("SELECT section, comment FROM project_sheet_comments WHERE project_id = %s", (project_id,))
    comments = {section: "" for section in COMMENT_SECTIONS}
    comments.update({r[0]: r[1] or "" for r in cur.fetchall()})
    return comments


def _related_counts(cur: psycopg.Cursor, project_id: int) -> dict:
    cur.execute(
        "SELECT type, COUNT(*) FROM project_tasks WHERE project_id = %s AND status <> 'CLOSED' GROUP BY type",
        (project_id,),
    )
    tasks = {r[0]: int(r[1]) for r in cur.fetchall()}
    cur.execute("SELECT COUNT(*) FROM project_notes WHERE project_id = %s", (project_id,))
    notes = int(cur.fetchone()[0])
    cur.execute("SELECT COUNT(*) FROM meeting_minutes WHERE project_id = %s", (project_id,))
    minutes = int(cur.fetchone()[0])
    return {"tasks_open": tasks.get("TASK", 0), "pp_open": tasks.get("PP", 0), "notes": notes, "minutes": minutes}


def _summary(cur: psycopg.Cursor, project_id: int, collections: dict | None = None) -> dict:
    collections = collections or _load_collections(cur, project_id)
    latest = _fetch_latest_snapshot(cur, project_id)
    return compute_summary(latest, collections["scope"], collections["oos"], collections["deviation"])


def _ensure_writable(project: dict) -> None:
    if project["is_historical"]:
        raise HTTPException(status_code=409, detail="El proyecto está en históricos: la ficha es de solo lectura")


def _project_for_row(cur: psycopg.Cursor, collection_key: str, row_id: int) -> dict:
    col = COLLECTIONS[collection_key]
    cur.execute(
        f"""
        SELECT p.id, p.project_code, COALESCE(p.is_historical, FALSE)
        FROM {col.table} t JOIN projects p ON p.id = t.project_id
        WHERE t.id = %s
        """,
        (row_id,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Fila no encontrada")
    return {"id": row[0], "project_code": row[1], "is_historical": row[2]}


def _collection(collection_key: str):
    col = COLLECTIONS.get(collection_key)
    if not col:
        raise HTTPException(status_code=404, detail="Sección desconocida")
    return col


def clean_value(kind: str, field_name: str, value: object) -> object:
    """Valida y normaliza un valor segun el tipo declarado en COLLECTIONS."""
    if kind == "text":
        return "" if value is None else str(value).strip()
    if kind in ("number", "int"):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        try:
            number = float(str(value).replace(",", "."))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"'{field_name}' debe ser un número")
        if kind == "int":
            return int(number)
        return number
    if kind == "date":
        if value in (None, ""):
            return None
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Fecha inválida en '{field_name}'")
    if kind.startswith("choice:"):
        options = kind.split(":", 1)[1].split(",")
        if value in (None, ""):
            return None
        text = str(value).strip().upper()
        if text not in options:
            raise HTTPException(status_code=400, detail=f"Valor no permitido en '{field_name}'")
        return text
    raise HTTPException(status_code=400, detail="Campo no editable")


def _clean_payload(collection_key: str, payload: dict) -> dict:
    col = _collection(collection_key)
    cleaned: dict[str, object] = {}
    for name, value in (payload or {}).items():
        if name not in col.fields:
            continue
        cleaned[name] = clean_value(col.fields[name], name, value)
    # Campos NOT NULL con valor por defecto: vaciarlos no tiene sentido.
    for name in ("detected_on", "entry_date", "status", "entry_type", "kind"):
        if name in cleaned and cleaned[name] is None:
            cleaned.pop(name)
    return cleaned


def _check_oos_link(cur: psycopg.Cursor, project_id: int, values: dict) -> None:
    oos_id = values.get("out_of_scope_id")
    if oos_id is None:
        return
    cur.execute("SELECT 1 FROM project_sheet_out_of_scope WHERE id = %s AND project_id = %s", (oos_id, project_id))
    if not cur.fetchone():
        raise HTTPException(status_code=400, detail="El fuera de alcance no pertenece a este proyecto")


# ---------------------------------------------------------------- pages


@router.get("/projects/{project_code}/ficha", response_class=HTMLResponse)
def project_sheet_page(request: Request, project_code: str):
    return templates.TemplateResponse("project_sheet.html", {"request": request, "project_code": project_code})


# ---------------------------------------------------------------- api


@router.get("/api/projects/{project_code}/ficha")
def get_project_sheet(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            latest = _fetch_latest_snapshot(cur, project["id"])
            collections = _load_collections(cur, project["id"])
            comments = _load_comments(cur, project["id"])
            related = _related_counts(cur, project["id"])
    summary = compute_summary(latest, collections["scope"], collections["oos"], collections["deviation"])
    latest = latest or {}
    return {
        "project": {
            **project,
            "order_phase": latest.get("order_phase"),
            "offer_code": latest.get("offer_code"),
            "snapshot_label": (
                f"S{int(latest['snapshot_week']):02d}/{latest['snapshot_year']}"
                if latest.get("snapshot_week") and latest.get("snapshot_year")
                else None
            ),
        },
        "summary": summary,
        "roles": role_hours(latest) if latest else [],
        "related": related,
        "comments": comments,
        **collections,
    }


@router.get("/api/projects/{project_code}/ficha/summary")
def get_project_sheet_summary(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            return _summary(cur, project["id"])


@router.post("/api/projects/{project_code}/ficha/{collection_key}")
def create_sheet_row(project_code: str, collection_key: str, payload: dict | None = None):
    col = _collection(collection_key)
    values = {**col.defaults, **_clean_payload(collection_key, payload or {})}
    if collection_key == "scope" and not values.get("kind"):
        raise HTTPException(status_code=400, detail="Falta el tipo de línea de alcance")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            _ensure_writable(project)
            _check_oos_link(cur, project["id"], values)
            values["project_id"] = project["id"]
            if col.numbered:
                cur.execute(f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {col.table} WHERE project_id = %s", (project["id"],))
                values["seq"] = cur.fetchone()[0]
            if collection_key == "scope":
                cur.execute(
                    f"SELECT COALESCE(MAX(position), 0) + 1 FROM {col.table} WHERE project_id = %s AND kind = %s",
                    (project["id"], values["kind"]),
                )
                values["position"] = cur.fetchone()[0]
            names = list(values)
            cur.execute(
                f"INSERT INTO {col.table} ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))}) RETURNING *",
                [values[n] for n in names],
            )
            row = {d[0]: _jsonable(v) for d, v in zip(cur.description, cur.fetchone())}
            summary = _summary(cur, project["id"])
        conn.commit()
    return {"row": row, "summary": summary}


@router.patch("/api/ficha/{collection_key}/{row_id}")
def update_sheet_row(collection_key: str, row_id: int, payload: dict):
    col = _collection(collection_key)
    values = _clean_payload(collection_key, payload)
    values.pop("kind", None)  # una linea no cambia de seccion
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _project_for_row(cur, collection_key, row_id)
            _ensure_writable(project)
            _check_oos_link(cur, project["id"], values)
            if collection_key == "oos" and "status" in values:
                cur.execute("SELECT status FROM project_sheet_out_of_scope WHERE id = %s", (row_id,))
                if cur.fetchone()[0] != values["status"]:
                    values["status_changed_on"] = date.today()
            if values:
                assignments = ", ".join(f"{name} = %s" for name in values)
                cur.execute(
                    f"UPDATE {col.table} SET {assignments}, updated_at = now() WHERE id = %s",
                    [*values.values(), row_id],
                )
            cur.execute(f"SELECT * FROM {col.table} WHERE id = %s", (row_id,))
            row = {d[0]: _jsonable(v) for d, v in zip(cur.description, cur.fetchone())}
            summary = _summary(cur, project["id"])
        conn.commit()
    return {"row": row, "summary": summary}


@router.delete("/api/ficha/{collection_key}/{row_id}")
def delete_sheet_row(collection_key: str, row_id: int):
    col = _collection(collection_key)
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _project_for_row(cur, collection_key, row_id)
            _ensure_writable(project)
            cur.execute(f"DELETE FROM {col.table} WHERE id = %s", (row_id,))
            summary = _summary(cur, project["id"])
        conn.commit()
    return {"ok": True, "summary": summary}


@router.put("/api/projects/{project_code}/ficha/comments/{section}")
def save_sheet_comment(project_code: str, section: str, payload: SheetCommentIn):
    section = section.upper()
    if section not in COMMENT_SECTIONS:
        raise HTTPException(status_code=404, detail="Sección desconocida")
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            _ensure_writable(project)
            cur.execute(
                """
                INSERT INTO project_sheet_comments (project_id, section, comment)
                VALUES (%s, %s, %s)
                ON CONFLICT (project_id, section)
                DO UPDATE SET comment = EXCLUDED.comment, updated_at = now()
                """,
                (project["id"], section, payload.comment.strip()),
            )
        conn.commit()
    return {"ok": True}


# ---------------------------------------------------------------- actas -> bitacora


def minutes_to_log_entries(minutes: dict) -> list[dict]:
    """Convierte un acta en entradas de bitacora: una por bloque de tema con contenido."""
    meeting_date = minutes.get("meeting_date") or date.today()
    base_title = (minutes.get("title") or "Reunión").strip()
    entries: list[dict] = []
    for block in minutes.get("topic_blocks") or []:
        topic = str(block.get("topic") or "").strip()
        discussion = str(block.get("discussion") or "").strip()
        decisions = str(block.get("decisions_actions") or "").strip()
        next_steps = str(block.get("planning_next_steps") or "").strip()
        if not (decisions or next_steps or discussion):
            continue
        actions = "\n".join(part for part in (decisions, next_steps) if part)
        entries.append(
            {
                "entry_date": meeting_date,
                "entry_type": "DECISION" if actions else "HECHO",
                "title": f"{base_title} · {topic}" if topic else base_title,
                "description": discussion,
                "decisions_actions": actions,
            }
        )
    if not entries:
        decisions = str(minutes.get("decisions_actions") or "").strip()
        next_steps = str(minutes.get("planning_next_steps") or "").strip()
        discussion = str(minutes.get("discussion") or "").strip()
        if decisions or next_steps or discussion:
            actions = "\n".join(part for part in (decisions, next_steps) if part)
            entries.append(
                {
                    "entry_date": meeting_date,
                    "entry_type": "DECISION" if actions else "HECHO",
                    "title": base_title,
                    "description": discussion,
                    "decisions_actions": actions,
                }
            )
    return entries


@router.get("/api/projects/{project_code}/ficha/minutes")
def list_project_minutes(project_code: str):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            cur.execute(
                """
                SELECT m.id, m.title, m.meeting_date,
                       EXISTS (SELECT 1 FROM project_sheet_log_entries l WHERE l.meeting_minutes_id = m.id) AS imported
                FROM meeting_minutes m
                WHERE m.project_id = %s
                ORDER BY m.meeting_date DESC NULLS LAST, m.id DESC
                """,
                (project["id"],),
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "title": r[1], "meeting_date": _jsonable(r[2]), "imported": bool(r[3])}
        for r in rows
    ]


@router.post("/api/projects/{project_code}/ficha/log/from-minutes/{minutes_id}")
def import_log_from_minutes(project_code: str, minutes_id: int):
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            project = _fetch_project(cur, project_code)
            _ensure_writable(project)
            cur.execute(
                """
                SELECT title, meeting_date, topic_blocks, discussion, decisions_actions, planning_next_steps
                FROM meeting_minutes WHERE id = %s AND project_id = %s
                """,
                (minutes_id, project["id"]),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Acta no encontrada en este proyecto")
            cur.execute("SELECT 1 FROM project_sheet_log_entries WHERE meeting_minutes_id = %s LIMIT 1", (minutes_id,))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail="Las decisiones de esta acta ya están en la bitácora")
            minutes = dict(zip(("title", "meeting_date", "topic_blocks", "discussion", "decisions_actions", "planning_next_steps"), row))
            entries = minutes_to_log_entries(minutes)
            if not entries:
                raise HTTPException(status_code=400, detail="El acta no tiene contenido que llevar a la bitácora")
            for entry in entries:
                cur.execute(
                    """
                    INSERT INTO project_sheet_log_entries
                        (project_id, entry_date, entry_type, title, description, decisions_actions, meeting_minutes_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (project["id"], entry["entry_date"], entry["entry_type"], entry["title"],
                     entry["description"], entry["decisions_actions"], minutes_id),
                )
        conn.commit()
    return {"created": len(entries)}


# ---------------------------------------------------------------- word


@router.get("/projects/{project_code}/ficha.docx")
def export_project_sheet_docx(project_code: str):
    data = get_project_sheet(project_code)
    docx_bytes = build_project_sheet_docx(data)
    filename = build_project_sheet_filename(data["project"])
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
