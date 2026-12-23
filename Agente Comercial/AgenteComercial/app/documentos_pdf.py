"""Lectura local, archivo privado y trazabilidad de PDFs recibidos."""
import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from werkzeug.utils import secure_filename

from . import motor_reglas as mr, pdf_contacto
from .bitacora import registrar
from .db import transaccion
from .textos import diferencia

TIPOS_DOCUMENTO = {"OC_CLIENTE", "COTIZACION"}
_REFERENCIA = re.compile(
    r"(?<![A-Z0-9])(?:COT|PED|OC)(?:[\s#:_-]+[A-Z0-9]+|[0-9]+[A-Z0-9]*)(?:[-/][A-Z0-9]+)*(?![A-Z0-9])",
    re.I,
)


def _normalizar(texto):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", (texto or "").upper())
                   if unicodedata.category(c) != "Mn")


def _referencias(texto):
    salida = []
    for encontrada in _REFERENCIA.findall(texto or ""):
        codigo = re.sub(r"[\s#:_]+", "-", encontrada.upper()).strip("-")
        if codigo not in salida:
            salida.append(codigo)
    return salida[:20]


def _tipo_detectado(texto):
    normal = _normalizar(texto)
    if re.search(r"\bORDEN\s+DE\s+COMPRA\b|\bOC\s+DEL\s+CLIENTE\b", normal):
        return "OC_CLIENTE"
    if re.search(r"\bCOTIZACION\b|\bPRESUPUESTO\b", normal):
        return "COTIZACION"
    return "NO_IDENTIFICADO"


def _medio_pago(texto):
    """Medio de pago escrito en la OC ('Medio de pago: Efectivo / Tarjeta / Crédito 15 días'); None si no figura."""
    normal = _normalizar(texto)
    m = re.search(r"(?:MEDIO|FORMA|CONDICION)\s+DE\s+PAGO\s*[:\-]?\s*(TARJETA|EFECTIVO|CREDITO(?:\s*(?:A|DE)?\s*(15|30))?)", normal)
    if not m:
        return None
    if m.group(1).startswith("CREDITO"):
        return f"CREDITO_{m.group(2)}" if m.group(2) else None
    return m.group(1)


def _cantidad_explicita(linea, sku_match):
    texto = linea[sku_match.end():]
    antes = linea[:sku_match.start()]
    patrones = (
        r"\b(?:CANTIDAD|CANT|QTY)\.?\s*[:#=-]?\s*(\d{1,6})\b",
        r"(?:X|×)\s*(\d{1,6})\b",
        r"\b(\d{1,6})\s*(?:UNIDADES?|UND|U)\b",
    )
    for patron in patrones:
        match = re.search(patron, texto, re.I) or re.search(patron, antes, re.I)
        if match:
            cantidad = int(match.group(1))
            return cantidad if 1 <= cantidad <= 1_000_000 else None
    return None


_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,4})?|\d+(?:[.,]\d{1,4})?"


def _a_numero(texto):
    """'1,234.50' -> 1234.5 ; '23,50' -> 23.5 ; devuelve None si no es un número razonable."""
    t = (texto or "").strip()
    if "," in t and "." in t:
        t = t.replace(",", "")
    elif "," in t:
        entero, _, dec = t.rpartition(",")
        t = (entero.replace(",", "") + "." + dec) if len(dec) != 3 or not entero else t.replace(",", "")
    try:
        valor = float(t)
    except ValueError:
        return None
    return valor if 0 <= valor < 10_000_000 else None


def _precio_y_cantidad_tabla(texto):
    """Fila de tabla 'SKU … cantidad precio importe': solo se acepta si cantidad × precio = importe."""
    numeros = [_a_numero(n) for n in re.findall(_NUM, texto)]
    numeros = [n for n in numeros if n is not None]
    if len(numeros) < 3:
        return None, None
    cantidad, precio, importe = numeros[-3:]
    if cantidad == int(cantidad) and 1 <= cantidad <= 1_000_000 and abs(cantidad * precio - importe) <= 0.05:
        return int(cantidad), precio
    return None, None


