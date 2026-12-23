"""Interpretación guiada en español. El chat y el formulario usan el mismo servicio."""
import json
import re
from datetime import timedelta

from flask import url_for

from . import ia
from .base import ahora
from .servicio import ACCIONES, ESTADOS, TIPOS, ErrorRegla, normalizar, validar_campo

SALUDO = ("Puedo registrar un activo o una avería, programar una orden y consultar qué está disponible. "
          "Prueba «¿Está disponible TR-01?» o «Reporta una avería en TR-01».")
REFERENCIA = re.compile(r"(?<![\w-])[A-Z][A-Z0-9-]{1,23}(?![\w-])", re.IGNORECASE)
INTENCIONES = (
    ("baja", r"dar? de baja|da de baja|retira.*activo"),
    ("editar_plan", r"(editar|edita|modifica|actualiza).*(plan|pm-)"),
    ("estado_plan", r"(pausa|pausar|deshabilita|habilita|reanuda).*(plan|pm-)"),
    ("editar_activo", r"(editar|edita|modifica|actualiza).*(ficha|activo|vehiculo|estanteria|tr-|est-)"),
    ("nivel", r"(agrega|registra|cambia).*(nivel|posiciones)"),
    ("reprogramar", r"reprogram|cambia.*(fecha|retorno)"),
    ("iniciar", r"(inicia|empieza|comienza).*(orden|reparacion|trabajo|om-)"),
    ("cerrar", r"(cierra|cerrar|libera|confirma.*liberacion|ya.*reparad).*(orden|om-|trabajo|reparacion)|cierra|liberar"),
    ("cancelar", r"cancela.*(orden|om-)"),
    ("correctivo", r"correctiv|(?:programa|agenda).*(reparacion|averia|av-)"),
    ("preventivo", r"(programa|agenda).*(preventiv|revision|pm-)"),
    ("plan", r"(crea|ingresa|registra|configura).*(plan|preventivo)"),
    ("averia", r"(reporta|registra|anota|tengo|hay).*(averia|falla|dan[oó])|averiad[oa]|se (rompio|malogro)"),
    ("alta", r"(dar?|da) de alta|nuevo (activo|vehiculo)|nueva estanteria|registra.*(activo|vehiculo|estanteria)"),
)
RAPIDAS = (
    ("activos", "Consultar activos"), ("agenda", "Ver calendario"), ("alta", "Alta de activo"),
    ("baja", "Baja de activo"), ("plan", "Crear plan"), ("averia", "Reportar avería"),
    ("correctivo", "Orden correctiva"), ("preventivo", "Orden preventiva"),
    ("reprogramar", "Cambiar fechas"), ("cerrar", "Cerrar orden"),
    ("adjuntar", "Adjuntar evidencia"), ("descargar", "Descargar documento"),
)
OTRAS_RAPIDAS = (
    ("editar_activo", "Editar activo"), ("nivel", "Registrar nivel"),
    ("editar_plan", "Editar plan"), ("estado_plan", "Habilitar o pausar plan"),
    ("iniciar", "Iniciar trabajo"), ("cancelar", "Cancelar orden"), ("adjuntos", "Ver archivos adjuntos"),
)
ACLARAR_RETORNO = "¿Quieres cambiar el retorno estimado o registrar que el activo ya volvió y cerrar la orden?"
OPCIONES_RETORNO = {"retorno_estimado": "Cambiar retorno estimado", "retorno_real": "Registrar retorno real"}
CONSULTAS_LISTA = ("activos", "agenda", "averias", "ordenes")
ACCIONES_DOCUMENTO = ("adjuntar", "descargar", "adjuntos")


def guardar(db, conversacion, rol, texto, enlaces=()):
    db.execute("INSERT INTO mensajes(conversacion,rol,texto,enlaces) VALUES (?,?,?,?)",
               (conversacion, rol, texto[:2400], json.dumps(enlaces, ensure_ascii=False)))


def historial_chat(db, conversacion):
    filas = db.execute("SELECT rol,texto,enlaces FROM mensajes WHERE conversacion=? ORDER BY id DESC LIMIT 60",
                       (conversacion,)).fetchall()
    return [dict(f) | {"enlaces": json.loads(f["enlaces"])} for f in reversed(filas)]


def campos_chat(accion, servicio, datos=None):
    campos = list(ACCIONES[accion][1])
    if not servicio.estanterias:
        campos = [f for f in campos if f.clave not in ("nivel", "posiciones")]
    if not datos:
        return campos
    tipo = datos.get("tipo")
    if datos.get("activo") and accion in ("averia", "plan", "editar_activo"):
        try:
            tipo = servicio.activo(datos["activo"])["tipo"]
        except ErrorRegla:
            return campos
    if tipo == "VEHICULO" and accion in ("averia", "plan"):
        campos = [f for f in campos if f.clave != "nivel"]
    elif tipo == "ESTANTERIA":
        campos = [f for f in campos if f.clave != "placa"]
    return campos


