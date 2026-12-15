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
  const trs = t.filas.map((f, i) => `<tr>${f.map((v) => `<td>${esc(v ?? "—")}</td>`).join("")}${
    t.acciones ? `<td>${acciones(t.acciones[i])}</td>` : ""}</tr>`).join("");
  return `<div class="tabla-ancha">${t.titulo ? `<div style="padding:8px 11px 0"><b>${esc(t.titulo)}</b></div>` : ""}<table><thead><tr>${ths}${t.acciones ? "<th>Acciones</th>" : ""}</tr></thead><tbody>${trs}</tbody></table></div>`;
}

function acciones(lista = []) {
  return lista.map((a) => ["pdf", "excel"].includes(a.op)
    ? `<a class="desc" href="api/despacho/guia/${encodeURIComponent(a.guia)}/${a.op}">${esc(a.texto)}</a>`
    : `<button type="button" class="secundario-verde" data-op="${esc(a.op)}" data-oc="${esc(a.oc)}"
               data-guia="${esc(a.guia)}" data-compra="${esc(a.compra)}">${esc(a.texto)}</button>`).join(" ");
}

function renderResp(r) {
  let h = `<h4>${esc(r.titulo)}</h4>`;
  if (r.resumen) {
    h += `<div class="kv">${Object.entries(r.resumen).map(([k, v]) => `<b>${esc(k)}</b><span>${esc(v)}</span>`).join("")}</div>`;
  }
  if (r.acciones?.length) h += `<div class="acciones">${acciones(r.acciones)}</div>`;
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
    historial = historial.slice(-10);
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
      $("#titulo-pedir").textContent = pide === "oc" ? "Consultar pedido" : "Consultar producto";
      $("#lbl-pedir").textContent = pide === "oc" ? "Folio del pedido (ej. PED-0001) u OC vinculada" : "Producto (ID o descripción)";
      $("#valor-pedir").value = "";
      dlgPedir.returnValue = "";
      dlgPedir.showModal();
      const ok = await new Promise((res) =>
        dlgPedir.addEventListener("close", () => res(dlgPedir.returnValue === "ok"), { once: true })
      );
      q = $("#valor-pedir").value.trim();
      if (!ok || !q) return;
      if (pide === "producto") q = q.split(" — ")[0] === q ? q : q.split(" — ")[1] || q;
    }

    const contenedor = destino;
    if (contenedor === panel) panel.replaceChildren();
    const espera = burbujaEscribiendo("Consultando información");
    try {
      const url =
        `api/tag/${tag}` +
        (pide === "oc" ? `?oc=${encodeURIComponent(q)}` : pide === "producto" ? `?producto=${encodeURIComponent(q)}` : "");
      const data = await api(url);
      if (espera.isConnected) {
        if (contenedor === panel) panel.innerHTML = renderResp(data);
        else {
          const resultado = document.createElement("div");
          resultado.className = "burbuja bot";
          resultado.innerHTML = renderResp(data);
          espera.replaceWith(resultado);
          contenedor.scrollTop = contenedor.scrollHeight;
        }
      }
    } catch (err) {
      if (espera.isConnected) {
        espera.textContent = err.message;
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
        descripcion: v("cp-prod").split(" — ").slice(1).join(" — "),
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
    destino = chat;
    burbuja(
      "bot",
      "Consulta un pedido, el stock de un producto o la agenda de entregas."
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
  destino = asistente ? chat : panel;
  for (const boton of document.querySelectorAll("[data-area]")) {
    boton.hidden = !boton.dataset.area.split(" ").includes(vista);
  }
  panel.replaceChildren();
  const parametros = new URLSearchParams(location.search);
  const oc = parametros.get("pedido") || parametros.get("oc");
  if (vista === "pedidos" && oc) {
    const espera = burbujaEscribiendo("Consultando pedido");
    try {
      const ficha = await api("api/tag/pedido?oc=" + encodeURIComponent(oc));
      if (espera.isConnected) panel.innerHTML = renderResp(ficha);
    } catch (err) {
      if (espera.isConnected) panel.textContent = err.message;
    }
  } else if (!asistente) {
    $("#tags [data-tag]:not([data-pide]):not([hidden])")?.click();
  }
}

window.addEventListener("hashchange", mostrarVista);

const dialogoOperacion = $("#dlg-operacion");
const formularioOperacion = $("#form-operacion");
$("#cerrar-operacion").onclick = () => dialogoOperacion.close();

async function resultadoOperacion(contenedor, tag, aviso) {
  const respuesta = await api(tag);
  const html = `<p role="status">${esc(aviso)}</p>` + renderResp(respuesta);
  if (contenedor === panel) panel.innerHTML = html;
  else {
    const tarjeta = document.createElement("div");
    tarjeta.className = "burbuja bot";
    tarjeta.innerHTML = html;
    chat.append(tarjeta);
    chat.scrollTop = chat.scrollHeight;
  }
}

function abrirOperacion(titulo, html, nombreBoton, guardar, actualizar) {
  $("#titulo-operacion").textContent = titulo;
  $("#campos-operacion").innerHTML = html;
  const error = $("#error-operacion");
  const boton = $("#guardar-operacion");
  boton.textContent = nombreBoton;
  boton.hidden = !guardar;
  boton.disabled = false;
  error.textContent = "";
  formularioOperacion.onsubmit = async (e) => {
    e.preventDefault();
    if (!guardar || boton.disabled) return;
    boton.disabled = true;
    try {
      const r = await guardar(new FormData(formularioOperacion));
      dialogoOperacion.close();
      try { await actualizar(r.mensaje); }
      catch { alert(r.mensaje); }
    } catch (e) {
      error.textContent = e.message;
    } finally {
      boton.disabled = false;
    }
  };
  dialogoOperacion.showModal();
}

async function formularioGuia(oc, actualizar) {
  const d = await api("api/despacho/formulario?oc=" + encodeURIComponent(oc));
  const campo = (clave, etiqueta, atributos = "", solo = "") =>
    `<label data-solo="${solo}">${etiqueta}<input name="${clave}" value="${esc(d[clave])}" ${atributos}></label>`;
  abrirOperacion("Generar guía del pedido " + oc, `
    <p>OC vinculada ${esc(d.oc_ref)}</p>
    <div class="rejilla">
      ${campo("id_guia", "Folio (opcional para crear un folio interno)", 'maxlength="60"')}
      ${campo("fecha_traslado", "Fecha prevista de traslado", 'type="date" required')}
      ${campo("cliente_nombre", "Cliente", "required")}
      ${campo("cliente_ruc", "RUC del cliente", 'inputmode="numeric" maxlength="11" required')}
      ${campo("motivo", "Motivo de traslado", "required")}
      <label>Modalidad<select name="modalidad"><option>Privado</option><option>Público</option></select></label>
      ${campo("punto_partida", "Dirección de partida", "required")}
      ${campo("ubigeo_partida", "Ubigeo de partida", 'inputmode="numeric" maxlength="6" required')}
      ${campo("punto_llegada", "Dirección de llegada", "required")}
      ${campo("ubigeo_llegada", "Ubigeo de llegada", 'inputmode="numeric" maxlength="6" required')}
      ${campo("peso_bruto", "Peso bruto en kg", 'type="number" min="0.01" step="any" required')}
      ${campo("placa", "Placa", "required", "Privado")}
      ${campo("conductor", "Conductor", "required", "Privado")}
      ${campo("conductor_dni", "DNI del conductor", 'inputmode="numeric" maxlength="8" required', "Privado")}
      ${campo("licencia", "Licencia de conducir", "required", "Privado")}
      ${campo("transportista_ruc", "RUC del transportista", 'inputmode="numeric" maxlength="11" required', "Público")}
      ${campo("transportista_nombre", "Transportista", "required", "Público")}
    </div>
    <div class="tabla-ancha"><table><thead><tr><th>Producto</th><th>Saldo</th><th>Cantidad a enviar</th></tr></thead><tbody>
    ${d.items.map(i => `<tr><th scope="row">${esc(i.id_producto)} · ${esc(i.descripcion)}</th><td>${esc(i.saldo)}</td>
      <td><input type="number" name="linea-${i.linea}" min="0" max="${esc(i.saldo)}" step="any" value="${esc(i.saldo)}" required
             aria-label="Cantidad de ${esc(i.descripcion)}"></td></tr>`).join("")}
    </tbody></table></div><p>La guía de prueba queda pendiente hasta confirmar la salida.</p>`,
    "Guardar guía", (datos) => {
      const cantidades = {};
      const guia = { oc, cantidades };
      for (const [k, valor] of datos) {
        if (k.startsWith("linea-")) cantidades[k.slice(6)] = valor;
        else guia[k] = valor;
      }
      return post("api/despacho/guia", guia);
    }, actualizar);
  const modalidad = formularioOperacion.elements.modalidad;
  const cambiar = () => formularioOperacion.querySelectorAll("[data-solo]:not([data-solo=''])").forEach((campo) => {
    campo.hidden = campo.dataset.solo !== modalidad.value;
    campo.querySelector("input").disabled = campo.hidden;
  });
  modalidad.addEventListener("change", cambiar);
  cambiar();
}

async function formularioFaltantes(oc, actualizar) {
  const d = await api("api/compras/faltantes?oc=" + encodeURIComponent(oc));
  const info = tabla({ columnas: ["Producto", "Saldo", "Disponible", "Comprado en tránsito", "Falta comprar"],
    filas: d.items.map(i => [i.descripcion, i.saldo, i.disponible, i.en_transito, i.faltante]) });
  const elegibles = d.items.filter(i => i.faltante > 0 && i.proveedores.length);
  if (!elegibles.length) {
    const aviso = d.items.some(i => i.faltante > 0) ? "Hay faltantes sin proveedor asociado en el catálogo." : "El stock y las compras en tránsito cubren el saldo.";
    abrirOperacion("Abastecer pedido " + oc, info + `<p>${aviso}</p>`, "", null);
    return;
  }
  const referencia = crypto.randomUUID();
  abrirOperacion("Abastecer pedido " + oc, info + `
    <div class="rejilla">
      <label>Variante<select name="variante">${elegibles.map((i, n) => `<option value="${n}">${esc(i.id_producto)} · ${esc(i.descripcion)}</option>`).join("")}</select></label>
      <label>Proveedor<select name="proveedor"></select></label>
      <label>Cantidad<input type="number" name="cantidad" min="0.00000001" step="any" required></label>
      <label>Fecha prometida<input type="date" name="fecha_prometida" required></label>
    </div>`, "Registrar compra", (datos) => {
    const variante = elegibles[Number(datos.get("variante"))];
    return post("api/compras", { oc, referencia_operacion: referencia, producto: variante.id_producto,
      descripcion: variante.descripcion, proveedor: datos.get("proveedor"), cantidad: datos.get("cantidad"),
      fecha_prometida: datos.get("fecha_prometida") });
  }, actualizar);
  const { variante, proveedor, cantidad, fecha_prometida: plazo } = formularioOperacion.elements;
  const cambiarPlazo = () => { plazo.value = elegibles[Number(variante.value)].proveedores.find(p => p.ruc === proveedor.value).llegada; };
  const cambiarVariante = () => {
    const item = elegibles[Number(variante.value)];
    proveedor.innerHTML = item.proveedores.map(p =>
      `<option value="${esc(p.ruc)}">${esc(p.nombre)} · ${esc(p.rol)} · ${p.plazo_dias} días</option>`).join("");
    cantidad.max = cantidad.value = item.faltante;
    cambiarPlazo();
  };
  variante.addEventListener("change", cambiarVariante);
  proveedor.addEventListener("change", cambiarPlazo);
  cambiarVariante();
}

$("#contenido").addEventListener("click", async (e) => {
  const boton = e.target.closest("button[data-op]");
  if (!boton || boton.disabled) return;
  const { op, oc, guia, compra } = boton.dataset;
  const contenedor = boton.closest("#chat") ? chat : panel;
  const tag = oc ? "api/tag/pedido?oc=" + encodeURIComponent(oc) : "api/tag/transito";
  const actualizar = (texto) => resultadoOperacion(contenedor, tag, texto);
  boton.disabled = true;
  try {
    if (op === "generar") await formularioGuia(oc, actualizar);
    if (op === "faltantes") await formularioFaltantes(oc, actualizar);
    if (op === "despachado" || op === "recepcion") {
      const salida = op === "despachado";
      const hoy = esc((await api("api/estado")).fecha_real);
      abrirOperacion(salida ? "Confirmar salida del pedido " + oc : "Recibir compra " + compra,
        (salida ? `<p>Guía ${esc(guia)}</p>` : "") +
        `<label>Fecha efectiva<input type="date" name="fecha" value="${hoy}" max="${hoy}" required></label>`,
        salida ? "Confirmar despacho" : "Confirmar recepción", (datos) => salida
          ? post("api/despacho/despachado", { oc, id_guia: guia, fecha: datos.get("fecha") })
          : post("api/compras/recepcion", { id_compra: compra, fecha: datos.get("fecha") }), actualizar);
    }
    if (["despachar", "quitar", "anular"].includes(op)) {
      if (op === "anular" && !confirm("¿Anular la guía pendiente " + guia + "?")) return;
      const r = await post("api/despacho/" + op, { oc, id_guia: guia });
      await actualizar(r.mensaje);
    }
  } catch (err) {
    alert(err.message);
  } finally {
    boton.disabled = false;
  }
});