def _precio_explicito(texto):
    """Precio unitario escrito con etiqueta (P.U., Precio) o con S/. Nunca se infiere de otros números."""
    for patron in (
        rf"\b(?:P\.?\s*U\.?|PRECIO(?:\s+UNIT(?:ARIO)?\.?)?)\s*(?:\(S/\))?\s*[:=]?\s*(?:S/\.?\s*)?({_NUM})",
        rf"S/\.?\s*({_NUM})",
    ):
        match = re.search(patron, texto, re.I)
        if match:
            return _a_numero(match.group(1))
    return None


def _lineas_catalogo(conn, texto):
    productos = conn.execute(
        "SELECT sku,descripcion,talla FROM productos WHERE activo=1 ORDER BY length(sku) DESC"
    ).fetchall()
    encontrados = []
    vistas = set()
    lineas_texto = (texto or "").splitlines()
    patrones_sku = [re.compile(rf"(?<![A-Z0-9]){re.escape(p['sku'])}(?![A-Z0-9])", re.I) for p in productos]
    for indice, linea in enumerate(lineas_texto):
        for producto in productos:
            patron = re.compile(rf"(?<![A-Z0-9]){re.escape(producto['sku'])}(?![A-Z0-9])", re.I)
            match = patron.search(linea)
            if not match or producto["sku"] in vistas:
                continue
            cantidad = _cantidad_explicita(linea, match)
            resto = linea[match.end():]
            precio = _precio_explicito(resto)
            if cantidad is None or precio is None:
                # La celda de producto suele ocupar dos líneas: SKU arriba y cantidad/precio/importe abajo.
                siguiente = lineas_texto[indice + 1] if indice + 1 < len(lineas_texto) else ""
                if any(p.search(siguiente) for p in patrones_sku):
                    siguiente = ""
                for contexto in (resto, f"{resto} {siguiente}"):
                    cant_tabla, precio_tabla = _precio_y_cantidad_tabla(contexto)
                    if cant_tabla is not None:
                        break
                cantidad = cantidad if cantidad is not None else cant_tabla
                precio = precio if precio is not None else precio_tabla
            encontrados.append({
                "sku": producto["sku"], "descripcion": producto["descripcion"],
                "talla": producto["talla"], "cantidad": cantidad, "precio": precio,
            })
            vistas.add(producto["sku"])
            if len(encontrados) >= 30:
                return encontrados
    return encontrados


def _enlazar(conn, cliente_id, referencias):
    cotizacion_id = pedido_id = None
    for referencia in referencias:
        if referencia.startswith("COT-"):
            partes = referencia.split("-")
            version = None
            if len(partes) > 2 and partes[-1].startswith("V") and partes[-1][1:].isdigit():
                version = int(partes.pop()[1:])
            numero = "-".join(partes)
            if version is not None:
                fila = conn.execute(
                    "SELECT id FROM cotizaciones WHERE cliente_id=? AND numero=? AND version=?",
                    (cliente_id, numero, version),
                ).fetchone()
            else:
                fila = conn.execute(
                    "SELECT id FROM cotizaciones WHERE cliente_id=? AND numero=? ORDER BY version DESC LIMIT 1",
                    (cliente_id, numero),
                ).fetchone()
            if fila:
                cotizacion_id = fila["id"]
        elif referencia.startswith("PED-"):
            fila = conn.execute(
                "SELECT id,cotizacion_id FROM pedidos WHERE cliente_id=? AND upper(codigo)=?",
                (cliente_id, referencia),
            ).fetchone()
            if fila:
                pedido_id, cotizacion_id = fila["id"], fila["cotizacion_id"]
        elif referencia.startswith(("OC-", "OC/")):
            fila = conn.execute(
                "SELECT id,cotizacion_id FROM pedidos WHERE cliente_id=? AND upper(oc_ref)=?",
                (cliente_id, referencia),
            ).fetchone()
            if fila:
                pedido_id, cotizacion_id = fila["id"], fila["cotizacion_id"]
    return cotizacion_id, pedido_id


