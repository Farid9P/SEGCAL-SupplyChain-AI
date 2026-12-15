"""Correo, guías de una misma OC y condición de crédito de PC4."""
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import patch

from app import config, correo_cotizaciones, integraciones, logistica_directa, motor_reglas as mr
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class TestOperacionesFinales(Web):
    SKU = "GNL26-T8"

    def setUp(self):
        super().setUp()
        with closing(conectar(self.db)) as conn:
            self.cliente = conn.execute(
                "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'"
            ).fetchone()["id"]
            self.supervisor = conn.execute("SELECT id FROM usuarios WHERE email=?", (TRABAJADOR_EMAIL,)).fetchone()["id"]
            self.cot = mr.crear_cotizacion(conn, self.cliente, [{"sku": self.SKU, "cantidad": 5}])["cotizacion_id"]
        self.orden = f"{date.today().year}-910103"

    def _pedido(self, conn, cot_id, medio_pago):
        cotizacion = mr.obtener_cotizacion(conn, cot_id, self.cliente)
        items = [{k: linea[k] for k in ("sku", "cantidad", "precio_unitario")} for linea in cotizacion["lineas"]]
        resultado = mr.registrar_oc(conn, self.cliente, cot_id, self.orden, items, medio_pago=medio_pago)
        self.assertTrue(resultado["ok"], resultado)
        return mr.obtener_pedido(conn, resultado["pedido_id"], self.cliente)

    def test_correo_desactivado_o_sin_contacto_util_no_se_envia(self):
        self.login(ASESOR_EMAIL)
        vista = f"/copiloto/clientes/{self.cliente}/documentos"
        envio = f"/documentos/cotizaciones/{self.cot}/correo"
        correo = self.app.extensions["correo_cotizaciones"]
        datos = {"csrf_token": self.token(url=vista), "correo_confirmado": "cliente1@demo.pe"}
        with patch.object(correo, "enviar") as smtp:
            respuesta = self.c.post(envio, data=datos, follow_redirects=True)
            self.assertIn("envío de cotizaciones por correo está desactivado", respuesta.get_data(as_text=True))
            correo.habilitado = True
            respuesta = self.c.post(envio, data=datos, follow_redirects=True)
            self.assertIn("Revisa el correo registrado", respuesta.get_data(as_text=True))
            self.assertNotIn("Enviar cotización por correo", respuesta.get_data(as_text=True))
            smtp.assert_not_called()

    def test_asesor_envia_pdf_solo_al_contacto_y_supervisor_no_duplica(self):
        direccion = "cotizaciones@segcal-demo.pe"
        with closing(conectar(self.db)) as conn:
            conn.execute("UPDATE clientes SET correo_contacto=? WHERE id=?", (direccion, self.cliente))
        self.login(ASESOR_EMAIL)
        vista = f"/copiloto/clientes/{self.cliente}/documentos"
        csrf = self.token(url=vista)
        envio = f"/documentos/cotizaciones/{self.cot}/correo"
        correo = self.app.extensions["correo_cotizaciones"]
        correo.habilitado = True
        self.assertIn("Enviar cotización por correo", self.c.get(vista).get_data(as_text=True))
        with patch.object(correo, "enviar", return_value="ENVIADO") as smtp:
            self.c.post(envio, data={"csrf_token": csrf, "correo_confirmado": "otro@segcal-demo.pe"})
            smtp.assert_not_called()
            datos = {"csrf_token": csrf, "correo_confirmado": direccion}
            self.assertEqual(self.c.post(envio, data=datos).status_code, 302)
            supervisor = self.app.test_client()
            self.login(TRABAJADOR_EMAIL, c=supervisor)
            supervisor.post(envio, data=datos | {"csrf_token": self.token(supervisor, f"/trabajador/cotizaciones/{self.cot}")})
            comprador = self.app.test_client()
            self.login(direccion, c=comprador)
            self.assertEqual(comprador.post(envio, data=datos | {
                "csrf_token": self.token(comprador, f"/cliente/cotizaciones/{self.cot}")
            }).status_code, 403)
            smtp.assert_called_once()
            destinatario, _, pdf, nombre = smtp.call_args.args
            self.assertEqual(destinatario, direccion)
            self.assertTrue(pdf.startswith(b"%PDF"))
            self.assertTrue(nombre.endswith(".pdf"))
        self.assertEqual(self.sql("SELECT estado FROM envios_correo")[0]["estado"], "ENVIADO")
        self.assertEqual(len(self.sql("SELECT 1 FROM bitacora WHERE accion='ENVIAR_COTIZACION_CORREO'")), 1)

    def test_cada_version_se_envia_con_pdf_y_el_boton_manual_no_duplica(self):
        direccion = "cotizaciones@segcal-demo.pe"
        correo = self.app.extensions["correo_cotizaciones"]
        correo.habilitado = True
        with closing(conectar(self.db)) as conn, patch.dict("os.environ", {"COTIZACIONES_CORREO_HABILITADO": "true"}):
            conn.execute("UPDATE clientes SET correo_contacto=? WHERE id=?", (direccion, self.cliente))
            primera = mr.crear_cotizacion(conn, self.cliente, [{"sku": self.SKU, "cantidad": 2}])
            nueva = mr.editar_cotizacion(conn, self.cliente, primera["cotizacion_id"],
                                         [{"sku": self.SKU, "cantidad": 3}])
            invalida = mr.editar_cotizacion(conn, self.cliente, nueva["cotizacion_id"], [])
            self.assertFalse(invalida["ok"])
            with patch.object(correo, "enviar", return_value="ENVIADO") as smtp:
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 2)
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 0)
                self.assertEqual(correo_cotizaciones.enviar_cotizacion_manual(
                    conn, correo, nueva["cotizacion_id"], direccion, "asesor:1"), "ENVIADO")
                self.assertEqual([llamada.args[1] for llamada in smtp.call_args_list], [primera["codigo"], nueva["codigo"]])
                for llamada in smtp.call_args_list:
                    self.assertEqual(llamada.args[0], direccion)
                    self.assertTrue(llamada.args[2].startswith(b"%PDF"))
        self.login(direccion)
        respuesta = self.c.get(f"/cliente/cotizaciones/{nueva['cotizacion_id']}")
        self.assertIn("Correo al cliente · Aceptado por el servidor de correo", respuesta.get_data(as_text=True))

    def test_confirma_pedido_y_reprograma_con_pdf_sin_repetir_la_misma_fecha(self):
        correo = self.app.extensions["correo_cotizaciones"]
        correo.habilitado = True
        fecha = (date.today() + timedelta(days=2)).isoformat()
        cambio = (date.today() + timedelta(days=4)).isoformat()
        entrega = {"receptor": "Recepción de prueba", "direccion": "Almacén de prueba",
                   "fecha": fecha, "ventana": "09:00 a 12:00"}
        with (closing(conectar(self.db)) as conn,
              patch.dict("os.environ", {"COTIZACIONES_CORREO_HABILITADO": "true"}),
              patch.object(config, "CONFIRMAR_ENTREGA_OC", True)):
            conn.execute("UPDATE clientes SET correo_contacto='prueba@segcal-demo.pe' WHERE id=?", (self.cliente,))
            asesor = conn.execute("SELECT id FROM usuarios WHERE email=?", (ASESOR_EMAIL,)).fetchone()["id"]
            cot = mr.obtener_cotizacion(conn, self.cot, self.cliente)
            items = [{k: linea[k] for k in ("sku", "cantidad", "precio_unitario")} for linea in cot["lineas"]]
            for actor in (f"cliente:{self.cliente}", f"asesor:{asesor}"):
                error = mr.registrar_oc(conn, self.cliente, self.cot, self.orden, [items[0] | {"cantidad": 4}],
                                        actor=actor, medio_pago="EFECTIVO", entrega=entrega)
                self.assertEqual(error["motivo"], "OC_NO_COINCIDE")
            pendiente = mr.registrar_oc(conn, self.cliente, self.cot, self.orden, items,
                                        actor=f"asesor:{asesor}", medio_pago="EFECTIVO", entrega=entrega)
            self.assertEqual(pendiente["estado"], mr.PENDIENTE_ENTREGA)
            self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 0)
            confirmado = mr.confirmar_entrega_oc(conn, self.cliente, pendiente["entrega_id"], self.cot, 1, entrega)
            self.assertEqual(confirmado["estado"], "ACEPTADO")
            ped_id = confirmado["pedido_id"]
            repetido = mr.confirmar_entrega_oc(conn, self.cliente, pendiente["entrega_id"], self.cot, 1, entrega)
            self.assertEqual(repetido["motivo"], "ENTREGA_YA_CONFIRMADA")
            for _ in range(2):
                estimacion = mr.registrar_estimacion_entrega(conn, self.cliente, "PEDIDO", ped_id, cambio, cambio,
                                                            "Cambio de recepción", self.supervisor, "supervisor")
                self.assertTrue(estimacion["ok"])
            with patch.object(correo, "enviar", return_value="ENVIADO") as smtp:
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 2)
                confirmacion, reprogramacion = smtp.call_args_list
                self.assertTrue(confirmacion.kwargs["asunto"].startswith("Pedido confirmado"))
                self.assertIn(self.orden, confirmacion.kwargs["cuerpo"])
                self.assertIn(cambio, reprogramacion.kwargs["cuerpo"])
                self.assertTrue(reprogramacion.args[2].startswith(b"%PDF"))
        self.assertEqual([f["evento"] for f in self.sql("SELECT evento FROM envios_correo ORDER BY id")],
                         ["CONFIRMADO", "FECHA"])

    def test_reintenta_fallo_confirmado_y_omite_correos_de_contacto_cambiados(self):
        correo = self.app.extensions["correo_cotizaciones"]
        correo.habilitado = True
        with closing(conectar(self.db)) as conn, patch.dict("os.environ", {"COTIZACIONES_CORREO_HABILITADO": "true"}):
            conn.execute("UPDATE clientes SET correo_contacto='anterior@segcal-demo.pe' WHERE id=?", (self.cliente,))
            anterior = mr.crear_cotizacion(conn, self.cliente, [{"sku": self.SKU, "cantidad": 2}])
            conn.execute("UPDATE clientes SET correo_contacto='nuevo@segcal-demo.pe' WHERE id=?", (self.cliente,))
            nueva = mr.crear_cotizacion(conn, self.cliente, [{"sku": self.SKU, "cantidad": 3}])
            with patch.object(correo, "enviar", side_effect=["NO_ENVIADO", "SIN_CONFIRMACION"]) as smtp:
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 2)
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 0)
                conn.execute("UPDATE envios_correo SET proximo_intento='2000-01-01' WHERE cotizacion_id=?",
                             (nueva["cotizacion_id"],))
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 1)
                self.assertEqual(correo_cotizaciones.procesar_pendientes(conn, correo), 0)
                self.assertEqual([llamada.args[0] for llamada in smtp.call_args_list], ["nuevo@segcal-demo.pe"] * 2)
            estados = {f["cotizacion_id"]: f["estado"] for f in self.sql("SELECT cotizacion_id,estado FROM envios_correo")}
            self.assertEqual(estados, {anterior["cotizacion_id"]: "OMITIDO", nueva["cotizacion_id"]: "SIN_CONFIRMACION"})

    def test_logistica_guarda_dos_guias_y_mantiene_despacho_completo_ante_reintento(self):
        def despacho(guia, saldo, fecha):
            return {"id_evento": f"despacho-{guia}-ventas", "tipo": "pedido_despachado",
                    "contenido": {"id_orden": self.orden, "id_guia": guia, "fecha_traslado": fecha,
                                  "completo": not saldo, "saldo_pendiente": [
                                      {"id_producto": self.SKU, "descripcion": "Guante", "saldo": saldo}
                                  ] if saldo else []}}

        primera = despacho("GR-0001", 2, "2026-12-01")
        ultima = despacho("GR-0002", 0, "2026-12-02")
        recibidos = [primera]
        confirmados = []

        def transporte(metodo, ruta, datos):
            if metodo == "GET":
                self.assertIn(f"id_orden={self.orden}", ruta)
                return recibidos
            confirmados.append(ruta)
            return {"estado": "procesado"}

        cliente_logistica = logistica_directa.ClienteLogistica(url="http://logistica.test", transporte=transporte)
        agentes = self.app.extensions["integraciones"]
        agentes.logistica_directa = cliente_logistica
        agentes.fallback = False
        with closing(conectar(self.db)) as conn:
            pedido = self._pedido(conn, self.cot, "EFECTIVO")
            pedido_id = pedido["pedido_id"]
            stock_antes = [tuple(r) for r in conn.execute("SELECT fisico,separado FROM stock ORDER BY producto_id")]
        self.login("cliente1@demo.pe")
        vista = f"/cliente/pedidos/{pedido_id}"
        parcial = self.c.get(vista).get_data(as_text=True)
        self.assertIn("GR-0001", parcial)
        self.assertIn("Despacho parcial", parcial)
        self.assertIn("Guante · 2", parcial)
        recibidos[:] = [primera, ultima]
        completo = self.c.get(vista).get_data(as_text=True)
        self.assertIn("Guías de remisión (2)", completo)
        self.assertIn("GR-0002", completo)
        self.assertIn("Despacho completo", completo)
        self.assertIn("/eventos/salida/despacho-GR-0002-ventas/confirmar?destino=ventas", confirmados)
        recibidos[:] = [primera]
        self.assertIn("Despachado", self.c.get(vista).get_data(as_text=True))
        recibidos.clear()
        self.assertIn("Guías de remisión (2)", self.c.get(vista).get_data(as_text=True))
        self.assertEqual(len(self.sql("SELECT id FROM pedidos")), 1)
        self.assertIsNone(self.sql("SELECT fecha_entrega_real FROM pedidos")[0]["fecha_entrega_real"])
        self.assertEqual([tuple(r) for r in self.sql("SELECT fisico,separado FROM stock ORDER BY producto_id")], stock_antes)

    def test_finanzas_conserva_plazo_y_referencia_de_credito_tras_descuento(self):
        with closing(conectar(self.db)) as conn:
            solicitud = mr.solicitar_credito(conn, self.cliente, self.cot, 30)
            aprobacion = mr.resolver_escalamiento(
                conn, solicitud["escalamiento_id"], self.supervisor, "APROBAR", params={"dias": 30})
            cot_credito = aprobacion["nueva_cotizacion_id"]
            descuento = mr.solicitar_descuento(conn, self.cliente, cot_credito, 2)
            vigente = mr.resolver_escalamiento(
                conn, descuento["escalamiento_id"], self.supervisor, "APROBAR", params={"pct": 2})
            pedido = self._pedido(conn, vigente["nueva_cotizacion_id"], "CREDITO_30")
        with patch.dict("os.environ", {"SIE_FINANZAS_TOKEN": "comercial-finanzas-prueba"}):
            ruta = f"/api/finanzas/pedidos/{self.orden}"
            self.assertEqual(self.c.get(ruta).status_code, 401)
            respuesta = self.c.get(ruta, headers={"Authorization": "Bearer comercial-finanzas-prueba"})
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual((datos["medio_pago"], datos["dias_credito"], datos["credito"]["dias"]), ("CREDITO_30", 30, 30))
        self.assertEqual(datos["credito"]["aprobacion_comercial"]["referencia"], f"ESC-{solicitud['escalamiento_id']:04d}")
        self.assertEqual(datos["trazabilidad"]["pedido_comercial"], pedido["codigo"])
        with closing(conectar(self.db)) as conn:
            conn.execute("UPDATE clientes SET ruc=?,empresa=? WHERE id=?",
                         ("20000000999", "Nueva razón social", self.cliente))
        with patch.dict("os.environ", {"SIE_FINANZAS_TOKEN": "solo-prueba"}):
            estable = self.c.get(f"/api/finanzas/pedidos/{self.orden}",
                                 headers={"Authorization": "Bearer solo-prueba"}).get_json()
        self.assertEqual(estable["cliente_ruc"], datos["cliente_ruc"])
        self.assertEqual(estable["cliente"], datos["cliente"])
        self.assertEqual(estable["trazabilidad"], datos["trazabilidad"])
