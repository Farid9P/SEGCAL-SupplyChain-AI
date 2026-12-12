"use strict";

// Chat de Logística – llama al backend de la misma dirección (sin CORS).
const $ = (s) => document.querySelector(s);
const chat = $("#chat");
const panel = $("#panel-operativo");
let historial = [];
let destino = chat;

const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const md = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/^\s*[-*] (.+)$/gm, "• $1").replace(/\n/g, "<br>");

/**
 * Crea una burbuja de chat con el estilo homologado de SEGCAL.
 * tipo: "cliente" (derecha), "sistema" (alerta amarilla) o "" / "bot" (izquierda).
 */
function burbuja(tipo, html) {
  const clase = tipo === "cliente" ? "bot cliente" : tipo === "sistema" ? "sistema" : "bot";
  const autor = tipo === "cliente" ? "Tú" : tipo === "sistema" ? "Sistema" : "Asistente Logística";

  const d = document.createElement("div");
  d.className = "burbuja " + clase;
  d.innerHTML = `<span class="autor">${autor}</span><div class="contenido">${html}</div>`;
  destino.appendChild(d);
  destino.scrollTop = destino.scrollHeight;
  return d;
}

/**
 * Crea el indicador animado de "El asistente está escribiendo..." (tomado de interacciones.js).
 */
function burbujaEscribiendo(texto = "El asistente está escribiendo") {
  const d = document.createElement("div");
  d.className = "burbuja bot escribiendo";
  d.setAttribute("role", "status");
  d.setAttribute("aria-label", texto);
  d.innerHTML = `<span>${esc(texto)}</span><span class="puntos" aria-hidden="true"><i></i><i></i><i></i></span>`;
  destino.appendChild(d);
  destino.scrollTop = destino.scrollHeight;
  return d;
}

async function api(url, opciones) {
  const r = await fetch(url, opciones);
  const cuerpo = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(cuerpo.detail || cuerpo.mensaje || r.statusText);
    e.estado = r.status;
    e.cuerpo = cuerpo;
    throw e;
  }
  return cuerpo;
}
const post = (url, data) =>
  api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

