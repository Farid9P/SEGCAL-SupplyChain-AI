"""Herramientas de SOLO LECTURA del agente.

Las usa OpenAI en el chat (llamada a funciones) y también los tags (botones),
que las llaman directo, sin pasar por OpenAI. Todas devuelven datos JSON simples
(fechas como dd/mm/aaaa) con la forma:
    {"titulo": str, "resumen": {..}, "tablas": [{"titulo", "columnas", "filas"}], "nota": str}
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from . import config, datos, reglas
from .basedatos import conexion


# ----------------------------------------------------------------- utilidades
def limpiar(x):
    if isinstance(x, dict):
        return {k: limpiar(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [limpiar(v) for v in x]
    if isinstance(x, datetime):
        return x.strftime("%d/%m/%Y %H:%M")
    if isinstance(x, date):
        return reglas.f(x)
    if isinstance(x, Decimal):
        return n(x)
    if isinstance(x, float):
        return n(x)
    return x


def n(x):
    if x is None:
        return None
    x = float(x)
    return int(x) if x == int(x) else round(x, 2)


def _r(titulo, resumen=None, tablas=None, nota=None, descarga=None):
    out = {"titulo": titulo}
    if resumen:
        out["resumen"] = resumen
    if tablas:
        out["tablas"] = tablas
    if nota:
        out["nota"] = nota
    if descarga:
        out["descarga"] = descarga
    return limpiar(out)


def _tabla(titulo, columnas, filas):
    return {"titulo": titulo, "columnas": columnas, "filas": filas}


def _resumen_items(items, max_items=3):
    txt = ", ".join(f"{i['id_producto']} {i['descripcion'][:28]}" for i in items[:max_items])
    return txt + (f" (+{len(items) - max_items})" if len(items) > max_items else "") if items else "—"


# ------------------------------------------------------------------ despacho
def listar_pedidos(estado: str = "") -> dict:
    """Lista los pedidos y sus OC vinculadas, ordenados por fecha de entrega vigente.
    Parámetro opcional `estado` para filtrar: 'pendiente', 'parcial', 'completo', 'entregado' o 'vencido'."""
    hoy = config.hoy()
    with conexion() as conn:
        pedidos = datos.cargar_pedidos(conn, hoy)
    filtro = reglas.normalizar(estado)
    if filtro:
        pedidos = [p for p in pedidos if filtro in reglas.normalizar(p["estado"])]
    pedidos.sort(key=lambda p: (p["fecha_vigente"] is None, p["fecha_vigente"], p["id_orden"]))
    filas = [[datos.folio_pedido(p), datos.oc_vinculada(p), p["cliente_nombre"], p["fecha_vigente"] if not p["reprogramado"]
              else f"{reglas.f(p['fecha_vigente'])} (reprog.)", p["estado"], p["nivel"] or "—",
              n(p["saldo_total"]), p["despacho"]] for p in pedidos]
    tabla = _tabla("Pedidos", ["Pedido", "OC vinculada", "Cliente", "Entrega vigente", "Estado", "Alerta", "Saldo (und)", "Despacho"], filas)
    tabla["acciones"] = [_acciones_pedido(p) for p in pedidos]
    # Referencia con la que «Ver detalle» consulta cada pedido (igual que el atajo «Consultar pedido»).
    tabla["detalle"] = [datos.folio_pedido(p) or datos.oc_vinculada(p) for p in pedidos]
    return _r(f"Pedidos ({len(filas)})", nota=f"Datos al {reglas.f(hoy)}.", tablas=[tabla])


def _acciones_pedido(p):
    orden, guia = datos.folio_pedido(p) or p["id_orden"], p["guia_pendiente"]
    acciones = []
    if not datos.tiene_pedido_para_despacho(p):
        return [{"op": "anular", "oc": orden, "guia": guia["id_guia"], "texto": "Anular guía"}] if guia else []
    if guia:
        acciones.extend({"op": op, "oc": orden, "guia": guia["id_guia"], "texto": texto} for op, texto in (
            ("pdf", "Descargar guía PDF"), ("excel", "Excel"), ("despachado", "Confirmar salida"),
            ("anular", "Anular guía"),
        ))
    elif p["por_despachar"]:
        acciones.extend({"op": op, "oc": orden, "texto": texto} for op, texto in (
            ("generar", "Generar guía"), ("quitar", "Quitar de despacho"),
        ))
    elif p["saldo_total"] > 0:
        acciones.append({"op": "despachar", "oc": orden, "texto": "Preparar despacho"})
    if p["saldo_total"] > 0:
        acciones.append({"op": "faltantes", "oc": orden, "texto": "Comprar faltantes"})
    return acciones


def cola_despacho() -> dict:
    """Pedidos preparados para generar una guía o confirmar la salida."""
    with conexion() as conn:
        pedidos = [p for p in datos.cargar_pedidos(conn, config.hoy()) if p["por_despachar"]]
    tabla = _tabla("Preparación de despachos", ["Pedido", "OC vinculada", "Cliente", "Saldo", "Despacho"],
                   [[datos.folio_pedido(p), datos.oc_vinculada(p), p["cliente_nombre"], n(p["saldo_total"]),
                     p["despacho"]] for p in pedidos])
    tabla["acciones"] = [_acciones_pedido(p) for p in pedidos]
    return _r(f"Preparar guías y salidas ({len(pedidos)})", tablas=[tabla] if pedidos else None,
              nota=None if pedidos else "Usa Preparar despacho en un pedido con saldo pendiente.")


def listar_guias() -> dict:
    """Lista las guías de remisión con su pedido y la OC vinculada."""
    with conexion() as conn:
        guias = conn.execute(
            """SELECT g.*, p.cliente_nombre,p.trazabilidad_comercial,
               (SELECT COALESCE(SUM(cantidad),0) FROM guia_items gi WHERE gi.id_guia=g.id_guia) AS und
               FROM guias g JOIN pedidos p USING (id_orden) ORDER BY g.fecha_traslado, g.id_guia"""
        ).fetchall()
    filas = [[g["id_guia"], datos.folio_pedido(g), datos.oc_vinculada(g), g["cliente_nombre"], g["fecha_traslado"], n(g["und"]),
              "Salida confirmada" if g["despachada"] else "Pendiente de salida"] for g in guias]
    tabla = _tabla("Guías", ["Guía", "Pedido", "OC vinculada", "Cliente", "Fecha traslado", "Unidades", "Estado"], filas)
    tabla["acciones"] = [_descargas_guia(g) for g in guias]
    return _r(f"Guías registradas ({len(filas)})", tablas=[tabla])


def _descargas_guia(guia):
    return [{"op": op, "guia": guia["id_guia"], "texto": texto}
            for op, texto in (("pdf", "Descargar guía PDF"), ("excel", "Excel"))]


def consultar_pedido(numero_oc: str) -> dict:
    """Estado del pedido, guías, saldo y alertas. Busca por folio PED o por la OC vinculada."""
    hoy = config.hoy()
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, numero_oc)
        if not id_orden:
            return _r("Pedido no encontrado", nota=f"No se encontró un pedido con la referencia «{numero_oc}».")
        p = next(x for x in datos.cargar_pedidos(conn, hoy) if x["id_orden"] == id_orden)
        repro = conn.execute("SELECT * FROM reprogramaciones WHERE id_orden=%s ORDER BY id", (id_orden,)).fetchall()
        conf = conn.execute("SELECT usuario FROM bitacora WHERE accion='entrega_confirmada' "
                            "AND starts_with(detalle, %s) ORDER BY id DESC LIMIT 1", (id_orden + " ·",)).fetchone()
    resumen = {
        "Pedido comercial": datos.folio_pedido(p) or "Sin folio comercial",
        "OC del cliente": datos.oc_vinculada(p), "Cliente": p["cliente_nombre"], "Fecha de la OC": p["fecha_orden"],
        "Entrega original": p["fecha_entrega_original"], "Entrega vigente": p["fecha_vigente"],
        "Estado": p["estado"], "Despacho": p["despacho"], "Alerta": p["nivel"] or "Sin alerta", "Saldo pendiente (und)": n(p["saldo_total"]),
    }
    if p.get("entrega_real"):
        resumen["Entrega real al cliente"] = p["entrega_real"]
        resumen["Recepción confirmada por"] = conf["usuario"] if conf else "—"
    vinculo = p.get("trazabilidad_comercial")
    entrega = p.get("datos_entrega") or {}
    resumen.update({"Recibe": entrega.get("receptor") or "Por confirmar",
                    "Dirección de entrega": entrega.get("direccion") or "Por confirmar",
                    "Horario de recepción": entrega.get("ventana") or "Por confirmar",
                    "Entrega vigente": p["fecha_vigente"] or "Por confirmar"})
    if vinculo:
        resumen["Cotización de origen"] = f"{vinculo['cotizacion']}-v{vinculo['version']}"
    tablas = [_tabla("Saldo por artículo", ["ID", "Descripción", "Pedido", "Despachado", "Saldo"],
                     [[s["id_producto"], s["descripcion"], n(s["pedido"]), n(s["despachado"]), n(s["saldo"])] for s in p["saldo"]])]
    guias = p["guias"] + ([p["guia_pendiente"]] if p["guia_pendiente"] else [])
    if guias:
        tablas.append(_tabla("Guías", ["Guía", "Fecha traslado", "Artículos", "Estado"],
                             [[g["id_guia"], g["fecha_traslado"], _resumen_items(g["items"]),
                               "Salida confirmada" if g["despachada"] else "Pendiente de salida"] for g in guias]))
        tablas[-1]["acciones"] = [_descargas_guia(g) for g in guias]
    if repro:
        tablas.append(_tabla("Reprogramaciones", ["Fecha nueva", "Acordó", "Cuándo", "Motivo", "Origen"],
                             [[r["fecha_nueva"], r["acordado_por"], r["fecha_acuerdo"], r["motivo"], r["origen"]] for r in repro]))
    titulo = f"Pedido {datos.folio_pedido(p)}" if datos.folio_pedido(p) else "Pedido sin folio comercial"
    nota = None if datos.tiene_pedido_para_despacho(p) else "Comercial debe confirmar el pedido vinculado a esta OC para habilitar el despacho."
    return {**_r(titulo, resumen=resumen, tablas=tablas, nota=nota), "acciones": _acciones_pedido(p)}


def ver_alertas() -> dict:
    """Alertas activas (entrega, bajo stock y abastecimiento por demanda) agrupadas por nivel."""
    with conexion() as conn:
        filas = conn.execute(
            """SELECT * FROM (SELECT DISTINCT ON (tipo, referencia) * FROM alertas
                              ORDER BY tipo, referencia, id DESC) u
               WHERE estado='activa' ORDER BY tipo, nivel, referencia"""
        ).fetchall()
    orden = {"Vencido": 0, "Urgente": 1, "Aviso": 2, "Seguimiento": 3}
    filas.sort(key=lambda r: (r["tipo"], orden.get(r["nivel"], 9), "EXCLUSIVO" not in r["nivel"], r["referencia"]))
    entrega = [[r["nivel"], r["mensaje"], r["creada_en"]] for r in filas if r["tipo"] == "entrega"]
    stock = [[r["nivel"], r["mensaje"], r["creada_en"]] for r in filas if r["tipo"] == "stock"]
    tablas = []
    if entrega:
        tablas.append(_tabla("Alertas de entrega", ["Nivel", "Detalle", "Desde"], entrega))
    if stock:
        tablas.append(_tabla("Alertas de bajo stock", ["Nivel", "Detalle", "Desde"], stock))
    abast = [[r["nivel"], r["mensaje"], r["creada_en"]] for r in filas if r["tipo"] == "abastecimiento"]
    if abast:
        tablas.append(_tabla("Alertas de abastecimiento (demanda mayor que lo disponible)", ["Nivel", "Detalle", "Desde"], abast))
    return _r(f"Alertas activas ({len(filas)})", tablas=tablas or None,
              nota=None if filas else "No hay alertas activas. Si es la primera vez, usa «Revisar ahora».")


def agenda_del_dia() -> dict:
    """Despachos que salen hoy, mañana y los atrasados sin despachar, por cliente y fecha (fecha vigente)."""
    hoy = config.hoy()
    with conexion() as conn:
        abiertos = [p for p in datos.cargar_pedidos(conn, hoy) if p["estado"] not in reglas.ESTADOS_CERRADOS]

    def bloque(titulo, lista):
        filas = []
        for p in sorted(lista, key=lambda x: (x["cliente_nombre"] or "", x["fecha_vigente"] or date.max)):
            con = [s for s in p["saldo"] if s["despachado"] > 0 and s["saldo"] <= 0]
            faltan = [s for s in p["saldo"] if s["saldo"] > 0]
            filas.append([datos.folio_pedido(p), datos.oc_vinculada(p), p["cliente_nombre"], p["fecha_vigente"],
                          _resumen_items(con) if con else "—", _resumen_items(faltan)])
        return _tabla(titulo, ["Pedido", "OC vinculada", "Cliente", "Fecha", "Ya con guía", "Falta despachar"], filas) if filas else None

    grupos = [
        ("Atrasados", [p for p in abiertos if p["fecha_vigente"] and p["fecha_vigente"] < hoy]),
        ("Hoy", [p for p in abiertos if p["fecha_vigente"] == hoy]),
        ("Mañana", [p for p in abiertos if p["fecha_vigente"] == hoy + timedelta(days=1)]),
        ("Fecha por confirmar", [p for p in abiertos if p["fecha_vigente"] is None]),
    ]
    tablas = [t for t in (bloque(t, l) for t, l in grupos) if t]
    por_cliente = {}
    for _, lista in grupos:
        for p in lista:
            if p["fecha_vigente"]:
                por_cliente.setdefault(p["cliente_nombre"], set()).add(p["fecha_vigente"])
    avisos = [c for c, fs in por_cliente.items() if len(fs) > 1]
    nota = f"Agenda al {reglas.f(hoy)}."
    if avisos:
        nota += " Posible coordinar un solo viaje (pedidos en fechas distintas): " + ", ".join(avisos) + ". La decisión es tuya."
    return _r("Agenda de despachos", tablas=tablas or None, nota=nota if tablas else "No hay despachos hoy, mañana ni atrasados.")


# -------------------------------------------------------------- abastecimiento
def _fila_stock(r, comp):
    pri, alt = datos.principal_y_alterno(r)
    k = (r["id_producto"], r["descripcion"])
    disp = float(r["stock_actual"]) - comp.get(k, 0.0)
    return [r["id_producto"], r["descripcion"], n(r["stock_actual"]), n(r["stock_minimo"]), r["estado"],
            n(comp.get(k, 0.0)), n(max(0, disp)),
            f"{pri['nombre']} ({pri['plazo_dias']} d)" if pri else "—",
            f"{alt['nombre']} ({alt['plazo_dias']} d)" if alt else ("SIN ALTERNO" if pri else "—"),
            n(r["en_transito"]), n(max(0, -disp))]


_COLS_STOCK = ["ID", "Descripción", "Stock", "Mínimo", "Estado", "Comprometido", "Disponible", "Proveedor", "Alterno", "En tránsito", "Faltante"]


def consultar_producto(producto: str) -> dict:
    """Stock, mínimo, estado, stock comprometido/disponible, proveedores y plazos de un producto.
    `producto` es el ID o parte de la descripción (ej. 'casco', 'guante cuero')."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, hoy)
    hallados = datos.buscar_inventario(inv, producto)
    if not hallados:
        return _r("Producto no encontrado", nota=f"Ningún producto coincide con «{producto}».")
    comp = datos.comprometido(pedidos, inv)
    return _r(f"Producto: {producto}", nota=f"Inventario cargado el {reglas.f(inv[0]['fecha_carga'])}." if inv else None,
              tablas=[_tabla("Resultados", _COLS_STOCK, [_fila_stock(r, comp) for r in hallados])])


