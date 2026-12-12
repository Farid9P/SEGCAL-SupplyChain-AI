"""Cruce y coordinación de los documentos entre los agentes de PC4."""
import csv
import json
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


VERIFICADO = "VERIFICADO"
PENDIENTE = "PENDIENTE_DE_REVISION"


def normalizar(valor):
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    return " ".join("".join(c for c in texto if not unicodedata.combining(c)).upper().split())


def cargar_mapa(ruta):
    with open(ruta, encoding="utf-8-sig", newline="") as archivo:
        return {
            normalizar(row["sku_comercial"]): (
                normalizar(row["id_producto_logistica"]), normalizar(row["descripcion_logistica"])
            )
            for row in csv.DictReader(archivo)
        }


class AgentesHTTP:
    def __init__(self, comercial, logistica, token_comercial):
        self.comercial = comercial.rstrip("/")
        self.logistica = logistica.rstrip("/")
        self.token = token_comercial

    def _solicitar(self, url, metodo="GET", token=""):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with urlopen(Request(url, headers=headers, method=metodo), timeout=3) as respuesta:
            return json.load(respuesta)

    def eventos(self, orden=None):
        filtros = {"destino": "administracion", "solo_pendientes": "false" if orden else "true",
                   "tipo": "pedido_despachado"}
        if orden:
            filtros["id_orden"] = orden
        datos = self._solicitar(self.logistica + "/eventos/salida?" + urlencode(filtros))
        if not isinstance(datos, list):
            raise ValueError("Bandeja de despachos inválida.")
        return datos

    def confirmar(self, evento):
        ruta = "/eventos/salida/" + quote(evento, safe="") + "/confirmar"
        return self._solicitar(self.logistica + ruta + "?destino=administracion&tipo=pedido_despachado", "POST")

    def pedido(self, orden):
        ruta = "/api/finanzas/pedidos/" + quote(orden, safe="")
        return self._solicitar(self.comercial + ruta, token=self.token)

    def guia(self, guia):
        return self._solicitar(self.logistica + "/api/guias/" + quote(guia, safe=""))


def _cantidad(valor):
    try:
        cantidad = Decimal(str(valor))
    except InvalidOperation as exc:
        raise ValueError("Cantidad inválida en el pedido o la guía.") from exc
    if not cantidad.is_finite() or not 0 < cantidad < 10**12:
        raise ValueError("Cantidad inválida en el pedido o la guía.")
    return cantidad


def _comparar_lineas(pedido, guia, mapa):
    lineas, motivos = [], []
    despachado = {}
    for fila in guia["items"]:
        clave = (normalizar(fila["id_producto"]), normalizar(fila["descripcion"]))
        unidad = normalizar(fila["unidad"])
        acumulada, unidad_previa = despachado.get(clave, (Decimal(0), unidad))
        if unidad != unidad_previa:
            raise ValueError("Logística: una variante de la guía tiene unidades de medida distintas.")
        despachado[clave] = (acumulada + _cantidad(fila["cantidad"]), unidad)
    mapeados = set()
    for fila in pedido["items"]:
        sku = normalizar(fila["sku"])
        clave = mapa.get(sku)
        if clave is None or clave in mapeados:
            raise ValueError(f"El SKU {sku} carece de correspondencia logística inequívoca.")
        mapeados.add(clave)
        cantidad = _cantidad(fila["cantidad"])
        salida, unidad = despachado.get(clave, (Decimal(0), ""))
        lineas.append({"sku": sku, "pedido": str(cantidad), "guia": str(salida)})
        if cantidad != salida or unidad != normalizar(fila["unidad"]):
            motivos.append(f"Cantidad o unidad de la guía incompatible para {sku}.")
    if not mapeados or mapeados != set(despachado):
        motivos.append("Las variantes de la guía no coinciden con el pedido.")
    return lineas, motivos


