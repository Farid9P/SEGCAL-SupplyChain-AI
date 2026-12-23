"use strict";

// Chat de Logística – llama al backend de la misma dirección (sin CORS).
const $ = (s) => document.querySelector(s);
const chat = $("#chat");
let historial = [];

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
  chat.appendChild(d);
  chat.scrollTop = chat.scrollHeight;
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
  chat.appendChild(d);
  chat.scrollTop = chat.scrollHeight;
  return d;
}

async function api(url, opciones) {
  const r = await fetch(url.replace(/^\//, ""), opciones);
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

function fechaInput(fecha) {
  const p = String(fecha || "").split("/");
  return p.length === 3 ? `${p[2]}-${p[1]}-${p[0]}` : "";
}

function burbujaPlan(data, oc) {
  const form = (data.tablas?.[0]?.filas || []).filter((f) => Number(f[7]) > 0).map((f, i) => `
    <div class="nota">
      <b>${esc(f[0])} ${esc(f[1])}</b>
      <label>Proveedor <input data-compra="proveedor-${i}" value="${esc(f[6])}"></label>
      <label>Fecha prometida <input type="date" data-compra="fecha-${i}" value="${fechaInput(f[8])}"></label>
      <label>Cantidad <input type="number" min="0.01" step="any" data-compra="cantidad-${i}" value="${esc(f[7])}"></label>
      <button type="button" class="chip" data-compra-enviar="${i}" data-id="${esc(f[0])}" data-desc="${esc(f[1])}">Registrar compra</button>
    </div>`).join("");
  const b = burbuja("bot", renderResp(data) + (data.tablas?.length ? `
    <div class="acciones-abast">${form || "<div class='nota'>No hay cantidad adicional sugerida para comprar.</div>"}
    <button type="button" class="chip" data-abast-aviso data-oc="${esc(oc)}">Avisar a Ventas</button></div>` : ""));

  b.querySelectorAll("[data-compra-enviar]").forEach((btn) => btn.addEventListener("click", async () => {
    const i = btn.dataset.compraEnviar;
    const proveedor = b.querySelector(`[data-compra="proveedor-${i}"]`).value.trim();
    const fecha = b.querySelector(`[data-compra="fecha-${i}"]`).value;
    const cantidad = b.querySelector(`[data-compra="cantidad-${i}"]`).value;
    if (!proveedor || !fecha || Number(cantidad) <= 0) {
      burbuja("sistema", "Completa proveedor, fecha prometida y una cantidad mayor que cero.");
      return;
    }
    btn.disabled = true;
    try {
      const r = await post("/api/compras", { oc, proveedor, id_producto: btn.dataset.id, descripcion: btn.dataset.desc, cantidad, fecha_prometida: fecha });
      burbuja("sistema", "✔ " + esc(r.mensaje));
      const actual = await api(`/api/tag/plan_abastecimiento?oc=${encodeURIComponent(oc)}`);
      burbujaPlan(actual, oc);
    } catch (err) {
      btn.disabled = false;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  }));

  b.querySelector("[data-abast-aviso]")?.addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    const espera = burbujaEscribiendo("Preparando aviso para Ventas");
    try {
      const r = await post("/api/abastecimiento/avisar_ventas", { oc: e.currentTarget.dataset.oc });
      espera.remove();
      if (r.estado === "sin_riesgo") {
        burbuja("bot", esc("Ningún artículo está en riesgo para la fecha vigente; no se generó aviso."));
        return;
      }
      const aviso = burbuja("bot", `<div class="nota"><b>${esc(r.mensaje)}</b><br>${esc(r.texto)}<br>Evento: ${esc(r.id_evento)}</div>
        <button type="button" class="chip" data-copiar-aviso>Copiar</button><span data-estado-copia></span>`);
      aviso.querySelector("[data-copiar-aviso]").addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(r.texto);
          aviso.querySelector("[data-estado-copia]").textContent = " Texto copiado.";
        } catch {
          aviso.querySelector("[data-estado-copia]").textContent = " No se pudo copiar; selecciona el texto visible.";
        }
      });
    } catch (err) {
      espera.remove();
      e.currentTarget.disabled = false;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });
}

