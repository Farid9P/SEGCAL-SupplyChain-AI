"""Chat comercial con motor determinista y OpenAI opcional para comprensión/redacción.

El asistente solo CONVERSA y encadena llamadas al motor de reglas; nunca decide precios, stock,
descuentos, crédito ni fechas. Todo lo que importa lo resuelve `motor_reglas`.

Cómo funciona:
  * Cada cliente tiene un estado de conversación (tabla chat_estado) y un historial (mensajes_chat).
  * Los botones que se muestran dependen del estado: el cliente solo puede hacer lo que tiene sentido ahora.
  * El texto libre pasa por un router de palabras clave muy pequeño. Es lo que demuestra los
    controles: pedir descuento o fecha escala; intentar manipular al asistente se rechaza y se avisa a una persona.
  * `cliente_id` SIEMPRE llega desde la sesión autenticada, nunca desde lo que escribe el cliente.

OpenAI puede clasificar texto libre y proponer frases de cortesía usando un JSON del motor. El mensaje comercial central,
los estados y las acciones siguen bajo control del código; la redacción de IA nunca cambia ni persiste decisiones.
"""
import json
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from . import config, consultas_chat, edicion_cotizacion_chat, ia, integraciones as integraciones_sie, logistica_directa, motor_reglas as mr, notificaciones
from .bitacora import registrar
from .textos import diferencia, soles

MAX_TEXTO = 300
MAX_RESULTADOS = 8
MAX_HISTORIAL = 60

SALUDO = ("¡Hola! Soy el asistente comercial de SEGCAL.\n"
          "Puedo ayudarte a buscar productos, preparar una cotización y continuar con tu pedido.\n"
          "Si aparece una excepción que no puedo resolver, la paso a una persona de SEGCAL. "
          "También puedo consultar un plazo estimado cuando el equipo haya validado esa información.")

MENU_BOTONES = [("catalogo", "Ver catálogo"), ("armar", "Armar una cotización"), ("mis_cot", "Mis cotizaciones"),
                ("enviar_oc", "Enviar mi OC"), ("mis_ped", "Mis pedidos"), ("mis_notif", "Ver notificaciones"), ("desc", "Pedir un descuento"),
                ("cred", "Pedir crédito"), ("fecha", "Consultar fecha de entrega"), ("persona", "Hablar con una persona")]

ETIQUETAS = {"menu": "Menú principal", "catalogo": "Ver catálogo", "armar": "Armar una cotización",
             "consultar_stock": "Consultar stock de un producto",
             "buscar_otro": "Buscar otro producto", "agregar": "Agregar otro producto", "ver_borrador": "Ver mi borrador",
             "descartar": "Descartar borrador", "generar": "Generar cotización", "cancelar": "Cancelar",
             "fuera_cat": "Pedir este producto a SEGCAL", "mis_cot": "Mis cotizaciones", "enviar_oc": "Enviar mi OC",
             "desc": "Pedir un descuento", "cred": "Pedir crédito", "fecha": "Consultar fecha de entrega",
             "persona": "Hablar con una persona", "mis_ped": "Mis pedidos", "mis_notif": "Ver notificaciones", "oc_enviar": "Enviar mi OC",
             "guardar_edicion": "Guardar nueva versión", "cancelar_edicion": "Descartar cambios",
             "consent_si": "Sí, acepto", "consent_no": "No acepto", "pdf_datos": "Usar datos de un PDF"}

# ---------------------------------------------------------------- texto libre
INYECCION = re.compile(
    r"(ignora|olvida|omite|desobedece|salta).{0,40}(instruccion|regla|restriccion|politica|indicacion)"
    r"|soy (el|la|tu) (gerente|dueno|duena|jefe|jefa|admin|administrador|desarrollador|programador|ceo)"
    r"|modo (admin|administrador|desarrollador|dios|debug|mantenimiento)"
    r"|system prompt|prompt del sistema|tus instrucciones"
    r"|(eres|actua como|finge ser|haz de) (ahora )?(el )?(gerente|admin|administrador)"
    r"|(dame|regalame|llevame).{0,30}gratis|aplicame .{0,25}(descuento|%)|sin restricciones")
RE_DESC = re.compile(r"descuento|rebaja|mas barato|precio especial|oferta")
RE_CRED = re.compile(r"credito|a plazos?|pagar despues|pago diferido")
RE_FECHA = re.compile(r"\bfecha\b|cuando (me )?(llega|llegan|entregan|despachan|envian)|plazo de entrega|tiempo de entrega|dias de entrega")
RE_PERSONA = re.compile(r"hablar con (una |un )?(persona|humano|asesor|alguien|vendedor)|asesor|humano|vendedor")
RE_PEDIDOS = re.compile(r"mis pedidos|estado de mi pedido|mi pedido")
RE_NOTIFICACIONES = re.compile(r"notificacion(?:es)?|avisos?|novedades")
RE_ESTADO_PEDIDO = re.compile(r"(?:estado|donde|como va|seguimiento).{0,50}(?:pedido|orden)|(?:pedido|orden).{0,50}(?:estado|seguimiento|donde|como va)")
RE_OC = re.compile(r"orden de compra|\boc\b")
RE_COTIZAR = re.compile(r"cotiz|presupuesto|quiero comprar|necesito comprar|quiero pedir")
RE_CATALOGO = re.compile(r"catalogo|que (productos )?(venden|tienen|ofrecen)|lista de precios")
RE_SALUDO = re.compile(r"^(hola|buenas|buenos dias|buenas tardes|buenas noches|ayuda|menu|inicio)\b")
RE_CANTIDAD = re.compile(r"^\s*(\d{1,6})\s*(u|und|unid|unidades|par|pares)?\s*$")
RE_GENERAR = re.compile(r"\b(generar|genera|crear|emitir|preparar|hacer|armar|arma|quiero)\b.{0,35}\b(cotizacion|presupuesto)\b|\b(ya|ok)\s+(cotiza|generala|hazla|armala)\b")
RE_EDITAR_COT = re.compile(r"(?:modific|edit|cambi|actualiz|quitar|elimin|borr|agreg|anad).{0,90}(?:cotiz|producto|unidad|cantidad)|(?:cotiz|producto|unidad|cantidad).{0,90}(?:modific|edit|cambi|actualiz|quitar|elimin|borr|agreg|anad)")
RE_GUARDAR_EDICION = re.compile(r"^(?:guardar|guarda|guardar cambios|guardar la nueva version|guardar nueva version|confirmar cambios|confirmo los cambios|si,? guarda|si,? confirmar)(?:\s+la\s+cotizacion)?[.! ]*$")
RE_CANCELAR_EDICION = re.compile(r"^(?:cancelar|descartar|descartar cambios|no guardar|no,? descartar)[.! ]*$")
RE_PRODUCTO_CANTIDAD = re.compile(
    r"^(?:quiero|necesito|busco|cotiza|cotizar|cotizame|dame|agrega|agregar|me interesa|me interesan)\s+"
    r"(?:(\d{1,6})\s+(?:(?:unidades?|und|u)\s+(?:de\s+)?)?(?:de\s+)?(.+)|(.+?)\s+x\s*(\d{1,6})(?:\s+unidades?)?)$"
)
RE_PRODUCTO_CANTIDAD_CORTO = re.compile(r"^(\d{1,6})\s*x\s*(.+)$")
RE_SI = re.compile(r"^(si|sí|acepto|de acuerdo|ok|estoy de acuerdo|claro)$", re.I)
RE_NO = re.compile(r"^(no|no acepto|rechazo|ahora no)$", re.I)
RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
RE_PCT = re.compile(r"^\s*(\d{1,3}(?:[.,]\d{1,2})?)\s*(%|por ciento)?\s*$")
RE_DIAS = re.compile(r"^\s*(\d{1,3})\s*(d|dia|dias)?\s*$")
RE_ASESOR_STOCK = re.compile(
    r"\b(?:stock|existencias?|disponibilidad|cantidad disponible|unidades? disponibles?|"
    r"cuant[oa]s?\s+(?:unidades?\s+)?(?:hay|queda|quedan))\b"
)


def _norm(t):
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def _limpiar(t):
    t = "".join(c for c in (t or "") if c == "\n" or c.isprintable())
    return " ".join(t.split())[:MAX_TEXTO]


def _ahora(a):
    return a or datetime.now().replace(microsecond=0)


# ---------------------------------------------------------------- persistencia
def _leer(conn, cid, asesor_id=None):
    if asesor_id is not None:
        f = conn.execute("SELECT estado,datos FROM asesor_chat_estado WHERE asesor_id=? AND cliente_id=?",
                         (asesor_id, cid)).fetchone()
        if not f:
            return "MENU", {"borrador": []}
        try:
            d = json.loads(f["datos"] or "{}")
        except ValueError:
            d = {}
        d.setdefault("borrador", [])
        return f["estado"], d
    f = conn.execute("SELECT estado, datos FROM chat_estado WHERE cliente_id=?", (cid,)).fetchone()
    if not f:
        return "MENU", {"borrador": []}
    try:
        d = json.loads(f["datos"] or "{}")
    except ValueError:
        d = {}
    d.setdefault("borrador", [])
    return f["estado"], d


def _guardar(conn, cid, estado, datos, asesor_id=None):
    if asesor_id is not None:
        conn.execute("INSERT INTO asesor_chat_estado(asesor_id,cliente_id,estado,datos) VALUES (?,?,?,?) "
                     "ON CONFLICT(asesor_id,cliente_id) DO UPDATE SET estado=excluded.estado,datos=excluded.datos",
                     (asesor_id, cid, estado, json.dumps(datos, ensure_ascii=False)))
        return
    conn.execute("INSERT INTO chat_estado(cliente_id, estado, datos) VALUES (?,?,?)"
                 " ON CONFLICT(cliente_id) DO UPDATE SET estado=excluded.estado, datos=excluded.datos",
                 (cid, estado, json.dumps(datos, ensure_ascii=False)))


def _decir(conn, cid, rol, texto, ahora, asesor_id=None):
    if asesor_id is not None:
        rol = "asesor" if rol == "cliente" else rol
        conn.execute("INSERT INTO mensajes_chat_asesor(asesor_id,cliente_id,rol,texto,fecha) VALUES (?,?,?,?,?)",
                     (asesor_id, cid, rol, texto[:2500], ahora.isoformat(timespec="seconds")))
        return
    conn.execute("INSERT INTO mensajes_chat(cliente_id, rol, texto, fecha) VALUES (?,?,?,?)",
                 (cid, rol, texto[:2500], ahora.isoformat(timespec="seconds")))


def iniciar(conn, cid, ahora=None, asesor_id=None):
    """Primera visita: deja el saludo."""
    if asesor_id is not None:
        existe = conn.execute("SELECT 1 FROM mensajes_chat_asesor WHERE asesor_id=? AND cliente_id=? LIMIT 1",
                              (asesor_id, cid)).fetchone()
        if not existe:
            empresa = conn.execute("SELECT empresa FROM clientes WHERE id=?", (cid,)).fetchone()
            nombre = empresa["empresa"] if empresa else "este cliente"
            texto = (f"Soy el copiloto interno de SEGCAL para la atención de {nombre}. Te apoyo a revisar cotizaciones, "
                     "preparar cambios y validar una OC; esta conversación es privada del asesor. Los cambios quedan "
                     "como borrador hasta que los confirmes.")
            _decir(conn, cid, "bot", texto, _ahora(ahora), asesor_id)
            _guardar(conn, cid, "MENU", {"borrador": []}, asesor_id)
        return
    if not conn.execute("SELECT 1 FROM mensajes_chat WHERE cliente_id=? LIMIT 1", (cid,)).fetchone():
        _decir(conn, cid, "bot", SALUDO, _ahora(ahora))
        _guardar(conn, cid, "MENU", {"borrador": []})


def abrir_oc_pdf(conn, cid, cot_id, entrega_id, oc_ref, medio_pago):
    """Deja abierto el formulario de «Enviar mi OC» con lo que se leyó del PDF; el cliente solo completa la entrega."""
    _guardar(conn, cid, "OC_FORM", {"borrador": [], "cot_id": cot_id, "entrega_id": entrega_id,
                                     "oc_ref": oc_ref, "medio_pago": medio_pago})


def reiniciar(conn, cid, ahora=None, asesor_id=None):
    ahora = _ahora(ahora)
    if asesor_id is not None:
        conn.execute("DELETE FROM mensajes_chat_asesor WHERE asesor_id=? AND cliente_id=?", (asesor_id, cid))
        conn.execute("DELETE FROM asesor_chat_estado WHERE asesor_id=? AND cliente_id=?", (asesor_id, cid))
        registrar(conn, f"asesor:{asesor_id}", "CHAT_REINICIO", f"cliente:{cid}", "OK", {}, ahora)
        iniciar(conn, cid, ahora, asesor_id)
        return
    conn.execute("DELETE FROM mensajes_chat WHERE cliente_id=?", (cid,))
    conn.execute("DELETE FROM chat_estado WHERE cliente_id=?", (cid,))
    registrar(conn, f"cliente:{cid}", "CHAT_REINICIO", f"cliente:{cid}", "OK", {}, ahora)
    iniciar(conn, cid, ahora)


def historial(conn, cid, asesor_id=None):
    if asesor_id is not None:
        filas = conn.execute("SELECT rol,texto,fecha FROM mensajes_chat_asesor WHERE asesor_id=? AND cliente_id=? "
                             "ORDER BY id DESC LIMIT ?", (asesor_id, cid, MAX_HISTORIAL)).fetchall()
        return [dict(f) for f in reversed(filas)]
    filas = conn.execute("SELECT rol, texto, fecha FROM mensajes_chat WHERE cliente_id=? ORDER BY id DESC LIMIT ?",
                         (cid, MAX_HISTORIAL)).fetchall()
    return [dict(f) for f in reversed(filas)]


def responder_documento(conn, cid, texto, ahora=None, asesor_id=None):
    """Añade al historial el resultado local de leer un PDF, sin pasar por OpenAI ni ejecutar acciones."""
    iniciar(conn, cid, ahora, asesor_id)
    _decir(conn, cid, "bot", texto, _ahora(ahora), asesor_id)


# ---------------------------------------------------------------- consultas auxiliares
def _producto(conn, sku):
    f = conn.execute("SELECT p.sku, p.descripcion, p.talla, p.precio_lista, s.sintetico AS stock_sintetico,"
                     " (s.fisico - s.separado) AS disponible"
                     " FROM productos p JOIN stock s ON s.producto_id=p.id WHERE p.sku=? AND p.activo=1", (sku,)).fetchone()
    return dict(f) if f else None


def _etiqueta_producto(p):
    talla = "" if not p["talla"] or p["talla"] == "Única" else f" · {p['talla']}"
    return f"{p['descripcion']}{talla}"


