"""Flujo del asesor para cotizar y registrar OC por medio del motor comercial."""
from app import motor_reglas as mr
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class FlujoAsesor(Web):
    def setUp(self):
        super().setUp()
        self.asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.cliente_a = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
            "cliente1@demo.pe")[0]["id"]
        self.cliente_b = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
            "cliente2@demo.pe")[0]["id"]
        self.asesor_id = self.sql("SELECT id FROM usuarios WHERE email=?", ASESOR_EMAIL)[0]["id"]

    def token_asesor(self, cliente_id=None):
        ruta = f"/copiloto/clientes/{cliente_id}" if cliente_id else "/copiloto"
        return self.token(self.asesor, ruta)

    def crear_cotizacion_directa(self, cliente_id, sku="GNL26-T8", cantidad=2):
        conn = conectar(self.db)
        try:
            return mr.crear_cotizacion(conn, cliente_id, [{"sku": sku, "cantidad": cantidad}],
                                       actor=f"asesor:{self.asesor_id}")
        finally:
            conn.close()

    def enviar_oc(self, cliente_id, cotizacion, cantidad=None, precio=None, referencia="OC-A-001",
                  medio_pago="EFECTIVO", accion=None, follow_redirects=False):
        linea = cotizacion["lineas"][0]
        data = {"csrf_token": self.token_asesor(cliente_id),
                "cotizacion_id": str(cotizacion["cotizacion_id"]), "oc_ref": referencia,
                "sku": [linea["sku"]],
                "cantidad_oc": [str(linea["cantidad"] if cantidad is None else cantidad)],
                "precio_oc": [str(linea["precio_unitario"] if precio is None else precio)]}
        if medio_pago is not None:
            data["medio_pago"] = medio_pago
        if accion:
            data["accion"] = accion
        return self.asesor.post(f"/copiloto/clientes/{cliente_id}/ordenes", data=data,
                                follow_redirects=follow_redirects)

    def conversar(self, cliente_id, texto=None, accion=None):
        data = {"csrf_token": self.token_asesor(cliente_id)}
        if accion:
            data["accion"] = accion
        else:
            data["texto"] = texto or ""
        return self.asesor.post(f"/copiloto/clientes/{cliente_id}/chat", data=data, follow_redirects=True)

    def conversar_seleccion(self, texto=None, accion=None):
        data = {"csrf_token": self.token(self.asesor, "/copiloto/chat")}
        data["accion" if accion else "texto"] = accion or texto or ""
        return self.asesor.post("/copiloto/chat", data=data, follow_redirects=True)

    def test_copiloto_y_directorio_permiten_abrir_atencion_del_cliente(self):
        self.crear_cotizacion_directa(self.cliente_a)
        inicio = self.asesor.get("/copiloto")
        directorio = self.asesor.get("/clientes")
        self.assertEqual(inicio.status_code, 200)
        html = inicio.get_data(as_text=True)
        self.assertIn('href="/copiloto/chat"', html)
        self.assertIn('href="/copiloto/manual"', html)
        manual = self.asesor.get("/copiloto/manual?q=Alimentos").get_data(as_text=True)
        self.assertIn(f'href="/copiloto/clientes/{self.cliente_a}/documentos"', manual)
        self.assertNotIn(f'href="/copiloto/clientes/{self.cliente_b}/documentos"', manual)
        self.assertIn(f"/copiloto/clientes/{self.cliente_a}", directorio.get_data(as_text=True))
        espacio = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}")
        self.assertEqual(espacio.status_code, 200)
        self.assertIn("Chat de atención", espacio.get_data(as_text=True))
        self.assertIn("Alimentos Andinos Demo", espacio.get_data(as_text=True))
        self.assertIn("Copiloto interno SEGCAL", espacio.get_data(as_text=True))
        self.assertNotIn("Preparar una cotización", espacio.get_data(as_text=True))
        self.assertNotIn('name="medio_pago"', espacio.get_data(as_text=True))
        gestion = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}/documentos")
        self.assertEqual(gestion.status_code, 200)
        self.assertIn("Preparar una cotización", gestion.get_data(as_text=True))
        self.assertIn('name="medio_pago"', gestion.get_data(as_text=True))
        self.assertNotIn("Copiloto interno SEGCAL", gestion.get_data(as_text=True))

    def test_asesor_genera_cotizacion_multilinea_con_el_motor_y_deja_bitacora(self):
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones",
            data={"csrf_token": self.token_asesor(self.cliente_a),
                  "sku": ["GNL26-T8", "CASCO-B"], "cantidad": ["5", "2"]})
        self.assertEqual(r.status_code, 302)
        cots = self.sql("SELECT id, estado FROM cotizaciones WHERE cliente_id=?", self.cliente_a)
        self.assertEqual(len(cots), 1)
        self.assertEqual(cots[0]["estado"], "VIGENTE")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizacion_items WHERE cotizacion_id=?", cots[0]["id"])[0]["n"], 2)
        evento = self.sql("SELECT actor, accion FROM bitacora WHERE accion='COTIZAR' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual((evento["actor"], evento["accion"]), (f"asesor:{self.asesor_id}", "COTIZAR"))

    def test_no_genera_cotizacion_vacia(self):
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones",
            data={"csrf_token": self.token_asesor(self.cliente_a), "sku": [""], "cantidad": [""]},
            follow_redirects=True)
        self.assertIn("Agrega al menos un producto", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)

    def test_falta_de_precio_escala_y_no_crea_cotizacion(self):
        conn = conectar(self.db)
        try:
            conn.execute("UPDATE productos SET precio_lista=NULL WHERE sku='CASCO-B'")
        finally:
            conn.close()
        self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones",
            data={"csrf_token": self.token_asesor(self.cliente_a), "sku": ["CASCO-B"], "cantidad": ["1"]})
        esc = self.sql("SELECT tipo FROM escalamientos WHERE cliente_id=?", self.cliente_a)
        self.assertEqual([x["tipo"] for x in esc], ["PRECIO_PENDIENTE"])
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)

    def test_oc_coincidente_se_convierte_en_pedido_aceptado(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        r = self.enviar_oc(self.cliente_a, cot, referencia="OC-ASESOR-001")
        self.assertEqual(r.status_code, 302)
        pedido = self.sql("SELECT estado, oc_ref FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]
        self.assertEqual((pedido["estado"], pedido["oc_ref"]), ("ACEPTADO", "OC-ASESOR-001"))
        self.assertEqual(self.sql("SELECT medio_pago FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["medio_pago"], "EFECTIVO")
        evento = self.sql("SELECT actor FROM bitacora WHERE accion='REGISTRAR_OC' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(evento["actor"], f"asesor:{self.asesor_id}")

    def test_no_registra_oc_sin_medio_de_pago(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        r = self.enviar_oc(self.cliente_a, cot, medio_pago=None, referencia="OC-SIN-PAGO", follow_redirects=True)
        self.assertIn("Selecciona tarjeta o efectivo", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)

    def test_solicitar_credito_30_dias_escala_sin_registrar_pedido(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        r = self.enviar_oc(self.cliente_a, cot, accion="credito_30", referencia="")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.sql("SELECT tipo FROM escalamientos WHERE cliente_id=?", self.cliente_a)[0]["tipo"], "CREDITO")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)

    def test_oc_con_diferencia_no_crea_pedido_y_se_escala(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        self.enviar_oc(self.cliente_a, cot, cantidad=cot["lineas"][0]["cantidad"] + 1)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)
        esc = self.sql("SELECT tipo FROM escalamientos WHERE cliente_id=?", self.cliente_a)
        self.assertEqual([x["tipo"] for x in esc], ["OC_NO_COINCIDE"])

    def test_linea_duplicada_en_oc_no_puede_sobrescribir_la_cotizada(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        linea = cot["lineas"][0]
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/ordenes",
            data={"csrf_token": self.token_asesor(self.cliente_a), "cotizacion_id": str(cot["cotizacion_id"]),
                  "oc_ref": "OC-DUPLICADA", "sku": [linea["sku"], linea["sku"]],
                  "cantidad_oc": [str(linea["cantidad"]), str(linea["cantidad"])],
                  "precio_oc": [str(linea["precio_unitario"]), str(linea["precio_unitario"])],
                  "medio_pago": "EFECTIVO"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)
        esc = self.sql("SELECT tipo, evidencia FROM escalamientos WHERE cliente_id=?", self.cliente_a)[0]
        self.assertEqual(esc["tipo"], "OC_NO_COINCIDE")
        self.assertIn("ITEM_DUPLICADO_EN_OC", esc["evidencia"])

    def test_oc_coincidente_con_faltante_se_escala_al_supervisor(self):
        cot = self.crear_cotizacion_directa(self.cliente_a, "MANGA-DRILL", 6)
        self.enviar_oc(self.cliente_a, cot, referencia="OC-ASESOR-FALTANTE")
        pedido = self.sql("SELECT estado FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]
        self.assertEqual(pedido["estado"], "ALTERNATIVA_PENDIENTE")
        self.assertEqual(self.sql("SELECT tipo FROM escalamientos WHERE cliente_id=?", self.cliente_a)[0]["tipo"], "FALTANTE")

    def test_asesor_no_puede_usar_cotizacion_de_otro_cliente(self):
        cot = self.crear_cotizacion_directa(self.cliente_b)
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/ordenes",
            data={"csrf_token": self.token_asesor(self.cliente_a), "cotizacion_id": str(cot["cotizacion_id"]),
                  "oc_ref": "OC-AJENA", "sku": [], "cantidad_oc": [], "precio_oc": []})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos",)[0]["n"], 0)

    def test_catalogo_del_asesor_se_filtra_sin_mostrar_stock_ni_precios(self):
        r = self.asesor.get("/copiloto/catalogo?q=MANGA-DRILL")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Catálogo de productos", html)
        self.assertIn("Producto", html)
        self.assertIn("MANGA-DRILL", html)
        self.assertNotIn("Disponible hoy", html)
        self.assertNotIn("Precio unitario", html)

    def test_asesor_solicita_reposicion_y_supervisor_recibe_aviso_sin_cambiar_stock(self):
        self.app.config["COMERCIAL_REPOSICION_HABILITADA"] = True
        catalogo = self.asesor.get("/copiloto/catalogo")
        self.assertEqual(catalogo.status_code, 200)
        self.assertIn("Solicitar reposición", catalogo.get_data(as_text=True))
        antes = self.sql("SELECT s.fisico,s.separado FROM stock s JOIN productos p ON p.id=s.producto_id WHERE p.sku=?",
                         "CASCO-B")[0]
        respuesta = self.asesor.post("/copiloto/reposiciones", data={
            "csrf_token": self.token_asesor(), "sku": "CASCO-B", "cantidad": "7", "motivo": "Pedido pendiente",
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta.headers["Location"], "/copiloto/catalogo#solicitudes-reposicion")
        solicitud = self.sql("SELECT id,codigo,estado,cantidad,motivo,solicitada_por FROM solicitudes_reposicion")[0]
        self.assertEqual((solicitud["codigo"], solicitud["estado"], solicitud["cantidad"], solicitud["motivo"]),
                         ("REP-0001", "SOLICITADA", 7, "Pedido pendiente"))
        self.assertEqual(solicitud["solicitada_por"], self.asesor_id)
        despues = self.sql("SELECT s.fisico,s.separado FROM stock s JOIN productos p ON p.id=s.producto_id WHERE p.sku=?",
                           "CASCO-B")[0]
        self.assertEqual((despues["fisico"], despues["separado"]), (antes["fisico"], antes["separado"]))
        evento = self.sql("SELECT actor,resultado FROM bitacora WHERE accion='SOLICITAR_REPOSICION'")[0]
        self.assertEqual((evento["actor"], evento["resultado"]), (f"asesor:{self.asesor_id}", "SOLICITADA"))
        aviso = self.sql("SELECT id,tipo,objeto_tipo,objeto_id FROM notificaciones_internas WHERE tipo='REPOSICION'")[0]
        self.assertEqual((aviso["objeto_tipo"], aviso["objeto_id"]), ("reposicion", solicitud["id"]))

        supervisor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        bandeja = supervisor.get("/notificaciones-internas").get_data(as_text=True)
        self.assertIn("Solicitud REP-0001", bandeja)
        abierto = supervisor.post(f"/notificaciones-internas/{aviso['id']}/abrir",
                                  data={"csrf_token": self.token(supervisor, "/notificaciones-internas")})
        self.assertEqual(abierto.headers["Location"], "/trabajador/stock#solicitudes-reposicion")
        propias = self.asesor.get("/copiloto/catalogo#solicitudes-reposicion").get_data(as_text=True)
        self.assertIn("REP-0001", propias)
        self.assertEqual(self.asesor.get("/trabajador/stock").status_code, 403)
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        no_autorizado = cliente.post("/copiloto/reposiciones", data={
            "csrf_token": self.token(cliente, "/cliente"), "sku": "CASCO-B", "cantidad": "7",
        })
        self.assertEqual(no_autorizado.status_code, 403)

    def test_lista_de_pedidos_del_asesor_muestra_estado_logistico_y_evitar_avisos_duplicados(self):
        cot = self.crear_cotizacion_directa(self.cliente_a, cantidad=1)
        self.enviar_oc(self.cliente_a, cot, referencia="OC-ASESOR-LOG-001")
        pagina = self.asesor.get("/copiloto/pedidos").get_data(as_text=True)
        self.assertIn("Estado logístico", pagina)
        self.assertIn("en almacén", pagina)
        self.assertIn("prueba local", pagina)
        self.assertIn('aria-label="Avisos internos, 2 sin leer"', pagina)
        n = self.sql("SELECT COUNT(*) n FROM notificaciones_internas WHERE tipo='ESTADO_LOGISTICO'")[0]["n"]
        self.assertEqual(n, 1)
        pagina = self.asesor.get("/copiloto/pedidos").get_data(as_text=True)
        self.assertIn("PED-0001", pagina)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones_internas WHERE tipo='ESTADO_LOGISTICO'")[0]["n"], 1)

    def test_asesor_edita_cotizacion_y_crea_version_auditada(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones/{cot['cotizacion_id']}/editar",
            data={"csrf_token": self.token_asesor(self.cliente_a),
                  "sku": ["CASCO-B", "GNL26-T8"], "cantidad": ["3", "4"]})
        self.assertEqual(r.status_code, 302)
        versiones = self.sql("SELECT id,version,estado FROM cotizaciones WHERE cliente_id=? ORDER BY version", self.cliente_a)
        self.assertEqual([(v["version"], v["estado"]) for v in versiones], [(1, "SUPERSEDIDA"), (2, "VIGENTE")])
        items = self.sql("SELECT p.sku,ci.cantidad FROM cotizacion_items ci JOIN productos p ON p.id=ci.producto_id WHERE ci.cotizacion_id=? ORDER BY p.sku", versiones[-1]["id"])
        self.assertEqual([(i["sku"], i["cantidad"]) for i in items], [("CASCO-B", 3), ("GNL26-T8", 4)])
        evento = self.sql("SELECT actor,accion FROM bitacora WHERE accion='EDITAR_COTIZACION' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual((evento["actor"], evento["accion"]), (f"asesor:{self.asesor_id}", "EDITAR_COTIZACION"))

    def test_copiloto_asesor_conversa_y_edita_sin_mezclar_chat_del_cliente(self):
        cot = self.crear_cotizacion_directa(self.cliente_a, cantidad=2)
        html = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}").get_data(as_text=True)
        self.assertIn("Copiloto interno SEGCAL", html)
        self.assertIn("no se envía al cliente", html)

        html = self.conversar(self.cliente_a, texto="ver cotizaciones").get_data(as_text=True)
        self.assertIn("Cotizaciones más recientes de este cliente", html)
        self.assertIn(cot["codigo"], html)
        html = self.conversar(self.cliente_a, accion=f"cot:{cot['cotizacion_id']}").get_data(as_text=True)
        self.assertIn("Modificar productos o unidades", html)
        html = self.conversar(self.cliente_a, texto="Quiero cambiar de 2 a 1 unidades").get_data(as_text=True)
        self.assertIn("Cambié 2 a 1", html)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]["n"], 1)
        self.assertEqual(self.sql("SELECT cantidad FROM cotizacion_items WHERE cotizacion_id=?", cot["cotizacion_id"])[0]["cantidad"], 2)

        html = self.conversar(self.cliente_a, accion="guardar_edicion").get_data(as_text=True)
        self.assertIn("Se creó COT-0001-v2", html)
        versiones = self.sql("SELECT id,version,estado FROM cotizaciones WHERE cliente_id=? ORDER BY version", self.cliente_a)
        self.assertEqual([(x["version"], x["estado"]) for x in versiones], [(1, "SUPERSEDIDA"), (2, "VIGENTE")])
        self.assertEqual(self.sql("SELECT cantidad FROM cotizacion_items WHERE cotizacion_id=?", versiones[-1]["id"])[0]["cantidad"], 1)
        evento = self.sql("SELECT actor FROM bitacora WHERE accion='EDITAR_COTIZACION' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(evento["actor"], f"asesor:{self.asesor_id}")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM mensajes_chat WHERE cliente_id=?", self.cliente_a)[0]["n"], 0)
        self.assertGreater(self.sql("SELECT COUNT(*) n FROM mensajes_chat_asesor WHERE asesor_id=? AND cliente_id=?",
                                    self.asesor_id, self.cliente_a)[0]["n"], 0)

    def test_chat_asesor_crea_cotizacion_y_la_convierte_en_pedido_con_el_motor(self):
        inicio = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}").get_data(as_text=True)
        self.assertIn('class="chat-plegable chat-opciones" open', inicio)
        self.assertNotIn('class="chat-plegable pdf-plegable"', inicio)
        self.assertIn("Crear cotización", inicio)
        gestion = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}/documentos").get_data(as_text=True)
        self.assertIn('class="chat-plegable pdf-plegable"', gestion)
        self.assertIn("Adjuntar PDF", gestion)

        html = self.conversar(self.cliente_a, accion="armar").get_data(as_text=True)
        self.assertIn("¿Qué producto buscas?", html)
        html = self.conversar(self.cliente_a, texto="GNL26-T8").get_data(as_text=True)
        self.assertIn("Encontré 1 producto", html)
        html = self.conversar(self.cliente_a, accion="elegir:GNL26-T8").get_data(as_text=True)
        self.assertIn("¿Cuántas unidades necesitas", html)
        html = self.conversar(self.cliente_a, texto="2").get_data(as_text=True)
        self.assertIn("Agregué 2", html)
        html = self.conversar(self.cliente_a, accion="generar").get_data(as_text=True)
        self.assertIn("Cotización COT-0001-v1", html)
        self.assertIn("Validar OC y crear pedido", html)
        cotizacion = self.sql("SELECT id FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]

        html = self.conversar(self.cliente_a, accion="crear_pedido").get_data(as_text=True)
        self.assertIn("Validar OC y registrar pedido", html)
        data = {
            "csrf_token": self.token_asesor(self.cliente_a),
            "accion": "oc_enviar",
            "oc_ref": "OC-ASESOR-CHAT-001",
            "medio_pago": "EFECTIVO",
            "sku": ["GNL26-T8"],
            "cant_0": "2",
            "precio_0": self.sql("SELECT precio_unitario FROM cotizacion_items WHERE cotizacion_id=?",
                                  cotizacion["id"])[0]["precio_unitario"],
        }
        html = self.asesor.post(f"/copiloto/clientes/{self.cliente_a}/chat", data=data,
                                follow_redirects=True).get_data(as_text=True)
        self.assertIn("registró el pedido PED-0001", html)
        pedido = self.sql("SELECT codigo,oc_ref,estado,medio_pago FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]
        self.assertEqual((pedido["codigo"], pedido["oc_ref"], pedido["estado"], pedido["medio_pago"]),
                         ("PED-0001", "OC-ASESOR-CHAT-001", "ACEPTADO", "EFECTIVO"))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cotizacion_id=?", cotizacion["id"])[0]["n"], 1)
        evento = self.sql("SELECT actor FROM bitacora WHERE accion='REGISTRAR_OC' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(evento["actor"], f"asesor:{self.asesor_id}")

    def test_chat_asesor_entiende_solicitud_en_texto_para_cotizar_y_preparar_pedido(self):
        html = self.conversar(self.cliente_a, texto="quiero crear una cotizacion").get_data(as_text=True)
        self.assertIn("¿Qué producto buscas?", html)
        html = self.conversar(self.cliente_a, texto="necesito 2 GNL26-T8").get_data(as_text=True)
        self.assertIn("Agregué 2", html)
        html = self.conversar(self.cliente_a, texto="generar cotización").get_data(as_text=True)
        self.assertIn("Cotización COT-0001-v1", html)
        self.assertIn("Validar OC y crear pedido", html)
        html = self.conversar(self.cliente_a, texto="convertir esta cotización en pedido").get_data(as_text=True)
        self.assertIn("Completa los datos de la OC recibida del cliente", html)
        self.assertIn('name="oc_ref"', html)

    def test_opcion_rapida_de_pedido_pide_elegir_cotizacion_y_no_registra_una_oc_sola(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        html = self.conversar(self.cliente_a, accion="crear_pedido").get_data(as_text=True)
        self.assertIn("¿Con qué cotización vigente quieres validar la OC del cliente?", html)
        self.assertIn(cot["codigo"], html)
        html = self.conversar(self.cliente_a, accion=f"sel:{cot['cotizacion_id']}").get_data(as_text=True)
        self.assertIn("Completa los datos de la OC recibida del cliente", html)
        self.assertIn('name="oc_ref"', html)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pedidos")[0][0], 0)

    def test_chat_asesor_no_revela_cotizacion_de_otro_cliente_y_cliente_no_accede(self):
        cot_ajena = self.crear_cotizacion_directa(self.cliente_b)
        r = self.conversar(self.cliente_a, accion=f"cot:{cot_ajena['cotizacion_id']}")
        self.assertIn("No encontré esa cotización", r.get_data(as_text=True))
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        r = cliente.post(f"/copiloto/clientes/{self.cliente_a}/chat",
                         data={"csrf_token": self.token(cliente, "/cliente"), "texto": "ver cotizaciones"})
        self.assertEqual(r.status_code, 403)

    def test_pregunta_por_aprobacion_usa_registro_y_no_sale_del_expediente(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        folio = cot["codigo"].split("-v")[0]
        pregunta = f"¿El escalamiento del {folio} fue aprobado?"
        con = conectar(self.db)
        try:
            caso = mr.solicitar_credito(con, self.cliente_a, cot["cotizacion_id"], 15)
            esc = caso["escalamiento_id"]
            self.conversar(self.cliente_a, accion=f"cot:{cot['cotizacion_id']}")
            pendiente = self.conversar(self.cliente_a, texto=pregunta).get_data(as_text=True)
            self.assertIn("pendiente de decisión de Supervisión", pendiente)
            revisor = self.sql("SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]
            self.assertTrue(mr.resolver_escalamiento(con, esc, revisor, "APROBAR", params={"dias": 15})["ok"])
        finally:
            con.close()
        html = self.conversar(self.cliente_a, texto=pregunta).get_data(as_text=True)
        self.assertIn(f"ESC-{esc:04d} (crédito de {folio}-v1) está aprobado", html)
        self.assertIn(f"La aprobación generó {folio}-v2", html)
        self.assertIn("El crédito aprobado es a 15 días", html)
        vigente = self.conversar(self.cliente_a, texto=f"¿Aprobaron el escalamiento de {folio}-v2?")
        self.assertIn(f"ESC-{esc:04d} (crédito de {folio}-v1) está aprobado", vigente.get_data(as_text=True))
        self.assertIn("APROBAR", self.sql("SELECT decision FROM escalamientos WHERE id=?", esc)[0]["decision"])

        externo = self.conversar(self.cliente_b, texto=pregunta).get_data(as_text=True)
        self.assertIn("No encontré un escalamiento", externo)
        self.assertNotIn(f"ESC-{esc:04d}", externo)

        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        visible = cliente.post("/cliente/chat", data={"csrf_token": self.token(cliente, "/cliente/chat"),
                               "texto": pregunta}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("está aprobado", visible)

    def test_chat_global_asesor_busca_cliente_por_nombre_y_abre_su_atencion(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        inicio = self.asesor.get("/copiloto/chat")
        self.assertEqual(inicio.status_code, 200)
        self.assertIn("¿A qué cliente atendemos?", inicio.get_data(as_text=True))
        r = self.conversar_seleccion(texto="Muestra las cotizaciones de Alimentos Andinos Demo")
        html = r.get_data(as_text=True)
        self.assertIn("Seleccioné a Alimentos Andinos Demo", html)
        self.assertIn(cot["codigo"], html)
        self.assertIn("abrir_cliente", html)
        r = self.conversar_seleccion(accion="abrir_cliente")
        self.assertIn("Copiloto interno SEGCAL", r.get_data(as_text=True))
        self.assertIn("Alimentos Andinos Demo", r.get_data(as_text=True))

    def test_asesor_no_edita_cotizacion_ligada_y_muestra_pedido_asociado(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        pedido = self.enviar_oc(self.cliente_a, cot, referencia="OC-REGULARIZADA")
        html = self.asesor.get(f"/copiloto/clientes/{self.cliente_a}/documentos").get_data(as_text=True)
        self.assertIn("Esta cotización ya está vinculada a un pedido", html)
        self.assertIn("Ver pedido PED-0001", html)
        before = self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]["n"]
        r = self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones/{cot['cotizacion_id']}/editar",
            data={"csrf_token": self.token_asesor(self.cliente_a), "sku": ["CASCO-B"], "cantidad": ["2"]},
            follow_redirects=True)
        self.assertIn("ya está vinculada al pedido", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", self.cliente_a)[0]["n"], before)
        # Una nueva referencia tampoco permite convertir de nuevo la misma cotización.
        self.enviar_oc(self.cliente_a, cot, referencia="OC-SEGUNDO-INTENTO", follow_redirects=True)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM pedidos WHERE cliente_id=?", self.cliente_a)[0]["n"], 1)

    def test_listas_globales_del_asesor_filtran_historial_y_pedidos(self):
        cot = self.crear_cotizacion_directa(self.cliente_a)
        self.asesor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones/{cot['cotizacion_id']}/editar",
            data={"csrf_token": self.token_asesor(self.cliente_a), "sku": ["GNL26-T8"], "cantidad": ["3"]})
        todas = self.asesor.get("/copiloto/cotizaciones?q=COT-0001").get_data(as_text=True)
        ultima = self.asesor.get("/copiloto/cotizaciones?q=COT-0001&versiones=ultima").get_data(as_text=True)
        self.assertIn("COT-0001-v1", todas)
        self.assertIn("COT-0001-v2", todas)
        self.assertNotIn("COT-0001-v1", ultima)
        self.assertIn("COT-0001-v2", ultima)
        self.enviar_oc(self.cliente_a, {**cot, "cotizacion_id": self.sql("SELECT id FROM cotizaciones WHERE cliente_id=? AND version=2", self.cliente_a)[0]["id"],
                                      "lineas": [{"sku": "GNL26-T8", "cantidad": 3, "precio_unitario": cot["lineas"][0]["precio_unitario"]}]},
                       referencia="OC-FILTRO")
        lista = self.asesor.get("/copiloto/pedidos?estado=ACTIVOS&q=Alimentos").get_data(as_text=True)
        self.assertIn("OC-FILTRO", lista)
        self.assertNotIn("Aún no hay", lista)

    def test_catalogo_listas_y_edicion_solo_disponibles_para_asesor(self):
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        supervisor = self.app.test_client()
        from app.seed import TRABAJADOR_EMAIL
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        for c in (cliente, supervisor):
            self.assertEqual(c.get("/copiloto/catalogo").status_code, 403)
            self.assertEqual(c.get("/copiloto/cotizaciones").status_code, 403)
            self.assertEqual(c.get("/copiloto/pedidos").status_code, 403)

    def test_cliente_y_supervisor_no_acceden_al_copiloto(self):
        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        self.assertEqual(cliente.get(f"/copiloto/clientes/{self.cliente_a}").status_code, 403)
        supervisor = self.app.test_client()
        from app.seed import TRABAJADOR_EMAIL
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        self.assertEqual(supervisor.get("/copiloto").status_code, 403)
        self.assertEqual(supervisor.post(
            f"/copiloto/clientes/{self.cliente_a}/cotizaciones",
            data={"csrf_token": self.token(supervisor, "/trabajador"), "sku": ["GNL26-T8"], "cantidad": ["1"]}
        ).status_code, 403)
