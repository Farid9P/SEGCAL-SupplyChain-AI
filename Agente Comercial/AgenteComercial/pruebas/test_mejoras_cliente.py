"""Pruebas del chat público, cotizador manual y cuenta de cliente."""
import io
import sys
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch
from html import unescape

from app import motor_reglas as mr
from app.db import conectar, inicializar
from pruebas.test_web import PW, REGISTRO_OK, Web


class TestExperienciaPublica(Web):
    def test_migra_rol_trabajador_a_supervisor_y_conserva_relaciones(self):
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript("""
            CREATE TABLE usuarios(id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                rol TEXT NOT NULL CHECK (rol IN ('cliente','trabajador')), activo INTEGER NOT NULL DEFAULT 1, creado TEXT NOT NULL);
            CREATE TABLE clientes(id INTEGER PRIMARY KEY, usuario_id INTEGER NOT NULL UNIQUE REFERENCES usuarios(id),
                empresa TEXT NOT NULL, ruc TEXT NOT NULL, direccion TEXT NOT NULL, telefono TEXT NOT NULL,
                representante TEXT NOT NULL);
            INSERT INTO usuarios VALUES (1,'supervisor@demo.pe','hash','trabajador',1,'ahora');
            INSERT INTO usuarios VALUES (2,'cliente@demo.pe','hash','cliente',1,'ahora');
            INSERT INTO clientes VALUES (1,2,'Empresa demo','20999999991','Av. Demo 123','900111222','Representante');
        """)
        try:
            inicializar(con)
            roles = {r["email"]: r["rol"] for r in con.execute("SELECT email,rol FROM usuarios")}
            self.assertEqual(roles, {"supervisor@demo.pe": "supervisor", "cliente@demo.pe": "cliente"})
            self.assertEqual(con.execute("SELECT empresa FROM clientes WHERE id=1").fetchone()["empresa"], "Empresa demo")
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertIn("'asesor'", con.execute("SELECT sql FROM sqlite_master WHERE name='usuarios'").fetchone()["sql"])
        finally:
            con.close()

    def test_base_existente_migra_columnas_para_visitantes_sin_borrar_clientes(self):
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.executescript("""
            CREATE TABLE usuarios(id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                rol TEXT NOT NULL, activo INTEGER NOT NULL DEFAULT 1, creado TEXT NOT NULL);
            CREATE TABLE clientes(id INTEGER PRIMARY KEY, usuario_id INTEGER NOT NULL UNIQUE REFERENCES usuarios(id),
                empresa TEXT NOT NULL, ruc TEXT NOT NULL, direccion TEXT NOT NULL, telefono TEXT NOT NULL,
                representante TEXT NOT NULL, condicion_pago TEXT NOT NULL DEFAULT 'contado', sintetico INTEGER NOT NULL DEFAULT 0);
            INSERT INTO usuarios(email,password_hash,rol,creado) VALUES ('cliente@demo.pe','hash','cliente','ahora');
            INSERT INTO clientes(usuario_id,empresa,ruc,direccion,telefono,representante)
                VALUES (1,'Empresa existente','20999999991','Av. de prueba','900111222','Representante');
        """)
        try:
            inicializar(con)
            columnas = {r["name"] for r in con.execute("PRAGMA table_info(clientes)")}
            cliente = con.execute("SELECT empresa,correo_contacto,es_visitante,acepta_contacto FROM clientes").fetchone()
            self.assertTrue({"correo_contacto", "es_visitante", "acepta_contacto", "consentimiento_en"} <= columnas)
            self.assertEqual(tuple(cliente), ("Empresa existente", "", 0, 0))
        finally:
            con.close()

    def test_inicio_y_catalogo_son_publicos_sin_datos_operativos(self):
        inicio = self.c.get("/").get_data(as_text=True)
        self.assertIn("Crear cuenta", inicio)
        self.assertIn("Iniciar sesión", inicio)
        self.assertIn("Hablar con el asistente", inicio)
        self.assertIn("¿Necesitas ayuda? Te ayudo a cotizar", inicio)
        catalogo = self.c.get("/catalogo").get_data(as_text=True)
        self.assertIn("Catálogo de productos", catalogo)
        self.assertIn("Talla / variante", catalogo)
        self.assertNotIn("data-sku=", catalogo)
        self.assertNotIn("Disponible hoy", catalogo)
        self.assertNotIn("Agotado", catalogo)
        self.assertNotIn("S/ 19.55", catalogo)

    def test_filtros_de_categoria_talla_y_unidad_se_combinan(self):
        fila = self.sql("SELECT categoria,talla,unidad,descripcion FROM productos WHERE activo=1 LIMIT 1")[0]
        response = self.c.get("/catalogo", query_string={"categoria": fila["categoria"], "talla": fila["talla"],
                                                            "unidad": fila["unidad"]})
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(fila["descripcion"], unescape(html))
        self.assertIn(f'value="{fila["talla"]}" selected', html)
        self.assertIn(f'value="{fila["unidad"]}" selected', html)

    def _chat_publico(self, **datos):
        datos["csrf_token"] = self.token(url="/asistente")
        return self.c.post("/asistente", data=datos, follow_redirects=True)

    def _crear_cotizacion_visitante(self):
        sku = "GNL26-T8"
        self._chat_publico(accion="armar")
        self._chat_publico(texto=sku)
        self._chat_publico(accion=f"elegir:{sku}")
        self._chat_publico(texto="5")
        respuesta = self._chat_publico(accion="generar")
        self.assertIn("¿Aceptas?", respuesta.get_data(as_text=True))
        self._chat_publico(accion="consent_si")
        for valor in ("Empresa Visitante SAC", "20999999991", "Av. Prueba 123, Lima",
                      "900111222", "Carla Prueba", "carla@prueba.pe"):
            respuesta = self._chat_publico(texto=valor)
        return respuesta

    def test_visitante_conversa_y_crea_cotizacion_tras_consentimiento(self):
        pantalla = self.c.get("/asistente").get_data(as_text=True)
        self.assertIn('role="log"', pantalla)
        self.assertIn('name="texto"', pantalla)
        self.assertNotIn("Datos de contacto</legend>", pantalla)
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM clientes WHERE es_visitante=1")[0]["n"], 0)

        respuesta = self._crear_cotizacion_visitante()
        html = respuesta.get_data(as_text=True)
        self.assertIn("Cotización COT-", html)
        self.assertIn("Total:", html)
        cliente = self.sql("SELECT id,empresa,correo_contacto,acepta_contacto,es_visitante FROM clientes WHERE es_visitante=1")[0]
        cot = self.sql("SELECT cliente_id,estado FROM cotizaciones")[0]
        self.assertEqual(cot["cliente_id"], cliente["id"])
        self.assertEqual(cot["estado"], "VIGENTE")
        self.assertEqual((cliente["empresa"], cliente["correo_contacto"], cliente["acepta_contacto"]),
                         ("Empresa Visitante SAC", "carla@prueba.pe", 1))

    def test_modo_reglas_entiende_producto_y_cantidad_en_una_frase(self):
        respuesta = self._chat_publico(texto="necesito 3 GNL26-T8")
        html = respuesta.get_data(as_text=True)
        self.assertIn("sí podemos atender la cantidad", html)
        self.assertIn('value="cotizar_consulta"', html)
        respuesta = self._chat_publico(accion="cotizar_consulta")
        self.assertIn("Agregué 3 ×", respuesta.get_data(as_text=True))
        self.assertIn("Generar cotización", respuesta.get_data(as_text=True))

    def test_visitante_puede_pedir_generar_con_frase_natural(self):
        self._chat_publico(accion="armar")
        self._chat_publico(texto="GNL26-T8")
        self._chat_publico(accion="elegir:GNL26-T8")
        self._chat_publico(texto="5")
        respuesta = self._chat_publico(texto="ya arma cotización")
        html = respuesta.get_data(as_text=True)
        self.assertIn("¿Aceptas?", html)
        self.assertEqual(self.sql("SELECT estado FROM chat_estado")[0]["estado"], "DATOS_VISITANTE")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones")[0]["n"], 0)

    def test_visitante_continua_de_cotizacion_a_pedido_por_chat(self):
        respuesta = self._crear_cotizacion_visitante()
        self.assertIn("Cotización COT-", respuesta.get_data(as_text=True))
        self._chat_publico(accion="enviar_oc")
        cot = self.sql("SELECT id FROM cotizaciones")[0]["id"]
        self._chat_publico(accion=f"sel:{cot}")
        precio = str(self.sql("SELECT precio_unitario FROM cotizacion_items")[0]["precio_unitario"])
        respuesta = self._chat_publico(accion="oc_enviar", oc_ref="OC-VIS-001", cant_0="5", precio_0=precio,
                                       medio_pago="EFECTIVO")
        self.assertIn("Pedido", respuesta.get_data(as_text=True))
        pedido = self.sql("SELECT estado,cliente_id FROM pedidos")[0]
        self.assertEqual(pedido["estado"], "ACEPTADO")
        cliente_id = self.sql("SELECT id FROM clientes WHERE es_visitante=1")[0]["id"]
        self.assertEqual(pedido["cliente_id"], cliente_id)

        pendiente = self._chat_publico(accion="fecha")
        self.assertIn("Todavía no tengo un rango validado", pendiente.get_data(as_text=True))
        esc_id = self.sql("SELECT id FROM escalamientos WHERE tipo='FECHA_ENTREGA'")[0]["id"]
        trabajador_id = self.sql("SELECT id FROM usuarios WHERE rol='supervisor' AND activo=1")[0]["id"]
        con = conectar(self.db)
        try:
            resuelto = mr.resolver_escalamiento(con, esc_id, trabajador_id, "ATENDER", "Rango revisado",
                                                 {"plazo_min_dias": 3, "plazo_max_dias": 5,
                                                  "plazo_unidad": "hábiles"})
            self.assertTrue(resuelto["ok"])
        finally:
            con.close()
        estimacion = self._chat_publico(accion="fecha").get_data(as_text=True)
        self.assertIn("entre 3 y 5 días hábiles", estimacion)
        self.assertIn("no una fecha prometida", estimacion)

    def test_visitante_no_guarda_datos_personales_antes_del_consentimiento(self):
        self._chat_publico(texto="mi correo es cliente@ejemplo.pe")
        mensajes = self.sql("SELECT texto FROM mensajes_chat WHERE rol='cliente'")
        self.assertFalse(any("cliente@ejemplo.pe" in m["texto"] for m in mensajes))
        self.assertEqual(self.sql("SELECT correo_contacto FROM clientes WHERE es_visitante=1")[0]["correo_contacto"], "")

    def test_visitante_puede_confirmar_datos_extraidos_de_pdf_digital(self):
        self._chat_publico(accion="armar")
        self._chat_publico(texto="GNL26-T8")
        self._chat_publico(accion="elegir:GNL26-T8")
        self._chat_publico(texto="5")
        self._chat_publico(accion="generar")
        self._chat_publico(accion="consent_si")
        texto_pdf = ("Razón Social: Empresa PDF SAC\nRUC: 20999999991\nDirección: Avenida Prueba 123, Lima\n"
                     "Teléfono: 900111222\nRepresentante: Carla Prueba\nCorreo: carla@prueba.pe")

        class Pagina:
            def extract_text(self):
                return texto_pdf

        class Lector:
            def __init__(self, *_args, **_kwargs):
                self.pages = [Pagina()]
                self.is_encrypted = False

        fake_pypdf = SimpleNamespace(PdfReader=Lector)
        with patch.dict(sys.modules, {"pypdf": fake_pypdf}):
            respuesta = self.c.post("/asistente", data={
                "csrf_token": self.token(url="/asistente"), "accion": "pdf_datos",
                "datos_pdf": (io.BytesIO(b"%PDF-1.4 texto demo"), "datos.pdf"),
            }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Pude leer estos datos", respuesta.get_data(as_text=True))
        respuesta = self._chat_publico(accion="confirmar_datos_pdf")
        self.assertIn("Cotización COT-", respuesta.get_data(as_text=True))
        cliente = self.sql("SELECT empresa,correo_contacto,acepta_contacto FROM clientes WHERE es_visitante=1")[0]
        self.assertEqual((cliente["empresa"], cliente["correo_contacto"], cliente["acepta_contacto"]),
                         ("Empresa PDF SAC", "carla@prueba.pe", 1))

    def test_visitante_puede_negar_consentimiento_y_conserva_borrador_sin_cotizar(self):
        self._chat_publico(accion="armar")
        self._chat_publico(texto="GNL26-T8")
        self._chat_publico(accion="elegir:GNL26-T8")
        self._chat_publico(texto="5")
        self._chat_publico(accion="generar")
        respuesta = self._chat_publico(accion="consent_no")
        self.assertIn("no guardaré tus datos", respuesta.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones")[0]["n"], 0)
        cliente = self.sql("SELECT acepta_contacto,correo_contacto FROM clientes WHERE es_visitante=1")[0]
        self.assertEqual((cliente["acepta_contacto"], cliente["correo_contacto"]), (0, ""))

    def test_cotizador_manual_carga_el_mismo_borrador_del_chat(self):
        html = self.c.get("/cotizar").get_data(as_text=True)
        self.assertIn("selección manual", html)
        response = self.c.post("/cotizar", data={"csrf_token": self.token(url="/cotizar"),
                                                 "sku": ["GNL26-T8", ""], "cantidad": ["5", ""]})
        self.assertEqual(response.status_code, 302)
        chat = self.c.get("/asistente").get_data(as_text=True)
        self.assertIn("Cargué tu selección en el borrador", chat)
        self.assertIn("Generar cotización", chat)

    def test_cuenta_cliente_usa_sesion_y_puede_actualizar_datos(self):
        self.login("cliente1@demo.pe", PW)
        pagina = self.c.get("/cliente/perfil").get_data(as_text=True)
        self.assertIn("Mi cuenta de cliente", pagina)
        self.assertIn('name="direccion"', pagina)
        post = self.c.post("/cliente/perfil", data={
            "csrf_token": self.token(url="/cliente/perfil"), "empresa": "Andinos Actualizados SAC",
            "ruc": "20123456789", "direccion": "Jr. Nueva Dirección 45, Lima", "telefono": "+51 900 333 444",
            "representante": "Representante Nuevo", "rol": "trabajador", "email": "actualizado@ejemplo.pe",
        })
        self.assertEqual(post.status_code, 302)
        fila = self.sql("SELECT c.empresa,c.ruc,c.direccion,c.telefono,c.representante,u.email,u.rol "
                        "FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'")[0]
        self.assertEqual(fila["empresa"], "Andinos Actualizados SAC")
        self.assertEqual(fila["direccion"], "Jr. Nueva Dirección 45, Lima")
        self.assertEqual(fila["representante"], "Representante Nuevo")
        self.assertEqual((fila["email"], fila["rol"]), ("cliente1@demo.pe", "cliente"))
        self.assertIn('name="email" value="actualizado@ejemplo.pe"', self.c.get("/cliente/perfil").get_data(as_text=True))
        self.assertEqual(self.login("actualizado@ejemplo.pe", PW, c=self.app.test_client()).status_code, 302)
        self.assertEqual(self.login("cliente1@demo.pe", PW, c=self.app.test_client()).status_code, 401)
        evento = self.sql("SELECT detalle FROM bitacora WHERE accion='ACTUALIZAR_PERFIL_CLIENTE'")[0]
        self.assertNotIn("333", evento["detalle"])

    def test_el_empleado_no_puede_editar_un_perfil_de_cliente_desde_la_web(self):
        self.login("supervisor@segcal-demo.pe")
        self.assertEqual(self.c.get("/cliente/perfil").status_code, 403)
        self.assertEqual(self.c.post("/cliente/perfil", data={"csrf_token": self.token(url="/trabajador")}).status_code, 403)

    def test_registro_sigue_solicitando_datos_de_cliente_y_solo_crea_rol_cliente(self):
        formulario = self.c.get("/registro").get_data(as_text=True)
        for campo in ("empresa", "ruc", "direccion", "telefono", "representante"):
            self.assertIn(f'name="{campo}"', formulario)
        self.assertEqual(self.registrar(**{k: v for k, v in REGISTRO_OK.items() if k not in ("email", "password", "password2")}).status_code, 302)


class TestOrquestador(Web):
    def test_chat_comercial_se_invoca_por_registro_explicito(self):
        agente = self.app.extensions["agentes"].get("comercial")
        self.assertTrue(callable(agente))

    def test_no_se_invoca_un_agente_que_no_esta_en_lista_blanca(self):
        from app.orquestador import ejecutar
        self.assertEqual(ejecutar(self.app.extensions["agentes"], "finanzas")["motivo"], "AGENTE_NO_DISPONIBLE")

