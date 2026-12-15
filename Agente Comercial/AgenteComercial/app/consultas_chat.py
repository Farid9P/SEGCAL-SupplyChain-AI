"""Consultas de solo lectura en el chat. El ámbito lo fija la sesión, no la pregunta."""
import re
from unicodedata import normalize

from .textos import soles


REFERENCIA = re.compile(r"\b(cot|ped|esc)[-\s]*(\d{1,8})(?:[-\s]*v(\d{1,6}))?\b")
REVISION = re.compile(r"\bescal(?:amiento|acion|ado|ada|aron)\w*\b|\b(?:aprob|rechaz|autoriz|resolv|resuel|deneg)\w*\b|"
                      r"\bvisto bueno\b|\bdieron luz verde\b")
CONDICION = re.compile(r"\b(credito|descuento)\b")
ESTADO = re.compile(r"\b(?:estado|seguimiento|estatus|vigent\w*|venci\w*|total|importe|monto|cuanto|"
                    r"entreg\w*|despach\w*|guia\w*|avance|pendient\w*|activ\w*|resultado|respuesta|bloquead\w*)\b|\bcomo (?:va|quedo|sigue|esta)\b")
ESCRITURA = re.compile(r"^(?:por favor[,\s]+)?(?:aprueba|apruebe|aprobar|autoriza|autorizar|rechaza|rechazar|"
                       r"registra|registrar|edita|editar|modifica|modificar|cambia|cambiar|valida|validar|"
                       r"confirma|confirmar|crea|crear|actualiza|actualizar|reprograma|reprogramar|ajusta|ajustar|"
                       r"mueve|mover|pon|poner|establece|establecer)\b")
GUIA = re.compile(r"^(?:como (?!va\b|quedo\b|sigue\b|esta\b)|donde|que pasos|que debo|que hago|"
                  r"cual es el procedimiento|puedo (?:registrar|aprobar|rechazar|validar|crear))\b")
TIPOS = {
    "CREDITO": "crédito", "DESCUENTO": "descuento", "FALTANTE": "faltante de stock",
    "OC_NO_COINCIDE": "diferencia en la OC", "FECHA_ENTREGA": "fecha de entrega",
    "CANTIDAD_INUSUAL": "cantidad inusual", "FUERA_CATALOGO": "producto fuera de catálogo",
    "PRECIO_PENDIENTE": "precio pendiente", "OTRO": "revisión comercial",
}
DECISIONES = {
    "APROBAR": "aprobado", "RECHAZAR": "rechazado", "ATENDER": "atendido",
    "OC_CORREGIDA": "resuelto con la OC corregida",
    "PROPONER_PARCIAL": "resuelto con una propuesta de entrega parcial",
    "PROPONER_ESPERA": "resuelto con una propuesta de espera de reposición",
}


def normalizar(texto):
    return "".join(c for c in normalize("NFD", texto.lower()) if not "\u0300" <= c <= "\u036f").strip(" ¿?¡!.")


def es_pregunta(texto):
    frase = normalizar(texto)
    return "?" in texto or bool(re.match(r"^(?:como|donde|cuando|cual|por que|que|me puedes decir|"
                                        r"quisiera saber|quiero saber|puedes decirme)\b", frase))


def orientar(texto, rol, clave, modelo):
    """Explica cómo consultar datos cuando el flujo local no identifica la pregunta."""
    rutas = {tema: _ruta(rol, tema) for tema in ("esc", "cot", "ped")}
    alternativa = (f"No pude identificar el registro. Indica un folio ESC, COT o PED. "
                   f"Puedes revisar solicitudes en {rutas['esc']} y pedidos en {rutas['ped']}.")
    if not clave:
        return alternativa
    try:
        from sie_documentos import ErrorOpenAI, responder_asistente

        return responder_asistente(f"Comercial, perfil {rol}", texto, {
            "rutas_de_consulta": rutas, "registro_consultado": False,
            "instruccion": ("Explica únicamente cómo comprobar el dato por cuenta propia. "
                            "No se ha recuperado el registro de la pregunta."),
        }, clave, modelo)
    except ImportError:
        return alternativa
    except ErrorOpenAI as exc:
        return f"{exc} {alternativa}"


def _ruta(rol, tema):
    return {
        "supervisor": {"esc": "Escalamientos", "cot": "Cotizaciones", "ped": "Pedidos"},
        "asesor": {"esc": "la campana de avisos o solicita a Supervisión el folio ESC",
                   "cot": "Gestión manual → Cotizaciones y OC", "ped": "Gestión manual → Pedidos y entregas"},
        "cliente": {"esc": "las notificaciones de tu cuenta o Chat con un asesor",
                    "cot": "Mis cotizaciones", "ped": "Mis pedidos"},
        "visitante": {"esc": "el equipo comercial con tu folio", "cot": "el equipo comercial con tu cotización",
                      "ped": "el equipo comercial con tu pedido"},
    }[rol][tema]