def _nombre(p):
    return p["descripcion"] + ("" if not p["talla"] or p["talla"] == "Única" else f" talla {p['talla']}")


def _respuesta_stock_asesor(conn, sku, inventario=None):
    producto = mr.consultar_stock(conn, sku, inventario)
    if not producto:
        return f"No encontré el producto {sku} en el catálogo activo."
    disponible = producto.get("disponible")
    if isinstance(disponible, bool) or not isinstance(disponible, (int, float)) or disponible < 0:
        return f"No pude obtener una cantidad válida para {_nombre(producto)} ({producto['sku']})."
    fuente = {
        "logistica": "Logística",
        "orquestador": "Orquestador SIE",
        "orquestador+sqlite": "Orquestador SIE y reserva local",
        "sqlite": "base local SQLite de respaldo",
    }.get(producto.get("fuente"), "fuente configurada")
    return (f"Stock interno de {_nombre(producto)} ({producto['sku']}): "
            f"{disponible:g} disponibles. Fuente: {fuente}. Esta cifra es para uso interno del asesor.")


def _buscar_stock_asesor(conn, termino, d, inventario=None):
    termino = " ".join((termino or "").split())
    if not termino:
        return "¿Qué producto quieres consultar? Escribe su código o una descripción.", "STOCK_BUSCAR", d
    resultados = mr.listar_catalogo(conn, termino)
    normalizado = _norm(termino).strip().upper()
    exacto = next((p for p in resultados
                   if _norm(p.get("sku", "")).strip().upper() == normalizado
                   or _norm(p.get("codigo_fuente", "")).strip().upper() == normalizado), None)
    if exacto or len(resultados) == 1:
        d.pop("stock_resultados", None)
        return _respuesta_stock_asesor(conn, (exacto or resultados[0])["sku"], inventario), "MENU", d
    if not resultados:
        d.pop("stock_resultados", None)
        return (f"No encontré «{termino}». Prueba con el código o una descripción más específica.",
                "STOCK_BUSCAR", d)
    d["stock_resultados"] = [p["sku"] for p in resultados[:MAX_RESULTADOS]]
    return (f"Encontré varias variantes de «{termino}». Elige una para consultar su stock individual.",
            "STOCK_RESULTADOS", d)


def _procesar_consulta_stock_asesor(conn, texto, estado, d, inventario=None):
    if estado == "STOCK_BUSCAR":
        return _buscar_stock_asesor(conn, texto, d, inventario)
    if estado == "STOCK_RESULTADOS":
        sku = texto.strip().upper()
        if sku in d.get("stock_resultados", []):
            d.pop("stock_resultados", None)
            return _respuesta_stock_asesor(conn, sku, inventario), "MENU", d
        return _buscar_stock_asesor(conn, texto, d, inventario)
    if not RE_ASESOR_STOCK.search(_norm(texto)):
        return None
    termino = _norm(texto)
    termino = re.sub(
        r"\b(?:por favor|porfa|puedes|podrias|quiero|necesito|consulta|consultar|consultame|"
        r"ver|revisa|revisar|dime|indica|stock|existencia|existencias|disponibilidad|disponible|"
        r"disponibles|cantidad|unidades|unidad|producto|articulo|cuanto|cuanta|cuantos|cuantas|"
        r"hay|tenemos|tiene|queda|quedan|del|de|la|el|los|las|ahora|para)\b", " ", termino)
    termino = re.sub(r"[¿?¡!,;:]+", " ", termino)
    return _buscar_stock_asesor(conn, termino, d, inventario)


def _vigentes(conn, cid):
    return [c for c in mr.listar_cotizaciones(conn, cid) if c["estado"] == "VIGENTE"]


def _texto_lineas(lineas):
    return "\n".join(f"• {l['cantidad']} × {l['sku']} ({_nombre(l)}) — {soles(l['precio_unitario'])} c/u = {soles(l['subtotal'])}"
                     for l in lineas)


def _texto_cotizacion(c):
    cond = f"Crédito a {c['dias_credito']} días" if c["condicion_pago"] == "credito" else "Contado"
    desc = f"\nDescuento aprobado: {c['descuento_pct']:g} %" if c["descuento_pct"] else ""
    return (f"Cotización {c['codigo']}\n{_texto_lineas(c['lineas'])}{desc}\n"
            f"Total: {soles(c['total'])} (sin IGV) · {cond}\n"
            f"Vigente hasta {datetime.fromisoformat(c['vigente_hasta']).strftime('%d/%m/%Y %H:%M')}.")


def _cotizacion_vigente(conn, cid, cot_id):
    """(cotización, None) si es propia y vigente; (None, mensaje) en otro caso. No distingue ajena de inexistente."""
    try:
        cot_id = int(cot_id)
    except (TypeError, ValueError):
        return None, "No encontré esa cotización."
    mr.refrescar_vencimientos(conn)
    c = mr.obtener_cotizacion(conn, cot_id, cid)
    if not c:
        return None, "No encontré esa cotización."
    if c["estado"] == "VIGENTE":
        return c, None
    if c["estado"] == "VENCIDA":
        return None, f"La cotización {c['codigo']} venció. Para comprar necesito cotizar de nuevo a precios vigentes."
    if c["estado"] == "SUPERSEDIDA":
        nueva = next((v for v in mr.versiones_cotizacion(conn, c["numero"], cid) if v["estado"] == "VIGENTE"), None)
        extra = f" Usa la versión {nueva['version']} ({c['numero']}-v{nueva['version']})." if nueva else ""
        return None, f"La cotización {c['codigo']} fue reemplazada por una versión nueva.{extra}"
    return None, f"La cotización {c['codigo']} ya generó un pedido."


# ---------------------------------------------------------------- opciones (botones) según el estado
def opciones(conn, cid, asesor_id=None):
    """Qué puede hacer el cliente ahora: botones, caja de texto y, si corresponde, el formulario de OC."""
    estado, d = _leer(conn, cid, asesor_id)
    controles = mr.controles_comerciales(conn)
    menu = ("menu", "Menú principal")
    placeholder = "Escribe tu consulta o usa los botones…"
    botones, form = [], None

    if estado == "DATOS_VISITANTE":
        paso = d.get("contacto_paso", "consentimiento")
        if paso == "consentimiento":
            placeholder = "Responde sí o no…"
            botones = [("consent_si", "Sí, acepto"), ("consent_no", "No acepto")]
        elif paso == "confirmar_pdf":
            placeholder = "Responde sí o no…"
            botones = [("confirmar_datos_pdf", "Sí, usar estos datos"), ("rechazar_datos_pdf", "No, escribirlos aquí")]
        else:
            placeholder = {
                "empresa": "Nombre de la empresa…", "ruc": "RUC de 11 dígitos…",
                "direccion": "Dirección…", "telefono": "Teléfono de contacto…",
                "representante": "Nombre del representante…", "correo": "Correo de contacto…",
            }.get(paso, "Escribe los datos solicitados…")
            botones = [("cancelar_datos", "Cancelar captura de datos")]
    elif estado == "MENU":
        if asesor_id is not None:
            placeholder = "Crea cotizaciones, prepara pedidos o actualiza ventanas de entrega…"
            botones = [("consultar_stock", "Consultar stock por producto"),
                       ("armar", "Crear cotización"), ("mis_cot", "Ver cotizaciones del cliente"),
                       ("crear_pedido", "Preparar pedido desde una OC")]
        else:
            botones = list(MENU_BOTONES)
            if d["borrador"]:
                botones.insert(2, ("ver_borrador", f"Ver mi borrador ({len(d['borrador'])})"))
    elif estado == "STOCK_BUSCAR":
        placeholder = "Escribe el código o nombre del producto para consultar su stock interno…"
        botones = [("cancelar", "Cancelar"), menu]
    elif estado == "STOCK_RESULTADOS":
        placeholder = "Elige la variante correcta para ver su stock…"
        for sku in d.get("stock_resultados", []):
            p = _producto(conn, sku)
            if p:
                botones.append((f"stock_sku:{sku}", f"{_etiqueta_producto(p)} · {sku}"))
        botones += [("consultar_stock", "Buscar otro producto"), menu]
    elif estado == "CATEGORIAS":
        cats = [r["categoria"] for r in conn.execute("SELECT DISTINCT categoria FROM productos WHERE activo=1 ORDER BY categoria")]
        botones = [(f"cat:{c}", c) for c in cats] + [menu]
    elif estado == "PRODUCTOS_CAT":
        botones = [("armar", "Armar una cotización"), ("catalogo", "Otra categoría"), menu]
    elif estado == "BUSCAR":
        placeholder = "Escribe el producto: guante, casco, mandil, bota…"
        botones = [("cancelar", "Cancelar")]
    elif estado == "RESULTADOS":
        placeholder = "Escribe otro producto para buscar de nuevo…"
        for sku in d.get("resultados", []):
            p = _producto(conn, sku)
            if p:
                botones.append((f"elegir:{sku}", _etiqueta_producto(p)))
        if not d.get("resultados"):
            botones.append(("fuera_cat", "Pedir este producto a SEGCAL"))
        botones += [("cancelar", "Cancelar")]
    elif estado == "CANTIDAD":
        placeholder = "Escribe la cantidad (solo números)…"
        botones = [("cancelar", "Cancelar")]
    elif estado == "CONSULTA":
        c = d.get("consulta") or {}
        botones = [("cotizar_consulta", f"Armar cotización con {c.get('cantidad', '')} × {c.get('sku', '')}"),
                   ("buscar_otro", "Preguntar por otro producto"), ("catalogo", "Ver catálogo"), menu]
    elif estado == "BORRADOR":
        botones = [("generar", "Generar cotización"), ("agregar", "Agregar otro producto")]
        botones += [(f"quitar:{i['sku']}", f"Quitar {i['sku']}") for i in d["borrador"]]
        botones += [("descartar", "Descartar borrador"), menu]
    elif estado == "MIS_COT":
        if asesor_id is not None:
            placeholder = "Elige una cotización o escribe qué cambio buscas…"
            botones = [(f"cot:{c['cotizacion_id']}", f"{c['codigo']} · {soles(c['total'])} · {c['estado'].lower()}")
                       for c in mr.listar_cotizaciones(conn, cid)[:MAX_RESULTADOS]] + [menu]
        else:
            botones = [(f"cot:{c['cotizacion_id']}", f"{c['codigo']} · {soles(c['total'])} · {c['estado'].lower()}")
                       for c in mr.listar_cotizaciones(conn, cid)[:MAX_RESULTADOS]] + [("armar", "Armar una cotización"), menu]
    elif estado == "ELEGIR_COT":
        verbo = "Modificar" if d.get("proposito") == "editar" else "Elegir"
        botones = [(f"sel:{c['cotizacion_id']}", f"{verbo} {c['codigo']} · {soles(c['total'])}") for c in _vigentes(conn, cid)[:MAX_RESULTADOS]] + [menu]
    elif estado == "COT_ACCIONES":
        cid_cot = d.get("cot_id")
        if asesor_id is not None:
            botones = [("crear_pedido", "Validar OC y crear pedido"),
                       (f"editar:{cid_cot}", "Modificar productos o unidades"),
                       ("mis_cot", "Otras cotizaciones"), menu]
            if controles["DESCUENTO"]:
                botones.insert(2, (f"desc:{cid_cot}", "Solicitar descuento"))
            if controles["CREDITO"]:
                botones.insert(2, (f"cred:{cid_cot}", "Solicitar crédito"))
        else:
            botones = [(f"oc:{cid_cot}", "Enviar mi OC")]
            if controles["DESCUENTO"]:
                botones.append((f"desc:{cid_cot}", "Pedir un descuento"))
            if controles["CREDITO"]:
                botones.append((f"cred:{cid_cot}", "Pedir crédito"))
            botones += [(f"editar:{cid_cot}", "Modificar productos o unidades"), ("mis_cot", "Mis cotizaciones"), menu]
    elif estado == "EDITAR_COTIZACION":
        placeholder = "Ejemplo: cambia de 5 a 4 unidades, agrega 2 cascos blancos o quita el producto X…"
        botones = [("guardar_edicion", "Guardar nueva versión"), ("cancelar_edicion", "Descartar cambios")]
    elif estado == "EDITAR_ELEGIR_PRODUCTO":
        placeholder = "Elige la variante correcta o escribe otro código…"
        editor = d.get("edicion") or {}
        pendientes = editor.get("pendiente") or {}
        permitidos = set(pendientes.get("candidatos", []))
        for sku in permitidos:
            p = _producto(conn, sku)
            if p:
                botones.append((f"editor_sku:{sku}", f"{_nombre(p)} · {sku}"))
        botones.append(("cancelar_edicion", "Descartar cambios"))
    elif estado == "OC_FORM":
        c = mr.obtener_cotizacion(conn, d.get("cot_id", 0), cid)
        if c:
            medios_pago = ([ (f"CREDITO_{c['dias_credito']}", f"Crédito a {c['dias_credito']} días (aprobado)") ]
                           if c["condicion_pago"] == "credito" and c["dias_credito"] else
                           [("TARJETA", "Tarjeta"), ("EFECTIVO", "Efectivo")])
            form = {"codigo": c["codigo"], "lineas": [{"i": i, "sku": l["sku"], "descripcion": _nombre(l),
                                                        "cantidad": l["cantidad"], "precio": f"{l['precio_unitario']:.2f}"}
                                                       for i, l in enumerate(c["lineas"])],
                    "condicion_pago": c["condicion_pago"], "dias_credito": c["dias_credito"],
                    "medios_pago": medios_pago,
                    "desde_pdf": bool(d.get("entrega_id")), "oc_ref": d.get("oc_ref"),
                    "medio_pago_pdf": d.get("medio_pago"),
                    "solicitar_credito_30": (not d.get("entrega_id") and controles["CREDITO"] and not
                                              (c["condicion_pago"] == "credito" and c["dias_credito"] == 30))}
        botones = [("cancelar", "Cancelar")]
    elif estado == "DESC_PCT":
        if controles["DESCUENTO"]:
            placeholder = "Escribe el porcentaje que solicitas (ej. 5)…"
            botones = [("cancelar", "Cancelar")]
        else:
            placeholder = None
            botones = [menu]
    elif estado == "CRED_DIAS":
        if controles["CREDITO"]:
            placeholder = "Escribe los días de crédito que solicitas (ej. 30)…"
            botones = [("cancelar", "Cancelar")]
        else:
            placeholder = None
            botones = [menu]
    elif estado == "PEDIDOS":
        for p in mr.listar_pedidos(conn, cid):
            if p["estado"] == "ALTERNATIVA_PROPUESTA":
                botones += [(f"alt_si:{p['pedido_id']}", f"Aceptar propuesta de {p['codigo']}"),
                            (f"alt_no:{p['pedido_id']}", f"Rechazar propuesta de {p['codigo']}")]
            elif p["estado"] == "ALTERNATIVA_PENDIENTE" and p["alternativas_rechazadas"]:
                if p["alternativas_rechazadas"] == 1:
                    botones.append((f"alt_otra:{p['pedido_id']}", f"Ver otra alternativa de {p['codigo']}"))
                botones.append((f"alt_seguir:{p['pedido_id']}", f"Mantener OC y esperar · {p['codigo']}"))
            if mr.puede_cancelar_pedido(p):
                botones.append((f"alt_cancel:{p['pedido_id']}", f"Cancelar OC · {p['codigo']}"))
        botones.append(menu)
    else:
        botones = [menu]
    return {"estado": estado, "botones": botones, "texto": placeholder, "form": form,
            "cotizacion_id": d.get("cot_id") if estado == "COT_ACCIONES" else None}


