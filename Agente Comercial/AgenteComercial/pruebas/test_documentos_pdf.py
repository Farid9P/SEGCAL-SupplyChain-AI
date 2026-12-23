"""Pruebas de carga privada y generación local de documentos PDF comerciales."""
from io import BytesIO
import json
from pathlib import Path

from unittest.mock import patch

from pypdf import PdfReader
from reportlab.pdfgen import canvas

from app import config, documentos_pdf
from app.db import conectar, inicializar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from app import motor_reglas as mr
from pruebas.test_cliente import Cliente


def pdf_texto(*lineas):
    salida = BytesIO()
    lienzo = canvas.Canvas(salida)
    for indice, linea in enumerate(lineas):
        lienzo.drawString(40, 790 - indice * 18, linea)
    lienzo.save()
    return salida.getvalue()


class TestDocumentosPDF(Cliente):
    def _crear_pedido(self):
        cotizacion = self.cotizar([{"sku": "GNL26-T8", "cantidad": 1}])
        self.assertTrue(cotizacion["ok"], cotizacion)
        pedido = self.oc(cotizacion, "OC-PDF-2026-01")
        self.assertTrue(pedido["ok"], pedido)
        return cotizacion, pedido

    def _subir(self, cliente, url, tipo="OC_CLIENTE", nombre="orden-cliente.pdf", contenido=None):
        contenido = contenido or pdf_texto(
            "ORDEN DE COMPRA DEL CLIENTE",
            "Referencia: OC-EXT-2026-91",
            "GNL26-T8 x 5",
        )
        return cliente.post(url, data={
            "csrf_token": self.token(cliente, url.split("/documentos")[0] or "/cliente"),
            "tipo_documento": tipo,
            "documento_pdf": (BytesIO(contenido), nombre),
        }, content_type="multipart/form-data")

    def _adjunto(self, cliente_id=None):
        cliente_id = cliente_id or self.cli1
        con = conectar(self.db)
        try:
            return dict(con.execute(
                "SELECT * FROM documentos_pdf WHERE cliente_id=? ORDER BY id DESC LIMIT 1", (cliente_id,)
            ).fetchone())
        finally:
            con.close()

    def test_subida_local_lee_resumen_y_no_guarda_el_texto_completo(self):
        self.login("cliente1@demo.pe")
        respuesta = self._subir(self.c, "/cliente/chat/documentos")
        self.assertEqual(respuesta.status_code, 302)

        adjunto = self._adjunto()
        resumen = json.loads(adjunto["resumen"])
        self.assertEqual(adjunto["tipo"], "OC_CLIENTE")
        self.assertEqual(resumen["tipo_detectado"], "OC_CLIENTE")
        self.assertIn("OC-EXT-2026-91", resumen["referencias"])
        self.assertEqual(resumen["lineas"][0]["sku"], "GNL26-T8")
        self.assertEqual(resumen["lineas"][0]["cantidad"], 5)
        self.assertNotIn("ORDEN DE COMPRA DEL CLIENTE", adjunto["resumen"])
        ruta = Path(self.app.config["DOCUMENTOS_PDF_DIR"]) / adjunto["clave_archivo"]
        self.assertTrue(ruta.is_file())
        self.assertNotIn("static", ruta.parts)
        pagina = self.c.get("/cliente/chat").get_data(as_text=True)
        self.assertIn("orden-cliente.pdf", pagina)
        self.assertIn("no crea ni confirma una cotización o pedido", pagina)
        self.assertIn('class="chat-plegable pdf-plegable"', pagina)
        self.assertIn('class="chat-plegable chat-opciones"', pagina)

    def test_migra_adjuntos_anteriores_a_la_nomenclatura_oc(self):
        self.login("cliente1@demo.pe")
        self._subir(self.c, "/cliente/chat/documentos")
        con = conectar(self.db)
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("BEGIN IMMEDIATE")
            con.execute("DROP INDEX IF EXISTS idx_documentos_pdf_cliente_fecha")
            con.execute("ALTER TABLE documentos_pdf RENAME TO documentos_pdf_nuevo")
            con.execute("""CREATE TABLE documentos_pdf (
                id INTEGER PRIMARY KEY,
                cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
                tipo TEXT NOT NULL CHECK (tipo IN ('OT_CLIENTE','COTIZACION')),
                nombre_original TEXT NOT NULL, clave_archivo TEXT NOT NULL UNIQUE,
                tamano INTEGER NOT NULL CHECK (tamano > 0), sha256 TEXT NOT NULL,
                resumen TEXT NOT NULL DEFAULT '{}',
                cotizacion_id INTEGER REFERENCES cotizaciones(id) ON DELETE SET NULL,
                pedido_id INTEGER REFERENCES pedidos(id) ON DELETE SET NULL,
                subido_por_rol TEXT NOT NULL CHECK (subido_por_rol IN ('visitante','cliente','asesor','supervisor')),
                usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL, creado TEXT NOT NULL)""")
            con.execute("""INSERT INTO documentos_pdf
                SELECT id,cliente_id,CASE tipo WHEN 'OC_CLIENTE' THEN 'OT_CLIENTE' ELSE tipo END,
                       nombre_original,clave_archivo,tamano,sha256,replace(resumen,'OC_CLIENTE','OT_CLIENTE'),
                       cotizacion_id,pedido_id,subido_por_rol,usuario_id,creado FROM documentos_pdf_nuevo""")
            con.execute("DROP TABLE documentos_pdf_nuevo")
            con.execute("CREATE INDEX idx_documentos_pdf_cliente_fecha ON documentos_pdf(cliente_id,creado DESC,id DESC)")
            con.execute("COMMIT")
            con.execute("PRAGMA foreign_keys=ON")
            inicializar(con)
            fila = con.execute("SELECT tipo,resumen FROM documentos_pdf ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(fila["tipo"], "OC_CLIENTE")
            self.assertEqual(json.loads(fila["resumen"])["tipo"], "OC_CLIENTE")
        finally:
            con.close()

    def test_archivo_invalido_y_extension_falsa_no_se_guardan(self):
        self.login("cliente1@demo.pe")
        respuesta = self._subir(self.c, "/cliente/chat/documentos", nombre="orden.txt",
                                contenido=pdf_texto("OC DEL CLIENTE"))
        self.assertEqual(respuesta.status_code, 302)
        respuesta = self._subir(self.c, "/cliente/chat/documentos", contenido=b"no es PDF")
        self.assertEqual(respuesta.status_code, 302)
        salida = BytesIO()
        lienzo = canvas.Canvas(salida)
        lienzo.showPage()
        lienzo.save()
        respuesta = self._subir(self.c, "/cliente/chat/documentos", contenido=salida.getvalue())
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM documentos_pdf")[0]["n"], 0)

    def test_cliente_descarga_cotizacion_pedido_y_oc_segcal(self):
        cotizacion, pedido = self._crear_pedido()
        self.login("cliente1@demo.pe")
        rutas = (
            (f"/documentos/cotizaciones/{cotizacion['cotizacion_id']}.pdf", "COTIZACIÓN SEGCAL"),
            (f"/documentos/pedidos/{pedido['pedido_id']}.pdf", "PEDIDO SEGCAL"),
            (f"/documentos/ocs-segcal/{pedido['pedido_id']}.pdf", "ORDEN DE COMPRA SEGCAL"),
        )
        for ruta, titulo in rutas:
            with self.subTest(ruta=ruta):
                respuesta = self.c.get(ruta)
                self.assertEqual(respuesta.status_code, 200)
                self.assertEqual(respuesta.mimetype, "application/pdf")
                self.assertTrue(respuesta.data.startswith(b"%PDF-"))
                self.assertIn(titulo, " ".join(PdfReader(BytesIO(respuesta.data)).pages[0].extract_text().split()))
                self.assertIn("no-store", respuesta.headers.get("Cache-Control", ""))

    def test_cliente_no_descarga_documentos_de_otra_cuenta(self):
        cotizacion = self.cotizar([{"sku": "GNL26-T8", "cantidad": 1}])
        self.login("cliente1@demo.pe")
        self._subir(self.c, "/cliente/chat/documentos")
        adjunto_id = self._adjunto()["id"]
        otro_cliente = self.app.test_client()
        self.login("cliente2@demo.pe", c=otro_cliente)
        for ruta in (f"/documentos/cotizaciones/{cotizacion['cotizacion_id']}.pdf",
                     f"/documentos/adjuntos/{adjunto_id}.pdf"):
            with self.subTest(ruta=ruta):
                self.assertEqual(otro_cliente.get(ruta).status_code, 404)

    def test_asesor_y_supervisor_pueden_subir_y_descargar_documentos(self):
        cotizacion, pedido = self._crear_pedido()
        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        respuesta = self._subir(asesor, f"/copiloto/clientes/{self.cli1}/documentos", tipo="COTIZACION",
                                nombre="cotizacion-referencia.pdf",
                                contenido=pdf_texto("COTIZACION COT-0001-v1", "GNL26-T8 x 1"))
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self._adjunto()["subido_por_rol"], "asesor")
        self.assertIn("cotizacion-referencia.pdf",
                      asesor.get(f"/copiloto/clientes/{self.cli1}").get_data(as_text=True))

        supervisor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        respuesta = self._subir(supervisor, f"/trabajador/contactos/{self.cli1}/documentos",
                                nombre="oc-cliente.pdf")
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self._adjunto()["subido_por_rol"], "supervisor")
        for cliente in (asesor, supervisor):
            for ruta in (f"/documentos/cotizaciones/{cotizacion['cotizacion_id']}.pdf",
                         f"/documentos/pedidos/{pedido['pedido_id']}.pdf",
                         f"/documentos/ocs-segcal/{pedido['pedido_id']}.pdf"):
                with self.subTest(rol="asesor" if cliente is asesor else "supervisor", ruta=ruta):
                    self.assertEqual(cliente.get(ruta).status_code, 200)

    def test_visitante_puede_adjuntar_y_volver_a_descargar_en_su_sesion(self):
        contenido = pdf_texto("COTIZACION", "GNL26-T8 x 2")
        token = self.token(self.c, "/asistente")
        respuesta = self.c.post("/asistente", data={
            "csrf_token": token,
            "accion": "adjuntar_documento",
            "tipo_documento": "COTIZACION",
            "documento_pdf": (BytesIO(contenido), "referencia.pdf"),
        }, content_type="multipart/form-data")
        self.assertEqual(respuesta.status_code, 302)
        pagina = self.c.get("/asistente")
        self.assertIn("referencia.pdf", pagina.get_data(as_text=True))
        adjunto_id = self.sql("SELECT id FROM documentos_pdf ORDER BY id DESC LIMIT 1")[0]["id"]
        self.assertEqual(self.c.get(f"/documentos/adjuntos/{adjunto_id}.pdf").status_code, 200)
        otra_sesion = self.app.test_client()
        self.assertEqual(otra_sesion.get(f"/documentos/adjuntos/{adjunto_id}.pdf").status_code, 404)