def stock_bajo() -> dict:
    """Productos en REPONER o SIN STOCK. Los exclusivos (sin proveedor alterno) salen primero."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, hoy)
    comp = datos.comprometido(pedidos, inv)
    bajos = [r for r in inv if r["estado"] in ("SIN STOCK", "REPONER")]
    bajos.sort(key=lambda r: (not r["exclusivo"], r["estado"] != "SIN STOCK", r["id_producto"]))
    sin = sum(1 for r in bajos if r["estado"] == "SIN STOCK")
    return _r(f"Stock bajo ({len(bajos)}: {len(bajos) - sin} a reponer, {sin} sin stock)",
              nota=_aviso_inventario(inv),
              tablas=[_tabla("Productos bajo el mínimo (exclusivos primero)", _COLS_STOCK, [_fila_stock(r, comp) for r in bajos])])


def inventario_stock() -> dict:
    """Inventario completo del catálogo con su estado (SIN STOCK, BAJO STOCK, STOCK) considerando la demanda.
    La tabla se puede ordenar por cualquier columna, en especial por Estado."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, hoy)
    comp = datos.comprometido(pedidos, inv)
    filas = []
    for r in inv:
        fila = _fila_stock(r, comp)
        fila[4] = reglas.estado_vista_stock(r["stock_actual"], r["stock_minimo"], comp.get((r["id_producto"], r["descripcion"]), 0.0))
        filas.append(fila)
    # Demanda de artículos que no tienen fila de inventario: oferta 0 y falta todo el saldo.
    for (idp, desc), dem in sorted(datos.demanda_sin_inventario(pedidos, inv).items()):
        filas.append([idp, f"{desc} (sin registro en inventario)", n(0), "—", "SIN STOCK", n(dem), n(0), "—", "—", n(0), n(dem)])
    filas.sort(key=lambda f: (reglas.ORDEN_ESTADO_VISTA.get(f[4], 9), str(f[0])))
    cuenta = {e: sum(1 for f in filas if f[4] == e) for e in reglas.ORDEN_ESTADO_VISTA}
    t = _tabla("Inventario del catálogo (clic en un encabezado para ordenar)", _COLS_STOCK, filas)
    t.update(ordenable=True, col_estado=4, orden_estados=list(reglas.ORDEN_ESTADO_VISTA))
    return _r(f"Stock ({len(filas)} productos: {cuenta['SIN STOCK']} sin stock, {cuenta['BAJO STOCK']} bajo stock, {cuenta['STOCK']} con stock)",
              nota=_aviso_inventario(inv) if inv else "No hay productos en el inventario de Logística todavía.", tablas=[t])