def _referencias(servicio, texto):
    palabras = [m.group(0).upper().rstrip("-") for m in REFERENCIA.finditer(texto)]
    if not palabras:
        return []
    marcas = ",".join("?" for _ in palabras)
    activos = {f["codigo"] for f in servicio.db.execute(
        f"SELECT codigo FROM activos WHERE codigo IN ({marcas})", palabras)}
    return [p for p in palabras if p in activos or "-" in p]


def _enlace(codigo):
    return (f"Abrir {codigo}", url_for("detalle", codigo=codigo))


def _siguiente(servicio, estado):
    campos = campos_chat(estado["accion"], servicio, estado["datos"])
    for campo in campos:
        if campo.clave not in estado["datos"]:
            opciones = " · ".join(campo.opciones.values()) if campo.opciones else ""
            nota = " Puedes responder «omitir»." if campo.opcional else ""
            pregunta = campo.etiqueta if campo.etiqueta.endswith("?") else f"{campo.etiqueta}."
            texto = f"{pregunta} {opciones}{nota}".strip()
            return texto, estado, ()
    filas = [f"• {f.etiqueta}: {estado['datos'][f.clave]}" for f in campos if estado["datos"].get(f.clave)]
    return "Revisa los datos. Escribe «guardar» o pulsa Confirmar.\n" + "\n".join(filas), estado, ()


def _preparar(servicio, accion, texto, datos_iniciales=None):
    if accion == "nivel" and not servicio.estanterias:
        return "Estanterías está desactivado en la configuración.", {}, ()
    campos = campos_chat(accion, servicio)
    datos = dict(datos_iniciales or {})
    for ref in _referencias(servicio, texto):
        objetivo = next((nombre for nombre, p in (("plan", "PM-"), ("averia", "AV-"), ("orden", "OM-"))
                         if ref.startswith(p)), "activo")
        if objetivo in {f.clave for f in campos}:
            datos.setdefault(objetivo, ref)
    if accion == "alta":
        if not servicio.estanterias or "vehiculo" in normalizar(texto):
            datos["tipo"] = "VEHICULO"
        elif "estanteria" in normalizar(texto):
            datos["tipo"] = "ESTANTERIA"
    return _siguiente(servicio, {"accion": accion, "datos": datos})


def _documentos(servicio, accion, texto):
    n = normalizar(texto)
    referencias = _referencias(servicio, texto)
    if accion == "descargar" and not referencias:
        for palabra, nombre in (("calendario", "calendario"), ("historial", "historial"), ("inventario", "inventario"),
                                ("activos", "inventario"), ("agenda", "calendario")):
            if palabra in n:
                return f"Descarga de {nombre}.", {}, (("Descargar CSV", url_for("exportar", informe=nombre)),)
    if not referencias:
        return "Indica el código del activo, plan, avería u orden.", {"documento": accion}, ()
    codigo = referencias[0]
    tipo, ficha = servicio.documento(codigo)
    codigo = ficha["codigo"]
    if accion == "adjuntar":
        return f"Selecciona el PDF, JPG o PNG para {codigo}.", {"subida": codigo}, (_enlace(codigo),)
    if accion == "adjuntos":
        filas = servicio.db.execute("SELECT id,nombre FROM adjuntos WHERE referencia=? ORDER BY id DESC", (codigo,))
        enlaces = tuple((f["nombre"], url_for("descargar_adjunto", archivo_id=f["id"])) for f in filas)
        return (f"Archivos de {codigo}." if enlaces else f"{codigo} aún no tiene adjuntos."), {}, enlaces or (_enlace(codigo),)
    if "historial" in n:
        activo = codigo if tipo == "ACTIVO" else ficha["activo"]["codigo"]
        enlace = url_for("exportar", informe="historial", activo=activo)
        return f"Historial de disponibilidad de {activo}.", {}, (("Descargar CSV", enlace),)
    return f"Documento de {codigo}.", {}, (("Descargar PDF", url_for("pdf", codigo=codigo)), _enlace(codigo))


