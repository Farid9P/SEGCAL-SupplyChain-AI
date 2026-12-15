"""Pruebas del paso 2 (acceso y roles). Ejecutar:  python -m unittest pruebas.test_web -v
Cada prueba usa una base temporal con datos SINTÉTICOS. No requieren internet."""
import os
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app.auth import LimitadorIntentos
from app.db import conectar
from app.main import create_app
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL

from app import config

PW = config.SEED_PASSWORD      # contraseña de demo con la que el seed crea las cuentas

REGISTRO_OK = {"email": "nuevo@empresa-demo.pe", "password": "ClaveSegura1", "password2": "ClaveSegura1",
               "empresa": "Importadora Demo S.A.C.", "ruc": "20999999991", "direccion": "Av. Ficticia 999, Lima",
               "telefono": "+51 900 111 222", "representante": "Carla Demo"}


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        self.app = create_app(self.db, testing=True)
        self.c = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # utilidades
    def token(self, c=None, url="/login"):
        r = (c or self.c).get(url)
        return re.search(r'name="csrf_token" value="([0-9a-f]+)"', r.get_data(as_text=True)).group(1)

    def login(self, email, pw=PW, c=None):
        c = c or self.c
        return c.post("/login", data={"email": email, "password": pw, "csrf_token": self.token(c)})

    def registrar(self, c=None, **cambios):
        c = c or self.c
        datos = {**REGISTRO_OK, **cambios}
        datos["csrf_token"] = self.token(c, "/registro")
        return c.post("/registro", data=datos)

    def sql(self, q, *a):
        con = conectar(self.db)
        try:
            return con.execute(q, a).fetchall()
        finally:
            con.close()