def _aviso_inventario(inv):
    if not inv:
        return "El inventario está vacío: ejecuta el seed."
    carga = min(r["fecha_carga"] for r in inv)
    horas = (config.ahora() - carga).total_seconds() / 3600
    base = f"Inventario cargado el {reglas.f(carga)}."
    if horas > config.HORAS_INVENTARIO_DESACTUALIZADO:
        base += f" ⚠ Posiblemente DESACTUALIZADO (más de {config.HORAS_INVENTARIO_DESACTUALIZADO} h)."
    return base


def calcular_riesgo(pedidos, inv, p, hoy):
    """Para cada artículo con saldo: ¿alcanza el stock disponible? Si no, ¿llega el proveedor a tiempo?"""
    comp = datos.comprometido(pedidos, inv, excluir_orden=p["id_orden"], hasta_fecha=p["fecha_vigente"])
    out = []
    for s in p["saldo"]:
        if s["saldo"] <= 0:
            continue
        base = {"id_producto": s["id_producto"], "descripcion": s["descripcion"], "saldo": s["saldo"],
                "disponible": None, "resultado": "Sin datos de inventario", "fecha_limite": None,
                "llegada": None, "proveedor": "—", "alterno": "—"}
        fila, _ = reglas.emparejar(s["id_producto"], s["descripcion"], inv)
        if fila is None:
            out.append(base)
            continue
        disp = float(fila["stock_actual"]) - comp.get((fila["id_producto"], fila["descripcion"]), 0.0)
        base["disponible"] = disp
        if p["fecha_vigente"] is None:
            base["resultado"] = "Hay stock" if disp >= s["saldo"] else "Faltante sin fecha acordada"
            out.append(base)
            continue
        provs = sorted(fila["proveedores"], key=lambda x: x["plazo_dias"])
        if not provs:
            base["resultado"] = "Hay stock" if disp >= s["saldo"] else "Sin proveedor registrado"
            out.append(base)
            continue
        mejor = provs[0]
        ev = reglas.evaluar_compra(hoy, p["fecha_vigente"], mejor["plazo_dias"], disp, s["saldo"])
        base.update(resultado=ev["resultado"], fecha_limite=ev["fecha_limite"], llegada=ev["llegada_mas_temprana"],
                    proveedor=f"{mejor['nombre']} ({mejor['plazo_dias']} d)")
        if len(provs) > 1 and disp < s["saldo"]:
            otro = provs[1]
            ev2 = reglas.evaluar_compra(hoy, p["fecha_vigente"], otro["plazo_dias"], disp, s["saldo"])
            base["alterno"] = f"{otro['nombre']} ({otro['plazo_dias']} d): " + (
                "llegaría a tiempo" if ev2["resultado"] != "Ya no llega a tiempo" else "tampoco llega")
        elif len(provs) == 1 and disp < s["saldo"]:
            base["alterno"] = "SIN ALTERNO"
        out.append(base)
    return out


