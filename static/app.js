const API = "http://127.0.0.1:8000";
const $ = (id) => document.getElementById(id);
let currentProjectId = null;
let currentProjectCode = null;
let currentProjectName = null;
let currentProjectTotalHours = null;
let lastAutoLoadedQuery = null;

function isEmpty(v) {
  return v === null || v === undefined || v === "" || v === "NaT";
}
function fmtText(v) {
  return isEmpty(v) ? "—" : String(v);
}
function fmtNum(v) {
  if (isEmpty(v)) return "—";
  const n = Number(v);
  return Number.isFinite(n)
    ? n.toLocaleString("es-ES", { maximumFractionDigits: 2 })
    : String(v);
}
function fmtEur(v) {
  if (isEmpty(v)) return "—";
  const n = Number(v);
  return Number.isFinite(n)
    ? n.toLocaleString("es-ES", { style: "currency", currency: "EUR" })
    : String(v);
}
function fmtPct(v, mode = "0_100") {
  if (isEmpty(v)) return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  const val = mode === "0_1" ? n * 100 : n;
  return `${val.toFixed(2)} %`;
}
function fmtFixed2(v) {
  if (isEmpty(v)) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(2) : String(v);
}
function fmtSignedHours(v) {
  if (isEmpty(v)) return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(2)} h`;
}
function fmtDateISO(v) {
  if (isEmpty(v)) return "—";
  if (v instanceof Date) {
    return Number.isNaN(v.getTime()) ? "—" : v.toLocaleDateString("es-ES");
  }
  if (typeof v === "number") {
    const numeric = new Date(v);
    return Number.isNaN(numeric.getTime())
      ? "—"
      : numeric.toLocaleDateString("es-ES");
  }
  const direct = new Date(v);
  if (!Number.isNaN(direct.getTime())) {
    return direct.toLocaleDateString("es-ES");
  }
  const d = new Date(`${v}T00:00:00`);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleDateString("es-ES");
}
function fmtDateTime(v) {
  if (isEmpty(v)) return "—";
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString("es-ES");
}
function toInputValue(v) {
  if (isEmpty(v)) return "0";
  const n = Number(v);
  return Number.isFinite(n) ? String(n) : "0";
}

function show(id) {
  const el = $(id);
  if (el) el.classList.remove("d-none");
}
function hide(id) {
  const el = $(id);
  if (el) el.classList.add("d-none");
}
function setText(id, value) {
  const el = $(id);
  if (el) el.textContent = value;
}
function setValue(id, value) {
  const el = $(id);
  if (el) el.value = value;
}

function setKpiColor(id, sign) {
  const el = $(id);
  if (!el) return;
  el.classList.remove("text-danger", "text-success");
  if (sign > 0) el.classList.add("text-danger");
  else if (sign < 0) el.classList.add("text-success");
}

// Hitos: colorea la fecha según su estado.
//  - verde: hito marcado OK (aunque no tenga fecha)
//  - rojo: fecha anterior a hoy y no OK (retrasado)
//  - naranja: fecha a 7 días o menos de hoy y no OK
const MILESTONE_DELAY_DIAS = 7;
const MILESTONE_COLOR_CLASSES = ["text-success", "text-danger", "text-orange"];

// Devuelve {y, m, d} en hora local para comparar solo días (sin horas).
function parseISODateParts(value) {
  if (isEmpty(value)) return null;
  const m = String(value).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m) {
    return { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) };
  }
  const direct = new Date(value);
  if (Number.isNaN(direct.getTime())) return null;
  return { y: direct.getFullYear(), m: direct.getMonth() + 1, d: direct.getDate() };
}

function dayNumber(parts) {
  return Math.floor(Date.UTC(parts.y, parts.m - 1, parts.d) / 86400000);
}

// Acepta booleanos y también los valores que a veces llegan como texto/número.
function isMilestoneOk(value) {
  if (value === true || value === 1) return true;
  if (typeof value === "string") {
    const s = value.trim().toLowerCase();
    return s === "true" || s === "1" || s === "si" || s === "sí";
  }
  return false;
}

function milestoneColor(ok, dateValue) {
  if (isMilestoneOk(ok)) return "text-success";
  const parts = parseISODateParts(dateValue);
  if (!parts) return null;
  const now = new Date();
  const today = { y: now.getFullYear(), m: now.getMonth() + 1, d: now.getDate() };
  const diff = dayNumber(parts) - dayNumber(today);
  if (diff < 0) return "text-danger";
  if (diff <= MILESTONE_DELAY_DIAS) return "text-orange";
  return null;
}

function setMilestone(id, ok, dateValue) {
  const el = $(id);
  if (!el) return;
  setText(id, fmtDateISO(dateValue));
  el.classList.remove(...MILESTONE_COLOR_CLASSES);
  const color = milestoneColor(ok, dateValue);
  if (color) el.classList.add(color);
}

function setActionsEnabled(isEnabled) {
  const actTasks = $("actTasks");
  const actCharts = $("actCharts");
  const actReport = $("actReport");
  const btnExportPdf = $("btnExportPdf");
  const btnOpenChart = $("btnOpenChart");
  const btnOpenChecklist = $("btnOpenChecklist");
  const actChecklist = $("actChecklist");
  const btnOpenGantt = $("btnOpenGantt");
  const actGantt = $("actGantt");
  const reportFormat = $("reportFormat");
  if (actTasks) actTasks.disabled = !isEnabled;
  if (actCharts) actCharts.disabled = !isEnabled;
  if (actReport) actReport.disabled = !isEnabled;
  if (btnExportPdf) btnExportPdf.disabled = !isEnabled;
  if (btnOpenChart) btnOpenChart.disabled = !isEnabled;
  if (btnOpenChecklist) btnOpenChecklist.disabled = !isEnabled;
  if (actChecklist) actChecklist.disabled = !isEnabled;
  if (btnOpenGantt) btnOpenGantt.disabled = !isEnabled;
  if (actGantt) actGantt.disabled = !isEnabled;
  const btnOpenSheet = $("btnOpenSheet");
  if (btnOpenSheet) btnOpenSheet.disabled = !isEnabled;
  if (reportFormat) reportFormat.disabled = !isEnabled;
}

function resetUI() {
  currentProjectId = null;
  currentProjectCode = null;
  currentProjectName = null;
  currentProjectTotalHours = null;
  // ocultar secciones
  ["projectHeader", "datesRow", "kpis", "excelCommentsCard", "detailsSection"].forEach(hide);

  // desactivar acciones dependientes de proyecto
  setActionsEnabled(false);

  // limpiar valores visibles
  const idsToClear = [
    "ph_name",
    "ph_code",
    "ph_team",
    "ph_pm",
    "ph_consultant",
    "ph_company_client",
    "ph_snapshot",
    "ph_snapshot_at",
    "date_kickoff",
    "date_design",
    "date_validation",
    "date_golive",
    "date_reception",
    "date_end",
    "kpi_avance_w",
    "kpi_horas_proyecto",
    "kpi_horas_teoricas",
    "kpi_horas_reales",
    "kpi_desviacion_pct",
    "excel_comments",
    "weekly_progress_delta",
    "weekly_real_hours_delta",
    "weekly_theoretical_hours_delta",
    "weekly_deviation_pct_delta",
    "weekly_productivity",
    "economic_total",
    "economic_pending",
    "economic_paid_pct",
    "openTaskCount",
    "openPpCount",
    "notesCount",
  ];
  idsToClear.forEach((id) => setText(id, "—"));
  [
    "date_kickoff",
    "date_design",
    "date_validation",
    "date_golive",
    "date_reception",
    "date_end",
  ].forEach((id) => {
    const el = $(id);
    if (el) el.classList.remove(...MILESTONE_COLOR_CLASSES);
  });
  updateTaskCounterLinks();
  setKpiColor("kpi_desviacion_pct", 0);
  setValue("phase_design", "");
  setValue("phase_development", "");
  setValue("phase_pem", "");
  setValue("phase_hypercare", "");
  setValue("role_pm", "");
  setValue("role_consultant", "");
  setValue("role_technician", "");
  setValue("role_pm_pct", "");
  setValue("role_consultant_pct", "");
  setValue("role_technician_pct", "");
  setValue("consumed_role_pm", "");
  setValue("consumed_role_consultant", "");
  setValue("consumed_role_technician", "");
  setText("consumed_role_pm_increment", "");
  setText("consumed_role_consultant_increment", "");
  setText("consumed_role_technician_increment", "");
  setValue("progress_role_total", "");
  setValue("progress_role_pm", "");
  setValue("progress_role_consultant", "");
  setValue("progress_role_technician", "");
  renderProgressRoleReview({});
  setValue("deviation_role_total", "");
  setValue("deviation_role_pm", "");
  setValue("deviation_role_consultant", "");
  setValue("deviation_role_technician", "");
  setValue("pm_deviation_role_total", "");
  setValue("pm_deviation_role_pm", "");
  setValue("pm_deviation_role_consultant", "");
  setValue("pm_deviation_role_technician", "");
  setValue("project_comment_input", "");
}


function updateTaskCounterLinks() {
  const taskLink = $("openTaskCountLink");
  const ppLink = $("openPpCountLink");
  const notesLink = $("notesCountLink");
  if (!taskLink || !ppLink || !notesLink) return;
  if (!currentProjectId || !currentProjectCode) {
    taskLink.href = "/tasks";
    ppLink.href = "/tasks";
    notesLink.href = "/calendar";
    return;
  }
  const base = new URLSearchParams();
  base.set("project_id", String(currentProjectId));
  base.set("project_code", currentProjectCode);
  taskLink.href = withReturnHere(`/tasks?${base.toString()}&type=TASK`);
  ppLink.href = withReturnHere(`/tasks?${base.toString()}&type=PP`);
  notesLink.href = withReturnHere(`/calendar?notes=1&projectId=${encodeURIComponent(String(currentProjectId))}`);
}

function getReturnToTarget() {
  if (window.Nav) return window.Nav.returnTo("/");
  const params = new URLSearchParams(window.location.search);
  return params.get("return_to") || "/";
}

// Enlaza a otra página indicando que "Volver" debe regresar a este proyecto.
function withReturnHere(url) {
  return window.Nav ? window.Nav.withReturn(url) : url;
}

// Refleja el proyecto cargado en la URL (?q=) sin crear entrada de historial,
// para que al volver desde Tareas/Notas/Gráficos se reabra el mismo proyecto.
function syncProjectInUrl(code) {
  if (!code) return;
  const params = new URLSearchParams(window.location.search);
  if (params.get("q") === code) return;
  params.set("q", code);
  window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}`);
}

