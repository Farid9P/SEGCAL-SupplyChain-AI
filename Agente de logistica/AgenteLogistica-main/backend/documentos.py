"""PDF leído -> tabla revisada -> guardado en la base (solo con confirmación)."""
import json
import re

from . import config, datos, reglas
from .basedatos import anotar


# ------------------------------------------------------------ normalización
def normalizar_oc(raw: dict) -> dict:
    fecha_orden = reglas.a_fecha(raw.get("fecha_orden") or None)
    fecha_entrega = reglas.a_fecha(raw.get("fecha_entrega") or None)
    dud = ["cliente_nombre" if c == "nombre_cliente" else c for c in raw.get("campos_dudosos", [])]
    id_orden = ""
    num = "".join(ch for ch in str(raw.get("numero_oc", "")) if ch.isdigit())
    if num and fecha_orden:
        id_orden = reglas.construir_id_orden(num, fecha_orden.year)   # lo calcula el CÓDIGO, no la IA
    else:
        dud.append("id_orden")
    items = [{
        "id_producto": i["id_producto"], "cantidad": i["cantidad"], "unidad": i["unidad"],
        "descripcion": i["descripcion"], "precio": i["precio_unitario"],
        "dudosos": ["precio" if c == "precio_unitario" else c for c in i.get("campos_dudosos", [])],
    } for i in raw.get("items", [])]
    return {
        "tipo": "oc",
        "proveedor_nombre": raw.get("proveedor_nombre", ""),
        "proveedor_ruc": raw.get("proveedor_ruc", ""),
        "precios_sin_igv": raw.get("precios_sin_igv"),
        "totales_impresos": {"subtotal": raw.get("subtotal_impreso", 0), "igv": raw.get("igv_impreso", 0),
                             "total": raw.get("total_impreso", 0)},
        "avisos": verificar_totales(items, raw),
        "id_orden": id_orden,
        "cliente_ruc": raw.get("cliente_ruc", ""),
        "cliente_nombre": raw.get("nombre_cliente", ""),
        "fecha_orden": fecha_orden.isoformat() if fecha_orden else "",
        "fecha_entrega": fecha_entrega.isoformat() if fecha_entrega else "",
        "dudosos": dud,
        "items": items,
    }


def verificar_totales(items, raw) -> list:
    """Compara el cálculo del sistema con los totales impresos en la OC (la IA no calcula)."""
    sub = round(sum(round(float(i["cantidad"]) * float(i["precio"] or 0), 2) for i in items), 2)
    igv = round(sub * 0.18, 2)
    calc = {"subtotal": sub, "igv": igv, "total": round(sub + igv, 2)}
    impreso = {"subtotal": raw.get("subtotal_impreso", 0), "igv": raw.get("igv_impreso", 0), "total": raw.get("total_impreso", 0)}
    if not any(impreso.values()):
        return ["La OC no trae totales impresos legibles: no se pudo verificar el cálculo."]
    difs = [f"{k.upper()}: calculado {calc[k]:,.2f} vs impreso {float(impreso[k]):,.2f}"
            for k in calc if impreso[k] and abs(calc[k] - float(impreso[k])) > 0.05]
    if difs and raw.get("precios_sin_igv") is False:
        difs.append("Los precios de la OC parecen venir CON IGV: revisa antes de guardar.")
    return (["Los totales calculados NO coinciden con los impresos en la OC → " + "; ".join(difs)] if difs else [])