def riesgo_de_pedido(numero_oc: str) -> dict:
    """Si alcanza el stock (descontando lo comprometido en otros pedidos) y el plazo del proveedor para la fecha pactada.
    Fecha límite de compra = fecha de entrega vigente − plazo del proveedor."""
    hoy = config.hoy()
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, numero_oc)
        if not id_orden:
            return _r("Pedido no encontrado", nota=f"No se encontró un pedido con la referencia «{numero_oc}».")
        pedidos = datos.cargar_pedidos(conn, hoy)
        inv = datos.cargar_inventario(conn)
    p = next(x for x in pedidos if x["id_orden"] == id_orden)
    riesgos = calcular_riesgo(pedidos, inv, p, hoy)
    filas = [[r["id_producto"], r["descripcion"], n(r["saldo"]), n(r["disponible"]), r["resultado"],
              r["fecha_limite"], r["llegada"], r["proveedor"], r["alterno"]] for r in riesgos]
    return _r("Riesgo del pedido",
              resumen={"Pedido": datos.folio_pedido(p) or "Sin folio comercial", "OC vinculada": datos.oc_vinculada(p),
                       "Entrega vigente": p["fecha_vigente"], "Estado": p["estado"]},
              tablas=[_tabla("Artículos con saldo", ["ID", "Descripción", "Saldo", "Disponible", "Resultado",
                                                      "Fecha límite de compra", "Llegada más temprana", "Proveedor", "Alterno"], filas)]
              if filas else None,
              nota=None if filas else "No hay saldo pendiente: nada que evaluar.")