def interpretar(contenido, tipo, conn, cliente_id):
    """Extrae referencias y SKUs reconocibles. Los importes/cantidades no se infieren."""
    if tipo not in TIPOS_DOCUMENTO:
        return {"ok": False, "motivo": "TIPO_INVALIDO"}
    lectura = pdf_contacto.extraer_texto_pdf(contenido)
    if not lectura["ok"]:
        return lectura
    texto = lectura["texto"]
    referencias = _referencias(texto)
    cotizacion_id, pedido_id = _enlazar(conn, cliente_id, referencias)
    return {
        "ok": True,
        "motivo": "OK",
        "tipo": tipo,
        "tipo_detectado": _tipo_detectado(texto),
        "referencias": referencias,
        "lineas": _lineas_catalogo(conn, texto),
        "paginas": lectura["paginas"],
        "cotizacion_id": cotizacion_id,
        "pedido_id": pedido_id,
        "medio_pago": _medio_pago(texto),
    }


def mensaje_resumen(nombre, resumen):
    etiquetas = {"OC_CLIENTE": "OC del cliente", "COTIZACION": "cotización"}
    referencias = resumen.get("referencias") or []
    lineas = resumen.get("lineas") or []
    texto = f"Recibí {nombre} y lo leí como {etiquetas.get(resumen['tipo'], 'documento')}."
    if resumen.get("tipo_detectado") not in ("NO_IDENTIFICADO", resumen.get("tipo")):
        texto += (f" El contenido parece ser una {etiquetas.get(resumen['tipo_detectado'], 'clase distinta de documento')}; "
                  "revisa que hayas seleccionado el tipo correcto.")
    if referencias:
        texto += " Referencias detectadas: " + ", ".join(referencias[:8]) + "."
    if lineas:
        leidas = []
        for linea in lineas[:8]:
            cantidad = f" · cantidad indicada: {linea['cantidad']}" if linea.get("cantidad") else " · cantidad por revisar"
            precio = f" · precio S/ {linea['precio']:.2f}" if linea.get("precio") is not None else ""
            leidas.append(f"{linea['sku']}{cantidad}{precio}")
        texto += " Productos del catálogo reconocidos: " + "; ".join(leidas) + "."
    if resumen.get("cotizacion_id") or resumen.get("pedido_id"):
        texto += " Encontré una referencia vinculada a un registro de esta cuenta."
    elif not referencias and not lineas:
        texto += " No encontré códigos o productos del catálogo que pueda identificar con seguridad."
    texto += " El PDF quedó adjunto a esta atención. Revisa los datos detectados: leer el archivo no crea ni confirma una cotización o pedido."
    return texto[:2400]


def guardar(conn, directorio, cliente_id, tipo, nombre, contenido, actor, rol, usuario_id=None, ahora=None):
    """Guarda el original fuera de la carpeta pública y solo persiste un resumen sin texto extraído."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    if not nombre or not str(nombre).lower().endswith(".pdf"):
        return {"ok": False, "motivo": "EXTENSION_INVALIDA"}
    resumen = interpretar(contenido, tipo, conn, cliente_id)
    if not resumen["ok"]:
        return resumen
    nombre_seguro = secure_filename(Path(str(nombre)).name)[:120] or "documento.pdf"
    clave = uuid.uuid4().hex + ".pdf"
    raiz = Path(directorio)
    raiz.mkdir(parents=True, exist_ok=True)
    destino = raiz / clave
    try:
        with destino.open("xb") as archivo:
            archivo.write(contenido)
        datos_resumen = {k: resumen[k] for k in (
            "tipo", "tipo_detectado", "referencias", "lineas", "paginas", "cotizacion_id", "pedido_id", "medio_pago")}
        cot_id, ped_id = resumen.get("cotizacion_id"), resumen.get("pedido_id")
        with transaccion(conn):
            cursor = conn.execute(
                """INSERT INTO documentos_pdf
                   (cliente_id,tipo,nombre_original,clave_archivo,tamano,sha256,resumen,
                    cotizacion_id,pedido_id,subido_por_rol,usuario_id,creado)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cliente_id, tipo, nombre_seguro, clave, len(contenido), hashlib.sha256(contenido).hexdigest(),
                 json.dumps(datos_resumen, ensure_ascii=False), cot_id, ped_id, rol, usuario_id,
                 ahora.isoformat(timespec="seconds")),
            )
            archivo_id = cursor.lastrowid
            registrar(conn, actor, "CARGAR_PDF_COMERCIAL", f"documento:{archivo_id}", "OK",
                      {"tipo": tipo, "bytes": len(contenido), "sha256": hashlib.sha256(contenido).hexdigest()}, ahora)
        return {"ok": True, "id": archivo_id, "nombre": nombre_seguro, "resumen": datos_resumen}
    except Exception:
        destino.unlink(missing_ok=True)
        raise


