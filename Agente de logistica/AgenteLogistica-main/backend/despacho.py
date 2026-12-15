"""Despacho manual: «despachar» -> generar guía de remisión -> «despachado». Toda escritura queda en bitácora."""
import json
import re

from . import alertas, config, datos, documentos, reglas
from .abastecimiento import descontar_stock
from .basedatos import anotar

CAMPOS_TRASLADO = [
    ("motivo", "Motivo de traslado"), ("modalidad", "Modalidad de transporte"), ("peso_bruto", "Peso bruto (kg)"),
    ("punto_partida", "Punto de partida"), ("ubigeo_partida", "Ubigeo de partida"),
    ("punto_llegada", "Punto de llegada"), ("ubigeo_llegada", "Ubigeo de llegada"),
    ("conductor_dni", "DNI del conductor"), ("licencia", "Licencia de conducir"),
    ("transportista_ruc", "RUC del transportista"), ("transportista_nombre", "Transportista"),
]


def _pedido(conn, oc: str) -> dict:
    id_orden = datos.resolver_orden(conn, str(oc or "")[:80])
    if not id_orden:
        raise ValueError(f"No se encontró un pedido con la referencia «{oc}».")
    # Bloquea el pedido hasta terminar: evita dos guías por un doble clic.
    conn.execute("SELECT 1 FROM pedidos WHERE id_orden=%s FOR UPDATE", (id_orden,))
    return next(p for p in datos.cargar_pedidos(conn, config.hoy()) if p["id_orden"] == id_orden)


def _habilitado_sin_guia(conn, oc: str) -> dict:
    p = _pedido(conn, oc)
    datos.exigir_pedido_para_despacho(p)
    if p["guia_pendiente"]:
        raise ValueError(f"El pedido ya tiene la guía {p['guia_pendiente']['id_guia']} generada.")
    if not p["por_despachar"]:
        raise ValueError("Primero marca el pedido para despacho.")
    return p


def estado(conn, oc: str) -> dict:
    p = _pedido(conn, oc)
    borrador = p["guia_pendiente"]
    return {"orden": p["id_orden"], "por_despachar": p["por_despachar"],
            "guia_pendiente": borrador["id_guia"] if borrador else None,
            "guias_despachadas": [g["id_guia"] for g in p["guias"]], "saldo": p["saldo_total"]}


def marcar_despachar(conn, oc: str) -> dict:
    p = _pedido(conn, oc)
    datos.exigir_pedido_para_despacho(p)
    folio = datos.folio_pedido(p) or p["id_orden"]
    if p["saldo_total"] <= 0:
        raise ValueError(f"El pedido {folio} no tiene saldo por despachar.")
    if p["por_despachar"]:
        return {"mensaje": f"El pedido {folio} ya está preparado para despacho."}
    conn.execute("UPDATE pedidos SET por_despachar=TRUE WHERE id_orden=%s", (p["id_orden"],))
    anotar(conn, "despachar", p["id_orden"])
    return {"mensaje": f"Pedido {folio} ({p['cliente_nombre']}) habilitado para generar su guía de remisión. "
                       "Ve a «Generar guías de remisión»."}


def quitar_despachar(conn, oc: str) -> dict:
    p = _habilitado_sin_guia(conn, oc)
    conn.execute("UPDATE pedidos SET por_despachar=FALSE WHERE id_orden=%s", (p["id_orden"],))
    anotar(conn, "quitar_despachar", p["id_orden"])
    return {"mensaje": f"El pedido {datos.folio_pedido(p) or p['id_orden']} se retiró de la cola de despacho."}


def formulario(conn, oc: str) -> dict:
    """Datos precargados para el formulario de la guía."""
    p = _habilitado_sin_guia(conn, oc)

    def ultimo(donde="", args=()):
        fila = conn.execute(
            f"""SELECT g.traslado FROM guias g JOIN pedidos p USING (id_orden)
                WHERE g.despachada AND g.traslado ? 'punto_partida' {donde} ORDER BY g.fecha_traslado DESC, g.id_guia DESC LIMIT 1""",
            args).fetchone()
        return fila["traslado"] if fila else {}

    partida, llegada = ultimo(), ultimo("AND p.cliente_ruc=%s", (p["cliente_ruc"],))
    return {
        "id_orden": p["id_orden"], "id_guia": "", "fecha_traslado": config.hoy().isoformat(),
        "pedido_comercial": datos.folio_pedido(p), "oc_ref": datos.oc_vinculada(p),
        "cliente_nombre": p["cliente_nombre"] or "", "cliente_ruc": p["cliente_ruc"] or "",
        "motivo": "Venta", "modalidad": "Privado",
        "punto_partida": partida.get("punto_partida", ""), "ubigeo_partida": partida.get("ubigeo_partida", ""),
        "punto_llegada": (p.get("datos_entrega") or {}).get("direccion") or llegada.get("punto_llegada", ""), "ubigeo_llegada": llegada.get("ubigeo_llegada", ""),
        "items": [{"linea": i, "id_producto": s["id_producto"], "descripcion": s["descripcion"], "saldo": s["saldo"]}
                  for i, s in enumerate(p["saldo"]) if s["saldo"] > 0],
    }


