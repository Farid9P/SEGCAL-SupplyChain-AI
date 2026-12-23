"""Adaptadores provisionales para consultar Finanzas y Logística.

Las rutas HTTP son una propuesta de contrato para el Orquestador, aún no acordada
ni verificada. Si no hay URL, falla la llamada o la respuesta no valida, se usan
fixtures sintéticos locales cuando SIE_FALLBACK_SINTETICO está habilitado.
"""
import json
import math
import os
from datetime import date, datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import config, correo_cotizaciones, notificaciones, notificaciones_internas
from .bitacora import registrar
from .db import transaccion

ESTADOS_LOGISTICA = {"PENDIENTE_DESPACHO", "EN_ALMACEN", "EN_CAMINO", "DESPACHO_PARCIAL",
                     "DESPACHADO", "ENTREGA_EN_RIESGO", "ENTREGADO", "INCIDENCIA"}


def _fecha_iso(valor):
    """Normaliza fecha o timestamp ISO a YYYY-MM-DD; omite valores inválidos."""
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip()
    try:
        if len(texto) == 10:
            fecha = date.fromisoformat(texto)
            return fecha.isoformat() if fecha.isoformat() == texto else None
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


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
        elif self.url or (agente == "finanzas" and not self.fallback and os.getenv("SIE_PC4_ORQUESTADOR_URL")):
            url, token = self.url, self.api_key
            if agente == "finanzas" and not url:
                url = os.environ["SIE_PC4_ORQUESTADOR_URL"].rstrip("/")
                token = os.environ.get("SIE_ORQUESTADOR_TOKEN", "")
            cuerpo = json.dumps(datos).encode("utf-8")
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            req = Request(url + ruta, data=cuerpo, headers=headers, method="POST")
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
        if linea not in ("ACTIVA", "NO_AUTORIZADA", "NO_DISPONIBLE"):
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
        fecha_estimada = _fecha_iso(r.get("fecha_entrega_estimada"))
        fecha_real = _fecha_iso(r.get("fecha_entrega_real")) if estado == "ENTREGADO" else None
        if fecha_estimada:
            señal["fecha_entrega_estimada"] = fecha_estimada
            señal["motivo_reprogramacion"] = str(r.get("motivo_reprogramacion", ""))[:500]
        if fecha_real:
            señal["fecha_entrega_real"] = fecha_real
        return señal

    def logistica(self, pedido_id, pedido_codigo, id_orden=None):
        if self.logistica_directa and id_orden:
            try:
                r = self.logistica_directa.estado_pedido(id_orden)
                valido = self._logistica_valida(r | {"fuente": "LOGISTICA"}) if isinstance(r, dict) else None
                if valido:
                    return valido | {"guias_despacho": r.get("guias_despacho", ())}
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
        if not self.logistica_directa or señal.get("fuente") != "LOGISTICA":
            return False
        eventos = dict.fromkeys((*señal.get("eventos_despacho_procesados", ()), señal.get("id_evento")))
        resultados = [self.logistica_directa.confirmar_evento(evento) for evento in eventos if evento]
        return bool(resultados) and all(resultados)