def _consulta(servicio, consulta, texto):
    if consulta == "activos":
        activos = servicio.activos(incluir_bajas="baja" in normalizar(texto))
        filtro = normalizar(texto)
        if "vehiculo" in filtro:
            activos = [a for a in activos if a["tipo"] == "VEHICULO"]
        if "estanter" in filtro:
            activos = [a for a in activos if a["tipo"] == "ESTANTERIA"]
        filas = [f"• {a['codigo']} · {a['nombre']} · {ESTADOS[a['estado']]}" for a in activos[:10]]
        return "\n".join(filas) or "No hay activos para esta consulta.", ()
    if consulta == "agenda":
        planes = servicio.registros("PM", abiertos=True)
        ordenes = servicio.registros("OM", abiertos=True)
        hoy = ahora().date()
        hasta = (hoy + timedelta(days=7)).isoformat()
        filas = [(p["proxima"], p) for p in planes] + [(o["programada"], o) for o in ordenes]
        filas = sorted((f for f in filas if f[0] <= hasta), key=lambda f: (f[0], f[1]["codigo"]))
        lineas = [f"• {fecha} · {fila['codigo']} · {fila['activo_codigo']} · {fila['tarea'][:90]}"
                  for fecha, fila in filas[:10]]
        return "\n".join(lineas) or "No hay revisiones u órdenes pendientes en los próximos siete días.", (
            ("Abrir calendario", url_for("calendario")),)
    prefijo = "AV" if consulta == "averias" else "OM"
    registros = servicio.registros(prefijo, abiertos=True)
    lineas = [f"• {r['codigo']} · {r['activo_codigo']} · {(r.get('descripcion') or r['tarea'])[:90]}"
              for r in registros[:10]]
    return "\n".join(lineas) or "No hay registros abiertos.", tuple(_enlace(r["codigo"]) for r in registros[:5])


def _ficha(servicio, codigo, ver_historial):
    tipo, ficha = servicio.documento(codigo)
    codigo = ficha["codigo"]
    if tipo == "OM":
        estimada = ficha["estimada"] or "Sin estimación"
        retorno = ficha["retorno"] or "Sin registrar"
        return (f"{codigo} · {ficha['activo']['codigo']}. Estado: {ESTADOS[ficha['estado']]}. "
                f"Retorno estimado: {estimada}. Retorno real: {retorno}."), {}, (_enlace(codigo),)
    if tipo != "ACTIVO":
        return f"Encontré {codigo} para {ficha['activo']['codigo']}.", {}, (_enlace(codigo),)
    if ver_historial:
        filas = servicio.historial(ficha["id"])
        lineas = [f"• {f['fecha'][:10]} · {f['evento']} · {f['responsable']}" for f in filas[:5]]
        return "\n".join(lineas) or "Todavía no hay cambios registrados.", {}, (
            _enlace(codigo), ("Descargar historial CSV", url_for("exportar", informe="historial", activo=codigo)))
    disponibilidad = servicio.disponibilidad(ficha)
    texto = f"{codigo} · {ficha['nombre']}. Estado: {ESTADOS[disponibilidad['estado']]}."
    if disponibilidad["capacidad"] is not None:
        texto += f" Posiciones habilitadas: {disponibilidad['habilitadas']} de {disponibilidad['capacidad']}."
    return texto, {}, (_enlace(codigo),)


def _retorno(servicio, texto, codigo, boton):
    n = normalizar(texto)
    if boton == "retorno_estimado" or re.search(r"estimad|reprogram|cambiar fecha", n):
        accion = "reprogramar"
    elif boton == "retorno_real" or re.search(r"\breal\b|ya (volvio|regreso)|cerrar|cierre|liberacion", n):
        accion = "cerrar"
    else:
        return ACLARAR_RETORNO, {"aclarar_retorno": codigo}, ()
    referencias = _referencias(servicio, texto)
    referencia = referencias[0] if referencias else codigo
    if not referencia:
        return _preparar(servicio, accion, "")
    tipo, doc = servicio.documento(referencia)
    if tipo == "OM":
        ordenes = [doc]
    elif tipo == "ACTIVO":
        estados = ("PROGRAMADA", "EN_CURSO") if accion == "reprogramar" else ("EN_CURSO",)
        ordenes = [o for o in servicio.registros("OM", doc["id"], abiertos=True) if o["estado"] in estados]
    else:
        ordenes = []
    if len(ordenes) != 1:
        mensaje, borrador, _ = _preparar(servicio, accion, "")
        enlaces = tuple(_enlace(o["codigo"]) for o in ordenes[:6])
        return mensaje, borrador, enlaces
    orden, = ordenes
    datos = {"orden": orden["codigo"]}
    if accion == "reprogramar":
        datos["programada"] = orden["programada"]
    return _preparar(servicio, accion, "", datos)


