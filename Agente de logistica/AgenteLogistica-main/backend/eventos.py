"""Eventos entre agentes (propuesta 5.6). Formato fijo + confirmación de recepción + sin duplicados."""
import json
import re

from . import alertas, datos, reglas
from .basedatos import anotar


def validar_trazabilidad(vinculo):
    if (not isinstance(vinculo, dict)
            or set(vinculo) != {"oc_ref", "pedido_comercial", "cotizacion", "version"}
            or not isinstance(vinculo["oc_ref"], str) or not 1 <= len(vinculo["oc_ref"].strip()) <= 40
            or not isinstance(vinculo["pedido_comercial"], str)
            or not re.fullmatch(r"PED-\d+", vinculo["pedido_comercial"])
            or not isinstance(vinculo["cotizacion"], str) or not vinculo["cotizacion"].strip()
            or type(vinculo["version"]) is not int or vinculo["version"] < 1):
        raise ValueError("Falta una referencia válida de OC, pedido comercial o versión de cotización.")


def registrar_reprogramacion(conn, id_orden, fecha_nueva, acordado_por, motivo, origen="manual", id_evento=None, fecha_acuerdo=None):
    """Guarda una reprogramación como registro nuevo (sin borrar nada) y cancela las alertas pendientes del pedido."""
    fecha = reglas.a_fecha(fecha_nueva)
    pedido = conn.execute("""
        SELECT trazabilidad_comercial,fecha_entrega_original FROM pedidos WHERE id_orden=%s FOR UPDATE
    """, (id_orden,)).fetchone()
    if origen == "manual" and pedido:
        ultima = conn.execute("""
            SELECT fecha_nueva FROM reprogramaciones WHERE id_orden=%s ORDER BY id DESC LIMIT 1
        """, (id_orden,)).fetchone()
        if fecha == (ultima["fecha_nueva"] if ultima else pedido["fecha_entrega_original"]):
            return
    registro = conn.execute(
        """INSERT INTO reprogramaciones (id_orden, fecha_nueva, acordado_por, fecha_acuerdo, motivo, origen, id_evento)
           VALUES (%s,%s,%s,COALESCE(%s, now()),%s,%s,%s) RETURNING id""",
        (id_orden, fecha, acordado_por, fecha_acuerdo, motivo, origen, id_evento),
    ).fetchone()
    if origen == "manual" and pedido and pedido["trazabilidad_comercial"]:
        contenido = {"id_orden": id_orden, "fecha_nueva": fecha.isoformat(), "motivo": motivo or "",
                     "trazabilidad": pedido["trazabilidad_comercial"]}
        conn.execute("""
            INSERT INTO eventos(id_evento,tipo,origen,destino,contenido)
            VALUES (%s,'pedido_reprogramado','logistica','ventas',%s::jsonb)
        """, (f"reprogramacion-{id_orden}-{registro['id']}-ventas", json.dumps(contenido, ensure_ascii=False)))
    alertas.cancelar_alertas_pedido(conn, id_orden)
    anotar(conn, "reprogramar", f"{id_orden} -> {reglas.f(fecha)} ({origen}) por {acordado_por}")


def procesar_evento(conn, ev: dict) -> dict:
    """Valida, aplica y registra un evento entrante. Devuelve {estado, mensaje}."""
    for campo in ("id_evento", "tipo", "origen", "contenido"):
        if not ev.get(campo):
            return {"estado": "rechazado", "mensaje": f"Falta el campo «{campo}»."}
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(ev["id_evento"]),))
    previo = conn.execute("SELECT estado FROM eventos WHERE id_evento=%s", (ev["id_evento"],)).fetchone()
    if previo:
        return {"estado": "duplicado", "mensaje": f"El evento ya fue recibido ({previo['estado']}). No se aplica otra vez."}

    c = ev["contenido"]
    estado, mensaje = "procesado", ""
    try:
        with conn.transaction():
            mensaje = aplicar_evento(conn, ev, c)
    except Exception as e:  # noqa: BLE001
        estado, mensaje = "rechazado", str(e)

    conn.execute(
        """INSERT INTO eventos (id_evento, tipo, origen, destino, contenido, estado, detalle)
           VALUES (%s,%s,%s,'logistica',%s::jsonb,%s,%s)""",
        (ev["id_evento"], ev["tipo"], ev["origen"], json.dumps(c), estado, mensaje),
    )
    anotar(conn, f"evento_{estado}", f"{ev['tipo']} {ev['id_evento']}: {mensaje}", usuario=ev["origen"])
    return {"estado": estado, "mensaje": mensaje}