def registrar_evento_entrega_logistica(conn, pedido, evento, actor, id_orden_esperada=None, ahora=None):
    """Procesa reprogramaciones y entregas reales publicadas en la cola de Logística."""
    if not isinstance(evento, dict) or not isinstance(evento.get("contenido"), dict):
        return {"ok": False, "motivo": "EVENTO_INVALIDO"}
    contenido = evento["contenido"]
    pedido_id = pedido.get("pedido_id", pedido.get("id"))
    if not isinstance(pedido_id, int) or isinstance(pedido_id, bool):
        return {"ok": False, "motivo": "PEDIDO_INVALIDO"}
    id_orden = str(contenido.get("id_orden", "")).strip()
    if not id_orden or (id_orden_esperada and id_orden != id_orden_esperada):
        return {"ok": False, "motivo": "ORDEN_NO_COINCIDE"}
    traza = contenido.get("trazabilidad")
    if traza is not None:
        folio = conn.execute("SELECT codigo FROM pedidos WHERE id=?", (pedido_id,)).fetchone()
        if not isinstance(traza, dict) or not folio or traza.get("pedido_comercial") != folio["codigo"]:
            return {"ok": False, "motivo": "PEDIDO_NO_COINCIDE"}
    tipo = evento.get("tipo")
    evento_id = str(evento.get("id_evento", "")).strip()[:100]
    if not evento_id:
        return {"ok": False, "motivo": "EVENTO_SIN_ID"}
    if tipo == "pedido_reprogramado":
        fecha_estimada = _fecha_iso(contenido.get("fecha_nueva") or contenido.get("fecha_entrega_estimada"))
        if not fecha_estimada:
            return {"ok": False, "motivo": "FECHA_INVALIDA"}
        motivo = str(contenido.get("motivo", contenido.get("razon", ""))).strip()[:500]
        with transaccion(conn):
            resultado = _registrar_fecha_logistica(
                conn, pedido_id, tipo="REPROGRAMACION", fecha_estimada=fecha_estimada,
                motivo=motivo, fuente="LOGISTICA", evento_id=evento_id, actor=actor, ahora=ahora,
                es_reprogramacion=True)
        return {"ok": True, "tipo": "REPROGRAMACION", "cambio": resultado}
    if tipo == "pedido_entregado":
        fecha_real = _fecha_iso(contenido.get("fecha_entrega_real") or contenido.get("fecha_entrega"))
        if not fecha_real:
            return {"ok": False, "motivo": "FECHA_INVALIDA"}
        señal = {"estado": "ENTREGADO", "incidencia": False, "fuente": "LOGISTICA",
                 "id_evento": evento_id, "fecha_entrega_real": fecha_real,
                 "resumen": "Logística confirmó la entrega del pedido."}
        registrar_estado_logistico(conn, pedido, señal, actor, ahora)
        return {"ok": True, "tipo": "ENTREGA_REAL", "fecha_entrega_real": fecha_real}
    return {"ok": False, "motivo": "TIPO_EVENTO_NO_ADMITIDO"}