def plan_abastecimiento(numero_oc: str) -> dict:
    """Propone abastecimiento de una OC; es una consulta de solo lectura."""
    hoy = config.hoy()
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, numero_oc)
        if not id_orden:
            return _r("Pedido no encontrado", nota=f"No existe una OC «{numero_oc}».")
        pedidos = datos.cargar_pedidos(conn, hoy)
        inv = datos.cargar_inventario(conn)
        compras = conn.execute("SELECT * FROM compras_proveedor WHERE fecha_recepcion IS NULL").fetchall()
    p = next(x for x in pedidos if x["id_orden"] == id_orden)
    disponibilidad = datos.disponibilidad_pedido(p, pedidos, inv)
    filas, llegadas = [], []
    sin_datos = 0
    sin_llegada = 0
    for s in p["saldo"]:
        if s["saldo"] <= 0:
            continue
        item, _ = reglas.emparejar(s["id_producto"], s["descripcion"], inv)
        if item is None:
            sin_datos += 1
            filas.append([s["id_producto"], s["descripcion"], n(s["saldo"]), "Sin datos de inventario", "—", "—", "—", 0, "—", "—"])
            continue
        clave = (item["id_producto"], item["descripcion"])
        disponible = disponibilidad.get((str(s["id_producto"]).strip(), reglas.normalizar(s["descripcion"])), 0) or 0
        en_transito = sum(float(c["cantidad"]) for c in compras if (c["id_producto"], c["descripcion"]) == clave)
        faltante = max(float(s["saldo"]) - disponible, 0)
        provs = sorted(item["proveedores"], key=lambda x: x["plazo_dias"])
        prov = provs[0] if provs else None
        transito_cubre = en_transito >= faltante and faltante > 0
        promesas = [c["fecha_prometida"] for c in compras if (c["id_producto"], c["descripcion"]) == clave]
        cantidad = reglas.cantidad_a_comprar(s["saldo"], disponible, en_transito)
        if faltante <= 0:
            llegada = hoy
        elif transito_cubre and promesas:
            acumulado = 0.0
            llegada = None
            for compra in sorted((c for c in compras if (c["id_producto"], c["descripcion"]) == clave),
                                 key=lambda c: c["fecha_prometida"]):
                acumulado += float(compra["cantidad"])
                if acumulado >= faltante:
                    llegada = compra["fecha_prometida"]
                    break
        elif prov:
            llegada_proveedor = reglas.fecha_llegada_propuesta(hoy, prov["plazo_dias"])
            llegada = max([llegada_proveedor, *promesas]) if promesas else llegada_proveedor
        else:
            llegada = None
        filas.append([s["id_producto"], s["descripcion"], n(s["saldo"]), n(disponible), n(en_transito), n(faltante),
                      prov["nombre"] if prov else "Sin proveedor", n(cantidad), reglas.f(llegada) if llegada else "Sin proveedor",
                      "Sí" if llegada and p["fecha_vigente"] and llegada <= p["fecha_vigente"] else "No"])
        if llegada:
            llegadas.append(llegada)
        else:
            sin_llegada += 1
    cols = ["ID", "Descripción", "Saldo", "Disponible", "En tránsito", "No cubierto por stock", "Proveedor sugerido", "Por comprar", "Llegada propuesta", "Llega a fecha vigente"]
    fecha_completa = reglas.fecha_completa_abastecimiento(llegadas, sin_datos, sin_llegada)
    resumen = {"Entrega vigente": p["fecha_vigente"], "Fecha más temprana de pedido completo": fecha_completa}
    nota = (f"Fecha más temprana de pedido completo: {reglas.f(fecha_completa)}." if fecha_completa
            else "Fecha más temprana de pedido completo: sin estimación.")
    if sin_datos:
        nota += f" {sin_datos} artículo(s) sin datos, no incluidos en la estimación."
    return _r(f"Plan de abastecimiento {id_orden}", resumen=resumen,
              tablas=[_tabla("Artículos con saldo", cols, filas)] if filas else None,
              nota=nota if filas else "No hay saldo pendiente: nada que abastecer.")


