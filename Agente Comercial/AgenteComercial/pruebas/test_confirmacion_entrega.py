import json
from contextlib import closing
from unittest.mock import patch

from app import config, motor_reglas as motor
from app.db import conectar
from app.seed import ASESOR_EMAIL
from pruebas.test_web import Web


class TestConfirmacionEntrega(Web):
    def setUp(self):
        super().setUp()
        modo_pc4 = patch.object(config, "CONFIRMAR_ENTREGA_OC", True)
        modo_pc4.start()
        self.addCleanup(modo_pc4.stop)
        self.cliente_id = self.sql("SELECT id FROM clientes ORDER BY id LIMIT 1")[0]["id"]
        with closing(conectar(self.db)) as conn:
            self.cot = motor.crear_cotizacion(conn, self.cliente_id, [{"sku": "CASCO-B", "cantidad": 2}])
        self.cot_id = self.cot["cotizacion_id"]
        self.asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.login("cliente1@demo.pe")
        self.ruta_cot = f"/cliente/cotizaciones/{self.cot_id}"
        self.ruta_asesor = f"/copiloto/clientes/{self.cliente_id}"
        self.entrega = {"entrega_receptor": "Recepción de prueba", "entrega_direccion": "Almacén de prueba",
                        "entrega_fecha": "2026-12-23", "entrega_ventana": "09:00 a 12:00"}

    def enviar_asesor(self, **datos):
        precio = self.sql("SELECT precio_unitario FROM cotizacion_items WHERE cotizacion_id=?", self.cot_id)[0][0]
        return self.asesor.post(self.ruta_asesor + "/ordenes", data={
            "csrf_token": self.token(self.asesor, self.ruta_asesor + "/documentos"), "oc_ref": "2026-990123",
            "cotizacion_id": self.cot_id, "medio_pago": "EFECTIVO", "sku": "CASCO-B",
            "cantidad_oc": "2", "precio_oc": str(precio), **datos,
        }, follow_redirects=True)

    def confirmar(self, pendiente, cliente=None, **datos):
        cliente = cliente or self.c
        return cliente.post(f"{self.ruta_cot}/entregas/{pendiente['id']}/confirmar", data={
            "csrf_token": self.token(cliente, "/cliente/pedidos"), "confirmar_entrega": "si",
            "revision": pendiente["revision"], **self.entrega, **datos,
        }, follow_redirects=True)

    def test_asesor_solicita_y_solo_el_cliente_crea_el_pedido_al_confirmar_los_cuatro_datos(self):
        respuesta = self.enviar_asesor(entrega_receptor="Recepción propuesta")
        self.assertIn("Esperando al cliente", respuesta.get_data(as_text=True))
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
        self.assertEqual(self.sql("SELECT SUM(separado) FROM stock")[0][0], 0)
        pedido = self.sql("SELECT * FROM entregas_por_confirmar")[0]
        with closing(conectar(self.db)) as conn:
            simulacion = motor.registrar_oc(conn, self.cliente_id, self.cot_id, pedido["oc_ref"],
                json.loads(pedido["items"]), medio_pago="EFECTIVO", actor="demo:cliente",
                entrega={k.removeprefix("entrega_"): v for k, v in self.entrega.items()}, entrega_confirmada=True)
        self.assertEqual(simulacion["motivo"], "ENTREGA_POR_CONFIRMAR")
        self.assertIn("Confirmar entrega", self.c.get("/cliente/pedidos").get_data(as_text=True))
        self.assertIn("Recepción propuesta", self.c.get(self.ruta_cot).get_data(as_text=True))
        ajeno = self.app.test_client()
        self.login("cliente2@demo.pe", c=ajeno)
        self.assertEqual(self.confirmar(pedido, cliente=ajeno).status_code, 404)
        self.assertIn("Confirma la fecha", self.confirmar(pedido, entrega_ventana="").get_data(as_text=True))
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
        respuesta = self.confirmar(pedido)
        self.assertIn("Datos confirmados", respuesta.get_data(as_text=True))
        fila = self.sql("SELECT estado, entrega_json FROM pedidos")[0]
        self.assertEqual(fila["estado"], "ACEPTADO")
        self.assertEqual(json.loads(fila["entrega_json"]), {k.removeprefix("entrega_"): v for k, v in self.entrega.items()})
        self.confirmar(pedido)
        self.assertEqual(len(self.sql("SELECT id FROM pedidos")), 1)

    def test_revisa_otra_vez_cuando_comercial_cambia_el_borrador(self):
        self.enviar_asesor()
        anterior = self.sql("SELECT * FROM entregas_por_confirmar")[0]
        self.enviar_asesor()
        self.assertEqual(self.sql("SELECT revision FROM entregas_por_confirmar")[0][0], anterior["revision"])
        self.enviar_asesor(entrega_ventana="14:00 a 16:00")
        self.assertIn("Comercial actualizó", self.confirmar(anterior).get_data(as_text=True))
        self.assertFalse(self.sql("SELECT id FROM pedidos"))

    def test_cliente_que_envia_su_oc_por_chat_tambien_debe_confirmar(self):
        ruta = "/cliente/chat"
        def enviar(**datos):
            return self.c.post(ruta, data={"csrf_token": self.token(url=ruta), **datos}, follow_redirects=True)

        enviar(accion=f"oc:{self.cot_id}")
        precio = self.sql("SELECT precio_unitario FROM cotizacion_items WHERE cotizacion_id=?", self.cot_id)[0][0]
        datos_oc = {"accion": "oc_enviar", "oc_ref": "2026-990124", "cant_0": "2",
                    "precio_0": str(precio), "medio_pago": "EFECTIVO"}
        self.assertIn("Confirma la fecha", enviar(**datos_oc).get_data(as_text=True))
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
        self.assertIn("datos de entrega que confirmaste", enviar(
            **datos_oc, **self.entrega, confirmar_entrega="si").get_data(as_text=True))
        self.assertEqual(self.sql("SELECT estado FROM pedidos")[0][0], "ACEPTADO")