function configureTopBackButton() {
  const btn = $("topBackBtn");
  if (!btn) return;
  btn.addEventListener("click", () => {
    window.location.href = getReturnToTarget();
  });
}

async function loadTaskCounters(code) {
  if (!code) return;
  try {
    const res = await fetch(`${API}/projects/${encodeURIComponent(code)}/task-counters`);
    if (!res.ok) return;
    const data = await res.json();
    setText("openTaskCount", fmtNum(data.task_open_count));
    setText("openPpCount", fmtNum(data.pp_open_count));
    setText("notesCount", fmtNum(data.notes_count));
  } catch (_err) {
    // no-op
  }
}

async function loadProject(code) {
  const res = await fetch(`${API}/projects/${encodeURIComponent(code)}/details`);
  if (!res.ok) {
    resetUI();
    alert(`No puedo cargar el proyecto ${code} (HTTP ${res.status})`);
    return;
  }

  const s = await res.json();
  const l = s.latest;

  if (!s || !s.project || !l) {
    resetUI();
    alert("Respuesta vacía o incompleta del servidor.");
    return;
  }
  currentProjectId = s.project.id;
  currentProjectCode = s.project.project_code;
  currentProjectName = s.project.project_name;
  syncProjectInUrl(currentProjectCode);

  // Header (cabecera)
  show("projectHeader");
  setText("ph_name", fmtText(s.project.project_name));
  setText("ph_code", fmtText(s.project.project_code));
  setText("ph_team", fmtText(s.project.team));
  setText("ph_pm", fmtText(s.project.project_manager));
  setText("ph_consultant", fmtText(s.project.consultant));

  const company = fmtText(s.project.company);
  const client = fmtText(s.project.client);
  const cc = [company, client].filter((x) => x !== "—").join(" / ");
  setText("ph_company_client", cc || "—");

  setText(
    "ph_snapshot",
    `${l.snapshot_year}-W${String(l.snapshot_week).padStart(2, "0")}`
  );
  setText("ph_snapshot_at", fmtDateTime(l.snapshot_at));

  // Dates row
  show("datesRow");
  setMilestone("date_kickoff", l.kickoff_ok, l.date_kickoff);
  setMilestone("date_design", l.design_ok, l.date_design);
  setMilestone("date_validation", l.validation_ok, l.date_validation);
  setMilestone("date_golive", l.golive_ok, l.date_golive);
  setMilestone("date_reception", l.reception_ok, l.date_reception);
  setMilestone("date_end", l.end_ok, l.date_end);

  // activar acciones cuando ya hay proyecto cargado
  setActionsEnabled(true);

  // KPIs
  show("kpis");

  // --- KPI row (Avance / Horas / Desviación) ---
  const avanceW = Number(l.progress_w); // 0..100 esperado
  const horasProyecto = !isEmpty(l.ordered_total)
    ? Number(l.ordered_total)
    : Number(l.ordered_n || 0) + Number(l.ordered_e || 0);
  currentProjectTotalHours = Number.isFinite(horasProyecto) ? horasProyecto : null;

  const horasTeoricas = !isEmpty(l.horas_teoricas)
    ? Number(l.horas_teoricas)
    : Number.isFinite(horasProyecto) && Number.isFinite(avanceW)
    ? horasProyecto * (avanceW / 100.0)
    : NaN;

  const horasReales = !isEmpty(l.real_hours) ? Number(l.real_hours) : NaN;

  const desviacionPct = !isEmpty(l.desviacion_pct)
    ? Number(l.desviacion_pct)
    : Number.isFinite(horasTeoricas) &&
      horasTeoricas !== 0 &&
      Number.isFinite(horasReales)
    ? ((horasReales - horasTeoricas) / horasTeoricas) * 100.0
    : NaN;

  setText("kpi_avance_w", fmtPct(l.progress_w, "0_100"));
  setText(
    "kpi_horas_proyecto",
    Number.isFinite(horasProyecto) ? fmtNum(horasProyecto) : "—"
  );
  setText(
    "kpi_horas_teoricas",
    Number.isFinite(horasTeoricas) ? fmtNum(horasTeoricas) : "—"
  );
  setText(
    "kpi_horas_reales",
    Number.isFinite(horasReales) ? fmtNum(horasReales) : "—"
  );

  if (Number.isFinite(desviacionPct)) {
    setText("kpi_desviacion_pct", `${desviacionPct.toFixed(2)} %`);
    // >0 rojo, <0 verde
    setKpiColor("kpi_desviacion_pct", desviacionPct);
  } else {
    setText("kpi_desviacion_pct", "—");
    setKpiColor("kpi_desviacion_pct", 0);
  }

  show("excelCommentsCard");
  const excelComments = s.excel_comments ?? l.comments;
  setText("excel_comments", fmtText(excelComments));

  show("detailsSection");
  setText("weekly_progress_delta", fmtPct(l.progress_w_delta, "0_100"));
  setText("weekly_real_hours_delta", fmtNum(l.real_hours_delta));
  setText("weekly_theoretical_hours_delta", fmtNum(l.horas_teoricas_delta));
  setText("weekly_deviation_pct_delta", fmtPct(l.desviacion_pct_delta, "0_100"));
  setText("weekly_productivity", fmtFixed2(l.productividad_proyecto));

  setText("economic_total", fmtEur(l.payment_total));
  setText("economic_pending", fmtEur(l.payment_pending));
  setText("economic_paid_pct", fmtPct(l.payment_inv, "0_100"));

  const phaseValues = s.assigned_hours_phase || {};
  setValue("phase_design", toInputValue(phaseValues.design ?? 0));
  setValue("phase_development", toInputValue(phaseValues.development ?? 0));
  setValue("phase_pem", toInputValue(phaseValues.pem ?? 0));
  setValue("phase_hypercare", toInputValue(phaseValues.hypercare ?? 0));

  const roleValues = s.assigned_hours_role || {};
  const rolePercentages = s.assigned_percentage_role || {};
  setValue("role_pm", toInputValue(roleValues.pm ?? 0));
  setValue("role_consultant", toInputValue(roleValues.consultant ?? 0));
  setValue("role_technician", toInputValue(roleValues.technician ?? 0));
  setValue("role_pm_pct", toInputValue(rolePercentages.pm ?? 0));
  setValue("role_consultant_pct", toInputValue(rolePercentages.consultant ?? 0));
  setValue("role_technician_pct", toInputValue(rolePercentages.technician ?? 0));

  const consumedRoleValues = s.consumed_hours_role || {};
  setValue("consumed_role_pm", fmtFixed2(consumedRoleValues.pm ?? 0));
  setValue("consumed_role_consultant", fmtFixed2(consumedRoleValues.consultant ?? 0));
  setValue("consumed_role_technician", fmtFixed2(consumedRoleValues.technician ?? 0));
  const consumedRoleIncrements = s.consumed_hours_role_increment || {};
  setText("consumed_role_pm_increment", fmtSignedHours(consumedRoleIncrements.pm ?? 0));
  setText("consumed_role_consultant_increment", fmtSignedHours(consumedRoleIncrements.consultant ?? 0));
  setText("consumed_role_technician_increment", fmtSignedHours(consumedRoleIncrements.technician ?? 0));

  const progressRoleValues = s.progress_role || {};
  setValue("progress_role_total", fmtFixed2(progressRoleValues.total ?? 0));
  setValue("progress_role_pm", fmtFixed2(progressRoleValues.pm ?? 0));
  setValue("progress_role_consultant", fmtFixed2(progressRoleValues.consultant ?? 0));
  setValue("progress_role_technician", fmtFixed2(progressRoleValues.technician ?? 0));
  renderProgressRoleReview(s.progress_role_review || {});

  const deviationRoleValues = s.deviation_role || {};
  setValue("deviation_role_total", fmtFixed2(deviationRoleValues.total ?? 0));
  setValue("deviation_role_pm", fmtFixed2(deviationRoleValues.pm ?? 0));
  setValue("deviation_role_consultant", fmtFixed2(deviationRoleValues.consultant ?? 0));
  setValue("deviation_role_technician", fmtFixed2(deviationRoleValues.technician ?? 0));

  const pmDeviationRoleValues = s.pm_deviation_role || {};
  setValue("pm_deviation_role_total", fmtFixed2(pmDeviationRoleValues.total ?? 0));
  setValue("pm_deviation_role_pm", fmtFixed2(pmDeviationRoleValues.pm ?? 0));
  setValue("pm_deviation_role_consultant", fmtFixed2(pmDeviationRoleValues.consultant ?? 0));
  setValue("pm_deviation_role_technician", fmtFixed2(pmDeviationRoleValues.technician ?? 0));

  setValue("project_comment_input", s.project_comment ?? "");
  updateTaskCounterLinks();
  loadTaskCounters(currentProjectCode);
}

