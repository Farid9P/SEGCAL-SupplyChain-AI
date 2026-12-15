"""Copiloto conversacional interno para supervisión comercial.

El chat solo enruta consultas y acciones explícitas a las mismas funciones
deterministas usadas por el panel. OpenAI no recibe ni decide estas acciones.
"""
import json
import re
import unicodedata
from datetime import datetime

from . import motor_reglas as mr, notificaciones_internas, consultas_chat, panel

MAX_HISTORIAL = 60
BUSQUEDAS = {
    "buscar_cliente": ("Buscar cliente", "¿Qué cliente quieres buscar? Escribe empresa, RUC o representante."),
    "buscar_cotizacion": ("Buscar cotización", "Escribe el código de la cotización o el nombre de la empresa."),
    "buscar_pedido": ("Buscar pedido", "Escribe el folio PED, la referencia de la OC o el nombre de la empresa."),
    "buscar_stock": ("Consultar stock", "Escribe el código o nombre del producto."),
    "buscar_finanzas": ("Consultar Finanzas", "Escribe la empresa, RUC o representante para consultar Finanzas."),
}


def _norm(texto):
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def _decir(conn, supervisor_id, rol, texto, ahora):
    conn.execute(
        "INSERT INTO mensajes_chat_supervisor(supervisor_id,rol,texto,fecha) VALUES (?,?,?,?)",
        (supervisor_id, rol, str(texto)[:2500], ahora.isoformat(timespec="seconds")),
    )


def _estado(conn, supervisor_id):
    fila = conn.execute(
        "SELECT estado,datos FROM supervisor_chat_estado WHERE supervisor_id=?", (supervisor_id,)
    ).fetchone()
    if not fila:
        return "MENU", {}
    try:
        datos = json.loads(fila["datos"] or "{}")
    except (TypeError, ValueError):
        datos = {}
    return fila["estado"], datos


def _guardar(conn, supervisor_id, estado, datos=None):
    conn.execute(
        "INSERT INTO supervisor_chat_estado(supervisor_id,estado,datos) VALUES (?,?,?) "
        "ON CONFLICT(supervisor_id) DO UPDATE SET estado=excluded.estado,datos=excluded.datos",
        (supervisor_id, estado, json.dumps(datos or {}, ensure_ascii=False)),
    )


