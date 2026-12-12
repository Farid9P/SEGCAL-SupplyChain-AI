"""Pruebas del paso 3 (cara del cliente). Ejecutar:  python -m unittest pruebas.test_cliente -v
Base temporal con datos SINTÉTICOS; sin internet."""
import re
from datetime import datetime, timedelta

from app import motor_reglas as mr
from app.db import conectar
from app.seed import TRABAJADOR_EMAIL
from pruebas.test_web import PW, Web


class Cliente(Web):
    def setUp(self):
        super().setUp()
        con = conectar(self.db)
        self.cli1 = con.execute("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'").fetchone()["id"]
        self.cli2 = con.execute("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente2@demo.pe'").fetchone()["id"]
        self.trab = con.execute("SELECT id FROM usuarios WHERE email=?", (TRABAJADOR_EMAIL,)).fetchone()["id"]
        con.close()
        self.c2 = self.app.test_client()

    def motor(self, fn, *args, **kw):
        con = conectar(self.db)
        try:
            return fn(con, *args, **kw)
        finally:
            con.close()

    def cotizar(self, items, cliente=None):
        return self.motor(mr.crear_cotizacion, cliente or self.cli1, items)

    def oc(self, cot, ref, cliente=None):
        items = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]} for l in cot["lineas"]]
        return self.motor(mr.registrar_oc, cliente or self.cli1, cot["cotizacion_id"], ref, items,
                          medio_pago="EFECTIVO")

    def html(self, ruta, c=None):
        return (c or self.c).get(ruta).get_data(as_text=True)

    def productos(self, html):
        return re.findall(r'<article class="producto-card">', html)

    def filas(self, html):
        return re.findall(r'data-sku="([^"]+)"', html)

    def stock(self, sku):
        f = self.sql("SELECT s.fisico, s.separado FROM stock s JOIN productos p ON p.id=s.producto_id WHERE p.sku=?", sku)[0]
        return f["fisico"], f["separado"]

    def post_alt(self, ped_id, decision, c=None, token=True):
        c = c or self.c
        datos = {"decision": decision}
        if token:
            datos["csrf_token"] = self.token(c, "/cliente")
        return c.post(f"/cliente/pedidos/{ped_id}/alternativa", data=datos)


class TestAccesoCliente(Cliente):
    RUTAS = ("/cliente", "/cliente/catalogo", "/cliente/cotizaciones", "/cliente/pedidos",
             "/cliente/cotizaciones/1", "/cliente/pedidos/1")

    def test_anonimo_es_redirigido_al_login(self):
        for r in self.RUTAS:
            resp = self.c.get(r)
            self.assertEqual(resp.status_code, 302, r)
            self.assertIn("/login", resp.headers["Location"])

    def test_el_trabajador_no_entra_a_las_pantallas_del_cliente(self):
        self.login(TRABAJADOR_EMAIL)
        for r in self.RUTAS:
            self.assertEqual(self.c.get(r).status_code, 403, r)

    def test_menu_visible_solo_para_el_cliente(self):
        self.assertNotIn('aria-label="Menú del cliente"', self.html("/login"))
        self.login("cliente1@demo.pe")
        h = self.html("/cliente")
        for texto in ("Catálogo", "Mis cotizaciones", "Mis pedidos"):
            self.assertIn(texto, h)


