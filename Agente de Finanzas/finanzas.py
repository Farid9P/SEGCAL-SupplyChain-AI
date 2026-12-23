"""Control de facturación para la demo PC4."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from urllib.request import Request, urlopen

from sie_pc4 import VERIFICADO, cargar_mapa, normalizar


PENDIENTE = "PENDIENTE_DE_REVISION"
LISTO = "LISTO_PARA_FACTURAR"
FACTURADO = "FACTURA_REGISTRADA"


def conectar(ruta):
    db = sqlite3.connect(ruta)
    db.row_factory = sqlite3.Row
    return db


def inicializar(ruta):
    with closing(conectar(ruta)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS eventos (
                id_evento TEXT PRIMARY KEY, orden TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conformidades (
                orden TEXT PRIMARY KEY, guia TEXT NOT NULL, referencia TEXT NOT NULL,
                fecha TEXT NOT NULL, confirmante TEXT NOT NULL, cantidades TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS facturas (
                orden TEXT PRIMARY KEY, folio TEXT NOT NULL UNIQUE,
                emision TEXT NOT NULL, vencimiento TEXT NOT NULL, centavos INTEGER NOT NULL,
                evidencia TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bitacora (
                id INTEGER PRIMARY KEY, orden TEXT NOT NULL, fecha TEXT NOT NULL,
                actor TEXT NOT NULL, accion TEXT NOT NULL, estado TEXT NOT NULL, evidencia TEXT NOT NULL
            );
        """)


def decimal(valor):
    try:
        n = Decimal(str(valor))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Valor numérico inválido.") from exc
    if not n.is_finite() or n < 0 or n >= 10**12:
        raise ValueError("Valor numérico fuera de rango.")
    return n


def centavos(valor):
    n = decimal(valor) * 100
    if n != n.to_integral_value():
        raise ValueError("El importe admite hasta dos decimales.")
    return int(n)


class FuentesHTTP:
    def __init__(self, orquestador, token):
        self.orquestador = orquestador.rstrip("/")
        self.token = token

    def solicitar(self, ruta, metodo="GET"):
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self.token}"}
        with urlopen(Request(self.orquestador + ruta, headers=headers, method=metodo), timeout=12) as respuesta:
            return json.load(respuesta)

    def eventos(self):
        return self.solicitar("/api/pc4/despachos")

    def confirmar(self, evento):
        return self.solicitar("/api/pc4/despachos/" + quote(evento, safe="") + "/confirmar", "POST")

    def expediente(self, orden):
        return self.solicitar("/api/pc4/expedientes/" + quote(orden, safe=""))


def sincronizar(db, fuentes):
    avisos = []
    recibidos = 0
    try:
        eventos = fuentes.eventos()
    except (OSError, ValueError):
        return 0, ["La bandeja del Orquestador no está disponible. Reintenta la sincronización."]
    if not isinstance(eventos, list):
        return 0, ["Logística devolvió una bandeja con formato inválido."]
    for evento in eventos:
        if not isinstance(evento, dict) or evento.get("tipo") != "pedido_despachado":
            continue
        contenido = evento.get("contenido", {})
        orden = contenido.get("id_orden", "") if isinstance(contenido, dict) else ""
        evento_id = evento.get("id_evento")
        if (not isinstance(evento_id, str) or not evento_id or not isinstance(orden, str)
                or not re.fullmatch(r"\d{4}-\d{6}", orden)
                or not isinstance(contenido.get("id_guia"), str) or not contenido["id_guia"]):
            avisos.append("Logística envió un despacho con identificadores incompletos.")
            continue
        payload = json.dumps(contenido, ensure_ascii=False, sort_keys=True)
        with db:
            recibidos += db.execute(
                "INSERT OR IGNORE INTO eventos VALUES (?,?,?)", (evento_id, orden, payload)
            ).rowcount
        guardado = db.execute("SELECT payload FROM eventos WHERE id_evento=?", (evento_id,)).fetchone()
        if guardado["payload"] != payload:
            avisos.append(f"El evento {evento_id} cambió de contenido. Requiere revisión.")
            continue
        try:
            fuentes.confirmar(evento_id)
        except (OSError, ValueError):
            avisos.append(f"Se conservó {evento_id}. Falta confirmar su recepción a Logística.")
    return recibidos, avisos