def listar(conn, cliente_id):
    filas = conn.execute(
        "SELECT id,tipo,nombre_original,clave_archivo,tamano,resumen,cotizacion_id,pedido_id,creado "
        "FROM documentos_pdf WHERE cliente_id=? ORDER BY id DESC LIMIT 30", (cliente_id,)
    ).fetchall()
    salida = []
    for fila in filas:
        dato = dict(fila)
        try:
            dato["resumen"] = json.loads(dato["resumen"] or "{}")
        except ValueError:
            dato["resumen"] = {}
        salida.append(dato)
    return salida


def obtener(conn, archivo_id):
    fila = conn.execute(
        "SELECT id,cliente_id,tipo,nombre_original,clave_archivo,tamano,sha256,resumen,cotizacion_id,pedido_id "
        "FROM documentos_pdf WHERE id=?", (archivo_id,)
    ).fetchone()
    return dict(fila) if fila else None


def ruta_archivo(directorio, clave):
    if not isinstance(clave, str) or not re.fullmatch(r"[a-f0-9]{32}\.pdf", clave):
        return None
    ruta = Path(directorio) / clave
    return ruta if ruta.is_file() else None


def _soles(valor):
    return f"S/ {float(valor):,.2f}"


def registrar_cotizacion(conn, directorio, cliente_id, nombre, contenido, actor, rol, usuario_id=None, ahora=None):
    """Lee una cotización en PDF y la registra SOLO si cada línea trae cantidad y un precio igual al del catálogo.

    No negocia nada: si el precio no coincide (descuentos incluidos) no se crea la cotización y se informa
    la diferencia. El PDF queda guardado en la atención en todos los casos."""
    guardado = guardar(conn, directorio, cliente_id, "COTIZACION", nombre, contenido, actor, rol, usuario_id, ahora)
    if not guardado.get("ok"):
        return guardado
    resumen = guardado["resumen"]
    base = {"ok": False, "nombre": guardado["nombre"], "documento_id": guardado["id"]}
    ahora_ = ahora or datetime.now().replace(microsecond=0)

    if resumen.get("cotizacion_id"):
        previa = conn.execute("SELECT numero,version,estado FROM cotizaciones WHERE id=?",
                              (resumen["cotizacion_id"],)).fetchone()
        return base | {"motivo": "YA_REGISTRADA", "codigo": f"{previa['numero']}-v{previa['version']}",
                       "estado_cotizacion": previa["estado"]}

    lineas = resumen.get("lineas") or []
    if not lineas:
        return base | {"motivo": "SIN_LINEAS"}
    incompletas = [l["sku"] for l in lineas if not l.get("cantidad") or l.get("precio") is None]
    if incompletas:
        return base | {"motivo": "DATOS_INCOMPLETOS", "skus": incompletas}

    diferencias = []
    for linea in lineas:
        producto = conn.execute("SELECT precio_lista FROM productos WHERE sku=? AND activo=1", (linea["sku"],)).fetchone()
        lista = producto["precio_lista"] if producto else None
        if lista is None:
            diferencias.append({"sku": linea["sku"], "codigo": "PRECIO_NO_CONFIRMADO", "en_pdf": linea["precio"]})
        elif not mr._precio_igual(linea["precio"], lista):
            diferencias.append({"sku": linea["sku"], "codigo": "PRECIO_DISTINTO",
                                "catalogo": lista, "en_pdf": linea["precio"]})
    if diferencias:
        registrar(conn, actor, "COTIZACION_DESDE_PDF", f"documento:{guardado['id']}", "RECHAZADO",
                  {"motivo": "PRECIO_NO_COINCIDE", "diferencias": diferencias}, ahora_)
        return base | {"motivo": "PRECIO_NO_COINCIDE", "diferencias": diferencias}

    items = [{"sku": l["sku"], "cantidad": l["cantidad"]} for l in lineas]
    cot = mr.crear_cotizacion(conn, cliente_id, items, ahora_, actor)
    if not cot.get("ok"):
        return base | {"motivo": cot.get("motivo") or cot.get("tipo") or "NO_REGISTRADA",
                       "estado_cotizacion": cot.get("estado"), "escalamiento_id": cot.get("escalamiento_id"),
                       "errores": cot.get("errores")}
    conn.execute("UPDATE documentos_pdf SET cotizacion_id=? WHERE id=?", (cot["cotizacion_id"], guardado["id"]))
    registrar(conn, actor, "COTIZACION_DESDE_PDF", f"cotizacion:{cot['cotizacion_id']}", "REGISTRADA",
              {"documento_id": guardado["id"], "lineas": len(lineas)}, ahora_)
    return {"ok": True, "nombre": guardado["nombre"], "documento_id": guardado["id"], "cotizacion": cot}


