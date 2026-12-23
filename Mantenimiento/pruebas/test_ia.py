import json
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from mantenimiento.base import ahora, conectar
from mantenimiento.ia import Interprete, crear_interprete
from mantenimiento.web import crear_app


class ProveedorSimulado:
    def __init__(self, modo, intencion="averia", frase="Claro, vamos paso a paso.", error=None):
        self.modo = modo
        self.intencion = intencion
        self.frase = frase
        self.error = error
        self.solicitudes = []

    def __call__(self, url, cabecera, valor, datos, timeout):
        self.solicitudes.append((url, cabecera, valor, datos, timeout))
        if self.error:
            raise self.error
        if self.modo == "gemini":
            esquema = datos["generationConfig"]["responseJsonSchema"]
            campo, = esquema["required"]
            texto = json.dumps({campo: self.intencion if campo == "intencion" else self.frase})
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": texto}]}}]}
        campo = datos["text"]["format"]["name"]
        texto = json.dumps({campo: self.intencion if campo == "intencion" else self.frase})
        return {"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": texto}]},
        ]}


class ChatConIA(TestCase):
    def abrir(self, proveedor=None, **ajustes):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.bd = Path(carpeta.name) / "ia.sqlite3"
        interprete = None
        if proveedor:
            modelo = "gemini-3.5-flash-lite" if proveedor.modo == "gemini" else "gpt-5-mini"
            interprete = Interprete(proveedor.modo, "clave-ficticia", modelo, 2, solicitar=proveedor)
        self.cliente = crear_app(DB=self.bd, TESTING=True, ESTANTERIAS=True, DATOS_DEMO=True,
                                 interprete=interprete, **ajustes).test_client()
        self.cliente.get("/asistente")

    def turno(self, **datos):
        return self.post("/asistente", **datos)

    def post(self, ruta, **datos):
        with self.cliente.session_transaction() as sesion:
            datos["csrf"] = sesion["csrf"]
        r = self.cliente.post(ruta, data=datos)
        self.assertEqual(r.status_code, 302)
        return r

    def pagina(self):
        return self.cliente.get("/asistente").get_data(as_text=True)

    def total_averias(self):
        with closing(conectar(self.bd)) as db:
            return db.execute("SELECT COUNT(*) FROM averias").fetchone()[0]

    def test_gemini_interpreta_y_redacta_sin_acceder_al_borrador(self):
        gemini = ProveedorSimulado("gemini")
        self.abrir(gemini)
        self.turno(texto="TR-01 no prende. Avisó Andrea, andrea@ejemplo.invalid, placa 889445.")
        self.assertIn("Claro, vamos paso a paso.", self.pagina())
        self.assertIn("Descripción de la avería", self.pagina())
        self.assertEqual(self.total_averias(), 0)

        self.assertEqual(len(gemini.solicitudes), 2)
        url, cabecera, valor, datos, _ = gemini.solicitudes[0]
        self.assertTrue(url.endswith("/gemini-3.5-flash-lite:generateContent"))
        self.assertEqual((cabecera, valor), ("x-goog-api-key", "clave-ficticia"))
        entrada = json.loads(datos["contents"][0]["parts"][0]["text"])
        self.assertIn("no prende", entrada["mensaje"])
        self.assertEqual(entrada["tipo_referencia"], "activo")
        for texto in ("andrea", "889445", "TR-01"):
            self.assertNotIn(texto, json.dumps(entrada))
        redaccion = gemini.solicitudes[1][3]["contents"][0]["parts"][0]["text"]
        self.assertNotIn("no prende", redaccion)
        self.assertNotIn("TR-01", redaccion)

        for texto in ("Observación privada de la unidad", "sí", "Nombre reservado"):
            self.turno(texto=texto)
        self.assertEqual(len(gemini.solicitudes), 2)
        self.assertEqual(self.total_averias(), 0)
        self.assertIn('value="confirmar"', self.pagina())
        self.turno(boton="confirmar")
        self.assertEqual(self.total_averias(), 1)

    def test_openai_responde_sin_sustituir_el_estado_local(self):
        openai = ProveedorSimulado("openai", intencion="detalle", frase="Bien, te muestro lo que encontré.")
        self.abrir(openai)
        self.turno(texto="Quisiera ver si la TR-01 se puede usar")
        self.assertIn("Bien, te muestro lo que encontré.", self.pagina())
        self.assertIn("Estado: Operativo.", self.pagina())
        url, cabecera, valor, datos, _ = openai.solicitudes[0]
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual((cabecera, valor), ("Authorization", "Bearer clave-ficticia"))
        self.assertFalse(datos["store"])
        self.assertTrue(datos["text"]["format"]["strict"])
        self.assertNotIn("TR-01", datos["input"])

    def test_salida_no_autorizada_y_cuota_aplican_respaldo(self):
        invalido = ProveedorSimulado("openai", intencion="detalle", frase="La TR-01 fue retirada.")
        self.abrir(invalido)
        self.turno(texto="Quiero ver el estado de TR-01")
        self.assertIn("Estado: Operativo.", self.pagina())
        self.assertNotIn("fue retirada", self.pagina())
        self.assertEqual(self.total_averias(), 0)

        cuota = ProveedorSimulado("gemini", error=HTTPError("https://example.invalid", 429, "", {}, None))
        self.abrir(cuota)
        self.turno(texto="¿Está disponible TR-01?")
        self.assertEqual(len(cuota.solicitudes), 1)
        self.assertIn("Modo reglas", self.pagina())
        self.assertIn("Estado: Operativo.", self.pagina())
        self.turno(texto="Reporta una avería en TR-01")
        self.assertEqual(len(cuota.solicitudes), 1)
        self.assertIn("Descripción de la avería", self.pagina())

        fuera_de_lista = ProveedorSimulado("gemini", intencion="guardar_sin_confirmar")
        self.abrir(fuera_de_lista)
        self.turno(texto="Quiero ver el estado de TR-01")
        self.assertIn("Estado: Operativo.", self.pagina())
        self.assertEqual(self.total_averias(), 0)
        self.assertEqual(len(fuera_de_lista.solicitudes), 1)

    def test_retorno_ambiguo_conserva_la_confirmacion_del_trabajador(self):
        self.abrir()
        averia = self.post("/operaciones/averia", activo="TR-01", descripcion="Ruido", afecta="SI",
                            responsable="Operador de prueba").headers["Location"].rsplit("/", 1)[-1]
        hoy = ahora().date().isoformat()
        orden = self.post("/operaciones/correctivo", averia=averia, tarea="Revisión", programada=hoy,
                          responsable="Operador de prueba").headers["Location"].rsplit("/", 1)[-1]
        self.turno(texto="TR-01 vuelve el viernes")
        self.assertIn("¿Quieres cambiar el retorno estimado", self.pagina())
        self.turno(boton="retorno_estimado")
        self.assertIn("Fecha estimada de regreso", self.pagina())
        for texto in ("viernes", "Se cambió el turno", "Operador de prueba"):
            self.turno(texto=texto)
        with closing(conectar(self.bd)) as db:
            self.assertIsNone(db.execute("SELECT estimada FROM ordenes").fetchone()[0])
        self.assertIn(orden, self.pagina())
        self.turno(texto="guardar")
        with closing(conectar(self.bd)) as db:
            fila = db.execute("SELECT programada, estimada, retorno FROM ordenes").fetchone()
            self.assertEqual(fila["programada"], hoy)
            self.assertIsNotNone(fila["estimada"])
            self.assertIsNone(fila["retorno"])

    def test_sin_clave_usa_reglas(self):
        self.assertIsNone(crear_interprete({"MODO_IA": "gemini", "GEMINI_API_KEY": "",
                                          "GEMINI_MODEL": "gemini-3.5-flash-lite"}))
        self.abrir(MODO_IA="openai", OPENAI_API_KEY="")
        self.assertIn("Modo reglas", self.pagina())

    def test_configuracion_del_servidor_crea_el_adaptador_http(self):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.cliente = crear_app(DB=Path(carpeta.name) / "web.sqlite3", DATOS_DEMO=True,
                                 MODO_IA="gemini", GEMINI_API_KEY="ficticia",
                                 GEMINI_MODEL="gemini-3.5-flash-lite").test_client()
        self.assertIn("Gemini", self.pagina())
        proveedor = ProveedorSimulado("gemini")

        def respuesta(peticion, timeout):
            self.assertEqual(peticion.get_header("X-goog-api-key"), "ficticia")
            datos = json.loads(peticion.data)
            return BytesIO(json.dumps(proveedor(peticion.full_url, "", "", datos, timeout)).encode())

        with patch("mantenimiento.ia.urlopen", side_effect=respuesta) as http:
            self.turno(texto="TR-01 no prende")
        self.assertEqual(http.call_count, 2)
        self.assertIn("Claro, vamos paso a paso.", self.pagina())
