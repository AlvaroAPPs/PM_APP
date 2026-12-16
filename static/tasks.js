const API = "http://127.0.0.1:8000";
const $ = (id) => document.getElementById(id);

let projectOptions = [];
let lockedProject = false;
let newTaskModal = null;
let taskDetailModal = null;
let editingTaskId = null;
let editingTask = null;
const SUBTASKS_MARKER = "\n\n---SUBTASKS---\n";

function fmtDate(v) {
  if (!v) return "—";
  const d = new Date(`${v}T00:00:00`);
  return Number.isNaN(d.getTime()) ? v : d.toLocaleDateString("es-ES");
}

function fmtDateTime(v) {
  if (!v) return "—";
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString("es-ES");
}

function statusLabel(status) {
  const map = { OPEN: "Abierta", IN_PROGRESS: "Proceso", PAUSED: "Parada", CLOSED: "Cerrada" };
  return map[status] || status;
}

function typeLabel(type) {
  return type === "PP" ? "PP" : "Tarea";
}

function splitDescriptionAndSubtasks(rawDescription) {
  const text = rawDescription || "";
  const markerIdx = text.indexOf(SUBTASKS_MARKER);
  if (markerIdx < 0) {
    return { description: text, subtasks: [] };
  }
  const description = text.slice(0, markerIdx).trimEnd();
  const tail = text.slice(markerIdx + SUBTASKS_MARKER.length);
  const subtasks = tail
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.startsWith("[ ] ") || line.startsWith("[x] ") || line.startsWith("[X] "))
    .map((line) => ({ done: line[1].toLowerCase() === "x", text: line.slice(4).trim() }))
    .filter((row) => row.text.length > 0);
  return { description, subtasks };
}

function composeDescriptionWithSubtasks(description, subtasks) {
  const cleanDescription = (description || "").trim();
  const cleanSubtasks = (subtasks || []).filter((row) => row.text && row.text.trim());
  if (!cleanSubtasks.length) return cleanDescription;
  const lines = cleanSubtasks.map((row) => `[${row.done ? "x" : " "}] ${row.text.trim()}`);
  return `${cleanDescription}${SUBTASKS_MARKER}${lines.join("\n")}`;
}

function addSubtaskRow(text = "", done = false) {
  const container = $("subtasksContainer");
  if (!container) return;
  const row = document.createElement("div");
  row.className = "input-group input-group-sm";

  const checkWrapper = document.createElement("span");
  checkWrapper.className = "input-group-text";
  const check = document.createElement("input");
  check.className = "form-check-input mt-0 subtaskDone";
  check.type = "checkbox";
  check.checked = !!done;
  checkWrapper.appendChild(check);

  const input = document.createElement("input");
  input.type = "text";
  input.className = "form-control subtaskText";
  input.placeholder = "Escribe la subtarea...";
  input.value = String(text || "");

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "btn btn-outline-danger subtaskRemove";
  removeBtn.textContent = "Quitar";
  removeBtn.addEventListener("click", () => row.remove());

  row.appendChild(checkWrapper);
  row.appendChild(input);
  row.appendChild(removeBtn);
  container.appendChild(row);
}

function ensureSubtasksInitialized() {
  const container = $("subtasksContainer");
  if (!container) return;
  if (!container.querySelector(".subtaskText")) {
    addSubtaskRow();
  }
}

function readSubtasksFromForm() {
  const container = $("subtasksContainer");
  if (!container) return [];
  return Array.from(container.querySelectorAll(".input-group")).map((row) => ({
    done: !!row.querySelector(".subtaskDone")?.checked,
    text: (row.querySelector(".subtaskText")?.value || "").trim(),
  })).filter((row) => row.text);
}

function getListFilters() {
  const params = new URLSearchParams(window.location.search);
  const projectId = Number(params.get("project_id") || 0);
  const type = (params.get("type") || "").trim().toUpperCase();
  return {
    projectId: Number.isFinite(projectId) && projectId > 0 ? projectId : null,
    type: type === "TASK" || type === "PP" ? type : null,
    projectCode: params.get("project_code") || "",
  };
}