def responder(servicio, texto, estado, boton=None, interprete=None):
    texto = texto.strip()
    n = normalizar(texto)
    if boton == "reiniciar" or n in ("salir", "menú", "menu", "cancelar borrador", "reiniciar"):
        return SALUDO, {}, ()
    if boton in ACCIONES:
        return _preparar(servicio, boton, "")
    if boton in CONSULTAS_LISTA:
        respuesta, enlaces = _consulta(servicio, boton, texto)
        return respuesta, {}, enlaces
    if boton in ACCIONES_DOCUMENTO:
        return _documentos(servicio, boton, texto)

    if "aclarar_retorno" in estado:
        return _retorno(servicio, texto, estado["aclarar_retorno"], boton)
    if estado.get("documento"):
        return _documentos(servicio, estado["documento"], texto)
    if estado.get("subida"):
        return f"El selector de archivo está listo para {estado['subida']}. También puedes volver al menú.", estado, ()
    if estado.get("accion"):
        campos = campos_chat(estado["accion"], servicio, estado["datos"])
        pendiente = next((f for f in campos if f.clave not in estado["datos"]), None)
        if boton == "corregir":
            return _preparar(servicio, estado["accion"], "")
        if pendiente:
            if boton == "confirmar":
                return _siguiente(servicio, estado)
            try:
                entrada = "" if n in ("omitir", "pasar", "-") and pendiente.opcional else texto
                estado["datos"][pendiente.clave] = validar_campo(pendiente, entrada)
            except ErrorRegla as error:
                return str(error), estado, ()
            return _siguiente(servicio, estado)
        if boton == "confirmar" or n in ("guardar", "confirmar", "si", "confirmo", "acepto"):
            try:
                codigo, mensaje = servicio.aplicar(estado["accion"], estado["datos"])
                return mensaje, {}, (_enlace(codigo),)
            except ErrorRegla as error:
                return f"{error} Puedes corregir el borrador o volver al menú.", estado, ()
        return "Usa Confirmar para guardar o Corregir para volver a ingresar los datos.", estado, ()

    if re.search(r"\b(descarg|export)\w*", n):
        return _documentos(servicio, "adjuntos" if "adjunto" in n or "evidencia" in n else "descargar", texto)
    if re.search(r"\b(adjuntar|adjunta|subir|sube)\b", n):
        return _documentos(servicio, "adjuntar", texto)
    if "adjuntos" in n:
        return _documentos(servicio, "adjuntos", texto)
    if re.search(r"\b(pdf|csv)\b", n):
        return _documentos(servicio, "descargar", texto)
    for accion, patron in INTENCIONES:
        if re.search(patron, n):
            return _preparar(servicio, accion, texto)
    referencias = _referencias(servicio, texto)
    if (referencias and re.search(r"\b(vuelve|regresa|retorna|volvio|regreso)\b", n)
            and not re.search(r"\b(cuando|consulta|cual|estado|que dia|a que hora)\b", n)):
        return ACLARAR_RETORNO, {"aclarar_retorno": referencias[0]}, ()

    intencion = interprete.interpretar(texto, referencias) if interprete and texto and not boton else None
    if isinstance(intencion, str):
        if intencion in ACCIONES:
            return _preparar(servicio, intencion, texto)
        if intencion == "aclarar_retorno":
            return ACLARAR_RETORNO, {"aclarar_retorno": referencias[0] if referencias else ""}, ()
        if intencion in ACCIONES_DOCUMENTO:
            return _documentos(servicio, intencion, texto)
        if intencion in CONSULTAS_LISTA:
            respuesta, enlaces = _consulta(servicio, intencion, texto)
            return respuesta, {}, enlaces
    if referencias:
        return _ficha(servicio, referencias[0], intencion == "historial" or "historial" in n)
    if intencion in ("detalle", "historial"):
        return "Indica el código del activo o el folio de la ficha que quieres consultar.", {}, ()
    if re.search(r"agenda|calendario|seman|venc|revisiones", n):
        consulta = "agenda"
    elif re.search(r"vehicul|estanter|activo|disponib", n):
        consulta = "activos"
    elif "averia" in n:
        consulta = "averias"
    elif "orden" in n:
        consulta = "ordenes"
    else:
        return SALUDO, {}, ()
    respuesta, enlaces = _consulta(servicio, consulta, texto)
    return respuesta, {}, enlaces


def turno(servicio, texto, previo, boton, interprete):
    accion_previa = previo.get("accion")
    mensaje, borrador, enlaces = responder(servicio, texto, previo, boton, interprete)
    if not interprete or not texto or boton:
        return mensaje, borrador, enlaces
    if accion_previa and not borrador and enlaces:
        resultado = "guardado"
    elif previo:
        return mensaje, borrador, enlaces
    elif "aclarar_retorno" in borrador:
        resultado = "aclaracion"
    elif borrador.get("accion"):
        resultado = "borrador"
    else:
        resultado = "ayuda" if mensaje == SALUDO else "consulta"
    accion = borrador.get("accion") or accion_previa or ""
    frase = ia.frase_valida(interprete.redactar(resultado, accion), resultado)
    return (f"{frase}\n\n{mensaje}" if frase else mensaje), borrador, enlaces
