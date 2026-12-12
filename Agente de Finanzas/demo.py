"""Fuentes sintéticas para ensayar el mismo contrato del Orquestador."""
from pathlib import Path

from sie_pc4 import cargar_mapa, verificar_expediente


ORDENES = {"2026-002398": ("PED-2398", "GR-DEMO-01"), "2026-002399": ("PED-2399", "GR-DEMO-02")}


class FuentesDemo:
    def __init__(self, mapa=None):
        ruta = (Path(__file__).resolve().parent.parent
                / "Agente Comercial/AgenteComercial/data/mapa_productos_logistica.csv")
        self.mapa = cargar_mapa(mapa or ruta)

    def _trazabilidad(self, orden):
        return {"oc_ref": f"OC {int(orden[5:])}", "pedido_comercial": ORDENES[orden][0],
                "cotizacion": "COT-" + orden[-4:], "version": 2}

    def eventos(self, orden=None):
        return [
            {"id_evento": f"despacho-{guia}-administracion", "tipo": "pedido_despachado",
             "contenido": {"id_orden": clave, "id_guia": guia, "completo": True,
                           "trazabilidad": self._trazabilidad(clave)}}
            for clave, (_, guia) in ORDENES.items()
            if orden is None or orden == clave
        ]

    def expediente(self, orden):
        return verificar_expediente(self, orden, self.mapa)

    def confirmar(self, evento):
        return {"estado": "procesado"}

    def pedido(self, orden):
        folio, _ = ORDENES[orden]
        return {"id_orden": orden, "codigo": folio, "cliente": "Cliente de prueba",
                "oc_ref": self._trazabilidad(orden)["oc_ref"], "trazabilidad": self._trazabilidad(orden),
                "cotizacion": "COT-" + orden[-4:], "version": 2, "estado": "ACEPTADO",
                "medio_pago": "CREDITO_15", "moneda": "PEN", "total": 250,
                "items": [{"sku": "B86025321", "cantidad": 10, "unidad": "PAR", "precio_unitario": 25}]}

    def guia(self, guia):
        orden = next(orden for orden, (_, folio) in ORDENES.items() if folio == guia)
        return {"id_guia": guia, "id_orden": orden, "fecha_traslado": "2026-12-10", "cliente_nombre": "Cliente de prueba",
                "trazabilidad": self._trazabilidad(orden),
                "items": [{"id_producto": "B86025321", "descripcion": "GUANTE NITRILO 18 PUL (LARGO)VERDE T8",
                           "unidad": "PAR", "cantidad": "10"}]}
