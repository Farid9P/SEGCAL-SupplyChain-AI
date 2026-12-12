"""Carga de datos desde PostgreSQL y cálculos que combinan varias tablas."""
from datetime import date, timedelta

from . import reglas
from .config import DIAS_AVISO


def _agrupar(filas, clave):
    out = {}
    for r in filas:
        out.setdefault(r[clave], []).append(r)
    return out


def cargar_pedidos(conn, hoy: date):
    """Todos los pedidos con guías, saldo, fecha vigente, estado y nivel de alerta."""
    pedidos = conn.execute("SELECT * FROM pedidos ORDER BY fecha_entrega_original, id_orden").fetchall()
    items = _agrupar(conn.execute("SELECT * FROM pedido_items ORDER BY id").fetchall(), "id_orden")
    guia_items = _agrupar(conn.execute("SELECT * FROM guia_items ORDER BY id").fetchall(), "id_guia")
    guias = conn.execute("SELECT * FROM guias ORDER BY fecha_traslado, id_guia").fetchall()
    repro = {
        r["id_orden"]: r
        for r in conn.execute(
            "SELECT DISTINCT ON (id_orden) * FROM reprogramaciones ORDER BY id_orden, id DESC"
        ).fetchall()
    }
    guias_por_orden = {}
    for g in guias:
        g["items"] = guia_items.get(g["id_guia"], [])
        guias_por_orden.setdefault(g["id_orden"], []).append(g)

    salida = []
    for p in pedidos:
        its = items.get(p["id_orden"], [])
        gs = guias_por_orden.get(p["id_orden"], [])
        saldo, _ = reglas.calcular_saldo(its, [i for g in gs for i in g["items"]])
        saldo_total = sum(x["saldo"] for x in saldo)
        vigente = repro[p["id_orden"]]["fecha_nueva"] if p["id_orden"] in repro else p["fecha_entrega_original"]
        estado = reglas.estado_pedido(hoy, vigente, len(gs), saldo_total)
        salida.append({
            **p,
            "items": its,
            "guias": gs,
            "saldo": saldo,
            "saldo_total": saldo_total,
            "fecha_vigente": vigente,
            "reprogramado": p["id_orden"] in repro,
            "estado": estado,
            "nivel": reglas.nivel_alerta(hoy, vigente, estado, DIAS_AVISO),
        })
    return salida


def cargar_inventario(conn):
    """Inventario con estado, proveedores (principal/alterno), exclusivo y en tránsito."""
    inv = conn.execute("SELECT * FROM inventario ORDER BY id_producto, descripcion").fetchall()
    prov = _agrupar(
        conn.execute(
            """SELECT pp.id_producto, pp.descripcion, pp.rol, p.ruc, p.nombre, p.plazo_dias
               FROM producto_proveedor pp JOIN proveedores p ON p.ruc = pp.ruc_proveedor
               ORDER BY pp.rol"""
        ).fetchall(),
        "id_producto",
    )
    transito = {}
    for c in conn.execute("SELECT * FROM compras_proveedor WHERE fecha_recepcion IS NULL").fetchall():
        k = (c["id_producto"], c["descripcion"])
        transito[k] = transito.get(k, 0.0) + float(c["cantidad"])
    for r in inv:
        k = (r["id_producto"], r["descripcion"])
        r["proveedores"] = [p for p in prov.get(r["id_producto"], []) if p["descripcion"] == r["descripcion"]]
        r["estado"] = reglas.estado_stock(r["stock_actual"], r["stock_minimo"])
        r["exclusivo"] = len(r["proveedores"]) == 1
        r["sin_proveedor"] = len(r["proveedores"]) == 0
        r["en_transito"] = transito.get(k, 0.0)
    return inv


def principal_y_alterno(r):
    pri = next((p for p in r["proveedores"] if p["rol"] == "principal"), None)
    alt = next((p for p in r["proveedores"] if p["rol"] == "alterno"), None)
    return pri, alt


def comprometido(pedidos, inv, excluir_orden=None, hasta_fecha=None):
    """Stock comprometido = saldo de pedidos abiertos, por artículo del inventario.

    excluir_orden / hasta_fecha: para evaluar un pedido solo contra los que tienen
    prioridad sobre él (fecha vigente igual o anterior).
    """
    comp = {}
    for p in pedidos:
        if p["estado"] == reglas.ESTADO_COMPLETO or p["id_orden"] == excluir_orden:
            continue
        if hasta_fecha is not None and (p["fecha_vigente"] is None or p["fecha_vigente"] > hasta_fecha):
            continue
        for s in p["saldo"]:
            if s["saldo"] <= 0:
                continue
            fila, _ = reglas.emparejar(s["id_producto"], s["descripcion"], inv)
            if fila is not None:
                k = (fila["id_producto"], fila["descripcion"])
                comp[k] = comp.get(k, 0.0) + s["saldo"]
    return comp


def resolver_orden(conn, texto: str):
    """Acepta '2393', 'OC 2393' o '2026-002393' y devuelve el id_orden (o None)."""
    texto = (texto or "").strip()
    if not texto:
        return None
    fila = conn.execute("SELECT id_orden FROM pedidos WHERE id_orden = %s", (texto,)).fetchone()
    if fila:
        return fila["id_orden"]
    num = reglas.numero_oc(texto) or "".join(ch for ch in texto if ch.isdigit())
    if not num:
        return None
    fila = conn.execute(
        "SELECT id_orden FROM pedidos WHERE id_orden LIKE %s ORDER BY id_orden DESC LIMIT 1",
        (f"%-{int(num):06d}",),
    ).fetchone()
    return fila["id_orden"] if fila else None


def buscar_inventario(inv, texto: str, limite=10):
    tokens = reglas.normalizar(texto).split()
    if not tokens:
        return []
    hallados = []
    for r in inv:
        base = reglas.normalizar(f"{r['id_producto']} {r['descripcion']}")
        if all(t in base for t in tokens):
            hallados.append(r)
    return hallados[:limite]
