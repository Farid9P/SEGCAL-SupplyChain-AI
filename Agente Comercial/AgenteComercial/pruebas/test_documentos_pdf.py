"""Pruebas de carga privada y generación local de documentos PDF comerciales."""
from io import BytesIO
import json
from pathlib import Path

from pypdf import PdfReader
from reportlab.pdfgen import canvas

from app import documentos_pdf
from app.db import conectar, inicializar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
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

