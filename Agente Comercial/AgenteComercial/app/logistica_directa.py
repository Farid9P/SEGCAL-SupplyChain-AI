"""Conector directo y optativo con el Agente de Logística SEGCAL."""
import csv
import json
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


class ClienteLogistica:
    def __init__(self, url="", timeout=2.0, mapa_path="", transporte=None,
                 api_key="", cache_segundos=120, max_concurrentes=8):
        self.url = (url or "").strip().rstrip("/")
        self.timeout = max(.1, min(float(timeout), 10.0))
        self.mapa_path = Path(mapa_path) if mapa_path else Path()
        self.transporte = transporte
        self.api_key = (api_key or "").strip()
        self.cache_segundos = max(15, min(int(cache_segundos), 3600))
        self.max_concurrentes = max(1, min(int(max_concurrentes), 12))
        self._mapa = None
        self._cache_stock = {}
        self._cache_lock = threading.RLock()

    @property
    def habilitado(self):
        return bool(self.url)

    def mapa_productos(self):
        if self._mapa is not None:
            return self._mapa
        self._mapa = {}
        if not self.mapa_path.is_absolute():
            self.mapa_path = Path(__file__).resolve().parent.parent / self.mapa_path
        try:
            with self.mapa_path.open(newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    sku = (row.get("sku_comercial") or "").strip().upper()
                    ident = (row.get("id_producto_logistica") or "").strip()
                    descripcion = (row.get("descripcion_logistica") or "").strip()
                    if sku and ident:
                        self._mapa[sku] = {"id": ident, "descripcion": descripcion}
        except FileNotFoundError:
            pass
        return self._mapa

    def id_producto(self, sku):
        fila = self.mapa_productos().get((sku or "").strip().upper())
        return fila["id"] if fila else None

    def articulo_consulta(self, sku):
        fila = self.mapa_productos().get((sku or "").strip().upper())
        if not fila:
            return None
        return " ".join(x for x in (fila["id"], fila["descripcion"]) if x)

    def _request(self, method, path, datos=None):
        if not self.habilitado:
            raise ConnectionError("Conexión directa con Logística no configurada.")
        if self.transporte:
            return self.transporte(method, path, datos)
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8") if datos is not None else None
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if cuerpo is not None:
            headers["Content-Type"] = "application/json"
        req = Request(self.url + path, data=cuerpo, headers=headers, method=method)
        with urlopen(req, timeout=self.timeout) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Respuesta de Logística excede el límite permitido.")
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict) and not isinstance(value, list):
            raise ValueError("Respuesta de Logística inválida.")
        return value

    def disponibilidad(self, sku, cantidad):
        articulo = self.articulo_consulta(sku)
        if not articulo:
            return None
        result = self._request("GET", "/consulta_disponibilidad?" + urlencode(
            {"articulo": articulo, "cantidad": int(cantidad)}))
        resumen = result.get("resumen") if isinstance(result, dict) else None
        qty = resumen.get("Disponible") if isinstance(resumen, dict) else None
        articulo_respuesta = resumen.get("Artículo") if isinstance(resumen, dict) else None
        esperado = self.articulo_consulta(sku)
        if (isinstance(qty, bool) or not isinstance(qty, (int, float))
                or qty < 0 or qty >= 1e12 or not isinstance(articulo_respuesta, str)):
            return None
        if self.mapa_productos()[str(sku).strip().upper()]["descripcion"]:
            if _normalizar(esperado) != _normalizar(articulo_respuesta):
                return None
        elif not _normalizar(articulo_respuesta).startswith(_normalizar(esperado)):
            return None
        return float(qty)

    def consultar_catalogo(self, productos, refrescar=False):
        """Consulta la disponibilidad de todo el catálogo mapeado con caché y concurrencia acotada."""
        productos = [dict(p) for p in productos]
        por_sku = {str(p.get("sku", "")).strip().upper(): p for p in productos
                   if str(p.get("sku", "")).strip()}
        if not self.habilitado:
            return {sku: _stock_no_disponible("SIN_CONEXION") for sku in por_sku}

        ahora = time.monotonic()
        resultados, pendientes = {}, []
        with self._cache_lock:
            for sku, producto in por_sku.items():
                mapa = self.mapa_productos().get(sku)
                if not mapa:
                    resultados[sku] = _stock_no_disponible("SIN_MAPEO")
                    continue
                previo = self._cache_stock.get(sku)
                if not refrescar and previo and ahora < previo["vence"]:
                    resultados[sku] = dict(previo["valor"], cache=True)
                else:
                    pendientes.append((sku, producto))

        if pendientes:
            try:
                estado_api = self._request("GET", "/api/estado")
                conectado = (isinstance(estado_api, dict)
                             and isinstance(estado_api.get("productos"), int)
                             and not isinstance(estado_api.get("productos"), bool))
            except Exception:  # noqa: BLE001 - una sola comprobación evita 166 timeouts
                conectado = False
            if not conectado:
                for sku, _ in pendientes:
                    valor = _stock_no_disponible("SIN_CONEXION")
                    resultados[sku] = valor
                    with self._cache_lock:
                        self._cache_stock[sku] = {"valor": dict(valor),
                                                  "vence": time.monotonic() + min(self.cache_segundos, 15)}
                return resultados
            with ThreadPoolExecutor(max_workers=min(self.max_concurrentes, len(pendientes))) as pool:
                futuros = {pool.submit(self.disponibilidad, sku, 1): sku for sku, _ in pendientes}
                for futuro in as_completed(futuros):
                    sku = futuros[futuro]
                    try:
                        cantidad = futuro.result()
                    except Exception:  # noqa: BLE001 - un producto fallido no bloquea los demás
                        cantidad = None
                    if cantidad is not None and float(cantidad).is_integer():
                        cantidad = int(cantidad)
                    valor = ({"estado": "DISPONIBLE" if cantidad and cantidad > 0 else "AGOTADO",
                              "disponible": cantidad, "fuente": "LOGISTICA",
                              "consultado": datetime.now().replace(microsecond=0).isoformat(), "cache": False}
                             if cantidad is not None else _stock_no_disponible("ERROR_CONSULTA"))
                    resultados[sku] = valor
                    with self._cache_lock:
                        self._cache_stock[sku] = {"valor": dict(valor),
                                                  "vence": time.monotonic() + self.cache_segundos}
        return resultados

    def enviar_pedido(self, payload):
        id_orden = str(payload.get("id_orden", "")).strip()
        if not re.fullmatch(r"\d{4}-\d{6}", id_orden):
            raise ValueError("La OC debe poder identificarse como id_orden AAAA-NNNNNN para Logística.")
        lineas = []
        for item in payload.get("items", []):
            mapa = self.mapa_productos().get((item.get("sku") or "").strip().upper())
            if not mapa:
                raise ValueError(f"Falta mapear el SKU {item.get('sku', '')} al id_producto de Logística.")
            lineas.append({"id_producto": mapa["id"], "descripcion": mapa["descripcion"] or item.get("descripcion", ""),
                           "cantidad": item["cantidad"], "unidad": item.get("unidad", ""),
                           "precio": item.get("precio")})
        evento = {"id_evento": payload["id_evento"], "tipo": "pedido_modificado", "origen": "comercial",
                  "contenido": {"id_orden": id_orden, "items": lineas}}
        if "trazabilidad" in payload:
            evento["contenido"]["trazabilidad"] = payload["trazabilidad"]
            evento["contenido"]["alta_comercial"] = {
                "cliente_ruc": payload["cliente_ruc"], "cliente_nombre": payload["cliente_nombre"],
                "fecha_orden": payload["fecha_orden"], "entrega": payload.get("entrega") or {},
            }
        return self._request("POST", "/eventos", evento)

    def enviar_reposicion(self, payload):
        raise NotImplementedError("La API actual de Logística no recibe solicitudes de reposición desde Comercial.")

    def pendientes_ventas(self):
        eventos = self._request("GET", "/eventos/salida?destino=ventas&solo_pendientes=true")
        if not isinstance(eventos, list):
            raise ValueError("Respuesta de eventos inválida")
        por_orden = {}
        for evento in eventos:
            if isinstance(evento, dict) and isinstance(evento.get("contenido"), dict):
                orden = evento["contenido"].get("id_orden")
                if isinstance(orden, str):
                    por_orden.setdefault(orden, []).append(evento)
        return por_orden

    def estado_pedido(self, id_orden):
        if not re.fullmatch(r"\d{4}-\d{6}", str(id_orden or "")):
            return None
        from flask import g, has_request_context
        lote = getattr(g, "pendientes_logistica", None) if has_request_context() else None
        eventos = lote.get(id_orden, []) if lote is not None else self._request(
            "GET", "/eventos/salida?" + urlencode(
                {"destino": "ventas", "solo_pendientes": "true", "id_orden": id_orden}))
        if not isinstance(eventos, list):
            return None
        encontrados = [e for e in eventos if isinstance(e, dict)
                       and isinstance(e.get("contenido"), dict)
                       and e["contenido"].get("id_orden") == id_orden]
        guias = [e for e in encontrados if e.get("tipo") == "pedido_despachado"]
        for evento in reversed(encontrados):
            tipo = evento.get("tipo")
            contenido = evento["contenido"]
            if tipo == "pedido_despachado":
                guia = str(contenido.get("id_guia", "")).strip()
                estado = "DESPACHO_PARCIAL" if contenido.get("completo") is False else "DESPACHADO"
                return {"estado": estado, "incidencia": False, "fuente": "LOGISTICA",
                        "mensaje_cliente": (f"Logística registró el despacho de tu pedido con la guía {guia}."
                                             if guia else "Logística registró el despacho de tu pedido."),
                        "id_evento": evento.get("id_evento", "") if "completo" not in contenido else "",
                        "guias_despacho": guias}
            if tipo == "entrega_en_riesgo":
                return {"estado": "ENTREGA_EN_RIESGO", "incidencia": True, "fuente": "LOGISTICA",
                        "mensaje_cliente": "Logística reportó un riesgo de retraso; el equipo de SEGCAL revisará tu pedido.",
                        "id_evento": evento.get("id_evento", ""), "guias_despacho": guias}
        return None

    def eventos_entrega(self, id_orden):
        """Lee eventos pendientes de reprogramación o entrega real, si la API los publica."""
        if not re.fullmatch(r"\d{4}-\d{6}", str(id_orden or "")):
            return []
        from flask import g, has_request_context
        lote = getattr(g, "pendientes_logistica", None) if has_request_context() else None
        eventos = lote.get(id_orden, []) if lote is not None else self._request(
            "GET", "/eventos/salida?" + urlencode(
                {"destino": "ventas", "solo_pendientes": "true", "id_orden": id_orden}))
        if not isinstance(eventos, list):
            return []
        permitidos = {"pedido_reprogramado", "pedido_entregado"}
        return [e for e in eventos if isinstance(e, dict) and e.get("tipo") in permitidos
                and isinstance(e.get("contenido"), dict)
                and e["contenido"].get("id_orden") == id_orden]

    def confirmar_evento(self, id_evento):
        if not id_evento:
            return False
        try:
            respuesta = self._request("POST", f"/eventos/salida/{quote(str(id_evento), safe='')}/confirmar?destino=ventas", {})
            return isinstance(respuesta, dict) and respuesta.get("estado") == "procesado"
        except Exception:  # noqa: BLE001 - el evento se volverá a leer si no se pudo confirmar
            return False

    def pendiente_stock(self, sku, cantidad):
        try:
            return self.disponibilidad(sku, cantidad)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
            return None


