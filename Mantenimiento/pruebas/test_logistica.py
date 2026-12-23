from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from mantenimiento.base import ESQUEMA, ahora, conectar
from mantenimiento.web import crear_app


API = "/api/logistica"
TOKEN_PRUEBA = "token-ficticio-de-logistica"
AUTORIZACION = {"Authorization": f"Bearer {TOKEN_PRUEBA}"}


class LogisticaSimulada:
    """Consulta una unidad asignada y deduplica los avisos recibidos por su ID."""

    def __init__(self, cliente, placa):
        self.cliente = cliente
        self.placa = placa
        self.cursor = 0
        self.procesados = set()
        self.bloqueos = []

    def lote(self, despues_de=None, limite=100):
        cursor = self.cursor if despues_de is None else despues_de
        return self.cliente.get(f"{API}/avisos", headers=AUTORIZACION,
                                query_string={"despues_de": cursor, "limite": limite}).get_json()

    def recibir(self, paquete):
        for aviso in paquete["avisos"]:
            if aviso["id"] in self.procesados:
                continue
            self.procesados.add(aviso["id"])
            if aviso["placa"] == self.placa and aviso["tipo"] == "vehiculo_no_disponible":
                self.bloqueos.append(aviso["referencia"])
        self.cursor = max(self.cursor, paquete["siguiente_cursor"])

    def consultar(self):
        return self.cliente.get(f"{API}/vehiculos/{self.placa}", headers=AUTORIZACION).get_json()


