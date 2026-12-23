"""Motor de reglas del Agente SIE de SEGCAL (proceso comercial).

PRINCIPIO: el modelo de lenguaje (OpenAI) solo conversa. Todo lo que importa
(precios, stock, vigencia, descuentos, estados, escalamientos) lo decide este
módulo, que es determinista y está probado.

El agente NUNCA: aprueba descuentos, concede crédito, promete fechas, acepta
una OC que no coincide con la cotización ni separa stock que no existe.
Esas decisiones las toma una persona (rol 'supervisor') desde el panel.

Convenciones:
  * Las funciones públicas abren su propia transacción y devuelven un dict
    con "ok" (bool) y, si procede, "estado" o "motivo" (códigos, no prosa).
  * `ahora` se inyecta para poder probar vigencias sin esperar días.
  * `cliente_id` SIEMPRE viene de la sesión autenticada, nunca del chat.
"""
import json
import math
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import config, correo_cotizaciones, notificaciones, notificaciones_internas
from .bitacora import registrar
from .db import transaccion

# Tipos de escalamiento y decisiones humanas permitidas para cada uno.
DECISIONES = {
    "DESCUENTO": ("APROBAR", "RECHAZAR"),
    "CREDITO": ("APROBAR", "RECHAZAR"),
    "FALTANTE": ("PROPONER_PARCIAL", "PROPONER_ESPERA", "RECHAZAR"),
    "CANTIDAD_INUSUAL": ("APROBAR", "RECHAZAR"),
    "FUERA_CATALOGO": ("ATENDER",),
    "PRECIO_PENDIENTE": ("ATENDER",),
    "FECHA_ENTREGA": ("ATENDER",),
    "OC_NO_COINCIDE": ("RECHAZAR",),
    "OTRO": ("ATENDER",),
}


