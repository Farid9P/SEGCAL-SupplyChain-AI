"""Gestión de contactos comerciales por asesor y supervisor."""

from contextlib import closing
from unittest.mock import patch

from app import motor_reglas, panel
from app.db import conectar, inicializar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL
from pruebas.test_web import REGISTRO_OK, Web


class GestionContactos(Web):
    def setUp(self):
        super().setUp()
        self.asesor = self.app.test_client()
        self.supervisor = self.app.test_client()
        self.cliente = self.app.test_client()
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.login(TRABAJADOR_EMAIL, c=self.supervisor)
        self.login("cliente1@demo.pe", c=self.cliente)
        self.ruc_contacto = self.ruc_libre()

    def datos_contacto(self, **cambios):
        return {
            "empresa": "Contacto Comercial Demo S.A.C.",
            "ruc": self.ruc_contacto,
            "direccion": "Av. Prueba 456, Lima",
            "telefono": "+51 999 123 456",
            "representante": "Ana Contacto",
            "correo": "ana@contacto-demo.pe",
            **cambios,
        }

    def crear_contacto(self, **cambios):
        datos = self.datos_contacto(**cambios)
        datos["csrf_token"] = self.token(self.asesor, "/clientes")
        return self.asesor.post("/clientes", data=datos)

    def ruc_libre(self, inicio=20900000000):
        valor = inicio
        while self.sql("SELECT 1 FROM clientes WHERE ruc=? AND es_visitante=0 LIMIT 1", str(valor)):
            valor += 1
        return str(valor)

    def cliente_id_por_ruc(self, ruc=None):
        ruc = ruc or self.ruc_contacto
        return self.sql("SELECT id FROM clientes WHERE ruc=?", ruc)[0]["id"]

    def test_asesor_crea_contacto_sin_emitir_cuenta_o_clave_y_deja_bitacora(self):
        respuesta = self.crear_contacto()
        self.assertEqual(respuesta.status_code, 302)
        cid = self.cliente_id_por_ruc()
        fila = self.sql(
            "SELECT c.correo_contacto,c.sintetico,c.archivado,u.email,u.activo,u.rol "
            "FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE c.id=?", cid
        )[0]
        self.assertEqual(fila["correo_contacto"], "ana@contacto-demo.pe")
        self.assertEqual((fila["sintetico"], fila["archivado"], fila["activo"], fila["rol"]), (0, 0, 0, "cliente"))
        self.assertTrue(fila["email"].endswith("@contact.invalid"))
        evento = self.sql("SELECT actor,accion,detalle FROM bitacora WHERE objeto=?", f"cliente:{cid}")[0]
        self.assertEqual(evento["actor"], f"asesor:{self.sql('SELECT id FROM usuarios WHERE email=?', ASESOR_EMAIL)[0]['id']}")
        self.assertEqual(evento["accion"], "CREAR_CONTACTO")
        self.assertNotIn("ana@contacto-demo.pe", evento["detalle"])

    def test_contacto_sin_correo_no_expone_el_email_interno(self):
        self.crear_contacto(correo="")
        cid = self.cliente_id_por_ruc()
        html = self.asesor.get("/clientes").get_data(as_text=True)
        self.assertNotIn("@contact.invalid", html)
        self.assertIn("Sin acceso al portal", html)
        self.assertEqual(self.sql("SELECT correo_contacto FROM clientes WHERE id=?", cid)[0]["correo_contacto"], "")

    def test_asesor_actualiza_datos_operativos_pero_no_razon_social_ni_ruc(self):
        self.crear_contacto()
        cid = self.cliente_id_por_ruc()
        ruta = f"/clientes/{cid}/editar"
        datos = {
            "csrf_token": self.token(self.asesor, ruta),
            "empresa": "Cambio no permitido por asesor S.A.C.",
            "ruc": "20111111111",
            "direccion": "Jr. Actualizado 777, Lima",
            "telefono": "999 222 333",
            "representante": "Beatriz Nueva",
            "correo": "beatriz@contacto-demo.pe",
        }
        respuesta = self.asesor.post(ruta, data=datos)
        self.assertEqual(respuesta.status_code, 302)
        fila = self.sql("SELECT empresa,ruc,direccion,telefono,representante,correo_contacto "
                        "FROM clientes WHERE id=?", cid)[0]
        self.assertEqual(fila["empresa"], "Contacto Comercial Demo S.A.C.")
        self.assertEqual(fila["ruc"], self.ruc_contacto)
        self.assertEqual((fila["direccion"], fila["telefono"], fila["representante"], fila["correo_contacto"]),
                         ("Jr. Actualizado 777, Lima", "999 222 333", "Beatriz Nueva", "beatriz@contacto-demo.pe"))
        evento = self.sql("SELECT accion,detalle FROM bitacora WHERE objeto=? ORDER BY id DESC LIMIT 1",
                          f"cliente:{cid}")[0]
        self.assertEqual(evento["accion"], "ACTUALIZAR_CONTACTO")
        self.assertNotIn("beatriz@contacto-demo.pe", evento["detalle"])

    def test_supervisor_y_cliente_comparten_ficha_y_correo_para_entrar_y_recibir_pdf(self):
        self.assertEqual(self.registrar().status_code, 302)
        cid = self.cliente_id_por_ruc(REGISTRO_OK["ruc"])
        editor = f"/clientes/{cid}/editar"
        ficha = f"/trabajador/contactos/{cid}"
        direccion = "recepcion@empresa-demo.pe"
        datos = self.datos_contacto(correo=direccion, csrf_token=self.token(self.supervisor, editor))
        self.assertEqual(self.supervisor.post(editor, data=datos).headers["Location"], ficha)
        self.assertIn(direccion, self.supervisor.get(ficha).get_data(as_text=True))
        intento = self.supervisor.post(editor, data=datos | {"correo": ASESOR_EMAIL, "direccion": "Otro domicilio"})
        self.assertIn("Ese correo ya está registrado", intento.get_data(as_text=True))
        self.assertEqual(self.login(REGISTRO_OK["email"], REGISTRO_OK["password"]).status_code, 401)
        self.assertEqual(self.login(direccion, REGISTRO_OK["password"]).status_code, 302)
        cliente = self.c.get("/cliente/perfil").get_data(as_text=True)
        self.assertIn(f'name="email" value="{direccion}"', cliente)
        self.assertIn(REGISTRO_OK["empresa"], cliente)
        self.assertIn(datos["direccion"], cliente)
        self.assertIn(datos["representante"], cliente)
        with closing(conectar(self.db)) as conn, patch.dict("os.environ", {"COTIZACIONES_CORREO_HABILITADO": "true"}):
            cot = motor_reglas.crear_cotizacion(conn, cid, [{"sku": "GNL26-T8", "cantidad": 2}])
            self.assertTrue(cot["ok"])
            correo = conn.execute("SELECT destinatario FROM envios_correo WHERE cotizacion_id=?",
                                  (cot["cotizacion_id"],)).fetchone()["destinatario"]
            self.assertEqual(correo, direccion)
            datos_guardados = panel.obtener_contacto(conn, cid)
            self.assertEqual((datos_guardados["email"], datos_guardados["correo_contacto"]), (direccion, ""))

    def test_migracion_conserva_el_correo_de_acceso_existente(self):
        self.registrar()
        cid = self.cliente_id_por_ruc(REGISTRO_OK["ruc"])
        correo_nuevo = "atencion@empresa-demo.pe"
        with closing(conectar(self.db)) as conn:
            conn.execute("DELETE FROM migraciones_aplicadas WHERE version='correo_unico_cliente_v1'")
            conn.execute("UPDATE clientes SET correo_contacto=? WHERE id=?", (correo_nuevo, cid))
            conn.execute("""
                UPDATE clientes SET correo_contacto=?
                WHERE usuario_id=(SELECT id FROM usuarios WHERE email='cliente1@demo.pe')
            """, (ASESOR_EMAIL,))
            inicializar(conn)
            inicializar(conn)
            self.assertEqual(panel.obtener_contacto(conn, cid)["email"], REGISTRO_OK["email"])
            self.assertEqual(panel.obtener_contacto(conn, cid)["correo_contacto"], correo_nuevo)
            cliente_demo = conn.execute(
                "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'"
            ).fetchone()["id"]
            self.assertEqual(panel.obtener_contacto(conn, cliente_demo)["email"], "cliente1@demo.pe")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bitacora WHERE accion='CONSOLIDAR_CORREO'").fetchone()[0], 1)
        self.assertEqual(self.login(REGISTRO_OK["email"], REGISTRO_OK["password"]).status_code, 302)

    def test_supervisor_actualiza_datos_legales_y_la_bitacora_no_duplica_ruc(self):
        self.crear_contacto()
        cid = self.cliente_id_por_ruc()
        ruta = f"/trabajador/contactos/{cid}/datos-legales"
        nuevo_ruc = self.ruc_libre(int(self.ruc_contacto) + 1)
        respuesta = self.supervisor.post(ruta, data={
            "csrf_token": self.token(self.supervisor, f"/trabajador/contactos/{cid}"),
            "empresa": "Razón Social Revisada S.A.C.", "ruc": nuevo_ruc,
        })
        self.assertEqual(respuesta.status_code, 302)
        fila = self.sql("SELECT empresa,ruc FROM clientes WHERE id=?", cid)[0]
        self.assertEqual((fila["empresa"], fila["ruc"]), ("Razón Social Revisada S.A.C.", nuevo_ruc))
        evento = self.sql("SELECT actor,accion,detalle FROM bitacora WHERE objeto=? ORDER BY id DESC LIMIT 1",
                          f"cliente:{cid}")[0]
        self.assertEqual((evento["actor"], evento["accion"]),
                         (f"supervisor:{self.sql('SELECT id FROM usuarios WHERE email=?', TRABAJADOR_EMAIL)[0]['id']}",
                          "ACTUALIZAR_DATOS_LEGALES"))
        duplicado = self.supervisor.post(ruta, data={
            "csrf_token": self.token(self.supervisor, f"/trabajador/contactos/{cid}"),
            "empresa": "Razón Social Revisada S.A.C.",
            "ruc": self.sql("SELECT ruc FROM clientes WHERE es_visitante=0 AND id<>? LIMIT 1", cid)[0]["ruc"],
        }, follow_redirects=True)
        self.assertIn("Ese RUC pertenece a otro contacto", duplicado.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT ruc FROM clientes WHERE id=?", cid)[0]["ruc"], nuevo_ruc)

    def test_solo_supervisor_puede_cambiar_datos_legales(self):
        self.crear_contacto()
        cid = self.cliente_id_por_ruc()
        ruta = f"/trabajador/contactos/{cid}/datos-legales"
        respuesta = self.asesor.post(ruta, data={
            "csrf_token": self.token(self.asesor, "/clientes"),
            "empresa": "Intento Asesor S.A.C.", "ruc": "20111111111",
        })
        self.assertEqual(respuesta.status_code, 403)
        self.assertEqual(self.sql("SELECT empresa,ruc FROM clientes WHERE id=?", cid)[0][:],
                         ("Contacto Comercial Demo S.A.C.", self.ruc_contacto))

    def test_archivar_conserva_cotizaciones_y_permita_restaurar(self):
        self.crear_contacto()
        cid = self.cliente_id_por_ruc()
        url_atencion = f"/copiloto/clientes/{cid}"
        cotizacion = self.asesor.post(f"{url_atencion}/cotizaciones", data={
            "csrf_token": self.token(self.asesor, url_atencion), "sku": ["GNL26-T8"], "cantidad": ["2"],
        })
        self.assertEqual(cotizacion.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", cid)[0]["n"], 1)

        respuesta = self.asesor.post(f"/clientes/{cid}/archivo", data={
            "csrf_token": self.token(self.asesor, "/clientes"), "accion": "archivar",
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self.sql("SELECT archivado FROM clientes WHERE id=?", cid)[0]["archivado"], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones WHERE cliente_id=?", cid)[0]["n"], 1)
        archivados = self.asesor.get("/clientes?estado=ARCHIVADOS").get_data(as_text=True)
        self.assertIn("Contacto Comercial Demo S.A.C.", archivados)
        activos = self.asesor.get("/clientes").get_data(as_text=True)
        self.assertNotIn("Contacto Comercial Demo S.A.C.", activos)

        restaurar = self.asesor.post(f"/clientes/{cid}/archivo", data={
            "csrf_token": self.token(self.asesor, "/clientes?estado=ARCHIVADOS"), "accion": "restaurar",
        })
        self.assertEqual(restaurar.status_code, 302)
        self.assertEqual(self.sql("SELECT archivado FROM clientes WHERE id=?", cid)[0]["archivado"], 0)

    def test_ruc_duplicado_no_crea_contacto_ni_cuenta_de_portal(self):
        self.crear_contacto()
        duplicado = self.crear_contacto(correo="otro@contacto-demo.pe")
        self.assertEqual(duplicado.status_code, 302)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM clientes WHERE ruc=?", self.ruc_contacto)[0]["n"], 1)
        registro = self.registrar(email="registro@contacto-demo.pe", ruc=self.ruc_contacto)
        self.assertIn("Ese RUC ya tiene una ficha", registro.get_data(as_text=True))

    def test_cliente_no_puede_crear_editar_o_archivar_contactos(self):
        self.crear_contacto()
        cid = self.cliente_id_por_ruc()
        crear = self.cliente.post("/clientes", data={"csrf_token": self.token(self.cliente, "/cliente"),
                                                      **self.datos_contacto(ruc=self.ruc_libre(int(self.ruc_contacto) + 1))})
        editar = self.cliente.post(f"/clientes/{cid}/editar", data={
            "csrf_token": self.token(self.cliente, "/cliente"), **self.datos_contacto(),
        })
        archivar = self.cliente.post(f"/clientes/{cid}/archivo", data={
            "csrf_token": self.token(self.cliente, "/cliente"), "accion": "archivar",
        })
        self.assertEqual((crear.status_code, editar.status_code, archivar.status_code), (403, 403, 403))


if __name__ == "__main__":
    import unittest
    unittest.main()