class PruebasIntegracionLogistica(TestCase):
    def setUp(self):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.db = Path(carpeta.name) / "logistica.sqlite3"
        self.app = self.aplicacion()
        self.operador = self.app.test_client()
        self.operador.get("/asistente")
        self.logistica = LogisticaSimulada(self.app.test_client(), "PC4DEMO")
        self.hoy = ahora().date().isoformat()
        self.manana = (ahora().date() + timedelta(days=1)).isoformat()

    def aplicacion(self, **ajustes):
        opciones = dict(DB=self.db, TESTING=True, DATOS_DEMO=True, ESTANTERIAS=True, LOGISTICA_TOKEN=TOKEN_PRUEBA)
        return crear_app(**(opciones | ajustes))

    def post(self, accion, **datos):
        with self.operador.session_transaction() as sesion:
            datos["csrf"] = sesion["csrf"]
        datos.setdefault("responsable", "Persona de prueba")
        return self.operador.post(f"/operaciones/{accion}", data=datos)

    def registrar(self, accion, **datos):
        respuesta = self.post(accion, **datos)
        self.assertEqual(respuesta.status_code, 302, respuesta.get_data(as_text=True))
        return respuesta.headers["Location"].rsplit("/", 1)[-1]

    def abrir_correctivo(self, averia, estimada=""):
        return self.registrar("correctivo", averia=averia, tarea="Revisar la unidad",
                              programada=self.hoy, estimada=estimada)

    def cerrar(self, orden):
        self.registrar("iniciar", orden=orden)
        self.registrar("cerrar", orden=orden, trabajo="Revisión realizada", resultado="Liberación registrada",
                       retorno=self.hoy)

    def test_logistica_simulada_bloquea_y_reintenta_avisos_persistentes(self):
        self.assertEqual(self.logistica.consultar()["estado"], "OPERATIVO")
        cliente = self.app.test_client()
        vehiculo = cliente.get(f"{API}/vehiculos/pc4-demo", headers=AUTORIZACION).get_json()
        self.assertEqual(vehiculo["placa"], "PC4DEMO")
        self.assertEqual(vehiculo["codigo"], "TR-01")
        self.assertNotIn("responsable", vehiculo)
        lista = cliente.get(f"{API}/vehiculos", headers=AUTORIZACION).get_json()["vehiculos"]
        self.assertEqual([fila["codigo"] for fila in lista], ["TR-01"])

        averia = self.registrar("averia", activo="TR-01", descripcion="La unidad no enciende", afecta="SI")
        self.assertFalse(self.logistica.consultar()["disponible"])
        self.assertIsNone(self.logistica.consultar()["retorno_estimado"])
        otra = self.registrar("averia", activo="TR-01", descripcion="Otra restricción", afecta="SI")
        self.registrar("averia", activo="EST-01", nivel="N1", descripcion="Estante de prueba", afecta="SI")
        primera_orden = self.abrir_correctivo(averia, self.manana)
        self.assertIsNone(self.logistica.consultar()["retorno_estimado"])
        otra_orden = self.abrir_correctivo(otra, self.manana)
        self.assertEqual(self.logistica.consultar()["retorno_estimado"], self.manana)

        # El operador cierra ambas averías mientras Logística está desconectada.
        self.cerrar(primera_orden)
        self.assertFalse(self.logistica.consultar()["disponible"])
        self.assertEqual(len(self.logistica.lote()["avisos"]), 1)
        self.cerrar(otra_orden)
        self.logistica.cliente = self.aplicacion().test_client()
        primera = self.logistica.lote(limite=1)
        self.assertTrue(primera["hay_mas"])
        self.assertEqual(primera["avisos"][0]["referencia"], averia)
        self.logistica.recibir(primera)
        # Repetir una lectura por pérdida del acuse en el consumidor conserva el ID original.
        repetida = self.logistica.lote(despues_de=0, limite=1)
        self.assertEqual(repetida, primera)
        self.logistica.recibir(repetida)
        self.assertEqual(self.logistica.bloqueos, [averia])
        segunda = self.logistica.lote()
        self.assertEqual([aviso["tipo"] for aviso in segunda["avisos"]], ["vehiculo_operativo"])
        self.assertEqual(segunda["avisos"][0]["referencia"], otra_orden)
        self.logistica.recibir(segunda)
        self.assertEqual(self.logistica.lote()["avisos"], [])
        self.assertTrue(self.logistica.consultar()["disponible"])

    def test_placa_unica_cambio_baja_y_alta_por_formulario(self):
        ficha = dict(tipo="VEHICULO", nombre="Segundo vehículo", identificacion="Serie de prueba",
                     ubicacion="Almacén", modalidad="TERCERO")
        error = self.post("alta", codigo="TR-02", placa="pc4-demo", **ficha)
        self.assertEqual(error.status_code, 400)
        self.assertIn("Esa placa ya identifica a otro vehículo", error.get_data(as_text=True))
        self.registrar("alta", codigo="TR-02", placa=" abC - 123 ", **ficha)
        otro = LogisticaSimulada(self.app.test_client(), "ABC123")
        self.assertEqual(otro.consultar()["codigo"], "TR-02")
        self.assertIn("ABC123", self.operador.get("/registros/TR-02").get_data(as_text=True))
        self.assertIn("TR-02", self.operador.get("/activos?q=abc-123").get_data(as_text=True))
        self.registrar("editar_activo", activo="TR-02", **ficha)
        self.assertEqual(otro.consultar()["placa"], "ABC123")
        self.registrar("editar_activo", activo="TR-02", placa="DEF-456", **ficha)
        aviso = otro.lote()["avisos"][0]
        self.assertEqual((aviso["tipo"], aviso["placa_anterior"], aviso["placa"]),
                         ("vehiculo_placa_actualizada", "ABC123", "DEF456"))
        otro.placa = "DEF456"
        self.registrar("baja", activo="TR-02", motivo="Retiro de flota")
        self.assertEqual(otro.consultar()["estado"], "BAJA")
        self.assertEqual(otro.lote()["avisos"][-1]["estado"], "BAJA")

    def test_placa_ingresada_desde_el_chat(self):
        with self.operador.session_transaction() as sesion:
            csrf = sesion["csrf"]
        for texto in ("Da de alta un vehículo", "TR-03", "Unidad del chat", "SERIE-09", "Almacén",
                      "Propio", "Persona de prueba", "GHI-789"):
            respuesta = self.operador.post("/asistente", data={"csrf": csrf, "texto": texto})
            self.assertEqual(respuesta.status_code, 302)
        pagina = self.operador.get("/asistente").get_data(as_text=True)
        self.assertIn("GHI789", pagina)
        self.assertIn('value="confirmar"', pagina)
        self.operador.post("/asistente", data={"csrf": csrf, "boton": "confirmar"})
        ficha = self.app.test_client().get(f"{API}/vehiculos/ghi-789", headers=AUTORIZACION).get_json()
        self.assertEqual(ficha["codigo"], "TR-03")

    def test_acceso_parametros_y_nueva_base_sin_token(self):
        cliente = self.app.test_client()
        self.assertEqual(cliente.get(f"{API}/vehiculos").status_code, 401)
        self.assertEqual(cliente.get(f"{API}/avisos", headers={"Authorization": "Bearer incorrecto"}).status_code, 401)
        self.assertEqual(cliente.get(f"{API}/vehiculos/NO-EXISTE", headers=AUTORIZACION).status_code, 404)
        self.assertEqual(cliente.get(f"{API}/vehiculos/ABC%40X", headers=AUTORIZACION).status_code, 400)
        self.assertEqual(cliente.get(f"{API}/avisos?despues_de=9223372036854775808", headers=AUTORIZACION).status_code, 400)
        self.assertEqual(cliente.get(f"{API}/avisos?limite=201", headers=AUTORIZACION).status_code, 400)
        self.assertEqual(cliente.get(f"{API}/vehiculos", headers=AUTORIZACION | {"Host": "externo.invalid"}).status_code, 400)
        desactivado = self.aplicacion(LOGISTICA_TOKEN="").test_client()
        self.assertEqual(desactivado.get(f"{API}/vehiculos", headers=AUTORIZACION).status_code, 503)

    def test_migracion_legacy_conserva_identificacion_y_exige_confirmar_la_placa(self):
        anterior = self.db.with_name("legacy.sqlite3")
        with closing(conectar(anterior)) as conn:
            conn.executescript(ESQUEMA.split("CREATE TABLE IF NOT EXISTS niveles")[0])
            conn.execute("""INSERT INTO activos(codigo,nombre,tipo,identificacion,ubicacion,modalidad,
                            responsable,fecha_alta) VALUES ('TR-09','Antiguo','VEHICULO','ABC-123',
                            'Almacén','PROPIO','Persona de prueba',?)""", (self.hoy,))
        cliente = self.aplicacion(DB=anterior).test_client()
        self.assertEqual(cliente.get(f"{API}/vehiculos", headers=AUTORIZACION).get_json(), {"vehiculos": []})
        self.assertIn("ABC-123", cliente.get("/registros/TR-09").get_data(as_text=True))
        self.assertEqual(cliente.get(f"{API}/vehiculos/ABC123", headers=AUTORIZACION).status_code, 404)
