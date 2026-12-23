"""Compras vinculadas a faltantes y movimientos del inventario de Logística."""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from . import config, datos, reglas
from .basedatos import anotar


def _clave(fila):
    return fila["id_producto"], fila["descripcion"]


def descontar_stock(conn, items):
    cantidades = {}
    for item in items:
        clave = _clave(item)
        cantidades[clave] = cantidades.get(clave, Decimal(0)) + item["cantidad"]
    for clave, cantidad in sorted(cantidades.items()):
        actualizado = conn.execute("""
            UPDATE inventario SET stock_actual=stock_actual-%s
            WHERE id_producto=%s AND descripcion=%s AND stock_actual >= %s
        """, (cantidad, *clave, cantidad))
        if not actualizado.rowcount:
            raise ValueError(f"Stock insuficiente para {clave[0]} {clave[1]}. Registra la recepción antes de confirmar la salida.")


def faltantes_pedido(conn, oc):
    id_orden = datos.resolver_orden(conn, oc)
    if not id_orden:
        raise ValueError("No se encontró la OC.")
    hoy = config.hoy()
    pedidos = datos.cargar_pedidos(conn, hoy)
    inv = datos.cargar_inventario(conn)
    pedido = next(p for p in pedidos if p["id_orden"] == id_orden)

    def prioridad(p):
        return p["fecha_vigente"] is None, p["fecha_vigente"], p["id_orden"]

    anteriores = [p for p in pedidos if prioridad(p) < prioridad(pedido)]
    comprometido = datos.comprometido(anteriores, inv)
    transito = {_clave(r): float(r["cantidad"]) for r in conn.execute("""
        SELECT id_producto,descripcion,SUM(cantidad) AS cantidad FROM compras_proveedor
        WHERE id_orden=%s AND fecha_recepcion IS NULL GROUP BY id_producto,descripcion
    """, (id_orden,))}
    saldos = {}
    for linea in pedido["saldo"]:
        clave = _clave(linea)
        saldos[clave] = saldos.get(clave, 0.0) + linea["saldo"]
    lineas = []
    for clave, saldo in saldos.items():
        if saldo <= 0:
            continue
        fila, _ = reglas.emparejar(*clave, inv)
        variante = _clave(fila) if fila else clave
        disponible = max(0, float(fila["stock_actual"]) - comprometido.get(variante, 0)) if fila else 0
        pendiente = transito.get(variante, 0)
        falta = round(max(0, saldo - disponible - pendiente), 8)
        proveedores = [{**p, "llegada": (hoy + timedelta(days=p["plazo_dias"])).isoformat()}
                       for p in (fila["proveedores"] if fila else [])]
        lineas.append({"id_producto": variante[0], "descripcion": variante[1], "saldo": saldo,
                       "disponible": disponible, "en_transito": pendiente, "faltante": falta,
                       "proveedores": proveedores})
    return {"id_orden": id_orden, "items": lineas}