def normalizar_guia(raw: dict) -> dict:
    dud = ["cliente_nombre" if c == "nombre_cliente" else c for c in raw.get("campos_dudosos", [])]
    nums = reglas.numeros_oc(raw.get("observaciones", ""))
    emision = reglas.a_fecha(raw.get("fecha_emision") or None) or reglas.a_fecha(raw.get("fecha_traslado") or None)
    id_orden = ""
    if len(nums) == 1 and emision:
        id_orden = reglas.construir_id_orden(nums[0], emision.year)   # «OC 2393» -> 2026-002393
    else:   # sin OC, con más de una, o sin fecha: se deja a revisión (amarillo)
        if nums and emision:
            id_orden = ", ".join(reglas.construir_id_orden(n, emision.year) for n in nums)
        dud.append("id_orden")
    ft = reglas.a_fecha(raw.get("fecha_traslado") or None)
    return {
        "tipo": "guia",
        "id_guia": raw.get("id_guia", ""),
        "id_orden": id_orden,
        "observaciones": raw.get("observaciones", ""),
        "remitente_nombre": raw.get("remitente_nombre", ""),
        "remitente_ruc": raw.get("remitente_ruc", ""),
        "cliente_ruc": raw.get("cliente_ruc", ""),
        "cliente_nombre": raw.get("nombre_cliente", ""),
        "fecha_traslado": ft.isoformat() if ft else "",
        "placa": raw.get("placa", ""),
        "conductor": raw.get("conductor", ""),
        "dudosos": dud,
        "items": [{
            "id_producto": i["id_producto"], "cantidad": i["cantidad"], "unidad": i["unidad"],
            "descripcion": i["descripcion"], "dudosos": i.get("campos_dudosos", []),
        } for i in raw.get("items", [])],
    }


# --------------------------------------------------------------- revisión
def revisar_guia(conn, d: dict) -> list:
    pedidos = datos.cargar_pedidos(conn, config.hoy())
    oc = next((p for p in pedidos if p["id_orden"] == d.get("id_orden")), None)
    existentes = {r["id_guia"] for r in conn.execute("SELECT id_guia FROM guias").fetchall()}
    guia = {**d, "fecha_traslado": reglas.a_fecha(d.get("fecha_traslado"))}
    return reglas.revisar_guia(guia, oc, existentes)


def _validar_basico(d: dict, campos):
    if not isinstance(d, dict):
        raise ValueError("El documento debe ser un objeto.")
    faltan = [c for c in campos if not d.get(c)]
    if faltan:
        raise ValueError("Faltan datos obligatorios: " + ", ".join(faltan))
    if not isinstance(d.get("items"), list) or not d["items"]:
        raise ValueError("El documento no tiene artículos.")
    if not re.fullmatch(r"\d{4}-\d{6}", str(d.get("id_orden") or "")):
        raise ValueError("La OC debe usar el formato AAAA-NNNNNN.")
    try:
        if any(not isinstance(item["id_producto"], str) or not item["id_producto"].strip()
               or not isinstance(item["descripcion"], str) or not item["descripcion"].strip()
               or isinstance(item["cantidad"], bool) or not 0 < float(item["cantidad"]) < 10**10
               for item in d["items"]):
            raise ValueError
    except (KeyError, ValueError, TypeError, OverflowError):
        raise ValueError("Cada artículo requiere código, descripción y cantidad positiva.") from None


def _fecha_documento(d, campo):
    valor = str(d.get(campo) or "")
    fecha = reglas.a_fecha(valor) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor) else None
    if not fecha:
        raise ValueError(f"Revisa {campo}: debe ser una fecha válida (AAAA-MM-DD).")
    return fecha


def folio_usado(conn, folio):
    return conn.execute("""
        SELECT 1 FROM guias WHERE id_guia=%s UNION ALL SELECT 1 FROM guias_anuladas WHERE id_guia=%s
    """, (folio, folio)).fetchone() is not None


# --------------------------------------------------------------- guardado
def guardar_oc(conn, d: dict) -> dict:
    _validar_basico(d, ["id_orden", "fecha_entrega"])
    orden = conn.execute(
        "INSERT INTO pedidos (id_orden, cliente_ruc, cliente_nombre, fecha_orden, fecha_entrega_original) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (id_orden) DO NOTHING",
        (d["id_orden"], d.get("cliente_ruc"), d.get("cliente_nombre"),
         _fecha_documento(d, "fecha_orden") if d.get("fecha_orden") else None, _fecha_documento(d, "fecha_entrega")),
    )
    if not orden.rowcount:
        raise ValueError(f"La OC {d['id_orden']} ya está cargada.")
    for i in d["items"]:
        conn.execute(
            "INSERT INTO pedido_items (id_orden, id_producto, descripcion, cantidad, unidad, precio) VALUES (%s,%s,%s,%s,%s,%s)",
            (d["id_orden"], i["id_producto"], i["descripcion"], i["cantidad"], i.get("unidad"), i.get("precio")),
        )
    anotar(conn, "guardar_oc", f"{d['id_orden']} · {len(d['items'])} artículos")
    return {"mensaje": f"OC {d['id_orden']} guardada con {len(d['items'])} artículos."}