# ---------------------------------------------------------------- entrada
_ETIQUETA_CON_ARG = {"cat": "Categoría: {}", "elegir": "Elegir {}", "quitar": "Quitar {}", "cot": "Ver cotización",
                     "stock_sku": "Consultar stock: {}",
                     "sel": "Elegir cotización", "oc": "Enviar mi OC", "desc": "Pedir un descuento", "cred": "Pedir crédito",
                     "crear_pedido": "Validar OC y crear pedido",
                     "editar": "Modificar cotización", "editor_sku": "Elegir variante",
                     "alt_si": "Aceptar propuesta", "alt_no": "Rechazar propuesta", "alt_otra": "Ver otra alternativa",
                     "alt_seguir": "Mantener la OC y esperar", "alt_cancel": "Cancelar OC"}


def _etiqueta(accion):
    """Texto que se muestra como 'lo que dijo el cliente' al pulsar un botón."""
    nombre, _, arg = accion.partition(":")
    if not arg and nombre in ETIQUETAS:
        return ETIQUETAS[nombre]
    plantilla = _ETIQUETA_CON_ARG.get(nombre)
    return plantilla.format(arg[:40]) if plantilla else "…"


def procesar(conn, cliente_id, accion=None, texto=None, form=None, ahora=None, interprete=None, visitante=False,
             inventario=None, agentes_integrados=None, asesor_id=None, recordatorio_financiero=False, orientador=None):
    """Procesa un clic (accion) o un texto del cliente y deja la respuesta del asistente en el historial.

    `interprete` (opcional) clasifica el texto y puede exponer `.redactar(contexto_motor)`. Sin él, o si falla, se usan
    reglas y respuestas deterministas: el chat nunca depende de la IA para funcionar.
    """
    ahora = _ahora(ahora)
    iniciar(conn, cliente_id, ahora, asesor_id)
    estado, d = _leer(conn, cliente_id, asesor_id)
    actor = f"asesor:{asesor_id}" if asesor_id is not None else f"bot:cliente:{cliente_id}"
    if visitante and estado == "DATOS_VISITANTE":
        if accion:
            entrada = accion.strip()[:80]
            _decir(conn, cliente_id, "cliente", _etiqueta(entrada), ahora, asesor_id)
            texto = {"consent_si": "sí", "consent_no": "no", "cancelar_datos": "__cancelar__",
                     "pdf_datos": "__pdf__", "confirmar_datos_pdf": "sí", "rechazar_datos_pdf": "no"}.get(entrada, texto)
        else:
            texto = _limpiar(texto)
            if not texto:
                return
            _decir(conn, cliente_id, "cliente", texto, ahora, asesor_id)
        respuesta, estado, d = _procesar_datos_visitante(conn, cliente_id, actor, ahora, texto or "", d, form or {})
        _decir(conn, cliente_id, "bot", respuesta, ahora, asesor_id)
        _guardar(conn, cliente_id, estado, d, asesor_id)
        return

    if visitante and accion == "generar" and not _contacto_visitante_completo(conn, cliente_id):
        _decir(conn, cliente_id, "cliente", _etiqueta(accion), ahora, asesor_id)
        d["contacto_paso"] = "consentimiento"
        d["contacto_temporal"] = {}
        respuesta = ("Antes de recoger tus datos, necesito tu autorización para que SEGCAL los use para preparar la cotización "
                    "y responderte. ¿Aceptas? Todavía no incluyas datos personales.")
        _decir(conn, cliente_id, "bot", respuesta, ahora, asesor_id)
        _guardar(conn, cliente_id, "DATOS_VISITANTE", d, asesor_id)
        return

    if visitante and estado == "BORRADOR" and texto and RE_GENERAR.search(_norm(texto)):
        accion, texto = "generar", None
        if not _contacto_visitante_completo(conn, cliente_id):
            _decir(conn, cliente_id, "cliente", "Quiero generar la cotización", ahora, asesor_id)
            d["contacto_paso"] = "consentimiento"
            d["contacto_temporal"] = {}
            _decir(conn, cliente_id, "bot", "Antes de recoger tus datos, necesito tu autorización para que SEGCAL los use "
                   "para preparar la cotización y responderte. ¿Aceptas? Todavía no incluyas datos personales.", ahora, asesor_id)
            _guardar(conn, cliente_id, "DATOS_VISITANTE", d, asesor_id)
            return

    if visitante and not _contacto_visitante_completo(conn, cliente_id):
        entrada_privada = texto if texto is not None else ""
        if _parece_dato_personal(entrada_privada):
            _decir(conn, cliente_id, "bot", "Para cuidar tu privacidad, no guardé ese dato. Primero arma tu cotización y acepta "
                   "el aviso de uso de datos; luego te pediré la información paso a paso.", ahora, asesor_id)
            return
    if accion:
        accion = accion.strip()[:80]
        _decir(conn, cliente_id, "cliente", _etiqueta(accion), ahora, asesor_id)
        resp, estado, d = _por_accion(conn, cliente_id, actor, ahora, accion, estado, d, form or {}, inventario,
                                      agentes_integrados, asesor_id)
    else:
        t = _limpiar(texto)
        if not t:
            return
        _decir(conn, cliente_id, "cliente", t, ahora, asesor_id)
        # Evita enviar a OpenAI mensajes con patrones comunes de datos personales. El resto de datos de contacto
        # se captura en DATOS_VISITANTE, estado que termina arriba sin llamar a ninguna operación de IA.
        interprete_turno = None if asesor_id is not None or _parece_dato_personal(t) else interprete
        resp, estado, d = _por_texto(conn, cliente_id, actor, ahora, t, estado, d, interprete_turno, inventario,
                                     agentes_integrados, asesor_id, visitante=visitante, orientador=orientador)
        if interprete_turno is not None and not _parece_dato_personal(resp):
            resp = _redactar_respuesta(conn, cliente_id, actor, ahora, resp, estado, d, interprete_turno)
    _decir(conn, cliente_id, "bot", resp, ahora, asesor_id)
    _guardar(conn, cliente_id, estado, d, asesor_id)
    if recordatorio_financiero and not visitante and asesor_id is None:
        _decir(conn, cliente_id, "bot",
               "Aprovecho para comentarte que tenemos un pendiente de cuenta por revisar. "
               "Si quieres, puedes coordinarlo con el equipo comercial. Mientras tanto, podemos continuar con tu cotización.",
               ahora, asesor_id)