def mensaje_registro_cotizacion(res):
    """Texto para el chat: qué pasó con la cotización cargada en PDF."""
    nombre = res.get("nombre", "el PDF")
    if res.get("ok"):
        cot = res["cotizacion"]
        detalle = "; ".join(f"{l['sku']} × {l['cantidad']} a {_soles(l['precio_unitario'])}" for l in cot["lineas"][:8])
        return (f"Leí {nombre} y los precios coinciden con el catálogo. Registré la cotización {cot['codigo']}: "
                f"{detalle}. Total {_soles(cot['total'])} (sin IGV). Vigente hasta {cot['vigente_hasta'][:10]}. "
                "Para convertirla en pedido, elige «Enviar mi OC».")
    motivo = res.get("motivo")
    if motivo == "YA_REGISTRADA":
        return (f"Recibí {nombre}, pero esa cotización ya existe en esta cuenta como {res['codigo']} "
                f"({res['estado_cotizacion'].lower()}). No registré una nueva.")
    if motivo == "SIN_LINEAS":
        return (f"Recibí {nombre}, pero no encontré productos del catálogo (por código SKU) para cotizar. "
                "No registré ninguna cotización.")
    if motivo == "DATOS_INCOMPLETOS":
        return (f"Recibí {nombre}, pero no pude leer la cantidad o el precio unitario de: {', '.join(res['skus'])}. "
                "No registré la cotización. Usa un PDF digital con cantidad y precio por línea, o arma la cotización en el chat.")
    if motivo == "PRECIO_NO_COINCIDE":
        filas = []
        for d in res["diferencias"][:8]:
            if d["codigo"] == "PRECIO_NO_CONFIRMADO":
                filas.append(f"• {d['sku']}: el catálogo aún no tiene precio confirmado (en el PDF {_soles(d['en_pdf'])})")
            else:
                filas.append(f"• {d['sku']}: precio distinto (catálogo {_soles(d['catalogo'])}, en el PDF {_soles(d['en_pdf'])})")
        return (f"Recibí {nombre}, pero no pude registrarla porque los precios no coinciden con el catálogo:\n"
                + "\n".join(filas)
                + "\nNo se creó ninguna cotización. Si necesitas otro precio, usa «Pedir un descuento»; "
                  "solo una persona de SEGCAL puede autorizarlo.")
    if res.get("escalamiento_id"):
        return (f"Recibí {nombre}, pero la cotización necesita revisión de una persona de SEGCAL "
                f"(escalamiento ESC-{res['escalamiento_id']:04d}). No se registró todavía.")
    return f"Recibí {nombre}, pero no pude registrar la cotización ({motivo or 'revisa los datos del PDF'})."