class TestEdicionCotizacion(Cliente):
    def setUp(self):
        super().setUp()
        self.login("cliente1@demo.pe")

    def test_editar_desde_detalle_crea_version_visible_y_puede_cambiar_linea(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        url = f"/cliente/cotizaciones/{cot['cotizacion_id']}"
        self.assertIn("Modificar esta cotización", self.html(url))
        r = self.c.post(f"{url}/editar", data={
            "csrf_token": self.token(self.c, url),
            "sku": ["LENTE-CLARO"], "cantidad": ["3"],
        }, follow_redirects=True)
        h = r.get_data(as_text=True)
        self.assertIn("COT-0001-v2", h)
        self.assertIn("LENTE-CLARO", h)
        self.assertIn("Versiones de COT-0001", h)
        self.assertIn("SUPERSEDIDA", self.sql("SELECT estado FROM cotizaciones WHERE id=?", cot["cotizacion_id"])[0]["estado"])

    def test_fila_sin_producto_se_omite_para_quitarlo(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        url = f"/cliente/cotizaciones/{cot['cotizacion_id']}"
        r = self.c.post(f"{url}/editar", data={
            "csrf_token": self.token(self.c, url),
            "sku": ["", "LENTE-CLARO"], "cantidad": ["2", "1"],
        }, follow_redirects=True)
        h = r.get_data(as_text=True)
        self.assertIn("LENTE-CLARO", h)
        cotizaciones = self.sql("SELECT id FROM cotizaciones WHERE numero='COT-0001' ORDER BY version DESC")
        actual = self.motor(mr.obtener_cotizacion, cotizaciones[0]["id"], self.cli1)
        self.assertEqual([linea["sku"] for linea in actual["lineas"]], ["LENTE-CLARO"])


class TestCatalogo(Cliente):
    def setUp(self):
        super().setUp()
        self.login("cliente1@demo.pe")

    def test_muestra_productos_sin_exponer_precio_ni_inventario(self):
        h = self.html("/cliente/catalogo")
        self.assertEqual(len(self.productos(h)), 26)
        self.assertIn("Casco de seguridad blanco", h)
        self.assertNotIn("Disponible hoy", h)
        self.assertNotIn("Agotado", h)
        self.assertNotIn("S/ 19.55", h)
        self.assertNotIn("data-sku=", h)

    def test_catalogo_no_incluye_costos_ni_precios_del_modo_demo(self):
        h = self.html("/cliente/catalogo")
        self.assertNotIn("costo", h.lower())
        self.assertNotIn("17.00", h)
        self.assertNotIn("19.55", h)

    def test_busqueda_y_categoria(self):
        # la búsqueda también mira la categoría ("Mangas y mandiles"), por eso aparecen las mangas
        self.assertEqual(len(self.productos(self.html("/cliente/catalogo?q=mandil"))), 4)
        self.assertEqual(len(self.productos(self.html("/cliente/catalogo?q=tpu"))), 2)
        self.assertEqual(len(self.productos(self.html("/cliente/catalogo?categoria=Calzado"))), 3)
        self.assertEqual(self.productos(self.html("/cliente/catalogo?q=bota&categoria=Guantes")), [])
        h = self.html("/cliente/catalogo?q=GKEV-L")
        self.assertEqual(len(self.productos(h)), 1)
        self.assertIn("Guante Kevlar", h)

    def test_sin_resultados_da_un_mensaje(self):
        h = self.html("/cliente/catalogo?q=zzzz")
        self.assertIn("No encontramos productos", h)
        self.assertEqual(self.productos(h), [])

    def test_entradas_hostiles_no_rompen_ni_inyectan(self):
        for q in ("'; DROP TABLE productos;--", "%", "_", "<script>alert(1)</script>", "\x00", "a" * 5000):
            r = self.c.get("/cliente/catalogo", query_string={"q": q, "categoria": q})
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("<script>alert(1)", r.get_data(as_text=True))
        self.assertEqual(len(self.productos(self.html("/cliente/catalogo"))), 26)

    def test_catalogo_no_publica_disponibilidad_de_stock(self):
        h = self.html("/cliente/catalogo?q=BOTA-PVC-41")
        self.assertEqual(len(self.productos(h)), 1)
        self.assertNotIn("Agotado", h)
        self.assertNotIn("disponible hoy", h.lower())

    def test_la_disponibilidad_baja_cuando_un_pedido_separa_stock(self):
        cot = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 2}])
        self.oc(cot, "OC-1")
        h = self.html("/cliente/catalogo")
        self.assertNotIn("Agotado", h)
        self.assertNotIn("Disponible hoy", h)