def _escalamientos(conn, cliente_id, tipo, numero, version, condicion):
    sql = ("""SELECT e.id, e.tipo, e.estado, e.decision, e.resuelto_en, e.nota,
                     c.numero, c.version, nueva.version AS version_aprobada,
                     nueva.dias_credito, nueva.descuento_pct
              FROM escalamientos e LEFT JOIN cotizaciones c ON c.id=e.cotizacion_id
              LEFT JOIN pedidos p ON p.id=e.pedido_id
              LEFT JOIN cotizaciones nueva ON nueva.id=(
                  SELECT q.id FROM cotizaciones q WHERE q.aprobacion_ref=e.id
                  AND q.cliente_id=e.cliente_id AND q.numero=c.numero ORDER BY q.version LIMIT 1
              )
              WHERE 1=1""")
    args = []
    if cliente_id is not None:
        sql += " AND e.cliente_id=?"
        args.append(cliente_id)
    if tipo == "esc":
        sql += " AND e.id=?"
        args.append(int(numero.removeprefix("ESC-")))
    elif tipo == "cot":
        sql += " AND c.numero=?"
        args.append(numero)
        if version is not None:
            sql += " AND (c.version=? OR nueva.version=?)"
            args.extend((version, version))
    elif tipo == "ped":
        sql += " AND p.codigo=?"
        args.append(numero)
    if condicion:
        sql += " AND e.tipo=?"
        args.append(condicion)
    return conn.execute(sql + " ORDER BY e.id DESC, nueva.version DESC LIMIT 6", args).fetchall()


def _resumen_escalamiento(fila, motivo=False):
    tipo = TIPOS.get(fila["tipo"], "revisión comercial")
    cotizacion = f" de {fila['numero']}-v{fila['version']}" if fila["numero"] else ""
    if fila["estado"] == "ABIERTO":
        estado = "abierto, pendiente de decisión de Supervisión"
    else:
        estado = DECISIONES.get(fila["decision"], "resuelto sin una decisión detallada en el registro")
    fecha = f" el {fila['resuelto_en'][:10]}" if fila["resuelto_en"] else ""
    nuevo = f" La aprobación generó {fila['numero']}-v{fila['version_aprobada']}." if fila["version_aprobada"] else ""
    condicion = ""
    if fila["decision"] == "APROBAR":
        if fila["tipo"] == "CREDITO" and fila["dias_credito"] is not None:
            condicion = f" El crédito aprobado es a {fila['dias_credito']} días."
        elif fila["tipo"] == "DESCUENTO" and fila["descuento_pct"] is not None:
            condicion = f" Descuento aprobado: {fila['descuento_pct']:g} %."
    nota = ""
    if motivo and fila["estado"] == "RESUELTO":
        nota = f" Nota de Supervisión: {fila['nota'][:240]}" if fila["nota"] else " El registro no incluye una nota de Supervisión."
    return f"ESC-{fila['id']:04d} ({tipo}{cotizacion}) está {estado}{fecha}.{condicion}{nuevo}{nota}"


def _documento(conn, cliente_id, tipo, numero, version, rol):
    if tipo == "cot":
        sql = "SELECT numero, version, estado, total, vigente_hasta FROM cotizaciones WHERE numero=?"
    else:
        sql = "SELECT codigo, estado, oc_ref, fecha_entrega_real FROM pedidos WHERE codigo=?"
    args = [numero]
    if cliente_id is not None:
        sql += " AND cliente_id=?"
        args.append(cliente_id)
    if tipo == "cot" and version is not None:
        sql += " AND version=?"
        args.append(version)
    fila = conn.execute(sql + (" ORDER BY version DESC LIMIT 1" if tipo == "cot" else " LIMIT 1"), args).fetchone()
    ruta = _ruta(rol, tipo)
    if not fila:
        ref = f"{numero}-v{version}" if version is not None else numero
        return f"No encontré {ref} en el ámbito de esta consulta. Comprueba el folio en {ruta}."
    estado = fila["estado"].lower().replace("_", " ")
    if tipo == "cot":
        return (f"{numero}-v{fila['version']} figura como {estado} en Comercial. Total: {soles(fila['total'])}. "
                f"Vigencia registrada: {fila['vigente_hasta'][:10]}. Revisa el detalle en {ruta}.")
    entrega = (f" Fecha de entrega registrada: {fila['fecha_entrega_real'][:10]}."
               if fila["fecha_entrega_real"] else " Aún no hay fecha de entrega real registrada en Comercial.")
    return f"{numero} figura como {estado} en Comercial. OC: {fila['oc_ref']}.{entrega} Revisa el seguimiento en {ruta}."


