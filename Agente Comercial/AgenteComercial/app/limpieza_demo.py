"""Migración única para quitar ejemplos transaccionales de las cuentas demo."""
from datetime import datetime

from .bitacora import registrar
from .db import transaccion

VERSION_LIMPIEZA = "2026_12_fase5_limpieza_ejemplos"
VERSION_LIMPIEZA_SELECTOR = "2026_12_fase5_limpieza_chat_selector"


def aplicar_limpieza_ejemplos(conn, ahora=None):
    """Retira historial de prueba asociado a clientes sintéticos, una sola vez por base."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    aplicado = conn.execute("SELECT 1 FROM migraciones_aplicadas WHERE version=?", (VERSION_LIMPIEZA,)).fetchone()
    if aplicado:
        return {"aplicada": False, "motivo": "YA_APLICADA"}

    with transaccion(conn):
        # Revisa el marcador dentro de la transacción por si otra instancia arrancó a la vez.
        if conn.execute("SELECT 1 FROM migraciones_aplicadas WHERE version=?", (VERSION_LIMPIEZA,)).fetchone():
            return {"aplicada": False, "motivo": "YA_APLICADA"}
        clientes = [r["id"] for r in conn.execute("SELECT id FROM clientes WHERE sintetico=1").fetchall()]
        marcadores = {}

        def borrar(tabla, columna, ids):
            if not ids:
                marcadores[tabla] = 0
                return
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(f"DELETE FROM {tabla} WHERE {columna} IN ({placeholders})", ids)
            marcadores[tabla] = cur.rowcount

        cotizaciones = ([r["id"] for r in conn.execute(
            f"SELECT id FROM cotizaciones WHERE cliente_id IN ({','.join('?' for _ in clientes)})", clientes).fetchall()]
            if clientes else [])
        pedidos = ([r["id"] for r in conn.execute(
            f"SELECT id FROM pedidos WHERE cliente_id IN ({','.join('?' for _ in clientes)})", clientes).fetchall()]
            if clientes else [])

        # Las órdenes aceptadas reservaron unidades en stock.separado. Al retirar
        # solo las órdenes sintéticas, se liberan esas reservas sin tocar el stock físico.
        reservas = []
        if clientes:
            placeholders = ",".join("?" for _ in clientes)
            reservas = conn.execute(
                "SELECT pi.producto_id, SUM(pi.separado) cantidad FROM pedido_items pi "
                "JOIN pedidos p ON p.id=pi.pedido_id "
                f"WHERE p.cliente_id IN ({placeholders}) GROUP BY pi.producto_id", clientes
            ).fetchall()
        for r in reservas:
            conn.execute("UPDATE stock SET separado=MAX(0,separado-?) WHERE producto_id=?",
                         (r["cantidad"] or 0, r["producto_id"]))
        marcadores["reservas_stock_liberadas"] = sum(r["cantidad"] or 0 for r in reservas)

        if clientes:
            borrador = ",".join("?" for _ in clientes)
            cur = conn.execute(
                f"DELETE FROM escalamientos WHERE cliente_id IN ({borrador})", clientes)
            marcadores["escalamientos"] = cur.rowcount
            for tabla in ("notificaciones", "notificaciones_internas", "mensajes_chat",
                          "mensajes_chat_asesor", "mensajes_cliente_asesor", "chat_estado",
                          "asesor_chat_estado"):
                borrar(tabla, "cliente_id", clientes)
        else:
            marcadores["escalamientos"] = 0

        borrar("pedido_items", "pedido_id", pedidos)
        borrar("pedidos", "id", pedidos)
        borrar("cotizacion_items", "cotizacion_id", cotizaciones)
        borrar("cotizaciones", "id", cotizaciones)
        cur = conn.execute("DELETE FROM senales_agentes WHERE fuente='LOCAL_SINTETICO'")
        marcadores["senales_sinteticas"] = cur.rowcount

        # El historial de bitácora se conserva; el registro de migración documenta la depuración aplicada.
        detalle = {"clientes_sinteticos": len(clientes), "cotizaciones": len(cotizaciones),
                   "pedidos": len(pedidos), "filas_retiradas": marcadores}
        fecha = ahora.isoformat(timespec="seconds")
        conn.execute("INSERT INTO migraciones_aplicadas(version,aplicado_en) VALUES (?,?)",
                     (VERSION_LIMPIEZA, fecha))
        registrar(conn, "sistema", "LIMPIEZA_EJEMPLOS_DEMO", "base_local", "OK", detalle, ahora)
    return {"aplicada": True, **detalle, "aplicado_en": fecha}


def aplicar_limpieza_chat_selector(conn, ahora=None):
    """Limpia una vez las conversaciones demo del selector general del asesor."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    aplicado = conn.execute("SELECT 1 FROM migraciones_aplicadas WHERE version=?",
                            (VERSION_LIMPIEZA_SELECTOR,)).fetchone()
    if aplicado:
        return {"aplicada": False, "motivo": "YA_APLICADA"}
    with transaccion(conn):
        if conn.execute("SELECT 1 FROM migraciones_aplicadas WHERE version=?",
                        (VERSION_LIMPIEZA_SELECTOR,)).fetchone():
            return {"aplicada": False, "motivo": "YA_APLICADA"}
        mensajes = conn.execute("DELETE FROM mensajes_chat_asesor_selector").rowcount
        estados = conn.execute("DELETE FROM asesor_chat_selector_estado").rowcount
        fecha = ahora.isoformat(timespec="seconds")
        conn.execute("INSERT INTO migraciones_aplicadas(version,aplicado_en) VALUES (?,?)",
                     (VERSION_LIMPIEZA_SELECTOR, fecha))
        registrar(conn, "sistema", "LIMPIEZA_CHAT_SELECTOR_DEMO", "chat_asesor", "OK",
                  {"mensajes": mensajes, "estados": estados}, ahora)
    return {"aplicada": True, "mensajes": mensajes, "estados": estados, "aplicado_en": fecha}
