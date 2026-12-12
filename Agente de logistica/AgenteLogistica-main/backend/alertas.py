"""Generación de alertas (entrega y bajo stock). Reglas fijas, sin IA.

Cada alerta se registra UNA sola vez por cambio de nivel.
"""
import json
from datetime import date

from . import datos, reglas, whatsapp
from .basedatos import anotar


def _ultimas(conn):
    filas = conn.execute(
        "SELECT DISTINCT ON (tipo, referencia) * FROM alertas ORDER BY tipo, referencia, id DESC"
    ).fetchall()
    return {(r["tipo"], r["referencia"]): r for r in filas}


def _alertas_actuales(conn, hoy: date):
    actuales = {}
    for p in datos.cargar_pedidos(conn, hoy):
        if p["nivel"]:
            actuales[("entrega", p["id_orden"])] = (
                p["nivel"],
                f"{p['nivel'].upper()} · OC {p['id_orden']} · {p['cliente_nombre']} · "
                f"entrega {reglas.f(p['fecha_vigente'])} · {p['estado']}",
            )
    for r in datos.cargar_inventario(conn):
        if r["estado"] in ("SIN STOCK", "REPONER"):
            extra = " · SIN ALTERNO (exclusivo)" if r["exclusivo"] else ""
            nivel = r["estado"] + (" - EXCLUSIVO" if r["exclusivo"] else "")
            actuales[("stock", f"{r['id_producto']}|{r['descripcion']}")] = (
                nivel,
                f"{r['estado']} · {r['id_producto']} {r['descripcion']} · "
                f"stock {float(r['stock_actual']):g} / mín {float(r['stock_minimo'] or 0):g}{extra}",
            )
    return actuales


def revisar(conn, hoy: date, notificar: bool = True) -> dict:
    """Compara el estado actual con la última alerta de cada referencia y registra solo los cambios."""
    ultimas = _ultimas(conn)
    actuales = _alertas_actuales(conn, hoy)
    nuevas = []
    for (tipo, ref), (nivel, msg) in actuales.items():
        u = ultimas.get((tipo, ref))
        if u and u["estado"] == "activa" and u["nivel"] == nivel:
            continue
        conn.execute(
            "INSERT INTO alertas (tipo, referencia, nivel, mensaje) VALUES (%s,%s,%s,%s)",
            (tipo, ref, nivel, msg),
        )
        nuevas.append({"tipo": tipo, "referencia": ref, "nivel": nivel, "mensaje": msg})
    for k, u in ultimas.items():
        if u["estado"] == "activa" and k not in actuales:
            conn.execute(
                "INSERT INTO alertas (tipo, referencia, nivel, mensaje, estado) VALUES (%s,%s,'OK',%s,'resuelta')",
                (k[0], k[1], "Resuelta"),
            )
    riesgos = emitir_riesgos(conn, hoy)

    envio, texto = None, None
    if nuevas and notificar:
        lineas = [n["mensaje"] for n in nuevas]
        texto = f"SEGCAL Logística · {reglas.f(hoy)} · {len(nuevas)} alerta(s) nueva(s)\n" + "\n".join(lineas[:12])
        if len(lineas) > 12:
            texto += f"\n… y {len(lineas) - 12} más (ver el chat)"
        envio = whatsapp.enviar(conn, texto)
        conn.execute("UPDATE alertas SET enviada_en = now() WHERE enviada_en IS NULL AND estado = 'activa'")
    anotar(conn, "revisar_alertas", f"nuevas={len(nuevas)} riesgos={riesgos}")
    return {"nuevas": nuevas, "envio": envio, "texto": texto, "eventos_riesgo": riesgos}


def cancelar_alertas_pedido(conn, id_orden: str):
    """Al reprogramar/modificar: se cierran las alertas pendientes del pedido (se recalculan luego)."""
    u = _ultimas(conn).get(("entrega", id_orden))
    if u and u["estado"] == "activa":
        conn.execute(
            "INSERT INTO alertas (tipo, referencia, nivel, mensaje, estado) VALUES ('entrega',%s,'OK','Cancelada por cambio','resuelta')",
            (id_orden,),
        )


def emitir_riesgos(conn, hoy: date) -> int:
    """Genera el evento `entrega_en_riesgo` (Logística -> Ventas) una vez por pedido y fecha vigente."""
    from . import herramientas  # evita import circular

    n = 0
    pedidos = datos.cargar_pedidos(conn, hoy)
    inv = datos.cargar_inventario(conn)
    for p in pedidos:
        if p["estado"] == reglas.ESTADO_COMPLETO:
            continue
        riesgos = herramientas.calcular_riesgo(pedidos, inv, p, hoy)
        malos = [r for r in riesgos if r["resultado"] == "Ya no llega a tiempo"]
        if not malos:
            continue
        id_evento = f"riesgo-{p['id_orden']}-{p['fecha_vigente'].isoformat()}"
        mas_temprana = max(r["llegada"] for r in malos)
        contenido = {
            "id_orden": p["id_orden"],
            "motivo": "faltante de stock o plazo del proveedor que no llega",
            "articulos": [f"{r['id_producto']} {r['descripcion']}" for r in malos],
            "fecha_mas_temprana_posible": mas_temprana.isoformat(),
        }
        cur = conn.execute(
            """INSERT INTO eventos (id_evento, tipo, origen, destino, contenido, estado)
               VALUES (%s,'entrega_en_riesgo','logistica','ventas',%s::jsonb,'pendiente')
               ON CONFLICT (id_evento) DO NOTHING""",
            (id_evento, json.dumps(contenido)),
        )
        n += cur.rowcount
    return n