async function setupTasksProjectFilter() {
  const select = $("tasksProjectFilter");
  if (!select) return;

  const listFilters = getListFilters();
  const res = await fetch(`${API}/project-tasks/open-projects`);
  const rows = res.ok ? await res.json() : [];

  for (const row of rows) {
    const opt = document.createElement("option");
    opt.value = String(row.project_id);
    opt.textContent = `${row.project_code || "—"} - ${row.project_name || "—"}`;
    select.appendChild(opt);
  }

  if (listFilters.projectId) {
    select.value = String(listFilters.projectId);
  }

  select.addEventListener("change", loadTasks);
}

function getActiveProjectFilterId() {
  const select = $("tasksProjectFilter");
  if (select && select.value) {
    const selected = Number(select.value);
    if (Number.isFinite(selected) && selected > 0) return selected;
  }
  return getListFilters().projectId;
}

function buildProjectDetailLink(projectCode) {
  // URL actual sin ?new=1 (si no, al volver se reabriría el modal) y con su
  // propio return_to, para que "Volver" deshaga la cadena sin bucles.
  const returnTo = window.Nav
    ? window.Nav.currentForReturn()
    : `${window.location.pathname}${window.location.search}`;
  const params = new URLSearchParams();
  params.set("q", projectCode || "");
  params.set("return_to", returnTo);
  return `/estado-proyecto?${params.toString()}`;
}

function noteSummary(row) {
  const createdAt = fmtDateTime(row.created_at || row.saved_at);
  const updatedAt = fmtDateTime(row.updated_at || row.saved_at);
  return `Creado: ${createdAt} · Editado: ${updatedAt}`;
}

function renderNotesLog(container, notesLog) {
  if (!container) return;
  const rows = Array.isArray(notesLog) ? notesLog.filter((row) => row) : [];
  container.innerHTML = "";
  if (!rows.length) {
    container.textContent = "—";
    return;
  }
  rows.map((row, index) => ({ row, index })).reverse().forEach(({ row }) => {
    const detail = document.createElement("details");
    detail.className = "mb-2";
    const summary = document.createElement("summary");
    summary.className = "text-muted small";
    summary.textContent = noteSummary(row);
    const text = document.createElement("div");
    text.className = "mt-2";
    text.style.whiteSpace = "pre-wrap";
    text.textContent = row.notes || "—";
    detail.appendChild(summary);
    detail.appendChild(text);
    container.appendChild(detail);
  });
}

function renderEditableNotesLog(container, notesLog) {
  if (!container) return;
  const rows = Array.isArray(notesLog) ? notesLog.filter((row) => row) : [];
  container.innerHTML = "";
  if (!rows.length) {
    container.textContent = "No hay logs todavía.";
    return;
  }
  rows.map((row, index) => ({ row, index })).reverse().forEach(({ row, index }) => {
    const detail = document.createElement("details");
    detail.className = "border rounded p-2";
    const summary = document.createElement("summary");
    summary.className = "text-muted small";
    summary.textContent = noteSummary(row);
    const textarea = document.createElement("textarea");
    textarea.className = "form-control form-control-sm mt-2";
    textarea.rows = 3;
    textarea.value = row.notes || "";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-secondary mt-2";
    button.textContent = "Guardar edición";
    button.addEventListener("click", async () => saveTaskNote(index, textarea.value));
    detail.appendChild(summary);
    detail.appendChild(textarea);
    detail.appendChild(button);
    container.appendChild(detail);
  });
}