def aplicar_evento(conn, ev, c):
    referencia = str(c.get("id_orden", ""))
    vinculo = c.get("trazabilidad")
    if ev["tipo"] == "pedido_modificado" and vinculo is not None:
        validar_trazabilidad(vinculo)
        if ev["origen"] != "comercial" or not re.fullmatch(r"\d{4}-\d{6}", referencia):
            raise ValueError("El vínculo requiere una orden exacta y origen Comercial.")
        alta = c.get("alta_comercial")
        if alta is not None:
            if not isinstance(alta, dict) or not isinstance(alta.get("entrega"), dict):
                raise ValueError("Faltan los datos de cabecera de la OC.")
            entrega = {k: str(alta["entrega"].get(k) or "").strip()[:250]
                       for k in ("receptor", "direccion", "fecha", "ventana")}
            fecha = reglas.a_fecha(entrega["fecha"] or None)
            fecha_orden = reglas.a_fecha(alta.get("fecha_orden"))
            if not fecha_orden or (entrega["fecha"] and not fecha):
                raise ValueError("Revisa las fechas de la OC y de la entrega.")
            conn.execute("""INSERT INTO pedidos (id_orden, cliente_ruc, cliente_nombre, fecha_orden,
                         fecha_entrega_original, datos_entrega)
                         VALUES (%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT (id_orden) DO NOTHING""",
                         (referencia, alta.get("cliente_ruc"), alta.get("cliente_nombre"), fecha_orden,
                          fecha, json.dumps(entrega)))
        fila = conn.execute("SELECT id_orden,trazabilidad_comercial,cliente_ruc FROM pedidos WHERE id_orden=%s FOR UPDATE",
                            (referencia,)).fetchone()
        id_orden = fila["id_orden"] if fila else None
        if fila and fila["trazabilidad_comercial"] is not None and fila["trazabilidad_comercial"] != vinculo:
            raise ValueError("La OC ya se vinculó a otro pedido o a otra versión de cotización.")
        if fila and alta is not None:
            if fila["cliente_ruc"] and alta.get("cliente_ruc") and fila["cliente_ruc"] != alta["cliente_ruc"]:
                raise ValueError("El identificador de OC ya se registró para otro cliente.")
            conn.execute("""UPDATE pedidos SET
                         fecha_entrega_original=COALESCE(fecha_entrega_original,%s),
                         datos_entrega=datos_entrega || %s::jsonb WHERE id_orden=%s""",
                         (fecha, json.dumps({k: v for k, v in entrega.items() if v}), id_orden))
    else:
        id_orden = datos.resolver_orden(conn, referencia)
    if not id_orden:
        raise ValueError(f"La orden «{c.get('id_orden')}» no existe.")
    if ev["tipo"] == "pedido_reprogramado":
        registrar_reprogramacion(conn, id_orden, c["fecha_nueva"], c.get("acordado_por"), c.get("motivo"),
                                 origen=f"agente de {ev['origen']}", id_evento=ev["id_evento"],
                                 fecha_acuerdo=c.get("fecha_acuerdo"))
        mensaje = f"{ev['origen'].capitalize()} reprogramó la OC {id_orden} al {reglas.f(reglas.a_fecha(c['fecha_nueva']))}. Agenda actualizada."
    elif ev["tipo"] == "pedido_modificado":
        nuevos = c.get("items") or []
        if not nuevos:
            raise ValueError("El evento no trae artículos.")
        actual = conn.execute("SELECT trazabilidad_comercial FROM pedidos WHERE id_orden=%s FOR UPDATE",
                              (id_orden,)).fetchone()
        if actual["trazabilidad_comercial"] is not None and actual["trazabilidad_comercial"] != vinculo:
            raise ValueError("El evento no coincide con la trazabilidad comercial registrada.")
        # Valida las líneas antes de reemplazar el detalle existente.
        lineas = [(id_orden, i["id_producto"], i["descripcion"], i["cantidad"], i.get("unidad"), i.get("precio"))
                  for i in nuevos]
        conn.execute("DELETE FROM pedido_items WHERE id_orden=%s", (id_orden,))
        for linea in lineas:
            conn.execute(
                "INSERT INTO pedido_items (id_orden, id_producto, descripcion, cantidad, unidad, precio) VALUES (%s,%s,%s,%s,%s,%s)",
                linea,
            )
        if vinculo is not None:
            conn.execute("UPDATE pedidos SET trazabilidad_comercial=%s::jsonb WHERE id_orden=%s",
                         (json.dumps(vinculo), id_orden))
        alertas.cancelar_alertas_pedido(conn, id_orden)
        anotar(conn, "pedido_modificado", f"{id_orden}: {len(nuevos)} artículos (origen {ev['origen']})")
        mensaje = f"{ev['origen'].capitalize()} modificó la OC {id_orden}. Saldo y alertas recalculados."
    else:
        raise ValueError(f"Tipo de evento no soportado: {ev['tipo']}")
    return mensaje