let consultaFlota = null;
function actualizarFlota() {
  if (consultaFlota) return consultaFlota;
  consultaFlota = api("/api/flota").catch(() => ({ conectado: false, vehiculos: [], avisos: [] }))
    .then(({ conectado, vehiculos, avisos }) => {
      const libres = vehiculos.filter(v => v.disponible);
      const titulo = conectado ? "Vehículos disponibles · " + libres.length + " de " + vehiculos.length
        : "Sin conexión con Mantenimiento · Salidas bloqueadas";
      $("#flota").classList.toggle("riesgo", !libres.length || libres.length < vehiculos.length);
      $("#flota-estado").textContent = titulo + (avisos.length ? " · Último aviso " + avisos[0].placa + " · " + avisos[0].estado : "");
      $("#flota-fichas").innerHTML = vehiculos.map(v =>
        `<span class="${v.disponible ? "" : "riesgo"}">${esc(v.placa)} · ${esc(v.nombre)} · ${esc(v.estado)}${v.retorno_estimado ? " · Retorno estimado " + esc(v.retorno_estimado) : ""}</span>`).join("");
      $("#flota-avisos").innerHTML = avisos.map(a =>
        `<li class="${a.disponible ? "" : "riesgo"}">${esc(a.fecha)} · ${a.placa_anterior ? esc(a.placa_anterior) + " → " : ""}${esc(a.placa)} · ${esc(a.estado)}</li>`).join("") || "<li>Sin avisos registrados</li>";
      document.querySelectorAll("[data-despacho-placa]").forEach(select => {
        if (select.disabled) return;
        const previa = select.value;
        select.replaceChildren(new Option(libres.length ? "Elegir placa" : "Sin vehículos verificados", ""));
        libres.forEach(v => select.add(new Option(v.placa + " · " + v.nombre, v.placa)));
        if (libres.some(v => v.placa === previa)) select.value = previa;
        else if (previa) select.closest(".contenido").querySelector("[data-despacho-error]").textContent =
          conectado ? "La placa dejó de estar disponible. Selecciona otra o reprograma la entrega." : titulo;
      });
    }).finally(() => { consultaFlota = null; });
  return consultaFlota;
}
$("#flota-actualizar").addEventListener("click", actualizarFlota);
actualizarFlota();
setInterval(() => { if (!document.hidden) actualizarFlota(); }, 15000);

