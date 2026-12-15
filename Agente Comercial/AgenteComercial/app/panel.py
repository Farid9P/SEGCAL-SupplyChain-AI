"""Consultas de SOLO LECTURA para el panel del supervisor.

Las decisiones (aprobar, rechazar, reponer...) viven en motor_reglas, que verifica el rol por sí mismo.
Aquí el control de acceso lo hacen las rutas (rol 'supervisor'); estas funciones no modifican datos,
salvo `mr.refrescar_vencimientos`, que solo marca como VENCIDAS las cotizaciones cuyo plazo terminó.
"""
import json
from datetime import date

from . import motor_reglas as mr, solicitudes
from .db import CORREO_CLIENTE_SQL

POR_PAGINA = 100
UMBRAL_BAJO = 5          # unidades disponibles a partir de las cuales se resalta "stock bajo"


def _escapar_like(t):
    return "%" + t.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _n(conn, sql, *a):
    return conn.execute(sql, a).fetchone()["n"]


def resumen(conn):
    return {
        "escalamientos": _n(conn, "SELECT COUNT(*) n FROM escalamientos WHERE estado='ABIERTO'"),
        "cotizaciones": _n(conn, "SELECT COUNT(*) n FROM cotizaciones"),
        "vigentes": _n(conn, "SELECT COUNT(*) n FROM cotizaciones WHERE estado='VIGENTE'"),
        "pedidos": _n(conn, "SELECT COUNT(*) n FROM pedidos"),
        "clientes": _n(conn, "SELECT COUNT(*) n FROM clientes"),
        "agotados": _n(conn, "SELECT COUNT(*) n FROM stock WHERE fisico - separado <= 0"),
        "solicitudes_web": solicitudes.nuevas(conn),
        "kpis_entrega": kpis_entrega(conn),
    }


