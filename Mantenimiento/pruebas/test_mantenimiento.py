from contextlib import closing
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image
from pypdf import PdfReader

from mantenimiento.base import ahora, conectar
from mantenimiento.web import crear_app


class Mantenimiento(TestCase):
    def setUp(self):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / "ensayo.sqlite3"
        self.app = crear_app(DB=self.ruta, ESTANTERIAS=True, DATOS_DEMO=True, TESTING=True)
        self.cliente = self.app.test_client()
        self.cliente.get("/asistente")
        self.hoy = ahora().date().isoformat()
        self.despues = (ahora().date() + timedelta(days=2)).isoformat()
        self.responsable = "Operador de prueba"

    def post(self, ruta, **datos):
        with self.cliente.session_transaction() as sesion:
            datos["csrf"] = sesion["csrf"]
        return self.cliente.post(ruta, data=datos)

    def html(self, ruta):
        respuesta = self.cliente.get(ruta)
        self.assertEqual(respuesta.status_code, 200, ruta)
        return respuesta.get_data(as_text=True)

    def operacion(self, accion, **datos):
        datos.setdefault("responsable", self.responsable)
        r = self.post("/operaciones/" + accion, **datos)
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True))
        return r.headers["Location"].rsplit("/", 1)[-1]

    def correctivo(self, averia):
        return self.operacion("correctivo", averia=averia, tarea="Revisar equipo",
                              programada=self.hoy, estimada=self.despues)

    def cerrar(self, orden):
        self.operacion("iniciar", orden=orden)
        self.operacion("cerrar", orden=orden, trabajo="Revisión registrada",
                       resultado="Validación del responsable", retorno=self.hoy)

    def test_vehiculo_correctivo_reprogramacion_y_retorno(self):
        ave = self.operacion("averia", activo="TR-01", descripcion="Avería ficticia", afecta="SI")
        self.assertIn("Fuera de servicio", self.html("/registros/TR-01"))
        orden = self.correctivo(ave)
        segunda = self.post("/operaciones/correctivo", averia=ave, programada=self.hoy, tarea="Duplicada",
                            responsable=self.responsable)
        self.assertEqual(segunda.status_code, 400)
        self.operacion("reprogramar", orden=orden, programada=self.hoy, estimada=self.despues,
                       motivo="Proveedor confirma horario")
        self.cerrar(orden)
        self.assertIn("Operativo", self.html("/registros/TR-01"))
        self.assertIn("Resuelta", self.html(f"/registros/{ave}"))
        self.assertIn("Liberación confirmada", self.html("/historial?activo=TR-01"))
        pdf = self.cliente.get(f"/registros/{orden}/pdf")
        contenido = "".join(p.extract_text() for p in PdfReader(BytesIO(pdf.data)).pages)
        self.assertIn("Orden de mantenimiento", contenido)
        self.assertIn(self.hoy, contenido)
        self.assertIn("Validación del responsable", contenido)

    def test_nivel_restringido_hasta_que_cierra_la_ultima_averia(self):
        averias = [self.operacion("averia", activo="EST-01", nivel="N1", descripcion=texto, afecta="SI")
                   for texto in ("Incidencia A", "Incidencia B")]
        self.assertIn("8 de 12 habilitadas", self.html("/registros/EST-01"))
        self.cerrar(self.correctivo(averias[0]))
        self.assertIn("8 de 12 habilitadas", self.html("/registros/EST-01"))
        self.cerrar(self.correctivo(averias[1]))
        self.assertIn("12 de 12 habilitadas", self.html("/registros/EST-01"))
        csv = self.cliente.get("/exportar/historial.csv?activo=EST-01").data.decode("utf-8-sig")
        self.assertIn("Posiciones habilitadas", csv)
        self.assertIn("Liberación confirmada", csv)

    def test_serie_alta_plan_preventivo_y_baja(self):
        codigo = self.operacion("alta", codigo="TR02", tipo="VEHICULO", nombre="Unidad de prueba",
                                identificacion="PE-DEMO", ubicacion="Almacén", modalidad="TERCERO")
        self.post("/asistente", texto="Descargar ficha TR02")
        self.assertIn("/registros/TR02/pdf", self.html("/asistente"))
        plan = self.operacion("plan", activo=codigo, tarea="Revisión de prueba", frecuencia="14", proxima=self.hoy)
        orden = self.operacion("preventivo", plan=plan, programada=self.hoy)
        self.cerrar(orden)
        proxima = (ahora().date() + timedelta(days=14)).isoformat()
        self.assertIn(proxima, self.html(f"/registros/{plan}"))
        self.operacion("baja", activo=codigo, motivo="Retiro de la unidad de prueba")
        self.assertNotIn(codigo, self.html("/activos"))
        self.assertIn(codigo, self.html("/activos?bajas=1"))
        self.assertIn("Retiro de la unidad de prueba", self.html(f"/registros/{codigo}"))
        r = self.post("/operaciones/averia", activo=codigo, descripcion="Posterior a la baja",
                      afecta="SI", responsable=self.responsable)
        self.assertEqual(r.status_code, 400)

    def test_chat_confirma_y_adjunta_sobre_el_mismo_registro(self):
        for texto in ("Reporta una avería en el vehículo TR-01", "Falla observada", "Sí", "Ana Operadora"):
            self.assertEqual(self.post("/asistente", texto=texto).status_code, 302)
        pagina = self.html("/asistente")
        self.assertIn("Revisa los datos", pagina)
        self.assertIn('value="confirmar"', pagina)
        with closing(conectar(self.ruta)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM averias").fetchone()[0], 0)
        self.post("/asistente", boton="confirmar")
        self.assertIn("Falla observada", self.html("/registros/AV-0001"))
        self.post("/asistente", texto="Adjunta un PDF a AV-0001")
        self.assertIn('name="desde_chat"', self.html("/asistente"))
        origen = self.cliente.get("/registros/AV-0001/pdf").data
        self.post("/registros/AV-0001/adjuntar", archivo=(BytesIO(origen), "evidencia.pdf"), desde_chat="1")
        self.assertIn("evidencia.pdf", self.html("/registros/AV-0001"))
        self.post("/asistente", texto="Descarga los adjuntos de AV-0001")
        self.assertIn("/adjuntos/1", self.html("/asistente"))
        adjunto = self.cliente.get("/adjuntos/1")
        self.assertEqual(adjunto.data, origen)
        self.assertIn("attachment", adjunto.headers["Content-Disposition"])
        self.post("/asistente", texto="Descargar ficha AV-0001")
        self.assertIn("/registros/AV-0001/pdf", self.html("/asistente"))
        self.post("/asistente", texto="Descargar historial TR-01")
        self.assertIn("/exportar/historial.csv?activo=TR-01", self.html("/asistente"))

    def test_archivos_validos_y_proteccion_de_formularios(self):
        imagen = BytesIO()
        Image.new("RGB", (20, 20), "#18442f").save(imagen, format="PNG")
        self.post("/registros/TR-01/adjuntar", archivo=(BytesIO(imagen.getvalue()), "foto.png"))
        self.post("/registros/TR-01/adjuntar", archivo=(BytesIO(b"archivo falso"), "falso.pdf"))
        self.assertIn("foto.png", self.html("/registros/TR-01"))
        self.assertEqual(self.cliente.get("/adjuntos/2").status_code, 404)
        self.assertEqual(self.cliente.post("/operaciones/baja", data={"activo": "TR-01"}).status_code, 400)
        self.assertEqual(self.cliente.get("/", headers={"Host": "equipo-remoto.example"}).status_code, 400)

    def test_ayuda_desde_el_encabezado_con_las_opciones_del_entorno(self):
        for ruta in ("/", "/activos", "/calendario", "/averias", "/historial", "/asistente"):
            with self.subTest(pantalla=ruta):
                self.assertIn('href="/ayuda" aria-label="Cómo usar el agente"', self.html(ruta))
        self.post("/asistente", texto="Reporta una avería en TR-01")
        guia = self.html("/ayuda")
        self.assertIn('<h1>Cómo usar el agente</h1>', guia)
        self.assertIn('title="Cómo usar el agente" aria-current="page"', guia)
        self.assertIn("Estanterías y niveles", guia)
        self.assertIn('href="/exportar/historial.csv"', guia)
        self.assertIn("Descripción de la avería", self.html("/asistente"))

        app = crear_app(DB=self.ruta, ESTANTERIAS=False, DATOS_DEMO=False, TESTING=True)
        guia = app.test_client().get("/ayuda").get_data(as_text=True)
        self.assertNotIn("Estanterías y niveles", guia)
        self.assertNotIn("TR-01", guia)

    def test_opcion_estanterias_oculta_tambien_documentos_y_reportes(self):
        app = crear_app(DB=self.ruta, ESTANTERIAS=False, DATOS_DEMO=True, TESTING=True)
        cliente = app.test_client()
        self.assertEqual(cliente.get("/registros/EST-01").status_code, 404)
        self.assertEqual(cliente.get("/registros/EST-01/pdf").status_code, 404)
        self.assertEqual(cliente.get("/operaciones/nivel").status_code, 404)
        self.assertNotIn(b"EST-01", cliente.get("/exportar/inventario.csv").data)
        self.assertIn("12 de 12 habilitadas", self.html("/registros/EST-01"))
