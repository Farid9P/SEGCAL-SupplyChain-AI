"use strict";

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || form.method.toLowerCase() !== "post") return;
  if (form.dataset.busy === "true") {
    event.preventDefault();
    return;
  }
  form.dataset.busy = "true";
  form.setAttribute("aria-busy", "true");

  // Preserve a named submit button's action before disabling it to prevent double-clicks.
  const button = event.submitter;
  if (button instanceof HTMLButtonElement) {
    if (button.name) {
      const submitted = document.createElement("input");
      submitted.type = "hidden";
      submitted.name = button.name;
      submitted.value = button.value;
      form.appendChild(submitted);
    }
    button.disabled = true;
    button.textContent = button.dataset.waitLabel || "Procesando…";
  }

  if (form.dataset.typing === "true") {
    const log = document.querySelector(".mensajes");
    if (!log) return;
    const bubble = document.createElement("div");
    bubble.className = "burbuja bot escribiendo";
    bubble.setAttribute("role", "status");
    bubble.setAttribute("aria-label", "El asistente está escribiendo");
    const label = document.createElement("span");
    label.textContent = "El asistente está escribiendo";
    const dots = document.createElement("span");
    dots.className = "puntos";
    dots.setAttribute("aria-hidden", "true");
    for (let index = 0; index < 3; index += 1) dots.appendChild(document.createElement("i"));
    bubble.append(label, dots);
    log.appendChild(bubble);
    log.scrollTop = log.scrollHeight;
  } else {
    form.classList.add("procesando");
  }
});

document.addEventListener("DOMContentLoaded", () => {
  const log = document.querySelector(".mensajes");
  if (log) log.scrollTop = log.scrollHeight;

  const addProduct = document.querySelector(".agregar-producto");
  const productList = document.querySelector("#solicitud-productos");
  const productTemplate = document.querySelector("#producto-solicitud-template");
  if (addProduct && productList && productTemplate) {
    addProduct.addEventListener("click", () => {
      const rows = productList.querySelectorAll(".producto-solicitud");
      if (rows.length >= 8) return;
      const fragment = productTemplate.content.cloneNode(true);
      productList.insertBefore(fragment, addProduct);
      const nextRows = productList.querySelectorAll(".producto-solicitud");
      if (nextRows.length >= 8) {
        addProduct.disabled = true;
        addProduct.textContent = "Máximo de 8 productos";
      }
      nextRows[nextRows.length - 1].querySelector("select").focus();
    });
  }
});

(() => {
  const campana = document.querySelector(".campana[data-contador]");
  if (!campana) return;
  let consultando = false;
  setInterval(async () => {
    if (document.hidden || consultando) return;
    consultando = true;
    try {
      const respuesta = await fetch(campana.dataset.contador, {cache:"no-store"});
      if (!respuesta.ok || respuesta.redirected) return;
      const {total} = await respuesta.json();
      if (!Number.isInteger(total)) return;
      const cifra = campana.querySelector(".contador") || document.createElement("span");
      cifra.className = "contador";
      cifra.textContent = String(total);
      if (total) campana.append(cifra);
      else cifra.remove();
      campana.setAttribute("aria-label", campana.title + ", " + total + " sin leer");
    } catch { /* La comprobación siguiente reintenta automáticamente. */ }
    finally { consultando = false; }
  }, 20000);
})();

// Selector de perfiles de demostración: al elegir un perfil se envía el formulario
// (sin esperar el clic en "Entrar"/"Cambiar"). Va aquí y no en línea porque la CSP bloquea scripts en línea.
document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || select.name !== "perfil") return;
  const form = select.form;
  if (!form || !form.classList.contains("selector-perfiles") || !select.value) return;
  if (typeof form.requestSubmit === "function") form.requestSubmit(); else form.submit();
});
