from unittest import TestCase
from unittest.mock import Mock

from app import crear_app


ORDEN = "2026-910101"
GUIA = "GR-PC4-01"
VINCULO = {"oc_ref": ORDEN, "pedido_comercial": "PED-0001", "cotizacion": "COT-0001", "version": 3}


class OrquestadorTests(TestCase):
    def setUp(self):
        self.agentes = Mock()
        self.agentes.eventos.return_value = [{"id_evento": "EV-PC4", "tipo": "pedido_despachado", "contenido": {
            "id_orden": ORDEN, "id_guia": GUIA, "completo": True, "trazabilidad": VINCULO,
        }}]
        self.agentes.pedido.return_value = {"id_orden": ORDEN, "estado": "ACEPTADO", "moneda": "PEN",
            "oc_ref": ORDEN, "codigo": "PED-0001", "cotizacion": "COT-0001", "version": 3, "cliente_ruc": "20000000001",
            "trazabilidad": VINCULO, "total": 230, "items": [{"sku": "SKU-01", "cantidad": 10, "unidad": "PAR"}]}
        self.agentes.guia.return_value = {"id_guia": GUIA, "id_orden": ORDEN, "trazabilidad": VINCULO, "cliente_ruc": "20000000001",
            "items": [{"id_producto": "LOG-01", "descripcion": "Guante M", "cantidad": 10, "unidad": "PAR"}]}
        self.agentes.confirmar.return_value = {"estado": "procesado"}
        mapa = {"SKU-01": ("LOG-01", "GUANTE M")}
        self.web = crear_app(self.agentes, mapa, "token-prueba").test_client()
        self.headers = {"Authorization": "Bearer token-prueba"}
        self.ruta = "/api/pc4/expedientes/" + ORDEN

    def test_coordina_fuentes_y_deriva_expediente_a_finanzas(self):
        r = self.web.get(self.ruta, headers=self.headers).get_json()
        self.agentes.eventos.assert_called_once_with(ORDEN)
        self.agentes.pedido.assert_called_once_with(ORDEN)
        self.agentes.guia.assert_called_once_with(GUIA)
        self.assertEqual(r["verificacion"]["estado"], "VERIFICADO")
        self.assertEqual(r["verificacion"]["responsable"], "Finanzas")
        self.assertEqual(r["lineas"], [{"sku": "SKU-01", "pedido": "10", "guia": "10"}])

    def test_vinculo_o_cantidad_diferentes_requieren_revision(self):
        self.agentes.guia.return_value["trazabilidad"] = {**VINCULO, "version": 2}
        self.agentes.guia.return_value["items"][0]["cantidad"] = 8
        revision = self.web.get(self.ruta, headers=self.headers).get_json()["verificacion"]
        self.assertEqual(revision["estado"], "PENDIENTE_DE_REVISION")
        self.assertEqual(revision["responsable"], "Comercial y Logística")
        self.assertTrue(any("versión" in motivo for motivo in revision["motivos"]))
        self.assertTrue(any("Cantidad" in motivo for motivo in revision["motivos"]))

    def test_exige_token_y_coordina_acuse_con_logistica(self):
        self.assertEqual(self.web.get(self.ruta).status_code, 401)
        self.agentes.pedido.assert_not_called()
        self.assertEqual(self.web.get("/api/pc4/despachos", headers=self.headers).status_code, 200)
        r = self.web.post("/api/pc4/despachos/EV-PC4/confirmar", headers=self.headers)
        self.assertEqual(r.get_json(), {"estado": "procesado"})
        self.agentes.confirmar.assert_called_once_with("EV-PC4")

    def test_falla_de_comercial_indica_responsable(self):
        self.agentes.pedido.side_effect = OSError
        r = self.web.get(self.ruta, headers=self.headers).get_json()
        self.assertEqual(r["verificacion"]["estado"], "PENDIENTE_DE_REVISION")
        self.assertEqual(r["verificacion"]["responsable"], "Comercial")

    def test_guia_de_otro_cliente_bloquea_aunque_coincidan_folios_y_cantidades(self):
        self.agentes.guia.return_value["cliente_ruc"] = "20000000002"
        revision = self.web.get(self.ruta, headers=self.headers).get_json()["verificacion"]
        self.assertEqual(revision["estado"], "PENDIENTE_DE_REVISION")
        self.assertTrue(any("identidad del cliente" in motivo for motivo in revision["motivos"]))

    def test_guia_suma_lineas_de_una_variante_con_la_misma_unidad(self):
        item = self.agentes.guia.return_value["items"][0]
        self.agentes.guia.return_value["items"] = [{**item, "cantidad": 4}, {**item, "cantidad": 6}]
        resultado = self.web.get(self.ruta, headers=self.headers).get_json()
        self.assertEqual(resultado["verificacion"]["estado"], "VERIFICADO")
        self.assertEqual(resultado["lineas"][0]["guia"], "10")
        self.agentes.guia.return_value["items"][1]["unidad"] = "CAJA"
        resultado = self.web.get(self.ruta, headers=self.headers).get_json()
        self.assertEqual(resultado["verificacion"]["estado"], "PENDIENTE_DE_REVISION")
        self.assertTrue(any("unidades de medida distintas" in motivo for motivo in resultado["verificacion"]["motivos"]))

    def test_parciales_suman_sin_duplicar_y_validan_cada_cliente(self):
        original = self.agentes.guia.return_value
        detalle = original["items"][0]
        evento = self.agentes.eventos.return_value[0]
        parcial = dict(evento, id_evento="primera", contenido=dict(evento["contenido"], id_guia="A", completo=False))
        self.agentes.eventos.return_value = [parcial, parcial, evento]
        guias = {"A": dict(original, id_guia="A", fecha_traslado="2026-12-10", items=[dict(detalle,cantidad=4)]),
                 GUIA: dict(original, fecha_traslado="2026-12-11", items=[dict(detalle,cantidad=6)])}
        self.agentes.guia.side_effect = guias.__getitem__
        def resultado():
            return self.web.get(self.ruta, headers=self.headers).get_json()
        self.assertEqual(resultado()["verificacion"]["estado"], "VERIFICADO")
        self.assertEqual(resultado()["guia"]["fecha_traslado"], "2026-12-11")
        guias[GUIA]["cliente_ruc"] = "20000000999"
        self.assertNotEqual(resultado()["verificacion"]["estado"], "VERIFICADO")
        guias[GUIA]["cliente_ruc"] = original["cliente_ruc"]
        guias["A"]["items"][0]["cantidad"] = 3
        self.assertNotEqual(resultado()["verificacion"]["estado"], "VERIFICADO")