def _marcar(conn, tipo, referencia, estado, externo_id="", error="", ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
    fila = conn.execute("SELECT evento_id FROM integraciones_logistica WHERE tipo=? AND referencia=?",
                        (tipo, str(referencia))).fetchone()
    evento_id = fila["evento_id"] if fila else uuid4().hex
    conn.execute("INSERT INTO integraciones_logistica(tipo,referencia,evento_id,estado,intentos,ultimo_error,externo_id,creado,actualizado) "
                 "VALUES (?,?,?,?,1,?,?,?,?) ON CONFLICT(tipo,referencia) DO UPDATE SET "
                 "estado=excluded.estado,intentos=integraciones_logistica.intentos+1,ultimo_error=excluded.ultimo_error,"
                 "externo_id=excluded.externo_id,actualizado=excluded.actualizado",
                 (tipo, str(referencia), evento_id, estado, error[:100], externo_id[:100], ahora, ahora))


def id_orden_desde_referencia(oc_ref, fecha_orden=""):
    """Replica el formato de ID que Logística construye desde la OC de origen."""
    texto = str(oc_ref or "").strip()
    if re.fullmatch(r"\d{4}-\d{6}", texto):
        return texto
    match = re.fullmatch(r"(?:O\.?\s*C\.?\s*(?:N[°º.]*\s*)?[-:#]?\s*)?(\d{1,6})", texto, re.IGNORECASE)
    if not match:
        return None
    try:
        anio = int(str(fecha_orden)[:4])
        numero = int(match.group(1))
    except (TypeError, ValueError):
        return None
    return f"{anio}-{numero:06d}" if 1 <= numero <= 999_999 else None


def _normalizar(valor):
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.upper().split())