def obtener_documentos(db, fuentes, orden):
    eventos = db.execute("SELECT * FROM eventos WHERE orden=? ORDER BY id_evento", (orden,)).fetchall()
    ids = [e["id_evento"] for e in eventos]
    guias = list(dict.fromkeys(json.loads(e["payload"])["id_guia"] for e in eventos))
    doc = {"orden": orden, "eventos": ids, "guias": guias, "pedido": None, "guia": None, "lineas": [],
           "importe": None, "motivos": [], "verificacion": None}
    try:
        expediente = fuentes.expediente(orden)
        verificacion = expediente["verificacion"]
        if (expediente["orden"] != orden or verificacion["estado"] not in (VERIFICADO, PENDIENTE)
                or not isinstance(verificacion["motivos"], list)
                or not all(isinstance(m, str) for m in verificacion["motivos"])):
            raise ValueError
        pedido, guia, lineas = (expediente[campo] for campo in ("pedido", "guia", "lineas"))
        if verificacion["estado"] == VERIFICADO and (not pedido or not guia or not lineas or verificacion["motivos"]):
            raise ValueError
        if verificacion["estado"] == VERIFICADO and set(guias) != set(expediente.get("guias", guias)):
            raise ValueError("Sincroniza todas las guías antes de registrar la conformidad.")
        if not isinstance(lineas, list):
            raise ValueError
        importe = centavos(pedido["total"]) if pedido else None
        doc.update(pedido=pedido, guia=guia, lineas=lineas, importe=importe, verificacion=verificacion)
        doc["motivos"].extend(verificacion["motivos"])
        if verificacion["estado"] == VERIFICADO and (not ids or sorted(expediente["eventos"]) != ids):
            doc["motivos"].append("Sincroniza los despachos nuevos antes de continuar.")
        elif verificacion["estado"] == PENDIENTE and not doc["motivos"]:
            doc["motivos"].append("El Orquestador dejó la verificación pendiente.")
    except (OSError, ValueError, TypeError, KeyError):
        doc["motivos"].append("El Orquestador no entregó un expediente válido. Reintenta la consulta.")
    return doc


def evaluar(doc, conformidad):
    motivos = list(doc["motivos"])
    cantidades = [{**linea, "aceptado": None} for linea in doc["lineas"]]
    guia = doc["guia"]
    if not conformidad:
        motivos.append("Falta registrar la conformidad del cliente.")
    elif guia and cantidades:
        try:
            aceptado = json.loads(conformidad["cantidades"])
            for fila in cantidades:
                sku = fila["sku"]
                aceptacion = decimal(aceptado[sku]) if sku in aceptado else None
                if aceptacion is not None:
                    fila["aceptado"] = str(aceptacion)
                if aceptacion != decimal(fila["guia"]):
                    motivos.append(f"La cantidad aceptada de {sku} difiere del despacho verificado.")
            if (conformidad["guia"] != guia["id_guia"] or set(aceptado) != {fila["sku"] for fila in cantidades}
                    or conformidad["fecha"] < guia["fecha_traslado"]):
                motivos.append("La conformidad debe corresponder a esta guía, sus líneas y su fecha.")
        except (KeyError, TypeError, ValueError) as exc:
            motivos.append(str(exc) if isinstance(exc, ValueError) else "Faltan campos para evaluar la conformidad.")
    verificacion = doc["verificacion"] or {}
    return {"estado": PENDIENTE if motivos else LISTO, "motivos": motivos, "cantidades": cantidades,
            "responsable": (verificacion.get("responsable", "Orquestador") if doc["motivos"]
                            else "Administración")}


