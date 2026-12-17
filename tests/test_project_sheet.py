import unittest
import zipfile
from datetime import date
from io import BytesIO
from xml.dom import minidom

from fastapi import HTTPException

from project_sheet.docx import build_project_sheet_docx, build_project_sheet_filename
from project_sheet.router import clean_value, minutes_to_log_entries
from project_sheet.storage import compute_sold_hours, compute_summary


LATEST = {
    "ordered_n": 800,
    "ordered_e": 40,
    "ordered_total": 840,
    "real_hours": 600,
    "horas_teoricas": 500,
    "desviacion_h": 100,
    "progress_w": 60,
}


class SummaryTests(unittest.TestCase):
    def test_sold_hours_split_normal_holiday_and_total(self):
        self.assertEqual(compute_sold_hours(LATEST), {"normal": 800.0, "holiday": 40.0, "total": 840.0})
        self.assertEqual(compute_sold_hours({"ordered_n": 10, "ordered_e": None})["total"], 10.0)
        self.assertEqual(compute_sold_hours(None)["total"], None)

    def test_out_of_scope_and_deviation_indicators(self):
        oos = [
            {"seq": 1, "status": "ACEPTADO", "hours": 20, "order_number": "OR-1"},
            {"seq": 2, "status": "PENDIENTE", "hours": 10, "status_changed_on": date(2026, 12, 1)},
            {"seq": 3, "status": "VALORANDO", "hours": 5},
            {"seq": 4, "status": "RECHAZADO", "hours": 7},
        ]
        deviations = [
            {"seq": 1, "title": "A", "hours": 30, "cause": "CLIENTE", "responsible": "X"},
            {"seq": 2, "title": "B", "hours": 20, "cause": None, "responsible": "Y"},
        ]
        summary = compute_summary(LATEST, [], oos, deviations, today=date(2026, 12, 17))
        self.assertEqual(summary["oos_hours"]["ACEPTADO"], 20)
        self.assertEqual(summary["oos_open_hours"], 15)
        self.assertEqual(summary["oos_hours"]["RECHAZADO"], 7)
        self.assertEqual(summary["deviation_hours"], 50)
        self.assertEqual(summary["deviation_by_cause"]["CLIENTE"], 30)
        self.assertEqual(summary["deviation_by_cause"]["SIN_CAUSA"], 20)
        self.assertEqual(summary["real_deviation_hours"], 100)
        self.assertEqual(summary["unexplained_deviation_hours"], 50)
        texts = " ".join(w["text"] for w in summary["warnings"])
        self.assertIn("50.0 h sin justificar", texts)
        self.assertNotIn("FA-01 está aceptado", texts)
        self.assertNotIn("días pendiente", texts)  # 16 dias < 30

    def test_warnings_are_informative(self):
        scope = [
            {"kind": "DEV", "hours_n": 700, "hours_e": 60, "work_type": "DESARROLLO"},
            {"kind": "DEV", "hours_n": 200, "hours_e": 0, "work_type": "PEM"},
            {"kind": "LICENSE", "quantity": 5000},
        ]
        oos = [
            {"seq": 1, "status": "ACEPTADO", "hours": 8, "order_number": ""},
            {"seq": 2, "status": "PENDIENTE", "hours": None, "status_changed_on": "2026-10-01"},
        ]
        summary = compute_summary(LATEST, scope, oos, [{"seq": 1, "title": "Sin dueño", "hours": 100}], today=date(2026, 12, 17))
        texts = [w["text"] for w in summary["warnings"]]
        self.assertTrue(any("normales (N) suman 900 h y superan las vendidas (800 h)" in t for t in texts))
        self.assertTrue(any("festivas (E) suman 60 h y superan las vendidas (40 h)" in t for t in texts))
        self.assertTrue(any("FA-01 está aceptado pero no tiene Nº de orden" in t for t in texts))
        self.assertTrue(any("FA-02 lleva 77 días pendiente" in t for t in texts))
        self.assertTrue(any("FA-02 no tiene horas" in t for t in texts))
        self.assertTrue(any("DV-01 no tiene responsable" in t for t in texts))
        self.assertFalse(any("sin justificar" in t for t in texts))
        # Desarrollo = lineas tipo Desarrollo (N+E); Hypercare = lineas PEM; licencias no cuentan
        self.assertEqual(summary["development_hours"], 760)
        self.assertEqual(summary["hypercare_hours"], 200)
        self.assertEqual(summary["project_hours"], {"normal": 900, "holiday": 60, "total": 960})

    def test_real_deviation_falls_back_to_real_minus_theoretical(self):
        summary = compute_summary({"real_hours": 120, "horas_teoricas": 100}, [], [], [])
        self.assertEqual(summary["real_deviation_hours"], 20)
        self.assertEqual(compute_summary({}, [], [], [])["real_deviation_hours"], None)


class RoleHoursTests(unittest.TestCase):
    def test_role_hours_match_project_status_calculation(self):
        from project_sheet.router import role_hours

        latest = {"ordered_total": 1000, "real_hours": 300, "dist_pm": 20, "dist_c": 50, "dist_e": 30,
                  "progress_pm": 40, "progress_c": 30, "progress_e": 20, "progress_w": 29}
        roles = role_hours(latest)
        self.assertEqual([r["label"] for r in roles], ["PM", "Consultoría", "Tech"])
        self.assertEqual([r["assigned"] for r in roles], [200, 500, 300])
        self.assertAlmostEqual(sum(r["consumed"] for r in roles), 300)
        self.assertEqual(roles[1]["progress"], 30)
        self.assertEqual(roles[0]["remaining"], round(200 - roles[0]["consumed"], 2))
        self.assertEqual(role_hours(None), [])


