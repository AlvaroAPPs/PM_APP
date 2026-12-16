// Navegación común: botones "Volver" deterministas (sin history.back) y
// enlaces que recuerdan desde dónde se abrieron mediante ?return_to=.
//
// Regla para evitar bucles: un "Volver" va SIEMPRE a return_to (o a un padre
// fijo si no hay). Al abrir otra página se pasa como return_to la URL actual
// completa, que ya lleva su propio return_to, así que la cadena se deshace
// paso a paso hasta el menú y nunca vuelve hacia delante.
(function () {
  // Parámetros de "acción única" que no deben repetirse al volver
  // (p. ej. ?new=1 reabriría el modal de nueva tarea).
  const ONE_SHOT_PARAMS = ["new", "lock_project", "create_note"];

  function safePath(value) {
    if (!value || typeof value !== "string") return "";
    const trimmed = value.trim();
    // Solo rutas internas: "/algo", nunca "//host" ni "http:".
    if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.startsWith("/\\")) return "";
    return trimmed;
  }

  function returnTo(fallback) {
    const params = new URLSearchParams(window.location.search);
    return safePath(params.get("return_to")) || fallback || "/";
  }

  function currentForReturn() {
    const params = new URLSearchParams(window.location.search);
    ONE_SHOT_PARAMS.forEach((key) => params.delete(key));
    const query = params.toString();
    return `${window.location.pathname}${query ? `?${query}` : ""}`;
  }

  function withReturn(url, from) {
    const target = new URL(url, window.location.origin);
    target.searchParams.set("return_to", from || currentForReturn());
    return `${target.pathname}${target.search}${target.hash}`;
  }

  function go(url) {
    window.location.href = url;
  }

  function wire(root) {
    const scope = root || document;
    scope.querySelectorAll("[data-nav-back]").forEach((el) => {
      if (el.dataset.navWired) return;
      el.dataset.navWired = "1";
      const target = returnTo(el.getAttribute("data-nav-back") || "/");
      if (el.tagName === "A") {
        el.setAttribute("href", target);
      } else {
        el.addEventListener("click", (event) => {
          event.preventDefault();
          go(target);
        });
      }
    });
    // data-nav-return en un enlace, o data-nav-return-all en un contenedor
    // (tablas de proyectos) para marcar todos sus enlaces internos.
    scope.querySelectorAll("a[data-nav-return], [data-nav-return-all] a[href]").forEach((el) => {
      if (el.dataset.navWired) return;
      el.dataset.navWired = "1";
      const href = el.getAttribute("href");
      if (!safePath(href)) return;
      el.setAttribute("href", withReturn(href));
    });
  }

  window.Nav = { safePath, returnTo, currentForReturn, withReturn, go, wire };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => wire());
  } else {
    wire();
  }
})();
