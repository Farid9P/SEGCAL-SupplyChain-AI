"""Cobertura del copiloto supervisor y del interruptor de reposición comercial."""
from app import motor_reglas as mr
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class ChatSupervisorReposicion(Web):
    def setUp(self):
        super().setUp()
        self.supervisor = self.app.test_client()
        self.asesor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=self.supervisor)
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.supervisor_id = self.sql("SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]
        self.cliente_id = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
            "cliente1@demo.pe")[0]["id"]

    def chat(self, texto=None, accion=None):
        data = {"csrf_token": self.token(self.supervisor, "/trabajador/copiloto")}
        if texto is not None:
            data["texto"] = texto
        if accion is not None:
            data["accion"] = accion
        return self.supervisor.post("/trabajador/copiloto/chat", data=data, follow_redirects=True)

    def crear_cotizacion(self):
        conn = conectar(self.db)
        try:
            return mr.crear_cotizacion(conn, self.cliente_id,
                                       [{"sku": "GNL26-T8", "cantidad": 2}])
        finally:
            conn.close()

    def test_chat_solo_es_accesible_para_supervisor_y_no_expone_descargas(self):
        pagina = self.supervisor.get("/trabajador/copiloto")
        self.assertEqual(pagina.status_code, 200)
        html = pagina.get_data(as_text=True)
        self.assertIn("Copiloto de supervisión SEGCAL", html)
        self.assertIn("Mis notificaciones", html)
        self.assertNotIn("/documentos/cotizaciones/", html)
        self.assertNotIn("/documentos/pedidos/", html)
        self.assertEqual(self.asesor.get("/trabajador/copiloto").status_code, 403)
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        self.assertEqual(cliente.get("/trabajador/copiloto").status_code, 403)

    def test_chat_busca_y_muestra_detalle_de_cotizacion_sin_descargarla(self):
        cot = self.crear_cotizacion()
        self.assertTrue(cot["ok"])
        lista = self.chat(texto="cotizaciones de Alimentos Andinos Demo").get_data(as_text=True)
        self.assertIn(cot["codigo"], lista)
        detalle = self.chat(accion=f"cotizacion:{cot['cotizacion_id']}").get_data(as_text=True)
        self.assertIn("GNL26-T8", detalle)
        self.assertIn("Estado:", detalle)
        self.assertNotIn("/documentos/cotizaciones/", detalle)

    def test_chat_consulta_finanzas_y_registra_la_senal(self):
        html = self.chat(texto="finanzas cliente1@demo.pe").get_data(as_text=True)
        self.assertIn("Señal de Finanzas", html)
        self.assertIn("LOCAL_SINTETICO", html)
        evento = self.sql("SELECT actor,accion FROM bitacora WHERE accion='CONSULTA_FINANZAS'")[0]
        self.assertEqual(evento["actor"], f"supervisor:{self.supervisor_id}")

    def test_opciones_rapidas_guiadas_del_supervisor_aceptan_el_dato_sin_comando(self):
        cot = self.crear_cotizacion()
        self.assertTrue(cot["ok"])
        con = conectar(self.db)
        try:
            precio = mr.obtener_cotizacion(con, cot["cotizacion_id"], self.cliente_id)["lineas"][0]["precio_unitario"]
            pedido = mr.registrar_oc(con, self.cliente_id, cot["cotizacion_id"], "OC-DEMO-MENU",
                [{"sku": "GNL26-T8", "cantidad": 2, "precio_unitario": precio}], medio_pago="EFECTIVO")
        finally:
            con.close()
        self.assertTrue(pedido["ok"])
        for accion, texto, esperado in (
            ("buscar_cliente", "Alimentos Andinos Demo", "Abrir ficha del cliente"),
            ("buscar_cotizacion", cot["codigo"], f'value="cotizacion:{cot["cotizacion_id"]}"'),
            ("buscar_pedido", "OC-DEMO-MENU", f'value="pedido:{pedido["pedido_id"]}"'),
            ("buscar_stock", "GNL26-T8", "Consulta de stock (solo personal)"),
            ("buscar_finanzas", "Alimentos Andinos Demo", "Señal de Finanzas para Alimentos Andinos Demo"),
        ):
            with self.subTest(accion=accion):
                menu = self.chat(accion="menu").get_data(as_text=True)
                self.assertIn(f'value="{accion}"', menu)
                self.assertIn("Volver al menú", self.chat(accion=accion).get_data(as_text=True))
                self.assertIn(esperado, self.chat(texto=texto).get_data(as_text=True))

    def test_el_supervisor_puede_abrir_cotizaciones_recientes_con_botones(self):
        cot = self.crear_cotizacion()
        html = self.chat(accion="buscar_cotizacion").get_data(as_text=True)
        self.assertIn("Ver cotizaciones recientes", html)
        html = self.chat(accion="cotizaciones_recientes").get_data(as_text=True)
        self.assertIn(f'value="cotizacion:{cot["cotizacion_id"]}"', html)

    def test_lee_decision_por_folio_sin_confundirlo_con_el_porcentaje_pendiente(self):
        cot = self.crear_cotizacion()
        conn = conectar(self.db)
        try:
            caso = mr.solicitar_descuento(conn, self.cliente_id, cot["cotizacion_id"], 5)
        finally:
            conn.close()
        esc = caso["escalamiento_id"]
        self.chat(accion=f"escalamiento:{esc}")
        self.chat(accion=f"decision:{esc}:APROBAR")
        pregunta = f"¿Ya aprobaron el escalamiento de {cot['codigo']}?"
        pendiente = self.chat(texto=pregunta).get_data(as_text=True)
        self.assertIn("pendiente de decisión de Supervisión", pendiente)
        self.assertEqual(self.sql("SELECT estado FROM escalamientos WHERE id=?", esc)[0]["estado"], "ABIERTO")
        self.chat(texto="5 %")
        final = self.chat(texto=f"¿Qué pasó con ESC-{esc:04d}?").get_data(as_text=True)
        self.assertIn("está aprobado", final)
        self.assertEqual(self.sql("SELECT estado FROM escalamientos WHERE id=?", esc)[0]["estado"], "RESUELTO")

    def test_chat_permita_rechazar_escalamiento_con_nota_auditada(self):
        cot = self.crear_cotizacion()
        conn = conectar(self.db)
        try:
            esc = mr.solicitar_descuento(conn, self.cliente_id, cot["cotizacion_id"], 5)
        finally:
            conn.close()
        esc_id = esc["escalamiento_id"]
        self.chat(accion=f"escalamiento:{esc_id}")
        self.chat(accion=f"decision:{esc_id}:RECHAZAR")
        self.chat(texto="No corresponde según la política comercial")
        fila = self.sql("SELECT estado,decision,nota,resuelto_por FROM escalamientos WHERE id=?", esc_id)[0]
        self.assertEqual(fila["estado"], "RESUELTO")
        self.assertEqual(fila["decision"], "RECHAZAR")
        self.assertEqual(fila["nota"], "No corresponde según la política comercial")
        self.assertEqual(fila["resuelto_por"], self.supervisor_id)

    def test_chat_cambia_control_comercial_con_el_motor(self):
        self.chat(accion="reglas")
        respuesta = self.chat(accion="control:DESCUENTO:0").get_data(as_text=True)
        self.assertIn("Descuentos: deshabilitados", respuesta)
        control = self.sql("SELECT solicitudes_descuento_habilitadas FROM controles_comerciales WHERE id=1")[0]
        self.assertEqual(control["solicitudes_descuento_habilitadas"], 0)

    def test_reposicion_apagada_por_defecto_en_vistas_y_rutas(self):
        self.assertFalse(self.app.config["COMERCIAL_REPOSICION_HABILITADA"])
        asesor_html = self.asesor.get("/copiloto/catalogo").get_data(as_text=True)
        supervisor_html = self.supervisor.get("/trabajador/stock").get_data(as_text=True)
        self.assertIn("está apagada por configuración", asesor_html)
        self.assertNotIn('action="/copiloto/reposiciones"', asesor_html)
        self.assertIn("Desactivada", supervisor_html)
        self.assertNotIn('action="/trabajador/stock/reponer"', supervisor_html)

        token_asesor = self.token(self.asesor, "/copiloto/catalogo")
        self.asesor.post("/copiloto/reposiciones", data={
            "csrf_token": token_asesor, "sku": "CASCO-B", "cantidad": "4"})
        token_supervisor = self.token(self.supervisor, "/trabajador/stock")
        resultado = self.supervisor.post("/trabajador/stock/reponer", data={
            "csrf_token": token_supervisor, "sku": "CASCO-B", "cantidad": "4",
        }, follow_redirects=True).get_data(as_text=True)
        self.assertIn("están desactivadas", resultado)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM solicitudes_reposicion")[0]["n"], 0)