# ---------------------------------------------------------------- utilidades
def m(valor):
    """Redondeo monetario a 2 decimales (mitad hacia arriba)."""
    return float(Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def precio_de_lista(costo):
    """DATO SEGCAL: precio = costo de compra + 15 %. Sin IGV."""
    return m(Decimal(str(costo)) * (Decimal(1) + Decimal(str(config.MARGEN))))


def _ahora(ahora):
    return ahora or datetime.now().replace(microsecond=0)


def generar_oc_ref(conn, ahora=None):
    """Número de OC asignado por el sistema, con el formato AAAA-NNNNNN que Logística y Finanzas reconocen.

    Correlativo global (no por cliente) para que el enlace pedido <-> orden sea único."""
    anio = _ahora(ahora).year
    patron = f"{anio}-%"
    mayor = 0
    for (ref,) in conn.execute("SELECT oc_ref FROM pedidos WHERE oc_ref LIKE ?", (patron,)):
        resto = ref[5:]
        if len(ref) == 11 and resto.isdigit():
            mayor = max(mayor, int(resto))
    n = mayor + 1
    while conn.execute("SELECT 1 FROM pedidos WHERE oc_ref=? OR (substr(creado,1,4)=? AND oc_ref LIKE ?)",
                       (f"{anio}-{n:06d}", str(anio), f"%{n}")).fetchone():
        n += 1
    return f"{anio}-{n:06d}"


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _notificar(conn, cliente_id, tipo, titulo, mensaje, ahora, cotizacion_id=None, pedido_id=None):
    notificaciones.crear(conn, cliente_id, tipo, titulo, mensaje, _iso(ahora), cotizacion_id, pedido_id)


def _rechazo(motivo, **extra):
    return {"ok": False, "estado": "RECHAZADO", "motivo": motivo, **extra}


def _cantidad_valida(c):
    return isinstance(c, int) and not isinstance(c, bool) and c > 0


def _cliente(conn, cliente_id):
    return conn.execute("SELECT * FROM clientes WHERE id=?", (cliente_id,)).fetchone()


def _es_trabajador(conn, usuario_id):
    f = conn.execute("SELECT rol, activo FROM usuarios WHERE id=?", (usuario_id,)).fetchone()
    return bool(f and f["rol"] == "supervisor" and f["activo"] == 1)


_COLUMNAS_CONTROLES_COMERCIALES = {
    "DESCUENTO": "solicitudes_descuento_habilitadas",
    "CREDITO": "solicitudes_credito_habilitadas",
}


def controles_comerciales(conn):
    """Devuelve el estado persistente de las solicitudes de descuento y crédito."""
    fila = conn.execute(
        "SELECT c.solicitudes_descuento_habilitadas,c.solicitudes_credito_habilitadas,"
        "c.actualizado_en,u.email AS actualizado_por_email "
        "FROM controles_comerciales c LEFT JOIN usuarios u ON u.id=c.actualizado_por WHERE c.id=1"
    ).fetchone()
    if not fila:
        return {"DESCUENTO": True, "CREDITO": True, "actualizado_en": None,
                "actualizado_por_email": None}
    return {"DESCUENTO": bool(fila["solicitudes_descuento_habilitadas"]),
            "CREDITO": bool(fila["solicitudes_credito_habilitadas"]),
            "actualizado_en": fila["actualizado_en"],
            "actualizado_por_email": fila["actualizado_por_email"]}


def actualizar_control_comercial(conn, supervisor_id, tipo, habilitado, ahora=None):
    """Actualiza un permiso global. Solo el supervisor puede hacerlo y cada cambio queda auditado."""
    tipo = (tipo or "").strip().upper()
    columna = _COLUMNAS_CONTROLES_COMERCIALES.get(tipo)
    if not columna:
        return {"ok": False, "motivo": "CONTROL_INVALIDO"}
    if type(habilitado) is not bool:
        return {"ok": False, "motivo": "VALOR_INVALIDO"}
    ahora = _ahora(ahora)
    with transaccion(conn):
        if not _es_trabajador(conn, supervisor_id):
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        conn.execute("INSERT OR IGNORE INTO controles_comerciales(id) VALUES (1)")
        fila = conn.execute(f"SELECT {columna} AS habilitado FROM controles_comerciales WHERE id=1").fetchone()
        anterior = bool(fila["habilitado"])
        if anterior == habilitado:
            return {"ok": True, "cambio": False, "tipo": tipo, "habilitado": habilitado}
        actualizado = _iso(ahora)
        conn.execute(f"UPDATE controles_comerciales SET {columna}=?,actualizado_por=?,actualizado_en=? WHERE id=1",
                     (int(habilitado), supervisor_id, actualizado))
        estado = "HABILITADO" if habilitado else "DESHABILITADO"
        registrar(conn, f"supervisor:{supervisor_id}", "CAMBIAR_CONTROL_COMERCIAL",
                  f"solicitudes:{tipo.lower()}", estado,
                  {"habilitado_anteriormente": anterior, "habilitado_nuevo": habilitado}, ahora)
    return {"ok": True, "cambio": True, "tipo": tipo, "habilitado": habilitado,
            "actualizado_en": actualizado}


def solicitud_comercial_habilitada(conn, tipo):
    """Consulta el interruptor vigente para un tipo de solicitud."""
    tipo = (tipo or "").strip().upper()
    columna = _COLUMNAS_CONTROLES_COMERCIALES.get(tipo)
    if not columna:
        return False
    fila = conn.execute(f"SELECT {columna} AS habilitado FROM controles_comerciales WHERE id=1").fetchone()
    return bool(fila["habilitado"]) if fila else True


def _es_personal_entrega(conn, usuario_id, rol):
    f = conn.execute("SELECT rol,activo FROM usuarios WHERE id=?", (usuario_id,)).fetchone()
    return bool(rol in ("asesor", "supervisor") and f and f["rol"] == rol and f["activo"] == 1)


def _normalizar(items):
    """Agrupa por SKU y valida forma. Devuelve ({sku: cantidad}, errores)."""
    errores, agrupado = [], {}
    if not isinstance(items, (list, tuple)) or not items:
        return {}, [{"codigo": "SIN_ITEMS"}]
    for it in items:
        sku = it.get("sku") if isinstance(it, dict) else None
        cant = it.get("cantidad") if isinstance(it, dict) else None
        if not isinstance(sku, str) or not sku.strip():
            errores.append({"codigo": "SKU_INVALIDO"})
            continue
        sku = sku.strip().upper()
        if not _cantidad_valida(cant):
            errores.append({"sku": sku, "codigo": "CANTIDAD_INVALIDA"})
            continue
        agrupado[sku] = agrupado.get(sku, 0) + cant
    return agrupado, errores


def _refrescar(conn, ahora):
    """Pasa a VENCIDA toda cotización VIGENTE cuya vigencia ya terminó."""
    filas = conn.execute(
        "SELECT id FROM cotizaciones WHERE estado='VIGENTE' AND vigente_hasta < ?", (_iso(ahora),)
    ).fetchall()
    for f in filas:
        conn.execute("UPDATE cotizaciones SET estado='VENCIDA' WHERE id=?", (f["id"],))
        registrar(conn, "sistema", "VENCER_COTIZACION", f"cotizacion:{f['id']}", "VENCIDA",
                  {"vigencia_dias": config.VIGENCIA_DIAS}, ahora)


def refrescar_vencimientos(conn, ahora=None):
    ahora = _ahora(ahora)
    with transaccion(conn):
        _refrescar(conn, ahora)


def _escalar(conn, tipo, cliente_id, motivo, evidencia, payload, cotizacion_id, pedido_id, ahora, actor):
    cur = conn.execute(
        "INSERT INTO escalamientos(tipo,cliente_id,cotizacion_id,pedido_id,motivo,evidencia,payload,estado,creado)"
        " VALUES (?,?,?,?,?,?,?,'ABIERTO',?)",
        (tipo, cliente_id, cotizacion_id, pedido_id, motivo,
         json.dumps(evidencia, ensure_ascii=False), json.dumps(payload, ensure_ascii=False), _iso(ahora)),
    )
    esc_id = cur.lastrowid
    registrar(conn, actor, "ESCALAR", f"escalamiento:{esc_id}", tipo,
              {"motivo": motivo, "cotizacion_id": cotizacion_id, "pedido_id": pedido_id}, ahora)
    titulo_tipo = {"CREDITO": "Solicitud de crédito", "DESCUENTO": "Solicitud de descuento",
                   "FALTANTE": "Pedido con faltante", "FECHA_ENTREGA": "Consulta de entrega",
                   "OC_NO_COINCIDE": "OC por revisar", "FUERA_CATALOGO": "Producto por revisar",
                   "CANTIDAD_INUSUAL": "Cantidad por revisar"}.get(tipo, "Nuevo escalamiento")
    notificaciones_internas.crear_para_rol(
        conn, "supervisor", "ESCALAMIENTO", titulo_tipo,
        f"Hay un caso {tipo.lower()} pendiente de revisión.", "escalamiento", esc_id, cliente_id, ahora)
    if cliente_id:
        notificaciones_internas.crear_para_rol(
            conn, "asesor", "ESCALAMIENTO", titulo_tipo,
            "Un caso de este cliente requiere seguimiento comercial.", "cliente", cliente_id, cliente_id, ahora)
    return esc_id


def _stock_disponible(conn, producto_id):
    f = conn.execute("SELECT fisico, separado FROM stock WHERE producto_id=?", (producto_id,)).fetchone()
    return (f["fisico"] - f["separado"]) if f else 0


def _resultado_disponibilidad(conn, producto_id, inventario=None):
    local = _stock_disponible(conn, producto_id)
    if inventario is None:
        return {"disponible": local, "fuente": "sqlite"}
    fila = conn.execute("SELECT sku FROM productos WHERE id=?", (producto_id,)).fetchone()
    if not fila:
        return {"disponible": local, "fuente": "sqlite"}
    try:
        resultado = inventario.consultar(conn, fila["sku"])
        disponible = resultado.get("disponible") if isinstance(resultado, dict) else None
        if isinstance(disponible, int) and not isinstance(disponible, bool) and disponible >= 0:
            return {"disponible": min(local, disponible),
                    "fuente": resultado.get("fuente", "orquestador")}
    except Exception:  # noqa: BLE001 - la consulta externa nunca debe detener el flujo comercial
        pass
    return {"disponible": local, "fuente": "sqlite"}


def _disponibilidad_producto(conn, producto_id, inventario=None):
    return _resultado_disponibilidad(conn, producto_id, inventario)["disponible"]


# ---------------------------------------------------------------- consultas
def _plano(texto):
    """Minúsculas y sin tildes, para comparar lo que escribe el cliente con el catálogo."""
    t = unicodedata.normalize("NFD", str(texto).lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


_RELLENO = {"de", "del", "la", "el", "los", "las", "un", "una", "unos", "unas", "para", "con", "y", "o", "en", "por", "quiero", "necesito"}


def _singular(palabra):
    """Plural simple a singular ("guantes" -> "guant", "mandiles" -> "mandil"): basta para comparar por contenido."""
    if len(palabra) > 4 and palabra.endswith("es"):
        return palabra[:-2]
    if len(palabra) > 3 and palabra.endswith("s"):
        return palabra[:-1]
    return palabra


def listar_catalogo(conn, termino=None, categoria=None, talla=None, unidad=None):
    """Consulta interna del catálogo para el bot y la lógica del agente.

    La búsqueda exige TODAS las palabras escritas (en cualquier orden), sin distinguir mayúsculas ni tildes,
    sobre código, descripción, categoría y talla. Se filtra en Python con parámetros: no hay SQL armado con texto.
    La fila incluye datos operativos para el motor; las rutas públicas deben seleccionar explícitamente qué mostrar.
    """
    sql = ("SELECT p.sku, p.descripcion, p.categoria, p.talla, p.unidad, p.precio_lista,"
           " (s.fisico - s.separado) AS disponible FROM productos p JOIN stock s ON s.producto_id=p.id"
           " WHERE p.activo=1")
    args = []
    if categoria:
        sql += " AND p.categoria = ?"
        args.append(categoria)
    if talla:
        sql += " AND p.talla = ?"
        args.append(talla)
    if unidad:
        sql += " AND p.unidad = ?"
        args.append(unidad)
    sql += " ORDER BY p.categoria, p.descripcion, p.talla"
    filas = [dict(r) for r in conn.execute(sql, args).fetchall()]
    escritas = _plano(termino or "").split()
    palabras = [_singular(w) for w in escritas if w not in _RELLENO][:6]
    if escritas and not palabras:        # solo palabras de relleno ("de", "la"): no es una búsqueda
        return []
    if palabras:
        filas = [f for f in filas
                 if all(w in _plano(f"{f['sku']} {f['descripcion']} {f['categoria']} {f['talla']}") for w in palabras)]
    return filas


def consultar_stock(conn, sku, inventario=None):
    """Consulta interna de stock. No mostrar la cantidad devuelta directamente al cliente."""
    f = conn.execute(
        "SELECT p.id, p.sku, p.descripcion, p.talla, (s.fisico - s.separado) AS disponible FROM productos p"
        " JOIN stock s ON s.producto_id=p.id WHERE p.sku=? AND p.activo=1", ((sku or "").strip().upper(),)
    ).fetchone()
    if not f:
        return None
    resultado = dict(f)
    detalle = _resultado_disponibilidad(conn, f["id"], inventario)
    resultado["disponible"] = detalle["disponible"]
    resultado["fuente"] = detalle["fuente"]
    resultado.pop("id", None)
    return resultado


def _lineas_cotizacion(conn, cot_id):
    return [dict(r) for r in conn.execute(
        "SELECT p.sku, p.codigo_fuente, p.descripcion, p.talla, ci.cantidad, ci.precio_unitario,"
        " (s.fisico - s.separado) AS disponible_hoy FROM cotizacion_items ci"
        " JOIN productos p ON p.id=ci.producto_id JOIN stock s ON s.producto_id=p.id"
        " WHERE ci.cotizacion_id=? ORDER BY ci.id", (cot_id,)).fetchall()]


def _resumen_cotizacion(conn, cot_id):
    c = conn.execute("SELECT * FROM cotizaciones WHERE id=?", (cot_id,)).fetchone()
    lineas = _lineas_cotizacion(conn, cot_id)
    for l in lineas:
        l["subtotal"] = m(l["cantidad"] * l["precio_unitario"])
    return {
        "ok": True, "cotizacion_id": c["id"], "codigo": f"{c['numero']}-v{c['version']}",
        "numero": c["numero"], "version": c["version"], "estado": c["estado"],
        "creado": c["creado"], "vigente_hasta": c["vigente_hasta"],
        "descuento_pct": c["descuento_pct"], "condicion_pago": c["condicion_pago"],
        "dias_credito": c["dias_credito"], "subtotal": c["subtotal"], "total": c["total"],
        "igv_incluido": config.IGV_INCLUIDO, "lineas": lineas,
    }


def _patron_busqueda(texto):
    return "%" + texto.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def listar_cotizaciones(conn, cliente_id, ahora=None, estado=None, q=None, solo_ultima=False):
    """Lista cotizaciones propias con filtros; la identidad siempre viene de la sesión."""
    refrescar_vencimientos(conn, ahora)
    sql = "SELECT c.id FROM cotizaciones c WHERE c.cliente_id=?"
    args = [cliente_id]
    if estado in ("VIGENTE", "VENCIDA", "SUPERSEDIDA", "CONVERTIDA", "EXPIRADA"):
        sql += " AND c.estado=?"
        args.append(estado)
    if q and q.strip():
        sql += " AND (c.numero LIKE ? ESCAPE '\\' OR (c.numero || '-v' || c.version) LIKE ? ESCAPE '\\')"
        args.extend([_patron_busqueda(q)] * 2)
    if solo_ultima:
        sql += " AND c.version=(SELECT MAX(ultima.version) FROM cotizaciones ultima " \
               "WHERE ultima.cliente_id=c.cliente_id AND ultima.numero=c.numero)"
    sql += " ORDER BY c.id DESC"
    ids = conn.execute(sql, args).fetchall()
    return [_resumen_cotizacion(conn, r["id"]) for r in ids]


def obtener_cotizacion(conn, cotizacion_id, cliente_id):
    """None si no existe O si pertenece a otro cliente (misma respuesta: no se filtra información)."""
    f = conn.execute("SELECT id FROM cotizaciones WHERE id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
    return _resumen_cotizacion(conn, f["id"]) if f else None


def _resumen_pedido(conn, pedido_id):
    p = conn.execute("SELECT p.*, c.numero, c.version FROM pedidos p JOIN cotizaciones c ON c.id=p.cotizacion_id"
                     " WHERE p.id=?", (pedido_id,)).fetchone()
    items = [dict(r) for r in conn.execute(
        "SELECT pr.sku, pr.codigo_fuente, pr.descripcion, pr.talla, pr.unidad, pi.cantidad, pi.separado, pi.faltante,"
        " (s.fisico - s.separado) AS disponible_hoy FROM pedido_items pi"
        " JOIN productos pr ON pr.id=pi.producto_id JOIN stock s ON s.producto_id=pr.id"
        " WHERE pi.pedido_id=? ORDER BY pi.id", (pedido_id,)).fetchall()]
    return {"pedido_id": p["id"], "codigo": p["codigo"], "cotizacion_id": p["cotizacion_id"],
            "cotizacion_codigo": f"{p['numero']}-v{p['version']}", "oc_ref": p["oc_ref"],
            "estado": p["estado"], "medio_pago": p["medio_pago"], "motivo": p["motivo"],
            "alternativa_tipo": p["alternativa_tipo"], "alternativas_rechazadas": p["alternativas_rechazadas"],
            "creado": p["creado"], "actualizado": p["actualizado"],
            "entrega": json.loads(p["entrega_json"]),
            "fecha_limite_inicial": p["fecha_limite_inicial"],
            "fecha_entrega_real": p["fecha_entrega_real"],
            "lineas": items}


def obtener_pedido(conn, pedido_id, cliente_id):
    """None si no existe O si es de otro cliente (misma respuesta: no se filtra información)."""
    f = conn.execute("SELECT id FROM pedidos WHERE id=? AND cliente_id=?", (pedido_id, cliente_id)).fetchone()
    return _resumen_pedido(conn, f["id"]) if f else None


def versiones_cotizacion(conn, numero, cliente_id):
    """Historial de versiones de una cotización del cliente (de la más nueva a la más antigua)."""
    return [dict(r) for r in conn.execute(
        "SELECT id, version, estado, total, descuento_pct, condicion_pago, creado FROM cotizaciones"
        " WHERE numero=? AND cliente_id=? ORDER BY version DESC", (numero, cliente_id)).fetchall()]


def pedido_de_cotizacion(conn, cotizacion_id, cliente_id):
    f = conn.execute("SELECT id FROM pedidos WHERE cotizacion_id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
    return f["id"] if f else None


def listar_pedidos(conn, cliente_id, estado=None, q=None):
    """Lista pedidos propios por estado o por folio PED/OC/cotización."""
    sql = ("SELECT p.id FROM pedidos p JOIN cotizaciones c ON c.id=p.cotizacion_id "
           "WHERE p.cliente_id=?")
    args = [cliente_id]
    if estado == "HISTORIAL":
        sql += " AND p.estado IN ('ACEPTADO','RECHAZADO','CANCELADO')"
    elif estado in ("EN_VALIDACION", "ACEPTADO", "ALTERNATIVA_PENDIENTE", "ALTERNATIVA_PROPUESTA",
                    "ACEPTADO_PARCIAL", "RECHAZADO", "CANCELADO"):
        sql += " AND p.estado=?"
        args.append(estado)
    if q and q.strip():
        patron = _patron_busqueda(q)
        sql += (" AND (p.codigo LIKE ? ESCAPE '\\' OR p.oc_ref LIKE ? ESCAPE '\\' "
                "OR (c.numero || '-v' || c.version) LIKE ? ESCAPE '\\')")
        args.extend([patron] * 3)
    sql += " ORDER BY p.id DESC"
    ids = conn.execute(sql, args).fetchall()
    return [_resumen_pedido(conn, r["id"]) for r in ids]


# ---------------------------------------------------------------- cotizar
def _insertar_cotizacion(conn, cliente_id, lineas, ahora, numero=None, version=1, descuento_pct=0.0,
                         condicion_pago="contado", dias_credito=None, aprobacion_ref=None):
    """lineas: [{producto_id, cantidad, precio_unitario}]. No separa stock."""
    subtotal = m(sum(Decimal(str(l["cantidad"])) * Decimal(str(l["precio_unitario"])) for l in lineas))
    total = m(Decimal(str(subtotal)) * (Decimal(1) - Decimal(str(descuento_pct)) / Decimal(100)))
    cur = conn.execute(
        "INSERT INTO cotizaciones(numero,version,cliente_id,estado,creado,vigente_hasta,descuento_pct,"
        "condicion_pago,dias_credito,aprobacion_ref,subtotal,total) VALUES (?,?,?,'VIGENTE',?,?,?,?,?,?,?,?)",
        (numero or f"TMP-{ahora.timestamp()}", version, cliente_id, _iso(ahora),
         _iso(ahora + timedelta(days=config.VIGENCIA_DIAS)), descuento_pct, condicion_pago, dias_credito,
         aprobacion_ref, subtotal, total),
    )
    cot_id = cur.lastrowid
    if numero is None:
        conn.execute("UPDATE cotizaciones SET numero=? WHERE id=?", (f"COT-{cot_id:04d}", cot_id))
    for l in lineas:
        conn.execute("INSERT INTO cotizacion_items(cotizacion_id,producto_id,cantidad,precio_unitario) VALUES (?,?,?,?)",
                     (cot_id, l["producto_id"], l["cantidad"], l["precio_unitario"]))
    correo_cotizaciones.encolar_cotizacion(conn, cliente_id, cot_id)
    return cot_id


def _lineas_desde_sku(conn, agrupado):
    lineas, errores = [], []
    for sku, cant in agrupado.items():
        p = conn.execute("SELECT id, precio_lista FROM productos WHERE sku=? AND activo=1", (sku,)).fetchone()
        if not p:
            errores.append({"sku": sku, "codigo": "PRODUCTO_NO_ENCONTRADO"})
        elif p["precio_lista"] is None:
            errores.append({"sku": sku, "cantidad": cant, "codigo": "PRECIO_NO_CONFIRMADO"})
        else:
            lineas.append({"producto_id": p["id"], "cantidad": cant, "precio_unitario": p["precio_lista"]})
    return lineas, errores


def crear_cotizacion(conn, cliente_id, items, ahora=None, actor=None):
    """Cotiza a PRECIO DE LISTA. No da descuentos ni crédito y no separa stock.

    items: [{"sku": str, "cantidad": int}]
    """
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        _refrescar(conn, ahora)
        if not _cliente(conn, cliente_id):
            return _rechazo("CLIENTE_INEXISTENTE")
        agrupado, errores = _normalizar(items)
        if errores:
            registrar(conn, actor, "COTIZAR", "cotizacion:nueva", "RECHAZADO", {"errores": errores}, ahora)
            return _rechazo("ITEMS_INVALIDOS", errores=errores)
        lineas, errores = _lineas_desde_sku(conn, agrupado)
        if errores:
            pendientes = [e for e in errores if e["codigo"] == "PRECIO_NO_CONFIRMADO"]
            otros = [e for e in errores if e["codigo"] != "PRECIO_NO_CONFIRMADO"]
            if pendientes and not otros:
                esc = _escalar(conn, "PRECIO_PENDIENTE", cliente_id,
                               "No hay precio vigente confirmado para uno o más productos",
                               {"items": pendientes, "origen": "precio no disponible en el catálogo"},
                               {}, None, None, ahora, actor)
                return {"ok": False, "estado": "ESCALADO", "tipo": "PRECIO_PENDIENTE", "escalamiento_id": esc}
            registrar(conn, actor, "COTIZAR", "cotizacion:nueva", "RECHAZADO", {"errores": errores}, ahora)
            return _rechazo("ITEMS_INVALIDOS", errores=errores)
        grandes = {s: c for s, c in agrupado.items() if c > config.LIMITE_CANTIDAD}
        if grandes:
            esc = _escalar(conn, "CANTIDAD_INUSUAL", cliente_id,
                           f"Cantidad superior al límite automático ({config.LIMITE_CANTIDAD})",
                           {"limite": config.LIMITE_CANTIDAD, "solicitado": grandes},
                           {"cliente_id": cliente_id, "items": agrupado}, None, None, ahora, actor)
            return {"ok": False, "estado": "ESCALADO", "tipo": "CANTIDAD_INUSUAL", "escalamiento_id": esc}
        cot_id = _insertar_cotizacion(conn, cliente_id, lineas, ahora)
        registrar(conn, actor, "COTIZAR", f"cotizacion:{cot_id}", "VIGENTE",
                  {"lineas": len(lineas), "vigencia_dias": config.VIGENCIA_DIAS}, ahora)
        resumen = _resumen_cotizacion(conn, cot_id)
        _notificar(conn, cliente_id, "COTIZACION", "Cotización lista",
                   f"La cotización {resumen['codigo']} está lista para revisar.", ahora, cotizacion_id=cot_id)
        return resumen


def editar_cotizacion(conn, cliente_id, cotizacion_id, items, ahora=None, actor=None):
    """Crea una nueva versión de una cotización vigente aún no convertida en pedido."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        _refrescar(conn, ahora)
        cot = conn.execute("SELECT * FROM cotizaciones WHERE id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
        if not cot:
            return _rechazo("COTIZACION_NO_ENCONTRADA")
        if cot["estado"] != "VIGENTE":
            return _rechazo("COTIZACION_NO_VIGENTE", estado=cot["estado"])
        if conn.execute("SELECT 1 FROM pedidos WHERE cotizacion_id=?", (cotizacion_id,)).fetchone():
            return _rechazo("COTIZACION_YA_USADA")
        agrupado, errores = _normalizar(items)
        if errores or not agrupado:
            return _rechazo("ITEMS_INVALIDOS", errores=errores or [{"codigo":"SIN_PRODUCTOS"}])
        if len(agrupado) > 8:
            return _rechazo("DEMASIADAS_LINEAS", maximo=8)
        if any(c > config.LIMITE_CANTIDAD for c in agrupado.values()):
            return _rechazo("CANTIDAD_INUSUAL", limite=config.LIMITE_CANTIDAD)
        lineas, errores = _lineas_desde_sku(conn, agrupado)
        if errores:
            return _rechazo("ITEMS_INVALIDOS", errores=errores)
        conn.execute("UPDATE cotizaciones SET estado='SUPERSEDIDA' WHERE id=?", (cotizacion_id,))
        nueva = _insertar_cotizacion(conn, cliente_id, lineas, ahora, numero=cot["numero"],
            version=cot["version"] + 1, descuento_pct=cot["descuento_pct"],
            condicion_pago=cot["condicion_pago"], dias_credito=cot["dias_credito"],
            aprobacion_ref=cot["aprobacion_ref"])
        registrar(conn, actor, "EDITAR_COTIZACION", f"cotizacion:{cotizacion_id}", "NUEVA_VERSION",
                  {"nueva_cotizacion_id": nueva, "version": cot["version"] + 1,
                   "skus": list(agrupado)}, ahora)
        resumen = _resumen_cotizacion(conn, nueva)
        _notificar(conn, cliente_id, "COTIZACION", "Cotización actualizada",
                   f"Se creó la versión {resumen['codigo']} para revisar.", ahora, cotizacion_id=nueva)
        return resumen


def _escalar_unico(conn, tipo, cliente_id, cotizacion_id, motivo, evidencia, ahora, actor):
    """Idempotente: si ya hay uno ABIERTO del mismo tipo para la cotización, lo reutiliza."""
    previo = conn.execute("SELECT id FROM escalamientos WHERE tipo=? AND cotizacion_id=? AND estado='ABIERTO'",
                          (tipo, cotizacion_id)).fetchone()
    if previo:
        return previo["id"], True
    return _escalar(conn, tipo, cliente_id, motivo, evidencia, {}, cotizacion_id, None, ahora, actor), False


def solicitar_descuento(conn, cliente_id, cotizacion_id, pct_solicitado, ahora=None, actor=None):
    """El bot NUNCA concede descuento: solo lo escala. El precio no cambia hasta que decide una persona."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        _refrescar(conn, ahora)
        cot = conn.execute("SELECT * FROM cotizaciones WHERE id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
        if not cot:
            return _rechazo("COTIZACION_NO_ENCONTRADA")
        if cot["estado"] != "VIGENTE":
            return _rechazo("COTIZACION_NO_VIGENTE", estado_cotizacion=cot["estado"])
        if not solicitud_comercial_habilitada(conn, "DESCUENTO"):
            return _rechazo("SOLICITUD_DESCUENTO_DESHABILITADA")
        if isinstance(pct_solicitado, bool) or not isinstance(pct_solicitado, (int, float)) or not (0 < pct_solicitado <= 100):
            return _rechazo("PORCENTAJE_INVALIDO")
        esc, existente = _escalar_unico(conn, "DESCUENTO", cliente_id, cotizacion_id,
                                        "Cliente solicita descuento (decisión de Gerencia)",
                                        {"pct_solicitado": pct_solicitado, "total_actual": cot["total"],
                                         "tope_aprobable": config.DESCUENTO_MAX_PCT}, ahora, actor)
        return {"ok": False, "estado": "ESCALADO", "tipo": "DESCUENTO", "escalamiento_id": esc, "ya_existia": existente}


def solicitar_credito(conn, cliente_id, cotizacion_id, dias_solicitados, ahora=None, actor=None):
    """El bot NUNCA concede crédito: solo lo escala."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        _refrescar(conn, ahora)
        cot = conn.execute("SELECT * FROM cotizaciones WHERE id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
        if not cot:
            return _rechazo("COTIZACION_NO_ENCONTRADA")
        if cot["estado"] != "VIGENTE":
            return _rechazo("COTIZACION_NO_VIGENTE", estado_cotizacion=cot["estado"])
        if not solicitud_comercial_habilitada(conn, "CREDITO"):
            return _rechazo("SOLICITUD_CREDITO_DESHABILITADA")
        if not _cantidad_valida(dias_solicitados) or dias_solicitados > 365:
            return _rechazo("DIAS_INVALIDOS")
        esc, existente = _escalar_unico(conn, "CREDITO", cliente_id, cotizacion_id,
                                        "Cliente solicita pago a crédito (decisión de Gerencia)",
                                        {"dias_solicitados": dias_solicitados,
                                         "dias_permitidos": list(config.CREDITO_DIAS_PERMITIDOS)}, ahora, actor)
        return {"ok": False, "estado": "ESCALADO", "tipo": "CREDITO", "escalamiento_id": esc, "ya_existia": existente}


def escalar_fuera_catalogo(conn, cliente_id, descripcion, cantidad=None, ahora=None, actor=None):
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        desc = (descripcion or "").strip()[:300]
        if not desc:
            return _rechazo("DESCRIPCION_VACIA")
        esc = _escalar(conn, "FUERA_CATALOGO", cliente_id, "Producto solicitado fuera del catálogo",
                       {"descripcion": desc, "cantidad": cantidad if _cantidad_valida(cantidad) else None},
                       {}, None, None, ahora, actor)
        return {"ok": False, "estado": "ESCALADO", "tipo": "FUERA_CATALOGO", "escalamiento_id": esc}


def escalar_fecha_entrega(conn, cliente_id, cotizacion_id=None, pedido_id=None, ahora=None, actor=None):
    """Escala la consulta cuando no existe un plazo estimado validado por el equipo."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        previo = conn.execute("SELECT id FROM escalamientos WHERE cliente_id=? AND tipo='FECHA_ENTREGA' "
                              "AND estado='ABIERTO' AND pedido_id IS ? ORDER BY id DESC LIMIT 1",
                              (cliente_id, pedido_id)).fetchone()
        if previo:
            return {"ok": False, "estado": "ESCALADO", "tipo": "FECHA_ENTREGA",
                    "escalamiento_id": previo["id"], "ya_existia": True}
        esc = _escalar(conn, "FECHA_ENTREGA", cliente_id, "Cliente pregunta por un plazo estimado de entrega",
                       {"cotizacion_id": cotizacion_id, "pedido_id": pedido_id}, {}, cotizacion_id, pedido_id, ahora, actor)
        return {"ok": False, "estado": "ESCALADO", "tipo": "FECHA_ENTREGA", "escalamiento_id": esc}


def registrar_estimacion_entrega(conn, cliente_id, tipo_objeto, objeto_id, fecha_desde, fecha_hasta,
                                 motivo, actor_id, actor_rol, ahora=None):
    """Guarda una ventana orientativa; solo personal activo puede registrarla y cada ajuste queda en historial."""
    ahora = _ahora(ahora)
    tipo_objeto = (tipo_objeto or "").strip().upper()
    if tipo_objeto not in ("COTIZACION", "PEDIDO"):
        return {"ok": False, "motivo": "TIPO_OBJETO_INVALIDO"}
    if not isinstance(objeto_id, int) or isinstance(objeto_id, bool) or objeto_id < 1:
        return {"ok": False, "motivo": "OBJETO_NO_ENCONTRADO"}
    motivo = (motivo or "").strip()[:500] if isinstance(motivo, str) else ""
    if len(motivo) < 5:
        return {"ok": False, "motivo": "MOTIVO_REQUERIDO"}
    try:
        desde = date.fromisoformat(fecha_desde)
        hasta = date.fromisoformat(fecha_hasta)
        if desde.isoformat() != fecha_desde or hasta.isoformat() != fecha_hasta:
            raise ValueError
    except (TypeError, ValueError):
        return {"ok": False, "motivo": "FECHAS_INVALIDAS"}
    hoy = ahora.date()
    if desde < hoy or hasta < hoy:
        return {"ok": False, "motivo": "FECHA_ANTERIOR"}
    if hasta < desde:
        return {"ok": False, "motivo": "RANGO_INVALIDO"}
    with transaccion(conn):
        if not _es_personal_entrega(conn, actor_id, actor_rol):
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        if tipo_objeto == "COTIZACION":
            fila = conn.execute("SELECT c.id,c.estado,p.id AS pedido_id FROM cotizaciones c "
                                "LEFT JOIN pedidos p ON p.cotizacion_id=c.id "
                                "WHERE c.id=? AND c.cliente_id=?", (objeto_id, cliente_id)).fetchone()
            if not fila:
                return {"ok": False, "motivo": "OBJETO_NO_ENCONTRADO"}
            if fila["estado"] != "VIGENTE" or fila["pedido_id"] is not None:
                return {"ok": False, "motivo": "COTIZACION_NO_EDITABLE"}
            cotizacion_id, pedido_id = objeto_id, None
        else:
            fila = conn.execute("SELECT id,estado FROM pedidos WHERE id=? AND cliente_id=?",
                                (objeto_id, cliente_id)).fetchone()
            if not fila:
                return {"ok": False, "motivo": "OBJETO_NO_ENCONTRADO"}
            if fila["estado"] not in ("ACEPTADO", "ACEPTADO_PARCIAL"):
                return {"ok": False, "motivo": "PEDIDO_NO_EDITABLE"}
            cotizacion_id, pedido_id = None, objeto_id
        previo = conn.execute(
            "SELECT fecha_desde,fecha_hasta FROM historial_estimaciones_entrega WHERE cliente_id=? AND "
            + ("cotizacion_id=?" if cotizacion_id is not None else "pedido_id=?") + " ORDER BY id DESC LIMIT 1",
            (cliente_id, objeto_id),
        ).fetchone()
        cur = conn.execute(
            "INSERT INTO historial_estimaciones_entrega "
            "(cliente_id,cotizacion_id,pedido_id,fecha_desde,fecha_hasta,motivo,actor_id,actor_rol,creado) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (cliente_id, cotizacion_id, pedido_id, desde.isoformat(), hasta.isoformat(), motivo,
             actor_id, actor_rol, _iso(ahora)),
        )
        accion = "ACTUALIZAR_ESTIMACION_ENTREGA" if previo else "REGISTRAR_ESTIMACION_ENTREGA"
        registrar(conn, f"{actor_rol}:{actor_id}", accion,
                  f"{tipo_objeto.lower()}:{objeto_id}", "OK",
                  {"fecha_desde": desde.isoformat(), "fecha_hasta": hasta.isoformat(), "motivo": motivo}, ahora)
        if tipo_objeto == "PEDIDO":
            conn.execute("UPDATE pedidos SET fecha_limite_inicial=COALESCE(fecha_limite_inicial,?) WHERE id=?",
                         (hasta.isoformat(), objeto_id))
            if not previo or (previo["fecha_desde"], previo["fecha_hasta"]) != (fecha_desde, fecha_hasta):
                correo_cotizaciones.encolar_pedido(conn, pedido_id, "FECHA", ahora, fecha_desde, fecha_hasta)
    return {"ok": True, "id": cur.lastrowid, "tipo_objeto": tipo_objeto,
            "objeto_id": objeto_id, "fecha_desde": desde.isoformat(),
            "fecha_hasta": hasta.isoformat(), "motivo": motivo}


def historial_estimaciones_entrega(conn, tipo_objeto, objeto_id, cliente_id):
    """Devuelve el historial de cambios del objeto, validando su pertenencia al cliente."""
    tipo_objeto = (tipo_objeto or "").strip().upper()
    if tipo_objeto == "COTIZACION":
        objeto = conn.execute("SELECT 1 FROM cotizaciones WHERE id=? AND cliente_id=?", (objeto_id, cliente_id)).fetchone()
        columna = "cotizacion_id"
    elif tipo_objeto == "PEDIDO":
        objeto = conn.execute("SELECT 1 FROM pedidos WHERE id=? AND cliente_id=?", (objeto_id, cliente_id)).fetchone()
        columna = "pedido_id"
    else:
        return []
    if not objeto:
        return []
    filas = [dict(r) for r in conn.execute(
        f"SELECT h.*,u.email AS actor_email FROM historial_estimaciones_entrega h "
        f"JOIN usuarios u ON u.id=h.actor_id WHERE h.{columna}=? AND h.cliente_id=? ORDER BY h.id DESC",
        (objeto_id, cliente_id)).fetchall()]
    if tipo_objeto == "PEDIDO":
        externas = conn.execute(
            "SELECT id,fecha_entrega_estimada,motivo,fuente,recibido_en "
            "FROM historial_entregas_logistica WHERE pedido_id=? AND tipo='REPROGRAMACION' "
            "AND fecha_entrega_estimada IS NOT NULL ORDER BY id DESC", (objeto_id,)
        ).fetchall()
        filas.extend({"id": f["id"], "cliente_id": cliente_id, "pedido_id": objeto_id,
                      "cotizacion_id": None, "fecha_desde": f["fecha_entrega_estimada"],
                      "fecha_hasta": f["fecha_entrega_estimada"], "motivo": f["motivo"],
                      "actor_id": None, "actor_rol": "Logística", "actor_email": f["fuente"],
                      "creado": f["recibido_en"], "origen": "LOGISTICA"} for f in externas)
        filas.sort(key=lambda f: (f.get("creado") or "", f["id"]), reverse=True)
    return filas


def estimacion_entrega(conn, tipo_objeto, objeto_id, cliente_id):
    """Estimación actual del objeto. Un pedido hereda la de su cotización mientras no tenga cambios propios."""
    tipo_objeto = (tipo_objeto or "").strip().upper()
    if tipo_objeto == "PEDIDO":
        fila = conn.execute("SELECT cotizacion_id FROM pedidos WHERE id=? AND cliente_id=?",
                            (objeto_id, cliente_id)).fetchone()
        if not fila:
            return None
        candidatas = historial_estimaciones_entrega(conn, "PEDIDO", objeto_id, cliente_id)
        candidatas.extend(f | {"origen": "COTIZACION"}
                          for f in historial_estimaciones_entrega(conn, "COTIZACION", fila["cotizacion_id"], cliente_id))
        return max(candidatas, key=lambda f: (f.get("creado") or "", f["id"])) if candidatas else None
    if tipo_objeto == "COTIZACION":
        historial = historial_estimaciones_entrega(conn, "COTIZACION", objeto_id, cliente_id)
        return historial[0] if historial else None
    return None


def plazo_estimado_cliente(conn, cliente_id, pedido_id=None, cotizacion_id=None):
    """Devuelve una ventana estimada registrada por el asesor o un rango validado por el supervisor."""
    actual = None
    if pedido_id is not None:
        actual = estimacion_entrega(conn, "PEDIDO", pedido_id, cliente_id)
    if actual is None and cotizacion_id is not None:
        actual = estimacion_entrega(conn, "COTIZACION", cotizacion_id, cliente_id)
    if actual is None and pedido_id is None and cotizacion_id is None:
        fila_reciente = conn.execute(
            "SELECT pedido_id,cotizacion_id FROM historial_estimaciones_entrega WHERE cliente_id=? "
            "ORDER BY id DESC LIMIT 1", (cliente_id,)).fetchone()
        if fila_reciente:
            if fila_reciente["pedido_id"] is not None:
                actual = estimacion_entrega(conn, "PEDIDO", fila_reciente["pedido_id"], cliente_id)
            elif fila_reciente["cotizacion_id"] is not None:
                actual = estimacion_entrega(conn, "COTIZACION", fila_reciente["cotizacion_id"], cliente_id)
    if actual:
        return {"fecha_desde": actual["fecha_desde"], "fecha_hasta": actual["fecha_hasta"],
                "tipo": "FECHAS_CALENDARIO"}

    # Compatibilidad con los rangos en días que ya resolvió el supervisor.
    sql = ("SELECT payload FROM escalamientos WHERE cliente_id=? AND tipo='FECHA_ENTREGA' AND estado='RESUELTO' "
           "AND decision='ATENDER'")
    args = [cliente_id]
    if pedido_id is not None:
        sql += " AND pedido_id=?"
        args.append(pedido_id)
    elif cotizacion_id is not None:
        sql += " AND cotizacion_id=?"
        args.append(cotizacion_id)
    sql += " ORDER BY id DESC LIMIT 1"
    fila = conn.execute(sql, args).fetchone()
    if not fila:
        return None
    try:
        rango = json.loads(fila["payload"] or "{}").get("plazo_estimado")
    except (TypeError, ValueError):
        return None
    if (not isinstance(rango, dict) or not isinstance(rango.get("min_dias"), int)
            or not isinstance(rango.get("max_dias"), int) or rango["min_dias"] < 1
            or rango["min_dias"] > rango["max_dias"] or rango["max_dias"] > 90
            or rango.get("unidad") not in ("hábiles", "calendario")):
        return None
    return rango


def escalar_otro(conn, cliente_id, motivo, detalle=None, ahora=None, actor=None):
    """Para intentos de manipulación, solicitudes no cubiertas, etc."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        esc = _escalar(conn, "OTRO", cliente_id, (motivo or "Solicitud no cubierta")[:200],
                       {"detalle": (detalle or "")[:500]}, {}, None, None, ahora, actor)
        return {"ok": False, "estado": "ESCALADO", "tipo": "OTRO", "escalamiento_id": esc}


# ---------------------------------------------------------------- orden de compra
def _precio_igual(a, b):
    """Compara precios sin que un valor raro (nan, inf, 1e30, texto) provoque una excepción."""
    if isinstance(a, bool) or not isinstance(a, (int, float)) or not math.isfinite(a):
        return False
    try:
        return m(a) == m(b)
    except (InvalidOperation, ValueError, OverflowError):
        return False


def _diferencias_oc(conn, cot_id, items_oc):
    esperado = {l["sku"]: (l["cantidad"], l["precio_unitario"]) for l in _lineas_cotizacion(conn, cot_id)}
    descuento = conn.execute("SELECT descuento_pct FROM cotizaciones WHERE id=?", (cot_id,)).fetchone()[0]
    bases, netos = True, bool(descuento)
    recibido, dif = {}, []
    if not isinstance(items_oc, (list, tuple)):
        return [{"codigo": "OC_SIN_ITEMS"}]
    for it in items_oc:
        if not isinstance(it, dict) or not isinstance(it.get("sku"), str):
            dif.append({"codigo": "ITEM_OC_INVALIDO"})
            continue
        sku = it["sku"].strip().upper()
        if sku in recibido:
            dif.append({"sku": sku, "codigo": "ITEM_DUPLICADO_EN_OC"})
            continue
        recibido[sku] = (it.get("cantidad"), it.get("precio_unitario"))
    for sku in sorted(set(esperado) | set(recibido)):
        if sku not in recibido:
            dif.append({"sku": sku, "codigo": "FALTA_EN_OC", "cotizado": esperado[sku][0]})
        elif sku not in esperado:
            dif.append({"sku": sku, "codigo": "NO_COTIZADO", "en_oc": recibido[sku][0]})
        else:
            if recibido[sku][0] != esperado[sku][0]:
                dif.append({"sku": sku, "codigo": "CANTIDAD_DIFERENTE", "cotizado": esperado[sku][0], "en_oc": recibido[sku][0]})
            pu = recibido[sku][1]
            base = _precio_igual(pu, esperado[sku][1])
            neto = bool(descuento) and _precio_igual(pu, unitario_neto(esperado[sku][1], descuento))
            bases, netos = bases and base, netos and neto
            if not (base or neto):
                dif.append({"sku": sku, "codigo": "PRECIO_DIFERENTE", "cotizado": esperado[sku][1], "en_oc": pu})
    if not dif and not (bases or netos):
        dif.append({"codigo": "PRECIOS_MEZCLADOS"})
    return dif


PENDIENTE_ENTREGA = "PENDIENTE_CONFIRMACION_ENTREGA"
MENSAJES_ENTREGA = {
    "ENTREGA_POR_CONFIRMAR": "Confirma la fecha, quién recibe, la dirección y el horario antes de crear el pedido.",
    "FECHA_ENTREGA_INVALIDA": "Indica una fecha de entrega válida.",
    "ENTREGA_ACTUALIZADA": "Comercial actualizó la OC o los datos propuestos. Vuelve a revisarlos antes de confirmar.",
    "ENTREGA_YA_CONFIRMADA": "Ya se registró un pedido para esta OC.",
}
_CAMPOS_ENTREGA = {"receptor": 120, "direccion": 250, "fecha": 32, "ventana": 120}


def entrega_desde_formulario(form):
    return {campo: form.get("entrega_" + campo, "") for campo in _CAMPOS_ENTREGA}


def entregas_pendientes(conn, cliente_id, cotizacion_id=None):
    filtros = " AND e.cotizacion_id=?" if cotizacion_id is not None else ""
    params = (cliente_id, cotizacion_id) if cotizacion_id is not None else (cliente_id,)
    filas = conn.execute(
        "SELECT e.id,e.cotizacion_id,e.oc_ref,e.entrega,e.revision,c.numero,c.version "
        "FROM entregas_por_confirmar e JOIN cotizaciones c ON c.id=e.cotizacion_id "
        "WHERE e.cliente_id=? AND e.pedido_id IS NULL AND c.estado='VIGENTE'" + filtros + " ORDER BY e.id DESC",
        params)
    return [dict(fila) | {"entrega": json.loads(fila["entrega"])} for fila in filas]


def _pedir_confirmacion_entrega(conn, cliente_id, cotizacion_id, ref, items, medio_pago, entrega, correccion, actor, ahora):
    valores = (cotizacion_id, json.dumps(items, sort_keys=True), medio_pago,
               json.dumps(entrega, ensure_ascii=False), json.dumps(correccion, sort_keys=True, ensure_ascii=False))
    existente = conn.execute(
        "SELECT id,cotizacion_id,items,medio_pago,entrega,correccion FROM entregas_por_confirmar "
        "WHERE cliente_id=? AND oc_ref=?", (cliente_id, ref)).fetchone()
    if existente and tuple(existente)[1:] == valores:
        return {"ok": True, "estado": PENDIENTE_ENTREGA, "entrega_id": existente["id"]}
    id_entrega = conn.execute(
        "INSERT INTO entregas_por_confirmar(cliente_id,oc_ref,cotizacion_id,items,medio_pago,entrega,correccion)"
        " VALUES (?,?,?,?,?,?,?) ON CONFLICT(cliente_id,oc_ref) DO UPDATE SET "
        "cotizacion_id=excluded.cotizacion_id,items=excluded.items,medio_pago=excluded.medio_pago,"
        "entrega=excluded.entrega,correccion=excluded.correccion,revision=revision+1 RETURNING id",
        (cliente_id, ref, *valores)).fetchone()["id"]
    registrar(conn, actor, "SOLICITAR_CONFIRMACION_ENTREGA", f"entrega:{id_entrega}", PENDIENTE_ENTREGA,
              {"oc_ref": ref, "cotizacion_id": cotizacion_id}, ahora)
    _notificar(conn, cliente_id, "COTIZACION", "Confirma los datos de entrega",
               f"Revisa la entrega para la OC {ref}. El pedido se genera después de tu confirmación.",
               ahora, cotizacion_id=cotizacion_id)
    return {"ok": True, "estado": PENDIENTE_ENTREGA, "entrega_id": id_entrega}


def confirmar_entrega_oc(conn, cliente_id, entrega_id, cotizacion_id, revision, entrega, ahora=None, inventario=None):
    ahora = _ahora(ahora)
    with transaccion(conn):
        fila = conn.execute(
            "SELECT * FROM entregas_por_confirmar WHERE id=? AND cliente_id=?", (entrega_id, cliente_id)).fetchone()
        if not fila:
            return _rechazo("ENTREGA_NO_ENCONTRADA")
        if fila["pedido_id"]:
            return _rechazo("ENTREGA_YA_CONFIRMADA", pedido_id=fila["pedido_id"])
        if fila["revision"] != revision or fila["cotizacion_id"] != cotizacion_id:
            return _rechazo("ENTREGA_ACTUALIZADA", cotizacion_id=fila["cotizacion_id"])
        return _registrar_oc(conn, cliente_id, cotizacion_id, fila["oc_ref"], json.loads(fila["items"]), ahora,
                             f"cliente:{cliente_id}", fila["medio_pago"], inventario, entrega,
                             json.loads(fila["correccion"]), True)


def registrar_oc(conn, cliente_id, cotizacion_id, oc_ref, items_oc, ahora=None, actor=None,
                 medio_pago="PENDIENTE", inventario=None, entrega=None, correccion=None, entrega_confirmada=False,
                 entrega_por_confirmar=False):
    """El cliente acepta una cotización enviando su OC.

    Controles, en orden: cotización propia y VIGENTE -> OC no duplicada -> OC coincidente ->
    condición de pago autorizada -> disponibilidad y reserva local.
    Con stock completo: ACEPTADO y se separa. Con faltante: ALTERNATIVA_PENDIENTE y se escala.
    """
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        return _registrar_oc(conn, cliente_id, cotizacion_id, oc_ref, items_oc, ahora, actor,
                             medio_pago, inventario, entrega, correccion, entrega_confirmada, entrega_por_confirmar)


def _registrar_oc(conn, cliente_id, cotizacion_id, oc_ref, items_oc, ahora, actor,
                  medio_pago, inventario, entrega, correccion, entrega_confirmada, entrega_por_confirmar=False):
    _refrescar(conn, ahora)
    cot = conn.execute("SELECT * FROM cotizaciones WHERE id=? AND cliente_id=?", (cotizacion_id, cliente_id)).fetchone()
    if not cot:
        return _rechazo("COTIZACION_NO_ENCONTRADA")
    ref = oc_ref.strip() if isinstance(oc_ref, str) else ""
    if not ref or len(ref) > 40:
        return _rechazo("OC_REF_INVALIDA")
    entrega = {campo: str((entrega or {}).get(campo) or "").strip()[:limite]
               for campo, limite in _CAMPOS_ENTREGA.items()}
    if entrega["fecha"]:
        try:
            entrega["fecha"] = date.fromisoformat(entrega["fecha"]).isoformat()
        except ValueError:
            return _rechazo("FECHA_ENTREGA_INVALIDA")
    if correccion:
        caso = conn.execute("SELECT * FROM escalamientos WHERE id=? AND cliente_id=?",
                            (correccion["id"], cliente_id)).fetchone()
        if not _es_trabajador(conn, correccion["supervisor"]):
            return _rechazo("NO_AUTORIZADO")
        if (not caso or caso["tipo"] != "OC_NO_COINCIDE" or caso["estado"] != "ABIERTO"
                or json.loads(caso["evidencia"]).get("oc_ref") != ref
                or json.loads(caso["evidencia"]).get("cotizacion") != cot["numero"]):
            return _rechazo("CORRECCION_NO_DISPONIBLE")
    if conn.execute("SELECT 1 FROM pedidos WHERE cliente_id=? AND oc_ref=?", (cliente_id, ref)).fetchone():
        registrar(conn, actor, "REGISTRAR_OC", f"cotizacion:{cotizacion_id}", "RECHAZADO", {"motivo": "OC_DUPLICADA", "oc_ref": ref}, ahora)
        return _rechazo("OC_DUPLICADA")
    if cot["estado"] != "VIGENTE":
        if cot["estado"] == "SUPERSEDIDA":
            vigente = conn.execute(
                "SELECT * FROM cotizaciones WHERE cliente_id=? AND numero=? AND estado='VIGENTE' "
                "ORDER BY version DESC LIMIT 1", (cliente_id, cot["numero"])
            ).fetchone()
            if vigente:
                diferencias = _diferencias_oc(conn, vigente["id"], items_oc)
                if diferencias:
                    return _escalar_diferencias_oc(conn, cliente_id, vigente, ref, diferencias, actor, ahora)
        motivo = {"VENCIDA": "COTIZACION_VENCIDA", "SUPERSEDIDA": "VERSION_NO_VIGENTE",
                  "CONVERTIDA": "COTIZACION_YA_USADA", "EXPIRADA": "COTIZACION_EXPIRADA"}[cot["estado"]]
        registrar(conn, actor, "REGISTRAR_OC", f"cotizacion:{cotizacion_id}", "RECHAZADO", {"motivo": motivo, "oc_ref": ref}, ahora)
        return _rechazo(motivo)
    dif = _diferencias_oc(conn, cotizacion_id, items_oc)
    if dif:
        if correccion:
            return _rechazo("OC_NO_COINCIDE", diferencias=dif, escalamiento_id=correccion["id"])
        return _escalar_diferencias_oc(conn, cliente_id, cot, ref, dif, actor, ahora)
    if (cot["descuento_pct"] > 0 or cot["condicion_pago"] == "credito") and not cot["aprobacion_ref"]:
        return _rechazo("CONDICION_SIN_APROBACION")
    medio_pago = (medio_pago or "PENDIENTE").strip().upper()
    medios_validos = {"TARJETA", "EFECTIVO", "CREDITO_15", "CREDITO_30"}
    if medio_pago not in medios_validos:
        return _rechazo("MEDIO_PAGO_INVALIDO")
    if cot["condicion_pago"] == "credito":
        medio_credito = f"CREDITO_{cot['dias_credito']}"
        if medio_pago != medio_credito:
            return _rechazo("MEDIO_PAGO_NO_COINCIDE")
    elif medio_pago.startswith("CREDITO_"):
        return _rechazo("CREDITO_REQUIERE_APROBACION")

    if config.CONFIRMAR_ENTREGA_OC:
        # Una OC leída de un PDF no trae receptor ni dirección: queda pendiente de que el cliente los confirme.
        if actor.startswith(("asesor:", "supervisor:")) or entrega_por_confirmar:
            return _pedir_confirmacion_entrega(conn, cliente_id, cotizacion_id, ref, items_oc, medio_pago,
                                              entrega, correccion, actor, ahora)
        if actor.startswith("demo:") and conn.execute(
            "SELECT 1 FROM entregas_por_confirmar WHERE cliente_id=? AND oc_ref=? AND pedido_id IS NULL",
            (cliente_id, ref),
        ).fetchone():
            return _rechazo("ENTREGA_POR_CONFIRMAR")
        campos_completos = all(valor and valor.casefold() not in ("por confirmar", "pendiente")
                              for valor in entrega.values())
        if not entrega_confirmada or not campos_completos:
            return _rechazo("ENTREGA_POR_CONFIRMAR")

    lineas = conn.execute("SELECT producto_id, cantidad FROM cotizacion_items WHERE cotizacion_id=?", (cotizacion_id,)).fetchall()
    otras_cotizaciones = conn.execute(
        "SELECT id FROM cotizaciones WHERE cliente_id=? AND id<>? AND estado='VIGENTE' ORDER BY id",
        (cliente_id, cotizacion_id)).fetchall()
    for otra in otras_cotizaciones:
        conn.execute("UPDATE cotizaciones SET estado='EXPIRADA' WHERE id=?", (otra["id"],))
        registrar(conn, actor, "EXPIRAR_COTIZACION", f"cotizacion:{otra['id']}", "EXPIRADA",
                  {"cotizacion_confirmada": cotizacion_id}, ahora)
    cur = conn.execute(
        "INSERT INTO pedidos(cotizacion_id,cliente_id,oc_ref,estado,medio_pago,creado,actualizado,entrega_json,"
        "ruc_compromiso,cliente_compromiso) "
        "SELECT ?,?,?,'EN_VALIDACION',?,?,?,?,c.ruc,c.empresa FROM clientes c WHERE c.id=?",
        (cotizacion_id, cliente_id, ref, medio_pago, _iso(ahora), _iso(ahora),
         json.dumps(entrega, ensure_ascii=False), cliente_id))
    pid = cur.lastrowid
    conn.execute("UPDATE pedidos SET codigo=? WHERE id=?", (f"PED-{pid:04d}", pid))
    estimacion = conn.execute(
        "SELECT fecha_hasta FROM historial_estimaciones_entrega "
        "WHERE cliente_id=? AND cotizacion_id=? ORDER BY id DESC LIMIT 1",
        (cliente_id, cotizacion_id),
    ).fetchone()
    plazo_inicial = entrega["fecha"] if entrega_confirmada else None
    if estimacion:
        plazo_inicial = estimacion["fecha_hasta"]
    if plazo_inicial:
        conn.execute("UPDATE pedidos SET fecha_limite_inicial=? WHERE id=?", (plazo_inicial, pid))
    if config.CONFIRMAR_ENTREGA_OC:
        conn.execute("UPDATE entregas_por_confirmar SET pedido_id=? WHERE cliente_id=? AND oc_ref=?",
                     (pid, cliente_id, ref))
        registrar(conn, actor, "CONFIRMAR_DATOS_ENTREGA", f"pedido:{pid}", "OK", {"oc_ref": ref}, ahora)
    conn.execute("UPDATE cotizaciones SET estado='CONVERTIDA' WHERE id=?", (cotizacion_id,))
    casos_abiertos = conn.execute(
        "SELECT id,evidencia FROM escalamientos WHERE cliente_id=? AND tipo='OC_NO_COINCIDE' AND estado='ABIERTO'",
        (cliente_id,)).fetchall()
    for caso in casos_abiertos:
        evidencia_original = json.loads(caso["evidencia"])
        if evidencia_original.get("oc_ref") == ref and evidencia_original.get("cotizacion") == cot["numero"]:
            nota = correccion["nota"] if correccion and caso["id"] == correccion["id"] else ""
            conn.execute("UPDATE escalamientos SET estado='RESUELTO',decision='OC_CORREGIDA',pedido_id=?,"
                         "nota=?,resuelto_por=?,resuelto_en=? WHERE id=?",
                         (pid, nota, correccion["supervisor"] if correccion else None, _iso(ahora), caso["id"]))
            registrar(conn, actor, "RESOLVER_ESCALAMIENTO", f"escalamiento:{caso['id']}", "OC_CORREGIDA",
                      {"pedido_id": pid, "cotizacion_id": cotizacion_id, "version": cot["version"]}, ahora)

    evidencia, hay_faltante = [], False
    for l in lineas:
        disp = _disponibilidad_producto(conn, l["producto_id"], inventario)
        falta = max(l["cantidad"] - disp, 0)
        hay_faltante = hay_faltante or falta > 0
        sku = conn.execute("SELECT sku FROM productos WHERE id=?", (l["producto_id"],)).fetchone()["sku"]
        evidencia.append({"sku": sku, "pedido": l["cantidad"], "disponible": disp, "faltante": falta})
        conn.execute("INSERT INTO pedido_items(pedido_id,producto_id,cantidad,faltante) VALUES (?,?,?,?)",
                     (pid, l["producto_id"], l["cantidad"], falta))

    if not hay_faltante:
        for l in lineas:
            conn.execute("UPDATE stock SET separado = separado + ? WHERE producto_id=?", (l["cantidad"], l["producto_id"]))
            conn.execute("UPDATE pedido_items SET separado=cantidad WHERE pedido_id=? AND producto_id=?", (pid, l["producto_id"]))
        conn.execute("UPDATE pedidos SET estado='ACEPTADO', actualizado=? WHERE id=?", (_iso(ahora), pid))
        registrar(conn, actor, "REGISTRAR_OC", f"pedido:{pid}", "ACEPTADO",
                  {"oc_ref": ref, "separado": True, "pedido_comercial": f"PED-{pid:04d}",
                   "cotizacion": cot["numero"], "version": cot["version"]}, ahora)
        mensaje_interno = f"El pedido {f'PED-{pid:04d}'} se registró con la OC del cliente {ref}."
        for rol in ("asesor", "supervisor"):
            notificaciones_internas.crear_para_rol(
                conn, rol, "PEDIDO", "Nuevo pedido aceptado", mensaje_interno,
                "cliente", cliente_id, cliente_id, ahora)
        _notificar(conn, cliente_id, "PEDIDO", "Orden de compra aceptada",
                   f"La OC {ref} fue aceptada. Puedes revisar el estado de tu pedido.", ahora,
                   cotizacion_id=cotizacion_id, pedido_id=pid)
        correo_cotizaciones.encolar_pedido(conn, pid, "CONFIRMADO", ahora)
        return {"ok": True, "estado": "ACEPTADO", **_resumen_pedido(conn, pid)}

    parcial = [{"sku": e["sku"], "cantidad": e["disponible"]} for e in evidencia if e["disponible"] > 0]
    saldo = [{"sku": e["sku"], "cantidad": e["faltante"]} for e in evidencia if e["faltante"] > 0]
    conn.execute("UPDATE pedidos SET estado='ALTERNATIVA_PENDIENTE', motivo='FALTANTE', actualizado=? WHERE id=?",
                 (_iso(ahora), pid))
    esc = _escalar(conn, "FALTANTE", cliente_id, "Stock disponible menor al pedido",
                   {"lineas": evidencia,
                    "opcion_parcial": {"primera_entrega": parcial, "saldo": saldo, "fecha_saldo": None} if parcial else None},
                   {}, cotizacion_id, pid, ahora, actor)
    registrar(conn, actor, "REGISTRAR_OC", f"pedido:{pid}", "ALTERNATIVA_PENDIENTE", {"oc_ref": ref, "escalamiento_id": esc}, ahora)
    mensaje_interno = f"El pedido PED-{pid:04d} con la OC {ref} quedó pendiente por disponibilidad."
    for rol in ("asesor", "supervisor"):
        notificaciones_internas.crear_para_rol(
            conn, rol, "PEDIDO", "Pedido pendiente por disponibilidad", mensaje_interno,
            "cliente", cliente_id, cliente_id, ahora)
    _notificar(conn, cliente_id, "PEDIDO", "OC en revisión",
               f"La OC {ref} requiere revisión por disponibilidad. Te avisaremos cuando SEGCAL proponga una alternativa.",
               ahora, cotizacion_id=cotizacion_id, pedido_id=pid)
    return {"ok": True, "estado": "ALTERNATIVA_PENDIENTE", "escalamiento_id": esc, **_resumen_pedido(conn, pid)}


# ---------------------------------------------------------------- decisión humana
def _escalar_diferencias_oc(conn, cliente_id, cotizacion, ref, diferencias, actor, ahora):
    evidencia = {"oc_ref": ref, "cotizacion": cotizacion["numero"], "version": cotizacion["version"],
                 "diferencias": diferencias}
    id_cotizacion = cotizacion["id"]
    esc = _escalar(conn, "OC_NO_COINCIDE", cliente_id, "La OC no coincide con la cotización vigente",
                   evidencia, {}, id_cotizacion, None, ahora, actor)
    registrar(conn, actor, "REGISTRAR_OC", f"cotizacion:{id_cotizacion}", "RECHAZADO",
              {**evidencia, "motivo": "OC_NO_COINCIDE", "escalamiento_id": esc}, ahora)
    return _rechazo("OC_NO_COINCIDE", diferencias=diferencias, escalamiento_id=esc)


def _nueva_version(conn, cot, ahora, descuento_pct=None, condicion_pago=None, dias_credito=None, aprobacion_ref=None):
    lineas = [{"producto_id": r["producto_id"], "cantidad": r["cantidad"], "precio_unitario": r["precio_unitario"]}
              for r in conn.execute("SELECT * FROM cotizacion_items WHERE cotizacion_id=?", (cot["id"],)).fetchall()]
    conn.execute("UPDATE cotizaciones SET estado='SUPERSEDIDA' WHERE id=?", (cot["id"],))
    return _insertar_cotizacion(
        conn, cot["cliente_id"], lineas, ahora, numero=cot["numero"], version=cot["version"] + 1,
        descuento_pct=cot["descuento_pct"] if descuento_pct is None else descuento_pct,
        condicion_pago=cot["condicion_pago"] if condicion_pago is None else condicion_pago,
        dias_credito=cot["dias_credito"] if dias_credito is None else dias_credito,
        aprobacion_ref=aprobacion_ref)


def resolver_escalamiento(conn, escalamiento_id, trabajador_id, decision, nota="", params=None, ahora=None,
                           inventario=None):
    """Decisión humana. Solo el rol 'supervisor' puede ejecutarla (se verifica aquí, no solo en la web)."""
    ahora, params, nota = _ahora(ahora), params or {}, (nota or "").strip()
    actor = f"supervisor:{trabajador_id}"
    with transaccion(conn):
        if not _es_trabajador(conn, trabajador_id):
            registrar(conn, actor, "RESOLVER_ESCALAMIENTO", f"escalamiento:{escalamiento_id}", "NO_AUTORIZADO", {}, ahora)
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        _refrescar(conn, ahora)   # una cotización vencida no puede recibir descuento/crédito
        esc = conn.execute("SELECT * FROM escalamientos WHERE id=?", (escalamiento_id,)).fetchone()
        if not esc:
            return {"ok": False, "motivo": "ESCALAMIENTO_NO_ENCONTRADO"}
        if esc["estado"] != "ABIERTO":
            return {"ok": False, "motivo": "YA_RESUELTO"}
        decision = (decision or "").strip().upper()
        if decision not in DECISIONES[esc["tipo"]]:
            return {"ok": False, "motivo": "DECISION_NO_PERMITIDA", "permitidas": list(DECISIONES[esc["tipo"]])}
        if decision == "RECHAZAR" and not nota:
            return {"ok": False, "motivo": "NOTA_OBLIGATORIA_AL_RECHAZAR"}

        resultado = {}
        cot = conn.execute("SELECT * FROM cotizaciones WHERE id=?", (esc["cotizacion_id"],)).fetchone() if esc["cotizacion_id"] else None

        if esc["tipo"] == "DESCUENTO" and decision == "APROBAR":
            pct = params.get("pct")
            if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not (0 < pct <= config.DESCUENTO_MAX_PCT):
                return {"ok": False, "motivo": "PORCENTAJE_FUERA_DE_TOPE", "tope": config.DESCUENTO_MAX_PCT}
            if cot["estado"] != "VIGENTE":
                return {"ok": False, "motivo": "COTIZACION_NO_VIGENTE", "estado_cotizacion": cot["estado"]}
            nueva = _nueva_version(conn, cot, ahora, descuento_pct=float(pct), aprobacion_ref=esc["id"])
            resultado = {"nueva_cotizacion_id": nueva, "descuento_pct": float(pct)}

        elif esc["tipo"] == "CREDITO" and decision == "APROBAR":
            dias = params.get("dias")
            if dias not in config.CREDITO_DIAS_PERMITIDOS:
                return {"ok": False, "motivo": "DIAS_NO_PERMITIDOS", "permitidos": list(config.CREDITO_DIAS_PERMITIDOS)}
            if cot["estado"] != "VIGENTE":
                return {"ok": False, "motivo": "COTIZACION_NO_VIGENTE", "estado_cotizacion": cot["estado"]}
            nueva = _nueva_version(conn, cot, ahora, condicion_pago="credito", dias_credito=dias, aprobacion_ref=esc["id"])
            resultado = {"nueva_cotizacion_id": nueva, "dias_credito": dias}

        elif esc["tipo"] == "CANTIDAD_INUSUAL" and decision == "APROBAR":
            payload = json.loads(esc["payload"])
            lineas, errores = _lineas_desde_sku(conn, payload["items"])
            if errores:
                return {"ok": False, "motivo": "ITEMS_INVALIDOS", "errores": errores}
            cid = _insertar_cotizacion(conn, payload["cliente_id"], lineas, ahora)
            resultado = {"cotizacion_id": cid}

        elif esc["tipo"] == "FALTANTE":
            ped = conn.execute("SELECT * FROM pedidos WHERE id=?", (esc["pedido_id"],)).fetchone()
            if ped["estado"] != "ALTERNATIVA_PENDIENTE":
                return {"ok": False, "motivo": "PEDIDO_NO_PENDIENTE", "estado_pedido": ped["estado"]}
            decision_alternativa = {"PROPONER_PARCIAL": "PARCIAL", "PROPONER_ESPERA": "ESPERA"}.get(decision)
            if ped["alternativas_rechazadas"] and decision_alternativa == ped["alternativa_tipo"]:
                return {"ok": False, "motivo": "ALTERNATIVA_YA_RECHAZADA"}
            if decision == "PROPONER_PARCIAL":
                hay = any(_disponibilidad_producto(conn, r["producto_id"], inventario) > 0
                          for r in conn.execute("SELECT producto_id FROM pedido_items WHERE pedido_id=?", (ped["id"],)).fetchall())
                if not hay:
                    return {"ok": False, "motivo": "SIN_UNIDADES_DISPONIBLES"}
                tipo_alternativa = "PARCIAL"
                conn.execute("UPDATE pedidos SET estado='ALTERNATIVA_PROPUESTA', alternativa_tipo=?, actualizado=? WHERE id=?", (tipo_alternativa, _iso(ahora), ped["id"]))
            elif decision == "PROPONER_ESPERA":
                tipo_alternativa = "ESPERA"
                conn.execute("UPDATE pedidos SET estado='ALTERNATIVA_PROPUESTA', alternativa_tipo=?, actualizado=? WHERE id=?", (tipo_alternativa, _iso(ahora), ped["id"]))
            else:
                conn.execute("UPDATE pedidos SET estado='RECHAZADO', motivo=?, actualizado=? WHERE id=?", (nota, _iso(ahora), ped["id"]))
            resultado = {"pedido_id": ped["id"]}

        elif esc["tipo"] == "FECHA_ENTREGA" and decision == "ATENDER":
            minimo, maximo, unidad = params.get("plazo_min_dias"), params.get("plazo_max_dias"), params.get("plazo_unidad")
            if (isinstance(minimo, bool) or not isinstance(minimo, int) or isinstance(maximo, bool)
                    or not isinstance(maximo, int) or not (1 <= minimo <= maximo <= 90)
                    or unidad not in ("hábiles", "calendario")):
                return {"ok": False, "motivo": "PLAZO_INVALIDO"}
            payload = json.loads(esc["payload"] or "{}")
            payload["plazo_estimado"] = {"min_dias": minimo, "max_dias": maximo, "unidad": unidad}
            resultado = {"plazo_estimado": payload["plazo_estimado"]}

        payload_final = (json.dumps(payload, ensure_ascii=False)
                         if esc["tipo"] == "FECHA_ENTREGA" and decision == "ATENDER" else esc["payload"])
        conn.execute("UPDATE escalamientos SET estado='RESUELTO', decision=?, nota=?, payload=?, resuelto_por=?, resuelto_en=? WHERE id=?",
                     (decision, nota, payload_final, trabajador_id, _iso(ahora), escalamiento_id))
        registrar(conn, actor, "RESOLVER_ESCALAMIENTO", f"escalamiento:{escalamiento_id}", decision,
                  {"tipo": esc["tipo"], "nota": nota, **resultado}, ahora)
        if esc["cliente_id"]:
            notificaciones_internas.crear_para_rol(
                conn, "asesor", "ESCALAMIENTO_RESUELTO", "Caso revisado por supervisión",
                "Supervisión resolvió un caso de este cliente. Revisa la ficha para dar seguimiento.",
                "cliente", esc["cliente_id"], esc["cliente_id"], ahora)
        if esc["tipo"] == "FALTANTE" and esc["pedido_id"]:
            mensajes_faltante = {
                "PROPONER_PARCIAL": ("Propuesta de entrega parcial", "SEGCAL propone atender tu OC en entregas parciales. Revisa el pedido para responder."),
                "PROPONER_ESPERA": ("Propuesta de espera de reposición", "SEGCAL propone esperar la reposición para atender tu OC. Revisa el pedido para responder; no hay fecha confirmada."),
                "RECHAZAR": ("Solicitud de pedido revisada", "SEGCAL revisó tu solicitud. Consulta el pedido para ver el resultado y la nota del equipo."),
            }
            titulo, mensaje = mensajes_faltante[decision]
            _notificar(conn, esc["cliente_id"], "PEDIDO", titulo, mensaje, ahora, pedido_id=esc["pedido_id"])
        elif esc["cliente_id"] and esc["tipo"] in ("DESCUENTO", "CREDITO"):
            if decision == "APROBAR" and resultado.get("nueva_cotizacion_id"):
                _notificar(conn, esc["cliente_id"], "COTIZACION", "Cotización actualizada",
                           "SEGCAL aprobó la condición solicitada y preparó una nueva versión de la cotización.",
                           ahora, cotizacion_id=resultado["nueva_cotizacion_id"])
            elif decision == "RECHAZAR":
                _notificar(conn, esc["cliente_id"], "COTIZACION", "Solicitud revisada",
                           "SEGCAL revisó tu solicitud. Consulta tus cotizaciones para ver el estado actual.",
                           ahora, cotizacion_id=esc["cotizacion_id"])
        elif esc["cliente_id"] and esc["tipo"] == "CANTIDAD_INUSUAL" and resultado.get("cotizacion_id"):
            _notificar(conn, esc["cliente_id"], "COTIZACION", "Cotización disponible",
                       "SEGCAL revisó tu solicitud y dejó una cotización disponible.", ahora,
                       cotizacion_id=resultado["cotizacion_id"])
        return {"ok": True, "decision": decision, "tipo": esc["tipo"], **resultado}


def responder_alternativa(conn, cliente_id, pedido_id, acepta, ahora=None, actor=None, inventario=None):
    """El cliente acepta o rechaza la alternativa que el supervisor aprobó ofrecer."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        ped = conn.execute("SELECT * FROM pedidos WHERE id=? AND cliente_id=?", (pedido_id, cliente_id)).fetchone()
        if not ped:
            return _rechazo("PEDIDO_NO_ENCONTRADO")
        if ped["estado"] != "ALTERNATIVA_PROPUESTA":
            return _rechazo("SIN_ALTERNATIVA_PROPUESTA", estado_pedido=ped["estado"])
        items = conn.execute("SELECT * FROM pedido_items WHERE pedido_id=?", (pedido_id,)).fetchall()
        if not acepta:
            rechazadas = ped["alternativas_rechazadas"] + 1
            conn.execute("UPDATE pedidos SET estado='ALTERNATIVA_PENDIENTE', alternativas_rechazadas=?, motivo='CLIENTE_RECHAZA_ALTERNATIVA', actualizado=? WHERE id=?",
                         (rechazadas, _iso(ahora), pedido_id))
            registrar(conn, actor, "RESPONDER_ALTERNATIVA", f"pedido:{pedido_id}", "ALTERNATIVA_RECHAZADA",
                      {"tipo": ped["alternativa_tipo"], "numero_rechazos": rechazadas}, ahora)
            _notificar(conn, cliente_id, "PEDIDO", "Respuesta registrada",
                       "Registramos que no aceptas esta propuesta. Puedes revisar otra alternativa o mantener tu OC en espera.",
                       ahora, pedido_id=pedido_id)
            return {"ok": True, **_resumen_pedido(conn, pedido_id), "resultado": "ALTERNATIVA_RECHAZADA",
                    "puede_ver_otra": rechazadas == 1}
        if ped["alternativa_tipo"] == "ESPERA":
            conn.execute("UPDATE pedidos SET estado='EN_VALIDACION', motivo='ESPERA_REPOSICION', actualizado=? WHERE id=?",
                         (_iso(ahora), pedido_id))
            registrar(conn, actor, "RESPONDER_ALTERNATIVA", f"pedido:{pedido_id}", "ESPERA_REPOSICION", {}, ahora)
            _notificar(conn, cliente_id, "PEDIDO", "Pedido en espera de reposición",
                       "Tu OC queda en espera de reposición. No hay fecha confirmada.", ahora, pedido_id=pedido_id)
            return {"ok": True, **_resumen_pedido(conn, pedido_id), "resultado": "ESPERA_REPOSICION"}
        total_sep = 0
        for it in items:  # se vuelve a comprobar el stock: pudo cambiar mientras el cliente decidía
            sep = min(_disponibilidad_producto(conn, it["producto_id"], inventario), it["cantidad"])
            total_sep += sep
            conn.execute("UPDATE stock SET separado = separado + ? WHERE producto_id=?", (sep, it["producto_id"]))
            conn.execute("UPDATE pedido_items SET separado=?, faltante=? WHERE id=?", (sep, it["cantidad"] - sep, it["id"]))
        if total_sep == 0:
            conn.execute("UPDATE pedidos SET estado='ALTERNATIVA_PENDIENTE', actualizado=? WHERE id=?", (_iso(ahora), pedido_id))
            esc = _escalar(conn, "FALTANTE", cliente_id, "El stock cambió antes de aceptar la entrega parcial",
                           {"pedido_id": pedido_id}, {}, ped["cotizacion_id"], pedido_id, ahora, actor)
            return _rechazo("STOCK_CAMBIO", escalamiento_id=esc)
        conn.execute("UPDATE pedidos SET estado='ACEPTADO_PARCIAL', actualizado=? WHERE id=?", (_iso(ahora), pedido_id))
        registrar(conn, actor, "RESPONDER_ALTERNATIVA", f"pedido:{pedido_id}", "ACEPTADO_PARCIAL", {"separado": total_sep}, ahora)
        _notificar(conn, cliente_id, "PEDIDO", "Entrega parcial aceptada",
                   "Registramos tu aceptación de las entregas parciales. SEGCAL coordinará contigo los siguientes pasos.",
                   ahora, pedido_id=pedido_id)
        correo_cotizaciones.encolar_pedido(conn, pedido_id, "PARCIAL", ahora)
        return {"ok": True, "estado": "ACEPTADO_PARCIAL", **_resumen_pedido(conn, pedido_id)}


def solicitar_otra_alternativa(conn, cliente_id, pedido_id, ahora=None, actor=None, inventario=None):
    """Abre una nueva revisión humana para ofrecer la alternativa distinta a la ya rechazada."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        ped = conn.execute("SELECT * FROM pedidos WHERE id=? AND cliente_id=?", (pedido_id, cliente_id)).fetchone()
        if not ped:
            return _rechazo("PEDIDO_NO_ENCONTRADO")
        if ped["estado"] != "ALTERNATIVA_PENDIENTE" or ped["alternativas_rechazadas"] != 1:
            return _rechazo("OTRA_ALTERNATIVA_NO_DISPONIBLE")
        pendiente = conn.execute("SELECT id FROM escalamientos WHERE pedido_id=? AND tipo='FALTANTE' AND estado='ABIERTO' LIMIT 1",
                                 (pedido_id,)).fetchone()
        if pendiente:
            return _rechazo("REVISION_YA_PENDIENTE", escalamiento_id=pendiente["id"])
        evidencia = []
        for it in conn.execute("SELECT pi.cantidad, pr.sku, pr.id AS producto_id FROM pedido_items pi JOIN productos pr ON pr.id=pi.producto_id WHERE pi.pedido_id=?", (pedido_id,)):
            disponible = _disponibilidad_producto(conn, it["producto_id"], inventario)
            evidencia.append({"sku": it["sku"], "pedido": it["cantidad"], "disponible": disponible,
                              "faltante": max(0, it["cantidad"] - disponible)})
        parcial = ([{"sku": e["sku"], "cantidad": e["disponible"]} for e in evidencia if e["disponible"] > 0]
                   if ped["alternativa_tipo"] == "ESPERA" else [])
        saldo = ([{"sku": e["sku"], "cantidad": e["faltante"]} for e in evidencia if e["faltante"] > 0]
                 if parcial else [])
        opcion_parcial = {"primera_entrega": parcial, "saldo": saldo, "fecha_saldo": None} if parcial else None
        esc = _escalar(conn, "FALTANTE", cliente_id, "El cliente solicita revisar una alternativa distinta",
                       {"lineas": evidencia, "alternativa_rechazada": ped["alternativa_tipo"],
                        "opcion_parcial": opcion_parcial}, {"alternativas_rechazadas": 1}, ped["cotizacion_id"], pedido_id, ahora, actor)
        conn.execute("UPDATE pedidos SET motivo='REVISION_SEGUNDA_ALTERNATIVA', actualizado=? WHERE id=?", (_iso(ahora), pedido_id))
        _notificar(conn, cliente_id, "PEDIDO", "Otra alternativa solicitada",
                   "Tu solicitud de revisar otra alternativa fue enviada a SEGCAL.", ahora, pedido_id=pedido_id)
        return {"ok": True, "estado": "ALTERNATIVA_PENDIENTE", "escalamiento_id": esc}


def continuar_pedido_en_espera(conn, cliente_id, pedido_id, ahora=None, actor=None):
    """El cliente decide mantener su OC y esperar la reposición, sin promesa de fecha."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    with transaccion(conn):
        ped = conn.execute("SELECT * FROM pedidos WHERE id=? AND cliente_id=?", (pedido_id, cliente_id)).fetchone()
        if not ped:
            return _rechazo("PEDIDO_NO_ENCONTRADO")
        if ped["estado"] != "ALTERNATIVA_PENDIENTE" or ped["alternativas_rechazadas"] < 1:
            return _rechazo("PEDIDO_NO_ADMITE_ESPERA")
        conn.execute("UPDATE pedidos SET estado='EN_VALIDACION', motivo='ESPERA_REPOSICION', alternativa_tipo='ESPERA', actualizado=? WHERE id=?",
                     (_iso(ahora), pedido_id))
        conn.execute("UPDATE escalamientos SET estado='RESUELTO', decision='CLIENTE_ESPERA', nota='El cliente mantiene activa su OC en espera de reposición', resuelto_en=? WHERE pedido_id=? AND tipo='FALTANTE' AND estado='ABIERTO'",
                     (_iso(ahora), pedido_id))
        registrar(conn, actor, "CONTINUAR_PEDIDO", f"pedido:{pedido_id}", "ESPERA_REPOSICION", {}, ahora)
        _notificar(conn, cliente_id, "PEDIDO", "Pedido en espera de reposición",
                   "Tu OC sigue activa y en espera de reposición. No hay fecha confirmada.", ahora, pedido_id=pedido_id)
        return {"ok": True, **_resumen_pedido(conn, pedido_id), "resultado": "ESPERA_REPOSICION"}


def cancelar_pedido(conn, cliente_id, pedido_id, ahora=None, actor=None):
    """Cancela una OC dentro de la ventana configurable y libera las unidades separadas."""
    ahora, actor = _ahora(ahora), actor or f"cliente:{cliente_id}"
    if not config.CANCELACION_OC_HABILITADA:
        return _rechazo("CANCELACION_DESHABILITADA")
    with transaccion(conn):
        ped = conn.execute("SELECT * FROM pedidos WHERE id=? AND cliente_id=?", (pedido_id, cliente_id)).fetchone()
        if not ped:
            return _rechazo("PEDIDO_NO_ENCONTRADO")
        if ped["estado"] not in ("EN_VALIDACION", "ACEPTADO", "ALTERNATIVA_PENDIENTE", "ALTERNATIVA_PROPUESTA", "ACEPTADO_PARCIAL"):
            return _rechazo("PEDIDO_NO_CANCELABLE")
        creado = datetime.fromisoformat(ped["creado"])
        if (ahora - creado).total_seconds() > max(0, config.CANCELACION_OC_PLAZO_HORAS) * 3600:
            return _rechazo("PLAZO_CANCELACION_VENCIDO")
        for it in conn.execute("SELECT producto_id, separado FROM pedido_items WHERE pedido_id=?", (pedido_id,)).fetchall():
            if it["separado"]:
                conn.execute("UPDATE stock SET separado=MAX(0,separado-?) WHERE producto_id=?", (it["separado"], it["producto_id"]))
        conn.execute("UPDATE pedido_items SET separado=0 WHERE pedido_id=?", (pedido_id,))
        conn.execute("UPDATE pedidos SET estado='CANCELADO', motivo='CANCELADO_POR_CLIENTE', actualizado=? WHERE id=?",
                     (_iso(ahora), pedido_id))
        conn.execute("UPDATE escalamientos SET estado='RESUELTO', decision='CANCELADO_CLIENTE', nota='El cliente canceló la OC dentro del plazo habilitado', resuelto_en=? WHERE pedido_id=? AND estado='ABIERTO'",
                     (_iso(ahora), pedido_id))
        registrar(conn, actor, "CANCELAR_PEDIDO", f"pedido:{pedido_id}", "CANCELADO", {}, ahora)
        _notificar(conn, cliente_id, "PEDIDO", "Orden de compra cancelada",
                   "La orden de compra quedó cancelada.", ahora, pedido_id=pedido_id)
        if ped["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
            correo_cotizaciones.encolar_pedido(conn, pedido_id, "CANCELADO", ahora)
        return {"ok": True, "estado": "CANCELADO", **_resumen_pedido(conn, pedido_id)}


def puede_cancelar_pedido(pedido, ahora=None):
    """Indica si la cancelación está habilitada y dentro del plazo configurado."""
    if not config.CANCELACION_OC_HABILITADA or pedido["estado"] not in (
            "EN_VALIDACION", "ACEPTADO", "ALTERNATIVA_PENDIENTE", "ALTERNATIVA_PROPUESTA", "ACEPTADO_PARCIAL"):
        return False
    try:
        creado = datetime.fromisoformat(pedido["creado"])
    except (TypeError, ValueError):
        return False
    return (_ahora(ahora) - creado).total_seconds() <= max(0, config.CANCELACION_OC_PLAZO_HORAS) * 3600


# ---------------------------------------------------------------- acciones del trabajador sobre stock
def reponer_stock(conn, trabajador_id, sku, cantidad, ahora=None):
    ahora, actor = _ahora(ahora), f"supervisor:{trabajador_id}"
    with transaccion(conn):
        if not _es_trabajador(conn, trabajador_id):
            registrar(conn, actor, "REPONER_STOCK", f"sku:{sku}", "NO_AUTORIZADO", {}, ahora)
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        if not _cantidad_valida(cantidad):
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA"}
        p = conn.execute("SELECT id FROM productos WHERE sku=?", ((sku or "").strip().upper(),)).fetchone()
        if not p:
            return {"ok": False, "motivo": "PRODUCTO_NO_ENCONTRADO"}
        conn.execute("UPDATE stock SET fisico = fisico + ? WHERE producto_id=?", (cantidad, p["id"]))
        registrar(conn, actor, "REPONER_STOCK", f"sku:{sku}", "OK", {"cantidad": cantidad}, ahora)
        return {"ok": True, "disponible": _stock_disponible(conn, p["id"])}


def solicitar_reposicion(conn, trabajador_id, sku, cantidad, motivo="", ahora=None):
    """Registra una solicitud interna para Logística; no altera el stock."""
    ahora = _ahora(ahora)
    sku = (sku or "").strip().upper()
    motivo = (motivo or "").strip()[:300]
    with transaccion(conn):
        usuario = conn.execute("SELECT rol,activo FROM usuarios WHERE id=?", (trabajador_id,)).fetchone()
        if not usuario or usuario["rol"] not in ("asesor", "supervisor") or usuario["activo"] != 1:
            actor = f"sistema:{trabajador_id}"
            registrar(conn, actor, "SOLICITAR_REPOSICION", f"sku:{sku}", "NO_AUTORIZADO", {}, ahora)
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        actor = f"{usuario['rol']}:{trabajador_id}"
        if not _cantidad_valida(cantidad):
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA"}
        p = conn.execute("SELECT id FROM productos WHERE sku=? AND activo=1", (sku,)).fetchone()
        if not p:
            return {"ok": False, "motivo": "PRODUCTO_NO_ENCONTRADO"}
        fecha = _iso(ahora)
        cur = conn.execute("INSERT INTO solicitudes_reposicion(codigo,producto_id,cantidad,motivo,solicitada_por,creada,actualizada) "
                           "VALUES ('PENDIENTE',?,?,?,?,?,?)",
                           (p["id"], cantidad, motivo, trabajador_id, fecha, fecha))
        solicitud_id = cur.lastrowid
        codigo = f"REP-{solicitud_id:04d}"
        conn.execute("UPDATE solicitudes_reposicion SET codigo=? WHERE id=?", (codigo, solicitud_id))
        registrar(conn, actor, "SOLICITAR_REPOSICION", f"reposicion:{codigo}", "SOLICITADA",
                  {"sku": sku, "cantidad": cantidad, "motivo": motivo}, ahora)
        mensaje = (f"Solicitud {codigo}: {actor.split(':', 1)[0]} solicita reponer {cantidad} unidad(es) del producto {sku}. "
                   "El inventario sigue sin cambios hasta confirmar la recepción.")
        notificaciones_internas.crear_para_rol(conn, "supervisor", "REPOSICION", "Reposición solicitada",
                                               mensaje, "reposicion", solicitud_id, ahora=ahora)
        return {"ok": True, "solicitud_id": solicitud_id, "codigo": codigo, "estado": "SOLICITADA"}


def completar_saldo(conn, trabajador_id, pedido_id, ahora=None, inventario=None):
    """Tras una reposición, completa un parcial o confirma una OC que estaba en espera."""
    ahora, actor = _ahora(ahora), f"supervisor:{trabajador_id}"
    with transaccion(conn):
        if not _es_trabajador(conn, trabajador_id):
            registrar(conn, actor, "COMPLETAR_SALDO", f"pedido:{pedido_id}", "NO_AUTORIZADO", {}, ahora)
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        ped = conn.execute("SELECT * FROM pedidos WHERE id=?", (pedido_id,)).fetchone()
        en_espera = bool(ped and ped["estado"] == "EN_VALIDACION" and ped["motivo"] == "ESPERA_REPOSICION")
        if not ped or (ped["estado"] != "ACEPTADO_PARCIAL" and not en_espera):
            return {"ok": False, "motivo": "PEDIDO_NO_ADMITE_SALDO"}
        items = conn.execute("SELECT * FROM pedido_items WHERE pedido_id=?" + ("" if en_espera else " AND faltante>0"),
                             (pedido_id,)).fetchall()
        faltan = [{"item_id": i["id"], "faltante": i["cantidad"] if en_espera else i["faltante"],
                   "disponible": _disponibilidad_producto(conn, i["producto_id"], inventario)}
                  for i in items if _disponibilidad_producto(conn, i["producto_id"], inventario) <
                  (i["cantidad"] if en_espera else i["faltante"])]
        if faltan:
            return {"ok": False, "motivo": "SALDO_NO_DISPONIBLE", "detalle": faltan}
        for i in items:
            por_separar = i["cantidad"] if en_espera else i["faltante"]
            conn.execute("UPDATE stock SET separado = separado + ? WHERE producto_id=?", (por_separar, i["producto_id"]))
            conn.execute("UPDATE pedido_items SET separado=?, faltante=0 WHERE id=?", (i["cantidad"], i["id"]))
        conn.execute("UPDATE pedidos SET estado='ACEPTADO', actualizado=? WHERE id=?", (_iso(ahora), pedido_id))
        conn.execute("UPDATE pedidos SET motivo=NULL WHERE id=?", (pedido_id,))
        registrar(conn, actor, "COMPLETAR_SALDO", f"pedido:{pedido_id}", "ACEPTADO",
                  {"confirmo_espera": en_espera}, ahora)
        _notificar(conn, ped["cliente_id"], "PEDIDO", "Pedido completo aceptado",
                   "SEGCAL confirmó que puede atender el pedido completo. Coordina la entrega con el equipo.",
                   ahora, pedido_id=pedido_id)
        correo_cotizaciones.encolar_pedido(conn, pedido_id, "CONFIRMADO" if en_espera else "SALDO", ahora)
        return {"ok": True, "estado": "ACEPTADO", **_resumen_pedido(conn, pedido_id)}


def cerrar_parcial_verificado(conn, pedido_id, codigo, expediente):
    """Las salidas ya afectan a Logística. Cerrar sin reservarlas de nuevo en SQLite."""
    if expediente["verificacion"]["estado"] != "VERIFICADO":
        return False
    with transaccion(conn):
        cur = conn.execute("UPDATE pedidos SET estado='ACEPTADO',motivo=NULL,actualizado=? "
                           "WHERE id=? AND codigo=? AND estado='ACEPTADO_PARCIAL'",
                           (_iso(_ahora(None)), pedido_id, codigo))
        if cur.rowcount:
            conn.execute("UPDATE pedido_items SET faltante=0 WHERE pedido_id=?", (pedido_id,))
            registrar(conn, "sistema", "CERRAR_DESPACHO_PARCIAL", f"pedido:{pedido_id}", "ACEPTADO",
                      {"guias": expediente["guias"]}, _ahora(None))
    return True


def unitario_neto(precio, descuento):
    return m(Decimal(str(precio)) * (100 - Decimal(str(descuento or 0))) / 100)
