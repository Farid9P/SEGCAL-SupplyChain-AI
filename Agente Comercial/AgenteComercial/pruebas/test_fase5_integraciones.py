"""Casos locales de prueba para las señales provisionales de Finanzas y Logística."""
import tempfile
from pathlib import Path

from app import integraciones, inventario, logistica_directa, motor_reglas as mr
from app.db import conectar
from app.seed import ASESOR_EMAIL
from pruebas.test_web import Web


class InterpreteSaludo:
    def __init__(self):
        self.textos = []
        self.contextos = []

    def interpretar(self, texto):
        self.textos.append(texto)
        return {"intencion": "saludo", "producto": None, "cantidad": None,
                "porcentaje": None, "dias": None, "varios_productos": False}

    def redactar(self, contexto):
        self.contextos.append(contexto)
        return {"apertura": "Con gusto.", "cierre": "¿Qué más necesitas?"}


class TestAdaptadoresFase5(Web):
    def setUp(self):
        super().setUp()
        filas = self.sql("SELECT c.id,u.email FROM clientes c JOIN usuarios u ON u.id=c.usuario_id ORDER BY c.id")
        self.clientes = {r["email"]: r["id"] for r in filas}

    def test_finanzas_fixtures_normal_moroso_y_cerca_del_limite(self):
        adapter = integraciones.AgentesIntegrados(fallback=True)
        normal = adapter.finanzas(self.clientes["cliente1@demo.pe"], "cliente1@demo.pe")
        moroso = adapter.finanzas(self.clientes["cliente2@demo.pe"], "cliente2@demo.pe")
        self.assertEqual((normal["situacion"], normal["linea_credito"], normal["cerca_limite"]), ("AL_DIA", "ACTIVA", False))
        self.assertEqual((moroso["situacion"], moroso["linea_credito"], moroso["cerca_limite"]), ("MOROSO", "ACTIVA", True))
        self.assertEqual(normal["fuente"], "LOCAL_SINTETICO")
        self.assertEqual(adapter.finanzas(999, "otro@demo.pe")["situacion"], "NO_DISPONIBLE")

    def test_senial_remota_valida_prevalece_y_no_se_inventa_aprobacion(self):
        adapter = integraciones.AgentesIntegrados(url="http://orquestador", fallback=True,
            transporte=lambda agente, datos: {"situacion": "AL_DIA", "linea_credito": "ACTIVA", "limite": 1000, "utilizado": 900})
        s = adapter.finanzas(self.clientes["cliente1@demo.pe"], "cliente1@demo.pe")
        self.assertEqual(s["fuente"], "ORQUESTADOR")
        self.assertTrue(s["cerca_limite"])
        self.assertNotIn("aprobado", s)

    def test_fallo_de_agente_activa_fixture_y_respuesta_invalida_no_se_acepta(self):
        for respuesta in (None, {"situacion": "APROBADO_POR_BOT", "linea_credito": "ACTIVA", "limite": 1, "utilizado": 0}):
            adapter = integraciones.AgentesIntegrados(url="http://orquestador", fallback=True,
                transporte=lambda agente, datos, respuesta=respuesta: respuesta)
            s = adapter.finanzas(self.clientes["cliente2@demo.pe"], "cliente2@demo.pe")
            self.assertEqual((s["situacion"], s["fuente"]), ("MOROSO", "LOCAL_SINTETICO"))

    def test_sin_conexion_y_sin_fallback_informa_no_disponible(self):
        adapter = integraciones.AgentesIntegrados(url="", fallback=False)
        self.assertEqual(adapter.finanzas(1)["fuente"], "NO_DISPONIBLE")
        self.assertEqual(adapter.logistica(1, "PED-0001")["estado"], "NO_DISPONIBLE")
        con_fallback = integraciones.AgentesIntegrados(fallback=True)
        incidente = con_fallback.logistica(4, "PED-0004")
        self.assertEqual((incidente["estado"], incidente["incidencia"], incidente["fuente"]),
                         ("INCIDENCIA", True, "LOCAL_SINTETICO"))

    def test_conector_usa_rutas_existentes_y_no_envia_reposicion_inexistente(self):
        with tempfile.TemporaryDirectory() as tmp:
            mapa = Path(tmp) / "mapa.csv"
            mapa.write_text("sku_comercial,id_producto_logistica\nGNL26-T8,1001\n", encoding="utf-8")
            llamadas = []

            def transporte(metodo, ruta, datos):
                llamadas.append((metodo, ruta, datos))
                if ruta.startswith("/consulta_disponibilidad"):
                    return {"titulo": "Disponibilidad", "resumen": {"Artículo": "1001 GUANTE", "Disponible": 12}}
                if ruta == "/eventos":
                    return {"estado": "procesado", "mensaje": "Evento aplicado."}
                if ruta.startswith("/eventos/salida?"):
                    return []
                if ruta.startswith("/eventos/salida/"):
                    return {"estado": "procesado"}
                return {}

            cliente_logistica = logistica_directa.ClienteLogistica(
                url="http://logistica", mapa_path=str(mapa), transporte=transporte)
            self.assertEqual(cliente_logistica.disponibilidad("GNL26-T8", 3), 12)

            conn = conectar(self.db)
            try:
                cliente_id = self.clientes["cliente1@demo.pe"]
                cot = mr.crear_cotizacion(conn, cliente_id, [{"sku": "GNL26-T8", "cantidad": 1}])
                detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente_id)
                pedido = mr.registrar_oc(conn, cliente_id, cot["cotizacion_id"], "OC 1",
                    [{"sku": "GNL26-T8", "cantidad": 1,
                      "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
                asesor_id = conn.execute("SELECT id FROM usuarios WHERE email=?", (ASESOR_EMAIL,)).fetchone()["id"]
                reposicion = mr.solicitar_reposicion(conn, asesor_id, "GNL26-T8", 4, "faltante de prueba")

                enviados = logistica_directa.sincronizar_pendientes(conn, cliente_logistica)
                self.assertEqual(enviados, 1)
                estado = conn.execute("SELECT tipo,estado FROM integraciones_logistica ORDER BY tipo").fetchall()
                self.assertEqual([(r["tipo"], r["estado"]) for r in estado],
                                 [("PEDIDO", "ENVIADO")])
                llamada_disponibilidad = next(x for x in llamadas if x[1].startswith("/consulta_disponibilidad"))
                self.assertEqual(llamada_disponibilidad[0], "GET")
                llamada_pedido = next(x for x in llamadas if x[1] == "/eventos")
                self.assertEqual(llamada_pedido[2]["tipo"], "pedido_modificado")
                self.assertEqual(llamada_pedido[2]["contenido"]["id_orden"], "2026-000001")
                self.assertEqual(llamada_pedido[2]["contenido"]["items"][0]["id_producto"], "1001")
                self.assertEqual(logistica_directa.id_orden_logistica(conn, pedido["pedido_id"]), "2026-000001")
                self.assertIsNotNone(conn.execute("SELECT 1 FROM solicitudes_reposicion WHERE codigo=?",
                                                   (reposicion["codigo"],)).fetchone())
                self.assertFalse(any("reposicion" in x[1] for x in llamadas))
            finally:
                conn.close()

    def test_adaptador_usa_eventos_salientes_existentes_y_confirma_su_lectura(self):
        llamadas = []

        def transporte(metodo, ruta, datos):
            llamadas.append((metodo, ruta, datos))
            if ruta.startswith("/eventos/salida?"):
                return [{"id_evento": "riesgo-2026-002393-1", "tipo": "entrega_en_riesgo",
                         "contenido": {"id_orden": "2026-002393"}}]
            if ruta == "/eventos/salida/riesgo-2026-002393-1/confirmar?destino=ventas":
                return {"estado": "procesado"}
            return {}

        cliente = logistica_directa.ClienteLogistica(url="http://logistica", transporte=transporte)
        self.assertEqual(logistica_directa.id_orden_desde_referencia("OC 2393", "2026-11-10"),
                         "2026-002393")
        señal = cliente.estado_pedido("2026-002393")
        self.assertEqual((señal["estado"], señal["incidencia"], señal["fuente"]),
                         ("ENTREGA_EN_RIESGO", True, "LOGISTICA"))
        self.assertTrue(cliente.confirmar_evento(señal["id_evento"]))
        self.assertEqual([x[0] for x in llamadas], ["GET", "POST"])

    def test_disponibilidad_logistica_es_fuente_de_stock_y_estado_consulta_id_orden(self):
        conn = conectar(self.db)
        try:
            class Logistica:
                def __init__(self):
                    self.oc_consultada = None

                def pendiente_stock(self, sku, cantidad):
                    return 7

                def estado_pedido(self, id_orden):
                    self.oc_consultada = id_orden
                    return {"estado": "INCIDENCIA", "mensaje_cliente": "Revisaremos el despacho."}

            logistica = Logistica()
            stock = inventario.InventarioHibrido(logistica=logistica).consultar(conn, "GNL26-T8")
            self.assertEqual((stock["disponible"], stock["fuente"]), (7, "logistica"))
            adapter = integraciones.AgentesIntegrados(logistica_directa=logistica)
            señal = adapter.logistica(1, "PED-0001", "2026-000001")
            self.assertEqual((señal["estado"], señal["fuente"], señal["resumen"]),
                             ("INCIDENCIA", "LOGISTICA", "Revisaremos el despacho."))
            self.assertEqual(logistica.oc_consultada, "2026-000001")
        finally:
            conn.close()

    def test_estado_logistico_local_se_notifica_solo_al_cambiar(self):
        conn = conectar(self.db)
        try:
            cliente = self.clientes["cliente1@demo.pe"]
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            pedido = mr.registrar_oc(conn, cliente, cot["cotizacion_id"], "OC-LOG-1",
                [{"sku": "GNL26-T8", "cantidad": 1, "precio_unitario": detalle["lineas"][0]["precio_unitario"]}],
                medio_pago="EFECTIVO")
            p = mr.obtener_pedido(conn, pedido["pedido_id"], cliente)
            estados = iter(("EN_ALMACEN", "EN_ALMACEN", "EN_CAMINO"))
            adapter = integraciones.AgentesIntegrados(url="http://orquestador", fallback=True,
                transporte=lambda agente, datos: {"estado": next(estados)})
            señal = adapter.logistica(p["pedido_id"], p["codigo"])
            integraciones.registrar_estado_logistico(conn, p, señal, f"cliente:{cliente}")
            señal = adapter.logistica(p["pedido_id"], p["codigo"])
            integraciones.registrar_estado_logistico(conn, p, señal, f"cliente:{cliente}")
            señal = adapter.logistica(p["pedido_id"], p["codigo"])
            integraciones.registrar_estado_logistico(conn, p, señal, f"cliente:{cliente}")
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM notificaciones WHERE tipo='LOGISTICA'").fetchone()["n"], 2)
            avisos = conn.execute("SELECT tipo,titulo,mensaje,objeto_tipo,objeto_id,cliente_id FROM notificaciones_internas "
                                  "WHERE tipo='ESTADO_LOGISTICO' ORDER BY id").fetchall()
            self.assertEqual(len(avisos), 2)
            self.assertTrue(all(a["objeto_tipo"] == "pedido" and a["objeto_id"] == p["pedido_id"]
                                and a["cliente_id"] == cliente for a in avisos))
            self.assertIn("en camino", avisos[-1]["mensaje"])
            self.assertEqual(conn.execute("SELECT estado FROM senales_agentes WHERE agente='LOGISTICA'").fetchone()["estado"], "EN_CAMINO")
            self.assertIn("EN_CAMINO", conn.execute("SELECT resultado FROM bitacora WHERE accion='SENAL_LOGISTICA' ORDER BY id DESC LIMIT 1").fetchone()["resultado"])
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM bitacora WHERE accion='SENAL_LOGISTICA'").fetchone()["n"], 2)
        finally:
            conn.close()

    def test_incidencia_logistica_avisada_al_asesor_en_rojo_y_abre_la_atencion(self):
        cliente = self.clientes["cliente1@demo.pe"]
        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            pedido = mr.registrar_oc(conn, cliente, cot["cotizacion_id"], "OC-INC-ASESOR",
                [{"sku": "GNL26-T8", "cantidad": 1,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
            p = mr.obtener_pedido(conn, pedido["pedido_id"], cliente)
            integraciones.registrar_estado_logistico(conn, p,
                {"estado": "INCIDENCIA", "incidencia": True, "fuente": "ORQUESTADOR"}, "sistema")
            aviso = conn.execute("SELECT id,tipo,objeto_id FROM notificaciones_internas WHERE tipo='INCIDENCIA_LOGISTICA'").fetchone()
            self.assertIsNotNone(aviso)
            self.assertEqual(aviso["objeto_id"], pedido["pedido_id"])
        finally:
            conn.close()
        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        html = asesor.get("/notificaciones-internas").get_data(as_text=True)
        self.assertIn("notificacion-incidencia", html)
        self.assertIn("Incidencia en pedido PED-0001", html)
        respuesta = asesor.post(f"/notificaciones-internas/{aviso['id']}/abrir",
            data={"csrf_token": self.token(asesor, "/notificaciones-internas")})
        self.assertEqual(respuesta.headers["Location"], f"/copiloto/clientes/{cliente}/documentos#pedido-{pedido['pedido_id']}")
        self.assertEqual(asesor.get(respuesta.headers["Location"]).status_code, 200)

    def test_estado_de_prueba_se_consulta_desde_el_chat_sin_datos_financieros(self):
        cliente = self.clientes["cliente1@demo.pe"]
        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            mr.registrar_oc(conn, cliente, cot["cotizacion_id"], "OC-CHAT-1",
                [{"sku": "GNL26-T8", "cantidad": 1, "precio_unitario": detalle["lineas"][0]["precio_unitario"]}],
                medio_pago="EFECTIVO")
        finally:
            conn.close()
        self.login("cliente1@demo.pe")
        r = self.c.post("/cliente/chat", data={"csrf_token": self.token(self.c, "/cliente/chat"),
                                               "texto": "¿Cuál es el estado de mi pedido?"}, follow_redirects=True)
        h = r.get_data(as_text=True)
        self.assertIn("Escenario local de prueba", h)
        self.assertIn("almacén", h)
        self.assertNotIn("17500", h)
        self.assertNotIn("25000", h)

    def test_chat_moroso_da_recordatorio_discreto_y_alerta_interna_sin_bloquear_efectivo(self):
        cliente = self.clientes["cliente2@demo.pe"]
        self.login("cliente2@demo.pe")
        interprete = InterpreteSaludo()
        self.app.extensions["interprete"] = interprete
        adapter = self.app.extensions["integraciones"]
        consulta_real = adapter.finanzas
        consultas = []

        def contar_consulta(cliente_id, email=""):
            consultas.append((cliente_id, email))
            return consulta_real(cliente_id, email)

        adapter.finanzas = contar_consulta

        def enviar(texto):
            return self.c.post("/cliente/chat", data={
                "csrf_token": self.token(self.c, "/cliente/chat"), "texto": texto,
            }, follow_redirects=True).get_data(as_text=True)

        h = enviar("Hola")
        recordatorio = "pendiente de cuenta por revisar"
        self.assertIn(recordatorio, h)
        self.assertNotIn("9500", h)
        self.assertNotIn("10000", h)
        self.assertNotIn("500.00", h)
        self.assertEqual(interprete.textos, ["Hola"])
        self.assertEqual(len(interprete.contextos), 1)
        self.assertNotIn(recordatorio, str(interprete.contextos))
        self.assertNotIn("MOROSO", str(interprete.contextos))
        self.assertNotIn("9500", str(interprete.contextos))

        roles = self.sql("SELECT u.rol,n.mensaje,n.leida FROM notificaciones_internas n "
                         "JOIN usuarios u ON u.id=n.usuario_id WHERE n.tipo='ALERTA_FINANCIERA'")
        self.assertEqual({r["rol"] for r in roles}, {"asesor", "supervisor"})
        self.assertTrue(all("9500" not in r["mensaje"] and r["leida"] == 0 for r in roles))
        self.assertEqual(self.sql("SELECT resultado FROM bitacora WHERE accion='CONSULTA_FINANZAS_CHAT'")[0]["resultado"], "MOROSO")

        h = enviar("¿Podemos continuar?")
        self.assertEqual(h.count(recordatorio), 1)
        self.assertEqual(len(consultas), 1)
        self.assertEqual(len(interprete.textos), 2)

        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "CASCO-B", "cantidad": 2}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            pedido = mr.registrar_oc(conn, cliente, cot["cotizacion_id"], "OC-MOROSO-EFECTIVO",
                [{"sku": "CASCO-B", "cantidad": 2,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
        finally:
            conn.close()
        self.assertTrue(pedido["ok"])
        self.assertEqual(pedido["medio_pago"], "EFECTIVO")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones_internas "
                                  "WHERE tipo='ALERTA_FINANCIERA' AND leida=0")[0]["n"], 2)

    def test_linea_cercana_al_limite_avisa_al_personal_sin_mensaje_de_morosidad(self):
        cliente = self.clientes["cliente1@demo.pe"]
        self.login("cliente1@demo.pe")
        adapter = self.app.extensions["integraciones"]
        adapter.finanzas = lambda cliente_id, email="": {
            "situacion": "AL_DIA", "linea_credito": "ACTIVA", "limite": 1000.0,
            "utilizado": 900.0, "disponible": 100.0, "cerca_limite": True,
            "fuente": "ORQUESTADOR", "cliente_id": cliente_id,
        }
        r = self.c.post("/cliente/chat", data={
            "csrf_token": self.token(self.c, "/cliente/chat"), "texto": "Hola",
        }, follow_redirects=True)
        h = r.get_data(as_text=True)
        self.assertNotIn("pendiente de cuenta por revisar", h)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones_internas "
                                  "WHERE cliente_id=? AND tipo='ALERTA_FINANCIERA'", cliente)[0]["n"], 2)


class TestBitacoraPorRol(Web):
    def setUp(self):
        super().setUp()
        self.asesor = self.app.test_client()
        from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.login(TRABAJADOR_EMAIL, c=self.c)
        self.asesor_id = self.sql("SELECT id FROM usuarios WHERE email=?", ASESOR_EMAIL)[0]["id"]
        self.supervisor_id = self.sql("SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]
        conn = conectar(self.db)
        conn.execute("INSERT INTO bitacora(fecha,actor,accion,objeto,resultado) VALUES ('2026-12-07T10:00:00',?,'COTIZAR','cliente:1','OK')",
                     (f"asesor:{self.asesor_id}",))
        conn.execute("INSERT INTO bitacora(fecha,actor,accion,objeto,resultado) VALUES ('2026-12-07T10:01:00',?,'RESOLVER','esc:1','OK')",
                     (f"supervisor:{self.supervisor_id}",))
        conn.execute("INSERT INTO bitacora(fecha,actor,accion,objeto,resultado) VALUES ('2026-12-07T10:02:00',?,'=HYPERLINK(1)','cliente:1','OK')",
                     (f"asesor:{self.asesor_id}",))
        conn.close()

    def test_asesor_ve_y_descarga_solo_sus_eventos(self):
        html = self.asesor.get("/copiloto/bitacora").get_data(as_text=True)
        self.assertIn("COTIZAR", html)
        self.assertNotIn("RESOLVER", html)
        csv = self.asesor.get("/copiloto/bitacora.csv").get_data(as_text=True)
        self.assertIn("asesor:", csv)
        self.assertNotIn("supervisor:", csv)
        self.assertIn("'=HYPERLINK", csv)
        self.assertEqual(self.asesor.get("/trabajador/bitacora.csv").status_code, 403)

    def test_supervisor_descarga_bitacora_completa(self):
        csv = self.c.get("/trabajador/bitacora.csv")
        self.assertEqual(csv.status_code, 200)
        texto = csv.get_data(as_text=True)
        self.assertIn("COTIZAR", texto)
        self.assertIn("RESOLVER", texto)
        self.assertIn("bitacora_supervisor.csv", csv.headers["Content-Disposition"])

    def test_asesor_y_supervisor_pueden_consultar_senial_financiera_y_queda_traza(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente1@demo.pe')")[0]["id"]
        r = self.asesor.post(f"/copiloto/clientes/{cliente}/finanzas",
            data={"csrf_token": self.token(self.asesor, f"/copiloto/clientes/{cliente}")})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Escenario local sintético", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM bitacora WHERE accion='CONSULTA_FINANZAS' AND actor=?",
                                  f"asesor:{self.asesor_id}")[0]["n"], 1)
        r = self.c.post(f"/trabajador/contactos/{cliente}/finanzas",
            data={"csrf_token": self.token(self.c, f"/trabajador/contactos/{cliente}")})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM bitacora WHERE accion='CONSULTA_FINANZAS' AND actor=?",
                                  f"supervisor:{self.supervisor_id}")[0]["n"], 1)

    def test_alerta_financiera_interna_se_notifica_a_ambos_roles_sin_montos(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente2@demo.pe')")[0]["id"]
        r = self.asesor.post(f"/copiloto/clientes/{cliente}/finanzas",
            data={"csrf_token": self.token(self.asesor, f"/copiloto/clientes/{cliente}")})
        self.assertEqual(r.status_code, 200)
        internos = self.sql("SELECT u.rol,n.mensaje FROM notificaciones_internas n JOIN usuarios u ON u.id=n.usuario_id WHERE n.tipo='ALERTA_FINANCIERA'")
        self.assertEqual({f["rol"] for f in internos}, {"asesor", "supervisor"})
        self.assertTrue(all("Finanzas reporta una condición" in f["mensaje"] for f in internos))
        self.assertNotIn("9500", " ".join(f["mensaje"] for f in internos))

    def test_bandeja_interna_respeta_rol_y_puede_marcar_lectura(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente2@demo.pe')")[0]["id"]
        self.asesor.post(f"/copiloto/clientes/{cliente}/finanzas",
            data={"csrf_token": self.token(self.asesor, f"/copiloto/clientes/{cliente}")})
        ha = self.asesor.get("/notificaciones-internas").get_data(as_text=True)
        hs = self.c.get("/notificaciones-internas").get_data(as_text=True)
        self.assertIn("Alerta financiera para revisar", ha)
        self.assertIn("Alerta financiera para revisar", hs)
        self.assertIn('aria-label="Avisos internos, 1 sin leer"', ha)
        self.assertEqual(self.c.post("/notificaciones-internas/marcar-leidas",
            data={"csrf_token": self.token(self.c, "/notificaciones-internas")}).status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones_internas WHERE usuario_id=? AND leida=0", self.supervisor_id)[0]["n"], 0)

    def test_escalamiento_avisado_a_ambos_roles_y_cada_bandeja_tiene_su_propio_acceso(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente1@demo.pe')")[0]["id"]
        conn = conectar(self.db)
        try:
            resultado = mr.escalar_fuera_catalogo(conn, cliente, "Producto especial", actor="asesor:prueba")
        finally:
            conn.close()
        filas = self.sql("SELECT n.id,n.usuario_id,n.objeto_id,u.rol FROM notificaciones_internas n "
                         "JOIN usuarios u ON u.id=n.usuario_id WHERE n.tipo='ESCALAMIENTO'")
        por_rol = {r["rol"]: r for r in filas}
        self.assertEqual(set(por_rol), {"asesor", "supervisor"})
        self.assertTrue(all(r["objeto_id"] == resultado["escalamiento_id"] for r in filas if r["rol"] == "supervisor"))
        self.assertEqual(self.asesor.post(f"/notificaciones-internas/{por_rol['asesor']['id']}/abrir",
            data={"csrf_token": self.token(self.asesor, "/notificaciones-internas")}).headers["Location"],
            f"/copiloto/clientes/{cliente}")
        resp = self.c.post(f"/notificaciones-internas/{por_rol['supervisor']['id']}/abrir",
            data={"csrf_token": self.token(self.c, "/notificaciones-internas")})
        self.assertEqual(resp.headers["Location"], f"/trabajador/escalamientos/{resultado['escalamiento_id']}")
        ajena = self.asesor.post(f"/notificaciones-internas/{por_rol['supervisor']['id']}/abrir",
            data={"csrf_token": self.token(self.asesor, "/notificaciones-internas")})
        self.assertEqual(ajena.status_code, 404)

    def test_pedido_avisa_a_asesor_y_supervisor_con_las_dos_referencias(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente1@demo.pe')")[0]["id"]
        referencia_oc = "OC-CLIENTE-TRAZA-01"
        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            pedido = mr.registrar_oc(conn, cliente, cot["cotizacion_id"], referencia_oc,
                [{"sku": "GNL26-T8", "cantidad": 1,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
        finally:
            conn.close()
        avisos = self.sql("SELECT u.rol,n.mensaje FROM notificaciones_internas n "
                          "JOIN usuarios u ON u.id=n.usuario_id WHERE n.tipo='PEDIDO'")
        self.assertEqual({a["rol"] for a in avisos}, {"asesor", "supervisor"})
        self.assertTrue(all(pedido["codigo"] in a["mensaje"] and referencia_oc in a["mensaje"] for a in avisos))