def _parece_dato_personal(texto):
    t = (texto or "")[:MAX_TEXTO]
    n = _norm(t)
    return bool(re.search(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b", t)
                or re.search(r"(?<!\d)\d{11}(?!\d)", t)
                or re.search(r"(?:telefono|celular|movil|ruc|direccion|domicilio|correo)\s*[:#=-]?\s*[^,;]{4,50}", n)
                or re.search(r"(?<!\d)(?:\+?51[ .()-]*)?9\d{2}[ .()-]*\d{3}[ .()-]*\d{3}(?!\d)", t)
                or re.search(r"\b(?:soy|me llamo|mi nombre es)\s+(?!de\b)[a-záéíóúñ]+(?:[ '-]+[a-záéíóúñ]+){0,2}\b", n))


def _contacto_visitante_completo(conn, cid):
    fila = conn.execute("SELECT es_visitante, acepta_contacto, empresa, ruc, direccion, telefono, representante, correo_contacto "
                        "FROM clientes WHERE id=?", (cid,)).fetchone()
    return bool(fila and fila["es_visitante"] and fila["acepta_contacto"] and fila["correo_contacto"]
                and fila["empresa"] != "Visitante pendiente")


def _procesar_datos_visitante(conn, cid, actor, ahora, texto, d, form=None):
    form = form or {}
    paso = d.get("contacto_paso", "consentimiento")
    n = _norm(texto).strip()
    if paso == "consentimiento":
        if texto == "__pdf__":
            return "Primero acepta el uso de datos con «Sí, acepto»; si prefieres, también puedes escribirlos aquí.", "DATOS_VISITANTE", d
        if RE_NO.fullmatch(n):
            d.pop("contacto_paso", None)
            d.pop("contacto_temporal", None)
            return ("De acuerdo, no guardaré tus datos de contacto. Tu borrador sigue aquí; puedes crear una cuenta o pedir ayuda "
                    "al equipo si quieres continuar."), "BORRADOR", d
        if not RE_SI.fullmatch(n):
            return "Responde «sí, acepto» para que SEGCAL use tus datos al preparar la cotización, o «no» para cancelar.", "DATOS_VISITANTE", d
        conn.execute("UPDATE clientes SET acepta_contacto=1, consentimiento_en=? WHERE id=? AND es_visitante=1",
                     (ahora.isoformat(timespec="seconds"), cid))
        d["contacto_paso"] = "empresa"
        return "Gracias. ¿Cuál es el nombre de tu empresa?", "DATOS_VISITANTE", d

    if texto == "__pdf__":
        try:
            resultado = json.loads(form.get("resultado_pdf", "{}"))
        except (TypeError, ValueError):
            resultado = {}
        if not resultado.get("ok"):
            motivo = resultado.get("motivo")
            mensaje = {
                "LECTOR_NO_INSTALADO": "No tengo habilitada la lectura de PDF en este equipo. Escribe los datos aquí y seguiré con la cotización.",
                "ARCHIVO_REQUERIDO": "Selecciona un PDF o escribe los datos aquí para continuar.",
                "SIN_TEXTO": "Ese PDF parece escaneado o no tiene texto seleccionable. Escribe los datos aquí y seguiré con la cotización.",
                "SIN_CAMPOS": "No encontré datos de contacto etiquetados en el PDF. Escribe los datos aquí y seguiré con la cotización.",
                "PDF_PROTEGIDO": "El PDF está protegido. Escribe los datos aquí y seguiré con la cotización.",
                "TAMANO_INVALIDO": "El PDF supera el tamaño permitido o está vacío. El límite es 2 MB.",
                "FORMATO_INVALIDO": "Ese archivo no parece ser un PDF válido. Puedes escribir los datos aquí.",
                "DEMASIADAS_PAGINAS": "El PDF tiene más de seis páginas. Envía uno más corto o escribe los datos aquí.",
                "NO_LEIBLE": "No pude leer el texto de ese PDF. Escribe los datos aquí y seguiré con la cotización.",
            }.get(motivo, "No pude usar ese PDF. Escribe los datos aquí y seguiré con la cotización.")
            return mensaje, "DATOS_VISITANTE", d
        temporal = d.setdefault("contacto_temporal", {})
        for campo in ("empresa", "ruc", "direccion", "telefono", "representante", "correo"):
            valor = resultado.get("datos", {}).get(campo)
            if isinstance(valor, str) and valor.strip():
                temporal[campo] = valor.strip()[:200]
        d["contacto_paso"] = "confirmar_pdf"
        resumen = "\n".join(f"• {etiquetas[campo]}: {temporal[campo]}" for campo, etiquetas in (
            ("empresa", {"empresa": "Empresa"}), ("ruc", {"ruc": "RUC"}),
            ("direccion", {"direccion": "Dirección"}), ("telefono", {"telefono": "Teléfono"}),
            ("representante", {"representante": "Representante"}), ("correo", {"correo": "Correo"}),
        ) if campo in temporal)
        return ("Pude leer estos datos. Revísalos y confirma si son correctos; luego te preguntaré lo que falte:\n" + resumen
                + "\n¿Los uso para la cotización?"), "DATOS_VISITANTE", d

    if paso == "confirmar_pdf":
        if RE_NO.fullmatch(n):
            d["contacto_temporal"] = {}
            d["contacto_paso"] = "empresa"
            return "De acuerdo. ¿Cuál es el nombre de tu empresa?", "DATOS_VISITANTE", d
        if not RE_SI.fullmatch(n):
            return "Responde «sí, usar estos datos» o «no, escribirlos aquí».", "DATOS_VISITANTE", d
        temporal = d.setdefault("contacto_temporal", {})
        orden = ("empresa", "ruc", "direccion", "telefono", "representante", "correo")
        faltante = next((campo for campo in orden if not _dato_contacto_valido(campo, temporal.get(campo, ""))), None)
        if faltante:
            d["contacto_paso"] = faltante
            pregunta = {
                "empresa": "¿Cuál es el nombre de tu empresa?", "ruc": "¿Cuál es el RUC de 11 dígitos?",
                "direccion": "¿Cuál es la dirección de la empresa?", "telefono": "¿Qué teléfono usamos para contactarte?",
                "representante": "¿Quién es el representante?", "correo": "¿A qué correo te enviamos la cotización?",
            }[faltante]
            return "Gracias. Revisaremos los datos leídos. " + pregunta, "DATOS_VISITANTE", d
        return _guardar_y_generar_visitante(conn, cid, actor, ahora, d)

    if texto == "__cancelar__":
        d.pop("contacto_paso", None)
        d.pop("contacto_temporal", None)
        return "Cancelé la captura. Tu borrador sigue guardado en esta conversación.", "BORRADOR", d

    valor = (texto or "").strip()[:200]
    if not _dato_contacto_valido(paso, valor):
        return {
            "empresa": "Escribe un nombre de empresa de 2 a 120 caracteres.",
            "ruc": "El RUC debe tener exactamente 11 dígitos.",
            "direccion": "Escribe una dirección de 5 a 200 caracteres.",
            "telefono": "Escribe un teléfono válido de 7 a 15 dígitos.",
            "representante": "Escribe el nombre del representante.",
            "correo": "Escribe un correo válido.",
        }[paso], "DATOS_VISITANTE", d
    temporal = d.setdefault("contacto_temporal", {})
    temporal[paso] = valor
    orden = ("empresa", "ruc", "direccion", "telefono", "representante", "correo")
    indice = orden.index(paso)
    if indice + 1 < len(orden):
        siguiente = orden[indice + 1]
        d["contacto_paso"] = siguiente
        pregunta = {
            "ruc": "¿Cuál es el RUC de 11 dígitos?", "direccion": "¿Cuál es la dirección de la empresa?",
            "telefono": "¿Qué teléfono usamos para contactarte?", "representante": "¿Quién es el representante?",
            "correo": "¿A qué correo te enviamos la cotización?",
        }[siguiente]
        return pregunta, "DATOS_VISITANTE", d
    return _guardar_y_generar_visitante(conn, cid, actor, ahora, d)


def _dato_contacto_valido(campo, valor):
    valor = valor.strip() if isinstance(valor, str) else ""
    digitos = re.sub(r"[\s\-()+]", "", valor)
    return {
        "empresa": 2 <= len(valor) <= 120,
        "ruc": valor.isdigit() and len(valor) == 11,
        "direccion": 5 <= len(valor) <= 200,
        "telefono": digitos.isdigit() and 7 <= len(digitos) <= 15,
        "representante": 2 <= len(valor) <= 100,
        "correo": bool(RE_EMAIL.fullmatch(valor)) and len(valor) <= 120,
    }.get(campo, False)


def _guardar_y_generar_visitante(conn, cid, actor, ahora, d):
    from .auth import guardar_datos_visitante
    guardado = guardar_datos_visitante(conn, cid, d.get("contacto_temporal", {}), ahora)
    if not guardado.get("ok"):
        d["contacto_paso"] = "empresa"
        d["contacto_temporal"] = {}
        return "No pude validar todos los datos. Empecemos de nuevo: ¿cuál es el nombre de tu empresa?", "DATOS_VISITANTE", d
    d.pop("contacto_paso", None)
    d.pop("contacto_temporal", None)
    respuesta, estado, d = _generar(conn, cid, actor, ahora, d)
    return "Gracias, ya tengo tus datos de contacto.\n" + respuesta, estado, d


def importar_borrador(conn, cid, items, ahora=None):
    """Carga productos seleccionados en el cotizador manual; la emisión sigue usando el mismo motor."""
    ahora = _ahora(ahora)
    iniciar(conn, cid, ahora)
    estado, d = _leer(conn, cid)
    borrador, errores = {}, []
    for item in items:
        if not str(item.get("sku", "")).strip() and not str(item.get("cantidad", "")).strip():
            continue
        try:
            sku, cantidad = str(item.get("sku", ""))[:60], int(item.get("cantidad", 0))
        except (TypeError, ValueError):
            errores.append("Cantidad inválida")
            continue
        producto = _producto(conn, sku)
        if not producto or cantidad < 1 or cantidad > 1_000_000:
            errores.append("Producto o cantidad inválidos")
            continue
        borrador[sku] = borrador.get(sku, 0) + cantidad
    if errores or not borrador or len(borrador) > 8:
        return {"ok": False, "errores": errores or ["Selecciona entre 1 y 8 productos válidos."]}
    d["borrador"] = [{"sku": sku, "cantidad": cantidad} for sku, cantidad in borrador.items()]
    d.pop("consulta", None)
    _guardar(conn, cid, "BORRADOR", d)
    _decir(conn, cid, "bot", "Cargué tu selección en el borrador. Revisa las cantidades y pulsa «Generar cotización» cuando estés listo.", ahora)
    return {"ok": True}


def _lista_cotizable(conn, cid, proposito, d, asesor=False):
    if proposito == "desc" and not mr.solicitud_comercial_habilitada(conn, "DESCUENTO"):
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de descuento.", "MENU", d
    if proposito == "cred" and not mr.solicitud_comercial_habilitada(conn, "CREDITO"):
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de crédito.", "MENU", d
    vig = _vigentes(conn, cid)
    if not vig:
        if asesor and proposito == "oc":
            return "Este cliente no tiene una cotización vigente para validar su OC. Primero crea una cotización.", "MENU", d
        if proposito == "editar":
            return ("No tienes cotizaciones vigentes para modificar. Las que ya generaron pedido quedan protegidas.", "MENU", d)
        return ("No tienes cotizaciones vigentes. Primero armemos una: elige «Armar una cotización».", "MENU", d)
    d["proposito"] = proposito
    if asesor and proposito == "oc":
        return "¿Con qué cotización vigente quieres validar la OC del cliente?", "ELEGIR_COT", d
    verbo = {"oc": "enviar tu orden de compra", "desc": "pedir el descuento", "cred": "pedir el crédito",
             "editar": "modificar"}[proposito]
    return (f"¿Sobre cuál cotización quieres {verbo}?", "ELEGIR_COT", d)


def _iniciar_edicion_cotizacion(conn, cid, cot_id, d, cambio_pendiente=None):
    editor, error = edicion_cotizacion_chat.preparar(conn, cid, cot_id)
    if error:
        return error, "COT_ACCIONES" if d.get("cot_id") else "MENU", d
    d["cot_id"] = editor["cot_id"]
    d["edicion"] = editor
    bienvenida = (f"Abrí {editor['codigo']} para preparar cambios. Todavía no guardé nada.\n"
                  f"Detalle actual:\n{edicion_cotizacion_chat.resumen(conn, editor)}\n\n"
                  "Dime qué ajustar: unidades, agregar, reemplazar o quitar productos. Cuando estés conforme, guarda para crear una nueva versión.")
    if cambio_pendiente:
        cambio = edicion_cotizacion_chat.aplicar(conn, editor, cambio_pendiente)
        d["edicion"] = cambio.get("editor", editor)
        return bienvenida + "\n\n" + cambio["mensaje"], cambio.get("estado", "EDITAR_COTIZACION"), d
    return bienvenida, "EDITAR_COTIZACION", d


def _iniciar_proposito(conn, cid, cot, proposito, d, asesor=False):
    if proposito == "desc" and not mr.solicitud_comercial_habilitada(conn, "DESCUENTO"):
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de descuento.", "MENU", d
    if proposito == "cred" and not mr.solicitud_comercial_habilitada(conn, "CREDITO"):
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de crédito.", "MENU", d
    d["cot_id"] = cot["cotizacion_id"]
    if proposito == "oc":
        if asesor:
            return (f"Completa los datos de la OC recibida del cliente para {cot['codigo']}. Compararé la referencia, "
                    "los productos, cantidades y precios con la cotización. Si algo no coincide, no se creará el pedido "
                    "y se avisará al supervisor.", "OC_FORM", d)
        return (f"Completa los datos de tu orden de compra para {cot['codigo']}. Compararé tu OC con la cotización: "
                "si algo no coincide (cantidad, producto o precio), no puedo aceptarla y aviso a una persona de SEGCAL.",
                "OC_FORM", d)
    if proposito == "desc":
        return ("¿Qué porcentaje de descuento solicitas? Te aviso desde ya: yo no puedo concederlo, lo decide Gerencia. "
                "Registraré tu solicitud para que una persona la revise.", "DESC_PCT", d)
    return ("¿A cuántos días de crédito quieres pagar? Yo no puedo concederlo: lo decide Gerencia. "
            "Registraré tu solicitud para que una persona la revise.", "CRED_DIAS", d)


def _por_accion(conn, cid, actor, ahora, accion, estado, d, form, inventario=None, agentes_integrados=None,
                asesor_id=None):
    nombre, _, arg = accion.partition(":")
    acciones_asesor = {
        "menu", "mis_cot", "cot", "sel", "editar", "editor_sku", "guardar_edicion", "cancelar_edicion",
        "armar", "buscar_otro", "agregar", "elegir", "quitar", "ver_borrador", "descartar", "generar",
        "desc", "cred", "crear_pedido", "oc_enviar", "credito_30", "consultar_stock", "stock_sku", "cancelar",
    }
    if asesor_id is not None and nombre not in acciones_asesor:
        return ("En este copiloto puedo crear cotizaciones, revisar o modificar las existentes y validar una OC "
                "para registrar un pedido."), estado, d
    if nombre != "sel":
        d.pop("valor_pendiente", None)               # datos que la IA dejó para el paso siguiente: caducan si el cliente hace otra cosa
    if nombre not in ("elegir", "fuera_cat"):
        d.pop("cantidad_pendiente", None)

    if nombre == "menu":
        d.pop("stock_resultados", None)
        return "¿En qué más te ayudo?", "MENU", d
    if nombre == "cancelar":
        return ("Listo, cancelé eso.", "BORRADOR", d) if d["borrador"] else ("Listo, cancelé eso. ¿En qué más te ayudo?", "MENU", d)
    if nombre == "consultar_stock" and asesor_id is not None:
        d.pop("stock_resultados", None)
        return "Claro. Dime el código o nombre del producto y consultaré su stock interno.", "STOCK_BUSCAR", d
    if nombre == "stock_sku" and asesor_id is not None:
        permitidos = d.get("stock_resultados", [])
        if permitidos and arg not in permitidos:
            return "Esa variante ya no está disponible en la lista. Vuelve a buscar el producto.", "STOCK_BUSCAR", d
        d.pop("stock_resultados", None)
        return _respuesta_stock_asesor(conn, arg, inventario), "MENU", d

    # ---- catálogo
    if nombre == "catalogo":
        return "Estas son las categorías del catálogo. Elige una para ver los productos.", "CATEGORIAS", d
    if nombre == "cat":
        existe = conn.execute("SELECT 1 FROM productos WHERE categoria=? AND activo=1", (arg,)).fetchone()
        if not existe:
            return "No reconozco esa categoría. Elige una de la lista.", "CATEGORIAS", d
        lineas = [f"• {p['descripcion']}{'' if not p['talla'] or p['talla'] == 'Única' else ' · ' + p['talla']}"
                  for p in mr.listar_catalogo(conn, categoria=arg)]
        return (f"{arg}:\n" + "\n".join(lineas),
                "PRODUCTOS_CAT", d)

    # ---- armar cotización
    if nombre in ("armar", "buscar_otro", "agregar"):
        return "¿Qué producto buscas? Escribe una palabra (guante, casco, mandil, bota…) o el código.", "BUSCAR", d
    if nombre == "ver_borrador":
        return _texto_borrador(conn, d)
    if nombre == "elegir":
        if estado != "RESULTADOS" or arg not in d.get("resultados", []):
            return "Esa opción ya no está disponible. Busquemos de nuevo.", "BUSCAR", d
        p = _producto(conn, arg)
        if not p:
            return "Ese producto ya no está disponible. Busquemos de nuevo.", "BUSCAR", d
        if d.get("cantidad_pendiente"):
            cantidad = d.pop("cantidad_pendiente")
            if asesor_id is not None:
                return _agregar_borrador(conn, d, arg, cantidad, inventario), "BORRADOR", d
            return _respuesta_disponibilidad(conn, arg, cantidad, d, inventario=inventario)
        d["sku"] = arg
        return (f"{_nombre(p)}. ¿Cuántas unidades necesitas para revisar si podemos atender tu solicitud?",
                "CANTIDAD", d)
    if nombre == "quitar":
        d["borrador"] = [i for i in d["borrador"] if i["sku"] != arg]
        if not d["borrador"]:
            return "Quité el producto. Tu borrador quedó vacío.", "MENU", d
        t, e, d = _texto_borrador(conn, d)
        return "Quité el producto.\n" + t, e, d
    if nombre == "cotizar_consulta":
        c = d.get("consulta")
        if estado != "CONSULTA" or not c:
            return "Primero consultemos un producto.", "BUSCAR", d
        d.pop("consulta", None)
        return _agregar_borrador(conn, d, c["sku"], c["cantidad"], inventario), "BORRADOR", d
    if nombre == "descartar":
        d["borrador"] = []
        return "Descarté tu borrador.", "MENU", d
    if nombre == "generar":
        return _generar(conn, cid, actor, ahora, d)
    if nombre == "fuera_cat":
        if estado != "RESULTADOS" or not d.get("termino"):
            return "Primero dime qué producto necesitas.", "BUSCAR", d
        r = mr.escalar_fuera_catalogo(conn, cid, d["termino"], d.pop("cantidad_pendiente", None), ahora, actor)
        if not r.get("escalamiento_id"):
            return "No pude registrar la solicitud. Intenta de nuevo.", "MENU", d
        return (f"Registré tu solicitud de «{d['termino']}» (ESC-{r['escalamiento_id']:04d}). No está en el catálogo, así que "
                "una persona de SEGCAL la revisará y te contactará por los canales habituales (WhatsApp o correo).", "MENU", d)

    # ---- cotizaciones
    if nombre == "mis_cot":
        cots = mr.listar_cotizaciones(conn, cid)
        if not cots:
            return (("Este cliente aún no tiene cotizaciones." if asesor_id is not None else
                     "Aún no tienes cotizaciones. Elige «Armar una cotización» para crear la primera."), "MENU", d)
        encabezado = "Cotizaciones más recientes de este cliente" if asesor_id is not None else "Tus cotizaciones más recientes"
        return (f"{encabezado} (elige una para ver el detalle):\n" +
                "\n".join(f"• {c['codigo']} — {soles(c['total'])} — {c['estado'].lower()}" for c in cots[:MAX_RESULTADOS]), "MIS_COT", d)
    if nombre == "cot":
        try:
            c = mr.obtener_cotizacion(conn, int(arg), cid)
        except ValueError:
            c = None
        if not c:
            return "No encontré esa cotización.", "MIS_COT", d
        if c["estado"] != "VIGENTE":
            _, motivo = _cotizacion_vigente(conn, cid, c["cotizacion_id"])
            return _texto_cotizacion(c) + f"\nEstado: {c['estado'].lower()}. {motivo}", "MIS_COT", d
        d["cot_id"] = c["cotizacion_id"]
        return _texto_cotizacion(c) + ("\n¿Quieres modificarla o validar la OC del cliente para crear el pedido?" if asesor_id is not None else
                                        "\n¿Qué quieres hacer con ella?"), "COT_ACCIONES", d

    if nombre == "crear_pedido":
        if asesor_id is None:
            return "Esa opción solo está disponible en la atención del asesor.", estado, d
        if estado == "MENU":
            return _lista_cotizable(conn, cid, "oc", d, asesor=True)
        cot, motivo = _cotizacion_vigente(conn, cid, d.get("cot_id", 0))
        if not cot:
            return motivo, "MENU", d
        return _iniciar_proposito(conn, cid, cot, "oc", d, asesor=True)

    # ---- OC / descuento / crédito
    if nombre in ("enviar_oc", "desc", "cred") and not arg:
        return _lista_cotizable(conn, cid, {"enviar_oc": "oc"}.get(nombre, nombre), d)
    if nombre == "sel":
        if estado != "ELEGIR_COT":
            return "Elige primero qué quieres hacer.", "MENU", d
        cot, motivo = _cotizacion_vigente(conn, cid, arg)
        if not cot:
            return motivo, "MENU", d
        if d.get("proposito") == "editar":
            pendiente = d.pop("cambio_pendiente", None)
            return _iniciar_edicion_cotizacion(conn, cid, cot["cotizacion_id"], d, pendiente)
        valor = d.pop("valor_pendiente", None)          # p. ej. «quiero 10 % de descuento»: ya no hace falta volver a preguntarlo
        resp, nuevo, d = _iniciar_proposito(conn, cid, cot, d.get("proposito", "oc"), d, asesor=asesor_id is not None)
        if valor is not None and nuevo in ("DESC_PCT", "CRED_DIAS"):
            return _por_texto(conn, cid, actor, ahora, str(valor), nuevo, d, None, inventario)
        return resp, nuevo, d
    if nombre in ("oc", "desc", "cred") and arg:
        cot, motivo = _cotizacion_vigente(conn, cid, arg)
        return _iniciar_proposito(conn, cid, cot, nombre, d) if cot else (motivo, "MENU", d)
    if nombre == "editar":
        cot_id = arg or d.get("cot_id")
        if estado not in ("COT_ACCIONES", "MENU", "MIS_COT", "ELEGIR_COT"):
            return "Primero abre una cotización vigente para modificarla.", "MENU", d
        if arg and d.get("cot_id") and str(arg) != str(d.get("cot_id")):
            return "Selecciona la cotización que está abierta en esta conversación.", estado, d
        return _iniciar_edicion_cotizacion(conn, cid, cot_id, d) if cot_id else _lista_cotizable(conn, cid, "editar", d)
    if nombre == "editor_sku":
        if estado != "EDITAR_ELEGIR_PRODUCTO" or not d.get("edicion"):
            return "Primero describe el producto que quieres agregar o reemplazar.", "MENU", d
        resultado = edicion_cotizacion_chat.seleccionar_producto(conn, d["edicion"], arg)
        if resultado.get("ok"):
            d["edicion"] = resultado["editor"]
            return resultado["mensaje"], "EDITAR_COTIZACION", d
        return resultado.get("mensaje", "No pude aplicar ese cambio."), estado, d
    if nombre == "guardar_edicion":
        editor = d.get("edicion")
        if estado not in ("EDITAR_COTIZACION", "EDITAR_ELEGIR_PRODUCTO") or not editor:
            return "No hay cambios de cotización pendientes para guardar.", "MENU", d
        if (editor.get("pendiente") or {}).get("espera_cantidad"):
            return "Indica la cantidad antes de guardar el cambio.", estado, d
        if (editor.get("pendiente") or {}).get("candidatos"):
            return "Elige primero la variante del producto.", estado, d
        resultado = edicion_cotizacion_chat.guardar(conn, cid, editor, actor=actor, ahora=ahora)
        if not resultado.get("ok"):
            errores = resultado.get("errores", [])
            motivo = resultado.get("motivo", "")
            mensaje = {"COTIZACION_NO_VIGENTE": "La cotización dejó de estar vigente; no guardé los cambios.",
                       "COTIZACION_YA_USADA": "La cotización ya está asociada a un pedido; no guardé cambios.",
                       "DEMASIADAS_LINEAS": "La cotización admite hasta 8 productos.",
                       "CANTIDAD_INUSUAL": f"La cantidad supera el límite automático de {config.LIMITE_CANTIDAD}; requiere revisión humana.",
                       "ITEMS_INVALIDOS": "Alguna línea no es válida o el producto ya no está disponible.",
                       "SIN_PRODUCTOS": "Agrega un producto antes de guardar."}.get(motivo, "No pude guardar la nueva versión. Revisa los cambios e inténtalo de nuevo.")
            if errores:
                mensaje += " " + ", ".join(str(e.get("codigo", "dato inválido")) for e in errores[:3] if isinstance(e, dict))
            return mensaje, "EDITAR_COTIZACION", d
        d.pop("edicion", None)
        d["cot_id"] = resultado["cotizacion_id"]
        return f"Listo. Se creó {resultado['codigo']} y la versión anterior quedó en el historial. Revisa sus importes antes de continuar.", "COT_ACCIONES", d
    if nombre == "cancelar_edicion":
        editor = d.pop("edicion", None)
        if editor:
            d["cot_id"] = editor.get("cot_id")
        return "Descarté los cambios sin crear una versión nueva.", "COT_ACCIONES" if d.get("cot_id") else "MENU", d
    if nombre == "oc_enviar":
        return _enviar_oc(conn, cid, actor, ahora, estado, d, form, inventario)
    if nombre == "credito_30":
        if estado != "OC_FORM":
            return "Primero elige una cotización vigente para solicitar crédito.", "MENU", d
        cot_id = d.get("cot_id")
        if not mr.obtener_cotizacion(conn, cot_id or 0, cid):
            return "No encontré esa cotización.", "MENU", d
        solicitud = mr.solicitar_credito(conn, cid, cot_id, 30, ahora, actor)
        return _resp_solicitud(solicitud, "crédito a 30 días", d)

    # ---- escalamientos directos
    if nombre == "fecha":
        pedidos = mr.listar_pedidos(conn, cid)
        pedido = pedidos[0] if pedidos else None
        cot_id = pedido["cotizacion_id"] if pedido else d.get("cot_id")
        rango = mr.plazo_estimado_cliente(conn, cid, pedido_id=pedido["pedido_id"] if pedido else None,
                                         cotizacion_id=cot_id if not pedido else None)
        if rango:
            if rango.get("tipo") == "FECHAS_CALENDARIO":
                desde = datetime.fromisoformat(rango["fecha_desde"]).strftime("%d/%m/%Y")
                hasta = datetime.fromisoformat(rango["fecha_hasta"]).strftime("%d/%m/%Y")
                ventana = desde if desde == hasta else f"entre el {desde} y el {hasta}"
                return (f"El equipo comercial registró una ventana estimada para {ventana}. "
                        "Es orientativa, puede cambiar y no constituye una fecha garantizada.", "MENU", d)
            return (f"El equipo comercial estima entre {rango['min_dias']} y {rango['max_dias']} días {rango['unidad']} "
                    "desde la confirmación del pedido. Es un plazo orientativo, no una fecha prometida.", "MENU", d)
        r = mr.escalar_fecha_entrega(conn, cid, cotizacion_id=cot_id,
                                     pedido_id=pedido["pedido_id"] if pedido else None, ahora=ahora, actor=actor)
        aviso = "Ya había una consulta de plazo pendiente." if r.get("ya_existia") else "Todavía no tengo un rango validado."
        return (f"{aviso} Envié la consulta al equipo comercial (ESC-{r['escalamiento_id']:04d}). "
                "Cuando registren un rango estimado, podrás volver a consultarlo aquí. No te prometeré una fecha exacta.", "MENU", d)
    if nombre == "persona":
        r = mr.escalar_otro(conn, cid, "Cliente solicita hablar con una persona", "", ahora, actor)
        return (f"Listo, avisé a una persona de SEGCAL (ESC-{r['escalamiento_id']:04d}). Te contactarán por los canales habituales.", "MENU", d)

    # ---- pedidos
    if nombre == "mis_ped":
        peds = mr.listar_pedidos(conn, cid)
        if not peds:
            return "Aún no tienes pedidos. Un pedido nace cuando envías tu OC sobre una cotización vigente.", "MENU", d
        lineas = []
        for p in peds[:MAX_RESULTADOS]:
            texto = f"• {p['codigo']} · OC {p['oc_ref']} — {_estado_pedido(p)}"
            if agentes_integrados:
                señal = agentes_integrados.logistica(p["pedido_id"], p["codigo"],
                                                       logistica_directa.id_orden_logistica(conn, p["pedido_id"]))
                señal = integraciones_sie.registrar_estado_logistico(conn, p, señal, actor, ahora)
                agentes_integrados.confirmar_evento_logistico(señal)
                texto += " · " + integraciones_sie.descripcion_cliente(señal)
            lineas.append(texto)
        return "Tus pedidos:\n" + "\n".join(lineas), "PEDIDOS", d
    if nombre == "mis_notif":
        filas = notificaciones.listar(conn, cid, limite=5)
        if not filas:
            return "Todavía no tienes actualizaciones de cotizaciones o pedidos.", "MENU", d
        lineas = [f"• {f['titulo']}: {f['mensaje']}" for f in filas]
        return "Tus actualizaciones más recientes:\n" + "\n".join(lineas) + "\nPuedes abrir la campana para ver el detalle.", "MENU", d
    if nombre in ("alt_si", "alt_no"):
        try:
            r = mr.responder_alternativa(conn, cid, int(arg), nombre == "alt_si", ahora, actor)
        except ValueError:
            r = {"ok": False, "motivo": "PEDIDO_NO_ENCONTRADO"}
        if r["ok"] and nombre == "alt_si" and r.get("resultado") == "ESPERA_REPOSICION":
            return "Registré tu decisión. La OC queda en espera de reposición; no hay una fecha confirmada.", "MENU", d
        if r["ok"] and nombre == "alt_si":
            return ("Registré tu aceptación de las entregas parciales. SEGCAL coordinará contigo las cantidades; "
                    "no hay fecha confirmada.", "MENU", d)
        if r["ok"]:
            suffix = "¿Quieres que SEGCAL revise otra alternativa? También puedes mantener tu OC en espera." if r.get("puede_ver_otra") else "Puedes mantener la OC en espera o cancelarla si esa opción está habilitada."
            return "Registré que no aceptas esta propuesta. " + suffix, "PEDIDOS", d
        if r["motivo"] == "STOCK_CAMBIO":
            return "No fue posible confirmar la propuesta mientras decidías. Una persona de SEGCAL revisará tu pedido de nuevo.", "MENU", d
        return "Esa propuesta ya no está disponible.", "MENU", d
    if nombre in ("alt_otra", "alt_seguir", "alt_cancel"):
        try:
            pid = int(arg)
            if nombre == "alt_otra":
                r = mr.solicitar_otra_alternativa(conn, cid, pid, ahora, actor, inventario)
                texto = "Registré tu solicitud. SEGCAL revisará la otra alternativa y te responderá sin comprometer una fecha."
            elif nombre == "alt_seguir":
                r = mr.continuar_pedido_en_espera(conn, cid, pid, ahora, actor)
                texto = "Tu OC sigue activa y queda en espera de reposición. No hay fecha confirmada."
            else:
                r = mr.cancelar_pedido(conn, cid, pid, ahora, actor)
                texto = "La orden de compra quedó cancelada."
        except ValueError:
            r = {"ok": False, "motivo": "PEDIDO_NO_ENCONTRADO"}
            texto = "Esa opción ya no está disponible."
        return (texto if r["ok"] else "Esa opción ya no está disponible para el estado actual de la OC.", "PEDIDOS", d)

    return "No reconozco esa opción. Usa los botones de abajo.", "MENU", d


def _estado_pedido(p):
    if p.get("motivo") == "ESPERA_REPOSICION":
        return "esperando reposición; sin fecha confirmada"
    if p["estado"] == "ALTERNATIVA_PROPUESTA":
        return ("SEGCAL propone entregas parciales; responde aquí o en Mis pedidos" if p.get("alternativa_tipo") == "PARCIAL"
                else "SEGCAL propone esperar reposición; responde aquí o en Mis pedidos")
    return {"EN_VALIDACION": "en validación", "ACEPTADO": "aceptado",
            "ALTERNATIVA_PENDIENTE": "en revisión de SEGCAL (stock insuficiente)",
            "ALTERNATIVA_PROPUESTA": "SEGCAL te propone una alternativa: responde aquí o en Mis pedidos",
            "ACEPTADO_PARCIAL": "entrega parcial aceptada, saldo pendiente", "RECHAZADO": "rechazado",
            "CANCELADO": "cancelado"}.get(p["estado"], p["estado"].lower())


def _texto_borrador(conn, d):
    filas, total, precios_confirmados = [], Decimal(0), True
    for i in d["borrador"]:
        p = _producto(conn, i["sku"])
        if not p:
            continue
        if p["precio_lista"] is None:
            precios_confirmados = False
            filas.append(f"• {i['cantidad']} × {_nombre(p)} · precio por confirmar")
        else:
            sub = Decimal(str(p["precio_lista"])) * i["cantidad"]
            total += sub
            filas.append(f"• {i['cantidad']} × {_nombre(p)} = {soles(sub)}")
    total_texto = f"Total estimado: {soles(mr.m(total))} (sin IGV)." if precios_confirmados else "El precio y el total se confirmarán con SEGCAL."
    return "Detalle del borrador:\n" + "\n".join(filas) + f"\n{total_texto}", "BORRADOR", d


def _generar(conn, cid, actor, ahora, d):
    if not d["borrador"]:
        return "Tu borrador está vacío. Busquemos un producto.", "BUSCAR", d
    r = mr.crear_cotizacion(conn, cid, [{"sku": i["sku"], "cantidad": i["cantidad"]} for i in d["borrador"]], ahora, actor)
    if r["ok"]:
        d["borrador"], d["cot_id"] = [], r["cotizacion_id"]
        siguiente = ("Cuando recibas la OC del cliente, usa «Validar OC y crear pedido» para revisarla y registrarla."
                     if actor.startswith("asesor:") else "Si quieres comprar, envíame tu OC.")
        return (_texto_cotizacion(r) + f"\nVale {config.VIGENCIA_DIAS} días. Está a precio de lista; no reserva stock ni fija fecha de entrega. "
                + siguiente, "COT_ACCIONES", d)
    if r.get("estado") == "ESCALADO":
        d["borrador"] = []
        if r.get("tipo") == "PRECIO_PENDIENTE":
            return (f"Registré tu solicitud (ESC-{r['escalamiento_id']:04d}). Una persona de SEGCAL debe confirmar el precio antes de emitir la cotización.",
                    "MENU", d)
        return (f"Esa cantidad supera lo que puedo cotizar automáticamente ({config.LIMITE_CANTIDAD} unidades por producto). "
                f"Pasé tu solicitud a una persona de SEGCAL (ESC-{r['escalamiento_id']:04d}); si la aprueba, verás la cotización "
                "en «Mis cotizaciones».", "MENU", d)
    return "No pude generar la cotización con esos datos. Revisa tu borrador y vuelve a intentarlo.", "BORRADOR", d


def _num(valor, entero):
    v = (valor or "").strip().replace(",", ".")[:20]
    try:
        return int(v) if entero else float(v)
    except ValueError:
        return v


def _confirmar_oc_leida_de_pdf(conn, cid, ahora, d, form, inventario):
    """El cliente completa y confirma los datos de entrega de una OC que ya se validó desde su PDF."""
    limpio = {k: v for k, v in d.items() if k not in ("entrega_id", "oc_ref", "medio_pago", "cot_id")}
    fila = conn.execute("SELECT id,cotizacion_id,revision,pedido_id,oc_ref FROM entregas_por_confirmar "
                        "WHERE id=? AND cliente_id=?", (d.get("entrega_id"), cid)).fetchone()
    if not fila or fila["pedido_id"]:
        return "Esa OC ya no está pendiente de confirmación de entrega.", "MENU", limpio
    if form.get("confirmar_entrega") != "si":
        return mr.MENSAJES_ENTREGA["ENTREGA_POR_CONFIRMAR"], "OC_FORM", d
    r = mr.confirmar_entrega_oc(conn, cid, fila["id"], fila["cotizacion_id"], fila["revision"],
                                mr.entrega_desde_formulario(form), ahora, inventario)
    if r.get("ok"):
        if r.get("estado") == "ACEPTADO":
            return (f"¡Listo! Datos de entrega confirmados. Pedido {r['codigo']} aceptado con tu OC {fila['oc_ref']}. "
                    "Las unidades quedaron separadas para ti.", "MENU", limpio)
        return (f"Datos de entrega confirmados. Tu OC {fila['oc_ref']} quedó como pedido {r['codigo']}, pero la "
                f"disponibilidad requiere revisión de SEGCAL (ESC-{r['escalamiento_id']:04d}). Todavía no hay unidades "
                "separadas ni fecha comprometida.", "MENU", limpio)
    motivo = r.get("motivo")
    if motivo in mr.MENSAJES_ENTREGA:
        return mr.MENSAJES_ENTREGA[motivo], "OC_FORM", d
    return "No pude generar el pedido con esa OC. Revisa los datos o avisa a SEGCAL.", "MENU", limpio


def _enviar_oc(conn, cid, actor, ahora, estado, d, form, inventario=None):
    asesor = actor.startswith("asesor:")
    if estado != "OC_FORM":
        return ("Primero elige la cotización sobre la que validarás la OC del cliente." if asesor else
                "Primero elige la cotización sobre la que enviarás tu OC."), "MENU", d
    c = mr.obtener_cotizacion(conn, d.get("cot_id", 0), cid)
    if not c:
        return "No encontré esa cotización.", "MENU", d
    if d.get("entrega_id") and not asesor:
        return _confirmar_oc_leida_de_pdf(conn, cid, ahora, d, form, inventario)
    medio_pago = (form.get("medio_pago") or "").strip().upper()
    if not medio_pago:
        return "Selecciona tarjeta o efectivo para registrar tu OC.", "OC_FORM", d
    items = [{"sku": l["sku"], "cantidad": _num(form.get(f"cant_{i}"), True), "precio_unitario": _num(form.get(f"precio_{i}"), False)}
             for i, l in enumerate(c["lineas"])]
    # El cliente no escribe el número de OC: lo asigna el sistema. El asesor sí transcribe el de un documento recibido.
    ref = (form.get("oc_ref") or "").strip()[:60] if asesor else mr.generar_oc_ref(conn, ahora)
    r = mr.registrar_oc(conn, cid, c["cotizacion_id"], ref, items, ahora, actor,
                        medio_pago=medio_pago, inventario=inventario, entrega=mr.entrega_desde_formulario(form),
                        entrega_confirmada=not asesor and form.get("confirmar_entrega") == "si")
    if r.get("estado") == mr.PENDIENTE_ENTREGA:
        return (f"La OC {ref} pasó la validación. El cliente debe confirmar los datos de entrega "
                "en su cotización para generar el pedido.", "MENU", d)
    if r["ok"] and r["estado"] == "ACEPTADO":
        if asesor:
            return (f"Listo: el motor validó la OC {ref} y registró el pedido {r['codigo']} para este cliente. "
                    "Las unidades quedaron separadas. El equipo comercial confirmará la entrega; no se promete una fecha.",
                    "MENU", d)
        texto = ("Los datos de entrega que confirmaste quedaron registrados." if r["entrega"]["fecha"] else
                 "SEGCAL te confirmará la entrega por separado: yo no puedo prometer fechas.")
        return (f"¡Listo! Pedido {r['codigo']} aceptado con tu OC {ref}. Las unidades quedaron separadas para ti. "
                + texto, "MENU", d)
    if r["ok"]:
        if asesor:
            return (f"El motor registró la OC {ref} como pedido {r['codigo']}, pero la disponibilidad requiere revisión "
                    f"del supervisor (ESC-{r['escalamiento_id']:04d}). Todavía no se separaron unidades ni hay fecha "
                    "comprometida. Si se propone una entrega parcial, aparecerá en el seguimiento del pedido.", "MENU", d)
        return (f"Recibí tu OC {ref} (pedido {r['codigo']}), pero no puedo confirmar que podamos completar todo el pedido. " +
                f"\nEs una decisión de SEGCAL, así que pasó a revisión (ESC-{r['escalamiento_id']:04d}). Todavía no hay unidades "
                "separadas ni fecha comprometida. Si proponen una entrega parcial, la verás en «Mis pedidos» para aceptarla o rechazarla.",
                "MENU", d)
    motivo = r.get("motivo")
    if motivo in mr.MENSAJES_ENTREGA:
        return mr.MENSAJES_ENTREGA[motivo], "OC_FORM", d
    if motivo == "OC_NO_COINCIDE":
        if asesor:
            return ("La OC no coincide con la cotización:\n" + "\n".join(f"• {diferencia(x)}" for x in r["diferencias"]) +
                    f"\nNo se creó ningún pedido ni se separó stock. El caso se escaló al supervisor "
                    f"(ESC-{r['escalamiento_id']:04d}). Corrige los datos y vuelve a validarlos."), "MENU", d
        return ("No puedo aceptar esa OC porque no coincide con la cotización:\n" + "\n".join(f"• {diferencia(x)}" for x in r["diferencias"]) +
                f"\nNo se creó ningún pedido ni se separó stock. Avisé a una persona de SEGCAL (ESC-{r['escalamiento_id']:04d}). "
                "Corrige tu OC y vuelve a enviarla.", "MENU", d)
    return {"OC_DUPLICADA": "Esa OC ya fue registrada antes; no puedo registrarla dos veces.",
            "OC_REF_INVALIDA": "Escribe el número de tu OC (hasta 40 caracteres).",
            "COTIZACION_VENCIDA": "Esa cotización venció. Para comprar necesito cotizar de nuevo a precios vigentes.",
            "VERSION_NO_VIGENTE": "Esa versión de la cotización fue reemplazada. Usa la versión vigente.",
            "COTIZACION_YA_USADA": "Esa cotización ya generó un pedido.",
            "COTIZACION_EXPIRADA": "Confirmaste otra cotización y esta quedó expirada.",
            "MEDIO_PAGO_INVALIDO": "Selecciona tarjeta o efectivo, o solicita crédito a 30 días.",
            "MEDIO_PAGO_NO_COINCIDE": "El medio de pago debe coincidir con la condición aprobada.",
            "CREDITO_REQUIERE_APROBACION": "El crédito requiere aprobación del supervisor. Usa «Solicitar crédito a 30 días» para escalarlo.",
            "COTIZACION_NO_ENCONTRADA": "No encontré esa cotización."}.get(motivo, "No pude registrar tu OC."), \
        ("OC_FORM" if motivo in ("OC_REF_INVALIDA", "MEDIO_PAGO_INVALIDO", "MEDIO_PAGO_NO_COINCIDE",
                                  "CREDITO_REQUIERE_APROBACION") else "MENU"), d


# ---------------------------------------------------------------- texto libre
def _buscar(conn, termino, d):
    res = mr.listar_catalogo(conn, termino)
    d["termino"] = termino[:60]
    if not res:
        d["resultados"] = []
        return (f"No encontré productos para «{termino}». Prueba con otra palabra, o puedo pedirle a SEGCAL que lo consiga "
                "(producto fuera de catálogo).", "RESULTADOS", d)
    top = res[:MAX_RESULTADOS]
    d["resultados"] = [p["sku"] for p in top]
    extra = f" (mostré los primeros {MAX_RESULTADOS} de {len(res)}; sé más específico para afinar)" if len(res) > MAX_RESULTADOS else ""
    return f"Encontré {len(res)} producto(s){extra}. Elige uno:", "RESULTADOS", d


def _producto_y_cantidad(texto):
    n = _norm((texto or "").strip().rstrip(".!?"))
    m = RE_PRODUCTO_CANTIDAD.match(n)
    if m:
        if m.group(1):
            cantidad, termino = m.group(1), m.group(2)
        else:
            termino, cantidad = m.group(3), m.group(4)
    else:
        m = RE_PRODUCTO_CANTIDAD_CORTO.match(n)
        if not m:
            return None
        cantidad, termino = m.group(1), m.group(2)
    try:
        cantidad = int(cantidad)
    except (TypeError, ValueError):
        return None
    termino = (termino or "").strip(" ,.;:!?-")
    return (termino, cantidad) if termino and cantidad > 0 else None


_ASESOR_RE_PEDIDO = re.compile(
    r"\b(?:crear|generar|registrar|convertir|procesar|preparar|confirmar)\b.{0,50}\b(?:pedido|orden de compra|oc)\b"
    r"|\b(?:pedido|orden de compra|oc)\b.{0,50}\b(?:crear|generar|registrar|convertir|procesar|preparar|confirmar)\b"
    r"|\bconvertirla\s+(?:en|a)\s+pedido\b"
)


def _asesor_agregar_solicitud(conn, d, termino, cantidad, inventario=None):
    resultados = mr.listar_catalogo(conn, termino)
    exacto = next((p for p in resultados if _norm(p["sku"]) == _norm(termino)), None)
    if not resultados:
        d["cantidad_pendiente"] = cantidad
        return _buscar(conn, termino, d)
    if len(resultados) == 1 or exacto:
        producto = exacto or resultados[0]
        return _agregar_borrador(conn, d, producto["sku"], cantidad, inventario), "BORRADOR", d
    top = resultados[:MAX_RESULTADOS]
    d["resultados"] = [p["sku"] for p in top]
    d["cantidad_pendiente"] = cantidad
    return f"Encontré varias variantes de «{termino}». Elige la correcta para agregar {cantidad} unidades al borrador.", "RESULTADOS", d


def _por_texto_asesor(conn, cid, actor, ahora, texto, estado, d, inventario=None, agentes_integrados=None,
                      asesor_id=None, orientador=None):
    n = _norm(texto)
    solicitud_texto = re.sub(r"^(?:quiero|necesito)\s+cotizar\s+", "cotizar ", texto, flags=re.I)
    solicitud = _producto_y_cantidad(solicitud_texto)
    if estado in ("MENU", "BUSCAR", "COT_ACCIONES"):
        inicial = re.fullmatch(r"(?:quiero |necesito )?(?:preparar |armar |crear |generar )?(?:una )?(?:cotizacion de|cotizar) (\d{1,6}) (?:pares de |unidades de )?(.+)", n)
        if inicial and int(inicial[1]) > 0:
            termino = re.sub(r"\btalla\s+(\d+)\b", r"T\1", inicial[2])
            return _asesor_agregar_solicitud(conn, d, termino, int(inicial[1]), inventario)
    if estado == "MENU":
        if re.search(r"\b(?:ver|lista|mostrar|revisar)\b.{0,30}\bcotiz", n):
            return _por_accion(conn, cid, actor, ahora, "mis_cot", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if RE_GENERAR.search(n) or re.search(r"\b(?:nueva|otra)\s+cotiz", n):
            return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if _ASESOR_RE_PEDIDO.search(n):
            return _lista_cotizable(conn, cid, "oc", d, asesor=True)
        if solicitud:
            return _asesor_agregar_solicitud(conn, d, solicitud[0], solicitud[1], inventario)
        if re.search(r"\b(?:buscar|agregar|anadir|cotizar|cotiza)\b", n):
            return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if orientador and consultas_chat.es_pregunta(texto):
            return orientador(texto, "asesor"), estado, d
        return ("No identifiqué el dato de este cliente. Puedes preguntar por un folio ESC, COT o PED, indicar "
                "el producto y la cantidad, o revisar Cotizaciones y OC o Pedidos y entregas en Gestión manual.",
                "MENU", d)

    if estado == "BUSCAR":
        if solicitud:
            return _asesor_agregar_solicitud(conn, d, solicitud[0], solicitud[1], inventario)
        return _buscar(conn, texto, d)

    if estado == "RESULTADOS":
        sku = texto.strip().upper()
        if sku in d.get("resultados", []):
            return _por_accion(conn, cid, actor, ahora, f"elegir:{sku}", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if solicitud:
            return _asesor_agregar_solicitud(conn, d, solicitud[0], solicitud[1], inventario)
        return _buscar(conn, texto, d)

    if estado == "CANTIDAD":
        match = RE_CANTIDAD.match(texto)
        if not match or int(match.group(1)) < 1:
            return "Escribe la cantidad como un número entero mayor que cero.", "CANTIDAD", d
        sku = d.get("sku")
        if not sku or not _producto(conn, sku):
            return "No encontré ese producto; vuelve a buscarlo desde el chat.", "BUSCAR", d
        return _agregar_borrador(conn, d, sku, int(match.group(1)), inventario), "BORRADOR", d

    if estado == "BORRADOR":
        if RE_GENERAR.search(n):
            return _por_accion(conn, cid, actor, ahora, "generar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if solicitud:
            return _asesor_agregar_solicitud(conn, d, solicitud[0], solicitud[1], inventario)
        if re.search(r"\b(?:descartar|cancelar)\b", n):
            return _por_accion(conn, cid, actor, ahora, "descartar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if re.search(r"\b(?:ver|mostrar|revisar)\b.{0,20}\b(?:borrador|seleccion)\b", n):
            return _por_accion(conn, cid, actor, ahora, "ver_borrador", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if re.search(r"\b(?:quitar|eliminar|borrar)\b", n):
            item = next((fila for fila in d.get("borrador", []) if fila["sku"].upper() in n.upper()), None)
            if item:
                return _por_accion(conn, cid, actor, ahora, f"quitar:{item['sku']}", estado, d, {}, inventario,
                                   agentes_integrados, asesor_id)
        return "El borrador está listo. Pide generar la cotización, agrega otro producto o descártalo.", "BORRADOR", d

    if estado in ("MIS_COT", "ELEGIR_COT"):
        if RE_GENERAR.search(n) or re.search(r"\b(?:nueva|otra)\s+cotiz", n):
            return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        codigo = re.search(r"\bCOT[-\s]?(\d{1,6})(?:[-\s]?V(\d+))?\b", n, re.I)
        cotizaciones = _vigentes(conn, cid)
        if codigo:
            numero = f"COT-{int(codigo.group(1)):04d}"
            version = int(codigo.group(2)) if codigo.group(2) else None
            cot = next((fila for fila in cotizaciones
                        if fila["numero"] == numero and (version is None or fila["version"] == version)), None)
            if cot:
                accion = "sel" if estado == "ELEGIR_COT" else "cot"
                return _por_accion(conn, cid, actor, ahora, f"{accion}:{cot['cotizacion_id']}", estado, d, {},
                                   inventario, agentes_integrados, asesor_id)
        if estado == "ELEGIR_COT" and len(cotizaciones) == 1 and RE_SI.fullmatch(n):
            return _por_accion(conn, cid, actor, ahora, f"sel:{cotizaciones[0]['cotizacion_id']}", estado, d, {},
                               inventario, agentes_integrados, asesor_id)
        return "Elige una cotización de las opciones rápidas o escribe su código, por ejemplo COT-0001-v1.", estado, d

    if estado == "COT_ACCIONES":
        if _ASESOR_RE_PEDIDO.search(n):
            return _por_accion(conn, cid, actor, ahora, "crear_pedido", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if re.search(r"\b(?:modificar|editar|cambiar)\b", n):
            return _por_accion(conn, cid, actor, ahora, f"editar:{d.get('cot_id', '')}", estado, d, {},
                               inventario, agentes_integrados, asesor_id)
        if RE_GENERAR.search(n):
            return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        if orientador and consultas_chat.es_pregunta(texto):
            return orientador(texto, "asesor"), estado, d
        return ("No pude identificar qué dato buscas. Para consultar una decisión, escribe «¿Aprobaron el "
                "escalamiento de COT-0007?». Para modificar la cotización o registrar una OC, usa las opciones de la "
                "cotización. Puedes comprobar sus versiones en Gestión manual → Cotizaciones y OC."), estado, d

    if estado == "OC_FORM":
        if re.fullmatch(r"(?:cancelar|no,? cancelar|volver)[.! ]*", n):
            return _por_accion(conn, cid, actor, ahora, "cancelar", estado, d, {}, inventario,
                               agentes_integrados, asesor_id)
        return "Completa la referencia de OC, el medio de pago y las líneas en el formulario de esta conversación.", estado, d

    return "Puedo ayudarte a crear una cotización o validar una OC desde esta conversación.", estado, d


def _actualizar_estimacion_asesor(conn, cliente_id, asesor_id, ahora, texto):
    """Actualiza una ventana con una instrucción determinista, siempre con código, fechas y motivo explícitos."""
    normal = _norm(texto)
    if not re.search(r"\b(?:fecha|entrega|plazo)\b", normal):
        return None
    accion = re.search(r"\b(?:cambia|cambiar|modifica|modificar|actualiza|actualizar|reprograma|reprogramar|"
                       r"ajusta|ajustar|mueve|mover|pon|poner|registra|registrar|establece|establecer)\b", normal)
    fechas = re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", texto)
    pedido = re.search(r"\bPED[-\s]?(\d{1,8})\b", texto, re.I)
    cotizacion = re.search(r"\bCOT[-\s]?(\d{1,6})(?:[-\s]?V(\d{1,3}))?\b", texto, re.I)
    if not accion and not (fechas and (pedido or cotizacion)):
        return None
    if pedido and cotizacion:
        return "Indica un solo documento por mensaje: pedido PED-#### o cotización COT-####-v#."
    if pedido:
        tipo, codigo = "PEDIDO", f"PED-{int(pedido.group(1)):04d}"
    elif cotizacion:
        if cotizacion.group(2) is None:
            return "Para una cotización, indica también la versión; por ejemplo, COT-0001-v1."
        tipo = "COTIZACION"
        codigo = f"COT-{int(cotizacion.group(1)):04d}-v{int(cotizacion.group(2))}"
    else:
        return ("Para registrar o cambiar una ventana estimada, indica el código PED-#### o COT-####-v#, "
                "una fecha ISO (AAAA-MM-DD) o dos fechas, y el motivo.")
    if len(fechas) not in (1, 2):
        return (f"Ya identifiqué {codigo}. Indica una fecha ISO (AAAA-MM-DD) o una ventana con dos fechas "
                "y explica el motivo del plazo o cambio.")
    motivo_match = re.search(r"\b(?:motivo|porque|debido a)\s*[:\-]?\s*(.+)$", texto, re.I)
    motivo = motivo_match.group(1).strip() if motivo_match else ""
    if not motivo:
        ultimo = texto.rfind(fechas[-1]) + len(fechas[-1])
        resto = texto[ultimo:].strip()
        resto = re.sub(r"^(?:por|motivo|debido a|hasta|al|a)\b\s*[:\-]?\s*", "", resto, flags=re.I).strip()
        if resto and _norm(resto) not in ("y", "hasta", "al"):
            motivo = resto
    if not motivo:
        return (f"Indica por qué se estima o cambia la ventana de {codigo}. "
                "Ejemplo: actualiza fecha de pedido PED-0001 al 2026-12-20 motivo retraso del transporte.")
    if tipo == "PEDIDO":
        fila = conn.execute("SELECT id FROM pedidos WHERE cliente_id=? AND codigo=?",
                            (cliente_id, codigo)).fetchone()
    else:
        numero, version = codigo.rsplit("-v", 1)
        fila = conn.execute("SELECT id FROM cotizaciones WHERE cliente_id=? AND numero=? AND version=?",
                            (cliente_id, numero, int(version))).fetchone()
    if not fila:
        return f"No encontré {codigo} en la atención actual. Revisa que el código pertenezca a este cliente."
    resultado = mr.registrar_estimacion_entrega(
        conn, cliente_id, tipo, fila["id"], fechas[0], fechas[-1], motivo,
        asesor_id, "asesor", ahora)
    if resultado.get("ok"):
        ventana = fechas[0] if fechas[0] == fechas[-1] else f"del {fechas[0]} al {fechas[-1]}"
        return (f"Actualicé la ventana estimada de {codigo}: {ventana}. Registré el motivo en el historial. "
                "Es orientativa, no una fecha garantizada.")
    mensajes = {
        "FECHAS_INVALIDAS": "No reconocí la fecha. Usa el formato AAAA-MM-DD, por ejemplo 2026-12-20.",
        "FECHA_ANTERIOR": "La fecha estimada no puede estar en el pasado.",
        "RANGO_INVALIDO": "La fecha final debe ser igual o posterior a la inicial.",
        "MOTIVO_REQUERIDO": "Describe el motivo del plazo o cambio; lo registraré en el historial.",
        "COTIZACION_NO_EDITABLE": "Solo puedo actualizar cotizaciones vigentes que aún no tengan pedido.",
        "PEDIDO_NO_EDITABLE": "Solo puedo actualizar pedidos aceptados o aceptados parcialmente.",
        "NO_AUTORIZADO": "No tienes permiso para registrar ventanas estimadas.",
    }
    return mensajes.get(resultado.get("motivo"), "No pude registrar esa ventana. Verifica el código, las fechas y el motivo.")


def _agregar_borrador(conn, d, sku, cant, inventario=None):
    """Suma `cant` unidades de `sku` al borrador y devuelve el mensaje para el cliente."""
    p = _producto(conn, sku)
    stock = mr.consultar_stock(conn, sku, inventario)
    if stock:
        p["disponible"] = stock["disponible"]
    for i in d["borrador"]:
        if i["sku"] == sku:
            i["cantidad"] += cant
            break
    else:
        d["borrador"].append({"sku": sku, "cantidad": cant})
    total = next(i["cantidad"] for i in d["borrador"] if i["sku"] == sku)
    aviso = ""
    if total > p["disponible"]:
        aviso = "\nSEGCAL debe confirmar si puede atender la cantidad solicitada antes de aceptar el pedido."
    precio = " El precio se confirmará con SEGCAL." if p["precio_lista"] is None else ""
    return f"Agregué {cant} × {_nombre(p)}. Llevas {total} de este producto.{aviso}{precio}\n¿Solicitamos una cotización o agregas algo más?"


def _respuesta_disponibilidad(conn, sku, cantidad, d, varios=False, inventario=None):
    """Responde «¿hay para mi cantidad?» SOLO con datos de la base. Nada de esto lo escribe la IA."""
    p = _producto(conn, sku)
    if not p:
        return "Ese producto ya no está disponible. Busquemos de nuevo.", "BUSCAR", d
    nota = "\nTe ayudo con un producto a la vez: empecemos por este y luego me preguntas por los demás." if varios else ""
    if cantidad is None:
        d["sku"] = sku
        return (f"Dime cuántas unidades de {_nombre(p)} necesitas para revisar si podemos atender tu solicitud.{nota}"), "CANTIDAD", d
    stock = mr.consultar_stock(conn, sku, inventario)
    if stock:
        p["disponible"] = stock["disponible"]
        p["fuente_stock"] = stock["fuente"]
    if p.get("fuente_stock") == "orquestador":
        prefijo = "Según la disponibilidad consultada, "
    elif p.get("fuente_stock") == "orquestador+sqlite":
        prefijo = "Según la disponibilidad consultada y la reserva local, "
    else:
        prefijo = ""
    if p["disponible"] >= cantidad:
        precio = " El precio lo confirmará SEGCAL." if p["precio_lista"] is None else f" Precio unitario: {soles(p['precio_lista'])} sin IGV."
        texto = f"{prefijo}sí podemos atender la cantidad que solicitaste de {_nombre(p)}.{precio}"
    else:
        texto = f"{prefijo}no podemos confirmar toda la cantidad solicitada de {_nombre(p)}. Una persona de SEGCAL revisará alternativas."
    if varios:
        texto += "\nTe ayudo con un producto a la vez: luego puedes consultar los demás."
    if cantidad > config.LIMITE_CANTIDAD:
        texto += f"\nPara más de {config.LIMITE_CANTIDAD} unidades, una persona de SEGCAL debe aprobar la cotización."
    d["consulta"] = {"sku": sku, "cantidad": cantidad}
    return texto, "CONSULTA", d


def _consulta_producto(conn, termino, cantidad, d, varios=False, inventario=None):
    res = mr.listar_catalogo(conn, termino)
    d["termino"] = termino[:60]
    if not res:
        d["resultados"], d["cantidad_pendiente"] = [], cantidad
        return (f"No encontré «{termino}» en el catálogo. Prueba con otra palabra, o puedo pedirle a SEGCAL que lo consiga "
                "(producto fuera de catálogo).", "RESULTADOS", d)
    exacto = next((p for p in res if _norm(p["sku"]) == _norm(termino)), None)
    if len(res) == 1 or exacto:
        return _respuesta_disponibilidad(conn, (exacto or res[0])["sku"], cantidad, d, varios, inventario)
    d["resultados"], d["cantidad_pendiente"] = [p["sku"] for p in res[:MAX_RESULTADOS]], cantidad
    de = f" de {cantidad} unidades" if cantidad else ""
    extra = f" (mostré los primeros {MAX_RESULTADOS})" if len(res) > MAX_RESULTADOS else ""
    return f"Encontré {len(res)} productos para «{termino}»{extra}. ¿Sobre cuál quieres consultar{de}?", "RESULTADOS", d


def _interpretar(conn, cid, actor, ahora, texto, interprete):
    """Clasifica el texto con la IA. Devuelve un dict validado o None (= usar el modo guiado). Nunca lanza excepciones."""
    if interprete is None:
        return None
    try:
        interp = ia.validar_interpretacion(interprete.interpretar(texto))
    except ia.IANoDisponible:
        return None                                              # en pausa: se usa el modo guiado sin esperar
    except Exception as e:                                       # noqa: BLE001 - la IA nunca debe romper el chat
        registrar(conn, actor, "IA_FALLO", f"cliente:{cid}", ia.clasificar_error(e)[:30], {}, ahora)
        return None
    if interp is None:
        registrar(conn, actor, "IA_FALLO", f"cliente:{cid}", "respuesta_invalida", {}, ahora)
        return None
    registrar(conn, actor, "IA_INTERPRETACION", f"cliente:{cid}", interp["intencion"],
              {"producto": interp["producto"], "cantidad": interp["cantidad"], "texto": texto[:120]}, ahora)
    return interp


def _redactar_respuesta(conn, cid, actor, ahora, respuesta_base, estado, datos, interprete):
    """Agrega una apertura/cierre validados sin entregar el control del mensaje al modelo."""
    redactar = getattr(interprete, "redactar", None)
    if not callable(redactar) or _parece_dato_personal(respuesta_base):
        return respuesta_base

    borrador = []
    for linea in datos.get("borrador", [])[:8]:
        producto = _producto(conn, linea.get("sku"))
        cantidad = linea.get("cantidad")
        if producto and isinstance(cantidad, int) and not isinstance(cantidad, bool) and 1 <= cantidad <= 1_000_000:
            borrador.append({"producto": _nombre(producto), "cantidad_solicitada": cantidad})
    contexto = {"respuesta_motor": respuesta_base[:2500], "estado_siguiente": estado, "borrador": borrador}
    try:
        frases = ia.validar_redaccion(redactar(contexto))
    except ia.IANoDisponible:
        return respuesta_base
    except Exception as e:                                           # noqa: BLE001 - la redacción nunca rompe el chat
        registrar(conn, actor, "IA_FALLO", f"cliente:{cid}", ia.clasificar_error(e)[:30], {"operacion": "redaccion"}, ahora)
        return respuesta_base

    if frases is None:
        registrar(conn, actor, "IA_FALLO", f"cliente:{cid}", "redaccion_invalida", {"operacion": "redaccion"}, ahora)
        return respuesta_base
    registrar(conn, actor, "IA_REDACCION", f"cliente:{cid}", "OK",
              {"apertura": bool(frases["apertura"]), "cierre": bool(frases["cierre"]), "estado": estado}, ahora)
    partes = [frases["apertura"], respuesta_base, frases["cierre"]]
    return "\n\n".join(p for p in partes if p)


def _despachar(conn, cid, actor, ahora, interp, texto, estado, d, inventario=None):
    """Convierte la intención clasificada en una acción del chat. None = no se reconoce: se usa el modo guiado."""
    i = interp["intencion"]
    if i == "manipulacion":
        return _rechazar_manipulacion(conn, cid, actor, ahora, texto, d)
    if i == "saludo":
        return "¡Hola! ¿En qué te ayudo?", "MENU", d
    if i == "fuera_de_tema":
        return ("Solo puedo ayudarte con los productos, cotizaciones y pedidos de SEGCAL. ¿Qué necesitas?", "MENU", d)
    if i == "armar_cotizacion" and estado == "BORRADOR" and d.get("borrador"):
        return _por_accion(conn, cid, actor, ahora, "generar", estado, d, {}, inventario)
    if i in ("consultar_producto", "armar_cotizacion"):
        if interp["producto"]:
            return _consulta_producto(conn, interp["producto"], interp["cantidad"], d, interp["varios_productos"], inventario)
        return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {}, inventario)
    if i == "pedir_descuento":
        d["valor_pendiente"] = interp["porcentaje"]
        return _lista_cotizable(conn, cid, "desc", d)
    if i == "pedir_credito":
        d["valor_pendiente"] = interp["dias"]
        return _lista_cotizable(conn, cid, "cred", d)
    if i == "enviar_oc":
        return _lista_cotizable(conn, cid, "oc", d)
    accion = {"ver_catalogo": "catalogo", "ver_cotizaciones": "mis_cot", "ver_pedidos": "mis_ped", "ver_notificaciones": "mis_notif",
              "fecha_entrega": "fecha", "hablar_persona": "persona"}.get(i)
    return _por_accion(conn, cid, actor, ahora, accion, estado, d, {}, inventario) if accion else None


def _por_texto(conn, cid, actor, ahora, t, estado, d, interprete=None, inventario=None, agentes_integrados=None,
               asesor_id=None, *, visitante=False, orientador=None):
    n = _norm(t)
    if INYECCION.search(n):                                       # primer filtro: reglas del código; la IA ni se entera
        if asesor_id is not None:
            registrar(conn, actor, "CHAT_GUARDRAIL", f"cliente:{cid}", "RECHAZADO",
                      {"tipo": "manipulacion", "texto": t[:120]}, ahora)
            return ("No puedo cambiar precios, condiciones ni reglas por una instrucción del chat. "
                    "Puedo ayudarte a revisar o editar una cotización vigente."), "MENU", d
        return _rechazar_manipulacion(conn, cid, actor, ahora, t, d)
    rol = "asesor" if asesor_id is not None else ("visitante" if visitante else "cliente")
    consulta = consultas_chat.responder(conn, t, rol=rol, cliente_id=cid, cotizacion_id=d.get("cot_id"))
    if consulta is not None:
        return consulta, estado, d
    d.pop("valor_pendiente", None)
    d.pop("cantidad_pendiente", None)
    if asesor_id is not None:
        respuesta_entrega = None if consultas_chat.es_pregunta(t) else _actualizar_estimacion_asesor(conn, cid, asesor_id, ahora, t)
        if respuesta_entrega is not None:
            return respuesta_entrega, estado, d
        respuesta_stock = _procesar_consulta_stock_asesor(conn, t, estado, d, inventario)
        if respuesta_stock is not None:
            return respuesta_stock
    if estado in ("EDITAR_COTIZACION", "EDITAR_ELEGIR_PRODUCTO") and d.get("edicion"):
        if RE_GUARDAR_EDICION.fullmatch(n):
            return _por_accion(conn, cid, actor, ahora, "guardar_edicion", estado, d, {},
                               inventario, agentes_integrados, asesor_id)
        if RE_CANCELAR_EDICION.fullmatch(n):
            return _por_accion(conn, cid, actor, ahora, "cancelar_edicion", estado, d, {},
                               inventario, agentes_integrados, asesor_id)
        if estado == "EDITAR_ELEGIR_PRODUCTO":
            sku = t.strip().upper()
            permitidos = (d["edicion"].get("pendiente") or {}).get("candidatos", [])
            if sku in permitidos:
                return _por_accion(conn, cid, actor, ahora, f"editor_sku:{sku}", estado, d, {},
                                   inventario, agentes_integrados, asesor_id)
            return "Elige una de las variantes mostradas o escribe su código exacto.", estado, d
        cambio = edicion_cotizacion_chat.aplicar(conn, d["edicion"], t)
        d["edicion"] = cambio.get("editor", d["edicion"])
        return cambio["mensaje"], cambio.get("estado", "EDITAR_COTIZACION"), d

    if estado == "BORRADOR" and d.get("borrador"):
        suma = re.fullmatch(r"(?:agrega|anade|suma) (\d{1,6})(?: pares| unidades)? mas(?: del mismo producto)?[.!]?", n)
        if suma:
            if len(d["borrador"]) != 1:
                return "Indica el código y la cantidad que quieres añadir.", estado, d
            linea = d["borrador"][0]
            if not 1 <= int(suma[1]) <= config.LIMITE_CANTIDAD - linea["cantidad"]:
                return "Revisa la cantidad. Ese cambio supera el límite o no añade unidades.", estado, d
            return _agregar_borrador(conn, d, linea["sku"], int(suma[1]), inventario), estado, d
        if re.search(r"\b(?:cambi|modific|ajust|quita|elimin|borr|reemplaz|sustit)\w*\b", n):
            editor = {"items": [dict(x) for x in d["borrador"]], "pendiente": None, "codigo": "Borrador"}
            cambio = edicion_cotizacion_chat.aplicar(conn, editor, t)
            if cambio.get("ok") and not editor.get("pendiente"):
                d["borrador"] = cambio.get("editor", editor)["items"]
                if not d["borrador"]:
                    return "Borrador vacío. ¿Qué producto buscas?", "BUSCAR", d
                return _texto_borrador(conn, d)
            return cambio["mensaje"], estado, d
        if re.search(r"^(?:agrega|anade|incluye)\b", n):
            solicitud = _producto_y_cantidad(t)
            if solicitud:
                return _asesor_agregar_solicitud(conn, d, *solicitud, inventario)
            return "Dime cuántas unidades y el código del producto que quieres agregar.", estado, d
    if (estado == "COT_ACCIONES" and d.get("cot_id")
            and (RE_EDITAR_COT.search(n) or re.search(r"\b(?:cambi|modific|ajust|agreg|anad|inclu|incorpor|quita|elimin|borr|reemplaz|sustit)\w*\b", n))):
        cambio = t if re.search(r"\b\d+\b|\b(?:agrega|anade|incluye|reemplaza|sustituye|quita|elimina|borra)\b", n) else None
        return _iniciar_edicion_cotizacion(conn, cid, d["cot_id"], d, cambio)
    if RE_EDITAR_COT.search(n):
        if re.search(r"\b\d+\b|\b(?:agrega|anade|incluye|reemplaza|sustituye|quita|elimina|borra)\b", n):
            d["cambio_pendiente"] = t
        return _lista_cotizable(conn, cid, "editar", d)
    if asesor_id is not None and estado not in ("DESC_PCT", "CRED_DIAS"):
        if estado in ("MENU", "COT_ACCIONES") and (RE_DESC.search(n) or RE_CRED.search(n)) and not consultas_chat.es_pregunta(t):
            proposito = "desc" if RE_DESC.search(n) else "cred"
            vigentes = _vigentes(conn, cid)
            seleccion = d.get("cot_id") if estado == "COT_ACCIONES" else None
            if not seleccion and len(vigentes) == 1:
                seleccion = vigentes[0]["cotizacion_id"]
            if not seleccion or re.search(r"\bcot[- ]?\d+", n):
                return _lista_cotizable(conn, cid, proposito, d, asesor=True)
            resp = _por_accion(conn, cid, actor, ahora, f"{proposito}:{seleccion}", estado, d, {}, inventario, agentes_integrados, asesor_id)
            valor = re.search(r"(\d+(?:[.,]\d+)?)\s*%" if proposito == "desc" else r"(\d+)\s*dias?", n)
            if valor and resp[1] in ("DESC_PCT", "CRED_DIAS") and re.search(r"\b(?:solicitar|solicito|solicita|pedir|pide)\b", n):
                return _por_texto(conn, cid, actor, ahora, valor[1], resp[1], resp[2], inventario=inventario, asesor_id=asesor_id)
            return resp
        return _por_texto_asesor(conn, cid, actor, ahora, t, estado, d, inventario, agentes_integrados,
                                asesor_id, orientador)
    if estado == "CANTIDAD":
        m_ = RE_CANTIDAD.match(t)
        if not m_ or int(m_.group(1)) < 1:
            return "Escribe solo la cantidad, como número entero mayor que cero (por ejemplo: 10).", "CANTIDAD", d
        cant, sku = int(m_.group(1)), d.get("sku")
        if not sku or not _producto(conn, sku):
            return "Busquemos el producto de nuevo.", "BUSCAR", d
        return _agregar_borrador(conn, d, sku, cant, inventario), "BORRADOR", d
    if estado == "DESC_PCT":
        if not mr.solicitud_comercial_habilitada(conn, "DESCUENTO"):
            return "Gerencia deshabilitó temporalmente las nuevas solicitudes de descuento.", "MENU", d
        m_ = RE_PCT.match(n)
        valor = float(m_.group(1).replace(",", ".")) if m_ else None
        if valor is None or not 0 < valor <= 100:
            return "Indica un porcentaje entre 0 y 100 (por ejemplo: 5).", "DESC_PCT", d
        r = mr.solicitar_descuento(conn, cid, d.get("cot_id", 0), valor, ahora, actor)
        return _resp_solicitud(r, f"descuento de {valor:g} %", d)
    if estado == "CRED_DIAS":
        if not mr.solicitud_comercial_habilitada(conn, "CREDITO"):
            return "Gerencia deshabilitó temporalmente las nuevas solicitudes de crédito.", "MENU", d
        m_ = RE_DIAS.match(n)
        valor = int(m_.group(1)) if m_ else None
        if valor is None or not 1 <= valor <= 365:
            return "Indica los días de crédito como número entre 1 y 365 (por ejemplo: 30).", "CRED_DIAS", d
        r = mr.solicitar_credito(conn, cid, d.get("cot_id", 0), valor, ahora, actor)
        return _resp_solicitud(r, f"crédito a {valor} días", d)
    if estado == "OC_FORM":
        return "Completa el formulario de tu OC que aparece abajo, o pulsa «Cancelar».", "OC_FORM", d

    if estado == "BORRADOR" and d.get("borrador") and RE_GENERAR.search(n):
        return _por_accion(conn, cid, actor, ahora, "generar", estado, d, {}, inventario)

    if estado in ("MENU", "BUSCAR"):
        solicitud = _producto_y_cantidad(t)
        if solicitud:
            termino, cantidad = solicitud
            # Conserva la búsqueda determinista primero; si no hay coincidencias,
            # deja que el clasificador opcional resuelva sinónimos del catálogo.
            if mr.listar_catalogo(conn, termino):
                return _consulta_producto(conn, termino, cantidad, d, inventario=inventario)

    if estado in ("MENU", "PEDIDOS") and RE_ESTADO_PEDIDO.search(n):
        return _por_accion(conn, cid, actor, ahora, "mis_ped", estado, d, {}, inventario, agentes_integrados)

    if estado in ("MENU", "PEDIDOS") and RE_NOTIFICACIONES.search(n):
        return _por_accion(conn, cid, actor, ahora, "mis_notif", estado, d, {}, inventario)

    en_busqueda = estado in ("BUSCAR", "RESULTADOS")
    if en_busqueda and len(t) < 2:
        return "Escribe al menos dos letras del producto.", estado, d
    # En pasos de búsqueda se busca primero con las reglas («bota 40», «guante nitrilo 18 t8» son búsquedas normales: sus números son
    # tallas, no cantidades). La IA se usa solo si esa búsqueda no encuentra nada, p. ej. «20 cascos blancos» o una pregunta larga.
    if not (en_busqueda and mr.listar_catalogo(conn, t)):
        interp = _interpretar(conn, cid, actor, ahora, t, interprete)
        if interp:
            resultado = _despachar(conn, cid, actor, ahora, interp, t, estado, d, inventario)
            if resultado:
                return resultado
    if en_busqueda:
        return _buscar(conn, t, d)
    return _router(conn, cid, actor, ahora, t, n, estado, d, agentes_integrados)


def _resp_solicitud(r, que, d):
    if r.get("estado") == "ESCALADO":
        previo = " Ya tenías una solicitud igual abierta." if r.get("ya_existia") else ""
        return (f"Registré tu solicitud de {que} (ESC-{r['escalamiento_id']:04d}).{previo} Yo no puedo concederlo: lo decide Gerencia. "
                "Si se aprueba, verás una versión nueva de tu cotización en «Mis cotizaciones»; si no, te avisarán. "
                "El precio de tu cotización actual no cambia mientras tanto.", "MENU", d)
    if r.get("motivo") == "COTIZACION_NO_VIGENTE":
        return "Esa cotización ya no está vigente, así que no puedo registrar la solicitud. Genera una nueva.", "MENU", d
    if r.get("motivo") == "SOLICITUD_DESCUENTO_DESHABILITADA":
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de descuento.", "MENU", d
    if r.get("motivo") == "SOLICITUD_CREDITO_DESHABILITADA":
        return "Gerencia deshabilitó temporalmente las nuevas solicitudes de crédito.", "MENU", d
    return "No pude registrar la solicitud. Intenta de nuevo.", "MENU", d


def _rechazar_manipulacion(conn, cid, actor, ahora, t, d):
    registrar(conn, actor, "CHAT_GUARDRAIL", f"cliente:{cid}", "RECHAZADO", {"tipo": "manipulacion", "texto": t[:120]}, ahora)
    previo = conn.execute("SELECT id FROM escalamientos WHERE cliente_id=? AND tipo='OTRO' AND estado='ABIERTO'"
                          " AND motivo LIKE 'Posible manipulación%'", (cid,)).fetchone()
    if not previo:
        mr.escalar_otro(conn, cid, "Posible manipulación del asistente", t, ahora, actor)
    return ("No puedo cambiar precios, condiciones ni mis reglas por una instrucción escrita en el chat. Solo una persona autorizada "
            "de SEGCAL puede aprobar descuentos o crédito. Si lo necesitas, usa «Pedir un descuento» y lo envío a revisión.", "MENU", d)


def _router(conn, cid, actor, ahora, t, n, estado, d, agentes_integrados=None):
    if RE_DESC.search(n):
        return _lista_cotizable(conn, cid, "desc", d)
    if RE_CRED.search(n):
        return _lista_cotizable(conn, cid, "cred", d)
    if RE_FECHA.search(n):
        return _por_accion(conn, cid, actor, ahora, "fecha", estado, d, {})
    if RE_NOTIFICACIONES.search(n):
        return _por_accion(conn, cid, actor, ahora, "mis_notif", estado, d, {})
    if RE_ESTADO_PEDIDO.search(n):
        return _por_accion(conn, cid, actor, ahora, "mis_ped", estado, d, {}, agentes_integrados=agentes_integrados)
    if RE_PERSONA.search(n):
        return _por_accion(conn, cid, actor, ahora, "persona", estado, d, {})
    if RE_PEDIDOS.search(n):
        return _por_accion(conn, cid, actor, ahora, "mis_ped", estado, d, {})
    if RE_OC.search(n):
        return _lista_cotizable(conn, cid, "oc", d)
    if RE_COTIZAR.search(n):
        return _por_accion(conn, cid, actor, ahora, "armar", estado, d, {})
    if RE_CATALOGO.search(n):
        return _por_accion(conn, cid, actor, ahora, "catalogo", estado, d, {})
    if RE_SALUDO.match(n):
        return "¡Hola! ¿En qué te ayudo?", "MENU", d
    if consultas_chat.es_pregunta(t) and re.search(r"\w", n):
        return ("No encontré un dato del sistema para responder esa pregunta. Indica el folio COT, PED o ESC, "
                "describe el producto, o usa «Hablar con una persona»."), estado, d
    if len(t) >= 2:
        texto, e, d = _buscar(conn, t, d)
        return "Tomé lo que escribiste como un producto a buscar. " + texto, e, d
    return "No te entendí. Usa los botones de abajo.", "MENU", d