def reposicion_por_proveedor() -> dict:
    """Productos bajo el mínimo agrupados por proveedor, con fecha estimada de llegada (hoy + plazo) y lo ya pedido en tránsito."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
    grupos = {}
    for r in inv:
        if r["estado"] not in ("SIN STOCK", "REPONER"):
            continue
        pri, _ = datos.principal_y_alterno(r)
        clave = (pri["nombre"], pri["plazo_dias"]) if pri else ("SIN PROVEEDOR", None)
        falta = max(float(r["stock_minimo"] or 0) - float(r["stock_actual"]) - r["en_transito"], 0)
        grupos.setdefault(clave, []).append(
            [r["id_producto"], r["descripcion"], n(r["stock_actual"]), n(r["stock_minimo"]), n(r["en_transito"]),
             n(falta) if falta > 0 else "Cubierto en tránsito", "EXCLUSIVO" if r["exclusivo"] else ""])
    tablas = []
    for (nombre, plazo), filas in sorted(grupos.items(), key=lambda kv: kv[0][0]):
        t = f"{nombre}" + (f" · plazo {plazo} d · llega ~{reglas.f(hoy + timedelta(days=plazo))}" if plazo else "")
        tablas.append(_tabla(t, ["ID", "Descripción", "Stock", "Mínimo", "En tránsito", "Falta hasta el mínimo", "Nota"], filas))
    return _r("Reposición por proveedor", tablas=tablas or None, nota=_aviso_inventario(inv)
              + " «Falta hasta el mínimo» es solo referencia; la cantidad a comprar la decides tú.")


def compras_en_transito() -> dict:
    """Compras a proveedores sin recepción, con fecha prometida y días de atraso."""
    hoy = config.hoy()
    with conexion() as conn:
        filas = conn.execute(
            """SELECT c.*, p.nombre FROM compras_proveedor c JOIN proveedores p ON p.ruc=c.ruc_proveedor
               WHERE c.fecha_recepcion IS NULL ORDER BY c.fecha_prometida""").fetchall()
    out = [[c["id_compra"], c["id_orden"] or "—", c["nombre"], f"{c['id_producto']} {c['descripcion']}", n(c["cantidad"]), c["fecha_compra"],
            c["fecha_prometida"], max((hoy - c["fecha_prometida"]).days, 0) or "—"] for c in filas]
    atrasadas = sum(1 for c in filas if c["fecha_prometida"] < hoy)
    tabla = _tabla("Compras sin recepción", ["Compra", "OC", "Proveedor", "Artículo", "Cant.", "Comprada",
                                            "Prometida", "Días de atraso"], out)
    tabla["acciones"] = [[{"op": "recepcion", "compra": c["id_compra"], "texto": "Registrar recepción"}] for c in filas]
    return _r(f"Compras en tránsito ({len(out)}; {atrasadas} atrasadas)", tablas=[tabla] if out else None,
              nota=None if out else "No hay compras en tránsito.")


def desempeno_proveedores() -> dict:
    """Plazo prometido vs real y entregas tardías por proveedor (usa el historial; en el prototipo es simulado)."""
    with conexion() as conn:
        filas = conn.execute(
            """SELECT p.nombre, COUNT(*) AS entregas,
                      AVG(c.fecha_prometida - c.fecha_compra) AS prom, AVG(c.fecha_recepcion - c.fecha_compra) AS real,
                      SUM(CASE WHEN c.fecha_recepcion > c.fecha_prometida THEN 1 ELSE 0 END) AS tardias
               FROM compras_proveedor c JOIN proveedores p ON p.ruc=c.ruc_proveedor
               WHERE c.fecha_recepcion IS NOT NULL GROUP BY p.nombre ORDER BY tardias DESC, p.nombre""").fetchall()
    out = [[f["nombre"], f["entregas"], round(float(f["prom"]), 1), round(float(f["real"]), 1), f["tardias"],
            f"{100 * f['tardias'] / f['entregas']:.0f}%"] for f in filas]
    return _r("Desempeño de proveedores", nota="En el prototipo el historial es SINTÉTICO (no es de SEGCAL).",
              tablas=[_tabla("Por proveedor", ["Proveedor", "Entregas", "Plazo prometido (d)", "Plazo real (d)", "Tardías", "% tardías"], out)] if out else None)


def calidad_de_datos() -> dict:
    """Productos sin proveedor, sin mínimo, inventario desactualizado y descripciones distintas entre OC y guía."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, hoy)
    sin_prov = [[r["id_producto"], r["descripcion"]] for r in inv if r["sin_proveedor"]]
    sin_min = [[r["id_producto"], r["descripcion"]] for r in inv if r["stock_minimo"] is None]
    difs = []
    for p in pedidos:
        for g in p["guias"]:
            for it in g["items"]:
                fila, exacto = reglas.emparejar(it["id_producto"], it["descripcion"], p["items"])
                if fila is not None and not exacto:
                    difs.append([p["id_orden"], g["id_guia"], it["id_producto"], fila["descripcion"], it["descripcion"]])
    tablas = []
    if sin_prov: tablas.append(_tabla("Productos sin proveedor", ["ID", "Descripción"], sin_prov))
    if sin_min: tablas.append(_tabla("Productos sin stock mínimo", ["ID", "Descripción"], sin_min))
    if difs: tablas.append(_tabla("Descripción distinta entre OC y guía", ["OC", "Guía", "ID", "En la OC", "En la guía"], difs))
    return _r("Calidad de datos", nota=_aviso_inventario(inv) + ("" if tablas else " Sin observaciones de datos."), tablas=tablas or None)