def proponer_constancia(doc, dato, mapa):
    """Prefiere coincidencias inequívocas y deja las demás celdas para revisar."""
    avisos = [f"Campo dudoso según la lectura: {texto}." for texto in dato.get("campos_dudosos", [])]
    orden = dato.get("numero_oc", "").strip()
    sufijo = doc["orden"][5:]
    numero = re.fullmatch(r"(?:OC\s*)?(\d{1,6})", orden, re.IGNORECASE)
    if numero and int(numero.group(1)) == int(sufijo):
        orden = doc["orden"]
    if orden != doc["orden"] or dato.get("id_guia") != doc["guia"]["id_guia"]:
        avisos.append("Revisa las referencias de OC y guía contra el documento.")
    if dato.get("conforme") is not True:
        avisos.append("La lectura no encontró una conformidad expresa.")
    cantidades = {}
    for item in doc["pedido"]["items"]:
        sku = normalizar(item["sku"])
        vinculo = mapa.get(sku)
        coincidencias = [fila for fila in dato["items"] if normalizar(fila["id_producto"]) == sku
                         or (normalizar(fila["id_producto"]), normalizar(fila["descripcion"])) == vinculo]
        if len(coincidencias) == 1 and coincidencias[0]["cantidad"] is not None:
            cantidades[sku] = str(decimal(coincidencias[0]["cantidad"]))
            if coincidencias[0].get("campos_dudosos"):
                avisos.append(f"Revisa los campos de la línea {sku}.")
        else:
            avisos.append(f"La cantidad aceptada de {sku} requiere transcripción.")
    if any(not dato.get(campo) for campo in ("referencia", "fecha", "confirmante")):
        avisos.append("Completa la referencia, la fecha y el confirmante.")
    try:
        fecha = date.fromisoformat(dato.get("fecha", "")).isoformat()
    except ValueError:
        fecha = ""
    return {**dato, "fecha": fecha, "orden": orden, "cantidades": cantidades, "avisos": avisos,
            "confianza": "Revisión necesaria" if avisos or not fecha else "Campos completos"}


def evidencia(doc, conformidad, resultado):
    pedido = doc["pedido"] or {}
    return {**resultado, "orden": doc["orden"], "pedido": pedido.get("codigo"), "oc_ref": pedido.get("oc_ref"),
            "cotizacion": pedido.get("cotizacion"), "version": pedido.get("version"),
            "guias": doc["guias"], "eventos": doc["eventos"], "importe_centavos": doc["importe"],
            "verificacion_orquestador": doc["verificacion"],
            "conformidad": dict(conformidad) if conformidad else None}


def detalle_factura(pedido):
    return {"cliente_id": pedido.get("cliente_id"), "cliente": pedido.get("cliente"), "ruc": pedido.get("cliente_ruc"),
            "medio_pago": pedido["medio_pago"], "items": pedido["items"], "entrega": pedido.get("entrega")}


def anotar(db, orden, actor, accion, resultado):
    db.execute("INSERT INTO bitacora(orden,fecha,actor,accion,estado,evidencia) VALUES (?,?,?,?,?,?)",
               (orden, datetime.now(timezone.utc).isoformat(timespec="seconds"), actor,
                accion, resultado["estado"], json.dumps(resultado, ensure_ascii=False)))


SERIE_FACTURA_PRUEBA = "FP01"   # «P» de prueba: no se confunde con las series oficiales de SmartClic


def siguiente_folio(db, ocupado=None):
    """Folio correlativo de la factura de prueba (FP01-000001, FP01-000002…). Lo asigna el sistema, no el operador.

    `ocupado(folio)` permite descartar folios ya usados en otra fuente (p. ej. cuentas por cobrar importadas)."""
    prefijo = SERIE_FACTURA_PRUEBA + "-"
    usados = [int(fila["folio"][len(prefijo):]) for fila in db.execute(
        "SELECT folio FROM facturas WHERE folio LIKE ?", (prefijo + "%",)) if fila["folio"][len(prefijo):].isdigit()]
    numero = max(usados, default=0) + 1
    while True:
        folio = f"{prefijo}{numero:06d}"
        if not db.execute("SELECT 1 FROM facturas WHERE folio=?", (folio,)).fetchone() and not (ocupado and ocupado(folio)):
            return folio
        numero += 1


def validar_factura(formulario, doc, folio=None):
    folio = (folio or formulario.get("folio", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,39}", folio):
        raise ValueError("Indica un folio de factura de prueba válido.")
    emision = date.fromisoformat(formulario.get("emision", ""))
    vencimiento = date.fromisoformat(formulario.get("vencimiento", ""))
    pedido = doc["pedido"]
    dias = {"CREDITO_15": 15, "CREDITO_30": 30}.get(pedido["medio_pago"], 0)
    importe = centavos(formulario.get("importe", ""))
    if importe <= 0 or importe != doc["importe"]:
        raise ValueError("El importe debe coincidir con el total aprobado por Comercial.")
    if emision < date.fromisoformat(doc["guia"]["fecha_traslado"]) or vencimiento != emision + timedelta(days=dias):
        raise ValueError("Revisa la fecha de emisión y el vencimiento según la condición de pago.")
    return folio, emision.isoformat(), vencimiento.isoformat(), importe