def registrar_compra(conn, datos_compra):
    try:
        cantidad = Decimal(str(datos_compra.get("cantidad") or "0"))
        if not cantidad.is_finite() or not 0 < cantidad < 10**10:
            raise InvalidOperation
    except InvalidOperation as exc:
        raise ValueError("Ingresa una cantidad de compra positiva.") from exc

    referencia = str(datos_compra.get("referencia_operacion") or "")
    if referencia:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", referencia):
            raise ValueError("Referencia de operación inválida.")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"compra:{referencia}",))
        previa = conn.execute("SELECT id_compra FROM compras_proveedor WHERE referencia_operacion=%s", (referencia,)).fetchone()
        if previa:
            return {"id_compra": previa["id_compra"], "mensaje": f"Compra {previa['id_compra']} ya registrada."}

    oc = str(datos_compra.get("oc") or "").strip()
    orden = datos.resolver_orden(conn, oc) if oc else None
    if oc and not orden:
        raise ValueError("No se encontró la OC.")
    if orden:
        conn.execute("SELECT 1 FROM pedidos WHERE id_orden=%s FOR UPDATE", (orden,))
    producto = str(datos_compra.get("producto") or "").strip()
    descripcion = str(datos_compra.get("descripcion") or "").strip()
    inv = datos.cargar_inventario(conn)
    hallados = ([r for r in inv if _clave(r) == (producto, descripcion)] if descripcion
                else datos.buscar_inventario(inv, producto, 5))
    if len(hallados) != 1:
        raise ValueError("Selecciona una variante exacta del inventario.")
    variante = _clave(hallados[0])
    conn.execute("SELECT 1 FROM inventario WHERE id_producto=%s AND descripcion=%s FOR UPDATE", variante)

    proveedor = str(datos_compra.get("proveedor") or "").strip()
    if not proveedor:
        raise ValueError("Selecciona un proveedor.")
    proveedores = conn.execute("SELECT * FROM proveedores WHERE ruc=%s OR lower(nombre)=lower(%s) LIMIT 2",
                              (proveedor, proveedor)).fetchall()
    if not orden and not proveedores:
        proveedores = conn.execute("SELECT * FROM proveedores WHERE strpos(lower(nombre),lower(%s)) > 0 LIMIT 2",
                                  (proveedor,)).fetchall()
    if len(proveedores) != 1:
        raise ValueError("Precisa el proveedor con su RUC o su nombre exacto.")
    proveedor = proveedores[0]
    if orden:
        faltantes = faltantes_pedido(conn, orden)["items"]
        linea = next((r for r in faltantes if _clave(r) == variante), None)
        if not linea or cantidad > Decimal(str(linea["faltante"])):
            raise ValueError("La cantidad supera el faltante de la OC que aún no está cubierto.")
        if proveedor["ruc"] not in {p["ruc"] for p in linea["proveedores"]}:
            raise ValueError("Ese proveedor no está vinculado a esta variante.")
    hoy = config.hoy()
    fecha_compra = reglas.a_fecha(datos_compra["fecha_compra"]) if datos_compra.get("fecha_compra") else hoy
    prometida = reglas.a_fecha(datos_compra.get("fecha_prometida"))
    if orden and fecha_compra:
        fecha_oc = conn.execute("SELECT fecha_orden FROM pedidos WHERE id_orden=%s", (orden,)).fetchone()["fecha_orden"]
        if fecha_oc and fecha_compra < fecha_oc:
            raise ValueError("La compra vinculada no puede ser anterior a la OC.")
    if not fecha_compra or not prometida or fecha_compra > hoy or prometida < fecha_compra:
        raise ValueError("Revisa la fecha de compra y la fecha de entrega prometida.")
    fila = conn.execute("""
        INSERT INTO compras_proveedor(fecha_compra,ruc_proveedor,id_producto,descripcion,
                                       cantidad,fecha_prometida,id_orden,referencia_operacion)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id_compra
    """, (fecha_compra, proveedor["ruc"], *variante, cantidad, prometida, orden, referencia or None)).fetchone()
    numero = fila["id_compra"]
    anotar(conn, "registrar_compra", f"Compra {numero} · {proveedor['nombre']} · {variante[0]} x{cantidad} · OC {orden or 'sin vínculo'}")
    return {"id_compra": numero, "mensaje": f"Compra {numero} registrada a {proveedor['nombre']}. Prometida para {reglas.f(prometida)}."}


def recibir_compra(conn, referencia, fecha):
    if not re.fullmatch(r"[0-9]{1,9}", str(referencia)) or not fecha or fecha > config.ahora().date():
        raise ValueError("Revisa el número de compra y la fecha de recepción.")
    fila = conn.execute("SELECT * FROM compras_proveedor WHERE id_compra=%s FOR UPDATE", (int(referencia),)).fetchone()
    if not fila:
        raise ValueError("Compra no encontrada.")
    if fila["fecha_recepcion"]:
        return {"mensaje": f"Compra {referencia} ya recibida. El stock ya está actualizado."}
    if fecha < fila["fecha_compra"]:
        raise ValueError("La recepción no puede ser anterior a la compra.")
    actualizado = conn.execute("""
        UPDATE inventario SET stock_actual=stock_actual+%s WHERE id_producto=%s AND descripcion=%s
    """, (fila["cantidad"], *_clave(fila)))
    if not actualizado.rowcount:
        raise ValueError("La variante de la compra no está en el inventario.")
    conn.execute("UPDATE compras_proveedor SET fecha_recepcion=%s WHERE id_compra=%s", (fecha, fila["id_compra"]))
    anotar(conn, "recepcion_compra", f"Compra {referencia} · {fila['cantidad']} unidades recibidas")
    return {"mensaje": f"Compra {referencia} recibida. Stock incrementado en {fila['cantidad']:g}."}