class TestAcceso(Web):
    def test_asistentes_internos_respetan_roles_y_atajos(self):
        ruta = "/equipo/asistente"
        self.assertEqual(self.c.get(ruta).status_code, 302)
        self.login("cliente1@demo.pe")
        self.assertEqual(self.c.get(ruta).status_code, 403)
        for email, etiqueta, tema in ((ASESOR_EMAIL, "Asesor", "clientes"),
                                      (TRABAJADOR_EMAIL, "Supervisor", "escalamientos")):
            operador = self.app.test_client()
            self.login(email, c=operador)
            token = self.token(operador, ruta)
            with patch("sie_documentos.responder_asistente", return_value="Consulta simulada.") as ia:
                atajo = operador.post(ruta, data={"csrf_token": token, "tema": tema}).get_data(as_text=True)
                self.assertIn(f"Asistente de Comercial · {etiqueta}", atajo)
                self.assertIn("Abrir", atajo)
                ia.assert_not_called()
                if etiqueta == "Asesor":
                    rechazo = operador.post(ruta, data={"csrf_token": token, "tema": "escalamientos"})
                    self.assertEqual(rechazo.status_code, 400)
                texto = operador.post(ruta, data={"csrf_token": token, "pregunta": "¿Qué pedidos hay?"}).get_data(as_text=True)
                self.assertIn("Consulta simulada.", texto)
                self.assertIn(etiqueta, ia.call_args.args[0])

    def test_anonimo_es_enviado_al_login(self):
        publico = self.c.get("/")
        self.assertEqual(publico.status_code, 200)
        self.assertIn("Iniciar sesión", publico.get_data(as_text=True))
        for ruta in ("/cliente", "/trabajador"):
            r = self.c.get(ruta)
            self.assertEqual(r.status_code, 302, ruta)
            self.assertIn("/login", r.headers["Location"])

    def test_el_login_normal_no_admite_el_selector_de_demo(self):
        uid = self.sql("SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]
        respuesta = self.c.post("/perfiles-demo", data={"perfil": uid, "csrf_token": self.token()})
        self.assertEqual(respuesta.status_code, 404)
        self.assertEqual(self.c.get("/trabajador").headers["Location"], "/login")

    def test_login_cliente_y_trabajador_van_a_su_area(self):
        r = self.login("cliente1@demo.pe")
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/cliente"))
        self.assertIn("Alimentos Andinos Demo", self.c.get("/cliente").get_data(as_text=True))
        t = self.app.test_client()
        r = self.login(TRABAJADOR_EMAIL, c=t)
        self.assertEqual(r.headers["Location"], "/trabajador")
        self.assertIn("Panel del supervisor", t.get("/trabajador").get_data(as_text=True))

    def test_asesor_usa_sus_vistas_y_no_accede_al_panel_supervisor(self):
        asesor = self.app.test_client()
        r = self.login(ASESOR_EMAIL, c=asesor)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/copiloto"))
        self.assertEqual(asesor.get("/copiloto").status_code, 200)
        self.assertEqual(asesor.get("/clientes").status_code, 200)
        self.assertEqual(asesor.get("/trabajador").status_code, 403)
        self.assertEqual(asesor.get("/trabajador/bitacora").status_code, 403)

    def test_supervisor_comparte_directorio_pero_no_copiloto(self):
        supervisor = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=supervisor)
        self.assertEqual(supervisor.get("/clientes").status_code, 200)
        self.assertEqual(supervisor.get("/copiloto").status_code, 403)
        self.assertIn("Directorio de clientes", supervisor.get("/trabajador").get_data(as_text=True))

    def test_cada_rol_solo_entra_a_su_area(self):
        self.login("cliente1@demo.pe")
        self.assertEqual(self.c.get("/trabajador").status_code, 403)
        t = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=t)
        self.assertEqual(t.get("/cliente").status_code, 403)

    def test_correo_en_mayusculas_y_con_espacios_funciona(self):
        r = self.login("  CLIENTE1@Demo.PE ")
        self.assertEqual(r.status_code, 302)

    def test_ya_logueado_no_ve_el_login(self):
        self.login("cliente1@demo.pe")
        self.assertEqual(self.c.get("/login").headers["Location"], "/cliente")
        self.assertEqual(self.c.get("/registro").headers["Location"], "/cliente")

    def test_logout_cierra_la_sesion(self):
        self.login("cliente1@demo.pe")
        r = self.c.post("/logout", data={"csrf_token": self.token(url="/cliente")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.get("/cliente").status_code, 302)

    def test_ruta_inexistente(self):
        self.assertEqual(self.c.get("/admin").status_code, 404)


class TestPerfilesDemo(Web):
    def setUp(self):
        super().setUp()
        self.app.config["PERFILES_DEMO"] = True

    def entrar(self, email, pagina="/"):
        uid = self.sql("SELECT id FROM usuarios WHERE email=?", email)[0]["id"]
        return self.c.post("/perfiles-demo", data={"perfil": uid, "csrf_token": self.token(url=pagina)})

    def test_selector_junto_a_cotizacion_y_cambio_entre_los_tres_roles(self):
        portada = self.c.get("/").get_data(as_text=True)
        encabezado = portada.split("<header", 1)[1].split("</header>", 1)[0]
        self.assertLess(encabezado.index("Armar cotización"), encabezado.index('id="perfil-demo"'))
        self.assertIn("Alimentos Andinos Demo", encabezado)
        self.assertNotIn("Iniciar sesión", encabezado)
        self.assertEqual(self.c.get("/login").headers["Location"], "/#perfil-demo")
        self.assertEqual(self.entrar("cliente1@demo.pe").headers["Location"], "/cliente")
        self.assertEqual(self.c.get("/trabajador").status_code, 403)
        self.assertEqual(self.entrar(ASESOR_EMAIL, "/cliente").headers["Location"], "/copiloto")
        self.assertEqual(self.c.get("/cliente").status_code, 403)
        self.assertEqual(self.entrar(TRABAJADOR_EMAIL, "/copiloto").headers["Location"], "/trabajador")
        self.assertEqual(self.c.get("/trabajador").status_code, 200)
        self.assertEqual(len(self.sql("SELECT id FROM bitacora WHERE accion='ELEGIR_PERFIL_DEMO'")), 3)

    def test_selector_rechaza_perfil_ajeno_al_catalogo_de_prueba_y_sin_token(self):
        otro_navegador = self.app.test_client()
        self.registrar(c=otro_navegador)
        self.assertNotIn(REGISTRO_OK["empresa"], self.c.get("/").get_data(as_text=True))
        self.assertNotIn(REGISTRO_OK["email"], self.c.get("/").get_data(as_text=True))
        self.assertIn(REGISTRO_OK["empresa"], otro_navegador.get("/").get_data(as_text=True))
        self.assertEqual(self.entrar(REGISTRO_OK["email"]).status_code, 302)
        with self.c.session_transaction() as sesion:
            self.assertNotIn("uid", sesion)
        self.sql("UPDATE clientes SET archivado=1 WHERE usuario_id=(SELECT id FROM usuarios WHERE email=?)",
                 "cliente1@demo.pe")
        self.assertNotIn("Alimentos Andinos Demo", self.c.get("/").get_data(as_text=True))
        self.entrar("cliente1@demo.pe")
        with self.c.session_transaction() as sesion:
            self.assertNotIn("uid", sesion)
        uid = self.sql("SELECT id FROM usuarios WHERE email=?", TRABAJADOR_EMAIL)[0]["id"]
        self.assertEqual(self.c.post("/perfiles-demo", data={"perfil": uid}).status_code, 400)

    def test_cliente_registrado_vuelve_desde_asesor_y_ve_los_datos_actualizados(self):
        respuesta = self.registrar()
        self.assertEqual(respuesta.headers["Location"], "/#perfil-demo")
        self.assertIn(REGISTRO_OK["email"], self.c.get("/").get_data(as_text=True))
        self.assertEqual(self.entrar(REGISTRO_OK["email"]).headers["Location"], "/cliente")
        perfil = "/cliente/perfil"
        inicial = self.c.get(perfil).get_data(as_text=True)
        self.assertIn('name="email" value="nuevo@empresa-demo.pe"', inicial)
        self.assertEqual(self.entrar(ASESOR_EMAIL, perfil).headers["Location"], "/copiloto")

        cliente_id = self.sql("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email=?",
                              REGISTRO_OK["email"])[0]["id"]
        editor = f"/clientes/{cliente_id}/editar"
        nuevos = {"representante": "Carla Actualizada", "telefono": "999 888 777",
                  "direccion": "Calle de Prueba 456", "correo": "compras@empresa-demo.pe"}
        self.assertEqual(self.c.post(editor, data=nuevos | {"csrf_token": self.token(url=editor)}).status_code, 302)
        self.assertEqual(self.entrar(nuevos["correo"], "/copiloto").headers["Location"], "/cliente")
        actualizado = self.c.get(perfil).get_data(as_text=True)
        for valor in nuevos.values():
            self.assertIn(valor, actualizado)
        self.assertIn(f'name="email" value="{nuevos["correo"]}"', actualizado)
        self.assertNotIn(REGISTRO_OK["email"], actualizado)
        self.assertNotIn(REGISTRO_OK["direccion"], actualizado)

        self.c.post("/logout", data={"csrf_token": self.token(url=perfil)})
        self.assertEqual(self.c.get(perfil).status_code, 302)
        self.assertIn(nuevos["correo"], self.c.get("/").get_data(as_text=True))
        self.assertEqual(self.entrar(nuevos["correo"]).headers["Location"], "/cliente")

    def test_una_cuenta_existente_se_agrega_al_autenticarse_y_respeta_el_flujo(self):
        self.app.config["PERFILES_DEMO"] = False
        self.registrar()
        self.app.config["PERFILES_DEMO"] = True
        self.assertNotIn(REGISTRO_OK["email"], self.c.get("/").get_data(as_text=True))
        respuesta = self.c.post("/login", data={
            "email": REGISTRO_OK["email"], "password": REGISTRO_OK["password"],
            "csrf_token": self.token(url="/login?cuenta=1"),
        })
        self.assertEqual(respuesta.headers["Location"], "/cliente")
        self.assertEqual(self.entrar(ASESOR_EMAIL, "/cliente").headers["Location"], "/copiloto")
        self.assertIn(REGISTRO_OK["email"], self.c.get("/copiloto").get_data(as_text=True).split("</header>")[0])
        self.app.config["FLUJOS_ACTIVOS"] = "asesor_supervisor"
        self.assertNotIn(REGISTRO_OK["email"], self.c.get("/copiloto").get_data(as_text=True).split("</header>")[0])
        self.assertNotEqual(self.entrar(REGISTRO_OK["email"], "/copiloto").headers["Location"], "/cliente")


class TestCredenciales(Web):
    def test_error_generico_no_revela_si_el_correo_existe(self):
        a = self.login("cliente1@demo.pe", "mala-clave")
        b = self.login("fantasma@nada.pe", "mala-clave")
        self.assertEqual((a.status_code, b.status_code), (401, 401))
        ta, tb = a.get_data(as_text=True), b.get_data(as_text=True)
        self.assertIn("Correo o contraseña incorrectos.", ta)
        self.assertIn("Correo o contraseña incorrectos.", tb)
        self.assertEqual(self.c.get("/cliente").status_code, 302)

    def test_campos_vacios_o_basura_no_rompen(self):
        for email, pw in (("", ""), ("a" * 5000, "x"), ("' OR 1=1 --", "' OR '1'='1"), ("\x00", "\x00")):
            r = self.c.post("/login", data={"email": email, "password": pw, "csrf_token": self.token()})
            self.assertEqual(r.status_code, 401)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM usuarios")[0]["n"], 4)

    def test_cuenta_inactiva_no_puede_entrar(self):
        con = conectar(self.db)
        con.execute("UPDATE usuarios SET activo=0 WHERE email='cliente2@demo.pe'")
        con.close()
        self.assertEqual(self.login("cliente2@demo.pe").status_code, 401)

    def test_usuario_desactivado_pierde_el_acceso_con_sesion_abierta(self):
        self.login("cliente1@demo.pe")
        self.assertEqual(self.c.get("/cliente").status_code, 200)
        con = conectar(self.db)
        con.execute("UPDATE usuarios SET activo=0 WHERE email='cliente1@demo.pe'")
        con.close()
        self.assertEqual(self.c.get("/cliente").status_code, 302)

    def test_bloqueo_tras_5_fallos_y_desbloqueo_por_tiempo(self):
        reloj = {"t": 1000.0}
        self.app.extensions["limitador"] = LimitadorIntentos(reloj=lambda: reloj["t"])
        for _ in range(5):
            self.assertEqual(self.login("cliente1@demo.pe", "mala").status_code, 401)
        r = self.login("cliente1@demo.pe", PW)                      # contraseña correcta, pero bloqueado
        self.assertEqual(r.status_code, 401)
        self.assertIn("Demasiados intentos", r.get_data(as_text=True))
        self.assertEqual(self.c.get("/cliente").status_code, 302)
        # otro correo no se ve afectado
        self.assertEqual(self.login(TRABAJADOR_EMAIL, c=self.app.test_client()).status_code, 302)
        reloj["t"] += 301                                            # pasa la ventana de 5 min
        self.assertEqual(self.login("cliente1@demo.pe", PW).status_code, 302)

    def test_login_correcto_reinicia_el_contador(self):
        for _ in range(4):
            self.login("cliente1@demo.pe", "mala")
        self.assertEqual(self.login("cliente1@demo.pe").status_code, 302)
        self.c.post("/logout", data={"csrf_token": self.token(url="/cliente")})
        for _ in range(4):
            self.assertEqual(self.login("cliente1@demo.pe", "mala").status_code, 401)
        self.assertEqual(self.login("cliente1@demo.pe").status_code, 302)

    def test_login_limpia_datos_previos_de_la_sesion(self):
        with self.c.session_transaction() as s:
            s["rol_falso"] = "trabajador"
            s["csrf"] = "a" * 32
        self.c.post("/login", data={"email": "cliente1@demo.pe", "password": PW, "csrf_token": "a" * 32})
        with self.c.session_transaction() as s:
            self.assertNotIn("rol_falso", s)

    def test_no_hay_forma_de_suplantar_por_sesion_inventada(self):
        with self.c.session_transaction() as s:
            s["uid"] = 3          # id de un trabajador, sin haber hecho login
        # la cookie la firma Flask: una cookie manipulada a mano (no firmada) se descarta
        c2 = self.app.test_client()
        c2.set_cookie("session", "eyJ1aWQiOjF9.fake.signature")
        self.assertEqual(c2.get("/trabajador").status_code, 302)


class TestRegistro(Web):
    def test_registro_correcto_crea_cliente_que_puede_ingresar(self):
        r = self.registrar()
        self.assertEqual(r.status_code, 302)
        u = self.sql("SELECT rol, password_hash FROM usuarios WHERE email='nuevo@empresa-demo.pe'")[0]
        self.assertEqual(u["rol"], "cliente")
        self.assertNotIn("ClaveSegura1", u["password_hash"])
        c = self.sql("SELECT empresa, sintetico FROM clientes WHERE ruc='20999999991'")[0]
        self.assertEqual((c["empresa"], c["sintetico"]), ("Importadora Demo S.A.C.", 0))
        self.assertEqual(self.login("nuevo@empresa-demo.pe", "ClaveSegura1").headers["Location"], "/cliente")
        self.assertIn("Importadora Demo", self.c.get("/cliente").get_data(as_text=True))

    def test_nadie_puede_crearse_una_cuenta_de_trabajador(self):
        datos = {**REGISTRO_OK, "rol": "trabajador", "activo": "1", "id": "1", "cliente_id": "1",
                 "csrf_token": self.token(url="/registro")}
        self.assertEqual(self.c.post("/registro", data=datos).status_code, 302)
        self.assertEqual(self.sql("SELECT rol FROM usuarios WHERE email=?", REGISTRO_OK["email"])[0]["rol"], "cliente")
        self.login(REGISTRO_OK["email"], "ClaveSegura1")
        self.assertEqual(self.c.get("/trabajador").status_code, 403)

    def test_validaciones(self):
        casos = {
            "email": ("correo-sin-arroba", "email"),
            "ruc": ("123", "ruc"),
            "telefono": ("abc", "telefono"),
            "password": ("corta", "password"),
            "empresa": (" ", "empresa"),
            "direccion": ("x", "direccion"),
            "representante": ("", "representante"),
        }
        for campo, (valor, esperado) in casos.items():
            cambios = {campo: valor}
            if campo == "password":
                cambios["password2"] = valor
            r = self.registrar(**cambios)
            self.assertEqual(r.status_code, 400, campo)
            self.assertIn('class="error"', r.get_data(as_text=True), campo)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM usuarios")[0]["n"], 4)

    def test_ruc_con_letras_y_contrasenas_distintas(self):
        self.assertEqual(self.registrar(ruc="2099999999X").status_code, 400)
        r = self.registrar(password2="Otra-clave-1")
        self.assertIn("no coinciden", r.get_data(as_text=True))

    def test_correo_duplicado_incluso_con_mayusculas(self):
        self.assertEqual(self.registrar().status_code, 302)
        r = self.registrar(email="NUEVO@empresa-demo.pe")
        self.assertEqual(r.status_code, 400)
        self.assertIn("ya está registrado", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM usuarios WHERE email LIKE 'nuevo@%'")[0]["n"], 1)

    def test_el_formulario_conserva_lo_escrito_pero_no_las_contrasenas(self):
        r = self.registrar(ruc="1", password="ClaveSegura1", password2="ClaveSegura1")
        html = r.get_data(as_text=True)
        self.assertIn("Importadora Demo S.A.C.", html)
        self.assertNotIn("ClaveSegura1", html)

    def test_registro_no_permite_reusar_el_correo_del_trabajador(self):
        self.assertEqual(self.registrar(email=TRABAJADOR_EMAIL).status_code, 400)


class TestSeguridadWeb(Web):
    def test_post_sin_token_csrf_se_rechaza(self):
        self.assertEqual(self.c.post("/login", data={"email": "cliente1@demo.pe", "password": PW}).status_code, 400)
        self.assertEqual(self.c.post("/login", data={"email": "cliente1@demo.pe", "password": PW, "csrf_token": "falso"}).status_code, 400)
        self.assertEqual(self.c.post("/registro", data=REGISTRO_OK).status_code, 400)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM usuarios")[0]["n"], 4)

    def test_logout_requiere_post_y_csrf(self):
        self.login("cliente1@demo.pe")
        self.assertEqual(self.c.get("/logout").status_code, 405)                 # un enlace no puede cerrar sesión
        self.assertEqual(self.c.post("/logout").status_code, 400)
        self.assertEqual(self.c.get("/cliente").status_code, 200)

    def test_token_de_otra_sesion_no_sirve(self):
        otro = self.app.test_client()
        token_ajeno = self.token(c=otro)
        r = self.c.post("/login", data={"email": "cliente1@demo.pe", "password": PW, "csrf_token": token_ajeno})
        self.assertEqual(r.status_code, 400)

    def test_cookie_y_cabeceras_de_seguridad(self):
        r = self.login("cliente1@demo.pe")
        cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        for pagina in (self.c.get("/cliente"), self.app.test_client().get("/login")):
            h = pagina.headers
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertIn("default-src 'self'", h["Content-Security-Policy"])
            self.assertIn("script-src 'self'", h["Content-Security-Policy"])
            self.assertEqual(h["Cache-Control"], "no-store")

    def test_las_plantillas_no_usan_scripts_ni_estilos_en_linea(self):
        for ruta in ("/login", "/registro"):
            html = self.app.test_client().get(ruta).get_data(as_text=True)
            self.assertIn('<script src="/static/interacciones.js" defer></script>', html)
            self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html))
            self.assertNotIn("style=", html)

    def test_datos_del_cliente_se_escapan_contra_xss(self):
        self.registrar(empresa="<script>alert(1)</script> S.A.C.", representante='"><img src=x onerror=alert(1)>')
        self.login(REGISTRO_OK["email"], "ClaveSegura1")
        html = self.c.get("/cliente").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)

    def test_cada_cliente_ve_solo_sus_cifras(self):
        from app import motor_reglas as mr
        con = conectar(self.db)
        cid1 = con.execute("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'").fetchone()["id"]
        mr.crear_cotizacion(con, cid1, [{"sku": "CASCO-B", "cantidad": 2}])
        con.close()
        self.login("cliente1@demo.pe")
        self.assertIn("<strong>1</strong><span>cotizaciones en total</span>", self.c.get("/cliente").get_data(as_text=True))
        c2 = self.app.test_client()
        self.login("cliente2@demo.pe", c=c2)
        self.assertIn("<strong>0</strong><span>cotizaciones en total</span>", c2.get("/cliente").get_data(as_text=True))

    def test_bitacora_registra_accesos(self):
        self.login("cliente1@demo.pe", "mala")
        self.login("cliente1@demo.pe")
        self.c.post("/logout", data={"csrf_token": self.token(url="/cliente")})
        self.registrar()
        acciones = {(b["accion"], b["resultado"]) for b in self.sql("SELECT accion, resultado FROM bitacora")}
        self.assertTrue({("LOGIN", "FALLIDO"), ("LOGIN", "OK"), ("LOGOUT", "OK"), ("REGISTRO_CLIENTE", "OK")} <= acciones)
        # la bitácora nunca guarda contraseñas
        self.assertFalse(any("ClaveSegura1" in b["detalle"] or PW in b["detalle"] for b in self.sql("SELECT detalle FROM bitacora")))


class TestArranque(unittest.TestCase):
    def test_create_app_crea_y_siembra_una_base_nueva_y_no_duplica(self):
        d = tempfile.mkdtemp()
        try:
            db = os.path.join(d, "nueva.db")
            create_app(db, testing=True)
            create_app(db, testing=True)          # segundo arranque: no duplica
            con = conectar(db)
            self.assertEqual(con.execute("SELECT COUNT(*) n FROM usuarios").fetchone()["n"], 4)
            self.assertEqual(con.execute("SELECT COUNT(*) n FROM productos").fetchone()["n"], 26)
            con.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