class TestMisCotizaciones(Cliente):
    def setUp(self):
        super().setUp()
        self.login("cliente1@demo.pe")

    def test_lista_vacia(self):
        self.assertIn("Aún no tienes cotizaciones", self.html("/cliente/cotizaciones"))

    def test_lista_y_detalle(self):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}, {"sku": "CASCO-B", "cantidad": 2}])
        lista = self.html("/cliente/cotizaciones")
        self.assertIn(cot["codigo"], lista)
        self.assertIn("Vigente", lista)
        det = self.html(f"/cliente/cotizaciones/{cot['cotizacion_id']}")
        self.assertIn("GNL18-T8", det)
        self.assertIn(f"S/ {cot['total']:,.2f}", det)
        self.assertIn("Contado", det)
        self.assertIn("sin IGV", det)
        self.assertIn("no reserva stock", det)
        self.assertNotIn("costo", det.lower())

    def test_filtros_estado_busqueda_y_ultima_version(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        nueva = self.motor(mr.editar_cotizacion, self.cli1, cot["cotizacion_id"],
                           [{"sku": "CASCO-B", "cantidad": 3}])
        otra = self.cotizar([{"sku": "CASCO-A", "cantidad": 1}])

        ultimas = self.html("/cliente/cotizaciones?versiones=ultima")
        self.assertIn(nueva["codigo"], ultimas)
        self.assertIn(otra["codigo"], ultimas)
        self.assertNotIn(cot["codigo"], ultimas)
        supersedida = self.html("/cliente/cotizaciones?estado=SUPERSEDIDA")
        self.assertIn(cot["codigo"], supersedida)
        filas_supersedidas = re.search(r"<tbody>(.*?)</tbody>", supersedida, re.S).group(1)
        self.assertNotIn(nueva["codigo"], filas_supersedidas)
        buscada = self.html("/cliente/cotizaciones?q=" + nueva["codigo"])
        self.assertIn(nueva["codigo"], buscada)
        self.assertNotIn(otra["codigo"], buscada)

    def test_filtros_de_cotizacion_no_revelan_otro_cliente(self):
        self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        ajena = self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        h = self.html("/cliente/cotizaciones?q=" + ajena["codigo"])
        self.assertIn("No hay cotizaciones que coincidan", h)
        self.assertIsNone(re.search(r"<tbody>(.*?)</tbody>", h, re.S))

    def test_dias_restantes_y_formato_de_fecha(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        det = self.html(f"/cliente/cotizaciones/{cot['cotizacion_id']}")
        self.assertRegex(det, r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}")
        self.assertIn("día(s) restante(s)", det)

    def test_una_cotizacion_vencida_se_muestra_como_vencida(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        pasado = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        con = conectar(self.db)
        con.execute("UPDATE cotizaciones SET vigente_hasta=? WHERE id=?", (pasado, cot["cotizacion_id"]))
        con.close()
        self.assertIn("Vencida", self.html("/cliente/cotizaciones"))
        self.assertIn("venció el", self.html(f"/cliente/cotizaciones/{cot['cotizacion_id']}"))

    def test_versiones_tras_un_descuento_aprobado(self):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        esc = self.motor(mr.solicitar_descuento, self.cli1, cot["cotizacion_id"], 8)["escalamiento_id"]
        v2 = self.motor(mr.resolver_escalamiento, esc, self.trab, "APROBAR", "cliente frecuente", {"pct": 5})["nueva_cotizacion_id"]
        d1 = self.html(f"/cliente/cotizaciones/{cot['cotizacion_id']}")
        self.assertIn("Reemplazada", d1)
        self.assertIn(f"/cliente/cotizaciones/{v2}", d1)
        d2 = self.html(f"/cliente/cotizaciones/{v2}")
        self.assertIn("Descuento aprobado", d2)
        self.assertIn("5.0 %", d2)
        self.assertIn("Versiones de", d2)
        self.assertEqual(d1.count("<li>"), 2)             # el listado de versiones quedó bien formado

    def test_credito_aprobado_se_muestra(self):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        esc = self.motor(mr.solicitar_credito, self.cli1, cot["cotizacion_id"], 15)["escalamiento_id"]
        v2 = self.motor(mr.resolver_escalamiento, esc, self.trab, "APROBAR", "", {"dias": 15})["nueva_cotizacion_id"]
        self.assertIn("Crédito a 15 días", self.html(f"/cliente/cotizaciones/{v2}"))

    def test_cotizacion_convertida_enlaza_al_pedido(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        ped = self.oc(cot, "OC-9")
        det = self.html(f"/cliente/cotizaciones/{cot['cotizacion_id']}")
        self.assertIn("ya generó un pedido", det)
        self.assertIn(ped["codigo"], det)
        self.assertIn("OC-9", det)
        self.assertIn(f"/cliente/pedidos/{ped['pedido_id']}", det)

    def test_un_cliente_no_ve_las_cotizaciones_de_otro(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        self.login("cliente2@demo.pe", c=self.c2)
        self.assertEqual(self.c2.get(f"/cliente/cotizaciones/{cot['cotizacion_id']}").status_code, 404)
        self.assertNotIn(cot["codigo"], self.html("/cliente/cotizaciones", self.c2))
        # misma respuesta que para un id inexistente: no se revela que existe
        self.assertEqual(self.c2.get("/cliente/cotizaciones/99999").status_code, 404)
        self.assertEqual(self.c.get("/cliente/cotizaciones/abc").status_code, 404)


class TestMisPedidos(Cliente):
    def setUp(self):
        super().setUp()
        self.login("cliente1@demo.pe")

    def faltante(self):
        cot = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 6}])
        return self.oc(cot, "OC-MANGAS")

    def proponer(self, r, nota="ofrecer lo disponible"):
        return self.motor(mr.resolver_escalamiento, r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", nota)

    def test_lista_vacia(self):
        self.assertIn("Aún no tienes pedidos", self.html("/cliente/pedidos"))

    def test_pedido_aceptado(self):
        ped = self.oc(self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}]), "OC-1")
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("Aceptado", h)
        self.assertIn("Pedido aceptado", h)
        self.assertIn("OC-1", h)
        self.assertNotIn("Sí, acepto", h)                  # sin botones cuando no hay propuesta

    def test_busqueda_y_filtros_por_pedido_oc_y_estado(self):
        cot_aceptada = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        aceptada = self.oc(cot_aceptada, "OC-FILTRO-A")
        pendiente = self.faltante()

        h_estado = self.html("/cliente/pedidos?estado=ACEPTADO")
        self.assertIn(aceptada["codigo"], h_estado)
        self.assertIn("OC-FILTRO-A", h_estado)
        filas_aceptadas = re.search(r"<tbody>(.*?)</tbody>", h_estado, re.S).group(1)
        self.assertNotIn(pendiente["codigo"], filas_aceptadas)

        h_oc = self.html("/cliente/pedidos?q=OC-FILTRO-A")
        self.assertIn(aceptada["codigo"], h_oc)
        filas_oc = re.search(r"<tbody>(.*?)</tbody>", h_oc, re.S).group(1)
        self.assertNotIn(pendiente["codigo"], filas_oc)
        h_ped = self.html(f"/cliente/pedidos?q={aceptada['codigo']}")
        self.assertIn("OC-FILTRO-A", h_ped)
        h_condicionado = self.html("/cliente/pedidos?estado=ALTERNATIVA_PENDIENTE")
        self.assertIn(pendiente["codigo"], h_condicionado)
        filas_condicionadas = re.search(r"<tbody>(.*?)</tbody>", h_condicionado, re.S).group(1)
        self.assertNotIn(aceptada["codigo"], filas_condicionadas)
        self.assertIn("Historial: aceptados, rechazados y cancelados", self.html("/cliente/pedidos"))

        anterior = mr.config.CANCELACION_OC_HABILITADA
        try:
            mr.config.CANCELACION_OC_HABILITADA = True
            self.motor(mr.cancelar_pedido, self.cli1, aceptada["pedido_id"])
        finally:
            mr.config.CANCELACION_OC_HABILITADA = anterior
        historial = self.html("/cliente/pedidos?estado=HISTORIAL")
        self.assertIn(aceptada["codigo"], historial)
        filas_historial = re.search(r"<tbody>(.*?)</tbody>", historial, re.S).group(1)
        self.assertNotIn(pendiente["codigo"], filas_historial)

    def test_historial_y_busqueda_siguen_limitados_a_la_cuenta(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}], cliente=self.cli2)
        pedido = self.oc(cot, "OC-OTRA-CUENTA", cliente=self.cli2)
        h = self.html("/cliente/pedidos?q=OC-OTRA-CUENTA")
        self.assertIn("Aún no tienes pedidos", h)
        self.assertIsNone(re.search(r"<tbody>(.*?)</tbody>", h, re.S))

    def test_pedido_con_faltante_no_promete_nada(self):
        ped = self.faltante()
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("No hay stock suficiente", h)
        self.assertIn("Todavía no hay unidades separadas ni fecha comprometida", h)
        self.assertNotIn("Sí, acepto", h)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_propuesta_muestra_botones_sin_exponer_existencias(self):
        ped = self.faltante()
        self.proponer(ped)
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("Sí, acepto", h)
        self.assertIn("No hay una fecha comprometida", h)
        self.assertNotIn("Disponible hoy", h)
        self.assertIn("Responder", self.html("/cliente/pedidos"))
        inicio = self.html("/cliente")
        self.assertIn("Tienes una propuesta por responder", inicio)

    def test_aceptar_la_entrega_parcial_separa_lo_disponible(self):
        ped = self.faltante()
        self.proponer(ped)
        r = self.post_alt(ped["pedido_id"], "aceptar")
        self.assertEqual(r.status_code, 302)
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("Entrega parcial aceptada", h)
        self.assertIn("fecha confirmada", h)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 2))
        self.assertNotIn("Tienes una propuesta por responder", self.html("/cliente"))

    def test_rechazar_propone_otra_alternativa_sin_cancelar(self):
        ped = self.faltante()
        self.proponer(ped)
        self.post_alt(ped["pedido_id"], "rechazar")
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("¿Quieres revisar otra alternativa?", h)
        self.assertIn("Mantener mi OC y esperar", h)
        self.assertNotIn("pedido está cancelado", h)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_cancelacion_en_web_requiere_activacion_y_libera_stock(self):
        ped = self.oc(self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}]), "OC-CANCEL-WEB")
        anterior = mr.config.CANCELACION_OC_HABILITADA
        try:
            mr.config.CANCELACION_OC_HABILITADA = True
            h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
            self.assertIn("Cancelar orden de compra", h)
            self.post_alt(ped["pedido_id"], "cancelar")
            self.assertIn("cancelado", self.html(f"/cliente/pedidos/{ped['pedido_id']}"))
            self.assertEqual(self.stock("GNL26-T8"), (20, 0))
        finally:
            mr.config.CANCELACION_OC_HABILITADA = anterior

    def test_responder_dos_veces_no_duplica_la_separacion(self):
        ped = self.faltante()
        self.proponer(ped)
        self.post_alt(ped["pedido_id"], "aceptar")
        r = self.c.get(self.post_alt(ped["pedido_id"], "aceptar").headers["Location"])
        self.assertIn("ya no está disponible", r.get_data(as_text=True))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 2))

    def test_no_se_puede_responder_sin_propuesta(self):
        ped = self.faltante()                               # aún solo ALTERNATIVA_PENDIENTE
        r = self.c.get(self.post_alt(ped["pedido_id"], "aceptar").headers["Location"])
        self.assertIn("ya no está disponible", r.get_data(as_text=True))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_post_sin_csrf_o_con_decision_invalida(self):
        ped = self.faltante()
        self.proponer(ped)
        self.assertEqual(self.post_alt(ped["pedido_id"], "aceptar", token=False).status_code, 400)
        self.assertEqual(self.post_alt(ped["pedido_id"], "quizas").status_code, 400)
        self.assertEqual(self.post_alt(ped["pedido_id"], "").status_code, 400)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_otro_cliente_no_puede_ver_ni_responder_el_pedido(self):
        ped = self.faltante()
        self.proponer(ped)
        self.login("cliente2@demo.pe", c=self.c2)
        self.assertEqual(self.c2.get(f"/cliente/pedidos/{ped['pedido_id']}").status_code, 404)
        self.assertEqual(self.post_alt(ped["pedido_id"], "aceptar", c=self.c2).status_code, 404)
        self.assertEqual(self.post_alt(ped["pedido_id"], "rechazar", c=self.c2).status_code, 404)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))
        self.assertIn("Aún no tienes pedidos", self.html("/cliente/pedidos", self.c2))
        # el pedido sigue intacto para su dueño
        self.assertIn("Sí, acepto", self.html(f"/cliente/pedidos/{ped['pedido_id']}"))

    def test_el_trabajador_no_puede_responder_por_el_cliente(self):
        ped = self.faltante()
        self.proponer(ped)
        t = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=t)
        r = t.post(f"/cliente/pedidos/{ped['pedido_id']}/alternativa",
                   data={"decision": "aceptar", "csrf_token": self.token(t, "/trabajador")})
        self.assertEqual(r.status_code, 403)

    def test_el_motivo_escrito_por_un_trabajador_se_escapa(self):
        ped = self.faltante()
        self.motor(mr.resolver_escalamiento, ped["escalamiento_id"], self.trab, "RECHAZAR", "<script>alert(1)</script>")
        h = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertNotIn("<script>alert(1)", h)
        self.assertIn("&lt;script&gt;", h)
        self.assertIn("rechazado", h)

    def test_inicio_cuenta_solo_lo_propio(self):
        self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        h = self.html("/cliente")
        self.assertIn("<strong>1</strong><span>cotizaciones en total</span>", h)
        self.assertIn("<strong>1</strong><span>cotizaciones vigentes</span>", h)