function burbujaDespacho(data) {
  const filas = (data.items || []).map((it, i) => `
    <tr data-despacho-item="${i}"><td>${esc(it.id_producto)}</td><td>${esc(it.descripcion)}</td>
      <td>${esc(it.saldo)}</td><td>${esc(it.disponible ?? 0)}</td>
      <td><input type="number" min="0" max="${Number(it.disponible) || 0}" step="any" value="${Number(it.cantidad_propuesta) || 0}" data-despacho-cantidad="${i}" aria-label="Cantidad a despachar"></td></tr>`).join("");
  const sinStock = (data.items || []).filter((it) => !Number(it.disponible)).map((it) => `<div class="nota">${esc(it.id_producto)} ${esc(it.descripcion)}: Sin stock: coordinar abastecimiento</div>`).join("");
  const b = burbuja("bot", `<h4>Registrar despacho · OC ${esc(data.oc)}</h4>
    <div class="tabla-ancha"><table><thead><tr><th>ID</th><th>Artículo</th><th>Saldo</th><th>Disponible</th><th>Cantidad a despachar</th></tr></thead><tbody>${filas}</tbody></table></div>
    ${sinStock}<div class="nota">Fecha de traslado, placa y conductor</div>
    <label>Fecha de traslado <input type="date" data-despacho-fecha></label>
    <label>Placa <select data-despacho-placa><option value="">Verificando flota…</option></select></label>
    <label>Conductor <input data-despacho-conductor maxlength="120"></label>
    <button type="button" class="chip" data-reprogramar>Reprogramar entrega</button>
    <button type="button" class="chip" data-despacho-confirmar>Confirmar despacho</button><div data-despacho-error class="nota"></div>`);

  actualizarFlota();
  b.querySelector("[data-reprogramar]").addEventListener("click", () => {
    $("#rp-oc").value = data.oc;
    $("#rp-fecha").value = "";
    $("#rp-motivo").value = "";
    dlgMan.showModal();
    $("#rp-fecha").focus();
  });
  b.querySelectorAll("[data-despacho-cantidad]").forEach((input) => input.addEventListener("input", () => {
    const max = Number(input.max) || 0;
    if (Number(input.value) > max) input.value = String(max);
    if (Number(input.value) < 0) input.value = "0";
  }));
  b.querySelector("[data-despacho-confirmar]").addEventListener("click", async (e) => {
    const boton = e.currentTarget;
    const items = (data.items || []).map((it, i) => ({ ...it, cantidad: Number(b.querySelector(`[data-despacho-cantidad="${i}"]`).value) })).filter((it) => it.cantidad > 0);
    if (!items.length) {
      b.querySelector("[data-despacho-error]").textContent = "Indica al menos una cantidad mayor que cero.";
      return;
    }
    boton.disabled = true;
    b.querySelector("[data-despacho-error]").textContent = "";
    try {
      const r = await post("/api/despachos/confirmar", {
        oc: data.oc, items,
        fecha_traslado: b.querySelector("[data-despacho-fecha]").value,
        placa: b.querySelector("[data-despacho-placa]").value.trim(),
        conductor: b.querySelector("[data-despacho-conductor]").value.trim(),
      });
      const saldo = (r.saldo || []).map((s) => [s.id_producto, s.descripcion, s.saldo]);
      const htmlSaldo = `<div class="tabla-ancha"><table><thead><tr><th>ID</th><th>Artículo</th><th>Saldo restante</th></tr></thead><tbody>${saldo.map((s) => `<tr>${s.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
      const bResultado = burbuja("bot", `<h4>Despacho confirmado</h4><p>Guía: <b>${esc(r.id_guia)}</b><br>Estado nuevo de la OC: <b>${esc(r.estado)}</b></p>${htmlSaldo}
        <p><a class="desc" href="api/despachos/${encodeURIComponent(r.id_guia)}/excel">⬇ Descargar guía (Excel)</a></p>
        ${r.saldo_pendiente ? `<div class="nota">Quedó saldo pendiente</div><button type="button" class="chip" data-ver-plan="${esc(data.oc)}">Ver plan de abastecimiento</button>` : ""}`);
      bResultado.querySelector("[data-ver-plan]")?.addEventListener("click", async (ev) => {
        ev.currentTarget.disabled = true;
        try { burbujaPlan(await api(`/api/tag/plan_abastecimiento?oc=${encodeURIComponent(data.oc)}`), data.oc); }
        catch (err) { ev.currentTarget.disabled = false; burbuja("sistema", "⚠ " + esc(err.message)); }
      });
      b.querySelectorAll("select, input, button").forEach(c => c.disabled = true);
      boton.textContent = "Despacho confirmado";
    } catch (err) {
      boton.disabled = false;
      actualizarFlota();
      b.querySelector("[data-despacho-error]").textContent = err.message;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });
}

// ---------- Render genérico de respuestas de herramientas ----------
function tabla(t) {
  const descargas = t.titulo === "Guías" && t.acciones;
  const detalle = t.titulo === "Pedidos" && Array.isArray(t.detalle) ? t.detalle : null;
  const ord = !!t.ordenable;
  const rangos = ord ? Object.fromEntries((t.orden_estados || []).map((e, i) => [e, i])) : {};
  const ths = t.columnas.map((c, j) => ord ? `<th class="ord" data-col="${j}" tabindex="0" role="button" title="Ordenar por ${esc(c)}">${esc(c)} <span class="flecha" aria-hidden="true"></span></th>` : `<th>${esc(c)}</th>`).join("");
  const trs = t.filas.map((f, i) => `<tr>${f.map((v, j) => `<td${ord && j === t.col_estado ? ` data-rango="${rangos[v] ?? 9}"` : ""}>${esc(v ?? "—")}</td>`).join("")}${descargas ? `<td>${(descargas[i] || []).filter(a => ["pdf", "excel"].includes(a.op)).map(a =>
    `<a class="desc" href="api/despachos/${encodeURIComponent(a.guia)}/${a.op}">${esc(a.texto)}</a>`).join(" ")}</td>` : ""}${detalle ? `<td><button type="button" class="chip" data-ver-detalle="${esc(detalle[i])}">Ver detalle</button></td>` : ""}</tr>`).join("");
  return `<div class="tabla-ancha${ord ? " tabla-ordenable" : ""}"${ord ? ` data-col-estado="${t.col_estado}"` : ""}>${t.titulo ? `<div style="padding:8px 11px 0"><b>${esc(t.titulo)}</b></div>` : ""}<table><thead><tr>${ths}${descargas ? "<th>Documentos</th>" : ""}${detalle ? "<th>Detalle</th>" : ""}</tr></thead><tbody>${trs}</tbody></table></div>`;
}

// «Ver detalle» en la lista de Pedidos: hace lo mismo que el atajo «Consultar pedido».
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-ver-detalle]");
  if (!btn) return;
  const ref = btn.dataset.verDetalle;
  burbuja("cliente", esc(`Consultar pedido: ${ref}`));
  const espera = burbujaEscribiendo("Consultando información");
  try {
    const data = await api(`/api/tag/pedido?oc=${encodeURIComponent(ref)}`);
    espera.remove();
    burbuja("bot", renderResp(data));
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  }
});