def iniciar(conn, supervisor_id, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    existe = conn.execute(
        "SELECT 1 FROM mensajes_chat_supervisor WHERE supervisor_id=? LIMIT 1", (supervisor_id,)
    ).fetchone()
    if existe:
        return
    _guardar(conn, supervisor_id, "MENU")
    _decir(
        conn, supervisor_id, "bot",
        "Soy el copiloto de supervisión SEGCAL. Puedo consultar clientes, cotizaciones, "
        "pedidos, stock, bitácora y escalamientos; también registrar decisiones y cambiar "
        "los controles comerciales. Las descargas siguen en sus secciones.", ahora,
    )


def historial(conn, supervisor_id):
    filas = conn.execute(
        "SELECT rol,texto,fecha FROM mensajes_chat_supervisor WHERE supervisor_id=? "
        "ORDER BY id DESC LIMIT ?", (supervisor_id, MAX_HISTORIAL)
    ).fetchall()
    return [dict(f) for f in reversed(filas)]


def opciones(conn, supervisor_id, reposicion_habilitada=False):
    estado, datos = _estado(conn, supervisor_id)
    botones = []
    if estado == "MENU":
        botones = [
            ("escalamientos", "Ver escalamientos"),
            ("reglas", "Controles comerciales"),
            ("bitacora", "Últimos eventos de bitácora"),
            ("notificaciones", "Mis notificaciones"),
        ]
        botones[1:1] = [(accion, nombre) for accion, (nombre, _) in BUSQUEDAS.items()]
        if reposicion_habilitada:
            botones.append(("reposicion", "Revisar solicitudes de reposición"))
        return {"estado": estado, "botones": botones,
                "texto": "Ej.: cotizaciones de ACME · pedido PED-0001 · stock GNL26-T8 · cliente ACME"}
    if estado == "BUSCAR":
        accion = datos.get("accion")
        if accion == "buscar_cotizacion":
            botones.append(("cotizaciones_recientes", "Ver cotizaciones recientes"))
        elif accion == "buscar_pedido":
            botones.append(("pedidos_recientes", "Ver pedidos recientes"))
        return {"estado": estado, "botones": botones + [("menu", "Volver al menú")],
                "texto": BUSQUEDAS.get(accion, ("", "Escribe tu búsqueda."))[1]}
    if estado == "ESCALAMIENTOS":
        for e in datos.get("escalamientos", [])[:10]:
            botones.append((f"escalamiento:{e['id']}", f"{e['codigo']} · {e['tipo']} · {e.get('empresa') or 'Cliente'}"))
    elif estado == "ESCALAMIENTO" and datos.get("escalamiento_id"):
        esc = panel.obtener_escalamiento(conn, datos["escalamiento_id"])
        if esc and esc.get("estado") == "ABIERTO":
            for decision in mr.DECISIONES.get(esc["tipo"], ()):
                botones.append((f"decision:{esc['id']}:{decision}", _etiqueta_decision(decision)))
            etiqueta = "Abrir formulario de OC corregida" if esc["tipo"] == "OC_NO_COINCIDE" else "Abrir escalamiento"
            botones.append((f"abrir_escalamiento:{esc['id']}", etiqueta))
        botones.append(("escalamientos", "Volver a escalamientos abiertos"))
    elif estado == "REGLAS":
        controles = mr.controles_comerciales(conn)
        for tipo, nombre in (("DESCUENTO", "Descuentos"), ("CREDITO", "Crédito")):
            nuevo = not controles[tipo]
            botones.append((f"control:{tipo}:{1 if nuevo else 0}",
                            f"{'Habilitar' if nuevo else 'Deshabilitar'} solicitudes de {nombre.lower()}"))
    elif estado == "DIAS_CREDITO":
        for dias in mr.config.CREDITO_DIAS_PERMITIDOS:
            botones.append((f"dias:{dias}", f"Autorizar {dias} días"))
    elif estado == "CLIENTE" and datos.get("cliente_id"):
        botones = [(f"abrir_cliente:{datos['cliente_id']}", "Abrir ficha del cliente"),
                   (f"finanzas:{datos['cliente_id']}", "Consultar señal de Finanzas")]
    elif estado == "RESULTADOS_CLIENTE":
        for cliente_id in datos.get("ids", [])[:6]:
            c = panel.obtener_contacto(conn, cliente_id)
            if c:
                botones.append((f"cliente:{cliente_id}", f"Seleccionar · {c['empresa']}"))
    elif estado == "COTIZACIONES":
        for fila in datos.get("filas", [])[:8]:
            botones.append((f"cotizacion:{fila['id']}", f"{fila['codigo']} · {fila['empresa']} · {fila['estado']}"))
    elif estado == "PEDIDOS":
        for fila in datos.get("filas", [])[:8]:
            botones.append((f"pedido:{fila['id']}", f"{fila['codigo']} · {fila['empresa']} · {fila['estado']}"))
    elif estado == "COTIZACION" and datos.get("cotizacion_id"):
        botones = [(f"abrir_cotizacion:{datos['cotizacion_id']}", "Abrir ficha de cotización")]
    elif estado == "PEDIDO" and datos.get("pedido_id"):
        ped = panel.obtener_pedido_cualquiera(conn, datos["pedido_id"])
        if ped and (ped["estado"] == "ACEPTADO_PARCIAL" or
                    (ped["estado"] == "EN_VALIDACION" and ped.get("motivo") == "ESPERA_REPOSICION")):
            botones.append((f"completar_saldo:{datos['pedido_id']}", "Confirmar completar saldo"))
        botones.append((f"abrir_pedido:{datos['pedido_id']}", "Abrir ficha del pedido"))
    elif estado == "NOTIFICACIONES":
        if datos.get("no_leidas"):
            botones.append(("marcar_notificaciones", "Marcar todas como leídas"))
    botones.append(("menu", "Volver al menú"))
    return {"estado": estado, "botones": botones,
            "texto": "Escribe la consulta o elige una opción. Puedes escribir «menú» para empezar de nuevo."}


def reiniciar(conn, supervisor_id, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    conn.execute("DELETE FROM mensajes_chat_supervisor WHERE supervisor_id=?", (supervisor_id,))
    conn.execute("DELETE FROM supervisor_chat_estado WHERE supervisor_id=?", (supervisor_id,))
    iniciar(conn, supervisor_id, ahora)


def cliente_seleccionado(conn, supervisor_id):
    estado, datos = _estado(conn, supervisor_id)
    return datos.get("cliente_id") if estado == "CLIENTE" else None


def _etiqueta_decision(decision):
    return {
        "APROBAR": "Aprobar · requiere parámetros si aplica",
        "RECHAZAR": "Rechazar · requiere motivo",
        "PROPONER_PARCIAL": "Proponer entrega parcial",
        "PROPONER_ESPERA": "Proponer espera",
        "ATENDER": "Marcar atendido",
    }.get(decision, decision.replace("_", " ").title())


def _resumen_escalamientos(conn, supervisor_id, ahora):
    filas = panel.listar_escalamientos(conn, "ABIERTO")[:10]
    _guardar(conn, supervisor_id, "ESCALAMIENTOS", {"escalamientos": filas})
    if not filas:
        texto = "No hay escalamientos abiertos."
    else:
        texto = "Escalamientos abiertos:\n" + "\n".join(
            f"• {e['codigo']} · {e['tipo']} · {e.get('empresa') or 'Cliente'} · {e.get('motivo') or 'Sin detalle'}"
            for e in filas
        )
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _detalle_escalamiento(conn, supervisor_id, esc_id, ahora):
    esc = panel.obtener_escalamiento(conn, esc_id)
    if not esc or esc.get("estado") != "ABIERTO":
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré un escalamiento abierto con ese código.", ahora)
        return
    _guardar(conn, supervisor_id, "ESCALAMIENTO", {"escalamiento_id": esc_id})
    evidencia = esc.get("evidencia") or {}
    partes = [f"{esc['codigo']} · {esc['tipo']} · {esc.get('empresa') or 'Cliente'}",
              esc.get("motivo") or "Sin motivo registrado."]
    if evidencia:
        resumen = "; ".join(f"{str(k)[:40]}: {str(v)[:100]}" for k, v in list(evidencia.items())[:6])
        partes.append("Evidencia: " + resumen)
    partes.append("Elige una decisión permitida. El motor validará los requisitos y permisos.")
    _decir(conn, supervisor_id, "bot", "\n".join(partes), ahora)


def _buscar_cliente(conn, supervisor_id, q, ahora):
    filas = panel.listar_contactos(conn, q=q)[:6]
    if len(filas) == 1:
        c = panel.obtener_contacto(conn, filas[0]["id"])
        _guardar(conn, supervisor_id, "CLIENTE", {"cliente_id": c["id"]})
        texto = (f"{c['empresa']} · RUC {c.get('ruc') or 'sin registrar'} · "
                 f"representante {c.get('representante') or 'sin registrar'}\n"
                 f"Cotizaciones: {len(c.get('cotizaciones', []))} · Pedidos: {len(c.get('pedidos', []))} · "
                 f"Escalamientos: {len(c.get('escalamientos', []))}.\n"
                 "Puedo abrir su ficha o consultar sus documentos por código.")
        _decir(conn, supervisor_id, "bot", texto, ahora)
        return
    if filas:
        _guardar(conn, supervisor_id, "RESULTADOS_CLIENTE", {"ids": [c["id"] for c in filas]})
        texto = "Encontré estas cuentas:\n" + "\n".join(
            f"• {c['empresa']} · {c.get('representante') or 'sin representante'}"
            for c in filas
        )
    else:
        _guardar(conn, supervisor_id, "MENU")
        texto = "No encontré clientes con ese criterio. Prueba con empresa, RUC o representante."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _buscar_cotizaciones(conn, q, supervisor_id, ahora):
    filas = panel.listar_cotizaciones_todas(conn, q=q or None, solo_ultima=False)[:8]
    _guardar(conn, supervisor_id, "COTIZACIONES", {"filas": [
        {"id": f["id"], "codigo": f["codigo"], "empresa": f["empresa"], "estado": f["estado"]}
        for f in filas
    ]})
    texto = ("Cotizaciones encontradas:\n" + "\n".join(
        f"• {f.get('codigo') or (str(f.get('numero','')) + '-v' + str(f.get('version','')))} · "
        f"{f.get('empresa') or f.get('cliente') or 'Cliente'} · {f.get('estado')} · "
        f"{f.get('total', 0):.2f} sin IGV" for f in filas
    )) if filas else "No encontré cotizaciones con ese criterio."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _buscar_pedidos(conn, q, supervisor_id, ahora):
    filas = panel.listar_pedidos_todos(conn, q=q or None)[:8]
    if filas:
        _guardar(conn, supervisor_id, "PEDIDOS", {"filas": [
            {"id": f["id"], "codigo": f["codigo"], "empresa": f["empresa"], "estado": f["estado"]}
            for f in filas
        ]})
        texto = "Pedidos encontrados:\n" + "\n".join(
            f"• {f.get('codigo')} · OC {f.get('oc_ref') or '—'} · {f.get('empresa') or 'Cliente'} · {f.get('estado')}"
            for f in filas
        )
    else:
        _guardar(conn, supervisor_id, "MENU")
        texto = "No encontré pedidos con ese criterio."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _consultar_stock(conn, supervisor_id, q, ahora, logistica=None):
    productos = mr.listar_catalogo(conn, q or None)[:8]
    if not productos:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré productos con ese criterio.", ahora)
        return
    valores = {}
    if logistica and logistica.habilitado:
        try:
            valores = logistica.consultar_catalogo(productos)
        except Exception:  # la consulta de supervisor no debe tumbar el chat
            valores = {}
    lineas = []
    for p in productos:
        stock = valores.get(p["sku"], {})
        if stock.get("estado") == "DISPONIBLE":
            externo = f"Logística: {stock.get('disponible')} disponible(s)"
        elif stock.get("estado") == "AGOTADO":
            externo = "Logística: agotado"
        else:
            externo = "Logística: no disponible"
        local = conn.execute(
            "SELECT s.fisico,s.separado FROM stock s JOIN productos p ON p.id=s.producto_id WHERE p.sku=?",
            (p["sku"],),
        ).fetchone()
        local_txt = (f"local demo: {local['fisico'] - local['separado']} disponible(s)" if local else "local demo: sin registro")
        lineas.append(f"• {p['descripcion']} · {p.get('talla') or 'única'} · {p['sku']} · {externo} · {local_txt}")
    _guardar(conn, supervisor_id, "MENU")
    _decir(conn, supervisor_id, "bot", "Consulta de stock (solo personal):\n" + "\n".join(lineas), ahora)


def _controles(conn, supervisor_id, ahora):
    c = mr.controles_comerciales(conn)
    _guardar(conn, supervisor_id, "REGLAS")
    texto = ("Controles actuales de solicitudes:\n"
             f"• Descuentos: {'habilitados' if c['DESCUENTO'] else 'deshabilitados'}\n"
             f"• Crédito: {'habilitado' if c['CREDITO'] else 'deshabilitado'}\n"
             "Puedes cambiar cada control con los botones. El cambio queda en la bitácora.")
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _detalle_cotizacion(conn, supervisor_id, cot_id, ahora):
    cot = panel.obtener_cotizacion_cualquiera(conn, cot_id)
    if not cot:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré esa cotización.", ahora)
        return
    _guardar(conn, supervisor_id, "COTIZACION", {"cotizacion_id": cot_id})
    lineas = cot.get("lineas", [])
    resumen = "\n".join(
        f"• {l.get('descripcion')} · {l.get('talla') or 'única'} · {l.get('sku')} · {l.get('cantidad')} u."
        for l in lineas[:12]
    ) or "Sin líneas registradas."
    texto = (f"{cot.get('codigo') or cot.get('numero')} · {cot.get('cliente', {}).get('empresa', 'Cliente')}\n"
             f"Estado: {cot.get('estado')} · Total: S/ {float(cot.get('total') or 0):.2f} sin IGV\n"
             f"Vigencia: {cot.get('vigente_hasta') or 'sin dato'} · Líneas:\n{resumen}")
    if cot.get("pedido_id"):
        texto += f"\nPedido relacionado: PED-{int(cot['pedido_id']):04d}."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _detalle_pedido(conn, supervisor_id, ped_id, ahora):
    ped = panel.obtener_pedido_cualquiera(conn, ped_id)
    if not ped:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré ese pedido.", ahora)
        return
    _guardar(conn, supervisor_id, "PEDIDO", {"pedido_id": ped_id})
    lineas = "\n".join(
        f"• {l.get('descripcion')} · {l.get('talla') or 'única'} · {l.get('cantidad')} u."
        f" (separado {l.get('separado')}; faltante {l.get('faltante')})"
        for l in ped.get("lineas", [])[:12]
    ) or "Sin líneas registradas."
    texto = (f"{ped['codigo']} · OC {ped.get('oc_ref') or '—'} · {ped.get('cliente', {}).get('empresa', 'Cliente')}\n"
             f"Estado comercial: {ped.get('estado')} · Pago: {ped.get('medio_pago') or '—'}\n{lineas}")
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _notificaciones(conn, supervisor_id, ahora):
    filas = notificaciones_internas.listar(conn, supervisor_id, limite=8)
    no_leidas = notificaciones_internas.no_leidas(conn, supervisor_id)
    _guardar(conn, supervisor_id, "NOTIFICACIONES", {"no_leidas": no_leidas})
    texto = ("Tus notificaciones recientes:\n" + "\n".join(
        f"• {'●' if not f['leida'] else '○'} {f.get('titulo')} · {f.get('empresa') or 'Sin cliente'} · {f.get('mensaje')}"
        for f in filas
    )) if filas else "No tienes notificaciones registradas."
    texto += f"\nPendientes de lectura: {no_leidas}."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _consultar_finanzas(conn, supervisor_id, cliente_id, ahora, finanzas):
    c = panel.obtener_contacto(conn, cliente_id)
    if not c:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré ese cliente.", ahora)
        return
    resultado = finanzas(cliente_id, c.get("email", "")) if finanzas else {
        "situacion": "NO_DISPONIBLE", "linea_credito": "NO_AUTORIZADA", "fuente": "NO_DISPONIBLE"
    }
    _guardar(conn, supervisor_id, "CLIENTE", {"cliente_id": cliente_id})
    if resultado.get("fuente") == "NO_DISPONIBLE":
        texto = f"Finanzas no disponible para {c['empresa']}; no se puede confirmar su situación ni crédito."
    else:
        texto = (f"Señal de Finanzas para {c['empresa']}: {resultado.get('situacion')} · "
                 f"línea {resultado.get('linea_credito')} · fuente {resultado.get('fuente')}.")
        if resultado.get("linea_credito") == "ACTIVA":
            texto += (f" Utilizado S/ {resultado.get('utilizado', 0):.2f} de S/ {resultado.get('limite', 0):.2f}; "
                      f"disponible S/ {resultado.get('disponible', 0):.2f}.")
        if resultado.get("cerca_limite"):
            texto += " Está cerca del límite autorizado."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _buscar_finanzas(conn, supervisor_id, q, ahora, finanzas):
    filas = panel.listar_contactos(conn, q=q)[:6]
    if len(filas) == 1:
        _consultar_finanzas(conn, supervisor_id, filas[0]["id"], ahora, finanzas)
    elif filas:
        _guardar(conn, supervisor_id, "RESULTADOS_CLIENTE", {"ids": [f["id"] for f in filas]})
        _decir(conn, supervisor_id, "bot", "Encontré varias cuentas. Selecciona el cliente y luego consulta Finanzas.", ahora)
    else:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "No encontré ese cliente. Indica empresa, RUC o representante.", ahora)


def _bitacora(conn, supervisor_id, q, ahora):
    resultado = panel.bitacora(conn, q=q or None, pagina=1)
    filas = resultado.get("filas", [])[:8]
    _guardar(conn, supervisor_id, "MENU")
    texto = ("Últimos eventos de bitácora:\n" + "\n".join(
        f"• {f.get('fecha')} · {f.get('actor')} · {f.get('accion')} · {f.get('objeto')} · {f.get('resultado')}"
        for f in filas
    )) if filas else "No encontré eventos de bitácora con ese criterio."
    _decir(conn, supervisor_id, "bot", texto, ahora)


def _resolver(conn, supervisor_id, esc_id, decision, nota, params, ahora, inventario):
    r = mr.resolver_escalamiento(
        conn, esc_id, supervisor_id, decision, nota=nota, params=params,
        ahora=ahora, inventario=inventario,
    )
    _guardar(conn, supervisor_id, "MENU")
    if r.get("ok"):
        _decir(conn, supervisor_id, "bot", f"Decisión registrada para ESC-{esc_id:04d}: {decision.replace('_',' ').lower()}.", ahora)
    else:
        _decir(conn, supervisor_id, "bot", f"No se pudo resolver. El motor indica: {r.get('motivo','ERROR')}.", ahora)


def _intentar_decision(conn, supervisor_id, esc_id, decision, ahora, inventario):
    esc = panel.obtener_escalamiento(conn, esc_id)
    if not esc or esc.get("estado") != "ABIERTO" or decision not in mr.DECISIONES.get(esc.get("tipo"), ()):
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot", "Ese escalamiento ya no está abierto o la decisión no corresponde.", ahora)
        return
    if decision == "RECHAZAR":
        _guardar(conn, supervisor_id, "NOTA_RECHAZO", {"escalamiento_id": esc_id, "decision": decision})
        _decir(conn, supervisor_id, "bot", "Escribe el motivo del rechazo. El motor exige una nota para informar al cliente.", ahora)
    elif esc["tipo"] == "DESCUENTO" and decision == "APROBAR":
        _guardar(conn, supervisor_id, "PORCENTAJE", {"escalamiento_id": esc_id, "decision": decision})
        _decir(conn, supervisor_id, "bot", f"¿Qué porcentaje autoriza Gerencia? El motor validará el tope de {mr.config.DESCUENTO_MAX_PCT:g} %.", ahora)
    elif esc["tipo"] == "CREDITO" and decision == "APROBAR":
        _guardar(conn, supervisor_id, "DIAS_CREDITO", {"escalamiento_id": esc_id, "decision": decision})
        _decir(conn, supervisor_id, "bot", f"Elige el plazo autorizado: {', '.join(map(str, mr.config.CREDITO_DIAS_PERMITIDOS))} días.", ahora)
    elif esc["tipo"] == "FECHA_ENTREGA" and decision == "ATENDER":
        _guardar(conn, supervisor_id, "PLAZO_ENTREGA", {"escalamiento_id": esc_id, "decision": decision})
        _decir(conn, supervisor_id, "bot", "Indica un rango orientativo, por ejemplo: 3-5 hábiles. No se registra como garantía.", ahora)
    else:
        _resolver(conn, supervisor_id, esc_id, decision, "", {}, ahora, inventario)


def procesar(conn, supervisor_id, texto=None, accion=None, ahora=None,
             inventario=None, logistica=None, reposicion_habilitada=False, finanzas=None, orientador=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    iniciar(conn, supervisor_id, ahora)
    estado, datos = _estado(conn, supervisor_id)
    if accion:
        accion = str(accion).strip()[:100]
        etiqueta = BUSQUEDAS[accion][0] if accion in BUSQUEDAS else accion.replace("_", " ")
        _decir(conn, supervisor_id, "supervisor", etiqueta, ahora)
        if accion == "menu":
            _guardar(conn, supervisor_id, "MENU")
            _decir(conn, supervisor_id, "bot", "Menú del copiloto de supervisión. ¿Qué revisamos?", ahora)
        elif accion == "escalamientos":
            _resumen_escalamientos(conn, supervisor_id, ahora)
        elif accion == "reglas":
            _controles(conn, supervisor_id, ahora)
        elif accion in BUSQUEDAS:
            _guardar(conn, supervisor_id, "BUSCAR", {"accion": accion})
            _decir(conn, supervisor_id, "bot", BUSQUEDAS[accion][1], ahora)
        elif accion == "cotizaciones_recientes":
            _buscar_cotizaciones(conn, "", supervisor_id, ahora)
        elif accion == "pedidos_recientes":
            _buscar_pedidos(conn, "", supervisor_id, ahora)
        elif accion == "bitacora":
            _bitacora(conn, supervisor_id, None, ahora)
        elif accion == "notificaciones":
            _notificaciones(conn, supervisor_id, ahora)
        elif accion == "marcar_notificaciones":
            notificaciones_internas.marcar_todas_leidas(conn, supervisor_id)
            _notificaciones(conn, supervisor_id, ahora)
        elif accion == "reposicion":
            _guardar(conn, supervisor_id, "MENU")
            respuesta = ("La reposición comercial está desactivada en la configuración." if not reposicion_habilitada
                         else "Las solicitudes se revisan en la sección Stock. Este chat no modifica existencias.")
            _decir(conn, supervisor_id, "bot", respuesta, ahora)
        elif accion.startswith("escalamiento:"):
            try:
                esc_id = int(accion.split(":", 1)[1])
            except ValueError:
                esc_id = 0
            _detalle_escalamiento(conn, supervisor_id, esc_id, ahora)
        elif accion.startswith("abrir_escalamiento:"):
            esc_id = datos.get("escalamiento_id")
            if estado == "ESCALAMIENTO" and esc_id and accion == f"abrir_escalamiento:{esc_id}":
                return {"abrir_escalamiento_id": esc_id}
            _decir(conn, supervisor_id, "bot", "El escalamiento ya no está disponible.", ahora)
        elif accion.startswith("decision:"):
            partes = accion.split(":", 2)
            try:
                esc_id = int(partes[1])
                decision = partes[2].upper()
            except (IndexError, ValueError):
                esc_id, decision = 0, ""
            _intentar_decision(conn, supervisor_id, esc_id, decision, ahora, inventario)
        elif accion.startswith("dias:") and estado == "DIAS_CREDITO":
            try:
                dias = int(accion.split(":", 1)[1])
            except ValueError:
                dias = 0
            _resolver(conn, supervisor_id, int(datos.get("escalamiento_id", 0)), "APROBAR", "",
                      {"dias": dias}, ahora, inventario)
        elif accion.startswith("control:"):
            partes = accion.split(":")
            tipo = partes[1].upper() if len(partes) == 3 else ""
            habilitado = partes[2] == "1" if len(partes) == 3 else False
            resultado = mr.actualizar_control_comercial(conn, supervisor_id, tipo, habilitado, ahora=ahora)
            _controles(conn, supervisor_id, ahora)
            if not resultado.get("ok"):
                _decir(conn, supervisor_id, "bot", "El motor rechazó el cambio de control.", ahora)
        elif accion.startswith("cliente:"):
            try:
                cliente_id = int(accion.split(":", 1)[1])
            except ValueError:
                cliente_id = 0
            c = panel.obtener_contacto(conn, cliente_id)
            if not c:
                _guardar(conn, supervisor_id, "MENU")
                _decir(conn, supervisor_id, "bot", "No encontré ese cliente.", ahora)
            else:
                _guardar(conn, supervisor_id, "CLIENTE", {"cliente_id": cliente_id})
                _decir(conn, supervisor_id, "bot", f"Seleccioné {c['empresa']}. Puedes abrir su ficha para editar datos o subir PDF desde esa atención.", ahora)
        elif accion.startswith("finanzas:"):
            try:
                cliente_id = int(accion.split(":", 1)[1])
            except ValueError:
                cliente_id = 0
            _consultar_finanzas(conn, supervisor_id, cliente_id, ahora, finanzas)
        elif accion.startswith("cotizacion:"):
            try:
                cot_id = int(accion.split(":", 1)[1])
            except ValueError:
                cot_id = 0
            _detalle_cotizacion(conn, supervisor_id, cot_id, ahora)
        elif accion.startswith("pedido:"):
            try:
                pedido_id = int(accion.split(":", 1)[1])
            except ValueError:
                pedido_id = 0
            _detalle_pedido(conn, supervisor_id, pedido_id, ahora)
        elif accion.startswith("abrir_cliente:"):
            try:
                cliente_id = int(accion.split(":", 1)[1])
            except ValueError:
                cliente_id = 0
            if panel.obtener_contacto(conn, cliente_id):
                return {"abrir_cliente_id": cliente_id}
            _decir(conn, supervisor_id, "bot", "Ese cliente ya no está disponible.", ahora)
        elif accion.startswith("abrir_cotizacion:"):
            try:
                cot_id = int(accion.split(":", 1)[1])
            except ValueError:
                cot_id = 0
            if panel.obtener_cotizacion_cualquiera(conn, cot_id):
                return {"abrir_cotizacion_id": cot_id}
            _decir(conn, supervisor_id, "bot", "Esa cotización ya no está disponible.", ahora)
        elif accion.startswith("abrir_pedido:"):
            try:
                pedido_id = int(accion.split(":", 1)[1])
            except ValueError:
                pedido_id = 0
            if panel.obtener_pedido_cualquiera(conn, pedido_id):
                return {"abrir_pedido_id": pedido_id}
            _decir(conn, supervisor_id, "bot", "Ese pedido ya no está disponible.", ahora)
        elif accion.startswith("completar_saldo:") and estado == "PEDIDO":
            try:
                pedido_id = int(accion.split(":", 1)[1])
            except ValueError:
                pedido_id = 0
            resultado = mr.completar_saldo(conn, supervisor_id, pedido_id, ahora=ahora, inventario=inventario)
            _guardar(conn, supervisor_id, "MENU")
            _decir(conn, supervisor_id, "bot", "Saldo completado." if resultado.get("ok") else
                   f"El motor no pudo completar el saldo: {resultado.get('motivo','ERROR')}.", ahora)
        return {"ok": True}

    texto = " ".join((texto or "").split())[:300]
    if not texto:
        return {}
    _decir(conn, supervisor_id, "supervisor", texto, ahora)
    n = _norm(texto)
    consulta = consultas_chat.responder(conn, texto, rol="supervisor",
                                       escalamiento_id=datos.get("escalamiento_id"))
    if consulta is not None:
        _decir(conn, supervisor_id, "bot", consulta, ahora)
        return {"ok": True}
    if n in ("menu", "inicio", "ayuda", "reiniciar"):
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot",
               "Puedo consultar escalamientos, reglas, clientes, cotizaciones, pedidos, stock y bitácora. "
               "Escribe, por ejemplo, «pedido PED-0001» o «stock GNL26-T8».", ahora)
    elif estado == "NOTA_RECHAZO":
        if consultas_chat.es_pregunta(texto):
            _decir(conn, supervisor_id, "bot",
                   "La decisión sigue pendiente. Escribe el motivo para confirmar el rechazo, o consulta el folio en Escalamientos.", ahora)
        else:
            _resolver(conn, supervisor_id, int(datos["escalamiento_id"]), "RECHAZAR", texto, {}, ahora, inventario)
    elif estado == "PORCENTAJE":
        m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(?:%|por ciento)?", n)
        if m:
            pct = float(m.group(1).replace(",", "."))
            _resolver(conn, supervisor_id, int(datos["escalamiento_id"]), "APROBAR", "", {"pct": pct}, ahora, inventario)
        else:
            _decir(conn, supervisor_id, "bot", "Indica solo el porcentaje del caso, por ejemplo «5 %». No se registró una decisión.", ahora)
    elif estado == "DIAS_CREDITO":
        m = re.fullmatch(r"(\d+)\s*(?:d[ií]as?)?", n)
        if m:
            _resolver(conn, supervisor_id, int(datos["escalamiento_id"]), "APROBAR", "",
                      {"dias": int(m.group(1))}, ahora, inventario)
        else:
            _decir(conn, supervisor_id, "bot", "Indica solo el plazo de crédito, por ejemplo «15 días». No se registró una decisión.", ahora)
    elif estado == "PLAZO_ENTREGA":
        m = re.search(r"(\d+)\s*(?:-|a)\s*(\d+)\s*(h[aá]biles|calendario)", n)
        if not m:
            _decir(conn, supervisor_id, "bot", "Formato no reconocido. Escribe, por ejemplo, «3-5 hábiles».", ahora)
        else:
            _resolver(conn, supervisor_id, int(datos["escalamiento_id"]), "ATENDER", "",
                      {"plazo_min_dias": int(m.group(1)), "plazo_max_dias": int(m.group(2)),
                       "plazo_unidad": "hábiles" if m.group(3).startswith("h") else "calendario"}, ahora, inventario)
    elif estado == "BUSCAR":
        accion = datos.get("accion")
        if accion == "buscar_cliente":
            _buscar_cliente(conn, supervisor_id, texto, ahora)
        elif accion == "buscar_cotizacion":
            _buscar_cotizaciones(conn, texto, supervisor_id, ahora)
        elif accion == "buscar_pedido":
            _buscar_pedidos(conn, texto, supervisor_id, ahora)
        elif accion == "buscar_stock":
            _consultar_stock(conn, supervisor_id, texto, ahora, logistica)
        elif accion == "buscar_finanzas":
            _buscar_finanzas(conn, supervisor_id, texto, ahora, finanzas)
    elif "escalamiento" in n or "pendiente" in n:
        _resumen_escalamientos(conn, supervisor_id, ahora)
    elif ("regla" in n or "descuento" in n or
          ("credito" in n and not any(t in n for t in ("cliente", "finanzas", "moros")))):
        _controles(conn, supervisor_id, ahora)
    elif "bitacora" in n or "eventos" in n:
        _bitacora(conn, supervisor_id, texto if n not in ("bitacora", "eventos") else None, ahora)
    elif "notificacion" in n or "avisos" in n:
        _notificaciones(conn, supervisor_id, ahora)
    elif "stock" in n or "inventario" in n:
        q = re.sub(r"^(?:consulta|consultar|ver|revisar)?\s*(?:el\s+)?(?:stock|inventario)\s*(?:de|del|para)?\s*", "", texto, flags=re.I).strip()
        _consultar_stock(conn, supervisor_id, q, ahora, logistica)
    elif "cotizacion" in n or "cotización" in texto.lower():
        q = re.sub(r"^(?:ver|buscar|consultar)?\s*(?:las?\s+)?cotizaciones?\s*(?:de|del|para)?\s*", "", texto, flags=re.I).strip()
        _buscar_cotizaciones(conn, q, supervisor_id, ahora)
    elif "pedido" in n or re.search(r"\bPED-\d+\b", texto, re.I):
        q = re.sub(r"^(?:ver|buscar|consultar)?\s*(?:los?\s+)?pedidos?\s*(?:de|del|para)?\s*", "", texto, flags=re.I).strip()
        _buscar_pedidos(conn, q, supervisor_id, ahora)
    elif "finanzas" in n or "moros" in n or "credito del cliente" in n:
        q = re.sub(r"^(?:consulta(?:r)?|ver|revisar)?\s*(?:la\s+)?(?:señal\s+de\s+)?(?:finanzas|morosidad|cr[eé]dito)\s*(?:(?:de|del|para)\s+)?(?:\bcliente\b|\bempresa\b)?\s*", "", texto, flags=re.I).strip()
        if not q and datos.get("cliente_id"):
            _consultar_finanzas(conn, supervisor_id, int(datos["cliente_id"]), ahora, finanzas)
        elif not q:
            _guardar(conn, supervisor_id, "MENU")
            _decir(conn, supervisor_id, "bot", "Indica la empresa, RUC o representante para consultar su señal de Finanzas.", ahora)
        else:
            _buscar_finanzas(conn, supervisor_id, q, ahora, finanzas)
    elif "cliente" in n or "contacto" in n:
        q = re.sub(r"^(?:ver|buscar|consultar)?\s*(?:el\s+)?(?:cliente|contacto)s?\s*(?:de|del|para)?\s*", "", texto, flags=re.I).strip()
        _buscar_cliente(conn, supervisor_id, q, ahora)
    elif "reposicion" in n:
        _guardar(conn, supervisor_id, "MENU")
        texto_bot = ("La reposición comercial está desactivada en la configuración." if not reposicion_habilitada
                     else "Puedes revisar las solicitudes en Stock; el chat no modifica inventario.")
        _decir(conn, supervisor_id, "bot", texto_bot, ahora)
    elif orientador and consultas_chat.es_pregunta(texto):
        _decir(conn, supervisor_id, "bot", orientador(texto, "supervisor"), ahora)
    else:
        _guardar(conn, supervisor_id, "MENU")
        _decir(conn, supervisor_id, "bot",
               "No encontré a qué registro corresponde la consulta. Indica un folio (ESC, COT o PED), "
               "el código de producto para stock o el nombre de la empresa para Finanzas. "
               "También puedes revisar la bandeja de Escalamientos o abrir la ficha del cliente.", ahora)
    return {"ok": True}