class TestCotizacionDesdePDF(Cliente):
    """Cargar una cotización en PDF: se registra solo si los precios coinciden con el catálogo."""

    def _precio(self, sku):
        con = conectar(self.db)
        try:
            return con.execute("SELECT precio_lista FROM productos WHERE sku=?", (sku,)).fetchone()["precio_lista"]
        finally:
            con.close()

    def _subir_cotizacion(self, contenido, url="/cliente/chat/cotizacion-pdf", cliente=None, ruta_token="/cliente/chat",
                          nombre="cotizacion.pdf"):
        cliente = cliente or self.c
        return cliente.post(url, data={
            "csrf_token": self.token(cliente, ruta_token),
            "documento_pdf": (BytesIO(contenido), nombre),
        }, content_type="multipart/form-data")

    def _cantidad(self, tabla):
        con = conectar(self.db)
        try:
            return con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
        finally:
            con.close()

    def test_registra_si_el_precio_coincide_con_el_catalogo(self):
        self.login("cliente1@demo.pe")
        precio = self._precio("GNL26-T8")
        contenido = pdf_texto("COTIZACION", f"GNL26-T8 x 5   P.U. S/ {precio:.2f}")
        antes = self._cantidad("cotizaciones")
        self.assertEqual(self._subir_cotizacion(contenido).status_code, 302)
        self.assertEqual(self._cantidad("cotizaciones"), antes + 1)
        con = conectar(self.db)
        try:
            cot = con.execute("SELECT * FROM cotizaciones ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(cot["estado"], "VIGENTE")
            self.assertEqual(cot["cliente_id"], self.cli1)
            doc = con.execute("SELECT cotizacion_id FROM documentos_pdf ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(doc["cotizacion_id"], cot["id"])
        finally:
            con.close()
        pagina = self.c.get("/cliente/chat").get_data(as_text=True)
        self.assertIn("los precios coinciden con el catálogo", pagina)
        self.assertIn(f"{cot['numero']}-v1", pagina)

    def test_fila_de_tabla_con_cantidad_precio_e_importe(self):
        self.login("cliente1@demo.pe")
        precio = self._precio("GNL26-T8")
        contenido = pdf_texto("COTIZACION", f"GNL26-T8 Guante 5 {precio:.2f} {5 * precio:.2f}")
        self._subir_cotizacion(contenido)
        self.assertEqual(self._cantidad("cotizaciones"), 1)

    def test_rechaza_si_el_precio_no_coincide_y_no_crea_nada(self):
        self.login("cliente1@demo.pe")
        precio = self._precio("GNL26-T8")
        contenido = pdf_texto("COTIZACION", f"GNL26-T8 x 5   P.U. S/ {precio - 1:.2f}")
        self._subir_cotizacion(contenido)
        self.assertEqual(self._cantidad("cotizaciones"), 0)
        pagina = self.c.get("/cliente/chat").get_data(as_text=True)
        self.assertIn("los precios no coinciden con el catálogo", pagina)
        self.assertIn("GNL26-T8: precio distinto", pagina)
        # el PDF queda como evidencia
        self.assertEqual(self._cantidad("documentos_pdf"), 1)

    def test_sin_precio_o_sin_cantidad_no_se_registra(self):
        self.login("cliente1@demo.pe")
        self._subir_cotizacion(pdf_texto("COTIZACION", "GNL26-T8 x 5"))
        self.assertEqual(self._cantidad("cotizaciones"), 0)
        self.assertIn("no pude leer la cantidad o el precio unitario", self.c.get("/cliente/chat").get_data(as_text=True))

    def test_pdf_sin_productos_del_catalogo(self):
        self.login("cliente1@demo.pe")
        self._subir_cotizacion(pdf_texto("COTIZACION", "Servicio de consultoria 1 x 100.00"))
        self.assertEqual(self._cantidad("cotizaciones"), 0)
        self.assertIn("no encontré productos del catálogo", self.c.get("/cliente/chat").get_data(as_text=True))

    def test_no_duplica_una_cotizacion_que_ya_existe(self):
        self.login("cliente1@demo.pe")
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        precio = self._precio("GNL26-T8")
        contenido = pdf_texto("COTIZACION " + cot["codigo"], f"GNL26-T8 x 2 P.U. S/ {precio:.2f}")
        self._subir_cotizacion(contenido)
        self.assertEqual(self._cantidad("cotizaciones"), 1)
        self.assertIn("ya existe en esta cuenta", self.c.get("/cliente/chat").get_data(as_text=True))

    def test_cotizacion_registrada_se_puede_convertir_en_pedido(self):
        self.login("cliente1@demo.pe")
        precio = self._precio("GNL26-T8")
        self._subir_cotizacion(pdf_texto("COTIZACION", f"GNL26-T8 x 3   P.U. S/ {precio:.2f}"))
        con = conectar(self.db)
        try:
            cot = con.execute("SELECT id FROM cotizaciones ORDER BY id DESC LIMIT 1").fetchone()["id"]
            resumen = mr._resumen_cotizacion(con, cot)
        finally:
            con.close()
        pedido = self.oc(resumen, "OC-DESDE-PDF-1")
        self.assertTrue(pedido["ok"], pedido)

    def test_el_asesor_la_registra_en_la_cuenta_del_cliente(self):
        self.login(ASESOR_EMAIL)
        precio = self._precio("GNL26-T8")
        contenido = pdf_texto("COTIZACION", f"GNL26-T8 x 4   P.U. S/ {precio:.2f}")
        url = f"/copiloto/clientes/{self.cli1}/cotizacion-pdf"
        self._subir_cotizacion(contenido, url=url, ruta_token=f"/copiloto/clientes/{self.cli1}")
        con = conectar(self.db)
        try:
            cot = con.execute("SELECT cliente_id,estado FROM cotizaciones ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            con.close()
        self.assertEqual(cot["cliente_id"], self.cli1)
        self.assertEqual(cot["estado"], "VIGENTE")

    def test_valores_raros_en_el_pdf_no_rompen(self):
        self.login("cliente1@demo.pe")
        for linea in ("GNL26-T8 x 5 P.U. S/ 1e30", "GNL26-T8 x 5 P.U. S/ 99999999999", "GNL26-T8 x 0 P.U. S/ 10.00"):
            self._subir_cotizacion(pdf_texto("COTIZACION", linea))
        self.assertEqual(self._cantidad("cotizaciones"), 0)

    def test_pdf_generado_por_el_sistema_se_reconoce_y_no_se_duplica(self):
        from app import generador_pdf
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 3}])
        con = conectar(self.db)
        try:
            cliente = dict(con.execute("SELECT * FROM clientes WHERE id=?", (self.cli1,)).fetchone())
        finally:
            con.close()
        pdf = generador_pdf.cotizacion_pdf(cot, cliente)
        self.login("cliente1@demo.pe")
        self._subir_cotizacion(pdf)                                   # misma cuenta: ya existe
        self.assertEqual(self._cantidad("cotizaciones"), 1)
        self.assertIn("ya existe en esta cuenta", self.c.get("/cliente/chat").get_data(as_text=True))
        self.login("cliente2@demo.pe", c=self.c2)                    # otra cuenta: la tabla se lee y se registra
        self._subir_cotizacion(pdf, cliente=self.c2)
        self.assertEqual(self._cantidad("cotizaciones"), 2)


