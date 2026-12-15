"""Pruebas de fechas reales de Logística y métricas comerciales por cliente."""
from datetime import date, timedelta

from app import integraciones, logistica_directa, motor_reglas as mr, panel
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class TestFechasEntregaYKpis(Web):
    def setUp(self):
        super().setUp()
        fila = self.sql("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id "
                        "WHERE u.email='cliente1@demo.pe'")[0]
        self.cliente_id = fila["id"]

    def crear_pedido(self, oc_ref):
        conn = conectar(self.db)
        try:
            cot = mr.crear_cotizacion(conn, self.cliente_id,
                                      [{"sku": "GNL26-T8", "cantidad": 1}])
            detalle = mr.obtener_cotizacion(conn, cot["cotizacion_id"], self.cliente_id)
            pedido = mr.registrar_oc(conn, self.cliente_id, cot["cotizacion_id"], oc_ref,
                [{"sku": "GNL26-T8", "cantidad": 1,
                  "precio_unitario": detalle["lineas"][0]["precio_unitario"]}], medio_pago="EFECTIVO")
            self.assertTrue(pedido["ok"])
            return mr.obtener_pedido(conn, pedido["pedido_id"], self.cliente_id)
        finally:
            conn.close()

    def test_kpis_cliente_cuentan_cotizaciones_pedidos_y_pedidos_del_mes(self):
        self.crear_pedido("KPI-OC-1")
        self.crear_pedido("KPI-OC-2")
        conn = conectar(self.db)
        try:
            fila = next(x for x in panel.listar_contactos(conn) if x["id"] == self.cliente_id)
            self.assertEqual((fila["n_cot"], fila["n_ped"], fila["n_ped_mes"]), (2, 2, 2))
            detalle = panel.obtener_contacto(conn, self.cliente_id)
            self.assertEqual((detalle["n_cot"], detalle["n_ped"], detalle["n_ped_mes"]), (2, 2, 2))
        finally:
            conn.close()

    def test_kpi_compara_fecha_real_con_plazo_inicial_y_excluye_sin_fecha(self):
        pedidos = [self.crear_pedido(f"KPI-PLAZO-{n}") for n in range(1, 4)]
        hoy = date.today()
        conn = conectar(self.db)
        try:
            conn.execute("UPDATE pedidos SET fecha_limite_inicial=?,fecha_entrega_real=? WHERE id=?",
                         ((hoy + timedelta(days=1)).isoformat(), hoy.isoformat(), pedidos[0]["pedido_id"]))
            conn.execute("UPDATE pedidos SET fecha_limite_inicial=?,fecha_entrega_real=? WHERE id=?",
                         ((hoy - timedelta(days=1)).isoformat(), hoy.isoformat(), pedidos[1]["pedido_id"]))
            conn.execute("UPDATE pedidos SET fecha_limite_inicial=? WHERE id=?",
                         ((hoy + timedelta(days=3)).isoformat(), pedidos[2]["pedido_id"]))
            kpi = panel.kpis_entrega(conn, self.cliente_id)
            self.assertEqual((kpi["a_tiempo"], kpi["tarde"], kpi["pendientes"], kpi["evaluados"]),
                             (1, 1, 1, 2))
            self.assertEqual(kpi["porcentaje_a_tiempo"], 50.0)
            conn.execute("UPDATE pedidos SET fecha_entrega_real=? WHERE id=?",
                         (hoy.isoformat(), pedidos[2]["pedido_id"]))
            conn.execute("UPDATE pedidos SET fecha_limite_inicial=NULL WHERE id=?", (pedidos[2]["pedido_id"],))
            kpi = panel.kpis_entrega(conn, self.cliente_id)
            self.assertEqual(kpi["sin_plazo"], 1)
            self.assertEqual(kpi["evaluados"], 2)
        finally:
            conn.close()

    def test_reprogramacion_y_entrega_real_se_guardan_sin_mover_el_plazo_base(self):
        pedido = self.crear_pedido("OC 2393")
        id_orden = logistica_directa.id_orden_desde_referencia(pedido["oc_ref"], pedido["creado"])
        hoy = date.today()
        conn = conectar(self.db)
        try:
            reprogramacion = {"id_evento": "evt-reprog-1", "tipo": "pedido_reprogramado",
                "contenido": {"id_orden": id_orden, "fecha_nueva": (hoy + timedelta(days=4)).isoformat(),
                              "motivo": "Incidencia en ruta"}}
            resultado = integraciones.registrar_evento_entrega_logistica(
                conn, pedido, reprogramacion, "asesor:1", id_orden_esperada=id_orden)
            self.assertTrue(resultado["ok"])
            fecha_base = conn.execute("SELECT fecha_limite_inicial FROM pedidos WHERE id=?",
                                      (pedido["pedido_id"],)).fetchone()["fecha_limite_inicial"]
            self.assertEqual(fecha_base, reprogramacion["contenido"]["fecha_nueva"])

            segunda = {"id_evento": "evt-reprog-2", "tipo": "pedido_reprogramado",
                "contenido": {"id_orden": id_orden, "fecha_nueva": (hoy + timedelta(days=6)).isoformat(),
                              "motivo": "Demora operativa"}}
            self.assertTrue(integraciones.registrar_evento_entrega_logistica(
                conn, pedido, segunda, "asesor:1", id_orden_esperada=id_orden)["ok"])
            self.assertEqual(conn.execute("SELECT fecha_limite_inicial FROM pedidos WHERE id=?",
                                          (pedido["pedido_id"],)).fetchone()["fecha_limite_inicial"], fecha_base)
            historial = mr.historial_estimaciones_entrega(conn, "PEDIDO", pedido["pedido_id"], self.cliente_id)
            self.assertEqual([x["fecha_hasta"] for x in historial[:2]],
                             [segunda["contenido"]["fecha_nueva"], reprogramacion["contenido"]["fecha_nueva"]])

            entrega = {"id_evento": "evt-entrega-1", "tipo": "pedido_entregado",
                "contenido": {"id_orden": id_orden, "fecha_entrega_real": (hoy + timedelta(days=7)).isoformat()}}
            self.assertTrue(integraciones.registrar_evento_entrega_logistica(
                conn, pedido, entrega, "asesor:1", id_orden_esperada=id_orden)["ok"])
            self.assertTrue(integraciones.registrar_evento_entrega_logistica(
                conn, pedido, entrega, "asesor:1", id_orden_esperada=id_orden)["ok"])
            guardado = conn.execute("SELECT fecha_limite_inicial,fecha_entrega_real FROM pedidos WHERE id=?",
                                    (pedido["pedido_id"],)).fetchone()
            self.assertEqual(guardado["fecha_limite_inicial"], fecha_base)
            self.assertEqual(guardado["fecha_entrega_real"], entrega["contenido"]["fecha_entrega_real"])
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM historial_entregas_logistica WHERE pedido_id=?",
                                          (pedido["pedido_id"],)).fetchone()["n"], 3)
            kpi = panel.kpis_entrega(conn, self.cliente_id)
            self.assertEqual((kpi["tarde"], kpi["evaluados"]), (1, 1))
            estado = conn.execute("SELECT estado FROM senales_agentes WHERE agente='LOGISTICA' AND referencia=?",
                                  (str(pedido["pedido_id"]),)).fetchone()
            self.assertEqual(estado["estado"], "ENTREGADO")
        finally:
            conn.close()

    def test_respuesta_orquestador_acepta_fechas_iso_y_rechaza_fecha_invalida(self):
        hoy = date.today().isoformat()
        señal = integraciones.AgentesIntegrados._logistica_valida({
            "estado": "ENTREGADO", "fecha_entrega_estimada": hoy,
            "fecha_entrega_real": hoy + "T12:30:00", "motivo_reprogramacion": "Ruta"})
        self.assertEqual(señal["fecha_entrega_estimada"], hoy)
        self.assertEqual(señal["fecha_entrega_real"], hoy)
        self.assertIsNone(integraciones._fecha_iso("2026-19-77"))

    def test_conector_filtra_eventos_de_fecha_por_id_de_orden(self):
        eventos = [
            {"id_evento": "evt-1", "tipo": "pedido_reprogramado",
             "contenido": {"id_orden": "2026-002393", "fecha_nueva": "2026-12-18"}},
            {"id_evento": "evt-2", "tipo": "pedido_entregado",
             "contenido": {"id_orden": "2026-002394", "fecha_entrega_real": "2026-12-10"}},
            {"id_evento": "evt-3", "tipo": "pedido_despachado",
             "contenido": {"id_orden": "2026-002393"}},
        ]
        cliente = logistica_directa.ClienteLogistica(
            url="http://logistica", transporte=lambda metodo, ruta, datos: eventos)
        recibidos = cliente.eventos_entrega("2026-002393")
        self.assertEqual([e["id_evento"] for e in recibidos], ["evt-1"])

    def test_vista_de_pedidos_registra_y_confirma_evento_de_entrega_real(self):
        pedido = self.crear_pedido("OC 2394")
        id_orden = logistica_directa.id_orden_desde_referencia(pedido["oc_ref"], pedido["creado"])
        hoy = date.today().isoformat()
        evento = {"id_evento": "evt-ruta-entrega", "tipo": "pedido_entregado",
                  "contenido": {"id_orden": id_orden, "fecha_entrega_real": hoy}}
        llamadas = []

        def transporte(metodo, ruta, datos):
            llamadas.append((metodo, ruta, datos))
            if ruta.startswith("/eventos/salida?"):
                return [evento]
            if ruta == f"/eventos/salida/{evento['id_evento']}/confirmar?destino=ventas":
                return {"estado": "procesado"}
            return {}

        directo = self.app.extensions["logistica_directa"]
        directo.url = "http://logistica"
        directo.transporte = transporte
        self.login("cliente1@demo.pe")
        respuesta = self.c.get("/cliente/pedidos")
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(any(m == "POST" and ruta.endswith("/confirmar?destino=ventas") for m, ruta, _ in llamadas))
        guardado = self.sql("SELECT fecha_entrega_real FROM pedidos WHERE id=?", pedido["pedido_id"])[0]
        self.assertEqual(guardado["fecha_entrega_real"], hoy)
        estado = self.sql("SELECT estado FROM senales_agentes WHERE agente='LOGISTICA' AND referencia=?",
                          str(pedido["pedido_id"]))[0]
        self.assertEqual(estado["estado"], "ENTREGADO")

    def test_fichas_de_asesor_y_supervisor_muestran_los_indicadores(self):
        self.crear_pedido("KPI-HTML-1")
        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        html_asesor = asesor.get(f"/copiloto/clientes/{self.cliente_id}/documentos").get_data(as_text=True)
        self.assertIn("Cotizaciones totales", html_asesor)
        self.assertIn("Pedidos este mes", html_asesor)
        self.assertIn("Entregas fuera de plazo", html_asesor)

        supervisor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        self.assertIn("Cumplimiento de entregas",
                      supervisor.get("/trabajador").get_data(as_text=True))
        html_supervisor = supervisor.get(f"/trabajador/contactos/{self.cliente_id}").get_data(as_text=True)
        self.assertIn("Cotizaciones totales", html_supervisor)
        self.assertIn("Pedidos totales", html_supervisor)
        self.assertIn("Aún no hay entregas con fechas suficientes", html_supervisor)
