"""Adaptadores provisionales para consultar Finanzas y Logística.

Las rutas HTTP son una propuesta de contrato para el Orquestador, aún no acordada
ni verificada. Si no hay URL, falla la llamada o la respuesta no valida, se usan
fixtures sintéticos locales cuando SIE_FALLBACK_SINTETICO está habilitado.
"""
import json
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import config, notificaciones, notificaciones_internas
from .bitacora import registrar

ESTADOS_LOGISTICA = {"PENDIENTE_DESPACHO", "EN_ALMACEN", "EN_CAMINO", "DESPACHO_PARCIAL",
                     "DESPACHADO", "ENTREGA_EN_RIESGO", "ENTREGADO", "INCIDENCIA"}


class AgentesIntegrados:
    def __init__(self, url="", timeout=2.0, api_key="", fallback=False, transporte=None, logistica_directa=None):
        self.url = (url or "").strip().rstrip("/")
        self.timeout = max(0.1, min(float(timeout), 10.0))
        self.api_key = api_key or ""
        self.fallback = bool(fallback)
        self.transporte = transporte
        self.logistica_directa = logistica_directa

    def _remoto(self, agente, ruta, datos):
        if self.transporte is not None:
            respuesta = self.transporte(agente, dict(datos))
        elif self.url:
            cuerpo = json.dumps(datos).encode("utf-8")
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            req = Request(self.url + ruta, data=cuerpo, headers=headers, method="POST")
            with urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    return None
                contenido = resp.read(32769)
            if len(contenido) > 32768:
                return None
            respuesta = json.loads(contenido.decode("utf-8"))
        else:
            return None
        return respuesta if isinstance(respuesta, dict) else None

    @staticmethod
    def _finanzas_valida(r):
        if not isinstance(r, dict) or r.get("situacion") not in ("AL_DIA", "MOROSO", "SIN_LINEA"):
            return None
        linea = r.get("linea_credito")
        if linea not in ("ACTIVA", "NO_AUTORIZADA"):
            return None
        limite, utilizado = r.get("limite"), r.get("utilizado")
        if (isinstance(limite, bool) or not isinstance(limite, (int, float)) or limite < 0
                or isinstance(utilizado, bool) or not isinstance(utilizado, (int, float)) or utilizado < 0
                or utilizado > limite or not all(map(lambda x: x < 1e12, (limite, utilizado)))):
            return None
        return {"situacion": r["situacion"], "linea_credito": linea, "limite": float(limite),
                "utilizado": float(utilizado), "disponible": float(limite - utilizado),
                "cerca_limite": bool(limite and utilizado / limite >= .8), "fuente": "ORQUESTADOR"}

    def finanzas(self, cliente_id, email=""):
        consultada_en = datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
        try:
            r = self._remoto("finanzas", "/api/finanzas/estado-cliente", {"cliente_id": int(cliente_id)})
            valido = self._finanzas_valida(r)
            if valido:
                return valido | {"cliente_id": int(cliente_id), "consultada_en": consultada_en}
        except Exception:  # noqa: BLE001 - falla externa, activa el respaldo configurado
            pass
        if not self.fallback:
            return {"situacion": "NO_DISPONIBLE", "linea_credito": "NO_AUTORIZADA", "limite": 0.0,
                    "utilizado": 0.0, "disponible": 0.0, "cerca_limite": False, "fuente": "NO_DISPONIBLE",
                    "cliente_id": int(cliente_id), "consultada_en": consultada_en}
        # Fixtures de demostración; no representan clientes ni saldos reales de SEGCAL.
        if (email or "").lower() == "cliente1@demo.pe":
            return {"situacion": "AL_DIA", "linea_credito": "ACTIVA", "limite": 25000.0,
                    "utilizado": 17500.0, "disponible": 7500.0, "cerca_limite": False,
                    "fuente": "LOCAL_SINTETICO", "cliente_id": int(cliente_id), "consultada_en": consultada_en}
        if (email or "").lower() == "cliente2@demo.pe":
            return {"situacion": "MOROSO", "linea_credito": "ACTIVA", "limite": 10000.0,
                    "utilizado": 9500.0, "disponible": 500.0, "cerca_limite": True,
                    "fuente": "LOCAL_SINTETICO", "cliente_id": int(cliente_id), "consultada_en": consultada_en}
        return {"situacion": "NO_DISPONIBLE", "linea_credito": "NO_AUTORIZADA", "limite": 0.0,
                "utilizado": 0.0, "disponible": 0.0, "cerca_limite": False, "fuente": "NO_DISPONIBLE",
                "cliente_id": int(cliente_id), "consultada_en": consultada_en}

    @staticmethod
    def _logistica_valida(r):
        if not isinstance(r, dict) or r.get("estado") not in ESTADOS_LOGISTICA:
            return None
        estado = r["estado"]
        señal = {"estado": estado, "incidencia": estado in ("INCIDENCIA", "ENTREGA_EN_RIESGO"),
                "fuente": "LOGISTICA" if r.get("fuente") == "LOGISTICA" else "ORQUESTADOR",
                "resumen": str(r.get("mensaje_cliente", ""))[:300]}
        if r.get("id_evento"):
            señal["id_evento"] = str(r["id_evento"])[:100]
        return señal

    def logistica(self, pedido_id, pedido_codigo, id_orden=None):
        if self.logistica_directa and id_orden:
            try:
                r = self.logistica_directa.estado_pedido(id_orden)
                valido = self._logistica_valida(r | {"fuente": "LOGISTICA"}) if isinstance(r, dict) else None
                if valido:
                    return valido
            except Exception:  # noqa: BLE001 - usa el contrato central o indica no disponible
                pass
        try:
            r = self._remoto("logistica", "/api/logistica/estado-pedido",
                             {"pedido_id": int(pedido_id), "pedido_codigo": str(pedido_codigo)[:40]})
            valido = self._logistica_valida(r)
            if valido:
                return valido
        except Exception:  # noqa: BLE001 - falla externa, activa el respaldo configurado
            pass
        if not self.fallback:
            return {"estado": "NO_DISPONIBLE", "incidencia": False, "fuente": "NO_DISPONIBLE"}
        # El sufijo de PED identifica escenarios repetibles: almacén, camino, entrega e incidencia.
        try:
            n = int(str(pedido_codigo).rsplit("-", 1)[-1])
        except ValueError:
            n = int(pedido_id)
        estado = ("EN_ALMACEN", "EN_CAMINO", "ENTREGADO", "INCIDENCIA")[(max(n, 1) - 1) % 4]
        return {"estado": estado, "incidencia": estado == "INCIDENCIA", "fuente": "LOCAL_SINTETICO"}

    def confirmar_evento_logistico(self, señal):
        if (self.logistica_directa and señal.get("fuente") == "LOGISTICA"
                and señal.get("id_evento")):
            return self.logistica_directa.confirmar_evento(señal["id_evento"])
        return False