def verificar_expediente(agentes, orden, mapa):
    resultado = {"orden": orden, "eventos": [], "guias": [], "pedido": None, "guia": None, "lineas": []}
    motivos = []
    responsable = "Orquestador"
    try:
        despachos = agentes.eventos(orden)
        por_guia = {}
        for evento in despachos:
            if evento["tipo"] != "pedido_despachado":
                continue
            contenido = evento["contenido"]
            if contenido["id_orden"] != orden:
                continue
            guia_id = contenido["id_guia"]
            por_guia.setdefault(guia_id, []).append(contenido)
            resultado["eventos"].append(evento["id_evento"])
        resultado["guias"] = list(por_guia)
    except (OSError, ValueError, KeyError, TypeError):
        motivos.append("Logística: la bandeja del pedido no está disponible o tiene datos inválidos.")
        por_guia = {}
    try:
        pedido = agentes.pedido(orden)
        if pedido["id_orden"] != orden or pedido["estado"] != "ACEPTADO" or pedido["moneda"] != "PEN":
            raise ValueError
        resultado["pedido"] = pedido
    except (OSError, ValueError, KeyError, TypeError):
        motivos.append("Comercial: falta un pedido aceptado y consultable para esta OC.")
        responsable = "Comercial"
    if len(por_guia) != 1:
        motivos.append("Logística: se requiere una sola guía vinculada al pedido.")
        if responsable == "Orquestador":
            responsable = "Logística"
    else:
        guia_id, eventos = next(iter(por_guia.items()))
        try:
            guia = agentes.guia(guia_id)
            if (guia["id_orden"] != orden or guia["id_guia"] != guia_id
                    or not all(e.get("completo") is True for e in eventos)):
                raise ValueError
            resultado["guia"] = guia
        except (OSError, ValueError, KeyError, TypeError):
            motivos.append("Logística: guía no disponible, incompatible o despacho parcial.")
            if responsable == "Orquestador":
                responsable = "Logística"
    pedido, guia = resultado["pedido"], resultado["guia"]
    if pedido and guia:
        ruc_pedido, ruc_guia = (normalizar(d.get("cliente_ruc")) for d in (pedido, guia))
        cliente_pedido, cliente_guia = normalizar(pedido.get("cliente")), normalizar(guia.get("cliente_nombre"))
        coincide_cliente = (ruc_pedido == ruc_guia if ruc_pedido and ruc_guia
                            else bool(cliente_pedido) and cliente_pedido == cliente_guia)
        if not coincide_cliente:
            motivos.append("La identidad del cliente de la guía no coincide con el pedido comercial.")
            responsable = "Comercial y Logística"
        esperado = {"oc_ref": pedido.get("oc_ref"), "pedido_comercial": pedido.get("codigo"),
                    "cotizacion": pedido.get("cotizacion"), "version": pedido.get("version")}
        if (not all(esperado.values()) or type(esperado["version"]) is not int or esperado["version"] < 1
                or pedido.get("trazabilidad") != esperado or guia.get("trazabilidad") != esperado
                or any(e.get("trazabilidad") not in (None, esperado) for e in eventos)):
            motivos.append("Revisa el vínculo de OC, pedido y versión de cotización entre Comercial y Logística.")
            responsable = "Comercial y Logística"
        try:
            resultado["lineas"], diferencias = _comparar_lineas(pedido, guia, mapa)
        except (KeyError, TypeError, ValueError) as exc:
            diferencias = [str(exc) if isinstance(exc, ValueError) else "Faltan campos en el detalle de pedido o guía."]
        if diferencias:
            motivos.extend(diferencias)
            responsable = "Comercial y Logística"
    resultado["verificacion"] = {
        "estado": PENDIENTE if motivos else VERIFICADO,
        "motivos": motivos,
        "responsable": responsable if motivos else "Finanzas",
        "siguiente": "Subsanar la evidencia y repetir la verificación." if motivos else "Revisar conformidad y facturación.",
        "verificado_en": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return resultado