def guardar_guia(conn, d: dict, forzar: bool = False) -> dict:
    _validar_basico(d, ["id_guia", "id_orden", "fecha_traslado"])
    fecha_traslado = _fecha_documento(d, "fecha_traslado")
    # Serializa la revisión del saldo para guías simultáneas de una misma OC.
    pedido = conn.execute("SELECT id_orden,trazabilidad_comercial FROM pedidos WHERE id_orden=%s FOR UPDATE",
                          (d["id_orden"],)).fetchone()
    if pedido:
        datos.exigir_pedido_para_despacho(pedido)
    if conn.execute("SELECT 1 FROM guias WHERE id_orden=%s AND NOT despachada", (d["id_orden"],)).fetchone():
        raise ValueError("El pedido ya tiene una guía pendiente. Confirma su salida o anúlala antes de importar otra.")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"guia:{d['id_guia']}",))
    if folio_usado(conn, d["id_guia"]):
        raise ValueError("No se puede guardar: el folio ya se utilizó.")
    obs = revisar_guia(conn, d)
    fatales = [o for o in obs if o["control"] in ("Guía duplicada", "Orden no encontrada")]
    if fatales:
        raise ValueError("No se puede guardar: " + "; ".join(o["control"] for o in fatales))
    errores = [o for o in obs if o["nivel"] == "Error"]
    if errores and not forzar:
        raise PermissionError(json.dumps(obs, ensure_ascii=False))
    guia = conn.execute(
        "INSERT INTO guias (id_guia, id_orden, fecha_traslado, cliente_ruc, cliente_nombre, placa, conductor, origen) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id_guia) DO NOTHING",
        (d["id_guia"], d["id_orden"], fecha_traslado, d.get("cliente_ruc"),
         d.get("cliente_nombre"), d.get("placa"), d.get("conductor"), d.get("origen", "pdf")),
    )
    if not guia.rowcount:
        raise ValueError("No se puede guardar: Guía duplicada.")
    for i in d["items"]:
        conn.execute(
            "INSERT INTO guia_items (id_guia, id_producto, descripcion, cantidad, unidad) VALUES (%s,%s,%s,%s,%s)",
            (d["id_guia"], i["id_producto"], i["descripcion"], i["cantidad"], i.get("unidad")),
        )
    anotar(conn, "guardar_guia", f"{d['id_guia']} -> {d['id_orden']} · {len(d['items'])} artículos · errores_aceptados={len(errores)}")

    conn.execute("UPDATE pedidos SET por_despachar=FALSE WHERE id_orden=%s", (d["id_orden"],))
    p = emitir_despachado(conn, d["id_orden"], d["id_guia"], fecha_traslado)
    return {"mensaje": f"Guía {d['id_guia']} guardada. Pedido {p['id_orden']}: {p['estado']}.", "observaciones": obs}


def emitir_despachado(conn, orden, guia, fecha):
    """Registra los dos destinatarios en la misma transacción que la salida."""
    p = next(x for x in datos.cargar_pedidos(conn, config.hoy()) if x["id_orden"] == orden)
    contenido = {
        "id_orden": orden, "id_guia": guia, "fecha_traslado": fecha.isoformat(),
        "completo": p["saldo_total"] <= 0,
        "saldo_pendiente": [{"id_producto": s["id_producto"], "descripcion": s["descripcion"], "saldo": s["saldo"]}
                            for s in p["saldo"] if s["saldo"] > 0],
    }
    if p.get("trazabilidad_comercial"):
        contenido["trazabilidad"] = p["trazabilidad_comercial"]
    for destino in ("ventas", "administracion"):
        conn.execute(
            """INSERT INTO eventos (id_evento, tipo, origen, destino, contenido, estado)
               VALUES (%s,'pedido_despachado','logistica',%s,%s::jsonb,'pendiente') ON CONFLICT DO NOTHING""",
            (f"despacho-{guia}-{destino}", destino, json.dumps(contenido)),
        )
    return p
