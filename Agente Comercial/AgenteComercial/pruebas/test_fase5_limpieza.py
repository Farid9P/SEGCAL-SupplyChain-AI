"""La Fase 5 retira ejemplos de operación sin borrar catálogo ni stock físico."""
from app import integraciones, motor_reglas as mr
from app.db import conectar
from app.limpieza_demo import (VERSION_LIMPIEZA, VERSION_LIMPIEZA_SELECTOR,
                               aplicar_limpieza_chat_selector, aplicar_limpieza_ejemplos)
from pruebas.test_web import Web


class TestLimpiezaFase5(Web):
    def test_limpia_solo_transacciones_sinteticas_y_preserva_catalogo_stock_y_auditoria(self):
        self.assertEqual(self.registrar().status_code, 302)
        conn = conectar(self.db)
        try:
            conn.execute("DELETE FROM migraciones_aplicadas WHERE version=?", (VERSION_LIMPIEZA,))
            demo = conn.execute("SELECT id FROM clientes WHERE usuario_id=(SELECT id FROM usuarios "
                                "WHERE email='cliente1@demo.pe')").fetchone()["id"]
            cliente_real = conn.execute("SELECT id FROM clientes WHERE ruc='20999999991'").fetchone()["id"]
            asesor = conn.execute("SELECT id FROM usuarios WHERE rol='asesor' LIMIT 1").fetchone()["id"]
            producto = conn.execute("SELECT id,sku FROM productos WHERE precio_lista IS NOT NULL LIMIT 1").fetchone()
            self.assertIsNotNone(producto)
            sku = producto["sku"]
            stock_antes = conn.execute("SELECT fisico,separado FROM stock WHERE producto_id=?",
                                       (producto["id"],)).fetchone()
            productos_antes = conn.execute("SELECT COUNT(*) n FROM productos").fetchone()["n"]
            limpiezas_antes = conn.execute("SELECT COUNT(*) FROM bitacora WHERE accion='LIMPIEZA_EJEMPLOS_DEMO'").fetchone()[0]

            cot_demo = mr.crear_cotizacion(conn, demo, [{"sku": sku, "cantidad": 1}])
            self.assertTrue(cot_demo["ok"])
            detalle = mr.obtener_cotizacion(conn, cot_demo["cotizacion_id"], demo)
            pedido = mr.registrar_oc(conn, demo, cot_demo["cotizacion_id"], "OC-DEMO-LIMPIEZA",
                [{"sku": sku, "cantidad": 1,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
            self.assertTrue(pedido["ok"])
            cot_real = mr.crear_cotizacion(conn, cliente_real, [{"sku": sku, "cantidad": 1}])
            self.assertTrue(cot_real["ok"])

            ahora = "2026-12-09T12:00:00"
            conn.execute("INSERT INTO escalamientos(tipo,cliente_id,motivo,creado) VALUES ('OTRO',?,?,?)",
                         (demo, "Escalamiento sintético", ahora))
            conn.execute("INSERT INTO mensajes_chat(cliente_id,rol,texto,fecha) VALUES (?,'cliente','prueba',?)",
                         (demo, ahora))
            conn.execute("INSERT INTO chat_estado(cliente_id,estado) VALUES (?,'MENU')", (demo,))
            conn.execute("INSERT INTO mensajes_chat_asesor(asesor_id,cliente_id,rol,texto,fecha) "
                         "VALUES (?,?,'asesor','prueba',?)", (asesor, demo, ahora))
            conn.execute("INSERT INTO asesor_chat_estado(asesor_id,cliente_id,estado) VALUES (?,?,'MENU')",
                         (asesor, demo))
            conn.execute("INSERT INTO notificaciones(cliente_id,tipo,titulo,mensaje,creada) "
                         "VALUES (?,'LOGISTICA','Ejemplo','Ejemplo',?)", (demo, ahora))
            conn.execute("INSERT INTO notificaciones_internas(usuario_id,cliente_id,tipo,titulo,mensaje,creada) "
                         "VALUES (?,?,'ALERTA_FINANCIERA','Ejemplo','Ejemplo',?)", (asesor, demo, ahora))
            conn.execute("INSERT INTO senales_agentes(agente,referencia,estado,resumen,fuente,consultada_en) "
                         "VALUES ('LOGISTICA','demo','EN_CAMINO','','LOCAL_SINTETICO',?)", (ahora,))
            conn.execute("INSERT INTO senales_agentes(agente,referencia,estado,resumen,fuente,consultada_en) "
                         "VALUES ('LOGISTICA','remota','EN_CAMINO','','ORQUESTADOR',?)", (ahora,))

            resultado = aplicar_limpieza_ejemplos(conn)
            self.assertTrue(resultado["aplicada"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cotizaciones WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pedidos WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM escalamientos WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM notificaciones WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM notificaciones_internas WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM mensajes_chat WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM mensajes_chat_asesor WHERE cliente_id=?", (demo,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cotizaciones WHERE cliente_id=?", (cliente_real,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM senales_agentes WHERE fuente='LOCAL_SINTETICO'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM senales_agentes WHERE fuente='ORQUESTADOR'").fetchone()[0], 1)
            stock_despues = conn.execute("SELECT fisico,separado FROM stock WHERE producto_id=?",
                                         (producto["id"],)).fetchone()
            self.assertEqual(tuple(stock_despues), tuple(stock_antes))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM productos").fetchone()[0], productos_antes)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bitacora WHERE accion='LIMPIEZA_EJEMPLOS_DEMO'").fetchone()[0],
                             limpiezas_antes + 1)

            cot_nueva = mr.crear_cotizacion(conn, demo, [{"sku": sku, "cantidad": 1}])
            segunda = aplicar_limpieza_ejemplos(conn)
            self.assertFalse(segunda["aplicada"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cotizaciones WHERE id=?",
                                          (cot_nueva["cotizacion_id"],)).fetchone()[0], 1)
        finally:
            conn.close()

    def test_las_fixtures_no_se_activan_por_defecto(self):
        agentes = integraciones.AgentesIntegrados()
        self.assertFalse(agentes.fallback)
        self.assertEqual(agentes.finanzas(1)["fuente"], "NO_DISPONIBLE")
        self.assertEqual(agentes.logistica(1, "PED-0001")["fuente"], "NO_DISPONIBLE")

    def test_no_disponible_logistico_no_se_guarda_ni_falla(self):
        cliente = self.sql("SELECT id FROM clientes WHERE usuario_id="
                           "(SELECT id FROM usuarios WHERE email='cliente1@demo.pe')")[0]["id"]
        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], cliente)
            pedido = mr.registrar_oc(conn, cliente, cot["cotizacion_id"], "OC-SIN-LOGISTICA",
                [{"sku": "GNL26-T8", "cantidad": 1,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
            señal = integraciones.AgentesIntegrados().logistica(pedido["pedido_id"], pedido["codigo"])
            resultado = integraciones.registrar_estado_logistico(
                conn, {"pedido_id": pedido["pedido_id"], "codigo": pedido["codigo"]}, señal, "cliente:prueba")
            self.assertEqual(resultado["estado"], "NO_DISPONIBLE")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM senales_agentes").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM notificaciones WHERE tipo='LOGISTICA'").fetchone()[0], 0)
        finally:
            conn.close()

    def test_limpia_una_vez_el_chat_selector_anterior_del_asesor(self):
        conn = conectar(self.db)
        try:
            asesor = conn.execute("SELECT id FROM usuarios WHERE rol='asesor' LIMIT 1").fetchone()["id"]
            conn.execute("DELETE FROM migraciones_aplicadas WHERE version=?", (VERSION_LIMPIEZA_SELECTOR,))
            conn.execute("INSERT INTO asesor_chat_selector_estado(asesor_id,estado) VALUES (?,'BUSCAR_CLIENTE')",
                         (asesor,))
            conn.execute("INSERT INTO mensajes_chat_asesor_selector(asesor_id,rol,texto,fecha) "
                         "VALUES (?,'asesor','conversación anterior','2026-12-09T12:00:00')", (asesor,))
            primero = aplicar_limpieza_chat_selector(conn)
            segundo = aplicar_limpieza_chat_selector(conn)
            self.assertTrue(primero["aplicada"])
            self.assertFalse(segundo["aplicada"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM mensajes_chat_asesor_selector").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM asesor_chat_selector_estado").fetchone()[0], 0)
        finally:
            conn.close()