def guardar_guia(conn, d: dict) -> dict:
    p = _habilitado_sin_guia(conn, d.get("oc", ""))
    errores = reglas.validar_traslado(d)
    cantidades, items = d.get("cantidades"), []
    if not isinstance(cantidades, dict) or set(cantidades) - {str(i) for i in range(len(p["saldo"]))}:
        raise ValueError("Revisa las líneas a despachar.")
    fecha = reglas.a_fecha(d.get("fecha_traslado"))
    if p["fecha_orden"] and fecha and fecha < p["fecha_orden"]:
        errores.append("La fecha de traslado es anterior a la orden.")
    if p["cliente_ruc"] and str(d.get("cliente_ruc") or "").strip() != p["cliente_ruc"]:
        errores.append("El RUC de la guía debe coincidir con el del pedido.")
    for i, s in enumerate(p["saldo"]):
        try:
            valor = cantidades.get(str(i))
            cant = -1 if isinstance(valor, bool) else float(valor or 0)
        except (TypeError, ValueError):
            cant = -1
        if not 0 <= cant <= s["saldo"] + 1e-9:
            errores.append(f"{s['id_producto']} {s['descripcion']}: la cantidad debe estar entre 0 y {s['saldo']:g}.")
        elif cant > 0:
            items.append((s["id_producto"], s["descripcion"], cant, s.get("unidad")))
    if not items:
        errores.append("Indica al menos una cantidad a enviar.")
    if errores:
        raise ValueError(" ".join(errores))

    id_guia = str(d.get("id_guia") or "").strip().upper()
    if id_guia and not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,59}", id_guia):
        raise ValueError("Usa un folio con letras, números o guiones.")
    if id_guia.startswith("INT-"):
        raise ValueError("El prefijo INT- está reservado para borradores.")
    if not id_guia:                       # sin número oficial: correlativo interno
        num = 1
        while documentos.folio_usado(conn, f"INT-{p['id_orden']}-{num}"):
            num += 1
        id_guia = f"INT-{p['id_orden']}-{num}"
    # Serializa también el folio cuando dos OCs intentan asignarlo a la vez.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"guia:{id_guia}",))
    if documentos.folio_usado(conn, id_guia):
        raise ValueError(f"El folio {id_guia} ya se utilizó.")

    privado = d["modalidad"] == "Privado"
    ocultos = ("transportista_ruc", "transportista_nombre") if privado else ("conductor_dni", "licencia")
    traslado = {k: str(d.get(k) or "").strip() for k, _ in CAMPOS_TRASLADO if k not in ocultos}
    conn.execute(
        """INSERT INTO guias (id_guia, id_orden, fecha_traslado, cliente_ruc, cliente_nombre, placa, conductor, despachada, traslado)
           VALUES (%s,%s,%s,%s,%s,%s,%s,FALSE,%s::jsonb)""",
        (id_guia, p["id_orden"], fecha, str(d["cliente_ruc"]).strip(), str(d["cliente_nombre"]).strip(),
         str(d.get("placa") or "").strip().upper() if privado else "",
         str(d.get("conductor") or "").strip() if privado else "",
         json.dumps(traslado, ensure_ascii=False)),
    )
    for item in items:
        conn.execute("INSERT INTO guia_items (id_guia, id_producto, descripcion, cantidad, unidad) VALUES (%s,%s,%s,%s,%s)",
                     (id_guia, *item))
    anotar(conn, "generar_guia", f"{id_guia} -> {p['id_orden']} · {len(items)} artículos")
    return {"id_guia": id_guia, "mensaje": f"Guía {id_guia} generada para el pedido {datos.folio_pedido(p) or p['id_orden']}. "
                                           "Cuando salga la mercadería, márcala como «despachado»."}


