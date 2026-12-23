"""Casos PC4 de Comercial con una guía de Logística simulada."""
import json
from contextlib import closing
from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from app import config, logistica_directa, motor_reglas, panel
from app.db import conectar
from app.seed import ASESOR_EMAIL, TRABAJADOR_EMAIL, sembrar
from sie_pc4 import cargar_mapa, verificar_expediente
from pruebas.test_web import Web


class TestPC4Integrado(Web):
    SKU = "B86025321"
    TOKEN = "test-pc4-integrado"

    def setUp(self):
        super().setUp()
        confirmacion = patch.object(config, "CONFIRMAR_ENTREGA_OC", True)
        confirmacion.start()
        self.addCleanup(confirmacion.stop)
        token = patch.dict("os.environ", {"SIE_FINANZAS_TOKEN": self.TOKEN})
        token.start()
        self.addCleanup(token.stop)
        self.cliente_id = self.sql(
            "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'"
        )[0]["id"]
        self.asesor = self.app.test_client()
        self.supervisor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=self.asesor)
        self.login(TRABAJADOR_EMAIL, c=self.supervisor)
        self.login("cliente1@demo.pe")
        self.orden = f"{date.today().year}-910101"
        self.fecha = (date.today() + timedelta(days=2)).isoformat()
        self.entrega = {
            "entrega_receptor": "Recepción demo", "entrega_direccion": "Almacén demo",
            "entrega_fecha": self.fecha, "entrega_ventana": "09:00 a 12:00",
        }
        self.ruta_asesor = f"/copiloto/clientes/{self.cliente_id}"
        self.ruta_api = f"/api/finanzas/pedidos/{self.orden}"
        self.mapa = config.RAIZ / "data" / "mapa_productos_logistica.csv"
        items = [{"sku": self.SKU, "cantidad": 10}]
        with closing(conectar(self.db)) as conn:
            sembrar(conn, modo="logistica_demo")
            conn.execute("UPDATE productos SET precio_lista=26 WHERE sku=?", (self.SKU,))
            primera = motor_reglas.crear_cotizacion(conn, self.cliente_id, items)
            conn.execute("UPDATE productos SET precio_lista=25 WHERE sku=?", (self.SKU,))
            self.anterior = motor_reglas.editar_cotizacion(conn, self.cliente_id, primera["cotizacion_id"], items)
            conn.execute("UPDATE productos SET precio_lista=23 WHERE sku=?", (self.SKU,))
            self.vigente = motor_reglas.editar_cotizacion(conn, self.cliente_id, self.anterior["cotizacion_id"], items)

    def _formulario_oc(self, precio, cotizacion_id):
        return {"cotizacion_id": cotizacion_id, "oc_ref": self.orden, "medio_pago": "EFECTIVO",
                "sku": self.SKU, "cantidad_oc": "10", "precio_oc": str(precio), **self.entrega}

    def _enviar_asesor(self, precio, cotizacion_id):
        return self.asesor.post(self.ruta_asesor + "/ordenes", data={
            "csrf_token": self.token(self.asesor, self.ruta_asesor + "/documentos"),
            **self._formulario_oc(precio, cotizacion_id),
        }, follow_redirects=True)

    def _confirmar_cliente(self):
        fila = self.sql("SELECT id,cotizacion_id,revision FROM entregas_por_confirmar")[0]
        cotizacion = f"/cliente/cotizaciones/{fila['cotizacion_id']}"
        return self.c.post(f"{cotizacion}/entregas/{fila['id']}/confirmar", data={
            "csrf_token": self.token(url=cotizacion), "confirmar_entrega": "si",
            "revision": fila["revision"], **self.entrega,
        }, follow_redirects=True)

    def _pedido_api(self):
        return self.app.test_client().get(self.ruta_api, headers={"Authorization": f"Bearer {self.TOKEN}"})

    def test_normal_confirma_entrega_envia_v3_y_el_orquestador_verifica(self):
        self.assertIn("Esperando al cliente",
                      self._enviar_asesor(23, self.vigente["cotizacion_id"]).get_data(as_text=True))
        self.assertEqual(self._pedido_api().status_code, 404)
        self.assertIn("Datos confirmados", self._confirmar_cliente().get_data(as_text=True))
        self.assertEqual(self.app.test_client().get(self.ruta_api).status_code, 401)
        pedido = self._pedido_api().get_json()
        self.assertEqual((pedido["estado"], pedido["version"], pedido["total"]), ("ACEPTADO", 3, 230.0))
        self.assertEqual(pedido["entrega"]["fecha"], self.fecha)

        enviados = []

        def transporte(metodo, ruta, datos):
            self.assertEqual((metodo, ruta), ("POST", "/eventos"))
            enviados.append(datos)
            return {"estado": "procesado"}

        logistica = logistica_directa.ClienteLogistica(
            url="http://logistica.test", mapa_path=self.mapa, transporte=transporte)
        with closing(conectar(self.db)) as conn:
            self.assertEqual(logistica_directa.sincronizar_pendientes(conn, logistica), 1)
            self.assertEqual(logistica_directa.sincronizar_pendientes(conn, logistica), 0)
            self.assertEqual(panel.kpis_entrega(conn, self.cliente_id)["pendientes"], 1)
            self.assertIsNone(panel.kpis_entrega(conn, self.cliente_id)["porcentaje_a_tiempo"])
        self.assertEqual(len(enviados), 1)
        self.assertEqual(enviados[0]["tipo"], "pedido_modificado")
        alta = enviados[0]["contenido"]
        self.assertEqual(alta["id_orden"], self.orden)
        self.assertEqual(alta["alta_comercial"]["entrega"], pedido["entrega"])
        self.assertEqual(alta["trazabilidad"], pedido["trazabilidad"])
        logistica_simulada = SimpleNamespace(
            eventos=lambda orden: [{"id_evento": "evento-demo-finanzas", "tipo": "pedido_despachado",
                                    "contenido": {"id_orden": orden, "id_guia": "GR-PC4-01",
                                                  "completo": True, "trazabilidad": alta["trazabilidad"]}}],
            pedido=lambda _orden: self._pedido_api().get_json(),
            guia=lambda guia: {"id_guia": guia, "id_orden": self.orden,
                               "cliente_ruc": pedido["cliente_ruc"], "trazabilidad": alta["trazabilidad"],
                               "items": alta["items"]},
        )
        expediente = verificar_expediente(logistica_simulada, self.orden, cargar_mapa(self.mapa))
        self.assertEqual(expediente["verificacion"]["estado"], "VERIFICADO", expediente["verificacion"])

    def test_precio_anterior_bloquea_el_pedido_hasta_correccion_y_confirmacion(self):
        self.orden = f"{date.today().year}-910102"
        self.ruta_api = f"/api/finanzas/pedidos/{self.orden}"
        self._enviar_asesor(25, self.anterior["cotizacion_id"])
        caso = self.sql("SELECT id,evidencia FROM escalamientos WHERE tipo='OC_NO_COINCIDE'")[0]
        evidencia = json.loads(caso["evidencia"])
        self.assertEqual(evidencia["version"], 3)
        self.assertIn({"sku": self.SKU, "codigo": "PRECIO_DIFERENTE", "cotizado": 23, "en_oc": 25},
                      evidencia["diferencias"])
        self.assertEqual(self._pedido_api().status_code, 404)
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
        self.assertFalse(self.sql("SELECT id FROM integraciones_logistica"))

        copiloto = "/trabajador/copiloto"
        csrf = self.token(self.supervisor, copiloto)
        self.supervisor.post(copiloto + "/chat", data={
            "csrf_token": csrf, "accion": f"escalamiento:{caso['id']}",
        })
        salto = self.supervisor.post(copiloto + "/chat", data={
            "csrf_token": csrf, "accion": f"abrir_escalamiento:{caso['id']}",
        })
        self.assertEqual(salto.location, f"/trabajador/escalamientos/{caso['id']}")
        pagina = self.supervisor.get(salto.location).get_data(as_text=True)
        self.assertIn("Registrar la OC corregida", pagina)
        self.assertIn('name="cantidad_oc" type="number" min="1" step="1" required value="10"', pagina)   # desde la v3 vigente
        self.assertIn('name="precio_oc" type="number" min="0" step="0.01" required value="23.00"', pagina)
        corregida = self.supervisor.post(salto.location + "/oc-corregida", data={
            "csrf_token": csrf, **self._formulario_oc(23, self.vigente["cotizacion_id"]),
        }, follow_redirects=True)
        self.assertIn("Esperando la confirmación", corregida.get_data(as_text=True))
        self.assertEqual(self._pedido_api().status_code, 404)
        self._confirmar_cliente()
        self.assertEqual(self._pedido_api().get_json()["version"], 3)
        final = self.sql("SELECT estado,decision,pedido_id FROM escalamientos WHERE id=?", caso["id"])[0]
        self.assertEqual((final["estado"], final["decision"]), ("RESUELTO", "OC_CORREGIDA"))
        self.assertIsNotNone(final["pedido_id"])

    def test_ayuda_en_la_cabecera_segun_rol(self):
        for usuario, ruta, texto in (
            (self.c, "/cliente", "Mis cotizaciones"),
            (self.asesor, "/copiloto", "Trabajar con formularios"),
            (self.supervisor, "/trabajador", "Revisar y decidir"),
        ):
            with self.subTest(ruta=ruta):
                inicio = usuario.get(ruta).get_data(as_text=True)
                self.assertIn('href="/ayuda" aria-label="Ayuda de la cuenta"', inicio)
                self.assertIn(">?</a>", inicio)
                self.assertNotIn(">Cómo usar tu cuenta</a>", inicio)
                self.assertIn(texto, usuario.get("/ayuda").get_data(as_text=True))

    def test_asesor_importa_oc_csv_y_el_pedido_espera_la_confirmacion(self):
        ruc = self.sql("SELECT ruc FROM clientes WHERE id=?", self.cliente_id)[0]["ruc"]
        contenido = ("numero_oc,fecha_orden,fecha_entrega,cliente_ruc,nombre_cliente,sku,descripcion,"
                     "cantidad,unidad,precio_unitario\n"
                     f"{self.orden},{date.today()},{self.fecha},{ruc},Alimentos Andinos Demo,{self.SKU},"
                     "Guante de nitrilo T8,10,PAR,23\n").encode()
        revision = self.asesor.post(self.ruta_asesor + "/ordenes/revisar-archivo", data={
            "csrf_token": self.token(self.asesor, self.ruta_asesor + "/documentos"),
            "cotizacion_id": self.vigente["cotizacion_id"],
            "archivo": (BytesIO(contenido), "oc-demo.csv"),
        })
        self.assertEqual(revision.status_code, 200)
        html = revision.get_data(as_text=True)
        self.assertIn("Revisar orden de compra", html)
        self.assertIn(self.orden, html)
        self.assertIn("Alcanza", html)
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
        self._enviar_asesor(23, self.vigente["cotizacion_id"])
        self.assertTrue(self.sql("SELECT id FROM entregas_por_confirmar"))
        self.assertFalse(self.sql("SELECT id FROM pedidos"))