// ---------- Render genérico de respuestas de herramientas ----------
function tabla(t) {
  const ths = t.columnas.map((c) => `<th>${esc(c)}</th>`).join("");
  const trs = t.filas.map((f) => `<tr>${f.map((v) => `<td>${esc(v ?? "—")}</td>`).join("")}</tr>`).join("");
  return `<div class="tabla-ancha">${t.titulo ? `<div style="padding:8px 11px 0"><b>${esc(t.titulo)}</b></div>` : ""}<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
}

function renderResp(r) {
  let h = `<h4>${esc(r.titulo)}</h4>`;
  if (r.resumen) {
    h += `<div class="kv">${Object.entries(r.resumen).map(([k, v]) => `<b>${esc(k)}</b><span>${esc(v)}</span>`).join("")}</div>`;
  }
  (r.tablas || []).forEach((t) => (h += tabla(t)));
  if (r.descarga) h += `<p><a class="desc" href="${esc(r.descarga.replace(/^\//, ""))}">⬇ Descargar lista de contingencia (Excel)</a></p>`;
  if (r.nota) h += `<div class="nota">${esc(r.nota)}</div>`;
  return h;
}

// ---------- Chat con OpenAI ----------
$("#form-chat").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#texto");
  const btn = e.target.querySelector("button[type='submit']");
  const texto = input.value.trim();
  if (!texto) return;

  input.value = "";
  btn.disabled = true;
  burbuja("cliente", md(texto));
  const espera = burbujaEscribiendo();

  try {
    const { respuesta, consulta } = await post("api/chat", { mensaje: texto, historial });
    espera.remove();
    if (consulta) {
      burbuja("bot", md(respuesta) + renderResp(consulta));
    } else {
      burbuja("bot", md(respuesta));
    }
    historial.push({ rol: "usuario", texto }, { rol: "asistente", texto: respuesta });
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  } finally {
    btn.disabled = false;
    input.focus();
  }
});

// ---------- Tags (botones rápidos) ----------
const dlgPedir = $("#dlg-pedir");
document.querySelectorAll("#tags [data-tag]").forEach((b) =>
  b.addEventListener("click", async () => {
    const tag = b.dataset.tag;
    const pide = b.dataset.pide;
    let q = "";
    if (pide) {
      $("#titulo-pedir").textContent = pide === "oc" ? "Consultar orden de compra" : "Consultar producto";
      $("#lbl-pedir").textContent = pide === "oc" ? "Número de OC (ej. 2393)" : "Producto (ID o descripción)";
      $("#valor-pedir").value = "";
      dlgPedir.showModal();
      const ok = await new Promise((res) =>
        dlgPedir.addEventListener("close", () => res(dlgPedir.returnValue === "ok"), { once: true })
      );
      q = $("#valor-pedir").value.trim();
      if (!ok || !q) return;
      if (pide === "producto") q = q.split(" — ")[0] === q ? q : q.split(" — ")[1] || q;
    }

    panel.replaceChildren();
    const espera = burbujaEscribiendo("Consultando información");
    try {
      const url =
        `api/tag/${tag}` +
        (pide === "oc" ? `?oc=${encodeURIComponent(q)}` : pide === "producto" ? `?producto=${encodeURIComponent(q)}` : "");
      const data = await api(url);
      if (espera.isConnected) panel.innerHTML = renderResp(data);
    } catch (err) {
      if (espera.isConnected) {
        espera.remove();
        burbuja("sistema", esc(err.message));
      }
    }
  })
);

$("#valor-pedir").addEventListener("input", async (e) => {
  if (e.target.value.length < 2) return;
  try {
    const l = await api("api/productos?q=" + encodeURIComponent(e.target.value));
    $("#lista-productos").innerHTML = l.map((x) => `<option value="${esc(x)}">`).join("");
  } catch {}
});

$("#btn-revisar").addEventListener("click", async () => {
  burbuja("cliente", "Revisar alertas ahora");
  const espera = burbujaEscribiendo("Verificando alertas");
  try {
    const r = await post("api/alertas/revisar", {});
    espera.remove();
    let h = `<h4>Revisión de alertas</h4>${r.nuevas.length} alerta(s) nueva(s) por cambio de nivel.`;
    if (r.texto) h += `<div class="nota"><b>WhatsApp (${esc(r.envio.modo)}):</b><br>${md(r.texto)}</div>`;
    if (r.eventos_riesgo) h += `<div class="nota">${r.eventos_riesgo} evento(s) «entrega_en_riesgo» listos para Ventas.</div>`;
    burbuja("bot", h);
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  }
});

// ---------- Subir PDF: leer -> revisar/corregir -> confirmar -> Excel ----------
const dlgPdf = $("#dlg-pdf");
$("#btn-pdf").addEventListener("click", () => dlgPdf.showModal());
dlgPdf.addEventListener("close", async () => {
  if (dlgPdf.returnValue !== "ok") return;
  const f = $("#pdf-archivo").files[0];
  const tipo = $("#pdf-tipo").value;
  if (!f) return burbuja("sistema", "Elige un archivo.");

  burbuja("cliente", `Subir ${tipo === "oc" ? "OC" : "guía"}: ${esc(f.name)}`);
  const espera = burbujaEscribiendo("Leyendo el documento");
  const fd = new FormData();
  fd.append("tipo", tipo);
  fd.append("archivo", f);

  try {
    const r = await api("api/pdf/leer", { method: "POST", body: fd });
    espera.remove();
    revisionDoc(r.datos, r.observaciones);
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  }
});

function revisionDoc(d, obs) {
  const esOC = d.tipo === "oc";
  const cab = esOC
    ? [
        ["id_orden", "ID ORDEN"],
        ["cliente_ruc", "RUC"],
        ["cliente_nombre", "Cliente"],
        ["fecha_orden", "Fecha orden"],
        ["fecha_entrega", "Fecha entrega"],
      ]
    : [
        ["id_guia", "ID GUIA"],
        ["id_orden", "ID ORDEN"],
        ["cliente_ruc", "RUC"],
        ["cliente_nombre", "Cliente"],
        ["fecha_traslado", "Fecha traslado"],
        ["placa", "Placa"],
        ["conductor", "Conductor"],
      ];
  const colsIt = esOC
    ? ["id_producto", "cantidad", "unidad", "descripcion", "precio"]
    : ["id_producto", "cantidad", "unidad", "descripcion"];
  const campo = (obj, k, dud) => `<td class="${dud.includes(k) ? "dud" : ""}"><input data-k="${k}" value="${esc(obj[k] ?? "")}"></td>`;
  const fila = (it) => `<tr class="it">${colsIt.map((c) => campo(it, c, it.dudosos || [])).join("")}<td><button class="secundario-verde" type="button" data-a="quitar">Quitar</button></td></tr>`;

  const caja = burbuja(
    "bot",
    `<h4>${esOC ? "Orden de compra" : "Guía de remisión"} leída — revisa y corrige</h4>
    <div class="tabla-ancha"><table><thead><tr>${cab.map((c) => `<th>${c[1]}</th>`).join("")}</tr></thead><tbody><tr class="cab">${cab.map((c) => campo(d, c[0], d.dudosos)).join("")}</tr></tbody></table></div>
    <div class="tabla-ancha"><table><thead><tr>${colsIt.map((c) => `<th>${c.toUpperCase()}</th>`).join("")}<th>Acción</th></tr></thead>
      <tbody class="lineas">${d.items.map(fila).join("")}</tbody></table></div>
    ${(d.avisos || []).map((a) => `<div class="obs-Error">⚠ ${esc(a)}</div>`).join("")}
    ${
      esOC
        ? `<div class="nota">Proveedor: ${esc(d.proveedor_nombre)} · RUC ${esc(d.proveedor_ruc)} · ${d.precios_sin_igv == null ? "IGV por verificar" : d.precios_sin_igv ? "Precios sin IGV" : "Precios con IGV"}</div>`
        : `<div class="nota">Remitente: ${esc(d.remitente_nombre)} · RUC ${esc(d.remitente_ruc)}</div>`
    }
    <div class="nota">${esc(d.origen_lectura || "")} · ${esc(d.confianza || "")}. Amarillo = campo dudoso. Revisa antes de confirmar.</div>
    <div class="obs"></div>
    <div class="acciones">
      <button type="button" class="primario" data-a="confirmar">Confirmar y guardar</button>
      <button type="button" class="secundario-verde" data-a="agregar">Agregar línea</button>
      <button type="button" class="secundario-verde" data-a="excel">Descargar Excel</button>
      ${esOC ? '<button type="button" class="secundario-verde" data-a="stock">Verificar stock</button>' : '<button type="button" class="secundario-verde" data-a="revisar">Volver a revisar</button>'}
    </div>`
  );

  const leer = () => {
    const out = { ...d };
    caja.querySelectorAll("tr.cab input").forEach((i) => (out[i.dataset.k] = i.value.trim()));
    out.items = [...caja.querySelectorAll("tr.it")].map((tr) => {
      const it = {};
      tr.querySelectorAll("input").forEach(
        (i) => (it[i.dataset.k] = ["cantidad", "precio"].includes(i.dataset.k) ? parseFloat(i.value) || 0 : i.value.trim())
      );
      return it;
    });
    return out;
  };

  const pintarObs = (lista) => {
    caja.querySelector(".obs").innerHTML = lista.length
      ? "<b>Revisión de datos de la guía</b><br>" +
        lista
          .map(
            (o) =>
              `<div class="obs-${o.nivel}">${esc(o.nivel)} · ${esc(o.control)}: <span style="font-weight:normal">${esc(o.detalle)}</span></div>`
          )
          .join("")
      : esOC
      ? ""
      : "<b>Revisión de datos de la guía:</b> sin observaciones.";
  };
  if (!esOC) pintarObs(obs);

  caja.addEventListener("click", async (e) => {
    const a = e.target.dataset.a;
    if (!a) return;
    try {
      if (a === "agregar") caja.querySelector("tbody.lineas").insertAdjacentHTML("beforeend", fila({}));
      if (a === "quitar") e.target.closest("tr").remove();
      if (a === "revisar") pintarObs((await post("api/pdf/revisar", leer())).observaciones);
      if (a === "stock") {
        const r = await post("api/oc/stock", leer());
        caja.querySelector(".obs").innerHTML = "<b>Disponibilidad actual</b><ul>" +
          r.lineas.map((fila) => `<li>${esc(fila.articulo)} · pedido ${esc(fila.pedido)} · disponible ${esc(fila.disponible ?? "—")} · ${esc(fila.estado)}</li>`).join("") + "</ul>";
      }
      if (a === "excel") {
        const r = await fetch("api/pdf/excel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(leer()),
        });
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const l = document.createElement("a");
        l.href = url;
        l.download = (r.headers.get("Content-Disposition") || "").split('filename="')[1]?.replace('"', "") || "documento.xlsx";
        l.click();
      }
      if (a === "confirmar") await confirmar(leer(), false);
    } catch (err) {
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });

  async function confirmar(datos, forzar) {
    try {
      const r = await post("api/pdf/confirmar", { datos, forzar });
      burbuja("sistema", "✔ " + esc(r.mensaje));
      caja.querySelector(".acciones button[data-a=confirmar]").disabled = true;
    } catch (err) {
      if (err.estado === 409 && err.cuerpo.requiere_confirmacion) {
        pintarObs(err.cuerpo.observaciones);
        if (confirm("La guía tiene ERRORES. ¿Guardar de todas formas? (queda registrado en la bitácora)")) {
          await confirmar(datos, true);
        }
      } else throw err;
    }
  }
}

// ---------- Acciones manuales ----------
const dlgMan = $("#dlg-manual");
$("#btn-manual").addEventListener("click", () => dlgMan.showModal());
dlgMan.addEventListener("click", async (e) => {
  const a = e.target.dataset.accion;
  if (!a) return;
  const v = (id) => $("#" + id).value.trim();
  try {
    let r;
    if (a === "entrega") {
      if (!confirm("¿Confirmas que los datos corresponden a lo acordado con el cliente?")) return;
      r = await post("api/entregas", { oc: v("ent-oc"), receptor: v("ent-receptor"),
        direccion: v("ent-direccion"), fecha: v("ent-fecha"), ventana: v("ent-ventana"), acordado_por: v("ent-por") });
    }
    if (a === "reprogramar")
      r = await post("api/reprogramaciones", {
        oc: v("rp-oc"),
        fecha_nueva: v("rp-fecha"),
        acordado_por: v("rp-por"),
        motivo: v("rp-motivo"),
      });
    if (a === "compra")
      r = await post("api/compras", {
        proveedor: v("cp-prov"),
        producto: v("cp-prod").split(" — ")[0],
        cantidad: v("cp-cant"),
        fecha_prometida: v("cp-fecha"),
      });
    if (a === "recepcion") r = await post("api/compras/recepcion", { id_compra: v("rc-id"), fecha: v("rc-fecha") });
    if (a === "simular") r = await post("api/simulador_ventas", { oc: v("sv-oc"), fecha_nueva: v("sv-fecha") });
    burbuja("sistema", "✔ " + esc(r.mensaje));
    dlgMan.close();
  } catch (err) {
    alert(err.message);
  }
});

// ---------- Estado inicial ----------
(async () => {
  try {
    const s = await api("api/estado");
    $("#estado").textContent = `${s.hoy}${s.fecha_simulada ? " · Ensayo" : ""} · ${s.pedidos} pedidos`;
    burbuja(
      "bot",
      "Consulta una OC, el stock de un producto o la agenda de entregas."
    );
  } catch {
    $("#estado").textContent = "Sin conexión con el servidor";
    burbuja("sistema", "⚠ No hay conexión con el backend.");
  }
  mostrarVista();
})();

async function mostrarVista() {
  const enlaces = Array.from(document.querySelectorAll("[data-vista]"));
  const activo = enlaces.find(enlace => enlace.hash === location.hash) || enlaces[0];
  const vista = activo.dataset.vista;
  const asistente = vista === "asistente";
  for (const enlace of enlaces) {
    if (enlace === activo) enlace.setAttribute("aria-current", "page");
    else enlace.removeAttribute("aria-current");
  }
  $("#titulo-vista").textContent = activo.textContent;
  $("#vista-chat").hidden = !asistente;
  panel.hidden = asistente;
  $("#tags").hidden = asistente;
  destino = asistente ? chat : panel;
  for (const boton of document.querySelectorAll("[data-area]")) {
    boton.hidden = !boton.dataset.area.split(" ").includes(vista);
  }
  panel.replaceChildren();
  const oc = new URLSearchParams(location.search).get("oc");
  if (vista === "pedidos" && oc) {
    const espera = burbujaEscribiendo("Consultando pedido");
    try {
      const ficha = await api("api/tag/pedido?oc=" + encodeURIComponent(oc));
      if (espera.isConnected) panel.innerHTML = renderResp(ficha);
    } catch (err) {
      if (espera.isConnected) panel.textContent = err.message;
    }
  } else if (!asistente) {
    $("#tags [data-tag]:not([hidden])")?.click();
  }
}

window.addEventListener("hashchange", mostrarVista);