function openTaskDetail(task) {
  const parsed = splitDescriptionAndSubtasks(task.description || "");
  $("detailProject").textContent = `${task.project_code || "—"} - ${task.project_name || "—"}`;
  $("detailType").textContent = typeLabel(task.type);
  $("detailStatus").textContent = statusLabel(task.status);
  $("detailTitle").textContent = task.title || "—";
  $("detailOwner").textContent = task.owner_role || "—";
  $("detailPlannedDate").textContent = fmtDate(task.planned_date);
  $("detailDescription").textContent = parsed.description || "—";
  renderNotesLog($("detailNotesLog"), task.notes_log);
  const detailSubtasks = $("detailSubtasks");
  if (detailSubtasks) {
    if (!parsed.subtasks.length) {
      detailSubtasks.textContent = "—";
    } else {
      detailSubtasks.innerHTML = parsed.subtasks
        .map((row, index) => `<div><input type="checkbox" class="form-check-input me-2 task-subtask-toggle" data-index="${index}" ${row.done ? "checked" : ""}/> ${row.text}</div>`)
        .join("");
      detailSubtasks.querySelectorAll(".task-subtask-toggle").forEach((input) => {
        input.addEventListener("change", async (event) => {
          const idx = Number(event.currentTarget.dataset.index || "-1");
          await fetch(`${API}/project-tasks/${task.id}/subtasks/${idx}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ done: Boolean(event.currentTarget.checked) }),
          });
          await loadTasks();
          openTaskDetail({ ...task, description: composeDescriptionWithSubtasks(parsed.description || "", parsed.subtasks.map((item, i) => i === idx ? ({ ...item, done: Boolean(event.currentTarget.checked) }) : item)) });
        });
      });
    }
  }
  taskDetailModal.show();
}

async function searchProjects(query) {
  if (!query || query.trim().length < 1) return [];
  const res = await fetch(`${API}/projects/search?q=${encodeURIComponent(query.trim())}`);
  if (!res.ok) return [];
  return res.json();
}

function renderProjectOptions(options) {
  projectOptions = options;
  const select = $("projectSelect");
  if (!select) return;
  select.innerHTML = "";
  for (const p of options) {
    const opt = document.createElement("option");
    opt.value = String(p.id);
    opt.textContent = `${p.project_code} - ${p.project_name}`;
    select.appendChild(opt);
  }
}

function resetTaskForm() {
  editingTaskId = null;
  editingTask = null;
  $("taskModalTitle").textContent = "Nueva Tarea / PP";
  $("saveTask").textContent = "Guardar";
  $("taskFormError").textContent = "";
  $("taskTitle").value = "";
  const filters = getListFilters();
  $("taskType").value = filters.type || "TASK";
  $("ownerRole").value = "PM";
  $("plannedDate").value = "";
  $("taskStatus").value = "OPEN";
  $("taskDescription").value = "";
  $("taskNotes").value = "";
  $("taskNotesLabel").textContent = "Nota inicial / log";
  $("addTaskNote").classList.add("d-none");
  $("taskNotesLogEditor").classList.add("d-none");
  renderEditableNotesLog($("taskNotesLogEditorEntries"), []);
  const subtasksContainer = $("subtasksContainer");
  if (subtasksContainer) subtasksContainer.innerHTML = "";
  addSubtaskRow();
}

function fillTaskForm(task) {
  const parsed = splitDescriptionAndSubtasks(task.description || "");
  editingTaskId = task.id;
  editingTask = task;
  $("taskModalTitle").textContent = "Editar Tarea / PP";
  $("saveTask").textContent = "Actualizar";
  $("taskTitle").value = task.title || "";
  $("taskType").value = task.type || "TASK";
  $("ownerRole").value = task.owner_role || "PM";
  $("plannedDate").value = task.planned_date || "";
  $("taskStatus").value = task.status || "OPEN";
  $("taskDescription").value = parsed.description || "";
  $("taskNotes").value = "";
  $("taskNotesLabel").textContent = "Nuevo log";
  $("addTaskNote").classList.remove("d-none");
  $("taskNotesLogEditor").classList.remove("d-none");
  renderEditableNotesLog($("taskNotesLogEditorEntries"), task.notes_log);
  const subtasksContainer = $("subtasksContainer");
  if (subtasksContainer) subtasksContainer.innerHTML = "";
  if (parsed.subtasks.length) {
    parsed.subtasks.forEach((row) => addSubtaskRow(row.text, row.done));
  } else {
    addSubtaskRow();
  }
  if ($("projectSelect")) {
    $("projectSelect").value = String(task.project_id);
  }
  $("taskFormError").textContent = "";
}

async function closeTask(taskId) {
  await fetch(`${API}/project-tasks/${taskId}/status`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: "CLOSED" }),
  });
  loadTasks();
}

async function loadTasks() {
  const showClosed = $("showClosed")?.checked ? "true" : "false";
  const filters = getListFilters();
  const params = new URLSearchParams();
  params.set("include_closed", showClosed);
  const activeProjectId = getActiveProjectFilterId();
  if (activeProjectId) params.set("project_id", String(activeProjectId));
  if (filters.type) params.set("type", filters.type);

  const res = await fetch(`${API}/project-tasks?${params.toString()}`);
  const rows = res.ok ? await res.json() : [];
  const body = $("tasksBody");
  if (!body) return;
  body.innerHTML = "";

  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="5" class="muted">No hay tareas.</td></tr>';
    return;
  }

  for (const row of rows) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><div>${row.project_name || "—"}</div><div class="text-muted small">${row.project_code || "—"}</div></td>
      <td>${row.title || ""}</td>
      <td><span class="badge text-bg-light border">${statusLabel(row.status)}</span></td>
      <td>${typeLabel(row.type)}</td>
      <td class="text-end"></td>
    `;

    const actionsTd = tr.querySelector("td:last-child");

    const detailBtn = document.createElement("button");
    detailBtn.className = "btn btn-sm btn-outline-dark me-1";
    detailBtn.textContent = "Detalle";
    detailBtn.addEventListener("click", () => openTaskDetail(row));
    actionsTd.appendChild(detailBtn);

    const linkBtn = document.createElement("a");
    const projectCode = (row.project_code || filters.projectCode || "").trim();
    linkBtn.className = "btn btn-sm btn-outline-primary me-1";
    linkBtn.textContent = "Link";
    if (projectCode) {
      linkBtn.href = buildProjectDetailLink(projectCode);
    } else {
      linkBtn.href = "#";
      linkBtn.classList.add("disabled");
      linkBtn.setAttribute("aria-disabled", "true");
      linkBtn.title = "Sin código de proyecto";
    }
    actionsTd.appendChild(linkBtn);

    const editBtn = document.createElement("button");
    editBtn.className = "btn btn-sm btn-outline-secondary me-1";
    editBtn.textContent = "Editar";
    editBtn.addEventListener("click", () => {
      fillTaskForm(row);
      newTaskModal.show();
    });
    actionsTd.appendChild(editBtn);

    if (row.status === "CLOSED") {
      const reopen = document.createElement("button");
      reopen.className = "btn btn-sm btn-outline-primary";
      reopen.textContent = "Reabrir";
      reopen.addEventListener("click", async () => {
        await fetch(`${API}/project-tasks/${row.id}/status`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "OPEN" }),
        });
        loadTasks();
      });
      actionsTd.appendChild(reopen);
    } else {
      const closeBtn = document.createElement("button");
      closeBtn.className = "btn btn-sm btn-outline-danger";
      closeBtn.textContent = "Cerrar";
      closeBtn.addEventListener("click", async () => closeTask(row.id));
      actionsTd.appendChild(closeBtn);
    }

    body.appendChild(tr);
  }
}

async function submitTask() {
  const projectId = Number($("projectSelect")?.value || 0);
  const taskDescription = ($("taskDescription")?.value || "").trim();
  const subtasks = readSubtasksFromForm();
  const payload = {
    project_id: projectId,
    title: ($("taskTitle")?.value || "").trim(),
    type: $("taskType")?.value,
    owner_role: $("ownerRole")?.value,
    planned_date: $("plannedDate")?.value || null,
    status: $("taskStatus")?.value || "OPEN",
    description: composeDescriptionWithSubtasks(taskDescription, subtasks),
    notes: ($("taskNotes")?.value || "").trim(),
  };

  if (!payload.project_id || !payload.title || !payload.type || !payload.status || !payload.description) {
    $("taskFormError").textContent = "Proyecto, título, tipo, estado y descripción son obligatorios.";
    return;
  }

  const endpoint = editingTaskId ? `${API}/project-tasks/${editingTaskId}` : `${API}/project-tasks`;
  const method = editingTaskId ? "PUT" : "POST";
  const updatePayload = editingTaskId
    ? {
        title: payload.title,
        type: payload.type,
        owner_role: payload.owner_role,
        planned_date: payload.planned_date,
        status: payload.status,
        description: payload.description,
      }
    : payload;

  if (editingTaskId) delete updatePayload.notes;

  const res = await fetch(endpoint, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(updatePayload),
  });

  if (!res.ok) {
    $("taskFormError").textContent = editingTaskId
      ? "No se pudo actualizar la tarea."
      : "No se pudo guardar la tarea.";
    return;
  }

  const newLog = editingTaskId ? ($("taskNotes")?.value || "").trim() : "";
  if (newLog && !await saveTaskNote(null, newLog)) return;

  resetTaskForm();
  newTaskModal.hide();
  loadTasks();
}

async function saveTaskNote(noteIndex, notesValue) {
  if (!editingTaskId) return false;
  const notes = (notesValue || "").trim();
  if (!notes) {
    $("taskFormError").textContent = "El log no puede estar vacío.";
    return false;
  }
  const isEdit = Number.isInteger(noteIndex) && noteIndex >= 0;
  const endpoint = isEdit
    ? `${API}/project-tasks/${editingTaskId}/notes/${noteIndex}`
    : `${API}/project-tasks/${editingTaskId}/notes`;
  const res = await fetch(endpoint, {
    method: isEdit ? "PUT" : "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notes }),
  });
  if (!res.ok) {
    $("taskFormError").textContent = isEdit ? "No se pudo editar el log." : "No se pudo añadir el log.";
    return false;
  }
  const payload = await res.json();
  editingTask = { ...(editingTask || {}), notes: payload.notes || "", notes_log: payload.notes_log || [] };
  renderEditableNotesLog($("taskNotesLogEditorEntries"), editingTask.notes_log);
  $("taskNotes").value = "";
  $("taskFormError").textContent = "";
  await loadTasks();
  return true;
}

async function setupProjectPicker() {
  const params = new URLSearchParams(window.location.search);
  lockedProject = params.get("lock_project") === "1";
  const preProjectId = params.get("project_id");
  const preProjectCode = params.get("project_code") || "";

  const searchInput = $("projectSearch");
  if (!searchInput) return;

  if (lockedProject) {
    searchInput.value = preProjectCode;
    searchInput.disabled = true;
  }

  const baseQuery = preProjectCode || "";
  const initial = await searchProjects(baseQuery || " ");
  renderProjectOptions(initial);

  if (preProjectId && $("projectSelect")) {
    $("projectSelect").value = String(preProjectId);
  }

  if (lockedProject && $("projectSelect")) {
    $("projectSelect").disabled = true;
  }

  let timer = null;
  searchInput.addEventListener("input", () => {
    if (lockedProject) return;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const rows = await searchProjects(searchInput.value || "");
      renderProjectOptions(rows);
    }, 250);
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  newTaskModal = new bootstrap.Modal($("newTaskModal"));
  taskDetailModal = new bootstrap.Modal($("taskDetailModal"));
  await setupProjectPicker();
  await setupTasksProjectFilter();
  await loadTasks();

  $("showClosed")?.addEventListener("change", loadTasks);
  $("saveTask")?.addEventListener("click", submitTask);
  $("addTaskNote")?.addEventListener("click", (e) => {
    e.preventDefault();
    saveTaskNote(null, $("taskNotes")?.value || "");
  });
  $("addSubtaskRow")?.addEventListener("click", (e) => {
    e.preventDefault();
    addSubtaskRow();
  });
  $("openNewTaskModal")?.addEventListener("click", () => {
    resetTaskForm();
    newTaskModal.show();
  });
  $("newTaskModal")?.addEventListener("shown.bs.modal", ensureSubtasksInitialized);
  $("newTaskModal")?.addEventListener("hidden.bs.modal", resetTaskForm);

  const params = new URLSearchParams(window.location.search);
  if (params.get("new") === "1") {
    resetTaskForm();
    newTaskModal.show();
  }
});