// Orden por columna en tablas ordenables (Stock). La columna Estado se ordena por gravedad: SIN STOCK, BAJO STOCK, STOCK.
function ordenarTabla(th) {
  const cont = th.closest(".tabla-ordenable");
  if (!cont) return;
  const j = Number(th.dataset.col);
  const esEstado = j === Number(cont.dataset.colEstado);
  const asc = th.dataset.dir !== "asc";
  cont.querySelectorAll("th.ord").forEach((x) => { x.dataset.dir = ""; x.querySelector(".flecha").textContent = ""; });
  th.dataset.dir = asc ? "asc" : "desc";
  th.querySelector(".flecha").textContent = asc ? "▲" : "▼";
  const tbody = cont.querySelector("tbody");
  const valor = (tr) => {
    const td = tr.children[j];
    if (esEstado) return Number(td.dataset.rango);
    const txt = td.textContent.trim();
    const num = Number(txt.replace(",", "."));
    return txt !== "" && txt !== "—" && !Number.isNaN(num) ? num : txt.toLowerCase();
  };
  const filas = [...tbody.rows].sort((a, b) => {
    const x = valor(a), y = valor(b);
    const r = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "es");
    return asc ? r : -r;
  });
  filas.forEach((tr) => tbody.appendChild(tr));
}
document.addEventListener("click", (e) => { const th = e.target.closest("th.ord"); if (th) ordenarTabla(th); });
document.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target.matches?.("th.ord")) { e.preventDefault(); ordenarTabla(e.target); } });

function renderResp(r) {
  let h = `<h4>${esc(r.titulo)}</h4>`;
  if (r.resumen) {
    h += `<div class="kv">${Object.entries(r.resumen).map(([k, v]) => `<b>${esc(k)}</b><span>${esc(v)}</span>`).join("")}</div>`;
  }
  (r.tablas || []).forEach((t) => (h += tabla(t)));
  if (r.descarga) h += `<p><a class="desc" href="api/contingencia/descargar">⬇ Descargar lista de contingencia (Excel)</a></p>`;
  if (r.nota) h += `<div class="nota">${esc(r.nota)}</div>`;
  return h;
}