const PROGRESS_ROLE_LABELS = { pm: "Project Manager (PM)", consultant: "Consultor", technician: "Técnico" };

function renderProgressRoleReview(review) {
  const warnings = [];
  for (const [role, label] of Object.entries(PROGRESS_ROLE_LABELS)) {
    const info = review[role] || {};
    const flag = $(`progress_role_${role}_flag`);
    const input = $(`progress_role_${role}`);
    const decreased = !isEmpty(info.excel_decreased);
    if (flag) {
      flag.textContent = decreased ? "⚠ revisar" : info.manual ? "(manual)" : "";
      flag.className = decreased ? "small text-warning fw-semibold" : "small text-primary";
      flag.title = info.manual && !isEmpty(info.excel) ? `Valor manual. Excel: ${fmtFixed2(info.excel)}%` : "";
    }
    if (input) {
      const manual = Boolean(info.manual) && !decreased;
      input.classList.toggle("border-warning", decreased);
      input.classList.toggle("border-primary", manual);
      input.classList.toggle("bg-primary-subtle", manual);
      input.classList.toggle("text-primary", manual);
      input.classList.toggle("fw-semibold", manual);
    }
    if (decreased) {
      warnings.push(`${label}: el Excel ha bajado a ${fmtFixed2(info.excel_decreased)}%; se mantiene ${fmtFixed2($(`progress_role_${role}`)?.value ?? "")}%.`);
    }
  }
  const box = $("progressRoleReview");
  if (!box) return;
  box.classList.toggle("d-none", warnings.length === 0);
  box.innerHTML = warnings.length
    ? `<div class="fw-semibold">Revisar avance por rol</div>${warnings.map((w) => `<div>${w}</div>`).join("")}<div class="muted">Corrige el valor si procede y pulsa "Guardar valores por rol" para marcarlo como revisado.</div>`
    : "";
}

