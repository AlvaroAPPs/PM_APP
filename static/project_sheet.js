// Ficha de proyecto: documento vivo con tablas editables en línea.
// Cada celda se guarda sola al salir de ella (PATCH por campo) y la
// respuesta trae los indicadores y avisos recalculados.
(function () {
  const CODE = window.PROJECT_CODE;
  const $ = (id) => document.getElementById(id);

  const OOS_STATUSES = [
    ["VALORANDO", "Valorando"],
    ["PENDIENTE", "Pendiente aceptación"],
    ["ACEPTADO", "Aceptado"],
    ["RECHAZADO", "Rechazado"],
  ];
  const CAUSES = [["", "—"], ["CLIENTE", "Cliente"], ["MECALUX", "Mecalux"], ["TERCEROS", "Terceros"]];
  const WORK_TYPES = [["DESARROLLO", "Desarrollo"], ["PEM", "PEM"]];
  const LOG_TYPES = [["HECHO", "Hecho"], ["DECISION", "Decisión"], ["RIESGO", "Riesgo"], ["CAMBIO", "Cambio"]];

  let state = null;
  let readonly = false;
  let pendingSaves = 0;

  // ------------------------------------------------------------ util

  function fmtH(value, digits = 1) {
    if (value === null || value === undefined || value === "" || Number.isNaN(Number(value))) return "—";
    return Number(value).toLocaleString("es-ES", { maximumFractionDigits: digits });
  }

  function code(prefix, seq) {
    return seq ? `${prefix}-${String(seq).padStart(2, "0")}` : "";
  }

  async function api(method, url, body) {
    const res = await fetch(url, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      let detail = `Error ${res.status}`;
      try {
        const data = await res.json();
        if (data.detail) detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      } catch { /* sin cuerpo */ }
      throw new Error(detail);
    }
    return res.json();
  }

  function setSaveState(text, isError) {
    const el = $("saveState");
    el.textContent = text;
    el.classList.toggle("text-danger", !!isError);
  }

  async function tracked(promise) {
    pendingSaves += 1;
    setSaveState("Guardando…");
    try {
      const result = await promise;
      pendingSaves -= 1;
      if (!pendingSaves) setSaveState("Guardado ✓");
      return result;
    } catch (err) {
      pendingSaves -= 1;
      setSaveState("No se pudo guardar", true);
      alert(err.message);
      throw err;
    }
  }

  function autoGrow(el) {
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight + 2}px`;
  }

  // ------------------------------------------------------------ grid

  // config: { key, collection, container, columns, newRow(), insertAtTop, footer }
  // column: { field, label, type: text|textarea|number|date|select|code, options, width, placeholder }
  function makeGrid(config) {
    const container = $(config.container);
    const table = document.createElement("table");
    table.className = "sheet-grid";
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    config.columns.forEach((col) => {
      const th = document.createElement("th");
      th.textContent = col.label;
      if (col.width) th.style.width = col.width;
      headRow.appendChild(th);
    });
    headRow.appendChild(document.createElement("th"));
    thead.appendChild(headRow);
    const tbody = document.createElement("tbody");
    const tfoot = document.createElement("tfoot");
    table.append(thead, tbody, tfoot);

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.className = "add-row-btn";
    addBtn.innerHTML = `<i class="bi bi-plus-lg me-1"></i>${config.addLabel || "Añadir fila"}`;
    addBtn.addEventListener("click", () => addRow());

    container.innerHTML = "";
    const wrap = document.createElement("div");
    wrap.className = "table-responsive";
    wrap.appendChild(table);
    container.append(wrap);
    if (!config.insertAtTop) container.append(addBtn);

    function rows() {
      return config.getRows();
    }

    function buildCell(row, col) {
      const td = document.createElement("td");
      if (col.type === "code") {
        td.className = "code";
        td.textContent = col.value(row);
        return td;
      }
      let input;
      if (col.type === "textarea") {
        input = document.createElement("textarea");
        input.rows = 1;
        input.addEventListener("input", () => autoGrow(input));
      } else if (col.type === "select") {
        input = document.createElement("select");
        const options = typeof col.options === "function" ? col.options(row) : col.options;
        options.forEach(([value, label]) => {
          const opt = document.createElement("option");
          opt.value = value;
          opt.textContent = label;
          input.appendChild(opt);
        });
      } else {
        input = document.createElement("input");
        input.type = col.type === "number" ? "number" : col.type === "date" ? "date" : "text";
        if (col.type === "number") input.step = "any";
      }
      input.className = "cell";
      input.dataset.field = col.field;
      if (col.placeholder) input.placeholder = col.placeholder;
      const value = row[col.field];
      input.value = value === null || value === undefined ? "" : String(value);
      if (col.type === "select") {
        input.value = value === null || value === undefined ? "" : String(value);
        if (col.statusClass) input.classList.add(`st-${input.value}`);
      }
      input.disabled = readonly;
      input.dataset.original = input.value;

      input.addEventListener("change", () => saveCell(row, col, input));
      input.addEventListener("keydown", (event) => onKeyDown(event, row, input));
      td.appendChild(input);
      if (col.type === "textarea") requestAnimationFrame(() => autoGrow(input));
      return td;
    }

    function buildRow(row) {
      const tr = document.createElement("tr");
      tr.dataset.id = row.id;
      config.columns.forEach((col) => tr.appendChild(buildCell(row, col)));
      const actions = document.createElement("td");
      actions.className = "row-actions";
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-sm btn-link text-danger p-1";
      del.title = "Eliminar fila";
      del.innerHTML = '<i class="bi bi-trash"></i>';
      del.addEventListener("click", () => deleteRow(row, tr));
      actions.appendChild(del);
      tr.appendChild(actions);
      return tr;
    }

    function renderFooter() {
      tfoot.innerHTML = "";
      if (!config.footer) return;
      const tr = document.createElement("tr");
      config.columns.forEach((col, index) => {
        const td = document.createElement("td");
        const content = config.footer(col, index, rows());
        if (content !== undefined) td.textContent = content;
        if (col.type === "number") td.style.textAlign = "right";
        tr.appendChild(td);
      });
      tr.appendChild(document.createElement("td"));
      tfoot.appendChild(tr);
    }

    function render() {
      tbody.innerHTML = "";
      rows().forEach((row) => tbody.appendChild(buildRow(row)));
      if (!rows().length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = config.columns.length + 1;
        td.className = "text-muted small py-3 text-center";
        td.textContent = readonly ? "Sin registros." : "Sin registros todavía. Pulsa «Añadir» para crear la primera fila.";
        tr.appendChild(td);
        tbody.appendChild(tr);
      }
      renderFooter();
    }

    function focusRow(rowId) {
      const tr = tbody.querySelector(`tr[data-id="${rowId}"]`);
      const first = tr && tr.querySelector(".cell:not([disabled])");
      if (first) first.focus();
    }

    async function addRow() {
      if (readonly) return;
      const body = config.newRow ? config.newRow() : {};
      const result = await tracked(api("POST", `/api/projects/${encodeURIComponent(CODE)}/ficha/${config.collection}`, body));
      const list = rows();
      if (config.insertAtTop) list.unshift(result.row);
      else list.push(result.row);
      applySummary(result.summary);
      render();
      onCollectionChanged(config.key);
      focusRow(result.row.id);
    }

    async function saveCell(row, col, input) {
      if (readonly) return;
      if (input.value === input.dataset.original) return;
      const tr = input.closest("tr");
      tr.classList.add("saving");
      tr.classList.remove("error");
      try {
        const result = await tracked(api("PATCH", `/api/ficha/${config.collection}/${row.id}`, { [col.field]: input.value }));
        Object.assign(row, result.row);
        input.dataset.original = input.value;
        if (col.statusClass) {
          input.className = `cell st-${input.value}`;
        }
        applySummary(result.summary);
        renderFooter();
        onCollectionChanged(config.key);
      } catch {
        tr.classList.add("error");
      } finally {
        tr.classList.remove("saving");
      }
    }

    function rowHasContent(row) {
      return config.columns.some((col) => {
        if (col.type === "code" || col.type === "select" || col.type === "date") return false;
        const v = row[col.field];
        return v !== null && v !== undefined && String(v).trim() !== "";
      });
    }

    async function deleteRow(row, tr) {
      if (readonly) return;
      if (rowHasContent(row)) {
        const label = row.title || row.name || "esta fila";
        if (!confirm(`¿Eliminar «${label}»? No se puede deshacer.`)) return;
      }
      const result = await tracked(api("DELETE", `/api/ficha/${config.collection}/${row.id}`));
      const list = rows();
      const index = list.findIndex((r) => r.id === row.id);
      if (index >= 0) list.splice(index, 1);
      applySummary(result.summary);
      render();
      onCollectionChanged(config.key);
    }

    function onKeyDown(event, row, input) {
      if (event.key !== "Enter" || event.isComposing) return;
      if (input.tagName === "TEXTAREA" && event.shiftKey) return; // salto de línea
      event.preventDefault();
      const list = rows();
      const index = list.findIndex((r) => r.id === row.id);
      const field = input.dataset.field;
      const nextIndex = config.insertAtTop ? index - 1 : index + 1;
      input.dispatchEvent(new Event("change"));
      if (nextIndex >= 0 && nextIndex < list.length) {
        const next = tbody.querySelector(`tr[data-id="${list[nextIndex].id}"] [data-field="${field}"]`);
        if (next) next.focus();
      } else if (!config.insertAtTop) {
        addRow();
      }
    }

    return { render, addRow, renderFooter };
  }

  // ------------------------------------------------------------ resumen

  function applySummary(summary) {
    if (!summary) return;
    state.summary = summary;
    const sold = summary.sold_hours || {};
    $("kpiSoldTotal").textContent = `${fmtH(sold.total)} h`;
    $("kpiSoldN").textContent = fmtH(sold.normal);
    $("kpiSoldE").textContent = fmtH(sold.holiday);
    $("kpiDev").textContent = `${fmtH(summary.development_hours)} h`;
    $("kpiHypercare").textContent = `${fmtH(summary.hypercare_hours)} h`;
    $("kpiReal").textContent = `${fmtH(summary.real_hours)} h`;
    $("kpiProgress").textContent = summary.progress !== null && summary.progress !== undefined ? `${fmtH(summary.progress)} %` : "";
    $("kpiTheoretical").textContent = fmtH(summary.theoretical_hours);
    const oosH = summary.oos_hours || {};
    const oosC = summary.oos_count || {};
    $("kpiOosAccepted").textContent = fmtH(oosH.ACEPTADO);
    $("kpiOosOpen").textContent = `${fmtH(summary.oos_open_hours)} h`;
    $("kpiOosRejected").textContent = `${fmtH(oosH.RECHAZADO)} h`;
    const totalOos = Object.values(oosC).reduce((a, b) => a + b, 0);
    $("kpiOosCount").textContent = totalOos
      ? `${totalOos} registrados · ${oosC.VALORANDO || 0} valorando · ${oosC.PENDIENTE || 0} pendientes`
      : "";
    $("kpiDeviation").textContent = fmtH(summary.deviation_hours);
    $("kpiRealDeviation").textContent = summary.real_deviation_hours === null || summary.real_deviation_hours === undefined
      ? "—" : `${fmtH(summary.real_deviation_hours)} h`;
    const unexplained = summary.unexplained_deviation_hours;
    const unexplainedEl = $("kpiUnexplained");
    unexplainedEl.textContent = unexplained === null || unexplained === undefined ? "—" : `${fmtH(Math.max(unexplained, 0))} h`;
    unexplainedEl.classList.toggle("text-danger", unexplained > 8);
    const causes = summary.deviation_by_cause || {};
    const causeParts = [["CLIENTE", "Cliente"], ["MECALUX", "Mecalux"], ["TERCEROS", "Terceros"], ["SIN_CAUSA", "Sin causa"]]
      .filter(([k]) => causes[k])
      .map(([k, label]) => `${label} ${fmtH(causes[k])} h`);
    $("kpiCauses").textContent = causeParts.join(" · ");

    const warnings = summary.warnings || [];
    $("warnings").classList.toggle("d-none", !warnings.length);
    const list = $("warningList");
    list.innerHTML = "";
    warnings.forEach((w) => {
      const li = document.createElement("li");
      li.textContent = w.text;
      if (w.level === "info") li.classList.add("text-body-secondary");
      list.appendChild(li);
    });
  }

  function renderRoles(roles) {
    const box = $("roleCards");
    box.innerHTML = "";
    box.classList.toggle("d-none", !roles || !roles.length);
    (roles || []).forEach((r) => {
      const pctConsumed = r.assigned ? Math.min(100, (r.consumed / r.assigned) * 100) : 0;
      const over = r.consumed > r.assigned;
      const devClass = r.deviation_pct < 0 ? "text-danger" : "";
      const col = document.createElement("div");
      col.className = "col-md-4";
      col.innerHTML = `
        <div class="card shadow-soft h-100"><div class="card-body">
          <div class="kpi-label"></div>
          <div class="kpi-value"><span class="consumed"></span> <small class="fs-6 text-muted">/ <span class="assigned"></span> h</small></div>
          <div class="role-bar"><span class="${over ? "over" : ""}" style="width:${pctConsumed.toFixed(1)}%"></span></div>
          <div class="kpi-sub">Asignadas <b class="assigned2"></b> (<span class="pct"></span>) · Restantes <b class="remaining"></b></div>
          <div class="kpi-sub">Avance <b class="r-prog"></b> · Desviación <b class="r-dev ${devClass}"></b></div>
        </div></div>`;
      col.querySelector(".kpi-label").textContent = `Horas ${r.label}`;
      col.querySelector(".consumed").textContent = fmtH(r.consumed);
      col.querySelector(".assigned").textContent = fmtH(r.assigned);
      col.querySelector(".assigned2").textContent = `${fmtH(r.assigned)} h`;
      col.querySelector(".pct").textContent = `${fmtH(r.assigned_pct)} %`;
      const remaining = col.querySelector(".remaining");
      remaining.textContent = `${fmtH(r.remaining)} h`;
      if (r.remaining < 0) remaining.classList.add("text-danger");
      col.querySelector(".r-prog").textContent = r.progress === null || r.progress === undefined ? "—" : `${fmtH(r.progress)} %`;
      col.querySelector(".r-dev").textContent = r.deviation_pct === null || r.deviation_pct === undefined ? "—" : `${fmtH(r.deviation_pct, 2)} %`;
      box.appendChild(col);
    });
  }

  function renderHeader(project, related) {
    $("projectName").textContent = project.project_name ? `· ${project.project_name}` : "";
    document.title = `Ficha ${project.project_code} ${project.project_name || ""}`;
    const badges = $("projectBadges");
    badges.innerHTML = "";
    const clean = (v) => (v && !["nan", "none", "null"].includes(String(v).trim().toLowerCase()) ? v : "");
    const add = (text, cls = "text-bg-light border") => {
      if (!text) return;
      const span = document.createElement("span");
      span.className = `badge ${cls}`;
      span.textContent = text;
      badges.appendChild(span);
    };
    add(clean(project.client) && `Cliente: ${project.client}`);
    add(clean(project.project_manager) && `PM: ${project.project_manager}`);
    add(clean(project.consultant) && `Consultor: ${project.consultant}`);
    add(project.order_phase && `Fase: ${project.order_phase}`, "text-bg-primary");
    add(project.offer_code && `Oferta: ${project.offer_code}`);
    if (project.is_historical) add("Histórico", "text-bg-secondary");
    $("kpiSnapshot").textContent = project.snapshot_label || "—";
    $("historicalBanner").classList.toggle("d-none", !project.is_historical);

    const id = project.id;
    const c = encodeURIComponent(project.project_code);
    const links = [];
    const link = (label, icon, href, count) => links.push({ label, icon, href, count });
    if (!project.is_historical) {
      link("Estado proyecto", "bi-speedometer2", `/estado-proyecto?q=${c}`);
    } else {
      link("Históricos", "bi-archive", `/historicals?q=${c}`);
    }
    link("Tareas", "bi-check2-square", `/tasks?project_id=${id}&project_code=${c}&type=TASK`, related.tasks_open);
    link("PP", "bi-flag", `/tasks?project_id=${id}&project_code=${c}&type=PP`, related.pp_open);
    link("Kanban", "bi-kanban", `/kanban?project_id=${id}`);
    link("Calendario", "bi-calendar3", `/calendar?projectId=${id}`);
    link("Notas", "bi-sticky", `/calendar?notes=1&projectId=${id}`, related.notes);
    link("Actas", "bi-journal-text", `/meeting-minutes/list?project_id=${id}`, related.minutes);
    if (!project.is_historical) {
      link("Gantt", "bi-bar-chart-steps", `/projects/${c}/planning`);
      link("Checklist", "bi-card-checklist", `/projects/${c}/checklist`);
      const total = state.summary && state.summary.sold_hours ? state.summary.sold_hours.total : null;
      const params = new URLSearchParams({ code: project.project_code, name: project.project_name || "" });
      if (total) params.set("totalHours", String(total));
      link("Gráficos", "bi-graph-up", `/projects/${c}/indicators?${params.toString()}`);
      link("Nueva tarea", "bi-plus-lg", `/tasks?new=1&lock_project=1&project_id=${id}&project_code=${c}`);
    }
    const box = $("relatedLinks");
    box.innerHTML = "";
    links.forEach(({ label, icon, href, count }) => {
      const a = document.createElement("a");
      a.className = "btn btn-outline-secondary btn-sm";
      a.href = window.Nav ? window.Nav.withReturn(href) : href;
      a.innerHTML = `<i class="bi ${icon} me-1"></i>`;
      a.append(document.createTextNode(label));
      if (count !== undefined) {
        const badge = document.createElement("span");
        badge.className = "count";
        badge.textContent = count;
        a.appendChild(badge);
      }
      box.appendChild(a);
    });
  }

  function onCollectionChanged(key) {
    $("countOos").textContent = state.oos.length;
    $("countDeviation").textContent = state.deviation.length;
    $("countLog").textContent = state.log.length;
    if (key === "oos" && grids.deviation) grids.deviation.render(); // opciones del enlace a FA
  }

  // ------------------------------------------------------------ grids

  const grids = {};
  const sumFooter = (label, field) => (col, index, rows) => {
    if (index === 0) return label;
    if (col.field === field) return fmtH(rows.reduce((acc, r) => acc + (Number(r[field]) || 0), 0));
    return undefined;
  };

  function buildGrids() {
    grids.DEV = makeGrid({
      key: "scope",
      collection: "scope",
      container: "gridDEV",
      getRows: () => state.scopeByKind.DEV,
      newRow: () => ({ kind: "DEV", work_type: "DESARROLLO" }),
      addLabel: "Añadir línea de horas proyecto",
      columns: [
        { field: "name", label: "Nombre", type: "text", width: "30%", placeholder: "Concepto" },
        { field: "hours_n", label: "N", type: "number", width: "95px" },
        { field: "hours_e", label: "E", type: "number", width: "95px" },
        { field: "work_type", label: "PEM / Desarrollo", type: "select", options: WORK_TYPES, width: "150px" },
        { field: "comment", label: "Comentarios", type: "textarea" },
      ],
      footer: (col, index, rows) => {
        if (index === 0) return "Total horas proyecto";
        if (col.field === "hours_n" || col.field === "hours_e") {
          return fmtH(rows.reduce((acc, r) => acc + (Number(r[col.field]) || 0), 0));
        }
        if (col.field === "work_type") {
          return `${fmtH(rows.reduce((acc, r) => acc + (Number(r.hours_n) || 0) + (Number(r.hours_e) || 0), 0))} h`;
        }
        return undefined;
      },
    });

    ["LICENSE", "HARDWARE"].forEach((kind) => {
      const isDev = false;
      grids[kind] = makeGrid({
        key: "scope",
        collection: "scope",
        container: `grid${kind}`,
        getRows: () => state.scopeByKind[kind],
        newRow: () => ({ kind }),
        addLabel: kind === "LICENSE" ? "Añadir licencia / módulo" : "Añadir hardware",
        columns: [
          { field: "name", label: "Nombre", type: "text", width: "35%", placeholder: "Nombre" },
          { field: "quantity", label: "Cantidad", type: "number", width: "110px" },
          { field: "comment", label: "Comentarios", type: "textarea" },
        ],
        footer: isDev ? sumFooter("Total", "quantity") : null,
      });
    });

    grids.oos = makeGrid({
      key: "oos",
      collection: "oos",
      container: "gridOos",
      getRows: () => state.oos,
      addLabel: "Añadir fuera de alcance",
      columns: [
        { type: "code", label: "Nº", value: (r) => code("FA", r.seq), width: "64px" },
        { field: "title", label: "Título", type: "text", width: "26%" },
        { field: "status", label: "Estado", type: "select", options: OOS_STATUSES, width: "170px", statusClass: true },
        { field: "hours", label: "Horas", type: "number", width: "90px" },
        { field: "comment", label: "Comentario", type: "textarea" },
        { field: "order_number", label: "Nº orden", type: "text", width: "120px" },
        { field: "detected_on", label: "Detectado", type: "date", width: "140px" },
      ],
      footer: sumFooter("Total", "hours"),
    });

    grids.deviation = makeGrid({
      key: "deviation",
      collection: "deviation",
      container: "gridDeviation",
      getRows: () => state.deviation,
      addLabel: "Añadir desviación",
      columns: [
        { type: "code", label: "Nº", value: (r) => code("DV", r.seq), width: "64px" },
        { field: "title", label: "Título", type: "text", width: "20%" },
        { field: "description", label: "Descripción", type: "textarea" },
        { field: "responsible", label: "Responsable", type: "text", width: "140px" },
        { field: "cause", label: "Causa", type: "select", options: CAUSES, width: "120px" },
        { field: "hours", label: "Horas", type: "number", width: "90px" },
        {
          field: "out_of_scope_id",
          label: "Fuera alcance",
          type: "select",
          width: "130px",
          options: () => [["", "—"], ...state.oos.map((o) => [String(o.id), `${code("FA", o.seq)} ${o.title || ""}`.trim()])],
        },
      ],
      footer: sumFooter("Total", "hours"),
    });

    grids.log = makeGrid({
      key: "log",
      collection: "log",
      container: "gridLog",
      getRows: () => state.log,
      insertAtTop: true,
      columns: [
        { field: "entry_date", label: "Fecha", type: "date", width: "140px" },
        { field: "entry_type", label: "Tipo", type: "select", options: LOG_TYPES, width: "115px" },
        { field: "title", label: "Título", type: "text", width: "22%" },
        { field: "description", label: "Descripción", type: "textarea" },
        { field: "decisions_actions", label: "Decisiones / Acciones", type: "textarea" },
      ],
    });
    $("addLogTop").addEventListener("click", () => grids.log.addRow());
  }

  // ------------------------------------------------------------ comentarios de sección

  function bindComments() {
    document.querySelectorAll("[data-comment]").forEach((el) => {
      const section = el.dataset.comment;
      el.value = state.comments[section] || "";
      el.dataset.original = el.value;
      el.disabled = readonly;
      autoGrow(el);
      el.addEventListener("input", () => autoGrow(el));
      el.addEventListener("change", async () => {
        if (el.value === el.dataset.original) return;
        await tracked(api("PUT", `/api/projects/${encodeURIComponent(CODE)}/ficha/comments/${section}`, { comment: el.value }));
        el.dataset.original = el.value;
      });
    });
  }

  // ------------------------------------------------------------ actas -> bitácora

  async function loadMinutesMenu() {
    const menu = $("minutesMenu");
    try {
      const minutes = await api("GET", `/api/projects/${encodeURIComponent(CODE)}/ficha/minutes`);
      menu.innerHTML = "";
      if (!minutes.length) {
        menu.innerHTML = '<li><span class="dropdown-item-text small text-muted">Este proyecto no tiene actas.</span></li>';
        return;
      }
      minutes.forEach((m) => {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "dropdown-item small";
        const date = m.meeting_date ? new Date(`${m.meeting_date}T00:00:00`).toLocaleDateString("es-ES") : "sin fecha";
        btn.textContent = `${date} · ${m.title || "(sin título)"}`;
        if (m.imported) {
          btn.disabled = true;
          btn.textContent += " ✓ ya en bitácora";
        }
        btn.addEventListener("click", async () => {
          const result = await tracked(api("POST", `/api/projects/${encodeURIComponent(CODE)}/ficha/log/from-minutes/${m.id}`));
          setSaveState(`${result.created} entrada(s) añadidas desde el acta`);
          await reload();
        });
        li.appendChild(btn);
        menu.appendChild(li);
      });
    } catch (err) {
      menu.innerHTML = `<li><span class="dropdown-item-text small text-danger">${err.message}</span></li>`;
    }
  }

  // ------------------------------------------------------------ carga

  function ingest(data) {
    state = data;
    state.scopeByKind = { DEV: [], LICENSE: [], HARDWARE: [] };
    data.scope.forEach((row) => state.scopeByKind[row.kind] && state.scopeByKind[row.kind].push(row));
    readonly = !!data.project.is_historical;
    $("sheetRoot").classList.toggle("readonly", readonly);
  }

  async function reload() {
    const data = await api("GET", `/api/projects/${encodeURIComponent(CODE)}/ficha`);
    ingest(data);
    applySummary(data.summary);
    renderHeader(data.project, data.related);
    renderRoles(data.roles);
    Object.values(grids).forEach((g) => g.render());
    onCollectionChanged();
    if (!readonly) loadMinutesMenu();
  }

  document.addEventListener("DOMContentLoaded", async () => {
    try {
      const data = await api("GET", `/api/projects/${encodeURIComponent(CODE)}/ficha`);
      ingest(data);
      applySummary(data.summary);
      renderHeader(data.project, data.related);
      renderRoles(data.roles);
      buildGrids();
      Object.values(grids).forEach((g) => g.render());
      onCollectionChanged();
      bindComments();
      if (!readonly) loadMinutesMenu();
      // Abrir la pestaña indicada en el hash (#oos, #deviation, #log)
      const tabTarget = { "#oos": "#tabOos", "#deviation": "#tabDeviation", "#log": "#tabLog" }[window.location.hash];
      if (tabTarget) {
        const trigger = document.querySelector(`[data-bs-target="${tabTarget}"]`);
        if (trigger) bootstrap.Tab.getOrCreateInstance(trigger).show();
      }
    } catch (err) {
      $("loadError").textContent = `No se pudo cargar la ficha: ${err.message}`;
      $("loadError").classList.remove("d-none");
    }
  });

  // Antes de exportar, guardar la celda que se esté editando y esperar a que termine.
  document.addEventListener("click", async (event) => {
    const link = event.target.closest("#exportWord");
    if (!link) return;
    event.preventDefault();
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    for (let i = 0; i < 50 && pendingSaves > 0; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    window.location.href = link.href;
  });

  window.addEventListener("beforeunload", (event) => {
    if (pendingSaves > 0) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
})();