class TestOCDesdePDF(Cliente):
    """OC en PDF: se valida con las mismas reglas que el formulario; cotización no vigente no pasa."""

    def setUp(self):
        super().setUp()
        modo_pc4 = patch.object(config, "CONFIRMAR_ENTREGA_OC", True)
        modo_pc4.start()
        self.addCleanup(modo_pc4.stop)
        self.login("cliente1@demo.pe")
        con = conectar(self.db)
        try:
            self.precio = con.execute("SELECT precio_lista FROM productos WHERE sku='GNL26-T8'").fetchone()["precio_lista"]
        finally:
            con.close()

    def _oc_pdf(self, cot=None, cantidad=5, precio=None, medio="Efectivo", sku="GNL26-T8"):
        precio = self.precio if precio is None else precio
        lineas = ["ORDEN DE COMPRA DEL CLIENTE", "OC cliente: 4500012345"]
        if cot:
            lineas.append(f"Cotizacion: {cot}")
        if medio:
            lineas.append(f"Medio de pago: {medio}")
        lineas.append(f"{sku} x {cantidad}   P.U. S/ {precio:.2f}")
        return pdf_texto(*lineas)

    def _subir(self, contenido, url="/cliente/chat/oc-pdf", cliente=None, ruta="/cliente/chat"):
        cliente = cliente or self.c
        return cliente.post(url, data={"csrf_token": self.token(cliente, ruta),
                                       "documento_pdf": (BytesIO(contenido), "oc.pdf")},
                            content_type="multipart/form-data")

    def _n(self, tabla):
        con = conectar(self.db)
        try:
            return con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
        finally:
            con.close()

    def _chat(self):
        return self.c.get("/cliente/chat").get_data(as_text=True)

    def test_oc_de_cotizacion_vigente_queda_pendiente_de_entrega_y_el_cliente_crea_el_pedido(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf())                    # sin código COT: se liga a la única vigente con esos productos
        self.assertEqual(self._n("pedidos"), 0)
        self.assertEqual(self._n("entregas_por_confirmar"), 1)
        self.assertIn("la OC coincide con la cotización " + cot["codigo"], self._chat())
        con = conectar(self.db)
        try:
            pendiente = dict(con.execute("SELECT * FROM entregas_por_confirmar").fetchone())
        finally:
            con.close()
        self.assertRegex(pendiente["oc_ref"], r"^\d{4}-\d{6}$")          # número asignado por el sistema
        r = self.c.post(f"/cliente/cotizaciones/{cot['cotizacion_id']}/entregas/{pendiente['id']}/confirmar", data={
            "csrf_token": self.token(self.c, "/cliente/pedidos"), "confirmar_entrega": "si",
            "revision": pendiente["revision"], "entrega_receptor": "Recepción", "entrega_direccion": "Almacén",
            "entrega_fecha": "2026-12-23", "entrega_ventana": "09:00 a 12:00"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._n("pedidos"), 1)

    def test_con_codigo_cot_en_el_pdf(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])     # dos vigentes iguales: el código decide
        self._subir(self._oc_pdf(cot=cot["codigo"]))
        self.assertEqual(self._n("entregas_por_confirmar"), 1)

    def test_sin_codigo_con_varias_vigentes_elige_la_que_coincide_en_cantidad_y_precio(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        buena = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 9}])
        self._subir(self._oc_pdf())
        self.assertEqual(self._n("entregas_por_confirmar"), 1)
        self.assertIn("coincide con la cotización " + buena["codigo"], self._chat())
        self.assertNotIn("idénticas", self._chat())

    def test_sin_codigo_con_varias_identicas_usa_la_mas_reciente_y_lo_avisa(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        ultima = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf())
        self.assertEqual(self._n("entregas_por_confirmar"), 1)
        self.assertIn("había 2 cotizaciones vigentes idénticas; la vinculé con la más reciente, " + ultima["codigo"],
                      self._chat())

    def test_sin_codigo_y_ninguna_coincide_con_varias_candidatas_pide_aclarar(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 9}])
        self._subir(self._oc_pdf())
        self.assertEqual(self._n("entregas_por_confirmar"), 0)
        self.assertIn("ninguna coincide en cantidad y precio", self._chat())

    def test_sin_cotizacion_vigente(self):
        self._subir(self._oc_pdf())
        self.assertIn("no hay una cotización vigente con esos productos", self._chat())
        self.assertEqual(self._n("entregas_por_confirmar") + self._n("pedidos"), 0)

    def test_con_flag_apagado_el_pedido_se_crea_de_inmediato(self):
        with patch.object(config, "CONFIRMAR_ENTREGA_OC", False):
            self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
            self._subir(self._oc_pdf())
        self.assertEqual(self._n("pedidos"), 1)
        self.assertIn("aceptado con la OC", self._chat())

    def test_precio_o_cantidad_distintos_escalan_y_no_crean_pedido(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf(cot=cot["codigo"], precio=self.precio - 3))
        chat = self._chat()
        self.assertIn("no coincide con la cotización", chat)
        self.assertIn("precio distinto", chat)
        self.assertEqual(self._n("pedidos") + self._n("entregas_por_confirmar"), 0)
        self.assertEqual(self._n("escalamientos"), 1)

    def test_oc_ligada_a_cotizacion_anterior_se_compara_con_la_vigente_y_escala(self):
        v1 = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        v2 = self.motor(mr.editar_cotizacion, self.cli1, v1["cotizacion_id"], [{"sku": "GNL26-T8", "cantidad": 8}])
        self.assertEqual(v2["version"], 2)
        self._subir(self._oc_pdf(cot=v1["codigo"], cantidad=5))        # OC con la cantidad de la v1, ya reemplazada
        chat = self._chat()
        self.assertIn(f"La cotización {v1['codigo']} ya no está vigente", chat)
        self.assertIn(f"versión vigente {v2['codigo']}", chat)
        self.assertIn("cantidad distinta", chat)
        self.assertEqual(self._n("pedidos") + self._n("entregas_por_confirmar"), 0)
        self.assertEqual(self._n("escalamientos"), 1)

    def test_oc_de_version_reemplazada_igual_a_la_vigente_se_rechaza(self):
        v1 = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self.motor(mr.editar_cotizacion, self.cli1, v1["cotizacion_id"], [{"sku": "GNL26-T8", "cantidad": 8}])
        self._subir(self._oc_pdf(cot=v1["codigo"], cantidad=8))
        self.assertIn("una versión reemplazada", self._chat())
        self.assertEqual(self._n("pedidos") + self._n("entregas_por_confirmar"), 0)

    def test_cotizacion_expirada_porque_se_confirmo_otra(self):
        vieja = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        nueva = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        with patch.object(config, "CONFIRMAR_ENTREGA_OC", False):
            pedido = self.oc(nueva, "OC-OTRA-1")
        self.assertTrue(pedido["ok"], pedido)
        self._subir(self._oc_pdf(cot=vieja["codigo"]))
        self.assertIn("expiró porque se confirmó otra", self._chat())

    def test_sin_medio_de_pago_no_se_registra(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf(medio=None))
        self.assertIn("no indica el medio de pago", self._chat())
        self.assertEqual(self._n("entregas_por_confirmar"), 0)

    def test_el_mismo_pdf_no_se_registra_dos_veces(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        contenido = self._oc_pdf()
        self._subir(contenido)
        self._subir(contenido)
        self.assertEqual(self._n("entregas_por_confirmar"), 1)
        self.assertIn("ya fue procesado antes como OC", self._chat())

    def test_flujo_completo_cotizacion_pdf_y_oc_pdf(self):
        # cotización cargada por PDF (precios correctos) -> OC en PDF -> pendiente de entrega
        self.c.post("/cliente/chat/cotizacion-pdf", data={
            "csrf_token": self.token(self.c, "/cliente/chat"),
            "documento_pdf": (BytesIO(pdf_texto("COTIZACION", f"GNL26-T8 x 5   P.U. S/ {self.precio:.2f}")), "c.pdf")},
            content_type="multipart/form-data")
        self.assertEqual(self._n("cotizaciones"), 1)
        self._subir(self._oc_pdf())
        self.assertEqual(self._n("entregas_por_confirmar"), 1)

    def test_el_asesor_valida_la_oc_en_la_cuenta_del_cliente(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        self._subir(self._oc_pdf(), url=f"/copiloto/clientes/{self.cli1}/oc-pdf", cliente=asesor,
                    ruta=f"/copiloto/clientes/{self.cli1}")
        self.assertEqual(self._n("entregas_por_confirmar"), 1)

    def test_valores_raros_no_rompen(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        for cantidad, precio in ((0, 10.0), (1_000_000_000, 10.0), (5, 1e12)):
            self._subir(self._oc_pdf(cantidad=cantidad, precio=precio))
        self.assertEqual(self._n("pedidos") + self._n("entregas_por_confirmar"), 0)

    # ---- el chat abre el formulario de OC con lo leído del PDF
    def _estado_chat(self):
        con = conectar(self.db)
        try:
            f = con.execute("SELECT estado,datos FROM chat_estado WHERE cliente_id=?", (self.cli1,)).fetchone()
            return f["estado"], json.loads(f["datos"])
        finally:
            con.close()

    def _enviar_form(self, **datos):
        return self.c.post("/cliente/chat", data={"csrf_token": self.token(self.c, "/cliente/chat"),
                                                  "accion": "oc_enviar", **datos}, follow_redirects=True)

    def test_el_chat_abre_el_formulario_de_oc_con_los_datos_del_pdf(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf())
        estado, datos = self._estado_chat()
        self.assertEqual(estado, "OC_FORM")
        self.assertEqual(datos["cot_id"], cot["cotizacion_id"])
        pagina = self._chat()
        self.assertIn("Abajo dejé el formulario de tu OC", pagina)
        self.assertIn("Leí tu OC en PDF y coincide con la cotización", pagina)
        self.assertIn("Medio de pago (según tu OC):", pagina)
        self.assertIn("Confirma los datos de entrega", pagina)
        self.assertIn("Confirmar entrega y generar pedido", pagina)
        self.assertNotIn('name="cant_0"', pagina)               # las líneas vienen del PDF: no se reescriben

    def test_completar_el_formulario_confirma_la_entrega_y_crea_el_pedido(self):
        self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf())
        sin_confirmar = self._enviar_form(entrega_receptor="Recepción", entrega_direccion="Almacén",
                                          entrega_fecha="2026-12-23", entrega_ventana="09:00 a 12:00")
        self.assertEqual(self._n("pedidos"), 0)                 # falta marcar la confirmación
        self.assertIn("Confirma la fecha, quién recibe", sin_confirmar.get_data(as_text=True))
        incompleto = self._enviar_form(confirmar_entrega="si", entrega_receptor="Recepción", entrega_direccion="Almacén")
        self.assertEqual(self._n("pedidos"), 0)
        self.assertIn("Confirma la fecha, quién recibe", incompleto.get_data(as_text=True))
        self._enviar_form(confirmar_entrega="si", entrega_receptor="Recepción", entrega_direccion="Almacén",
                          entrega_fecha="2026-12-23", entrega_ventana="09:00 a 12:00")
        self.assertEqual(self._n("pedidos"), 1)
        self.assertEqual(self._n("entregas_por_confirmar"), 1)  # la misma solicitud, ahora con pedido
        con = conectar(self.db)
        try:
            self.assertIsNotNone(con.execute("SELECT pedido_id FROM entregas_por_confirmar").fetchone()["pedido_id"])
            ped = con.execute("SELECT oc_ref,estado FROM pedidos").fetchone()
        finally:
            con.close()
        self.assertRegex(ped["oc_ref"], r"^\d{4}-\d{6}$")
        self.assertEqual(self._estado_chat()[0], "MENU")
        self.assertIn("Datos de entrega confirmados", self._chat())

    def test_cancelar_el_formulario_deja_la_confirmacion_pendiente_en_la_cotizacion(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf())
        self.c.post("/cliente/chat", data={"csrf_token": self.token(self.c, "/cliente/chat"), "accion": "cancelar"})
        self.assertEqual(self._estado_chat()[0], "MENU")
        self.assertEqual(self._n("pedidos"), 0)
        self.assertIn("Confirma los datos de entrega",
                      self.c.get(f"/cliente/cotizaciones/{cot['cotizacion_id']}").get_data(as_text=True))

    def test_oc_rechazada_no_abre_el_formulario(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self._subir(self._oc_pdf(cot=cot["codigo"], precio=self.precio - 3))
        self.assertNotEqual(self._estado_chat()[0], "OC_FORM")
