"""Mensajería web local entre clientes registrados y el equipo asesor."""
from app import chat_cliente_asesor
from app.db import conectar
from app.seed import ASESOR_EMAIL
from pruebas.test_web import Web


class ChatClienteAsesor(Web):
    def cliente_id(self, correo="cliente1@demo.pe"):
        return self.sql("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?", correo)[0]["id"]

    def test_cliente_asesor_comparten_hilo_sin_mezclarlo_con_los_chatbots(self):
        cliente_id = self.cliente_id()
        cliente = self.c
        self.login("cliente1@demo.pe", c=cliente)
        texto_cliente = "Necesito confirmar el estado de mi atención comercial."
        r = cliente.post("/cliente/chat/asesor", data={
            "csrf_token": self.token(cliente, "/cliente/chat"), "texto": texto_cliente,
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM mensajes_cliente_asesor WHERE cliente_id=?", cliente_id)[0]["n"], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM mensajes_chat WHERE cliente_id=? AND texto=?", cliente_id, texto_cliente)[0]["n"], 0)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM mensajes_chat_asesor WHERE cliente_id=? AND texto=?", cliente_id, texto_cliente)[0]["n"], 0)
        aviso = self.sql("SELECT tipo,leida FROM notificaciones_internas WHERE cliente_id=? AND tipo='MENSAJE_CLIENTE'", cliente_id)[0]
        self.assertEqual((aviso["tipo"], aviso["leida"]), ("MENSAJE_CLIENTE", 0))

        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        chat_interno = asesor.get(f"/copiloto/clientes/{cliente_id}").get_data(as_text=True)
        self.assertIn(f'href="/copiloto/mensajes/{cliente_id}"', chat_interno)
        self.assertNotIn(texto_cliente, chat_interno)
        self.assertEqual(self.sql("SELECT leido FROM mensajes_cliente_asesor WHERE cliente_id=?", cliente_id)[0]["leido"], 0)
        bandeja = asesor.get("/copiloto/mensajes")
        self.assertEqual(bandeja.status_code, 200)
        self.assertIn("Alimentos Andinos Demo", bandeja.get_data(as_text=True))
        hilo = asesor.get(f"/copiloto/mensajes/{cliente_id}")
        self.assertIn(texto_cliente, hilo.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT leido FROM mensajes_cliente_asesor WHERE cliente_id=?", cliente_id)[0]["leido"], 1)
        self.assertEqual(self.sql("SELECT leida FROM notificaciones_internas WHERE cliente_id=? AND tipo='MENSAJE_CLIENTE'", cliente_id)[0]["leida"], 1)

        texto_asesor = "Recibido, revisaré tu consulta con el equipo comercial."
        respuesta = asesor.post(f"/copiloto/mensajes/{cliente_id}", data={
            "csrf_token": self.token(asesor, f"/copiloto/mensajes/{cliente_id}"), "texto": texto_asesor,
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones WHERE cliente_id=? AND tipo='ASESOR_MENSAJE' AND leida=0", cliente_id)[0]["n"], 1)
        avisos = cliente.get("/cliente/notificaciones")
        self.assertIn("Abrir chat con el asesor", avisos.get_data(as_text=True))
        notificacion_id = self.sql("SELECT id FROM notificaciones WHERE cliente_id=? AND tipo='ASESOR_MENSAJE'", cliente_id)[0]["id"]
        abrir = cliente.post(f"/cliente/notificaciones/{notificacion_id}/abrir", data={
            "csrf_token": self.token(cliente, "/cliente/notificaciones"),
        })
        self.assertEqual(abrir.headers["Location"], "/cliente/chat#chat-cliente-asesor")
        pagina_cliente = cliente.get("/cliente/chat")
        self.assertIn(texto_asesor, pagina_cliente.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones WHERE cliente_id=? AND tipo='ASESOR_MENSAJE' AND leida=0", cliente_id)[0]["n"], 0)

    def test_modo_solo_cliente_da_al_asesor_acceso_limitado_a_mensajes(self):
        self.app.config["FLUJOS_ACTIVOS"] = "cliente_supervisor"
        asesor = self.app.test_client()
        login = self.login(ASESOR_EMAIL, c=asesor)
        self.assertEqual(login.headers["Location"], "/copiloto/mensajes")
        self.assertEqual(asesor.get("/copiloto/mensajes").status_code, 200)
        self.assertEqual(asesor.get("/copiloto").headers["Location"], "/copiloto/mensajes")
        self.assertEqual(asesor.get(f"/copiloto/clientes/{self.cliente_id()}/documentos").headers["Location"], "/copiloto/mensajes")

    def test_un_cliente_no_puede_hacerse_pasar_por_otro_en_el_servicio(self):
        cliente_a, cliente_b = self.cliente_id(), self.cliente_id("cliente2@demo.pe")
        usuario_a = self.sql("SELECT usuario_id FROM clientes WHERE id=?", cliente_a)[0]["usuario_id"]
        conn = conectar(self.db)
        try:
            r = chat_cliente_asesor.enviar(conn, cliente_b, usuario_a, "cliente", "mensaje ajeno")
        finally:
            conn.close()
        self.assertEqual(r, {"ok": False, "motivo": "AUTOR_NO_DISPONIBLE"})


if __name__ == "__main__":
    import unittest
    unittest.main()