// ---------- Chat con Gemini ----------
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
    const { respuesta, consulta } = await post("/api/chat", { mensaje: texto, historial });
    espera.remove();
    burbuja("bot", md(respuesta) + (consulta ? renderResp(consulta) : ""));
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
      $("#titulo-pedir").textContent = pide === "oc" ? (tag === "registrar_despacho" ? "Registrar despacho" : "Consultar orden de compra") : "Consultar producto";
      $("#lbl-pedir").textContent = pide === "oc" ? "OC o pedido comercial (ej. PED-0001)" : "Producto (ID o descripción)";
      $("#valor-pedir").value = "";
      dlgPedir.showModal();
      const ok = await new Promise((res) =>
        dlgPedir.addEventListener("close", () => res(dlgPedir.returnValue === "ok"), { once: true })
      );
      q = $("#valor-pedir").value.trim();
      if (!ok || !q) return;
      if (pide === "producto") q = q.split(" — ")[0] === q ? q : q.split(" — ")[1] || q;
    }

    burbuja("cliente", esc(b.textContent + (q ? `: ${q}` : "")));
    const espera = burbujaEscribiendo("Consultando información");
    try {
      const url =
        `/api/tag/${tag}` +
        (pide === "oc" ? `?oc=${encodeURIComponent(q)}` : pide === "producto" ? `?producto=${encodeURIComponent(q)}` : "");
      const data = tag === "registrar_despacho" ? await post("/api/despachos/preparar", { oc: q }) : await api(url);
      espera.remove();
      if (tag === "registrar_despacho") {
        burbujaDespacho(data);
      }
      else if (tag === "plan_abastecimiento") burbujaPlan(data, q);
      else burbuja("bot", renderResp(data));
    } catch (err) {
      espera.remove();
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  })
);

$("#valor-pedir").addEventListener("input", async (e) => {
  if (e.target.value.length < 2) return;
  try {
    const l = await api("/api/productos?q=" + encodeURIComponent(e.target.value));
    $("#lista-productos").innerHTML = l.map((x) => `<option value="${esc(x)}">`).join("");
  } catch {}
});