def kpis_entrega(conn, cliente_id=None):
    """Compara la fecha real con el primer límite de entrega registrado para pedidos confirmados."""
    sql = ("SELECT estado,fecha_limite_inicial,fecha_entrega_real FROM pedidos "
           "WHERE estado NOT IN ('RECHAZADO','CANCELADO')")
    args = []
    if cliente_id is not None:
        sql += " AND cliente_id=?"
        args.append(cliente_id)
    filas = conn.execute(sql, args).fetchall()
    a_tiempo = tarde = entregados_sin_plazo = pendientes = 0
    for fila in filas:
        fecha_limite = fila["fecha_limite_inicial"]
        fecha_real = fila["fecha_entrega_real"]
        if fecha_real:
            if not fecha_limite:
                entregados_sin_plazo += 1
            elif fecha_real[:10] <= fecha_limite[:10]:
                a_tiempo += 1
            else:
                tarde += 1
        elif fecha_limite and fila["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
            pendientes += 1
    evaluados = a_tiempo + tarde
    return {"a_tiempo": a_tiempo, "tarde": tarde, "pendientes": pendientes,
            "sin_plazo": entregados_sin_plazo, "evaluados": evaluados,
            "porcentaje_a_tiempo": round(a_tiempo * 100 / evaluados, 1) if evaluados else None}


def abiertos(conn):
    return _n(conn, "SELECT COUNT(*) n FROM escalamientos WHERE estado='ABIERTO'")


def solicitudes_web_nuevas(conn):
    return solicitudes.nuevas(conn)


# ------------------------------------------------------------------ escalamientos
def listar_escalamientos(conn, estado="ABIERTO", tipo=None):
    sql = ("SELECT e.id, e.tipo, e.estado, e.motivo, e.creado, e.resuelto_en, e.decision, e.cotizacion_id, e.pedido_id,"
           " c.empresa FROM escalamientos e LEFT JOIN clientes c ON c.id=e.cliente_id WHERE 1=1")
    args = []
    if estado in ("ABIERTO", "RESUELTO"):
        sql += " AND e.estado=?"
        args.append(estado)
    if tipo in mr.DECISIONES:
        sql += " AND e.tipo=?"
        args.append(tipo)
    sql += " ORDER BY e.creado ASC, e.id ASC" if estado == "ABIERTO" else " ORDER BY e.creado DESC, e.id DESC"
    filas = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for f in filas:
        f["codigo"] = f"ESC-{f['id']:04d}"
    return filas


def obtener_escalamiento(conn, esc_id):
    e = conn.execute(
        "SELECT e.*, c.empresa, c.representante, c.telefono, u.email AS resolutor FROM escalamientos e"
        " LEFT JOIN clientes c ON c.id=e.cliente_id LEFT JOIN usuarios u ON u.id=e.resuelto_por WHERE e.id=?",
        (esc_id,)).fetchone()
    if not e:
        return None
    d = dict(e)
    d["codigo"] = f"ESC-{d['id']:04d}"
    d["evidencia"] = json.loads(d["evidencia"] or "{}")
    d["payload"] = json.loads(d["payload"] or "{}")
    d["decisiones"] = mr.DECISIONES.get(d["tipo"], ())
    d["cotizacion"] = None
    d["pedido"] = None
    if d["cotizacion_id"]:
        c = conn.execute("SELECT id, numero, version, estado, total FROM cotizaciones WHERE id=?", (d["cotizacion_id"],)).fetchone()
        d["cotizacion"] = dict(c) | {"codigo": f"{c['numero']}-v{c['version']}"} if c else None
    if d["pedido_id"]:
        p = conn.execute("SELECT id, codigo, estado, oc_ref FROM pedidos WHERE id=?", (d["pedido_id"],)).fetchone()
        d["pedido"] = dict(p) if p else None
    return d


# ------------------------------------------------------------------ cotizaciones y pedidos
def listar_cotizaciones_todas(conn, estado=None, q=None, solo_ultima=False):
    mr.refrescar_vencimientos(conn)
    sql = ("SELECT c.id, c.numero, c.version, c.estado, c.creado, c.vigente_hasta, c.total, c.descuento_pct,"
           " c.condicion_pago, c.cliente_id, cl.empresa FROM cotizaciones c JOIN clientes cl ON cl.id=c.cliente_id")
    args = []
    if estado:
        sql += " WHERE c.estado=?"
        args.append(estado)
    if q and q.strip():
        sql += (" AND" if estado else " WHERE") + " (c.numero LIKE ? ESCAPE '\\' OR (c.numero || '-v' || c.version) LIKE ? ESCAPE '\\' OR cl.empresa LIKE ? ESCAPE '\\')"
        args.extend([_escapar_like(q)] * 3)
    sql += " ORDER BY c.id DESC"
    filas = [dict(r) for r in conn.execute(sql, args).fetchall()]
    if solo_ultima:
        ultimas = {r["id"] for r in conn.execute(
            "SELECT MAX(id) id FROM cotizaciones GROUP BY cliente_id, numero").fetchall()}
        filas = [f for f in filas if f["id"] in ultimas]
    for f in filas:
        f["codigo"] = f"{f['numero']}-v{f['version']}"
    return filas


def obtener_cotizacion_cualquiera(conn, cot_id):
    mr.refrescar_vencimientos(conn)
    f = conn.execute("SELECT cliente_id FROM cotizaciones WHERE id=?", (cot_id,)).fetchone()
    if not f:
        return None
    cot = mr._resumen_cotizacion(conn, cot_id)
    cot["cliente"] = dict(conn.execute("SELECT id, empresa, ruc, representante FROM clientes WHERE id=?", (f["cliente_id"],)).fetchone())
    cot["versiones"] = mr.versiones_cotizacion(conn, cot["numero"], f["cliente_id"])
    cot["pedido_id"] = mr.pedido_de_cotizacion(conn, cot_id, f["cliente_id"])
    cot["escalamientos"] = [dict(r) for r in conn.execute(
        "SELECT id, tipo, estado FROM escalamientos WHERE cotizacion_id=? ORDER BY id", (cot_id,)).fetchall()]
    return cot


def listar_pedidos_todos(conn, estado=None, q=None):
    sql = ("SELECT p.id, p.codigo, p.oc_ref, p.estado, p.motivo, p.medio_pago, p.actualizado, "
           "p.fecha_limite_inicial,p.fecha_entrega_real,p.cotizacion_id,p.cliente_id,cl.empresa,"
           " c.numero, c.version FROM pedidos p JOIN clientes cl ON cl.id=p.cliente_id JOIN cotizaciones c ON c.id=p.cotizacion_id")
    args = []
    if estado:
        if estado == "ESPERA_REPOSICION":
            sql += " WHERE p.estado='EN_VALIDACION' AND p.motivo='ESPERA_REPOSICION'"
        elif estado == "ACTIVOS":
            sql += " WHERE p.estado IN ('EN_VALIDACION','ALTERNATIVA_PENDIENTE','ALTERNATIVA_PROPUESTA','ACEPTADO_PARCIAL','ACEPTADO') AND COALESCE(p.motivo,'')<>'ESPERA_REPOSICION'"
        elif estado == "HISTORIAL":
            sql += " WHERE p.estado IN ('ACEPTADO','RECHAZADO','CANCELADO')"
        else:
            sql += " WHERE p.estado=?"
            args.append(estado)
    if q and q.strip():
        sql += (" AND" if estado else " WHERE") + " (p.codigo LIKE ? ESCAPE '\\' OR p.oc_ref LIKE ? ESCAPE '\\' OR cl.empresa LIKE ? ESCAPE '\\' OR (c.numero || '-v' || c.version) LIKE ? ESCAPE '\\')"
        args.extend([_escapar_like(q)] * 4)
    sql += " ORDER BY p.id DESC"
    filas = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for f in filas:
        f["cotizacion_codigo"] = f"{f['numero']}-v{f['version']}"
    return filas


def obtener_pedido_cualquiera(conn, ped_id):
    f = conn.execute("SELECT cliente_id FROM pedidos WHERE id=?", (ped_id,)).fetchone()
    if not f:
        return None
    ped = mr._resumen_pedido(conn, ped_id)
    ped["cliente"] = dict(conn.execute("SELECT id, empresa, ruc, representante FROM clientes WHERE id=?", (f["cliente_id"],)).fetchone())
    ped["escalamientos"] = [dict(r) for r in conn.execute(
        "SELECT id, tipo, estado FROM escalamientos WHERE pedido_id=? ORDER BY id", (ped_id,)).fetchall()]
    return ped


# ------------------------------------------------------------------ contactos
def listar_contactos(conn, q=None, estado="ACTIVOS"):
    sql = ("SELECT c.id, c.empresa, c.ruc, c.direccion, c.telefono, c.representante,"
           f" {CORREO_CLIENTE_SQL} AS email,"
           " c.sintetico,c.es_visitante,"
           " c.archivado,u.activo AS cuenta_activa,"
           " (SELECT COUNT(*) FROM cotizaciones WHERE cliente_id=c.id) AS n_cot,"
           " (SELECT COUNT(*) FROM pedidos WHERE cliente_id=c.id) AS n_ped,"
           " (SELECT COUNT(*) FROM pedidos WHERE cliente_id=c.id AND substr(creado,1,7)=?) AS n_ped_mes,"
           " (SELECT COUNT(*) FROM escalamientos WHERE cliente_id=c.id AND estado='ABIERTO') AS n_esc"
           " FROM clientes c JOIN usuarios u ON u.id=c.usuario_id")
    condiciones, args = [], [date.today().strftime("%Y-%m")]
    if q and q.strip():
        condiciones.append("(c.empresa LIKE ? ESCAPE '\\' OR c.ruc LIKE ? ESCAPE '\\' OR c.representante LIKE ? ESCAPE '\\'"
                f" OR ({CORREO_CLIENTE_SQL}) LIKE ? ESCAPE '\\'")
        condiciones[-1] += ")"
        args.extend([_escapar_like(q)] * 4)
    estado = (estado or "ACTIVOS").strip().upper()
    if estado == "ACTIVOS":
        condiciones.append("c.archivado=0")
    elif estado == "ARCHIVADOS":
        condiciones.append("c.archivado=1")
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    sql += " ORDER BY c.empresa"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def obtener_contacto(conn, cliente_id):
    mr.refrescar_vencimientos(conn)
    c = conn.execute(f"SELECT c.*, {CORREO_CLIENTE_SQL} AS email,"
                      "u.activo AS cuenta_activa FROM clientes c "
                      "JOIN usuarios u ON u.id=c.usuario_id WHERE c.id=?",
                      (cliente_id,)).fetchone()
    if not c:
        return None
    d = dict(c)
    d["n_cot"] = conn.execute("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", (cliente_id,)).fetchone()["n"]
    d["n_ped"] = conn.execute("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", (cliente_id,)).fetchone()["n"]
    d["n_ped_mes"] = conn.execute("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=? AND substr(creado,1,7)=?",
                                  (cliente_id, date.today().strftime("%Y-%m"))).fetchone()["n"]
    d["kpis_entrega"] = kpis_entrega(conn, cliente_id)
    d["cotizaciones"] = [dict(r) | {"codigo": f"{r['numero']}-v{r['version']}"} for r in conn.execute(
        "SELECT id, numero, version, estado, total, creado FROM cotizaciones WHERE cliente_id=? ORDER BY id DESC", (cliente_id,)).fetchall()]
    d["pedidos"] = [dict(r) for r in conn.execute(
        "SELECT id,codigo,oc_ref,estado,medio_pago,actualizado,fecha_limite_inicial,fecha_entrega_real "
        "FROM pedidos WHERE cliente_id=? ORDER BY id DESC", (cliente_id,)).fetchall()]
    d["escalamientos"] = [dict(r) | {"codigo": f"ESC-{r['id']:04d}"} for r in conn.execute(
        "SELECT id, tipo, estado, motivo FROM escalamientos WHERE cliente_id=? ORDER BY id DESC", (cliente_id,)).fetchall()]
    return d


# ------------------------------------------------------------------ stock
def stock_completo(conn, q=None, filtro=None):
    """Físico, separado y disponible. `separado` = unidades comprometidas con pedidos aceptados."""
    sql = ("SELECT p.sku, p.codigo_fuente, p.descripcion, p.talla, p.unidad, s.fisico, s.separado, s.minimo, s.sintetico,"
           " (s.fisico - s.separado) AS disponible"
           " FROM productos p JOIN stock s ON s.producto_id=p.id WHERE p.activo=1")
    args = []
    if q and q.strip():
        sql += " AND (p.sku LIKE ? ESCAPE '\\' OR p.codigo_fuente LIKE ? ESCAPE '\\' OR p.descripcion LIKE ? ESCAPE '\\' OR p.categoria LIKE ? ESCAPE '\\')"
        args = [_escapar_like(q)] * 4
    if filtro == "agotado":
        sql += " AND (s.fisico - s.separado) <= 0"
    elif filtro == "separado":
        sql += " AND s.separado > 0"
    elif filtro == "bajo":
        sql += f" AND (s.fisico - s.separado) BETWEEN 1 AND {UMBRAL_BAJO}"
    sql += " ORDER BY p.categoria, p.descripcion, p.talla"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def solicitudes_reposicion(conn, limite=100, solicitada_por=None):
    limite = min(max(int(limite), 1), 200)
    sql = (
        "SELECT r.*,p.sku,p.codigo_fuente,p.descripcion,p.talla,u.email AS solicitada_por_email "
        "FROM solicitudes_reposicion r JOIN productos p ON p.id=r.producto_id "
        "JOIN usuarios u ON u.id=r.solicitada_por "
    )
    args = []
    if solicitada_por is not None:
        sql += "WHERE r.solicitada_por=? "
        args.append(solicitada_por)
    sql += "ORDER BY r.id DESC LIMIT ?"
    args.append(limite)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


# ------------------------------------------------------------------ bitácora
def acciones_bitacora(conn, actor=None):
    if actor:
        return [r["accion"] for r in conn.execute("SELECT DISTINCT accion FROM bitacora WHERE actor=? ORDER BY accion", (actor,)).fetchall()]
    return [r["accion"] for r in conn.execute("SELECT DISTINCT accion FROM bitacora ORDER BY accion").fetchall()]


def bitacora(conn, q=None, accion=None, pagina=1, actor=None):
    where, args = "WHERE 1=1", []
    if actor:
        where += " AND actor=?"
        args.append(actor)
    if accion:
        where += " AND accion=?"
        args.append(accion)
    if q and q.strip():
        where += " AND (actor LIKE ? ESCAPE '\\' OR objeto LIKE ? ESCAPE '\\' OR resultado LIKE ? ESCAPE '\\')"
        args += [_escapar_like(q)] * 3
    total = _n(conn, f"SELECT COUNT(*) n FROM bitacora {where}", *args)
    paginas = max(1, -(-total // POR_PAGINA))
    pagina = min(max(1, pagina), paginas)
    filas = [dict(r) for r in conn.execute(
        f"SELECT * FROM bitacora {where} ORDER BY id DESC LIMIT ? OFFSET ?", args + [POR_PAGINA, (pagina - 1) * POR_PAGINA]).fetchall()]
    return {"filas": filas, "total": total, "pagina": pagina, "paginas": paginas}
