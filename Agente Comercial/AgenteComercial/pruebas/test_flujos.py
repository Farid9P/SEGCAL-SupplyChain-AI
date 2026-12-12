"""Control de acceso por flujo comercial habilitado en la configuración."""
import unittest

from app.main import create_app
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import Web


class TestSelectorFlujos(Web):
    def usar_flujo(self, modo):
        self.app.config["FLUJOS_ACTIVOS"] = modo

    def test_aplicacion_de_pruebas_usa_ambos_flujos_por_defecto(self):
        self.assertEqual(self.app.config["FLUJOS_ACTIVOS"], "ambos")

    def test_solo_asesor_supervisor_exige_inicio_de_sesion_y_bloquea_cliente(self):
        self.usar_flujo("asesor_supervisor")
        for ruta in ("/", "/asistente", "/cotizar", "/catalogo", "/registro"):
            with self.subTest(ruta=ruta):
                respuesta = self.c.get(ruta)
                self.assertEqual(respuesta.status_code, 302)
                self.assertIn("/login", respuesta.headers["Location"])

        pagina = self.c.get("/login").get_data(as_text=True)
        self.assertNotIn("Crear cuenta", pagina)
        self.assertNotIn("Regístrate", pagina)
        self.assertNotIn("Abrir asistente comercial", pagina)

        cliente = self.login("cliente1@demo.pe")
        self.assertEqual(cliente.status_code, 403)
        self.assertEqual(self.c.get("/cliente").headers["Location"], "/login")

    def test_flujo_asesor_supervisor_permite_a_personal_y_supervisor(self):
        self.usar_flujo("asesor_supervisor")
        asesor = self.app.test_client()
        supervisor = self.app.test_client()
        self.assertEqual(self.login(ASESOR_EMAIL, c=asesor).headers["Location"], "/copiloto")
        self.assertEqual(self.login(TRABAJADOR_EMAIL, c=supervisor).headers["Location"], "/trabajador")

    def test_flujo_cliente_supervisor_habilita_visitante_cliente_y_bandeja_limitada_del_asesor(self):
        self.usar_flujo("cliente_supervisor")
        self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(self.c.get("/asistente").status_code, 200)
        self.assertEqual(self.c.get("/catalogo").status_code, 200)
        self.assertEqual(self.c.get("/registro").status_code, 200)
        self.assertEqual(self.login("cliente1@demo.pe").headers["Location"], "/cliente")

        asesor = self.app.test_client()
        self.assertEqual(self.login(ASESOR_EMAIL, c=asesor).headers["Location"], "/copiloto/mensajes")
        self.assertEqual(asesor.get("/copiloto/mensajes").status_code, 200)
        self.assertEqual(asesor.get("/copiloto").headers["Location"], "/copiloto/mensajes")
        self.assertEqual(asesor.get("/copiloto/catalogo").headers["Location"], "/copiloto/mensajes")

        supervisor = self.app.test_client()
        self.assertEqual(self.login(TRABAJADOR_EMAIL, c=supervisor).headers["Location"], "/trabajador")

    def test_ambos_habilita_sitio_cliente_anonimo_y_asesor(self):
        self.usar_flujo("ambos")
        self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(self.c.get("/asistente").status_code, 200)
        asesor = self.app.test_client()
        self.assertEqual(self.login(ASESOR_EMAIL, c=asesor).headers["Location"], "/copiloto")

    def test_sesion_de_cliente_se_cierra_si_se_desactiva_su_flujo(self):
        self.usar_flujo("ambos")
        self.assertEqual(self.login("cliente1@demo.pe").headers["Location"], "/cliente")
        self.usar_flujo("asesor_supervisor")
        respuesta = self.c.get("/cliente")
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/login", respuesta.headers["Location"])

    def test_sesion_de_asesor_se_cierra_si_se_desactiva_su_flujo(self):
        self.usar_flujo("ambos")
        asesor = self.app.test_client()
        self.assertEqual(self.login(ASESOR_EMAIL, c=asesor).headers["Location"], "/copiloto")
        self.usar_flujo("cliente_supervisor")
        respuesta = asesor.get("/copiloto")
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta.headers["Location"], "/copiloto/mensajes")
        self.assertEqual(asesor.get("/copiloto/mensajes").status_code, 200)

    def test_modo_de_flujo_invalido_falla_con_mensaje_claro(self):
        with self.assertRaisesRegex(ValueError, "FLUJOS_ACTIVOS"):
            create_app(":memory:", testing=True, flujos_activos="cliente")


if __name__ == "__main__":
    unittest.main()
