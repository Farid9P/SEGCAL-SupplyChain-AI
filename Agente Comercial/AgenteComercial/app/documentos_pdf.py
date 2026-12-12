"""Lectura local, archivo privado y trazabilidad de PDFs recibidos."""
import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from werkzeug.utils import secure_filename

from . import pdf_contacto
from .bitacora import registrar
from .db import transaccion

TIPOS_DOCUMENTO = {"OT_CLIENTE", "COTIZACION"}
_REFERENCIA = re.compile(
    r"(?<![A-Z0-9])(?:COT|PED|OC|OT)(?:[\s#:_-]+[A-Z0-9]+|[0-9]+[A-Z0-9]*)(?:[-/][A-Z0-9]+)*(?![A-Z0-9])",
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
    if re.search(r"\bORDEN\s+DE\s+TRABAJO\b|\bOT\s+DEL\s+CLIENTE\b", normal):
        return "OT_CLIENTE"
    if re.search(r"\bCOTIZACION\b|\bPRESUPUESTO\b", normal):
        return "COTIZACION"
    return "NO_IDENTIFICADO"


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


def _lineas_catalogo(conn, texto):
    productos = conn.execute(
        "SELECT sku,descripcion,talla FROM productos WHERE activo=1 ORDER BY length(sku) DESC"
    ).fetchall()
    encontrados = []
    vistas = set()
    for linea in (texto or "").splitlines():
        for producto in productos:
            patron = re.compile(rf"(?<![A-Z0-9]){re.escape(producto['sku'])}(?![A-Z0-9])", re.I)
            match = patron.search(linea)
            if not match or producto["sku"] in vistas:
                continue
            cantidad = _cantidad_explicita(linea, match)
            encontrados.append({
                "sku": producto["sku"], "descripcion": producto["descripcion"],
                "talla": producto["talla"], "cantidad": cantidad,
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
        elif referencia.startswith(("OC-", "OT-", "OC/", "OT/")):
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
    }


def mensaje_resumen(nombre, resumen):
    etiquetas = {"OT_CLIENTE": "OT del cliente", "COTIZACION": "cotización"}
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
            leidas.append(f"{linea['sku']}{cantidad}")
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
            "tipo", "tipo_detectado", "referencias", "lineas", "paginas", "cotizacion_id", "pedido_id")}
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