class TestNotificaciones(Cliente):
    def setUp(self):
        super().setUp()
        self.login("cliente1@demo.pe")

    def test_campana_muestra_conteo_y_notificacion_abre_solo_su_cotizacion(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        h = self.html("/cliente")
        self.assertIn('aria-label="Notificaciones, 1 sin leer"', h)
        lista = self.html("/cliente/notificaciones")
        self.assertIn("Cotización lista", lista)
        self.assertIn(cot["codigo"], lista)
        notif_id = self.sql("SELECT id FROM notificaciones WHERE cliente_id=?", self.cli1)[0]["id"]
        r = self.c.post(f"/cliente/notificaciones/{notif_id}/abrir",
                        data={"csrf_token": self.token(self.c, "/cliente")})
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"/cliente/cotizaciones/{cot['cotizacion_id']}", r.headers["Location"])
        self.assertEqual(self.sql("SELECT leida FROM notificaciones WHERE id=?", notif_id)[0]["leida"], 1)

    def test_notificaciones_no_filtran_ni_abren_registros_de_otro_cliente(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}], cliente=self.cli1)
        notif_id = self.sql("SELECT id FROM notificaciones WHERE cliente_id=?", self.cli1)[0]["id"]
        self.login("cliente2@demo.pe", c=self.c2)
        self.assertIn("Aún no tienes notificaciones", self.html("/cliente/notificaciones", self.c2))
        r = self.c2.post(f"/cliente/notificaciones/{notif_id}/abrir",
                         data={"csrf_token": self.token(self.c2, "/cliente")})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.sql("SELECT leida FROM notificaciones WHERE id=?", notif_id)[0]["leida"], 0)

    def test_marcar_todas_como_leidas_actualiza_el_contador(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        r = self.c.post("/cliente/notificaciones/marcar-leidas",
                        data={"csrf_token": self.token(self.c, "/cliente")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones WHERE cliente_id=? AND leida=0", self.cli1)[0]["n"], 0)
        self.assertNotIn("sin leer", self.html("/cliente"))


if __name__ == "__main__":
    import unittest
    unittest.main()