# ---------------------------------------------------------------- OC en PDF
def _resolver_cotizacion(conn, cliente_id, referencias, lineas):
    """Cotización a la que apunta la OC.

    1) Por el código COT del documento.  2) Sin código: entre las vigentes con los mismos productos, la que
    coincide en cantidades y precios; si varias son idénticas, la más reciente. 3) Si ninguna coincide exacto
    y hay una sola con esos productos, esa (para informar la diferencia); si hay varias, se pide el código.
    Devuelve (cotizacion_id, motivo_si_no_se_pudo, cuantas_identicas)."""
    codigos = [r for r in referencias if r.startswith("COT-")]
    if codigos:
        for codigo in codigos:
            cot_id, _ = _enlazar(conn, cliente_id, [codigo])
            if cot_id:
                return cot_id, None, 1
        return None, "COT_NO_ENCONTRADA", 0
    skus = {l["sku"] for l in lineas}
    pedido = {l["sku"]: (l["cantidad"], l["precio"]) for l in lineas}
    candidatas, exactas = [], []
    for f in conn.execute("SELECT id FROM cotizaciones WHERE cliente_id=? AND estado='VIGENTE' ORDER BY id DESC",
                          (cliente_id,)):
        cot_lineas = mr._lineas_cotizacion(conn, f["id"])
        if {x["sku"] for x in cot_lineas} != skus:
            continue
        candidatas.append(f["id"])
        if all(x["cantidad"] == pedido[x["sku"]][0] and mr._precio_igual(pedido[x["sku"]][1], x["precio_unitario"])
               for x in cot_lineas):
            exactas.append(f["id"])
    if exactas:
        return exactas[0], None, len(exactas)            # ORDER BY id DESC: la más reciente
    if len(candidatas) == 1:
        return candidatas[0], None, 1
    return None, ("SIN_COTIZACION_VIGENTE" if not candidatas else "VARIAS_COTIZACIONES"), 0


