"""Controles de solicitudes comerciales gobernados por el supervisor."""
import json

from app import chat_reglas, motor_reglas as mr, panel
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class ControlesComerciales(Web):
    def setUp(self):
        super().setUp()
        self.cliente_id = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
            "cliente1@demo.pe")[0]["id"]
        self.supervisor_id = self.sql(
            "SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]

    def cotizar(self):
        conn = conectar(self.db)
        try:
            return mr.crear_cotizacion(conn, self.cliente_id,
                                       [{"sku": "GNL26-T8", "cantidad": 1}])
        finally:
            conn.close()

    def cambiar(self, tipo, habilitado):
        conn = conectar(self.db)
        try:
            return mr.actualizar_control_comercial(
                conn, self.supervisor_id, tipo, habilitado)
        finally:
            conn.close()

    def test_supervisor_puede_cambiar_y_el_cambio_queda_en_bitacora(self):
        supervisor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        url = "/trabajador/reglas-comerciales"
        pagina = supervisor.get(url).get_data(as_text=True)
        self.assertIn("Solicitudes de descuento", pagina)
        self.assertIn("Solicitudes de crédito", pagina)
        conn = conectar(self.db)
        try:
            controles = mr.controles_comerciales(conn)
        finally:
            conn.close()
        self.assertEqual(controles, {"DESCUENTO": True, "CREDITO": True,
                                     "actualizado_en": None, "actualizado_por_email": None})

        respuesta = supervisor.post(url, data={
            "csrf_token": self.token(supervisor, url),
            "tipo": "DESCUENTO", "habilitado": "0",
        }, follow_redirects=True)
        html = respuesta.get_data(as_text=True)
        self.assertIn("Nuevas solicitudes de descuento deshabilitadas", html)
        self.assertIn("Deshabilitadas", html)
        fila = self.sql("SELECT actor,accion,objeto,resultado,detalle FROM bitacora "
                        "WHERE accion='CAMBIAR_CONTROL_COMERCIAL'")[0]
        self.assertEqual((fila["actor"], fila["objeto"], fila["resultado"]),
                         (f"supervisor:{self.supervisor_id}", "solicitudes:descuento", "DESHABILITADO"))
        detalle = json.loads(fila["detalle"])
        self.assertEqual(detalle, {"habilitado_anteriormente": True, "habilitado_nuevo": False})
        respuesta_credito = supervisor.post(url, data={
            "csrf_token": self.token(supervisor, url),
            "tipo": "CREDITO", "habilitado": "0",
        }, follow_redirects=True)
        self.assertIn("Nuevas solicitudes de crédito deshabilitadas",
                      respuesta_credito.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM bitacora WHERE accion='CAMBIAR_CONTROL_COMERCIAL'")[0]["n"], 2)

        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        self.assertEqual(asesor.get(url).status_code, 403)

    def test_motor_bloquea_nuevas_solicitudes_pero_habilitar_no_aprueba(self):
        cot = self.cotizar()
        self.assertTrue(self.cambiar("DESCUENTO", False)["ok"])
        self.assertTrue(self.cambiar("CREDITO", False)["ok"])
        conn = conectar(self.db)
        try:
            descuento = mr.solicitar_descuento(conn, self.cliente_id, cot["cotizacion_id"], 5)
            credito = mr.solicitar_credito(conn, self.cliente_id, cot["cotizacion_id"], 30)
            self.assertEqual(descuento["motivo"], "SOLICITUD_DESCUENTO_DESHABILITADA")
            self.assertEqual(credito["motivo"], "SOLICITUD_CREDITO_DESHABILITADA")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM escalamientos").fetchone()[0], 0)

            self.assertTrue(mr.actualizar_control_comercial(
                conn, self.supervisor_id, "DESCUENTO", True)["ok"])
            habilitada = mr.solicitar_descuento(conn, self.cliente_id, cot["cotizacion_id"], 5)
            cotizacion = mr.obtener_cotizacion(conn, cot["cotizacion_id"], self.cliente_id)
            escalamiento = panel.obtener_escalamiento(conn, habilitada["escalamiento_id"])
            self.assertTrue(mr.actualizar_control_comercial(
                conn, self.supervisor_id, "CREDITO", True)["ok"])
            credito_habilitado = mr.solicitar_credito(conn, self.cliente_id, cot["cotizacion_id"], 30)
            cotizacion_sin_credito = mr.obtener_cotizacion(conn, cot["cotizacion_id"], self.cliente_id)
            escalamiento_credito = panel.obtener_escalamiento(conn, credito_habilitado["escalamiento_id"])
        finally:
            conn.close()
        self.assertEqual(habilitada["estado"], "ESCALADO")
        self.assertEqual(cotizacion["descuento_pct"], 0)
        self.assertEqual(escalamiento["estado"], "ABIERTO")
        self.assertEqual(credito_habilitado["estado"], "ESCALADO")
        self.assertEqual(cotizacion_sin_credito["condicion_pago"], "contado")
        self.assertEqual(escalamiento_credito["estado"], "ABIERTO")

    def test_chat_oculta_acciones_y_rechaza_texto_si_supervisor_las_desactiva(self):
        cot = self.cotizar()
        self.cambiar("DESCUENTO", False)
        self.cambiar("CREDITO", False)
        conn = conectar(self.db)
        try:
            chat_reglas.iniciar(conn, self.cliente_id)
            chat_reglas.procesar(conn, self.cliente_id, accion=f"cot:{cot['cotizacion_id']}")
            op = chat_reglas.opciones(conn, self.cliente_id)
            acciones = [accion for accion, _ in op["botones"]]
            self.assertFalse(any(a.startswith("desc:") or a.startswith("cred:") for a in acciones))
            chat_reglas.procesar(conn, self.cliente_id, texto="quiero un descuento de 5 %")
            ultimo = conn.execute("SELECT texto FROM mensajes_chat WHERE cliente_id=? AND rol='bot' "
                                  "ORDER BY id DESC LIMIT 1", (self.cliente_id,)).fetchone()["texto"]
            self.assertIn("deshabilitó temporalmente", ultimo)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM escalamientos").fetchone()[0], 0)
        finally:
            conn.close()

    def test_formulario_oc_no_ofrece_credito_si_esta_deshabilitado(self):
        cot = self.cotizar()
        self.cambiar("CREDITO", False)
        conn = conectar(self.db)
        try:
            chat_reglas.iniciar(conn, self.cliente_id)
            chat_reglas.procesar(conn, self.cliente_id, accion=f"oc:{cot['cotizacion_id']}")
            op = chat_reglas.opciones(conn, self.cliente_id)
        finally:
            conn.close()
        self.assertFalse(op["form"]["solicitar_credito_30"])

    def test_formulario_manual_del_asesor_no_ofrece_credito_deshabilitado(self):
        self.cotizar()
        self.cambiar("CREDITO", False)
        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        pagina = asesor.get(f"/copiloto/clientes/{self.cliente_id}/documentos").get_data(as_text=True)
        self.assertNotIn("Solicitar crédito a 30 días", pagina)


if __name__ == "__main__":
    import unittest
    unittest.main()