def indicadores_servicio() -> dict:
    """Indicadores de nivel de servicio. A tiempo = fecha de la PRIMERA guía ≤ fecha pactada (se mide el despacho).
    Completo = todos los artículos de la OC están en guías. Se calcula contra fecha ORIGINAL y VIGENTE."""
    hoy = config.hoy()
    with conexion() as conn:
        pedidos = datos.cargar_pedidos(conn, hoy)
    con_guia = [p for p in pedidos if p["guias"]]

    def contar(campo):
        c = {"A tiempo y completo": 0, "Con retraso pero completo": 0, "Incompletos": 0,
             "Con entregas parciales a tiempo": 0, "Sin fecha acordada": 0}
        for p in con_guia:
            if not p[campo]:
                c["Sin fecha acordada"] += 1
                continue
            a_tiempo = min(g["fecha_traslado"] for g in p["guias"]) <= p[campo]
            completo = p["saldo_total"] <= 0
            if completo and a_tiempo: c["A tiempo y completo"] += 1
            elif completo: c["Con retraso pero completo"] += 1
            else:
                c["Incompletos"] += 1
                if a_tiempo: c["Con entregas parciales a tiempo"] += 1
        return c

    o, v = contar("fecha_entrega_original"), contar("fecha_vigente")
    filas = [[k, o[k], v[k]] for k in o]
    sin = len(pedidos) - len(con_guia)
    return _r("Indicadores de nivel de servicio",
              resumen={"Pedidos": len(pedidos), "Con guía": len(con_guia), "Sin ninguna guía": sin},
              tablas=[_tabla("Pedidos con guía", ["Indicador", "Contra fecha original", "Contra fecha vigente"], filas)],
              nota="Las dos columnas coinciden mientras no haya reprogramaciones. [PENDIENTE] El grupo decide cuál va en el informe.")


