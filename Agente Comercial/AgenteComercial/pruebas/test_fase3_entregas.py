"""Fase 3: ventanas estimadas de entrega, historial, chat y permisos."""
from datetime import date, timedelta

from app import chat_reglas, motor_reglas as mr
from app.db import conectar
from app.seed import ASESOR_EMAIL
from pruebas.test_web import Web


class EstimacionesEntrega(Web):
    def setUp(self):
        super().setUp()
        self.asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.cliente_id = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
            "cliente1@demo.pe")[0]["id"]
        self.asesor_id = self.sql("SELECT id FROM usuarios WHERE email=?", ASESOR_EMAIL)[0]["id"]

    def cotizar(self, cantidad=1):
        conn = conectar(self.db)
        try:
            return mr.crear_cotizacion(conn, self.cliente_id,
                                       [{"sku": "GNL26-T8", "cantidad": cantidad}],
                                       actor=f"asesor:{self.asesor_id}")
        finally:
            conn.close()

    def estimar(self, tipo, objeto_id, desde, hasta=None, motivo="proveedor confirmó la ventana"):
        conn = conectar(self.db)
        try:
            return mr.registrar_estimacion_entrega(
                conn, self.cliente_id, tipo, objeto_id, desde,
                hasta or desde, motivo, self.asesor_id, "asesor")
        finally:
            conn.close()

    def crear_pedido(self, cotizacion):
        linea = cotizacion["lineas"][0]
        conn = conectar(self.db)
        try:
            return mr.registrar_oc(
                conn, self.cliente_id, cotizacion["cotizacion_id"], "OC-F3-001",
                [{"sku": linea["sku"], "cantidad": linea["cantidad"],
                  "precio_unitario": linea["precio_unitario"]}], medio_pago="EFECTIVO")
        finally:
            conn.close()

    def test_cotizacion_guarda_ventanas_y_historial_con_motivos(self):
        cot = self.cotizar()
        hoy = date.today()
        desde1, hasta1 = (hoy + timedelta(days=8)).isoformat(), (hoy + timedelta(days=10)).isoformat()
        desde2, hasta2 = (hoy + timedelta(days=12)).isoformat(), (hoy + timedelta(days=14)).isoformat()
        self.assertTrue(self.estimar("COTIZACION", cot["cotizacion_id"], desde1, hasta1)["ok"])
        self.assertTrue(self.estimar("COTIZACION", cot["cotizacion_id"], desde2, hasta2,
                                     "retraso confirmado por el proveedor")["ok"])
        conn = conectar(self.db)
        try:
            actual = mr.estimacion_entrega(conn, "COTIZACION", cot["cotizacion_id"], self.cliente_id)
            historial = mr.historial_estimaciones_entrega(conn, "COTIZACION", cot["cotizacion_id"], self.cliente_id)
        finally:
            conn.close()
        self.assertEqual((actual["fecha_desde"], actual["fecha_hasta"]), (desde2, hasta2))
        self.assertEqual(actual["motivo"], "retraso confirmado por el proveedor")
        self.assertEqual(len(historial), 2)
        self.assertEqual(historial[1]["motivo"], "proveedor confirmó la ventana")

    def test_pedido_hereda_estimacion_de_cotizacion_y_registra_sus_propios_cambios(self):
        cot = self.cotizar()
        hoy = date.today()
        desde, hasta = (hoy + timedelta(days=5)).isoformat(), (hoy + timedelta(days=7)).isoformat()
        self.assertTrue(self.estimar("COTIZACION", cot["cotizacion_id"], desde, hasta)["ok"])
        resultado = self.crear_pedido(cot)
        self.assertTrue(resultado["ok"])
        pedido_id = resultado["pedido_id"]
        conn = conectar(self.db)
        try:
            heredada = mr.estimacion_entrega(conn, "PEDIDO", pedido_id, self.cliente_id)
        finally:
            conn.close()
        self.assertEqual(heredada["origen"], "COTIZACION")
        self.assertEqual((heredada["fecha_desde"], heredada["fecha_hasta"]), (desde, hasta))

        nueva_desde, nueva_hasta = (hoy + timedelta(days=9)).isoformat(), (hoy + timedelta(days=11)).isoformat()
        cambio = self.estimar("PEDIDO", pedido_id, nueva_desde, nueva_hasta, "incidencia de transporte")
        self.assertTrue(cambio["ok"])
        conn = conectar(self.db)
        try:
            actual = mr.estimacion_entrega(conn, "PEDIDO", pedido_id, self.cliente_id)
            original_cot = mr.estimacion_entrega(conn, "COTIZACION", cot["cotizacion_id"], self.cliente_id)
            historial = mr.historial_estimaciones_entrega(conn, "PEDIDO", pedido_id, self.cliente_id)
        finally:
            conn.close()
        self.assertNotIn("origen", actual)
        self.assertEqual((actual["fecha_desde"], actual["fecha_hasta"]), (nueva_desde, nueva_hasta))
        self.assertEqual(original_cot["fecha_desde"], desde)
        self.assertEqual(historial[0]["motivo"], "incidencia de transporte")

    def test_chat_asesor_entiende_y_registra_un_cambio_de_fecha(self):
        cot = self.cotizar()
        fecha = (date.today() + timedelta(days=16)).isoformat()
        texto = f"actualiza fecha de entrega de cotización {cot['codigo']} al {fecha} motivo proveedor confirmó nuevo plazo"
        respuesta = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_id}/chat",
            data={"csrf_token": self.token(self.asesor, f"/copiloto/clientes/{self.cliente_id}"),
                  "texto": texto}, follow_redirects=True)
        html = respuesta.get_data(as_text=True)
        self.assertIn("Actualicé la ventana estimada", html)
        self.assertIn("no una fecha garantizada", html)
        conn = conectar(self.db)
        try:
            actual = mr.estimacion_entrega(conn, "COTIZACION", cot["cotizacion_id"], self.cliente_id)
        finally:
            conn.close()
        self.assertEqual(actual["fecha_desde"], fecha)

    def test_formulario_manual_del_asesor_guarda_motivo_y_muestra_historial(self):
        cot = self.cotizar()
        desde = (date.today() + timedelta(days=25)).isoformat()
        url = f"/copiloto/clientes/{self.cliente_id}/entrega-estimada"
        respuesta = self.asesor.post(url, data={
            "csrf_token": self.token(self.asesor, f"/copiloto/clientes/{self.cliente_id}/documentos"),
            "tipo_objeto": "COTIZACION", "objeto_id": str(cot["cotizacion_id"]),
            "fecha_desde": desde, "fecha_hasta": desde,
            "motivo": "proveedor confirmó el plazo",
        }, follow_redirects=True)
        html = respuesta.get_data(as_text=True)
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("Ventana estimada actualizada", html)
        self.assertIn("Registrar o cambiar ventana estimada", html)
        self.assertIn("proveedor confirmó el plazo", html)
        self.assertIn(desde[-2:] + "/" + desde[5:7] + "/" + desde[:4], html)

    def test_cliente_consulta_al_chatbot_una_ventana_registrada(self):
        cot = self.cotizar()
        fecha = (date.today() + timedelta(days=20)).isoformat()
        self.assertTrue(self.estimar("COTIZACION", cot["cotizacion_id"], fecha)["ok"])
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        respuesta = cliente.post("/cliente/chat", data={
            "csrf_token": self.token(cliente, "/cliente/chat"), "accion": "fecha",
        }, follow_redirects=True)
        html = respuesta.get_data(as_text=True)
        self.assertIn("El equipo comercial registró una ventana estimada", html)
        self.assertIn(fecha[-2:] + "/" + fecha[5:7] + "/" + fecha[:4], html)
        self.assertIn("no constituye una fecha garantizada", html)

    def test_cliente_ve_ventana_en_lista_y_detalle_de_cotizacion(self):
        cot = self.cotizar()
        fecha = (date.today() + timedelta(days=21)).isoformat()
        self.assertTrue(self.estimar("COTIZACION", cot["cotizacion_id"], fecha)["ok"])
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        lista = cliente.get("/cliente/cotizaciones").get_data(as_text=True)
        detalle = cliente.get(f"/cliente/cotizaciones/{cot['cotizacion_id']}").get_data(as_text=True)
        fecha_visible = fecha[-2:] + "/" + fecha[5:7] + "/" + fecha[:4]
        self.assertIn(fecha_visible, lista)
        self.assertIn(fecha_visible, detalle)
        self.assertIn("no constituye una fecha garantizada", detalle)

    def test_motivo_fecha_rango_y_rol_se_validan_en_el_motor(self):
        cot = self.cotizar()
        cliente_uid = self.sql("SELECT usuario_id FROM clientes WHERE id=?", self.cliente_id)[0]["usuario_id"]
        hoy = date.today()
        conn = conectar(self.db)
        try:
            pasado = mr.registrar_estimacion_entrega(
                conn, self.cliente_id, "COTIZACION", cot["cotizacion_id"],
                (hoy - timedelta(days=1)).isoformat(), (hoy - timedelta(days=1)).isoformat(),
                "fecha anterior", self.asesor_id, "asesor")
            invertido = mr.registrar_estimacion_entrega(
                conn, self.cliente_id, "COTIZACION", cot["cotizacion_id"],
                (hoy + timedelta(days=9)).isoformat(), (hoy + timedelta(days=8)).isoformat(),
                "ventana invertida", self.asesor_id, "asesor")
            sin_motivo = mr.registrar_estimacion_entrega(
                conn, self.cliente_id, "COTIZACION", cot["cotizacion_id"],
                (hoy + timedelta(days=7)).isoformat(), (hoy + timedelta(days=7)).isoformat(),
                "no", self.asesor_id, "asesor")
            cliente = mr.registrar_estimacion_entrega(
                conn, self.cliente_id, "COTIZACION", cot["cotizacion_id"],
                (hoy + timedelta(days=7)).isoformat(), (hoy + timedelta(days=7)).isoformat(),
                "intento del cliente", cliente_uid, "cliente")
            fecha_futura = (hoy + timedelta(days=120)).isoformat()
            futuro = mr.registrar_estimacion_entrega(
                conn, self.cliente_id, "COTIZACION", cot["cotizacion_id"],
                fecha_futura, fecha_futura, "proveedor confirma entrega posterior", self.asesor_id, "asesor")
        finally:
            conn.close()
        self.assertEqual(pasado["motivo"], "FECHA_ANTERIOR")
        self.assertEqual(invertido["motivo"], "RANGO_INVALIDO")
        self.assertEqual(sin_motivo["motivo"], "MOTIVO_REQUERIDO")
        self.assertEqual(cliente["motivo"], "NO_AUTORIZADO")
        self.assertTrue(futuro["ok"])


if __name__ == "__main__":
    import unittest
    unittest.main()