async function postJson(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const message = await res.text();
    throw new Error(message || `HTTP ${res.status}`);
  }
  return res.json();
}

async function saveProjectStatusRoleValues() {
  if (!currentProjectId) {
    alert("Carga un proyecto antes de guardar.");
    return;
  }
  const status = $("projectStatusRoleValuesStatus");
  const payload = {
    progress_pm: Number($("progress_role_pm").value),
    progress_consultant: Number($("progress_role_consultant").value),
    progress_technician: Number($("progress_role_technician").value),
    percentage_pm: Number($("role_pm_pct").value),
    percentage_consultant: Number($("role_consultant_pct").value),
    percentage_technician: Number($("role_technician_pct").value),
  };
  const values = Object.values(payload);
  if (values.some((value) => !Number.isFinite(value) || value < 0 || value > 100)) {
    alert("Los avances y porcentajes deben estar entre 0 y 100.");
    return;
  }
  if (Math.abs(payload.percentage_pm + payload.percentage_consultant + payload.percentage_technician - 100) > 0.001) {
    alert("Los porcentajes asignados por rol deben sumar 100.");
    return;
  }
  if (status) status.textContent = "Guardando...";
  try {
    await postJson(`${API}/projects/${currentProjectId}/status-role-values`, payload);
    await loadProject(currentProjectCode);
    if (status) status.textContent = "Guardado";
  } catch (err) {
    if (status) status.textContent = "Error al guardar";
    alert(err.message);
  }
}