class CleanValueTests(unittest.TestCase):
    def test_types(self):
        self.assertEqual(clean_value("number", "hours", "12,5"), 12.5)
        self.assertIsNone(clean_value("number", "hours", ""))
        self.assertEqual(clean_value("int", "out_of_scope_id", "7"), 7)
        self.assertEqual(clean_value("date", "d", "2026-12-17"), date(2026, 12, 17))
        self.assertEqual(clean_value("choice:A,B", "s", "a"), "A")
        self.assertIsNone(clean_value("choice:A,B", "s", ""))
        self.assertEqual(clean_value("text", "t", "  hola "), "hola")
        with self.assertRaises(HTTPException):
            clean_value("choice:A,B", "s", "C")
        with self.assertRaises(HTTPException):
            clean_value("number", "hours", "doce")
        with self.assertRaises(HTTPException):
            clean_value("date", "d", "17/12/2026")


class MinutesToLogTests(unittest.TestCase):
    def test_one_entry_per_topic_block_with_content(self):
        minutes = {
            "title": "Seguimiento",
            "meeting_date": date(2026, 12, 10),
            "topic_blocks": [
                {"topic": "Interfaces", "discussion": "Retraso ERP", "decisions_actions": "Cliente entrega el 20", "planning_next_steps": ""},
                {"topic": "Vacío", "discussion": "", "decisions_actions": "", "planning_next_steps": ""},
                {"topic": "Formación", "discussion": "Se hizo", "decisions_actions": "", "planning_next_steps": ""},
            ],
        }
        entries = minutes_to_log_entries(minutes)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["title"], "Seguimiento · Interfaces")
        self.assertEqual(entries[0]["entry_type"], "DECISION")
        self.assertEqual(entries[0]["entry_date"], date(2026, 12, 10))
        self.assertEqual(entries[1]["entry_type"], "HECHO")

    def test_legacy_minutes_without_blocks(self):
        entries = minutes_to_log_entries({"title": "Kick-off", "meeting_date": None, "topic_blocks": [], "decisions_actions": "Arrancar"})
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["decisions_actions"], "Arrancar")
        self.assertEqual(minutes_to_log_entries({"title": "x", "topic_blocks": []}), [])


class DocxTests(unittest.TestCase):
    def test_docx_is_valid_and_contains_all_sections(self):
        data = {
            "project": {"project_code": "2611002428", "project_name": "Almacén Norte & Cía", "client": "ACME", "order_phase": "Design"},
            "summary": compute_summary(LATEST, [{"kind": "DEV", "hours_n": 40, "hours_e": 8, "work_type": "PEM"}], [], []),
            "roles": [{"label": "Consultoría", "assigned": 400, "assigned_pct": 50, "consumed": 120, "remaining": 280, "progress": 30, "deviation_pct": -5}],
            "comments": {"SCOPE": "Incluye <todo>", "DEV": "", "LOG": "Nota final"},
            "scope": [
                {"kind": "DEV", "name": "Interfaz ERP", "hours_n": 40, "hours_e": 8, "work_type": "PEM", "comment": "línea 1\nlínea 2"},
                {"kind": "LICENSE", "name": "", "quantity": None, "comment": ""},  # fila vacía: se omite
                {"kind": "HARDWARE", "name": "Terminal RF", "quantity": 12, "comment": ""},
            ],
            "oos": [{"id": 5, "seq": 1, "title": "Etiquetas", "status": "ACEPTADO", "hours": 16, "comment": "", "order_number": "OR-9"}],
            "deviation": [{"seq": 1, "title": "ERP tarde", "description": "Bloqueo", "responsible": "Cliente", "cause": "CLIENTE", "hours": 24, "out_of_scope_id": 5}],
            "log": [
                {"id": 2, "entry_date": "2026-12-10", "entry_type": "DECISION", "title": "Segunda", "description": "", "decisions_actions": "x"},
                {"id": 1, "entry_date": "2026-11-01", "entry_type": "HECHO", "title": "Primera", "description": "y", "decisions_actions": ""},
            ],
        }
        docx = build_project_sheet_docx(data)
        with zipfile.ZipFile(BytesIO(docx)) as zf:
            document = zf.read("word/document.xml").decode("utf-8")
            header = zf.read("word/header1.xml").decode("utf-8")
            self.assertIn("word/media/mecalux_logo.jpg", zf.namelist())
        minidom.parseString(document)  # XML bien formado
        minidom.parseString(header)
        for text in ("1. Alcance", "2. Fuera de alcance", "3. Desviaciones", "4. Bitácora", "Interfaz ERP",
                     "Terminal RF", "FA-01", "OR-9", "DV-01", "(→ FA-01)", "Incluye &lt;todo&gt;", "Almacén Norte &amp; Cía",
                     "Vendidas festivas (E)", "Horas proyecto", "Total horas proyecto", "Hypercare (PEM)",
                     "Horas por rol", "Consultoría", "PEM / Desarrollo"):
            self.assertIn(text, document + header)
        # Bitácora en orden cronológico
        self.assertLess(document.index("Primera"), document.index("Segunda"))
        self.assertIn("Sin registros.", document)  # licencias sin filas con contenido

    def test_filename(self):
        name = build_project_sheet_filename({"project_code": "2611002428", "project_name": "Almacén Norte"}, today=date(2026, 12, 17))
        self.assertEqual(name, "Ficha_2611002428_Almacen_Norte_20261217.docx")


if __name__ == "__main__":
    unittest.main()
