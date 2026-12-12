"""Consulta híbrida de disponibilidad: Orquestador SIE primero y SQLite como respaldo.

Contrato HTTP provisional: POST {SIE_ORQUESTADOR_URL}/api/inventario/disponibilidad
con {"sku": "..."}; respuesta {"sku": "...", "cantidad_disponible": entero >= 0}.
El valor remoto se acota a la disponibilidad reservable en SQLite para no aceptar
pedidos que el agente local no puede separar. El Orquestador central aún no está
conectado ni se ha verificado este contrato.
"""
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class InventarioHibrido:
    def __init__(self, url="", timeout=2.0, api_key="", transporte=None, logistica=None):
        self.url = (url or "").strip().rstrip("/")
        self.timeout = max(0.1, min(float(timeout), 10.0))
        self.api_key = api_key or ""
        self.transporte = transporte
        self.logistica = logistica

    def _consultar_orquestador(self, sku):
        if self.transporte is not None:
            respuesta = self.transporte(sku)
        elif self.url:
            datos = json.dumps({"sku": sku}).encode("utf-8")
            endpoint = self.url + "/api/inventario/disponibilidad"
            cabeceras = {"Content-Type": "application/json", "Accept": "application/json"}
            if self.api_key:
                cabeceras["Authorization"] = f"Bearer {self.api_key}"
            req = Request(endpoint, data=datos, headers=cabeceras, method="POST")
            with urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    return None
                contenido = resp.read(65537)
            if len(contenido) > 65536:
                return None
            respuesta = json.loads(contenido.decode("utf-8"))
        else:
            return None

        if not isinstance(respuesta, dict):
            return None
        sku_respuesta = respuesta.get("sku")
        cantidad = respuesta.get("cantidad_disponible")
        if (not isinstance(sku_respuesta, str) or sku_respuesta.strip().upper() != sku
                or isinstance(cantidad, bool) or not isinstance(cantidad, int) or cantidad < 0):
            return None
        return cantidad

    def consultar(self, conn, sku):
        """Devuelve solo disponibilidad efectiva para reservar localmente; nunca devuelve costo/precio."""
        sku = (sku or "").strip().upper()
        fila = conn.execute(
            "SELECT s.fisico,s.separado,s.sintetico FROM productos p JOIN stock s ON s.producto_id=p.id "
            "WHERE p.sku=? AND p.activo=1", (sku,)).fetchone()
        local = max(fila["fisico"] - fila["separado"], 0) if fila else None
        remoto_logistica = self.logistica.pendiente_stock(sku, 1) if self.logistica else None
        if remoto_logistica is not None:
            # Logística es la fuente del stock. Resta solo pedidos aceptados que
            # Comercial todavía no logró sincronizar, para evitar prometerlos dos veces.
            pendientes = conn.execute(
                "SELECT COALESCE(SUM(pi.separado),0) cantidad FROM pedido_items pi "
                "JOIN pedidos pe ON pe.id=pi.pedido_id JOIN productos pr ON pr.id=pi.producto_id "
                "LEFT JOIN integraciones_logistica il ON il.tipo='PEDIDO' AND il.referencia=CAST(pe.id AS TEXT) "
                "WHERE pr.sku=? AND pe.estado IN ('ACEPTADO','ACEPTADO_PARCIAL') "
                "AND COALESCE(il.estado,'PENDIENTE')<>'ENVIADO'", (sku,)).fetchone()
            reservado_pendiente = int(pendientes["cantidad"] or 0)
            disponible = max(int(remoto_logistica) - reservado_pendiente, 0)
            return {"disponible": disponible, "fuente": "logistica",
                    "stock_sintetico": False, "reservado_comercial_pendiente": reservado_pendiente}
        if fila is None:
            return {"disponible": 0, "fuente": "sqlite", "stock_sintetico": True}
        try:
            remoto = self._consultar_orquestador(sku)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, UnicodeError, json.JSONDecodeError):
            remoto = None
        except Exception:  # noqa: BLE001 - cualquier fallo externo activa el respaldo local
            remoto = None
        if remoto is None:
            return {"disponible": local, "fuente": "sqlite", "stock_sintetico": bool(fila["sintetico"])}

        # SQLite reserva localmente; descuenta esas reservas del snapshot central para no duplicarlas
        # mientras el Orquestador aún no exponga una operación de reserva.
        remoto_restante = max(remoto - fila["separado"], 0)
        disponible = min(local, remoto_restante)
        fuente = "orquestador" if remoto_restante <= local else "orquestador+sqlite"
        return {"disponible": disponible, "fuente": fuente, "stock_sintetico": bool(fila["sintetico"])}