def registrar_estado_logistico(conn, pedido, señal, actor, ahora=None):
    """Guarda el último estado, crea aviso solo ante cambio y registra trazabilidad."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    fecha = ahora.isoformat(timespec="seconds")
    ref = str(pedido["pedido_id"])
    cliente_id = conn.execute("SELECT cliente_id FROM pedidos WHERE id=?", (pedido["pedido_id"],)).fetchone()
    if not cliente_id:
        return dict(señal) | {"resumen": "", "consultada_en": fecha}
    # La ausencia de señal es un resultado de consulta, no un estado de despacho.
    # No se persiste en senales_agentes, que solo conserva señales remotas o de test.
    if señal.get("fuente") == "NO_DISPONIBLE":
        previo = conn.execute("SELECT estado,resumen,fuente,consultada_en FROM senales_agentes "
                              "WHERE agente='LOGISTICA' AND referencia=?", (ref,)).fetchone()
        if previo:
            return {"estado": previo["estado"], "resumen": previo["resumen"],
                    "incidencia": previo["estado"] in ("INCIDENCIA", "ENTREGA_EN_RIESGO"),
                    "fuente": previo["fuente"], "consultada_en": previo["consultada_en"]}
        return dict(señal) | {"resumen": "", "consultada_en": fecha}
    resumen = ""
    if señal["incidencia"]:
        resumen = señal.get("resumen") or "El equipo de Logística reporta una incidencia; una persona de SEGCAL revisará el caso."
    previo = conn.execute("SELECT estado,resumen,fuente FROM senales_agentes WHERE agente='LOGISTICA' AND referencia=?",
                          (ref,)).fetchone()
    cambio = not previo or (previo["estado"], previo["resumen"], previo["fuente"]) != (
        señal["estado"], resumen, señal["fuente"])
    conn.execute("INSERT INTO senales_agentes(agente,referencia,estado,resumen,fuente,consultada_en) VALUES ('LOGISTICA',?,?,?,?,?) "
                 "ON CONFLICT(agente,referencia) DO UPDATE SET estado=excluded.estado,resumen=excluded.resumen,"
                 "fuente=excluded.fuente,consultada_en=excluded.consultada_en",
                 (ref, señal["estado"], resumen, señal["fuente"], fecha))
    if cambio:
        registrar(conn, actor, "SENAL_LOGISTICA", f"pedido:{ref}", señal["estado"],
                  {"fuente": señal["fuente"], "incidencia": señal["incidencia"]}, ahora)
        if señal["fuente"] != "NO_DISPONIBLE":
            titulo = "Incidencia logística" if señal["incidencia"] else "Actualización de pedido"
            mensaje = resumen or f"El estado logístico de tu pedido cambió a {_nombre_estado(señal['estado'])}."
            if señal["fuente"] == "LOCAL_SINTETICO":
                mensaje += " Este es un escenario local de prueba."
            notificaciones.crear(conn, cliente_id["cliente_id"], "LOGISTICA", titulo, mensaje, fecha,
                                 pedido_id=pedido["pedido_id"])
            tipo_interno = "INCIDENCIA_LOGISTICA" if señal["incidencia"] else "ESTADO_LOGISTICO"
            titulo_interno = (f"Incidencia en pedido {pedido['codigo']}" if señal["incidencia"] else
                              f"Pedido {pedido['codigo']}: estado actualizado")
            mensaje_interno = (f"El pedido {pedido['codigo']} tiene una incidencia logística que requiere seguimiento."
                               if señal["incidencia"] else
                               f"El pedido {pedido['codigo']} cambió a {_nombre_estado(señal['estado'])}.")
            if señal["fuente"] == "LOCAL_SINTETICO":
                mensaje_interno += " Es un escenario local de prueba, no un estado real."
            notificaciones_internas.crear_para_rol(
                conn, "asesor", tipo_interno, titulo_interno, mensaje_interno,
                "pedido", pedido["pedido_id"], cliente_id["cliente_id"], ahora)
    return dict(señal) | {"resumen": resumen, "consultada_en": fecha}


def _nombre_estado(estado):
    return {"PENDIENTE_DESPACHO": "pendiente de despacho", "EN_ALMACEN": "en almacén",
            "EN_CAMINO": "en camino", "ENTREGADO": "entregado", "INCIDENCIA": "con una incidencia",
            "DESPACHO_PARCIAL": "despacho parcial", "DESPACHADO": "despachado",
            "ENTREGA_EN_RIESGO": "entrega en riesgo", "NO_DISPONIBLE": "no disponible"}.get(estado, "no disponible")


def descripcion_cliente(señal):
    estado = _nombre_estado(señal.get("estado", "NO_DISPONIBLE"))
    if estado == "no disponible":
        return "Todavía no tengo una actualización logística disponible para este pedido. Puedes consultar con el equipo comercial."
    if señal.get("incidencia"):
        texto = señal.get("resumen") or "Tu pedido tiene una incidencia. El equipo de SEGCAL la revisará y te informará por los canales habituales."
    elif señal.get("fuente") == "LOGISTICA" and señal.get("resumen"):
        texto = señal["resumen"]
    else:
        texto = f"El estado logístico de tu pedido es: {estado}."
    if señal.get("fuente") == "LOCAL_SINTETICO":
        texto += " (Escenario local de prueba; no es un estado real de despacho.)"
    return texto


def crear_desde_config(testing=False, logistica_directa=None):
    return AgentesIntegrados(url="" if testing else config.SIE_ORQUESTADOR_URL,
                             timeout=config.SIE_ORQUESTADOR_TIMEOUT,
                             api_key="" if testing else config.SIE_ORQUESTADOR_API_KEY,
                             fallback=True if testing else config.SIE_FALLBACK_SINTETICO,
                             logistica_directa=None if testing else logistica_directa)