def _registrar_fecha_logistica(conn, pedido_id, tipo, fecha_estimada=None, fecha_real=None,
                               motivo="", fuente="LOGISTICA", evento_id="", actor="sistema", ahora=None,
                               es_reprogramacion=False):
    """Guarda una fecha logística una sola vez y mantiene la primera fecha como base del KPI."""
    if fuente not in ("LOGISTICA", "ORQUESTADOR"):
        return False
    ahora = ahora or datetime.now().replace(microsecond=0)
    recibido = ahora.isoformat(timespec="seconds")
    pedido = conn.execute("SELECT cliente_id,codigo,estado,fecha_limite_inicial,fecha_entrega_real FROM pedidos WHERE id=?",
                          (pedido_id,)).fetchone()
    if not pedido:
        return False
    evento_id = (evento_id or "").strip()[:100] or None
    if evento_id and conn.execute("SELECT 1 FROM historial_entregas_logistica WHERE evento_id=?",
                                  (evento_id,)).fetchone():
        return False
    if tipo == "REPROGRAMACION":
        fecha_estimada = _fecha_iso(fecha_estimada)
        if not fecha_estimada:
            return False
        motivo = (motivo or "Reprogramación informada por Logística.").strip()[:500]
        previa = conn.execute("SELECT fecha_entrega_estimada,motivo FROM historial_entregas_logistica "
                              "WHERE pedido_id=? AND tipo='REPROGRAMACION' "
                              "ORDER BY id DESC LIMIT 1", (pedido_id,)).fetchone()
        cambio = ((previa is not None and
                   (previa["fecha_entrega_estimada"], previa["motivo"]) != (fecha_estimada, motivo))
                  or (previa is None and
                      (not pedido["fecha_limite_inicial"] or pedido["fecha_limite_inicial"] != fecha_estimada
                       or es_reprogramacion)))
        if not evento_id and not cambio:
            return False
        conn.execute("INSERT INTO historial_entregas_logistica "
                     "(evento_id,pedido_id,tipo,fecha_entrega_estimada,motivo,fuente,recibido_en) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (evento_id, pedido_id, tipo, fecha_estimada, motivo, fuente, recibido))
        conn.execute("UPDATE pedidos SET fecha_limite_inicial=COALESCE(fecha_limite_inicial,?) WHERE id=?",
                     (fecha_estimada, pedido_id))
        if cambio:
            reprogramacion = es_reprogramacion or previa is not None or bool(
                pedido["fecha_limite_inicial"] and pedido["fecha_limite_inicial"] != fecha_estimada)
            accion = "REPROGRAMAR_ENTREGA_LOGISTICA" if reprogramacion else "REGISTRAR_FECHA_ESTIMADA_LOGISTICA"
            registrar(conn, fuente.lower(), accion, f"pedido:{pedido_id}", "OK",
                      {"fecha_entrega_estimada": fecha_estimada, "motivo": motivo,
                       "fuente": fuente, "recibido_por": actor}, ahora)
            titulo = "Fecha estimada actualizada" if reprogramacion else "Fecha estimada de entrega"
            mensaje_cliente = (f"La fecha estimada de tu pedido se actualizó al {fecha_estimada}."
                               if reprogramacion else
                               f"Logística informó una fecha estimada de entrega: {fecha_estimada}.")
            notificaciones.crear(conn, pedido["cliente_id"], "LOGISTICA", titulo,
                                 mensaje_cliente, recibido, pedido_id=pedido_id)
            mensaje_interno = f"{mensaje_cliente} Motivo informado: {motivo}"
            for rol in ("asesor", "supervisor"):
                notificaciones_internas.crear_para_rol(
                    conn, rol, "FECHA_ENTREGA_ACTUALIZADA", f"{titulo}: pedido {pedido['codigo']}", mensaje_interno,
                    "pedido", pedido_id, pedido["cliente_id"], ahora)
            if pedido["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
                correo_cotizaciones.encolar_pedido(conn, pedido_id, "FECHA", ahora, fecha_estimada, fecha_estimada)
        return cambio
    if tipo == "ENTREGA_REAL":
        fecha_real = _fecha_iso(fecha_real)
        if not fecha_real:
            return False
        cambio = pedido["fecha_entrega_real"] != fecha_real
        if not evento_id and not cambio:
            return False
        conn.execute("INSERT INTO historial_entregas_logistica "
                     "(evento_id,pedido_id,tipo,fecha_entrega_real,motivo,fuente,recibido_en) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (evento_id, pedido_id, tipo, fecha_real, "Entrega confirmada por Logística.", fuente, recibido))
        conn.execute("UPDATE pedidos SET fecha_entrega_real=? WHERE id=?", (fecha_real, pedido_id))
        if cambio:
            registrar(conn, fuente.lower(), "CONFIRMAR_ENTREGA_LOGISTICA", f"pedido:{pedido_id}", "OK",
                      {"fecha_entrega_real": fecha_real, "fuente": fuente, "recibido_por": actor}, ahora)
        return cambio
    return False


def listar_guias_despacho(conn, pedido_id):
    filas = conn.execute(
        "SELECT id_guia,fecha_traslado,completo,saldo_pendiente FROM despachos_logistica "
        "WHERE pedido_id=? ORDER BY completo,fecha_traslado,id", (pedido_id,))
    return [dict(f) | {"saldo_pendiente": json.loads(f["saldo_pendiente"])} for f in filas]


def _registrar_guias_despacho(conn, pedido_id, codigo, eventos):
    procesados = []
    for evento in eventos:
        contenido = evento["contenido"]
        traza = contenido.get("trazabilidad")
        if traza is not None and (not isinstance(traza, dict) or traza.get("pedido_comercial") != codigo):
            continue
        guia = contenido.get("id_guia")
        completo = contenido.get("completo")
        saldo = contenido.get("saldo_pendiente")
        if (not isinstance(guia, str) or not guia.strip() or len(guia) > 100
                or not isinstance(completo, bool) or not isinstance(saldo, list) or completo == bool(saldo)):
            continue
        lineas = []
        for linea in saldo:
            if not isinstance(linea, dict):
                break
            cantidad = linea.get("saldo")
            if (type(cantidad) not in (int, float) or not 0 < cantidad < 1e12 or not math.isfinite(cantidad)):
                break
            lineas.append({"producto": str(linea.get("descripcion") or linea.get("id_producto") or "Producto")[:180],
                           "cantidad": cantidad})
        if len(lineas) != len(saldo):
            continue
        conn.execute("INSERT OR IGNORE INTO despachos_logistica "
                     "(pedido_id,id_guia,fecha_traslado,completo,saldo_pendiente) VALUES (?,?,?,?,?)",
                     (pedido_id, guia.strip(), _fecha_iso(contenido.get("fecha_traslado")),
                      completo, json.dumps(lineas, ensure_ascii=False)))
        evento_id = evento.get("id_evento")
        if isinstance(evento_id, str) and evento_id:
            procesados.append(evento_id)
    return procesados


def registrar_estado_logistico(conn, pedido, señal, actor, ahora=None):
    """Guarda el último estado, crea aviso solo ante cambio y registra trazabilidad."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    if señal.get("fuente") == "NO_DISPONIBLE":
        return _guardar_estado_logistico(conn, pedido, señal, actor, ahora)
    with transaccion(conn):
        return _guardar_estado_logistico(conn, pedido, señal, actor, ahora)


def _guardar_estado_logistico(conn, pedido, señal, actor, ahora):
    fecha = ahora.isoformat(timespec="seconds")
    ref = str(pedido["pedido_id"])
    cliente_id = conn.execute("SELECT cliente_id,fecha_entrega_real,codigo FROM pedidos WHERE id=?",
                              (pedido["pedido_id"],)).fetchone()
    if not cliente_id:
        return dict(señal) | {"resumen": "", "consultada_en": fecha}
    if señal.get("fuente") == "LOGISTICA":
        señal = dict(señal)
        eventos = señal.pop("guias_despacho", ())
        if eventos:
            procesados = _registrar_guias_despacho(conn, pedido["pedido_id"], cliente_id["codigo"], eventos)
            señal["eventos_despacho_procesados"] = procesados
            if señal["estado"] in ("DESPACHADO", "DESPACHO_PARCIAL"):
                if cliente_id["fecha_entrega_real"]:
                    señal["estado"] = "ENTREGADO"
                elif conn.execute("SELECT 1 FROM despachos_logistica WHERE pedido_id=? AND completo=1",
                                  (pedido["pedido_id"],)).fetchone():
                    señal["estado"] = "DESPACHADO"
                elif procesados:
                    señal["estado"] = "DESPACHO_PARCIAL"
                elif not señal.get("id_evento"):
                    señal.update(estado="NO_DISPONIBLE", fuente="NO_DISPONIBLE")
    if señal.get("fuente") in ("LOGISTICA", "ORQUESTADOR"):
        if señal.get("estado") == "ENTREGADO" and señal.get("fecha_entrega_real"):
            _registrar_fecha_logistica(conn, pedido["pedido_id"], "ENTREGA_REAL",
                                       fecha_real=señal["fecha_entrega_real"], fuente=señal["fuente"],
                                       evento_id=señal.get("id_evento", ""), actor=actor, ahora=ahora)
        elif señal.get("fecha_entrega_estimada"):
            _registrar_fecha_logistica(conn, pedido["pedido_id"], "REPROGRAMACION",
                                       fecha_estimada=señal["fecha_entrega_estimada"],
                                       motivo=señal.get("motivo_reprogramacion", ""),
                                       fuente=señal["fuente"], evento_id=señal.get("id_evento", ""),
                                       actor=actor, ahora=ahora,
                                       es_reprogramacion=bool(señal.get("motivo_reprogramacion")))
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