$("#btn-revisar").addEventListener("click", async () => {
  burbuja("cliente", "Revisar alertas ahora");
  const espera = burbujaEscribiendo("Verificando alertas");
  try {
    const r = await post("/api/alertas/revisar", {});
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
  if (!f) return burbuja("sistema", "Elige un archivo PDF.");

  burbuja("cliente", `Subir ${tipo === "oc" ? "OC" : "guía"}: ${esc(f.name)}`);
  const espera = burbujaEscribiendo("Leyendo el documento con Gemini");
  const fd = new FormData();
  fd.append("tipo", tipo);
  fd.append("archivo", f);

  try {
    const r = await api("/api/pdf/leer", { method: "POST", body: fd });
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

  const caja = burbuja(
    "bot",
    `<h4>${esOC ? "Orden de compra" : "Guía de remisión"} leída — revisa y corrige</h4>
    <div class="tabla-ancha"><table><thead><tr>${cab.map((c) => `<th>${c[1]}</th>`).join("")}</tr></thead><tbody><tr class="cab">${cab.map((c) => campo(d, c[0], d.dudosos)).join("")}</tr></tbody></table></div>
    <div class="tabla-ancha"><table><thead><tr>${colsIt.map((c) => `<th>${c.toUpperCase()}</th>`).join("")}</tr></thead>
      <tbody>${d.items.map((it) => `<tr class="it">${colsIt.map((c) => campo(it, c, it.dudosos)).join("")}</tr>`).join("")}</tbody></table></div>
    ${(d.avisos || []).map((a) => `<div class="obs-Error">⚠ ${esc(a)}</div>`).join("")}
    ${
      esOC
        ? `<div class="nota">Proveedor: ${esc(d.proveedor_nombre)} · RUC ${esc(d.proveedor_ruc)} · precios ${d.precios_sin_igv ? "sin" : "CON"} IGV</div>`
        : `<div class="nota">Remitente: ${esc(d.remitente_nombre)} · RUC ${esc(d.remitente_ruc)}</div>`
    }
    <div class="nota">Amarillo = campo dudoso. Nada se guarda hasta que confirmes.</div>
    <div class="obs"></div>
    <div class="acciones">
      <button type="button" class="primario" data-a="confirmar">Confirmar y guardar</button>
      <button type="button" class="secundario-verde" data-a="excel">Descargar Excel</button>
      ${esOC ? "" : '<button type="button" class="secundario-verde" data-a="revisar">Volver a revisar</button>'}
    </div>`
  );

  const leer = () => {
    const out = { ...d };
    caja.querySelectorAll("tr.cab input").forEach((i) => (out[i.dataset.k] = i.value.trim()));
    out.items = [...caja.querySelectorAll("tr.it")].map((tr, n) => {
      const it = { ...d.items[n] };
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
      if (a === "revisar") pintarObs((await post("/api/pdf/revisar", leer())).observaciones);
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
      const r = await post("/api/pdf/confirmar", { datos, forzar });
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
      r = await post("/api/despachos/entrega", {oc:v("ef-oc"), fecha:v("ef-fecha"),
        operador:v("ef-operador"), confirmar:$("#ef-confirmar").checked});
      $("#ef-confirmar").checked = false;
    }
    if (a === "reprogramar")
      r = await post("/api/reprogramaciones", {
        oc: v("rp-oc"),
        fecha_nueva: v("rp-fecha"),
        acordado_por: v("rp-por"),
        motivo: v("rp-motivo"),
      });
    if (a === "compra")
      r = await post("/api/compras", {
        proveedor: v("cp-prov"),
        producto: v("cp-prod").split(" — ")[0],
        cantidad: v("cp-cant"),
        fecha_prometida: v("cp-fecha"),
      });
    if (a === "recepcion") r = await post("/api/compras/recepcion", { id_compra: v("rc-id"), fecha: v("rc-fecha") });
    if (a === "simular") r = await post("/api/simulador_ventas", { oc: v("sv-oc"), fecha_nueva: v("sv-fecha") });
    burbuja("sistema", "✔ " + esc(r.mensaje));
    dlgMan.close();
  } catch (err) {
    alert(err.message);
  }
});

// ---------- Estado inicial ----------
(async () => {
  try {
    const s = await api("/api/estado");
    const pedido = new URLSearchParams(location.search).get("pedido");
    if (pedido) {
      try { burbuja("bot", renderResp(await api("/api/tag/pedido?oc=" + encodeURIComponent(pedido)))); }
      catch (error) { burbuja("sistema", esc(error.message)); }
    }
    $("#estado").innerHTML = `Hoy: <strong>${s.hoy}${s.fecha_simulada ? " (sim.)" : ""}</strong> · Pedidos: ${s.pedidos} · Productos: ${s.productos} · WA: ${s.whatsapp} · Chat: <span class="rol">${s.gemini ? "Gemini" : s.openai ? "OpenAI" : "reglas"}</span>`;
    burbuja(
      "bot",
      `Hola 👋 Soy el asistente de Logística de SEGCAL. Usa los botones rápidos o escríbeme tu consulta.<div class="nota">${
        s.pedidos === 0 ? "⚠ La base está vacía: carga los datos con el seed (ver LEEME). " : ""
      }Todo lo que guarde lo confirmas tú antes.</div>`
    );
  } catch {
    $("#estado").textContent = "Sin conexión con el servidor";
    burbuja("sistema", "⚠ No hay conexión con el backend.");
  }
})();