def responder(conn, texto, *, rol, cliente_id=None, cotizacion_id=None, escalamiento_id=None):
    """Resuelve una pregunta concreta sin alterar el flujo ni divulgar registros de otro cliente."""
    if rol in {"cliente", "visitante"} and cliente_id is None:
        raise ValueError("Hace falta la identidad de la sesión")
    frase = normalizar(texto)
    if ESCRITURA.match(frase):
        return None
    referencias = list(dict.fromkeys(m.groups() for m in REFERENCIA.finditer(frase)))
    condicion = CONDICION.search(frase)
    pregunta_estado = ESTADO.search(frase)
    folio_esc = bool(referencias) and referencias[0][0] == "esc"
    revision = folio_esc or REVISION.search(frase) or (condicion and pregunta_estado)
    procedimiento = GUIA.match(frase)
    if not referencias and re.match(r"^(?:que es|que significa)\b", frase):
        if "escalamiento" in frase:
            return ("Un escalamiento es un caso comercial que necesita la decisión de Supervisión, "
                    "por ejemplo un crédito, un descuento o una diferencia en la OC. "
                    f"Para verificar un caso concreto, indica su folio ESC o revisa {_ruta(rol, 'esc')}.")
        if condicion and condicion.group(1) == "credito":
            return ("El crédito es una condición de pago a plazo. Supervisión debe aprobar la solicitud "
                    f"antes de que se aplique. Para verificar su estado, indica un folio COT o revisa {_ruta(rol, 'esc')}.")
    if procedimiento and not referencias and (revision or condicion):
        return (f"Para comprobar la decisión, revisa {_ruta(rol, 'esc')}. También puedes indicarme el folio ESC o "
                "el código COT del caso.")
    if not revision and not pregunta_estado and not (referencias and "?" in texto):
        if not procedimiento:
            return None
        if re.search(r"\b(?:oc|orden de compra)\b", frase):
            return (f"Abre {_ruta(rol, 'cot')} y comprueba la versión vigente. Usa el formulario de OC para revisar "
                    "el número, las líneas y el medio de pago. Si hay diferencias, el caso requiere revisión.")
        if "stock" in frase or "inventario" in frase:
            return ("Indica el código o el nombre del producto para consultar su disponibilidad. "
                    "También puedes buscarlo por nombre y talla en Catálogo.")
        return None
    if len(referencias) > 1:
        return "Hay más de un folio en tu pregunta. Escribe el que deseas revisar, uno por consulta."
    tipo, numero, version = None, None, None
    if referencias:
        tipo, digitos, sufijo = referencias[0]
        numero = f"{tipo.upper()}-{int(digitos):04d}"
        version = int(sufijo) if tipo == "cot" and sufijo else None
    elif revision and escalamiento_id and rol == "supervisor":
        tipo, numero = "esc", f"ESC-{escalamiento_id:04d}"
    elif revision and cotizacion_id and cliente_id is not None:
        cot = conn.execute("SELECT numero FROM cotizaciones WHERE id=? AND cliente_id=?",
                           (cotizacion_id, cliente_id)).fetchone()
        if cot:
            tipo, numero = "cot", cot["numero"]
    if tipo == "esc" or revision:
        if not tipo and not procedimiento and not pregunta_estado and "?" not in texto:
            return None
        ruta = _ruta(rol, "esc")
        if not tipo and not condicion:
            return f"Indica el folio ESC, COT o PED que quieres revisar. Puedes buscarlo en {ruta}."
        if not tipo and cliente_id is None:
            return f"Indica el folio ESC o COT para identificar la solicitud. Puedes consultarlo en {ruta}."
        filtro = condicion.group(1).upper() if condicion and tipo != "esc" else None
        filas = _escalamientos(conn, cliente_id, tipo, numero, version, filtro)
        if not filas:
            ref = f" para {numero}-v{version}" if version is not None else f" para {numero}" if numero else ""
            return f"No encontré un escalamiento{ref} con esos datos. Comprueba el folio en {ruta}."
        motivo = rol in {"asesor", "supervisor"} and bool(re.search(r"\b(?:por que|motivo|razon)\b", frase))
        respuesta = "\n".join(_resumen_escalamiento(f, motivo) for f in filas[:5])
        return respuesta + ("\nHay más registros. Indica el folio ESC para revisar uno en particular." if len(filas) > 5 else "")
    if tipo in {"cot", "ped"}:
        return _documento(conn, cliente_id, tipo, numero, version, rol)
    if rol == "cliente" and re.search(r"\bpedido\b", frase):
        if re.search(r"\b(?:estado|seguimiento|donde|como va)\b", frase):
            return None
    if pregunta_estado and re.search(r"\bpedido\b|\bcotizacion\b", frase):
        return "Para consultar un documento concreto, indica su folio completo, como PED-0001 o COT-0007-v1."
    return None