def consulta_disponibilidad(articulo: str, cantidad: int, fecha_deseada: str = "") -> dict:
    """¿Alcanza el stock disponible (descontando lo comprometido) para `cantidad` del artículo? Si no, devuelve la fecha más
    temprana posible según el plazo del proveedor. `fecha_deseada` en formato AAAA-MM-DD (opcional)."""
    hoy = config.hoy()
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, hoy)
    hallados = datos.buscar_inventario(inv, articulo, 5)
    if not hallados:
        return _r("Artículo no encontrado", nota=f"Ningún producto coincide con «{articulo}».")
    r = hallados[0]
    comp = datos.comprometido(pedidos, inv)
    disp = float(r["stock_actual"]) - comp.get((r["id_producto"], r["descripcion"]), 0.0)
    resumen = {"Artículo": f"{r['id_producto']} {r['descripcion']}", "Disponible": n(max(0, disp)), "Faltante": n(max(0, -disp)), "Pedido": n(cantidad)}
    if disp >= float(cantidad):
        resumen["Resultado"] = "Alcanza"
    else:
        provs = sorted(r["proveedores"], key=lambda x: x["plazo_dias"])
        if not provs:
            resumen["Resultado"] = "No alcanza y no hay proveedor registrado"
        else:
            llegada = hoy + timedelta(days=provs[0]["plazo_dias"])
            resumen["Resultado"] = f"No alcanza; la fecha más temprana es {reglas.f(llegada)}"
            if fecha_deseada:
                resumen["¿Llega a la fecha deseada?"] = "Sí" if llegada <= date.fromisoformat(fecha_deseada) else "No"
    if len(hallados) > 1:
        resumen["Aviso"] = f"Hay {len(hallados)} coincidencias; se evaluó la primera. Precisa el artículo."
    return _r("Disponibilidad", resumen=resumen)


def lista_contingencia() -> dict:
    """Genera la lista de contingencia (Excel) para despachar sin sistema: pedidos pendientes, saldo, guías emitidas y agenda."""
    hoy = config.hoy()
    with conexion() as conn:
        pedidos = [p for p in datos.cargar_pedidos(conn, hoy) if p["estado"] not in reglas.ESTADOS_CERRADOS]
    return _r("Lista de contingencia lista", resumen={"Pedidos pendientes": len(pedidos), "Datos hasta": config.ahora()},
              nota="Guárdala en otro lugar (celular, correo o WhatsApp): si cae la laptop, el agente también se cae.",
              descarga="/api/contingencia/descargar")


# Lista que se entrega a OpenAI (solo lectura)
HERRAMIENTAS = [
    listar_pedidos, listar_guias, consultar_pedido, ver_alertas, agenda_del_dia, consultar_producto,
    stock_bajo, inventario_stock, riesgo_de_pedido, plan_abastecimiento, reposicion_por_proveedor, compras_en_transito, desempeno_proveedores,
    calidad_de_datos, indicadores_servicio, consulta_disponibilidad, lista_contingencia,
]

# Tags (botones) -> función
TAGS = {
    "pedidos": listar_pedidos, "guias": listar_guias, "alertas": ver_alertas, "agenda": agenda_del_dia,
    "stock_bajo": stock_bajo, "stock": inventario_stock, "reposicion": reposicion_por_proveedor, "transito": compras_en_transito,
    "contingencia": lista_contingencia, "pedido": consultar_pedido, "plan_abastecimiento": plan_abastecimiento, "producto": consultar_producto,
    "indicadores": indicadores_servicio, "proveedores": desempeno_proveedores, "calidad": calidad_de_datos,
}