async function savePhaseHours() {
  if (!currentProjectId) {
    alert("Carga un proyecto antes de guardar.");
    return;
  }
  const status = $("phaseStatus");
  if (status) status.textContent = "Guardando...";
  try {
    await Promise.all([
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/phase`, {
        phase: "design",
        hours: Number($("phase_design").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/phase`, {
        phase: "development",
        hours: Number($("phase_development").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/phase`, {
        phase: "pem",
        hours: Number($("phase_pem").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/phase`, {
        phase: "hypercare",
        hours: Number($("phase_hypercare").value || 0),
      }),
    ]);
    if (status) status.textContent = "Guardado";
  } catch (err) {
    if (status) status.textContent = "Error al guardar";
    alert(err.message);
  }
}

async function saveRoleHours() {
  if (!currentProjectId) {
    alert("Carga un proyecto antes de guardar.");
    return;
  }
  const status = $("roleStatus");
  if (status) status.textContent = "Guardando...";
  try {
    await Promise.all([
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/role`, {
        role: "pm",
        hours: Number($("role_pm").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/role`, {
        role: "consultant",
        hours: Number($("role_consultant").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/assigned-hours/role`, {
        role: "technician",
        hours: Number($("role_technician").value || 0),
      }),
    ]);
    if (status) status.textContent = "Guardado";
  } catch (err) {
    if (status) status.textContent = "Error al guardar";
    alert(err.message);
  }
}

async function saveConsumedRoleHours() {
  if (!currentProjectId) {
    alert("Carga un proyecto antes de guardar.");
    return;
  }
  const status = $("consumedRoleStatus");
  if (status) status.textContent = "Guardando...";
  try {
    await Promise.all([
      postJson(`${API}/projects/${currentProjectId}/consumed-hours/role`, {
        role: "pm",
        hours: Number($("consumed_role_pm").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/consumed-hours/role`, {
        role: "consultant",
        hours: Number($("consumed_role_consultant").value || 0),
      }),
      postJson(`${API}/projects/${currentProjectId}/consumed-hours/role`, {
        role: "technician",
        hours: Number($("consumed_role_technician").value || 0),
      }),
    ]);
    if (status) status.textContent = "Guardado";
  } catch (err) {
    if (status) status.textContent = "Error al guardar";
    alert(err.message);
  }
}

async function saveProjectComment() {
  if (!currentProjectId) {
    alert("Carga un proyecto antes de guardar.");
    return;
  }
  const status = $("commentStatus");
  if (status) status.textContent = "Guardando...";
  try {
    await postJson(`${API}/projects/${currentProjectId}/comments`, {
      comment_text: $("project_comment_input").value || "",
    });
    if (status) status.textContent = "Guardado";
  } catch (err) {
    if (status) status.textContent = "Error al guardar";
    alert(err.message);
  }
}

function onLoadClick() {
  const input = $("q");
  const code = input ? input.value.trim() : "";
  if (!code) {
    resetUI();
    alert("Introduce un código de proyecto.");
    return;
  }
  loadProject(code);
}

function exportSnapshotReport() {
  if (!currentProjectCode) {
    alert("Carga un proyecto antes de exportar.");
    return;
  }
  const selectedFormat = $("reportFormat")?.value || "pdf";
  const extension = selectedFormat === "word" ? "word" : "pdf";
  window.location.href = `${API}/projects/${encodeURIComponent(currentProjectCode)}/report.${extension}`;
}

document.addEventListener("DOMContentLoaded", () => {
  configureTopBackButton();
  resetUI(); // todo en blanco al entrar
  currentProjectId = null;

  // Buscar
  const btn = $("btnLoad");
  if (btn) btn.addEventListener("click", onLoadClick);

  const input = $("q");
  if (input) {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") onLoadClick();
    });
  }

  const urlParams = new URLSearchParams(window.location.search);
  const prefillRaw = urlParams.get("q");
  const prefill = prefillRaw ? prefillRaw.trim() : "";
  const header = $("projectHeader");
  const shouldAutoLoad =
    prefill &&
    input &&
    (lastAutoLoadedQuery !== prefill ||
      currentProjectCode !== prefill ||
      (header && header.classList.contains("d-none")));
  if (shouldAutoLoad) {
    input.value = prefill;
    lastAutoLoadedQuery = prefill;
    loadProject(prefill);
  }

  // Sidebar actions (no rompe si no existen)
  const actNewData = $("actNewData");
  if (actNewData) {
    actNewData.addEventListener("click", () => {
      window.location.href = "/importacion";
    });
  }

  const actTasks = $("actTasks");
  if (actTasks) {
    actTasks.addEventListener("click", () => {
      if (!currentProjectId || !currentProjectCode) {
        alert("Carga un proyecto antes de continuar.");
        return;
      }
      const params = new URLSearchParams();
      params.set("project_id", String(currentProjectId));
      params.set("project_code", currentProjectCode);
      window.location.href = withReturnHere(`/tasks?${params.toString()}`);
    });
  }

  const notesLink = $("notesCountLink");
  if (notesLink) {
    notesLink.addEventListener("click", (event) => {
      if (!currentProjectId) return;
      event.preventDefault();
      window.location.href = withReturnHere(`/calendar?notes=1&projectId=${encodeURIComponent(String(currentProjectId))}`);
    });
  }

  function openProjectCharts() {
    if (!currentProjectCode) {
      alert("Carga un proyecto antes de continuar.");
      return;
    }
    const params = new URLSearchParams();
    params.set("code", currentProjectCode);
    if (currentProjectName) params.set("name", currentProjectName);
    if (Number.isFinite(currentProjectTotalHours)) {
      params.set("totalHours", String(currentProjectTotalHours));
    }
    params.set("return_to", window.Nav ? window.Nav.currentForReturn() : getReturnToTarget());
    window.location.href = `/projects/${encodeURIComponent(currentProjectCode)}/indicators?${params.toString()}`;
  }

  const actCharts = $("actCharts");
  if (actCharts) {
    actCharts.addEventListener("click", openProjectCharts);
  }

  const btnOpenChart = $("btnOpenChart");
  if (btnOpenChart) {
    btnOpenChart.addEventListener("click", openProjectCharts);
  }

  function openProjectChecklist() {
    if (!currentProjectCode) {
      alert("Carga un proyecto antes de continuar.");
      return;
    }
    window.location.href = withReturnHere(`/projects/${encodeURIComponent(currentProjectCode)}/checklist`);
  }

  const btnOpenChecklist = $("btnOpenChecklist");
  if (btnOpenChecklist) btnOpenChecklist.addEventListener("click", openProjectChecklist);
  const actChecklist = $("actChecklist");
  if (actChecklist) actChecklist.addEventListener("click", openProjectChecklist);

  function openProjectGantt() {
    if (!currentProjectCode) {
      alert("Carga un proyecto antes de continuar.");
      return;
    }
    window.location.href = withReturnHere(`/projects/${encodeURIComponent(currentProjectCode)}/planning`);
  }

  const btnOpenGantt = $("btnOpenGantt");
  if (btnOpenGantt) btnOpenGantt.addEventListener("click", openProjectGantt);

  const btnOpenSheet = $("btnOpenSheet");
  if (btnOpenSheet) {
    btnOpenSheet.addEventListener("click", () => {
      if (!currentProjectCode) {
        alert("Carga un proyecto antes de continuar.");
        return;
      }
      window.location.href = withReturnHere(`/projects/${encodeURIComponent(currentProjectCode)}/ficha`);
    });
  }
  const actGantt = $("actGantt");
  if (actGantt) actGantt.addEventListener("click", openProjectGantt);

  const actReport = $("actReport");
  if (actReport) {
    actReport.addEventListener("click", () => {
      exportSnapshotReport();
    });
  }

  const btnExportPdf = $("btnExportPdf");
  if (btnExportPdf) {
    btnExportPdf.addEventListener("click", () => {
      exportSnapshotReport();
    });
  }

  const savePhase = $("savePhase");
  if (savePhase) savePhase.addEventListener("click", savePhaseHours);

  const saveProjectStatusRoleValuesButton = $("saveProjectStatusRoleValues");
  if (saveProjectStatusRoleValuesButton) saveProjectStatusRoleValuesButton.addEventListener("click", saveProjectStatusRoleValues);

  const saveRole = $("saveRole");
  if (saveRole) saveRole.addEventListener("click", saveRoleHours);

  const saveConsumedRole = $("saveConsumedRole");
  if (saveConsumedRole) saveConsumedRole.addEventListener("click", saveConsumedRoleHours);

  const saveComment = $("saveProjectComment");
  if (saveComment) saveComment.addEventListener("click", saveProjectComment);
});

window.addEventListener("pageshow", () => {
  const input = $("q");
  if (!input) return;
  const urlParams = new URLSearchParams(window.location.search);
  const prefillRaw = urlParams.get("q");
  const prefill = prefillRaw ? prefillRaw.trim() : "";
  if (!prefill) return;
  const header = $("projectHeader");
  const shouldAutoLoad =
    lastAutoLoadedQuery !== prefill ||
    currentProjectCode !== prefill ||
    (header && header.classList.contains("d-none"));
  if (!shouldAutoLoad) return;
  input.value = prefill;
  lastAutoLoadedQuery = prefill;
  loadProject(prefill);
});