def registrar_oc_pdf(conn, directorio, cliente_id, nombre, contenido, actor, rol, usuario_id=None,
                     ahora=None, inventario=None):
    """Lee una OC en PDF y la valida con las mismas reglas que el formulario de OC.

    Cantidades y precios salen del PDF (no se copian de la cotización), el número de OC lo asigna el sistema y,
    como el PDF no trae receptor ni dirección, el cliente los confirma después en su cotización."""
    ahora_ = ahora or datetime.now().replace(microsecond=0)
    sha = hashlib.sha256(contenido).hexdigest()
    for fila in conn.execute("SELECT resumen FROM documentos_pdf WHERE cliente_id=? AND sha256=? AND tipo='OC_CLIENTE'",
                             (cliente_id, sha)):
        previo = json.loads(fila["resumen"]).get("oc_ref")
        if previo:
            return {"ok": False, "motivo": "YA_PROCESADA", "nombre": Path(str(nombre)).name, "oc_ref": previo}
    guardado = guardar(conn, directorio, cliente_id, "OC_CLIENTE", nombre, contenido, actor, rol, usuario_id, ahora_)
    if not guardado.get("ok"):
        return guardado
    resumen = guardado["resumen"]
    base = {"ok": False, "nombre": guardado["nombre"], "documento_id": guardado["id"]}
    lineas = resumen.get("lineas") or []
    if not lineas:
        return base | {"motivo": "SIN_LINEAS"}
    incompletas = [l["sku"] for l in lineas if not l.get("cantidad") or l.get("precio") is None]
    if incompletas:
        return base | {"motivo": "DATOS_INCOMPLETOS", "skus": incompletas}

    mr.refrescar_vencimientos(conn, ahora_)
    cot_id, motivo, identicas = _resolver_cotizacion(conn, cliente_id, resumen.get("referencias") or [], lineas)
    if motivo:
        return base | {"motivo": motivo, "referencias": [r for r in resumen.get("referencias") or [] if r.startswith("COT-")]}
    cot = conn.execute("SELECT numero,version,estado,condicion_pago,dias_credito FROM cotizaciones WHERE id=?",
                       (cot_id,)).fetchone()
    codigo = f"{cot['numero']}-v{cot['version']}"
    vigente = conn.execute("SELECT numero,version FROM cotizaciones WHERE cliente_id=? AND numero=? AND estado='VIGENTE' "
                           "ORDER BY version DESC LIMIT 1", (cliente_id, cot["numero"])).fetchone()
    contexto = {"cotizacion": codigo, "estado_cotizacion": cot["estado"], "identicas": identicas,
                "vigente": f"{vigente['numero']}-v{vigente['version']}" if vigente else None}

    medio = resumen.get("medio_pago")
    if not medio and cot["condicion_pago"] == "credito":
        medio = f"CREDITO_{cot['dias_credito']}"
    items = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio"]} for l in lineas]
    ref = mr.generar_oc_ref(conn, ahora_)
    r = mr.registrar_oc(conn, cliente_id, cot_id, ref, items, ahora_, actor, medio_pago=medio or "PENDIENTE",
                        inventario=inventario, entrega={}, entrega_por_confirmar=True)
    salida = base | contexto | {"oc_ref": ref, "estado": r.get("estado"), "codigo": r.get("codigo"),
                                "cotizacion_id": cot_id, "medio_pago": medio, "entrega_id": r.get("entrega_id"),
                                "motivo": r.get("motivo"), "diferencias": r.get("diferencias"),
                                "escalamiento_id": r.get("escalamiento_id")}
    if r.get("ok"):
        resumen = resumen | {"oc_ref": ref, "cotizacion_id": cot_id}
        conn.execute("UPDATE documentos_pdf SET cotizacion_id=?, resumen=? WHERE id=?",
                     (cot_id, json.dumps(resumen, ensure_ascii=False), guardado["id"]))
        registrar(conn, actor, "OC_DESDE_PDF", f"documento:{guardado['id']}", r.get("estado") or "OK",
                  {"oc_ref": ref, "cotizacion": codigo}, ahora_)
        return salida | {"ok": True}
    registrar(conn, actor, "OC_DESDE_PDF", f"documento:{guardado['id']}", "RECHAZADO",
              {"motivo": r.get("motivo"), "cotizacion": codigo}, ahora_)
    return salida