def anular_guia(conn, oc: str, id_guia) -> dict:
    p = _pedido(conn, oc)
    g = p["guia_pendiente"]
    if not g:
        raise ValueError("No hay una guía sin despachar que anular.")
    if g["id_guia"] != id_guia:
        raise ValueError("La guía pendiente cambió. Vuelve a consultar el pedido antes de anular.")
    conn.execute("INSERT INTO guias_anuladas (id_guia,id_orden) VALUES (%s,%s)", (id_guia, p["id_orden"]))
    conn.execute("DELETE FROM guias WHERE id_guia=%s", (g["id_guia"],))
    anotar(conn, "anular_guia", f"{g['id_guia']} -> {p['id_orden']}")
    return {"mensaje": f"Guía {g['id_guia']} anulada. El pedido sigue en la cola de despacho."}


def marcar_despachado(conn, oc: str, fecha=None, id_guia=None) -> dict:
    p = _pedido(conn, oc)
    if id_guia and any(g["id_guia"] == id_guia for g in p["guias"]):
        return {"id_guia": id_guia, "mensaje": f"La salida de la guía {id_guia} ya está registrada."}
    datos.exigir_pedido_para_despacho(p)
    g = p["guia_pendiente"]
    if not g:
        raise ValueError("El pedido requiere una guía de remisión antes de confirmar la salida.")
    if id_guia != g["id_guia"]:
        raise ValueError("La guía pendiente cambió. Vuelve a consultar el pedido antes de confirmar.")
    hoy_real = config.ahora().date()
    salida = reglas.a_fecha(fecha) if fecha else hoy_real
    if not salida or salida > hoy_real:
        raise ValueError("La fecha de salida no puede ser inválida ni futura.")
    if p["fecha_orden"] and salida < p["fecha_orden"]:
        raise ValueError("La fecha de salida es anterior a la orden.")
    # Revisa saldo y existencia de cada variante en la misma transacción.
    saldo = {(s["id_producto"], s["descripcion"], s.get("unidad")): 0.0 for s in p["saldo"]}
    for s in p["saldo"]:
        saldo[(s["id_producto"], s["descripcion"], s.get("unidad"))] += s["saldo"]
    for it in g["items"]:
        clave = (it["id_producto"], it["descripcion"], it["unidad"])
        saldo[clave] = saldo.get(clave, 0.0) - float(it["cantidad"])
        if saldo[clave] < -1e-9:
            raise ValueError(f"La guía {g['id_guia']} supera el saldo. Anúlala y vuelve a generarla.")
    descontar_stock(conn, g["items"])
    conn.execute("UPDATE guias SET despachada=TRUE, fecha_traslado=%s WHERE id_guia=%s", (salida, g["id_guia"]))
    conn.execute("UPDATE pedidos SET por_despachar=FALSE WHERE id_orden=%s", (p["id_orden"],))
    anotar(conn, "despachado", f"{p['id_orden']} · guía {g['id_guia']} · salida {reglas.f(salida)}")
    nuevo = documentos.emitir_despachado(conn, p["id_orden"], g["id_guia"], salida)
    if nuevo["saldo_total"] <= 0:
        alertas.cancelar_alertas_pedido(conn, p["id_orden"])
    extra = "" if nuevo["saldo_total"] <= 0 else f" Quedan {nuevo['saldo_total']:g} und: vuelve a marcar «despachar» cuando toque."
    return {"id_guia": g["id_guia"], "mensaje": f"Pedido {datos.folio_pedido(p) or p['id_orden']} despachado ({nuevo['estado']}).{extra}"}


def datos_guia(conn, id_guia: str) -> dict:
    g = conn.execute("""
        SELECT g.*,p.trazabilidad_comercial FROM guias g JOIN pedidos p USING (id_orden)
        WHERE g.id_guia=%s
    """, (id_guia,)).fetchone()
    if not g:
        raise ValueError("La guía no existe.")
    items = conn.execute("SELECT * FROM guia_items WHERE id_guia=%s ORDER BY id", (id_guia,)).fetchall()
    return {**g, "items": items, "pedido_comercial": datos.folio_pedido(g), "oc_ref": datos.oc_vinculada(g),
            "datos_traslado": [(nombre, g["traslado"][k]) for k, nombre in CAMPOS_TRASLADO if g["traslado"].get(k)]}