def _stock_no_disponible(motivo):
    return {"estado": "NO_DISPONIBLE", "disponible": None, "fuente": motivo,
            "consultado": None, "cache": False}


def id_orden_logistica(conn, pedido_id):
    fila = conn.execute("SELECT oc_ref,creado FROM pedidos WHERE id=?", (pedido_id,)).fetchone()
    return id_orden_desde_referencia(fila["oc_ref"], fila["creado"]) if fila else None


def _asegurar_pendientes(conn):
    ahora = datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
    pedidos = conn.execute("SELECT CAST(id AS TEXT) referencia FROM pedidos "
                           "WHERE estado IN ('ACEPTADO','ACEPTADO_PARCIAL')").fetchall()
    for fila in pedidos:
        conn.execute("INSERT OR IGNORE INTO integraciones_logistica(tipo,referencia,evento_id,creado,actualizado) "
                     "VALUES ('PEDIDO',?,?,?,?)", (fila["referencia"], uuid4().hex, ahora, ahora))


def sincronizar_pendientes(conn, cliente):
    """Envía por outbox con reintento por petición; el comercio no se revierte si Logística cae."""
    if not cliente or not cliente.habilitado:
        return 0
    _asegurar_pendientes(conn)
    reintentar_antes = (datetime.now() - timedelta(seconds=30)).replace(microsecond=0).isoformat(timespec="seconds")
    filas = conn.execute("SELECT * FROM integraciones_logistica WHERE tipo='PEDIDO' AND estado='PENDIENTE' "
                         "AND (intentos=0 OR actualizado<=?) ORDER BY id LIMIT 20",
                         (reintentar_antes,)).fetchall()
    enviados = 0
    for f in filas:
        tipo, ref = f["tipo"], f["referencia"]
        try:
            if tipo == "PEDIDO":
                p = conn.execute("SELECT p.*,COALESCE(p.ruc_compromiso,c.ruc) AS ruc,"
                                 "COALESCE(p.cliente_compromiso,c.empresa) AS empresa,q.numero,q.version FROM pedidos p "
                                 "JOIN clientes c ON c.id=p.cliente_id JOIN cotizaciones q ON q.id=p.cotizacion_id "
                                 "WHERE p.id=? AND p.estado IN ('ACEPTADO','ACEPTADO_PARCIAL')",
                                 (int(ref),)).fetchone()
                if not p:
                    _marcar(conn, tipo, ref, "PENDIENTE", error="PEDIDO_LOCAL_NO_ENCONTRADO")
                    continue
                items = conn.execute("SELECT pr.sku,pr.descripcion,pr.unidad,pi.cantidad,ci.precio_unitario AS precio "
                                     "FROM pedido_items pi JOIN productos pr ON pr.id=pi.producto_id "
                                     "JOIN cotizacion_items ci ON ci.producto_id=pi.producto_id AND ci.cotizacion_id=? "
                                     "WHERE pi.pedido_id=? ORDER BY pi.id", (p["cotizacion_id"], p["id"])).fetchall()
                payload = {"id_evento": f["evento_id"], "oc_cliente_ref": p["oc_ref"],
                    "id_orden": id_orden_desde_referencia(p["oc_ref"], p["creado"]),
                    "pedido_comercial": p["codigo"], "cliente_ruc": p["ruc"], "cliente_nombre": p["empresa"],
                    "fecha_orden": p["creado"][:10], "entrega": json.loads(p["entrega_json"]),
                    "trazabilidad": {"oc_ref": p["oc_ref"], "pedido_comercial": p["codigo"],
                                     "cotizacion": p["numero"], "version": p["version"]},
                    "items": [dict(i) for i in items]}
                if not payload["id_orden"]:
                    _marcar(conn, tipo, ref, "PENDIENTE", error="ID_ORDEN_NO_DERIVABLE")
                    continue
                respuesta = cliente.enviar_pedido(payload)
                estado = respuesta.get("estado") if isinstance(respuesta, dict) else ""
                mensaje = str(respuesta.get("mensaje", "")) if isinstance(respuesta, dict) else ""
                duplicado_procesado = estado == "duplicado" and "(procesado)" in mensaje
                if estado not in ("procesado",) and not duplicado_procesado:
                    if estado in ("rechazado", "duplicado"):
                        conn.execute("UPDATE integraciones_logistica SET evento_id=? WHERE tipo=? AND referencia=?",
                                     (uuid4().hex, tipo, ref))
                    _marcar(conn, tipo, ref, "PENDIENTE", error=("EVENTO_RECHAZADO" if estado else "PEDIDO_NO_CONFIRMADO"))
                    continue
                _marcar(conn, tipo, ref, "ENVIADO", payload["id_orden"])
            enviados += 1
        except Exception as exc:  # noqa: BLE001 - deja pendiente y reintenta en la siguiente petición
            _marcar(conn, tipo, ref, "PENDIENTE", error=type(exc).__name__)
    return enviados