def mensaje_registro_oc(res):
    """Texto para el chat con el resultado de una OC cargada en PDF."""
    nombre = res.get("nombre", "el PDF")
    motivo = res.get("motivo")
    cot, vigente = res.get("cotizacion"), res.get("vigente")
    if res.get("ok") and (res.get("identicas") or 1) > 1:
        nota = (f" (había {res['identicas']} cotizaciones vigentes idénticas; la vinculé con la más reciente, {cot})")
    else:
        nota = ""
    if res.get("ok"):
        if res.get("estado") == mr.PENDIENTE_ENTREGA:
            if res.get("formulario"):
                return (f"Leí {nombre} y la OC coincide con la cotización {cot}{nota}. Le asigné el número {res['oc_ref']}. "
                        "Abajo dejé el formulario de tu OC con lo que leí del PDF: completa el receptor, la dirección, "
                        "la fecha y el horario de entrega, confirma los datos y se genera el pedido.")
            return (f"Leí {nombre} y la OC coincide con la cotización {cot}{nota}. La registré como {res['oc_ref']}. "
                    "Falta un paso: confirma el receptor, la dirección y la fecha de entrega en tu cotización "
                    "(sección «Confirma los datos de entrega»). El pedido se genera después de tu confirmación.")
        if res.get("estado") == "ACEPTADO":
            return (f"Leí {nombre} y la OC coincide con la cotización {cot}{nota}. Pedido {res['codigo']} aceptado con la OC "
                    f"{res['oc_ref']}. Las unidades quedaron separadas.")
        return (f"Leí {nombre} y la OC coincide con la cotización {cot}{nota}. Quedó como pedido {res['codigo']}, pero la "
                f"disponibilidad requiere revisión de SEGCAL (ESC-{res['escalamiento_id']:04d}). Todavía no hay unidades separadas.")
    if motivo == "YA_PROCESADA":
        return f"Ese PDF ya fue procesado antes como OC {res['oc_ref']}. No lo registré de nuevo."
    if motivo == "SIN_LINEAS":
        return f"Recibí {nombre}, pero no encontré productos del catálogo (por código SKU). No registré ninguna OC."
    if motivo == "DATOS_INCOMPLETOS":
        return (f"Recibí {nombre}, pero no pude leer la cantidad o el precio unitario de: {', '.join(res['skus'])}. "
                "No registré la OC. Usa un PDF digital con cantidad y precio por línea, o usa «Enviar mi OC».")
    if motivo == "COT_NO_ENCONTRADA":
        return (f"Recibí {nombre}, pero no encontré en esta cuenta la cotización {', '.join(res.get('referencias') or [])}. "
                "No registré la OC. Revisa el código o usa «Enviar mi OC».")
    if motivo == "SIN_COTIZACION_VIGENTE":
        return (f"Recibí {nombre}, pero no hay una cotización vigente con esos productos y el PDF no indica el código COT. "
                "No registré la OC. Primero arma o carga la cotización.")
    if motivo == "VARIAS_COTIZACIONES":
        return (f"Recibí {nombre}, pero hay varias cotizaciones vigentes con esos productos y ninguna coincide en cantidad "
                "y precio con la OC. Escribe el código COT en la OC y vuelve a enviarla.")
    if motivo == "OC_NO_COINCIDE":
        previo = (f"La cotización {cot} ya no está vigente; comparé la OC con la versión vigente {vigente}.\n"
                  if res.get("estado_cotizacion") == "SUPERSEDIDA" and vigente else "")
        return (f"Leí {nombre}. {previo}No puedo aceptar esa OC porque no coincide con la cotización:\n"
                + "\n".join(f"• {diferencia(x)}" for x in res.get("diferencias") or [])
                + f"\nNo se creó ningún pedido ni se separó stock. Avisé a una persona de SEGCAL (ESC-{res['escalamiento_id']:04d}). "
                  "Corrige la OC y vuelve a enviarla.")
    otros = {
        "VERSION_NO_VIGENTE": (f"La OC apunta a {cot}, una versión reemplazada" + (f"; la vigente es {vigente}." if vigente else ".")
                               + " Usa la versión vigente."),
        "COTIZACION_VENCIDA": f"La cotización {cot} venció. Para comprar hay que cotizar de nuevo a precios vigentes.",
        "COTIZACION_EXPIRADA": f"La cotización {cot} expiró porque se confirmó otra. Ya no se puede usar.",
        "COTIZACION_YA_USADA": f"La cotización {cot} ya generó un pedido.",
        "MEDIO_PAGO_INVALIDO": "El PDF no indica el medio de pago. Agrega «Medio de pago: Efectivo» (o Tarjeta) y vuelve a enviarla.",
        "MEDIO_PAGO_NO_COINCIDE": "El medio de pago del PDF no coincide con la condición aprobada de la cotización.",
        "CREDITO_REQUIERE_APROBACION": "El crédito requiere aprobación del supervisor; el PDF no lo habilita.",
        "CONDICION_SIN_APROBACION": "La cotización tiene descuento o crédito sin aprobación registrada.",
        "ENTREGA_POR_CONFIRMAR": "Faltan los datos de entrega: el cliente debe confirmarlos.",
    }
    if motivo in otros:
        return f"Recibí {nombre}. {otros[motivo]} No se creó ningún pedido."
    return f"Recibí {nombre}, pero no pude registrar la OC ({motivo or 'revisa los datos del PDF'})."
